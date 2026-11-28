"""Regression tests for the v0.3.2 fixes from audit A1 (CC-5 to CC-18).

Each test reproduces the attack or failure the audit recorded and checks that
it no longer works. No SOLIDWORKS or Windows needed.
"""
import base64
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

import test_session as ts  # noqa: E402
from cadconvert import config as cfg  # noqa: E402
from cadconvert import coord  # noqa: E402
from cadconvert.engine import Engine  # noqa: E402
from cadconvert.output_txn import STAGE_PREFIX  # noqa: E402
from cadconvert.formats import resolve_input, resolve_output  # noqa: E402
from cadconvert.scanner import STATUS_DONE, STATUS_FAILED, iter_candidates  # noqa: E402
from cadconvert.sw_session import SolidWorksSession  # noqa: E402
from cadconvert.ui import desktop, server  # noqa: E402
from test_engine import FakeSession, make_tree  # noqa: E402


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        os.environ["APPDATA"] = str(self.d / "appdata")

    def tearDown(self):
        self.tmp.cleanup()


class BrowseInjection(Tmp):
    """CC-5: no folder name can reach the PowerShell script text."""

    def test_script_is_constant_and_path_goes_through_env(self):
        evil = self.d / "Drawings’;Start-Process calc;’"
        evil.mkdir()
        seen = {}

        def fake_run(cmd, env=None, **kw):
            seen["cmd"], seen["env"] = cmd, env
            return mock.Mock(stdout=b"")

        root = os.path.join(os.sep, "fake", "Windows")
        with mock.patch.object(desktop, "IS_WINDOWS", True), \
                mock.patch.dict(os.environ, {"SystemRoot": root}), \
                mock.patch.object(desktop.subprocess, "run", fake_run):
            desktop.browse_folder("Pick", str(evil))
            self.assertEqual(seen["cmd"], desktop.browse_command())   # input-independent
        script = base64.b64decode(seen["cmd"][-1]).decode("utf-16-le")
        self.assertNotIn("calc", script)
        self.assertNotIn("’", script)
        self.assertEqual(seen["env"]["CADCONVERT_DIALOG_START"], str(evil))
        self.assertTrue(seen["cmd"][0].lower().endswith("powershell.exe"))   # CC-16
        self.assertTrue(seen["cmd"][0].startswith(root))

    def test_no_drive_letter_is_assumed(self):                        # CC-44 (v1.2.1)
        env = {k: v for k, v in os.environ.items() if k not in ("SystemRoot", "WINDIR")}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError):
                desktop.browse_command()


class AttachedClose(Tmp):
    """CC-6: the user's own documents survive a conversion in attached mode."""

    class App(ts.FakeApp):
        def OpenDoc6(self, path, doc_type, opts, config, err, warn):
            for d in self.docs:            # SOLIDWORKS returns an already-open document
                if d.path == path:
                    return d
            return super().OpenDoc6(path, doc_type, opts, config, err, warn)

    def attached(self, app):
        pythoncom.RUNNING.clear()
        pythoncom.RUNNING["{CLSID-SldWorks.Application}"] = app
        return ts.session(app)

    def test_already_open_source_is_left_open(self):
        src = self.d / "bracket.sldprt"
        src.write_text("x")
        app = self.App()
        app.docs.append(ts.FakeModel(app, str(src.resolve()), 1, "bracket.sldprt"))
        s = self.attached(app)
        self.assertTrue(s.attached)
        s.convert(src, self.d / "out" / "bracket.step", resolve_input("sldprt"), resolve_output("step"))
        self.assertNotIn(("CloseDoc", "bracket.sldprt"), app.log)
        self.assertIn("bracket.sldprt", [d._title for d in app.docs])

    def test_new_unsaved_document_left_open_when_attached(self):
        app = self.App()
        s = self.attached(app)
        src = self.d / "asm1.step"
        src.write_text("x")
        s.convert(src, self.d / "out" / "asm1.sldasm", resolve_input("step"), resolve_output("sldasm"))
        titles = [d._title for d in app.docs]
        self.assertIn("comp1", titles)          # could be the user's new part; not closed

    def test_new_unsaved_documents_closed_in_own_instance(self):
        pythoncom.RUNNING.clear()
        app = ts.FakeApp()
        s = ts.session(app)
        self.assertFalse(s.attached)
        src = self.d / "asm1.step"
        src.write_text("x")
        s.convert(src, self.d / "out" / "asm1.sldasm", resolve_input("step"), resolve_output("sldasm"))
        self.assertEqual([d._title for d in app.docs], [])


