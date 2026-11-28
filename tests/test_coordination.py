"""CC-25 and M4: the batch mutex, journal recovery only under it, and the app
mutex's second-launch path. Converted from PoC poc08.

Off Windows the in-memory stand-in runs; the Win32 class runs on the
windows-latest CI job against real kernel objects.
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "stubs"))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import pythoncom  # noqa: E402  (stub)

import test_session as ts  # noqa: E402
from cadconvert import cli, coord  # noqa: E402
from cadconvert import config as cfg  # noqa: E402
from cadconvert.engine import Engine  # noqa: E402
from cadconvert.formats import resolve_input, resolve_output  # noqa: E402
from cadconvert.sw_session import SolidWorksSession  # noqa: E402
from cadconvert.ui import desktop, server  # noqa: E402
from test_engine import FakeSession, make_tree  # noqa: E402


def mem_lock():
    return coord.BatchLock(coord.MemoryMutex)


class Holder:
    """Holds the batch lock on another thread, as a second process would."""

    def __init__(self):
        self.ready, self.done = threading.Event(), threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        with mem_lock():
            self.ready.set()
            self.done.wait(10)

    def __enter__(self):
        self.t.start()
        self.ready.wait(5)
        return self

    def __exit__(self, *a):
        self.done.set()
        self.t.join(5)


class BatchMutex(unittest.TestCase):
    def setUp(self):
        coord.MemoryMutex.reset()
        pythoncom.RUNNING.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        os.environ["APPDATA"] = str(self.d / "appdata")

    def tearDown(self):
        self.tmp.cleanup()

    def test_second_batch_refused(self):
        make_tree(self.d / "in", ["a.sldprt"])
        s = cfg.Settings(source_dir=str(self.d / "in"), dest_dir=str(self.d / "out"),
                         source_format="sldprt", target_format="step")
        FakeSession.instances.clear()
        e = Engine(s, session_factory=FakeSession, batch_lock=mem_lock)
        with Holder():
            with self.assertRaises(coord.BatchBusy) as cm:
                e.run(e.build_plan())
        self.assertIn("Another CAD Convert batch is running", str(cm.exception))
        self.assertEqual(FakeSession.instances, [])          # SOLIDWORKS never touched
        self.assertFalse((self.d / "out").exists())
        summary = e.run(e.build_plan())                       # free again afterwards
        self.assertEqual(summary.done, 1)

    def test_lock_is_released_after_an_exception(self):
        class Boom(FakeSession):
            def start(self):
                raise RuntimeError("SOLIDWORKS would not start")
        make_tree(self.d / "in", ["a.sldprt"])
        s = cfg.Settings(source_dir=str(self.d / "in"), dest_dir=str(self.d / "out"),
                         source_format="sldprt", target_format="step")
        e = Engine(s, session_factory=Boom, batch_lock=mem_lock)
        with self.assertRaises(RuntimeError):
            e.run(e.build_plan())
        self.assertFalse(coord.batch_lock_held())
        with mem_lock() as lock:
            self.assertFalse(lock.abandoned)

    def journal_with_changed_ap(self):
        """A run changed STEP AP from 203 to 214 and recorded the original."""
        app = ts.FakeApp()
        s = ts.session(app, step_ap=214)
        with mem_lock():
            s.prepare(resolve_input("sldprt"), resolve_output("step"))
        journal = s._journal()
        self.assertTrue(journal.exists())
        return journal

    def second_session(self, journal):
        app2 = ts.FakeApp()
        app2.prefs_i[901] = 214
        ts.dynamic.FACTORY["app"] = lambda: app2
        s2 = SolidWorksSession(cfg.Settings())
        s2.restore_path = journal
        return app2, s2

    def test_recovery_only_when_holding_batch_lock(self):              # poc08
        journal = self.journal_with_changed_ap()
        app2, s2 = self.second_session(journal)
        with Holder():                         # the first batch is still running
            s2.start()                         # e.g. --diagnose without the lock
        self.assertEqual(app2.prefs_i[901], 214)          # the running batch's AP is untouched
        self.assertTrue(journal.exists())                 # and its journal kept
        with mem_lock():
            s2.start()
        self.assertEqual(app2.prefs_i[901], 203)
        self.assertFalse(journal.exists())

    def test_abandoned_lock_triggers_recovery(self):
        journal = self.journal_with_changed_ap()
        coord.MemoryMutex.abandon(coord.BATCH_MUTEX)      # the holder died mid-run
        app2, s2 = self.second_session(journal)
        with mem_lock() as lock:
            self.assertTrue(lock.abandoned)
            s2.start()
        self.assertEqual(app2.prefs_i[901], 203)
        self.assertFalse(journal.exists())

    def test_thread_that_ends_holding_the_lock_abandons_it(self):
        t = threading.Thread(target=lambda: coord.MemoryMutex(coord.BATCH_MUTEX).try_acquire())
        t.start()
        t.join()
        self.assertEqual(coord.MemoryMutex(coord.BATCH_MUTEX).try_acquire(), coord.ABANDONED)

    def test_engine_reports_an_abandoned_batch(self):
        make_tree(self.d / "in", ["a.sldprt"])
        s = cfg.Settings(source_dir=str(self.d / "in"), dest_dir=str(self.d / "out"),
                         source_format="sldprt", target_format="step")
        coord.MemoryMutex.abandon(coord.BATCH_MUTEX)
        e = Engine(s, session_factory=FakeSession, batch_lock=mem_lock)
        self.assertTrue(e.run(e.build_plan()).abandoned)

    def test_diagnose_refused_while_a_batch_runs(self):                 # E-8, in miniature
        part = self.d / "a.sldprt"
        part.write_text("x")
        errors = []
        with mock.patch.object(coord, "open_mutex", coord.MemoryMutex), Holder(), \
                mock.patch.object(cli.log, "error", lambda *a: errors.append(a[-1])):
            rc = cli.main(["--diagnose", str(part), "--to", "step"])
        self.assertEqual(rc, cli.EXIT_FAILED)
        self.assertTrue(any("Another CAD Convert batch is running" in str(m) for m in errors), errors)

    def test_window_shows_the_refusal(self):
        make_tree(self.d / "src", ["a.sldprt"])
        st = server.AppState(cfg.Settings(source_dir=str(self.d / "src"),
                                          dest_dir=str(self.d / "dst")))
        st.refresh()
        engine = Engine(cfg.from_dict({"source_dir": str(self.d / "src"),
                                       "dest_dir": str(self.d / "dst")}),
                        session_factory=FakeSession, batch_lock=mem_lock)
        with Holder():
            st._worker(engine, engine.build_plan(), True)
        self.assertEqual(st.phase, "idle")
        self.assertIn("Another CAD Convert batch is running", st.error["title"])


@unittest.skipUnless(os.name == "nt", "Win32 kernel mutex; runs on the windows-latest CI job")
class Win32Mutex(unittest.TestCase):
    """The same behaviour against real kernel objects (M4)."""

    NAME = "HunneyBedjursCADConvert.Test." + str(os.getpid())

    def test_busy_then_abandoned(self):
        held, done = threading.Event(), threading.Event()

        def owner():
            m = coord._Win32Mutex(self.NAME)
            m.try_acquire()
            held.set()
            done.wait(5)            # then the thread ends without ReleaseMutex
        t = threading.Thread(target=owner)
        t.start()
        held.wait(5)
        other = coord._Win32Mutex(self.NAME)
        self.assertTrue(other.existed)                         # ERROR_ALREADY_EXISTS
        self.assertEqual(other.try_acquire(), coord.BUSY)
        done.set()
        t.join(5)
        self.assertEqual(other.try_acquire(), coord.ABANDONED)
        other.release()
        other.close()

    def test_app_instance_sees_the_first(self):
        first = coord.AppInstance(lambda n: coord._Win32Mutex(self.NAME + ".app"))
        second = coord.AppInstance(lambda n: coord._Win32Mutex(self.NAME + ".app"))
        self.assertTrue(first.first)
        self.assertFalse(second.first)


class SecondLaunch(unittest.TestCase):
    """Q-2: a second launch opens a window on the running instance."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        os.environ["APPDATA"] = str(self.d / "appdata")

    def tearDown(self):
        self.tmp.cleanup()

    def live(self, token):
        server.Handler.state = server.AppState(cfg.Settings())
        server.Handler.token = token
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        server.Handler.port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd

    def test_instance_file_round_trip_and_validation(self):
        desktop.write_instance(self.d, 8765, "tok_ABC123xyz")
        info = desktop.read_instance(self.d)
        self.assertEqual((info["port"], info["token"], info["pid"]), (8765, "tok_ABC123xyz", os.getpid()))
        for bad in ({"port": 0, "token": "tok_ABC123xyz"}, {"port": 8765, "token": "x\"><script>"},
                    {"port": True, "token": "tok_ABC123xyz"}, [1, 2]):
            (self.d / desktop.INSTANCE_FILE).write_text(json.dumps(bad))
            self.assertIsNone(desktop.read_instance(self.d), bad)
        desktop.write_instance(self.d, 8765, "tok_ABC123xyz")
        desktop.clear_instance(self.d)
        self.assertFalse((self.d / desktop.INSTANCE_FILE).exists())

    def test_reopen_only_for_a_server_that_accepts_the_token(self):
        httpd = self.live("tok_ABC123xyz")
        try:
            port = server.Handler.port
            opened = []
            with mock.patch.object(desktop, "app_window_command", lambda url, prof: ["edge", url]), \
                    mock.patch.object(desktop.subprocess, "Popen", lambda cmd: opened.append(cmd)):
                desktop.write_instance(self.d, port, "wrong_token_123")
                self.assertFalse(desktop.reopen_existing_window(self.d, self.d, wait_s=0))
                desktop.write_instance(self.d, port, "tok_ABC123xyz")
                self.assertTrue(desktop.reopen_existing_window(self.d, self.d, wait_s=0))
            self.assertEqual(opened, [["edge", f"http://127.0.0.1:{port}/?t=tok_ABC123xyz"]])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_second_launch_exits_after_reopening(self):
        with mock.patch.object(desktop, "hold_app_mutex", lambda: False), \
                mock.patch.object(desktop, "reopen_existing_window", lambda *a, **k: True), \
                mock.patch.object(server.ThreadingHTTPServer, "serve_forever",
                                  side_effect=AssertionError("must not serve")):
            self.assertEqual(server.main([]), 0)


if __name__ == "__main__":
    unittest.main()
