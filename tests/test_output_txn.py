"""CC-20 and M1: the output transaction. Converted from PoC poc01 (runs 1 to 4).

A failure, an exception or Ctrl+C during a save leaves the destination as it
was: nothing at the final name, no staging folder, the previous output intact.
No SOLIDWORKS needed.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "stubs"))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import pythoncom  # noqa: E402  (stub)

import test_session as ts  # noqa: E402
from cadconvert import config as cfg  # noqa: E402
from cadconvert import coord, output_txn  # noqa: E402
from cadconvert.engine import Engine  # noqa: E402
from cadconvert.formats import resolve_input, resolve_output  # noqa: E402
from cadconvert.output_txn import STAGE_PREFIX, CommitError  # noqa: E402
from cadconvert.scanner import STATUS_DONE, STATUS_FAILED  # noqa: E402
from cadconvert.sw_session import ConversionError, SessionDead  # noqa: E402
from test_engine import FakeSession, make_tree  # noqa: E402

PARTIAL = "HALF A STEP FI"      # what a save that dies part-way leaves behind


def outputs_in(folder):
    """Files in `folder` other than the destination manifest (M2, v1.2.0)."""
    return sorted(p.name for p in folder.iterdir() if not p.name.startswith(".cadconvert-manifest"))


class PartialSession(FakeSession):
    """Writes part of the output at the path it is given, then fails the way
    named in `how`: a SOLIDWORKS error, a crash, or Ctrl+C."""
    how = "error"

    def convert(self, source, target, src, dst):
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_text(PARTIAL)
        if self.how == "error":
            raise ConversionError("Save failed: swGenericSaveError (code 1).")
        if self.how == "crash":
            raise SessionDead("SOLIDWORKS stopped responding during SaveAs (test).")
        raise KeyboardInterrupt


def lock():
    return coord.BatchLock(coord.MemoryMutex)


class Base(unittest.TestCase):
    def setUp(self):
        coord.MemoryMutex.reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        os.environ["APPDATA"] = str(self.d / "appdata")
        self.src, self.dst = self.d / "in", self.d / "out"
        make_tree(self.src, ["bracket.sldprt"])
        self.dst.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self, factory, **kw):
        s = cfg.Settings(source_dir=str(self.src), dest_dir=str(self.dst), source_format="sldprt",
                         target_format="step", write_report=False, **kw)
        return Engine(s, session_factory=factory, batch_lock=lock)

    def stages(self):
        return [p for p in self.dst.rglob("*") if p.name.startswith(STAGE_PREFIX)]


class FailedSave(Base):
    def run_partial(self, how, **kw):
        class S(PartialSession):
            pass
        S.how = how
        e = self.engine(S, **kw)
        return e.run(e.build_plan())

    def test_failed_save_leaves_nothing_at_final_name(self):          # poc01 runs 1-2
        for how in ("error", "crash"):
            with self.subTest(how=how):
                summary = self.run_partial(how)
                self.assertEqual(summary.jobs[0].status, STATUS_FAILED)
                self.assertFalse((self.dst / "bracket.step").exists())
                self.assertEqual(self.stages(), [])

    def test_failed_save_then_skip_converts_again(self):
        """v1.1.0: the partial file at the final name made the next Skip run
        report the file as converted."""
        self.run_partial("error")
        e = self.engine(FakeSession)
        s2 = e.run(e.build_plan())
        self.assertEqual((s2.done, s2.skipped), (1, 0))

    def test_keyboard_interrupt_leaves_destination_unchanged(self):   # poc01 run 4
        (self.dst / "bracket.step").write_text("LAST WEEK'S OUTPUT")
        with self.assertRaises(KeyboardInterrupt):
            self.run_partial("interrupt", existing=cfg.EXISTING_OVERWRITE)
        self.assertEqual((self.dst / "bracket.step").read_text(), "LAST WEEK'S OUTPUT")
        self.assertEqual(self.stages(), [])
        (self.dst / "bracket.step").unlink()                 # no previous output this time
        with self.assertRaises(KeyboardInterrupt):
            self.run_partial("interrupt")
        self.assertEqual(outputs_in(self.dst), [])

    def test_keep_both_failure_leaves_no_litter(self):                 # poc01 run 3
        (self.dst / "bracket.step").write_text("KEEP ME")
        summary = self.run_partial("error", existing=cfg.EXISTING_RENAME)
        self.assertEqual(summary.jobs[0].status, STATUS_FAILED)
        self.assertEqual(outputs_in(self.dst), ["bracket.step"])
        self.assertEqual((self.dst / "bracket.step").read_text(), "KEEP ME")


class Staging(Base):
    def test_save_goes_to_a_staging_folder_under_the_real_name(self):
        seen = {}

        class S(FakeSession):
            def convert(self, source, target, src, dst):
                seen["target"] = Path(target)
                return super().convert(source, target, src, dst)
        e = self.engine(S)
        summary = e.run(e.build_plan())
        self.assertEqual(summary.jobs[0].status, STATUS_DONE)
        self.assertEqual(seen["target"].name, "bracket.step")             # translator picks by extension
        self.assertTrue(seen["target"].parent.name.startswith(STAGE_PREFIX))
        self.assertEqual(seen["target"].parent.parent, self.dst)          # same folder: a rename, not a copy
        self.assertEqual(summary.jobs[0].outputs, [self.dst / "bracket.step"])
        self.assertEqual(self.stages(), [])

    def test_companion_files_are_committed_with_the_output(self):     # M1 step 3, E-7
        class S(FakeSession):
            def convert(self, source, target, src, dst):
                out = super().convert(source, target, src, dst)
                Path(target).with_suffix(".bin").write_text("buffers")
                return out
        e = self.engine(S)
        summary = e.run(e.build_plan())
        self.assertEqual(sorted(p.name for p in summary.jobs[0].outputs),
                         ["bracket.bin", "bracket.step"])
        self.assertEqual(summary.jobs[0].target, self.dst / "bracket.step")

    def test_nothing_written_is_a_failure(self):
        class S(FakeSession):
            def convert(self, source, target, src, dst):
                return "part", ""
        e = self.engine(S)
        summary = e.run(e.build_plan())
        self.assertEqual(summary.jobs[0].status, STATUS_FAILED)
        self.assertIn("no output file was written", summary.jobs[0].message)

    def test_unwritable_destination_fails_before_solidworks_saves(self):
        calls = []

        class S(FakeSession):
            def convert(self, *a):
                calls.append(a)
                return super().convert(*a)
        blocker = self.d / "a-file"
        blocker.write_text("not a folder")
        s = cfg.Settings(source_dir=str(self.src), dest_dir=str(blocker / "out"),
                         source_format="sldprt", target_format="step", write_report=False)
        e = Engine(s, session_factory=S, batch_lock=lock)
        # Since v1.2.2 the destination lock is taken first, so an unwritable
        # destination stops the batch before SOLIDWORKS starts (CC-46).
        with self.assertRaises(coord.DestinationUnavailable) as cm:
            e.run(e.build_plan())
        self.assertIn("could not be created", str(cm.exception))
        self.assertEqual(calls, [])

    def test_a_name_that_appeared_while_converting_is_not_overwritten(self):
        dst = self.dst

        class S(FakeSession):
            def convert(self, source, target, src, dst_fmt):
                (dst / "bracket.step").write_text("SOMEONE ELSE'S")
                return super().convert(source, target, src, dst_fmt)
        e = self.engine(S)
        summary = e.run(e.build_plan())
        self.assertEqual(summary.jobs[0].status, STATUS_FAILED)
        self.assertEqual((dst / "bracket.step").read_text(), "SOMEONE ELSE'S")
        self.assertEqual(self.stages(), [])


class Commit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.stage = output_txn.make_stage(self.d)
        for n in ("a.dxf", "b.dxf"):
            (self.d / n).write_text(f"old {n}")
            (self.stage / n).write_text(f"new {n}")

    def tearDown(self):
        self.tmp.cleanup()

    def files(self):
        return output_txn.produced(self.stage)

    def test_all_or_nothing_on_error(self):
        real = os.replace
        calls = []

        def flaky(src, dst):
            calls.append((src, dst))
            if Path(src).parent == self.stage and Path(src).name == "b.dxf":
                raise PermissionError(13, "The process cannot access the file")
            return real(src, dst)
        # Parking and restoring use os.replace; the staged move uses
        # move_no_clobber (CC-42). Both go through the injected fault.
        with mock.patch.object(output_txn.os, "replace", flaky), \
                mock.patch.object(output_txn, "move_no_clobber", flaky):
            with self.assertRaises(CommitError) as cm:
                output_txn.commit(self.files(), self.d, self.stage, replace=True)
        self.assertIn("previous files are unchanged", str(cm.exception))
        self.assertEqual((self.d / "a.dxf").read_text(), "old a.dxf")       # a was put back
        self.assertEqual((self.d / "b.dxf").read_text(), "old b.dxf")
        output_txn.discard(self.stage)
        self.assertFalse(self.stage.exists())

    def test_ctrl_c_during_commit_rolls_back(self):
        real = os.replace
        n = {"moves": 0}

        def interrupted(src, dst):
            n["moves"] += 1
            if n["moves"] == 3:                     # after a was swapped in
                raise KeyboardInterrupt
            return real(src, dst)
        # Parking and restoring use os.replace; the staged move uses
        # move_no_clobber (CC-42). Both go through the injected fault.
        with mock.patch.object(output_txn.os, "replace", interrupted), \
                mock.patch.object(output_txn, "move_no_clobber", interrupted):
            with self.assertRaises(KeyboardInterrupt):
                output_txn.commit(self.files(), self.d, self.stage, replace=True)
        self.assertEqual((self.d / "a.dxf").read_text(), "old a.dxf")
        self.assertEqual((self.d / "b.dxf").read_text(), "old b.dxf")

    def test_success_replaces_and_removes_backups(self):
        moved = output_txn.commit(self.files(), self.d, self.stage, replace=True)
        self.assertEqual([p.name for p in moved], ["a.dxf", "b.dxf"])
        self.assertEqual((self.d / "b.dxf").read_text(), "new b.dxf")
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_without_replace_an_existing_name_is_refused(self):
        with self.assertRaises(CommitError) as cm:
            output_txn.commit(self.files(), self.d, self.stage, replace=False)
        self.assertIn("Choose Replace", str(cm.exception))
        self.assertEqual((self.d / "a.dxf").read_text(), "old a.dxf")

    def test_a_backup_that_cannot_be_restored_is_never_deleted(self):
        real = os.replace

        def stuck(src, dst):
            if Path(src).parent == self.stage and Path(src).name == "b.dxf":
                raise PermissionError(13, "locked")
            if Path(src).name.endswith(output_txn.BACKUP_SUFFIX):
                raise PermissionError(13, "restore refused")
            return real(src, dst)
        # Parking and restoring use os.replace; the staged move uses
        # move_no_clobber (CC-42). Both go through the injected fault.
        with mock.patch.object(output_txn.os, "replace", stuck), \
                mock.patch.object(output_txn, "move_no_clobber", stuck):
            with self.assertRaises(CommitError) as cm:
                output_txn.commit(self.files(), self.d, self.stage, replace=True)
        self.assertIsNotNone(cm.exception.kept)
        self.assertIn("It is kept at", str(cm.exception))
        output_txn.discard(self.stage)
        self.assertTrue(cm.exception.kept.exists())
        self.assertEqual(output_txn.sweep([self.d]), [])                    # sweep keeps it too


class Sweep(Base):
    def test_sweep_removes_only_staging_leftovers(self):
        left = self.dst / f"{STAGE_PREFIX}4242"
        left.mkdir()
        (left / "bracket.step").write_text(PARTIAL)
        (self.dst / f"{STAGE_PREFIX}notapid").mkdir()
        (self.dst / ".keep").mkdir()
        removed = output_txn.sweep([self.dst, self.dst])
        self.assertEqual(removed, [left])
        self.assertTrue((self.dst / f"{STAGE_PREFIX}notapid").exists())
        self.assertTrue((self.dst / ".keep").exists())

    def test_run_sweeps_the_folders_it_writes_to(self):                  # M1 step 6
        left = self.dst / f"{STAGE_PREFIX}4242"
        left.mkdir()
        (left / "bracket.step").write_text(PARTIAL)
        e = self.engine(FakeSession)
        e.run(e.build_plan())
        self.assertFalse(left.exists())
        self.assertTrue((self.dst / "bracket.step").read_text().startswith("converted from"))


class SessionPaths(unittest.TestCase):
    """C2: SOLIDWORKS receives the path as chosen, made absolute with abspath,
    not resolve() (which turns a mapped drive into its UNC path)."""

    def test_paths_are_absolute_not_resolved(self):
        pythoncom.RUNNING.clear()
        with tempfile.TemporaryDirectory() as d:
            real = Path(d) / "real"
            real.mkdir()
            link = Path(d) / "mapped"
            link.symlink_to(real, target_is_directory=True)
            (real / "a.sldprt").write_text("x")
            app = ts.FakeApp()
            seen = []
            orig = app.OpenDoc6

            def open_doc(path, *a):
                seen.append(path)
                return orig(path, *a)
            app.OpenDoc6 = open_doc
            s = ts.session(app)
            src, dst = resolve_input("sldprt"), resolve_output("step")
            s.prepare(src, dst)
            s.convert(link / "a.sldprt", link / "a.step", src, dst)
            self.assertEqual(seen, [os.path.abspath(link / "a.sldprt")])
            s.close()


if __name__ == "__main__":
    unittest.main()