class ReplaceIsSafe(Tmp):
    """CC-7: Replace keeps the old output until the new one is written."""

    def run_one(self, name, fail):
        src, dst = self.d / "in", self.d / "out"
        make_tree(src, [name])
        dst.mkdir()
        (dst / "part_a.step").write_text("GOOD OUTPUT FROM LAST WEEK")
        s = cfg.Settings(source_dir=str(src), dest_dir=str(dst), source_format="sldprt",
                         target_format="step", existing=cfg.EXISTING_OVERWRITE, write_report=False)
        holder = {}

        def factory(settings):
            fs = FakeSession(settings)
            if fail:
                fs.fail_names.add(name)
            holder["s"] = fs
            return fs
        eng = Engine(s, session_factory=factory)
        summary = eng.run(eng.build_plan())
        return dst, summary

    def test_failure_keeps_previous_output(self):
        dst, summary = self.run_one("part_a.sldprt", fail=True)
        self.assertEqual(summary.jobs[0].status, STATUS_FAILED)
        self.assertEqual((dst / "part_a.step").read_text(), "GOOD OUTPUT FROM LAST WEEK")
        self.assertEqual([p.name for p in dst.iterdir() if p.name.startswith(STAGE_PREFIX)], [])

    def test_success_replaces_output(self):
        dst, summary = self.run_one("part_a.sldprt", fail=False)
        self.assertEqual(summary.jobs[0].status, STATUS_DONE)
        self.assertTrue((dst / "part_a.step").read_text().startswith("converted from"))
        self.assertEqual(summary.jobs[0].outputs, [dst / "part_a.step"])
        self.assertEqual(sorted(p.name for p in dst.iterdir() if not p.name.startswith(".cadconvert-")),
                         ["part_a.step"])

    def test_separate_sheets_go_through_staging(self):
        """CC-22, v1.2.0: one file per sheet is staged like any other output."""
        from cadconvert import output_txn
        self.assertTrue(hasattr(output_txn, "commit"))
        from cadconvert.engine import Engine as E
        self.assertFalse(hasattr(E, "writes_in_place"))


class ServerState(Tmp):
    def state(self, existing=cfg.EXISTING_SKIP):
        src, dst = self.d / "src", self.d / "dst"
        make_tree(src, ["a.sldprt", "b.sldprt"])
        dst.mkdir()
        (dst / "a.step").write_text("USER'S OWN STEP")
        st = server.AppState(cfg.Settings(source_dir=str(src), dest_dir=str(dst),
                                          source_format="sldprt", target_format="step",
                                          existing=existing))
        st.refresh()
        return st, dst

    def test_retry_refuses_rows_that_did_not_fail(self):           # CC-8
        st, dst = self.state()
        self.assertEqual([j.source.name for j in st.jobs], ["a.sldprt", "b.sldprt"])
        for bad in (0, -1, 99, "0", True):
            with self.assertRaises(RuntimeError):
                st.start_run(retry_index=bad)
        self.assertEqual((dst / "a.step").read_text(), "USER'S OWN STEP")

    def test_retry_keeps_a_file_the_failed_attempt_did_not_write(self):   # CC-8
        st, dst = self.state()
        job = st.jobs[0]
        job.status = STATUS_FAILED
        with mock.patch.object(server.AppState, "_worker", lambda *a: None):
            st.start_run(retry_index=0)
        self.assertEqual((dst / "a.step").read_text(), "USER'S OWN STEP")

    def test_open_resolves_server_side_only(self):                    # CC-9
        st, dst = self.state()
        self.assertEqual(st.resolve_open({"what": "row", "row": 0}), Path(os.path.abspath(dst / "a.step")))
        self.assertEqual(st.resolve_open({"what": "log"}).name, "cadconvert.log")
        for body in ({"path": "/etc/passwd"}, {"what": "row", "row": -1},
                     {"what": "row", "row": "0"}, {"what": "report"}, {}):
            with self.assertRaises(RuntimeError):
                st.resolve_open(body)
        st.jobs[0].outputs = [Path("/etc/passwd")]
        with self.assertRaises(RuntimeError):
            st.resolve_open({"what": "row", "row": 0})

    def test_snapshot_rows_carry_no_paths_to_open(self):              # CC-9
        st, _ = self.state()
        rows = st.snapshot()["rows"]
        self.assertIs(rows[0]["open"], True)
        self.assertIs(rows[1]["open"], False)


