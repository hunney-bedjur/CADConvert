"""Regression tests for review A2 (CC-21 to CC-31, P-12), v1.1.1.

Each test replaces the PoC named beside it. CC-20 is in test_output_txn.py,
CC-25 in test_coordination.py, P-13 in test_packaging.py. No SOLIDWORKS or
Windows needed.
"""
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "stubs"))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import pythoncom  # noqa: E402  (stub)

import check_literals  # noqa: E402
import check_spec_v31 as spec_check  # noqa: E402
import test_session as ts  # noqa: E402
from cadconvert import cli, coord  # noqa: E402
from cadconvert import config as cfg  # noqa: E402
from cadconvert import formats, sw_session  # noqa: E402
from cadconvert.engine import Engine  # noqa: E402
from cadconvert.formats import STEP_APS, resolve_input, resolve_output  # noqa: E402
from cadconvert.limits import BYE_GRACE_S, IDLE_LIMIT_S, WATCHDOG_TICK_S  # noqa: E402
from cadconvert.scanner import STATUS_FAILED, iter_candidates  # noqa: E402
from cadconvert.sw_session import SolidWorksSession  # noqa: E402
from cadconvert.ui import server  # noqa: E402
from test_engine import FakeSession, make_tree  # noqa: E402

TOKEN = "T0K"


def mem_lock():
    return coord.BatchLock(coord.MemoryMutex)


class Tmp(unittest.TestCase):
    def setUp(self):
        coord.MemoryMutex.reset()
        pythoncom.RUNNING.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        os.environ["APPDATA"] = str(self.d / "appdata")

    def tearDown(self):
        self.tmp.cleanup()

    def settings(self, **kw):
        base = dict(source_dir=str(self.d / "src"), dest_dir=str(self.d / "dst"),
                    source_format="sldprt", target_format="step")
        base.update(kw)
        return cfg.Settings(**base)


