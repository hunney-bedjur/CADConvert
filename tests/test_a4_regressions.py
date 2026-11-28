"""Regression tests for review A4 (CC-46 to CC-51, P-15), v1.2.2.

Each class replaces the PoC of the finding named beside it (F-nn in review A4,
a review report kept outside this repository). P-14 (hash locks) stays in
test_packaging.py and check_locks.py. No SOLIDWORKS needed. The destination
lock runs for real: flock(2) on Linux, CreateFileW with share mode 0 on the
Windows CI runner.
"""
import csv
import os
import re
import signal
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "stubs"))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

from cadconvert import __version__, cli, coord, output_txn, sw_session  # noqa: E402
from cadconvert import config as cfg  # noqa: E402
from cadconvert.engine import NOTE_UNRECORDED, Engine  # noqa: E402
from cadconvert.manifest import MANIFEST_NAME, Manifest  # noqa: E402
from cadconvert.scanner import STATUS_FAILED, STATUS_SKIPPED  # noqa: E402
from cadconvert.ui import desktop, server  # noqa: E402
from test_a2_regressions import Tmp, mem_lock  # noqa: E402
from test_engine import FakeSession, make_tree  # noqa: E402


class FreeMutex:
    """A batch mutex nobody else shares: another computer's view (CC-46)."""
    existed = False

    def __init__(self, name):
        self.name = name

    def try_acquire(self):
        return coord.ACQUIRED

    def release(self):
        pass

    def close(self):
        pass


def other_computer_lock():
    return coord.BatchLock(FreeMutex)


def write_report(dest, rows, to="step", status="done", name="CADConvert_report_20261101-120000.csv"):
    """A CSV report in the v1.1.x-v1.2.x layout; rows are (source, output or [outputs])."""
    dest.mkdir(parents=True, exist_ok=True)
    with (dest / name).open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["source", "from", "to", "status", "document", "output", "seconds", "message"])
        for src, out in rows:
            outs = "; ".join(map(str, out)) if isinstance(out, (list, tuple)) else str(out)
            w.writerow([str(src), "sldprt", to, status, "part", outs, "1.0", ""])


