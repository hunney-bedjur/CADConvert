"""Regression tests for review A3 (CC-32 to CC-45), v1.2.1.

Each class replaces the PoC of the finding named beside it (F-nn in review A3,
a review report kept outside this repository). P-14 is in test_packaging.py. No
SOLIDWORKS or Windows needed; the Windows-only checks are skipped elsewhere.
"""
import ast
import http.client
import json
import logging
import os
import random
import re
import signal
import subprocess
import sys
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "stubs"))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

import test_session as ts  # noqa: E402
from cadconvert import cli, coord, fsutil, output_txn  # noqa: E402
from cadconvert import config as cfg  # noqa: E402
from cadconvert import engine as engine_mod  # noqa: E402
from cadconvert.engine import NOTE_UNRECORDED, Engine  # noqa: E402
from cadconvert.formats import resolve_input, resolve_output  # noqa: E402
from cadconvert.manifest import MANIFEST_NAME, Manifest  # noqa: E402
from cadconvert.output_txn import CommitError  # noqa: E402
from cadconvert.scanner import STATUS_DONE, STATUS_SKIPPED  # noqa: E402
from cadconvert.sw_session import JournalError, SolidWorksSession  # noqa: E402
from cadconvert.ui import server  # noqa: E402
from test_a2_regressions import Tmp, mem_lock, sw_factory  # noqa: E402
from test_engine import FakeSession, make_tree  # noqa: E402

PLANTED = ("import os\n"
           "open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'PWNED'), 'w').write('x')\n")