class LiveServer(Tmp):
    def setUp(self):
        super().setUp()
        make_tree(self.d / "src", ["a.sldprt"])
        self.st = server.AppState(self.settings())
        self.st.refresh()
        server.Handler.state = self.st
        server.Handler.token = TOKEN
        server.Handler.csp = server._csp()
        self._browse = server.Handler.browse
        server.Handler.browse = staticmethod(lambda title, initial: None)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = server.Handler.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        server.Handler.browse = self._browse
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def req(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Host": f"127.0.0.1:{self.port}", "X-Token": TOKEN}
        if data is not None:
            headers["Content-Type"] = "application/json"
        c.request(method, path, body=data, headers=headers)
        r = c.getresponse()
        out = (r.status, r.read())
        c.close()
        return out


# --------------------------------------------------------------------- CC-23
class DestinationEqualsSource(Tmp):
    def test_dest_equals_source_keeps_top_level_files(self):      # poc03
        make_tree(self.d / "src", ["a.sldprt", "sub/b.sldprt"])
        s = self.settings(dest_dir=str(self.d / "src"))
        jobs = Engine(s, session_factory=FakeSession).build_plan()
        self.assertEqual(sorted(j.relative.as_posix() for j in jobs), ["a.sldprt", "sub/b.sldprt"])

    def test_summary_and_plan_count_the_same_files(self):         # G-4
        make_tree(self.d / "src", ["a.sldprt", "sub/b.sldprt", "out/old.sldprt", ".hid/c.sldprt"])
        for recursive in (True, False):
            for where, dest in (("inside", self.d / "src" / "out"), ("equal", self.d / "src"),
                                ("outside", self.d / "dst")):
                with self.subTest(recursive=recursive, dest=where):
                    st = server.AppState(self.settings(recursive=recursive, dest_dir=str(dest)))
                    st.refresh()
                    snap = st.snapshot()
                    self.assertEqual(snap["detect"]["counts"]["sldprt"], snap["counts"]["all"])
                    names = sorted(j.relative.as_posix() for j in st.jobs)
                    if recursive and where == "inside":
                        self.assertNotIn("out/old.sldprt", names)    # strictly inside: excluded
                    if recursive and where != "inside":
                        self.assertIn("out/old.sldprt", names)

    def test_one_walk_serves_summary_and_plan(self):
        make_tree(self.d / "src", ["a.sldprt"])
        calls = []

        def walker(*a):
            calls.append(a)
            return iter_candidates(*a)
        server.AppState(self.settings(), walker=walker).refresh()
        self.assertEqual(len(calls), 1)


# --------------------------------------------------------------------- CC-24
EXPECTED_POLICY = {"/api/settings": False, "/api/browse": False, "/api/rescan": False,
                   "/api/run": False, "/api/retry": False, "/api/stop": True,
                   "/api/open": True, "/api/ping": True, "/api/bye": True}


class RouteGuard(LiveServer):
    def test_route_policy_table(self):
        # A new route must be added here as well as to POST_ROUTES.
        self.assertEqual({k: v[1] for k, v in server.POST_ROUTES.items()}, EXPECTED_POLICY)
        no_worker = mock.patch.object(server.AppState, "_worker", lambda *a: None)
        no_worker.start()                   # /api/run in the idle phase must not start SOLIDWORKS
        self.addCleanup(no_worker.stop)
        for phase in ("idle", "running"):
            for route, allowed in EXPECTED_POLICY.items():
                with self.subTest(phase=phase, route=route):
                    self.st.phase = phase
                    status, body = self.req("POST", route, {})
                    if phase == "running" and not allowed:
                        self.assertEqual(status, 409)
                        self.assertIn(b"Not while a batch is running.", body)
                    else:
                        self.assertNotEqual(status, 409)
        self.st.phase = "idle"

    def test_browse_refused_while_running(self):                  # poc04
        before = self.st.s.dest_dir
        st = self.st

        def dialog_while_a_run_starts(title, initial):
            st.phase = "running"            # the user pressed Convert while the dialog was open
            return str(self.d / "elsewhere")
        server.Handler.browse = staticmethod(dialog_while_a_run_starts)
        status, _ = self.req("POST", "/api/browse", {"which": "dest"})
        self.assertEqual(status, 409)
        self.assertEqual(st.s.dest_dir, before)
        self.assertEqual(cfg.load()[0].dest_dir, before if cfg.settings_path().exists() else "")

    def test_engine_settings_are_a_copy(self):
        with mock.patch.object(server.AppState, "_worker", lambda *a: None):
            self.st.start_run()
        self.assertIsNot(self.st.engine.s, self.st.s)
        self.st.s.dest_dir = str(self.d / "elsewhere")
        self.assertEqual(self.st.engine.s.dest_dir, str(self.d / "dst"))

    def test_bye_does_not_count_as_activity(self):
        self.req("POST", "/api/ping", {})
        last = self.st.last_ping
        time.sleep(0.01)
        self.assertEqual(self.req("POST", "/api/bye", {})[0], 200)
        self.assertEqual(self.st.last_ping, last)
        self.assertGreater(self.st.bye_at, last)

    def test_get_route_exception_returns_500(self):               # CC-27
        with mock.patch.object(server, "meta", side_effect=RuntimeError("boom")):
            status, body = self.req("GET", "/api/meta")
        self.assertEqual(status, 500)
        self.assertIn("boom", json.loads(body)["error"])

    def test_relative_folder_from_the_window_is_refused(self):    # CC-29
        before = self.st.s.source_dir
        status, body = self.req("POST", "/api/settings", {"source_dir": "parts"})
        self.assertEqual(status, 400)
        self.assertIn(b"full path", body)
        self.assertEqual(self.st.s.source_dir, before)


# --------------------------------------------------------------------- CC-26
def sw_factory(app, journal):
    """SolidWorksSession over the scripted stand-in, as the engine builds it."""
    def make(settings):
        ts.dynamic.FACTORY["app"] = lambda: app
        s = SolidWorksSession(settings)
        s.restore_path = journal
        orig = s.start

        def start():
            text = orig()
            s.consts.values.update(ts.PREFS)
            return text
        s.start = start
        return s
    return make


class VerifiedPreferences(Tmp):
    def run_engine(self, app):
        make_tree(self.d / "src", ["a.sldprt", "b.sldprt"])
        e = Engine(self.settings(step_ap=214, write_report=False),
                   session_factory=sw_factory(app, self.d / "restore.json"), batch_lock=mem_lock)
        return e.run(e.build_plan())

    def test_refused_set_stops_run_before_first_file(self):       # poc14
        for hook in ("refuse", "ignore"):                          # False, or True but unchanged
            with self.subTest(hook=hook):
                app = ts.FakeApp()
                getattr(app, hook).add(901)                        # swStepAP
                summary = self.run_engine(app)
                self.assertEqual([j.status for j in summary.jobs], [STATUS_FAILED] * 2)
                self.assertIn("did not accept the STEP AP setting", summary.jobs[0].message)
                self.assertIn("swStepAP = 214; it reads 203", summary.pref_error)
                self.assertFalse(any(c[0] in ("OpenDoc6", "SaveAs") for c in app.log))
                self.assertFalse((self.d / "dst" / "a.step").exists())

    def test_values_in_effect_are_read_back(self):
        app = ts.FakeApp()
        summary = self.run_engine(app)
        self.assertEqual(summary.in_effect, {"swStepAP": 214})
        self.assertEqual(summary.done, 2)

    def test_refused_restore_keeps_journal_and_warns(self):
        app = ts.FakeApp()
        s = ts.session(app)
        with mem_lock():
            s.prepare(resolve_input("sldprt"), resolve_output("step"))
        self.assertEqual(app.prefs_i[901], 214)
        app.refuse.add(901)                                        # SOLIDWORKS will not put it back
        s.close()
        self.assertTrue(s._journal().exists())
        self.assertEqual(s.restore_failures, ["STEP AP is 214, yours was 203"])

    def test_window_names_a_preference_that_was_not_restored(self):
        class Unrestored(FakeSession):
            def close(self, quit_app=None):
                super().close()
                self.restore_failures = ["STEP AP is 214, yours was 203"]
        make_tree(self.d / "src", ["a.sldprt"])
        st = server.AppState(self.settings())
        engine = Engine(self.settings(), session_factory=Unrestored, batch_lock=mem_lock)
        st._worker(engine, engine.build_plan(), True)
        titles = [n["title"] for n in st.snapshot()["attention"]]
        self.assertIn("SOLIDWORKS preferences were not restored: STEP AP is 214, yours was 203.", titles)

    def test_window_shows_a_refused_preference_as_a_fault(self):
        app = ts.FakeApp()
        app.refuse.add(901)
        make_tree(self.d / "src", ["a.sldprt"])
        st = server.AppState(self.settings())
        engine = Engine(self.settings(), session_factory=sw_factory(app, self.d / "r.json"),
                        batch_lock=mem_lock)
        st._worker(engine, engine.build_plan(), True)
        self.assertEqual(st.phase, "stopped")
        self.assertIn("did not accept the STEP AP setting", st.error["title"])


# --------------------------------------------------------------------- CC-27
class FailVisibleStartup(Tmp):
    def write_settings(self, data):
        p = cfg.settings_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data))

    def test_unknown_format_key_falls_back_and_is_reported(self):  # poc06
        make_tree(self.d / "src", ["a.sldprt"])
        self.write_settings({"source_dir": str(self.d / "src"), "dest_dir": str(self.d / "dst"),
                             "source_format": "nonsense"})
        settings, reset = cfg.load()
        self.assertEqual((settings.source_format, reset), ("sldprt", ["source_format"]))
        st = server.AppState(settings, reset_keys=reset)
        st.refresh()
        snap = st.snapshot()
        self.assertEqual(snap["counts"]["all"], 1)
        self.assertIn("Convert from", snap["attention"][0]["title"])
        with mock.patch.object(server.ThreadingHTTPServer, "serve_forever",
                               side_effect=KeyboardInterrupt):
            self.assertEqual(server.main(["--no-window", "--token", "abcdefgh12"]), 0)

    def test_refresh_clears_scanning_on_error(self):
        make_tree(self.d / "src", ["a.sldprt"])

        def broken(*a):
            raise RuntimeError("walker fell over")
        st = server.AppState(self.settings(), walker=broken)
        st.refresh()
        snap = st.snapshot()
        self.assertFalse(snap["scanning"])
        self.assertIn("walker fell over", snap["error"]["body"])

    def test_startup_exception_is_logged(self):
        shown = []
        with mock.patch.object(server, "_serve", side_effect=OSError("port in use")), \
                mock.patch.object(server.desktop, "show_error", lambda t, m: shown.append((t, m))), \
                mock.patch.object(server.log, "exception") as logged:
            self.assertEqual(server.main([]), 1)
        logged.assert_called_once()
        self.assertEqual(len(shown), 1)
        self.assertIn("port in use", shown[0][1])
        self.assertIn("cadconvert.log", shown[0][1])