# ---------------------------------------------------------------- CC-46, F-01
class DestinationLock(Tmp):
    """Two batches into one destination (PoC poc_shared_dest.py)."""

    def setUp(self):
        super().setUp()
        self.src, self.dst = self.d / "src", self.d / "dst"
        make_tree(self.src, ["a1.sldprt", "a2.sldprt"])
        self.dst.mkdir()

    def engine(self, factory=FakeSession, batch_lock=other_computer_lock, **kw):
        s = self.settings(write_report=False, **kw)
        return Engine(s, session_factory=factory, batch_lock=batch_lock)

    def test_second_batch_is_refused_and_leaves_the_first_ones_staging_alone(self):
        live = self.dst / f"{output_txn.STAGE_PREFIX}99999"       # the other computer's file in progress
        live.mkdir()
        (live / "part.step").write_text("being saved")
        started = []

        class S(FakeSession):
            def start(self):
                started.append(1)
                return super().start()
        with coord.DestinationLock(self.dst):
            e = self.engine(S)
            with self.assertRaises(coord.DestinationBusy):
                e.run(e.build_plan())
        self.assertTrue((live / "part.step").is_file())
        self.assertEqual((started, sorted(p.name for p in self.dst.glob("*.step"))), ([], []))
        self.assertFalse((self.dst / MANIFEST_NAME).exists())

    def test_lock_is_held_for_the_whole_batch_and_released_after(self):
        dst, seen = self.dst, []

        class S(FakeSession):
            def convert(self, *a):
                try:
                    with coord.DestinationLock(dst):
                        seen.append("free")
                except coord.DestinationBusy:
                    seen.append("held")
                return super().convert(*a)
        e = self.engine(S)
        s = e.run(e.build_plan())
        self.assertEqual((s.done, seen), (2, ["held", "held"]))
        self.assertFalse((self.dst / coord.DEST_LOCK_NAME).exists())
        with coord.DestinationLock(self.dst):                  # free again
            pass

    def test_lock_held_by_another_process(self):
        holder = subprocess.Popen(
            [sys.executable, "-I", "-c",
             "import sys; sys.path.insert(0, sys.argv[1]); from cadconvert import coord; "
             "l = coord.DestinationLock(sys.argv[2]); l.__enter__(); print('held', flush=True); "
             "sys.stdin.read(); l.__exit__(None, None, None)", str(ROOT), str(self.dst)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            e = self.engine()
            with self.assertRaises(coord.DestinationBusy):
                e.run(e.build_plan())
        finally:
            holder.communicate("", timeout=30)
        e = self.engine()
        self.assertEqual(e.run(e.build_plan()).done, 2)

    def test_window_says_another_batch_writes_there(self):
        st = server.AppState(self.settings(write_report=False))
        st.refresh()
        with mock.patch.dict(os.environ, {"CADCONVERT_DEMO": "1"}), coord.DestinationLock(self.dst):
            st.start_run()
            st.join_worker()
        snap = st.snapshot()
        self.assertEqual((snap["phase"], snap["error"]["title"]), ("idle", coord.DEST_BUSY_MESSAGE))
        self.assertEqual(list(self.dst.glob("*.step")), [])

    def test_window_names_an_unwritable_destination(self):
        blocker = self.d / "a-file"
        blocker.write_text("not a folder")
        st = server.AppState(self.settings(dest_dir=str(blocker / "out"), write_report=False))
        st.refresh()
        with mock.patch.dict(os.environ, {"CADCONVERT_DEMO": "1"}):
            st.start_run()
            st.join_worker()
        self.assertEqual(st.snapshot()["error"]["title"], "The destination folder cannot be written to.")


# ---------------------------------------------------------------- CC-47, F-02
class AdoptionNeedsEvidence(Tmp):
    """A destination without a record (PoC poc_adopt.py)."""

    def test_supplier_file_is_not_adopted_and_stays_in_the_scan(self):
        folder = self.d / "delivery"
        make_tree(folder, ["bracket.sldprt", "housing.sldprt"])
        (folder / "bracket.step").write_text("supplier's STEP")
        st = server.AppState(self.settings(source_dir=str(folder), dest_dir=str(folder),
                                           write_report=False))
        st.refresh()
        before = {r["file"]: r["message"] for r in st.snapshot()["rows"]}
        with mock.patch.dict(os.environ, {"CADCONVERT_DEMO": "1"}):
            st.start_run()
            st.join_worker()
        after = {r["file"]: (r["tag"], r["message"]) for r in st.snapshot()["rows"]}
        self.assertEqual(before["bracket.sldprt"], NOTE_UNRECORDED)
        self.assertEqual(after["bracket.sldprt"], ("Skipped, exists", NOTE_UNRECORDED))   # run = preview
        self.assertEqual(after["housing.sldprt"][0], "Converted")
        self.assertEqual((folder / "bracket.step").read_text(), "supplier's STEP")
        m = Manifest.load(folder)
        self.assertIsNone(m.get(folder / "bracket.sldprt", "step"))
        st.s.source_format, st.s.target_format = "step", "x_t"
        st.refresh()
        self.assertEqual(st.snapshot()["detect"]["counts"].get("step"), 1)   # bracket.step is visible

    def engine(self, **kw):
        s = self.settings(write_report=False, **kw)
        return Engine(s, session_factory=FakeSession, batch_lock=mem_lock)

    def test_report_listed_output_is_adopted_and_preview_agrees(self):
        src, dst = self.d / "src", self.d / "dst"
        make_tree(src, ["bracket.sldprt"])
        dst.mkdir()
        (dst / "bracket.step").write_text("v1.1 output")
        write_report(dst, [(src / "bracket.sldprt", dst / "bracket.step")])
        e = self.engine()
        jobs = e.build_plan()
        preview = e.preview(jobs, Manifest.load(dst))
        self.assertEqual(preview[0], ("recorded", ""))
        self.assertFalse((dst / MANIFEST_NAME).exists())            # a scan writes nothing
        s = e.run(e.build_plan())
        self.assertEqual((s.adopted, s.jobs[0].status, s.jobs[0].note), (1, STATUS_SKIPPED, ""))
        self.assertTrue(Manifest.load(dst).get(src / "bracket.sldprt", "step").adopted)

    def test_rows_that_prove_nothing_are_not_evidence(self):
        src, dst = self.d / "src", self.d / "dst"
        make_tree(src, ["a.sldprt", "b.sldprt"])
        dst.mkdir()
        for n in ("a", "b"):
            (dst / f"{n}.step").write_text("?")
        write_report(dst, [(src / "a.sldprt", dst / "a.step")], status="failed", name="CADConvert_report_1.csv")
        write_report(dst, [(src / "b.sldprt", dst / "b.step")], to="iges", name="CADConvert_report_2.csv")
        (dst / "CADConvert_report_3.csv").write_bytes(b"\xff\xfe\x00garbage\x80")   # unreadable: passed over
        s = self.engine().run(self.engine().build_plan())
        self.assertEqual(s.adopted, 0)
        self.assertEqual({j.source.name: j.note for j in s.jobs},
                         {"a.sldprt": NOTE_UNRECORDED, "b.sldprt": NOTE_UNRECORDED})

    def test_sheet_files_need_evidence_too(self):
        src, dst = self.d / "src", self.d / "dst"
        make_tree(src, ["frame.slddrw"])
        dst.mkdir()
        (dst / "frame-Sheet1.dxf").write_text("v1.1 sheet")
        (dst / "frame-notes.dxf").write_text("supplier's file")
        write_report(dst, [(src / "frame.slddrw", [dst / "frame-Sheet1.dxf"])], to="dxf")
        e = self.engine(source_format="slddrw", target_format="dxf", dxf_sheets=cfg.DXF_SEPARATE)
        s = e.run(e.build_plan())
        self.assertEqual((s.adopted, s.jobs[0].status), (1, STATUS_SKIPPED))
        entry = Manifest.load(dst).get(src / "frame.slddrw", "dxf")
        self.assertEqual(entry.outputs, ["frame-Sheet1.dxf"])


# ---------------------------------------------------------------- CC-48, F-03
class CliCancelExitStatus(Tmp):
    """PoC poc_cli_cancel.py."""

    def test_ctrl_c_exits_130(self):
        make_tree(self.d / "src", ["p1.sldprt", "p2.sldprt", "p3.sldprt"])
        calls = []

        class StandIn(FakeSession):
            def convert(self, *a):
                calls.append(1)
                if len(calls) == 1:
                    # The handler cli.main installed, as Ctrl+C would call it. os.kill
                    # is not used: on Windows it terminates the process.
                    signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
                return super().convert(*a)
        old = signal.getsignal(signal.SIGINT)
        try:
            with mock.patch.object(sw_session, "SolidWorksSession", StandIn):
                rc = cli.main(["--src", str(self.d / "src"), "--dst", str(self.d / "dst"),
                               "--from", "sldprt", "--to", "step", "--no-report"])
        finally:
            signal.signal(signal.SIGINT, old)
        self.assertEqual((rc, len(calls)), (cli.EXIT_CANCELLED, 1))
        self.assertEqual(cli.EXIT_CANCELLED, 130)

    def test_exit_codes_are_in_help(self):
        text = " ".join(cli.build_parser().format_help().split())     # argparse wraps lines
        self.assertIn(f"{cli.EXIT_CANCELLED} stopped with Ctrl+C", text)


# ---------------------------------------------------------------- CC-49, F-05
class FolderWithAnOutputName(Tmp):
    """PoC poc_replace_dir.py."""

    def setUp(self):
        super().setUp()
        make_tree(self.d / "src", ["bracket.sldprt"])
        self.folder = self.d / "dst" / "bracket.step"
        self.folder.mkdir(parents=True)
        (self.folder / "rev-A.step").write_text("user's file")

    def test_replace_fails_the_row_and_moves_nothing(self):
        calls = []

        class S(FakeSession):
            def convert(self, *a):
                calls.append(a)
                return super().convert(*a)
        e = Engine(self.settings(existing=cfg.EXISTING_OVERWRITE, write_report=False),
                   session_factory=S, batch_lock=mem_lock)
        j = e.run(e.build_plan()).jobs[0]
        self.assertEqual(j.status, STATUS_FAILED)
        self.assertIn("folder named bracket.step", j.message)
        self.assertEqual(calls, [])
        self.assertEqual((self.folder / "rev-A.step").read_text(), "user's file")
        self.assertEqual([p for p in (self.d / "dst").iterdir()
                          if p.name.startswith(output_txn.STAGE_PREFIX)], [])

    def test_commit_never_parks_a_folder(self):
        stage = output_txn.make_stage(self.d / "dst")
        (stage / "bracket.step").write_text("new")
        with self.assertRaises(output_txn.CommitError) as cm:
            output_txn.commit([stage / "bracket.step"], self.d / "dst", stage, replace=True)
        self.assertIn("folder named bracket.step", str(cm.exception))
        self.assertTrue((self.folder / "rev-A.step").is_file())
        output_txn.discard(stage)
        self.assertFalse(stage.exists())                 # nothing parked, so nothing kept


# ---------------------------------------------------------------- CC-50, F-07
class SingleStampFormat(unittest.TestCase):
    def test_stamp_format_and_report_prefix_defined_once(self):
        texts = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / "cadconvert").rglob("*.py")}
        self.assertEqual([n for n, t in texts.items() if "%Y%m%d" in t], ["fsutil.py"])
        self.assertEqual(sum(t.count('"CADConvert_report_"') for t in texts.values()), 1)