class UiSpec(Tmp):
    """Spec v3.1 items that live in the server: scan state (V6), phase names (§6)."""

    def test_scan_runs_outside_the_lock_and_is_reported(self):
        src = self.d / "src"
        make_tree(src, ["a.sldprt"])
        gate, seen = threading.Event(), {}

        def slow(*a, **k):                              # injected walker, no global patch
            gate.wait(5)
            return iter_candidates(*a, **k)
        st = server.AppState(cfg.Settings(source_dir=str(src), dest_dir=str(self.d / "dst")),
                             walker=slow)
        t = threading.Thread(target=st.refresh)
        t.start()
        time.sleep(0.2)
        seen["mid"] = st.snapshot()["scanning"]      # answers while the walk is blocked
        gate.set()
        t.join(5)
        self.assertTrue(seen["mid"])
        snap = st.snapshot()
        self.assertFalse(snap["scanning"])
        self.assertEqual(snap["counts"]["all"], 1)

    def test_work_tag_names_the_phase(self):
        self.assertEqual(server._phase("OpenDoc6"), "Opening")
        self.assertEqual(server._phase("LoadFile4"), "Opening")
        self.assertEqual(server._phase("SaveAs"), "Saving")
        self.assertEqual(server._phase("ExportPdfData"), "Saving")
        self.assertEqual(server._phase("CloseDoc"), "Saving")          # Q-3: no "Closing" tag
        self.assertEqual(server._phase(""), "Opening")


class ProgId(unittest.TestCase):
    def test_only_solidworks_progids(self):                           # CC-10
        for good in ("SldWorks.Application", "SldWorks.Application.33"):
            self.assertEqual(cfg.from_dict({"prog_id": good}).prog_id, good)
        for bad in ("WScript.Shell", "SldWorks.Application.33 ", "Shell.Application",
                    "SldWorks.Application.x", "sldworks.application;calc"):
            self.assertEqual(cfg.from_dict({"prog_id": bad}).prog_id, "SldWorks.Application")


class PreferenceJournal(Tmp):
    """CC-11: original preferences survive a crash and are restored next start."""

    def test_journal_written_then_recovered(self):
        pythoncom.RUNNING.clear()
        app = ts.FakeApp()
        s = ts.session(app, step_ap=214)
        journal = s._journal()
        s.prepare(resolve_input("sldprt"), resolve_output("step"))
        self.assertEqual(app.prefs_i[901], 214)          # changed from the user's 203
        self.assertTrue(journal.exists())
        # SOLIDWORKS dies before close(): nothing restored, journal kept
        app.dead = True
        s.close()
        self.assertTrue(journal.exists())
        # next launch, same release: restored and journal removed
        app2 = ts.FakeApp()
        app2.prefs_i[901] = 214
        ts.dynamic.FACTORY["app"] = lambda: app2
        s2 = SolidWorksSession(cfg.Settings())
        s2.restore_path = journal
        with coord.BatchLock(coord.MemoryMutex):       # recovery needs the batch lock (CC-25)
            s2.start()
        self.assertEqual(app2.prefs_i[901], 203)
        self.assertFalse(journal.exists())

    def test_clean_close_removes_journal(self):
        pythoncom.RUNNING.clear()
        app = ts.FakeApp()
        s = ts.session(app, step_ap=214)
        s.prepare(resolve_input("sldprt"), resolve_output("step"))
        s.close()
        self.assertEqual(app.prefs_i[901], 203)
        self.assertFalse(s._journal().exists())