# --------------------------------------------------------------------- CC-28
class Liveness(unittest.TestCase):
    def test_exit_rules(self):
        se = server.should_exit
        self.assertFalse(se(True, 10 * IDLE_LIMIT_S, 0, 0))                     # batch running: never
        self.assertTrue(se(False, 100 + BYE_GRACE_S, 100, 100))                 # goodbye, then silence
        self.assertFalse(se(False, 100 + BYE_GRACE_S - 1, 100, 100))            # within the grace
        self.assertFalse(se(False, 100 + BYE_GRACE_S, 105, 100))                # reload pinged again
        self.assertFalse(se(False, IDLE_LIMIT_S - 1, 0, 0))                     # minimized, quiet
        self.assertTrue(se(False, IDLE_LIMIT_S, 0, 0))                          # browser gone

    def test_watchdog_never_exits_during_a_run_and_uses_the_injected_clock(self):
        st = server.AppState(cfg.Settings())
        st.phase, st.last_ping, st.bye_at = "running", 0.0, 0.0
        now = {"t": 0.0}
        srv = mock.Mock()

        def sleep(s):
            now["t"] += s
            if now["t"] >= 2 * IDLE_LIMIT_S:
                st.phase = "done"          # the batch ends long after the window closed
        server._watchdog(srv, st, clock=lambda: now["t"], sleep=sleep)
        srv.shutdown.assert_called_once()
        self.assertLess(now["t"], 2 * IDLE_LIMIT_S + 2 * WATCHDOG_TICK_S)