# ---------------------------------------------------------------- CC-32, F-01
class LauncherImportPath(Tmp):
    """A json.py in the working folder must not run (PoC F-01)."""

    def plant(self):
        drop = self.d / "supplier"
        drop.mkdir()
        (drop / "json.py").write_text(PLANTED)
        (drop / "bracket.step").write_text("x")
        return drop

    def run_from(self, cwd, argv, **env):
        e = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        e.update(env, APPDATA=str(self.d / "appdata"), PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run([sys.executable, *argv], cwd=cwd, env=e, capture_output=True,
                              text=True, timeout=60)

    def test_script_launcher_ignores_the_working_folder(self):
        drop = self.plant()
        r = self.run_from(drop, [str(ROOT / "run_cadconvert.py"), "--src", ".", "--dst", "out",
                                 "--from", "step", "--to", "sldprt", "--dry-run"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("bracket.step", r.stdout)
        self.assertFalse((drop / "PWNED").exists())

    def test_dash_m_drops_the_working_folder(self):
        drop = self.plant()
        r = self.run_from(drop, ["-m", "cadconvert", "--version"], PYTHONPATH=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse((drop / "PWNED").exists())

    def test_batch_file_runs_python_checks_only_from_its_own_folder(self):
        text = (ROOT / "run_cadconvert.bat").read_text(encoding="utf-8")
        region = text[text.index('pushd "%HERE%"'):text.index(":checked")]
        rest = text.replace(region, "")
        code = [ln.strip() for ln in text.splitlines() if not ln.strip().lower().startswith("rem")]
        python_calls = [ln for ln in code if re.search(r"(%PY%|python|py -3) -(c|m) ", ln)]
        self.assertTrue(python_calls)
        for ln in python_calls:
            self.assertIn(ln, region, f"runs outside the launcher's folder: {ln}")
        self.assertFalse([ln for ln in rest.splitlines() if re.search(r" -(c|m) ", ln)
                          and not ln.strip().lower().startswith("rem")])
        self.assertNotIn("-m cadconvert", text)
        self.assertNotIn("PYTHONPATH", text)


# ---------------------------------------------------------------- CC-33, F-02
class SheetNameCollision(Tmp):
    """`Frame` sheet `Weld-Detail` and `Frame-Weld` sheet `Detail` (PoC F-02)."""

    def setUp(self):
        super().setUp()
        make_tree(self.d / "src", ["Frame.slddrw", "Frame-Weld.slddrw"])
        self.app = ts.FakeApp()
        self.app.sheet_names = ["Weld-Detail", "Detail"]
        orig = ts.FakeExt.SaveAs

        def save_as(ext, path, *a):                   # stand-in: record the producer
            ok = orig(ext, path, *a)
            if ok:
                Path(path).write_text(f"{Path(ext.model.path).name} / {ext.model.active}")
            return ok
        p = mock.patch.object(ts.FakeExt, "SaveAs", save_as)
        p.start()
        self.addCleanup(p.stop)

    def run_once(self, existing):
        s = self.settings(source_format="slddrw", target_format="dxf",
                          dxf_sheets=cfg.DXF_SEPARATE, existing=existing, write_report=False)
        e = Engine(s, session_factory=sw_factory(self.app, self.d / "restore.json"),
                   batch_lock=mem_lock)
        return {j.source.name: j for j in e.run(e.build_plan()).jobs}

    def check(self, jobs):
        a, b = (set(jobs[n].outputs) for n in ("Frame.slddrw", "Frame-Weld.slddrw"))
        self.assertFalse(a & b)
        for name, j in jobs.items():
            self.assertEqual(j.status, STATUS_DONE, j.message)
            for out in j.outputs:
                self.assertTrue(out.read_text().startswith(name), (out, out.read_text()))

    def test_replace_never_lands_on_another_drawings_sheet(self):
        jobs = self.run_once(cfg.EXISTING_OVERWRITE)
        self.check(jobs)
        frame = jobs["Frame.slddrw"]
        self.assertIn("Frame-Weld-Detail (2).dxf", [p.name for p in frame.outputs])
        self.assertIn("is another file's output", frame.message)
        again = self.run_once(cfg.EXISTING_OVERWRITE)          # names are stable
        self.check(again)
        self.assertEqual(sorted(again["Frame.slddrw"].outputs), sorted(frame.outputs))

    def test_skip_converts_both_instead_of_failing_one(self):
        self.check(self.run_once(cfg.EXISTING_SKIP))
        second = self.run_once(cfg.EXISTING_SKIP)
        self.assertEqual({j.status for j in second.values()}, {STATUS_SKIPPED})


# ---------------------------------------------------------------- CC-34, F-03
class RecordDurablePerCommit(Tmp):
    """Each committed job is on disk before the next file starts."""

    def test_commit_is_recorded_before_the_next_file(self):
        make_tree(self.d / "src", ["a.sldprt", "b.sldprt", "c.sldprt"])
        seen = []

        def progress(i, total, job):
            if job.status == "running" and i > 1:
                m = Manifest.load(self.d / "dst")
                seen.append(len(m.entries))
        with mock.patch.object(engine_mod, "MANIFEST_FLUSH_S", 1e9):   # no full rewrite mid-run
            e = Engine(self.settings(write_report=False), session_factory=FakeSession,
                       batch_lock=mem_lock)
            e.run(e.build_plan(), progress=progress)
        self.assertEqual(seen, [1, 2])

    def test_a_cut_off_last_pending_line_is_ignored(self):
        make_tree(self.d / "src", ["a.sldprt"])
        e = Engine(self.settings(write_report=False), session_factory=FakeSession, batch_lock=mem_lock)
        e.run(e.build_plan())
        m = Manifest.load(self.d / "dst")
        m.record(self.d / "src" / "b.sldprt", "step", self.d / "dst" / "b.step", [])
        m.append(next(k for k in m.entries if "b.sldprt" in k))
        with open(m.pending_path, "a", encoding="utf-8") as fh:
            fh.write('{"key": "x|step", "entry": {"tar')        # killed mid-write
        again = Manifest.load(self.d / "dst")
        self.assertEqual((again.problem, len(again.entries)), ("", 2))
        again.save()
        self.assertFalse(again.pending_path.exists())


@unittest.skipIf(os.name == "nt", "SIGINT to a child process is POSIX-only here; see EXPERIMENTS E-9")
class CtrlCFinishesTheFile(Tmp):
    """The window's server, demo session, Ctrl+C during a batch (PoC F-03)."""

    def api(self, port, tok, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("POST" if body is not None else "GET", path,
                  body=json.dumps(body) if body is not None else None,
                  headers={"Host": f"127.0.0.1:{port}", "X-Token": tok,
                           "Content-Type": "application/json"})
        return json.loads(c.getresponse().read())

    def test_ctrl_c_waits_for_the_current_file_and_its_record(self):
        src, dst = self.d / "src", self.d / "dst"
        make_tree(src, [f"{n}.sldprt" for n in "abcdef"])
        dst.mkdir()
        env = {**os.environ, "APPDATA": str(self.d / "appdata"), "CADCONVERT_DEMO": "1",
               "PYTHONDONTWRITEBYTECODE": "1"}
        port, tok = random.randint(20000, 40000), "tok" + str(random.randint(10**6, 10**7))
        p = subprocess.Popen([sys.executable, "-m", "cadconvert.ui.server", "--no-window",
                              "--port", str(port), "--token", tok],
                             cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        deadline = time.monotonic() + 15
        while True:
            try:
                self.api(port, tok, "/api/ping", {})
                break
            except OSError:
                if time.monotonic() > deadline:
                    self.fail(p.communicate(timeout=5)[0])
                time.sleep(0.1)
        self.api(port, tok, "/api/settings", {"source_dir": str(src), "dest_dir": str(dst),
                                              "source_format": "sldprt", "target_format": "step",
                                              "write_report": False})
        self.api(port, tok, "/api/run", {})
        while not list(dst.glob("*.step")):
            time.sleep(0.05)
        p.send_signal(signal.SIGINT)
        out = p.communicate(timeout=30)[0]
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("Stopping after the current file", out)
        outputs = sorted(x.name for x in dst.glob("*.step"))
        m = Manifest.load(dst)
        recorded = sorted(o for e in m.entries.values() for o in e.outputs)
        self.assertTrue(outputs)
        self.assertEqual(recorded, outputs)
        self.assertEqual([x for x in dst.iterdir() if x.name.startswith(output_txn.STAGE_PREFIX)], [])


# ---------------------------------------------------------------- CC-35, F-04
class UnrecordedSheets(Tmp):
    """Per-sheet outputs the record does not hold (PoC F-04)."""

    def setUp(self):
        super().setUp()
        make_tree(self.d / "src", ["frame.slddrw", "base.slddrw"])
        self.app = ts.FakeApp()

    def run_once(self, existing=cfg.EXISTING_SKIP):
        s = self.settings(source_format="slddrw", target_format="dxf",
                          dxf_sheets=cfg.DXF_SEPARATE, existing=existing, write_report=False)
        e = Engine(s, session_factory=sw_factory(self.app, self.d / "restore.json"),
                   batch_lock=mem_lock)
        sm = e.run(e.build_plan())
        saves = sum(1 for c in self.app.log if c[0] == "SaveAs")
        self.app.log.clear()
        return sm, saves

    def test_unreadable_record_adopts_the_sheet_files(self):
        self.run_once()
        (self.d / "dst" / MANIFEST_NAME).write_text('{"version": 1, "entries": {')
        for _ in range(2):                                         # runs 3 and 4 of the PoC
            sm, saves = self.run_once()
            self.assertEqual((sm.done, sm.skipped, sm.failed, saves), (0, 2, 0, 0))
        self.assertTrue(sm.manifest_note == "" or "could not be used" in sm.manifest_note)

    def test_entry_missing_from_record_is_skipped_with_the_note(self):
        self.run_once()
        m = Manifest.load(self.d / "dst")
        key = next(k for k in m.entries if "frame.slddrw" in k)
        del m.entries[key]
        m.save()
        sm, saves = self.run_once()
        frame = next(j for j in sm.jobs if j.source.name == "frame.slddrw")
        self.assertEqual((frame.status, frame.note, saves), (STATUS_SKIPPED, NOTE_UNRECORDED, 0))
        self.assertTrue(all(p.name.startswith("frame-") for p in frame.outputs) and frame.outputs)

    def test_each_sheet_file_goes_to_the_longest_matching_drawing(self):
        make_tree(self.d / "src", ["frame-weld.slddrw"])
        self.d.joinpath("dst").mkdir()
        for name in ("frame-Sheet1.dxf", "frame-weld-Sheet1.dxf"):
            (self.d / "dst" / name).write_text("v1.1.0 sheet")
        s = self.settings(source_format="slddrw", target_format="dxf", dxf_sheets=cfg.DXF_SEPARATE)
        e = Engine(s, session_factory=FakeSession, batch_lock=mem_lock)
        claims = e.sheet_claims(e.build_plan(), Manifest(self.d / "dst"))
        by = {Path(k).name: [p.name for p in v] for k, v in claims.items()}
        self.assertEqual(by, {"frame.slddrw": ["frame-Sheet1.dxf"],
                              "frame-weld.slddrw": ["frame-weld-Sheet1.dxf"]})


# ---------------------------------------------------------------- CC-36, F-05
class CliRefusesBadValues(Tmp):
    """Invalid values exit 2 and change nothing (PoC F-05)."""

    def test_bad_values_exit_2_and_leave_settings_alone(self):
        make_tree(self.d / "src", ["housing.sldprt", "bracket.step"])
        sp = cfg.settings_path()
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps({"prog_id": "SldWorks.Application.34"}))
        before = sp.read_text()
        base = ["--src", str(self.d / "src"), "--dst", str(self.d / "dst"), "--dry-run"]
        cases = (["--from", "stepp", "--to", "x_t"], ["--from", "step", "--to", "x_tt"],
                 ["--from", "step", "--to", "x_t", "--prog-id", "WScript.Shell"],
                 ["--from", "step", "--to", "x_t", "--restart-every", "-5"],
                 ["--from", "step", "--to", "x_t", "--prog-id", "SldWorks.Applicaton.34",
                  "--save-defaults"])
        try:
            for args in cases:
                self.assertEqual(cli.main(base + args), cli.EXIT_USAGE, args)
                self.assertEqual(sp.read_text(), before, args)
        finally:
            for h in list(logging.getLogger("cadconvert").handlers):
                h.close()
                logging.getLogger("cadconvert").removeHandler(h)

    def test_the_message_names_the_flag(self):
        args = cli.build_parser().parse_args(["--from", "stepp"])
        with self.assertRaises(cli.UsageError) as cm:
            cli.apply_args(cfg.Settings(), args)
        self.assertIn("--from", str(cm.exception))


# ---------------------------------------------------------------- CC-37, F-06
class SourceReachedByAnotherPath(Tmp):
    """The record follows the file, not the path (PoC F-06)."""

    def run_once(self, src):
        s = self.settings(source_dir=str(src), write_report=False)
        e = Engine(s, session_factory=FakeSession, batch_lock=mem_lock)
        return e.run(e.build_plan())

    def test_same_folder_through_a_link_is_skipped(self):
        share = self.d / "share" / "Vendor"
        make_tree(share, ["bracket.sldprt", "housing.sldprt", "sub/plate.sldprt"])
        alias = self.d / "Z_drive"
        try:
            alias.symlink_to(self.d / "share", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links not available")
        self.run_once(share)
        sm = self.run_once(alias / "Vendor")
        self.assertEqual((sm.done, sm.skipped), (0, 3))
        self.assertEqual(sorted(p.name for p in (self.d / "dst").rglob("*.step")),
                         ["bracket.step", "housing.step", "plate.step"])
        self.assertEqual(len(Manifest.load(self.d / "dst").entries), 3)

    def test_a_record_whose_source_and_outputs_are_gone_is_retired(self):
        src = self.d / "src"
        make_tree(src, ["a.sldprt", "b.sldprt"])
        self.run_once(src)
        (src / "b.sldprt").unlink()
        (self.d / "dst" / "b.step").unlink()
        self.run_once(src)
        keys = list(Manifest.load(self.d / "dst").entries)
        self.assertEqual([Path(k.rpartition("|")[0]).name for k in keys], ["a.sldprt"])

    def test_a_gone_source_whose_output_remains_keeps_its_name(self):
        src = self.d / "src"
        make_tree(src, ["a.sldprt", "b.sldprt"])
        self.run_once(src)
        (src / "b.sldprt").unlink()
        self.run_once(src)
        self.assertEqual(len(Manifest.load(self.d / "dst").entries), 2)


# ---------------------------------------------------------------- CC-38, F-08
class NoFolderWorkUnderTheLock(Tmp):
    """Planning a run and answering a poll do no file I/O under the lock."""

    def setUp(self):
        super().setUp()
        os.environ["CADCONVERT_DEMO"] = "1"
        self.addCleanup(os.environ.pop, "CADCONVERT_DEMO", None)
        make_tree(self.d / "src", [f"p{i}.sldprt" for i in range(50)])
        self.st = server.AppState(self.settings())
        self.st.refresh()

    def test_poll_makes_no_stat_call(self):
        calls = []
        real = os.stat

        def counting(*a, **k):
            calls.append(a)
            return real(*a, **k)
        with mock.patch.object(os, "stat", counting):
            snap = self.st.snapshot()
        self.assertEqual(len(snap["rows"]), 50)
        self.assertEqual(calls, [])

    def test_state_answers_while_convert_reads_the_folder(self):
        entered, release = threading.Event(), threading.Event()
        walker = self.st.walker

        def slow(src, recursive, dest):
            entered.set()
            release.wait(10)
            return walker(src, recursive, dest)
        self.st.walker = slow
        t = threading.Thread(target=self.st.start_run)
        t.start()
        self.assertTrue(entered.wait(10))
        t0 = time.monotonic()
        self.st.snapshot()
        self.assertLess(time.monotonic() - t0, 1.0)
        release.set()
        t.join(10)
        self.st.stop()                                   # stops after the current file
        self.assertTrue(self.st.join_worker(30))
        self.assertIn(self.st.phase, ("done", "stopped"))


# ---------------------------------------------------------------- CC-39/40, F-09, F-10
class PreferenceJournal(Tmp):
    def session(self, app, journal, **kw):
        ts.dynamic.FACTORY["app"] = lambda: app
        s = SolidWorksSession(cfg.Settings(**kw))
        s.restore_path = journal
        s.SETTLE_SECONDS = 0
        s.start()
        s.consts.values.update(ts.PREFS)
        return s

    def test_unrecordable_originals_stop_before_any_change(self):          # CC-39
        blocker = self.d / "a_file"
        blocker.write_text("x")
        app = ts.FakeApp()
        before = dict(app.prefs_i)
        with coord.BatchLock(coord.MemoryMutex):
            s = self.session(app, blocker / "restore.json", step_ap=214)
            with self.assertRaises(JournalError):
                s.prepare(resolve_input("sldprt"), resolve_output("step"))
        self.assertEqual(app.prefs_i, before)

    def test_engine_reports_the_journal_failure(self):                     # CC-39
        make_tree(self.d / "src", ["a.sldprt"])
        blocker = self.d / "a_file"
        blocker.write_text("x")
        e = Engine(self.settings(step_ap=214), batch_lock=mem_lock,
                   session_factory=sw_factory(ts.FakeApp(), blocker / "restore.json"))
        sm = e.run(e.build_plan())
        self.assertIn("could not record", sm.pref_title)
        self.assertIn("could not be recorded first", sm.jobs[0].message)

    def test_another_releases_journal_is_kept_until_that_release(self):     # CC-40
        j = self.d / "restore.json"
        app = ts.FakeApp()
        with coord.BatchLock(coord.MemoryMutex):
            s = self.session(app, j, step_ap=214)
            s.prepare(resolve_input("sldprt"), resolve_output("step"))      # revision 33, then a crash
            with mock.patch.object(ts.FakeApp, "RevisionNumber", property(lambda self: "34.0.0")):
                self.session(app, j)
            self.assertTrue(j.exists())
            self.assertIn('"33"', j.read_text())
            self.assertEqual(app.prefs_i[901], 214)
            self.session(app, j)                                            # revision 33 again
        self.assertEqual(app.prefs_i[901], 203)
        self.assertFalse(j.exists())

    def test_journal_written_by_v1_2_0_is_still_applied(self):
        j = self.d / "restore.json"
        j.write_text(json.dumps({"revision": "33", "prefs": [["int", 901, 203, "swStepAP"]]}))
        app = ts.FakeApp()
        app.prefs_i[901] = 214
        with coord.BatchLock(coord.MemoryMutex):
            self.session(app, j)
        self.assertEqual(app.prefs_i[901], 203)
        self.assertFalse(j.exists())


# ---------------------------------------------------------------- CC-41, F-11
class NamesWithinOneSecond(Tmp):
    def test_two_reports_in_one_second(self):
        make_tree(self.d / "src", ["a.sldprt", "b.sldprt"])
        fixed = datetime(2026, 11, 26, 9, 0, 0)
        # The report stamp comes from fsutil.stamp() since v1.2.2 (CC-50)
        with mock.patch.object(fsutil, "datetime", mock.Mock(now=lambda: fixed)):
            reports = []
            for _ in range(2):
                e = Engine(self.settings(), session_factory=FakeSession, batch_lock=mem_lock)
                reports.append(e.run(e.build_plan()).report)
        self.assertEqual([r.name for r in reports], ["CADConvert_report_20261126-090000.csv",
                                                     "CADConvert_report_20261126-090000-2.csv"])
        self.assertIn("done", reports[0].read_text(encoding="utf-8-sig"))

    def test_two_set_asides_in_one_second(self):
        d = self.d / "dst"
        d.mkdir()
        names = []
        with mock.patch.object(fsutil, "stamp", lambda: "20261126-090000"):
            import cadconvert.manifest as mm
            with mock.patch.object(mm, "stamp", lambda: "20261126-090000"):
                for text in ("FIRST", "SECOND"):
                    (d / MANIFEST_NAME).write_text(text)
                    names.append(Manifest.load(d).set_aside())
        self.assertNotEqual(names[0], names[1])
        self.assertEqual(sorted(p.read_text() for p in names), ["FIRST", "SECOND"])


# ---------------------------------------------------------------- CC-42, F-12
class NoClobberMove(Tmp):
    def test_move_refuses_an_existing_name(self):
        a, b = self.d / "a", self.d / "b"
        a.write_text("ours")
        b.write_text("theirs")
        with self.assertRaises(FileExistsError):
            output_txn.move_no_clobber(a, b)
        self.assertEqual((a.read_text(), b.read_text()), ("ours", "theirs"))

    def test_file_created_after_the_check_is_not_overwritten(self):
        dest = self.d / "dst"
        dest.mkdir()
        stage = output_txn.make_stage(dest)
        (stage / "a.step").write_text("converted by CAD Convert")
        name = "rename" if os.name == "nt" else "link"
        real = getattr(os, name)

        def racing(src, dst, *a, **k):        # another program saves just before the move
            if Path(dst).name == "a.step" and not Path(dst).exists():
                Path(dst).write_text("saved by another program")
            return real(src, dst, *a, **k)
        with mock.patch.object(output_txn.os, name, racing):
            with self.assertRaises(CommitError):
                output_txn.commit(output_txn.produced(stage), dest, stage, replace=False)
        self.assertEqual((dest / "a.step").read_text(), "saved by another program")


# ---------------------------------------------------------------- CC-43, F-13
class LogRotation(Tmp):
    def test_log_stays_bounded(self):
        with mock.patch.object(cli, "LOG_MAX_BYTES", 2000), mock.patch.object(cli, "LOG_BACKUPS", 2):
            path = cli.setup_logging(verbose=False)
        lg = logging.getLogger("cadconvert")
        try:
            console = [h for h in lg.handlers if not hasattr(h, "baseFilename")]
            for h in console:
                lg.removeHandler(h)
            for i in range(500):
                lg.debug("COM call number %d with a long enough line to fill the file", i)
        finally:
            for h in list(lg.handlers):
                h.close()
                lg.removeHandler(h)
        self.assertLessEqual(path.stat().st_size, 2000)
        self.assertTrue(path.with_name(path.name + ".1").exists())
        self.assertFalse(path.with_name(path.name + ".3").exists())


# ---------------------------------------------------------------- CC-44, F-14
class GenericCodeStandard(unittest.TestCase):
    PACKAGE = ROOT / "cadconvert"

    def test_no_call_site_compares_format_keys(self):
        pat = re.compile(r"\.key\s*(==|in\s*\()")
        hits = [f"{p.relative_to(ROOT)}:{n}" for p in self.PACKAGE.rglob("*.py") if p.name != "formats.py"
                for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
                if pat.search(line)]
        self.assertEqual(hits, [])

    def test_imports_come_before_definitions(self):
        for p in self.PACKAGE.rglob("*.py"):
            seen_def = False
            for node in ast.parse(p.read_text(encoding="utf-8")).body:
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                    seen_def = True
                elif isinstance(node, (ast.Import, ast.ImportFrom)) and seen_def:
                    self.fail(f"{p.relative_to(ROOT)}:{node.lineno}: import after a definition")

    def test_settings_example_lists_every_key(self):
        example = json.loads((ROOT / "settings.example.json").read_text(encoding="utf-8"))
        self.assertEqual(set(example), set(cfg.Settings.__dataclass_fields__))
        self.assertEqual(cfg.from_dict(example), cfg.from_dict({**example}))
        reset = []
        cfg.from_dict(example, reset)
        self.assertEqual(reset, [])


# ---------------------------------------------------------------- CC-45, F-15
class HiddenStage(Tmp):
    def test_stage_folder_is_hidden(self):
        with mock.patch.object(output_txn, "hide") as hide:
            stage = output_txn.make_stage(self.d)
        hide.assert_called_once_with(stage)

    @unittest.skipUnless(os.name == "nt", "Windows file attributes")
    def test_hidden_attribute_on_windows(self):
        import ctypes
        stage = output_txn.make_stage(self.d)
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(stage))
        self.assertTrue(attrs & 0x2)


if __name__ == "__main__":
    unittest.main()