class StepAp(Tmp):
    """CC-19: SOLIDWORKS Save As accepts AP203 or AP214 only; 242 crashed the export."""

    def test_saved_242_never_reaches_solidworks(self):
        pythoncom.RUNNING.clear()
        app = ts.FakeApp()
        s = ts.session(app)
        s.s.step_ap = 242                     # as if loaded by an old build, unchecked
        s.prepare(resolve_input("sldprt"), resolve_output("step"))
        self.assertEqual(app.prefs_i[901], 214)
        s.close()

    def test_242_is_not_offered(self):
        self.assertEqual(cfg.from_dict({"step_ap": 242}).step_ap, 214)
        html = (Path(server.STATIC) / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('data-v="242"', html)


class SheetAttribution(Tmp):
    """CC-12: a previous drawing's sheets are not claimed by the next one.
    Since v1.2.0 each job's outputs are exactly the files in its own staging
    folder, so no folder comparison is needed (see test_manifest)."""

    def test_session_no_longer_guesses_outputs(self):
        self.assertFalse(hasattr(SolidWorksSession, "_sheet_files"))
        self.assertFalse(hasattr(SolidWorksSession, "_outputs"))


class LiveServer(Tmp):
    """CC-13, CC-14, CC-18 against the real handler on a loopback port."""

    def setUp(self):
        super().setUp()
        server.Handler.state = server.AppState(cfg.Settings())
        server.Handler.token = "T0K"
        server.Handler.csp = server._csp()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = server.Handler.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def req(self, method, path, body=None, headers=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.putrequest(method, path, skip_host=True)
        c.putheader("Host", host or f"127.0.0.1:{self.port}")
        for k, v in (headers or {}).items():
            c.putheader(k, v)
        data = json.dumps(body).encode() if body is not None else b""
        if method == "POST":
            c.putheader("Content-Length", str(len(data)))
        c.endheaders(data if method == "POST" else None)
        r = c.getresponse()
        out = (r.status, dict(r.getheaders()), r.read())
        c.close()
        return out

    def test_foreign_host_rejected(self):
        self.assertEqual(self.req("GET", "/", host=f"evil.example:{self.port}")[0], 421)
        self.assertEqual(self.req("POST", "/api/ping", {}, {"X-Token": "T0K"},
                                  host=f"evil.example:{self.port}")[0], 421)
        self.assertEqual(self.req("GET", "/", host=f"localhost:{self.port}")[0], 200)

    def test_security_headers(self):
        _, h, _ = self.req("GET", "/")
        self.assertEqual(h.get("X-Frame-Options"), "DENY")
        self.assertEqual(h.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("frame-ancestors 'none'", h.get("Content-Security-Policy", ""))
        self.assertIn("'sha256-", h.get("Content-Security-Policy", ""))

    def test_token_still_required(self):
        self.assertEqual(self.req("POST", "/api/ping", {})[0], 403)
        self.assertEqual(self.req("POST", "/api/ping", {}, {"X-Token": "T0K"})[0], 200)

    def test_oversized_and_negative_bodies_refused(self):
        for n in ("99999999999", "-1"):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            c.putrequest("POST", "/api/ping", skip_host=True)
            c.putheader("Host", f"127.0.0.1:{self.port}")
            c.putheader("X-Token", "T0K")
            c.putheader("Content-Length", n)
            c.endheaders()
            self.assertEqual(c.getresponse().status, 413)
            c.close()

    def test_retry_without_a_row_number_does_not_start_a_run(self):
        for body in ({}, {"index": None}, {"index": True}, {"index": "1"}):
            self.assertEqual(self.req("POST", "/api/retry", body, {"X-Token": "T0K"})[0], 400)
        self.assertEqual(server.Handler.state.phase, "idle")

    def test_open_ignores_a_path_from_the_page(self):
        status, _, body = self.req("POST", "/api/open", {"path": "/etc/passwd"}, {"X-Token": "T0K"})
        self.assertEqual(status, 400)
        self.assertIn(b"Nothing to open", body)


if __name__ == "__main__":
    unittest.main()