# --------------------------------------------------------------------- CC-29
class AbsoluteFolders(Tmp):
    def test_cli_stores_absolute_folders(self):                    # poc09
        make_tree(self.d / "work" / "parts", ["a.sldprt"])
        cwd = os.getcwd()
        os.chdir(self.d / "work")
        try:
            rc = cli.main(["--src", "parts", "--dst", "out", "--from", "sldprt", "--to", "step",
                           "--dry-run", "--save-defaults"])
        finally:
            os.chdir(cwd)
        self.assertEqual(rc, cli.EXIT_OK)
        saved, reset = cfg.load()
        self.assertEqual(reset, [])
        self.assertEqual(saved.source_dir, os.path.abspath(self.d / "work" / "parts"))
        self.assertEqual(saved.dest_dir, os.path.abspath(self.d / "work" / "out"))

    def test_relative_saved_folder_resets_with_notice(self):
        p = cfg.settings_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"source_dir": "parts", "dest_dir": str(self.d / "dst")}))
        settings, reset = cfg.load()
        self.assertEqual((settings.source_dir, reset), ("", ["source_dir"]))
        st = server.AppState(settings, reset_keys=reset)
        self.assertIn("Source folder", st.snapshot()["attention"][0]["title"])

    def test_launcher_does_not_change_folder(self):
        """CC-29: the app runs in the folder the command was typed in. Since
        v1.2.1 (CC-32) it is started as a script by full path, and only the
        checks and pip run from the launcher's folder (pushd ... popd)."""
        bat = (HERE.parent / "run_cadconvert.bat").read_text(encoding="utf-8")
        self.assertNotIn('cd /d "%~dp0"', bat)
        run = bat[bat.index(":checked"):]
        self.assertTrue(run.splitlines()[1].strip() == "popd")
        self.assertIn('%PY% "%HERE%run_cadconvert.py" %*', run)