# ---------------------------------------------------------------- CC-51, U-1
class NoCurrentFolderBrowser(Tmp):
    def test_windows_never_searches_path_for_the_browser(self):
        empty = self.d / "empty"
        empty.mkdir()
        env = {"ProgramFiles(x86)": str(empty), "ProgramFiles": str(empty), "LOCALAPPDATA": str(empty)}
        with mock.patch.object(desktop, "IS_WINDOWS", True), mock.patch.dict(os.environ, env), \
                mock.patch.object(desktop.shutil, "which", side_effect=AssertionError("which() used")):
            self.assertIsNone(desktop.app_window_command("http://127.0.0.1:1/", self.d / "profile"))


# ---------------------------------------------------------------- P-15, F-06
class ReadmeVersion(unittest.TestCase):
    def test_installer_names_in_readme_carry_this_version(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        names = re.findall(r"CADConvert_v(\d+\.\d+\.\d+)_Setup\.exe", readme)
        self.assertTrue(names)
        self.assertEqual(set(names), {__version__})

    def test_status_note_names_this_version(self):
        head = (ROOT / "README.md").read_text(encoding="utf-8").split("## Install")[0]
        self.assertIn(f"v{__version__}", head.split("Verification status")[1])


if __name__ == "__main__":
    unittest.main()