# --------------------------------------------------------------------- CC-30
class StaleScan(Tmp):
    def test_scan_started_before_run_is_discarded(self):           # poc05
        make_tree(self.d / "src", ["a.sldprt", "b.sldprt"])
        gate = threading.Event()

        def slow(*a):                                               # injected, no global patch
            gate.wait(5)
            return iter_candidates(*a)
        st = server.AppState(self.settings(), walker=slow)
        t = threading.Thread(target=st.refresh)
        t.start()
        time.sleep(0.1)
        with mock.patch.object(server.AppState, "_worker", lambda *a: None):
            st.start_run()
        run_jobs = st.jobs
        gate.set()
        t.join(5)
        self.assertEqual(st.phase, "running")
        self.assertIs(st.jobs, run_jobs)
        self.assertFalse(st.scanning)


# --------------------------------------------------------------------- CC-31
class SingleSources(unittest.TestCase):
    def test_step_ap_has_one_source(self):
        self.assertEqual(cfg._VALID["step_ap"], set(STEP_APS))
        action = next(a for a in cli.build_parser()._actions if a.dest == "step_ap")
        self.assertEqual(action.choices, list(STEP_APS))
        self.assertIs(sw_session.STEP_APS, formats.STEP_APS)
        self.assertEqual(server.meta()["step_aps"], list(STEP_APS))
        html = (Path(server.STATIC) / "index.html").read_text(encoding="utf-8")
        for ap in STEP_APS:
            self.assertNotIn(f'data-v="{ap}"', html)                  # rendered from /api/meta

    def test_no_unnamed_literals(self):                             # poc13 as a gate
        found = {p.name: check_literals.findings(p) for p in check_literals.PACKAGE.rglob("*.py")}
        self.assertEqual({k: v for k, v in found.items() if v}, {})


# --------------------------------------------------------------------- P-12
class SpecCheckMutations(unittest.TestCase):
    """The checker itself: each injected violation must fail it."""

    @classmethod
    def setUpClass(cls):
        cls.html = spec_check.PAGE.read_text(encoding="utf-8")
        cls.py = spec_check.python_strings(spec_check.PACKAGE)
        cls.spec = (HERE / "spec" / "ui-v3.1-tokens.txt").read_text(encoding="utf-8")

    def fails(self, html=None, py=None):
        return spec_check.run_checks(html or self.html, py if py is not None else self.py,
                                     self.spec, verbose=False)

    def inject_css(self, rule):
        return self.html.replace("</style>", rule + "\n</style>")

    def test_real_page_passes(self):
        self.assertEqual(self.fails(), [])

    def test_wide_border_left_fails(self):
        self.assertTrue(any("V5" in f for f in self.fails(
            self.inject_css(".x{border-left:3px solid var(--hairline)}"))))

    def test_crimson_state_rule_fails(self):
        for rule in (".tag.f-done{border-color:var(--crimson-line)}",
                     ".select[aria-expanded=true]{border-color:var(--crimson-line)}"):
            with self.subTest(rule=rule):
                self.assertTrue(any("V9" in f for f in self.fails(self.inject_css(rule))))

    def test_middle_dot_fails(self):
        page = self.html.replace('<span class="name">CAD Convert</span>',
                                 '<span class="name">CAD · Convert</span>')
        self.assertTrue(any("V3" in f for f in self.fails(page)))
        self.assertTrue(any("V3" in f for f in self.fails(py={"cadconvert/cli.py": ["Done · 1"]})))

    def test_token_drift_fails(self):
        page = self.html.replace("--done:#4E9E6E", "--done:#4E9E6F")
        self.assertTrue(any("colour tokens" in f for f in self.fails(page)))

    def test_separate_sheets_are_no_longer_written_in_place(self):  # CC-22, v1.2.0
        self.assertNotIn("written in place", self.html)


if __name__ == "__main__":
    unittest.main()
