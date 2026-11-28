"""M2 (destination manifest) and the per-sheet export, v1.2.0.

CC-21: a source keeps its recorded output name; a new source never takes one.
CC-22: one file per sheet is staged and committed together; Skip checks the
       recorded sheet set.
CC-23: with destination = source, recorded outputs are left out of the scan.
Converted from PoCs poc02 and poc07. No SOLIDWORKS needed.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "stubs"))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import pythoncom  # noqa: E402  (stub)

import test_session as ts  # noqa: E402
from cadconvert import config as cfg  # noqa: E402
from cadconvert import coord  # noqa: E402
from cadconvert.engine import NOTE_CHANGED, NOTE_UNRECORDED, Engine  # noqa: E402
from cadconvert.formats import resolve_input, resolve_output  # noqa: E402
from cadconvert.manifest import MANIFEST_NAME, Manifest, source_key  # noqa: E402
from cadconvert.output_txn import STAGE_PREFIX  # noqa: E402
from cadconvert.scanner import STATUS_DONE, STATUS_FAILED, STATUS_QUEUED, STATUS_SKIPPED  # noqa: E402
from cadconvert.sw_session import sheet_file_names  # noqa: E402
from cadconvert.ui import server  # noqa: E402
from test_a2_regressions import sw_factory  # noqa: E402
from test_engine import FakeSession, make_tree  # noqa: E402


def mem_lock():
    return coord.BatchLock(coord.MemoryMutex)


def write_v11_report(dest, rows, to="step", status="done"):
    """A CSV report as v1.1.x wrote it: (source, output) pairs."""
    import csv
    dest.mkdir(parents=True, exist_ok=True)
    with (dest / "CADConvert_report_20261101-120000.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["source", "from", "to", "status", "document", "output", "seconds", "message"])
        for src, out in rows:
            outs = "; ".join(str(o) for o in out) if isinstance(out, (list, tuple)) else str(out)
            w.writerow([str(src), "sldprt", to, status, "part", outs, "1.0", ""])


class Base(unittest.TestCase):
    def setUp(self):
        coord.MemoryMutex.reset()
        pythoncom.RUNNING.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        os.environ["APPDATA"] = str(self.d / "appdata")
        self.src, self.dst = self.d / "src", self.d / "dst"

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self, factory=FakeSession, **kw):
        base = dict(source_dir=str(self.src), dest_dir=str(self.dst), source_format="sldprt",
                    target_format="step", write_report=False)
        base.update(kw)
        return Engine(cfg.Settings(**base), session_factory=factory, batch_lock=mem_lock)

    def run_once(self, **kw):
        e = self.engine(**kw)
        return e.run(e.build_plan())

    def by_source(self, summary):
        return {j.relative.as_posix(): j for j in summary.jobs}


class StableNames(Base):
    """CC-21."""

    def test_adding_a_file_keeps_existing_assignments(self):         # poc02, G-2
        make_tree(self.src, ["a/bracket.sldprt", "b/bracket.sldprt"])
        first = self.by_source(self.run_once(mirror_tree=False))
        self.assertEqual(first["a/bracket.sldprt"].target.name, "bracket.step")
        self.assertEqual(first["b/bracket.sldprt"].target.name, "bracket (2).step")
        make_tree(self.src, ["0-new/bracket.sldprt"])                 # sorts before a/ and b/
        second = self.by_source(self.run_once(mirror_tree=False))
        new = second["0-new/bracket.sldprt"]
        self.assertEqual((new.status, new.target.name), (STATUS_DONE, "bracket (3).step"))
        for rel, name in (("a/bracket.sldprt", "bracket.step"), ("b/bracket.sldprt", "bracket (2).step")):
            j = second[rel]
            self.assertEqual((j.status, j.outputs), (STATUS_SKIPPED, [self.dst / name]))
            self.assertIn(rel.split("/")[0], (self.dst / name).read_text())   # its own output

    def test_legacy_destination_adopts_names(self):
        """A destination written by v1.1.0 has outputs but no manifest. The
        v1.1.0 order is used once and recorded, then frozen."""
        make_tree(self.src, ["a/bracket.sldprt", "b/bracket.sldprt"])
        self.dst.mkdir()
        (self.dst / "bracket.step").write_text("v1.1.0 output of a")
        (self.dst / "bracket (2).step").write_text("v1.1.0 output of b")
        # Since v1.2.2 a file is adopted only when an earlier report lists it
        # as the source's converted output (CC-47).
        write_v11_report(self.dst, [(self.src / "a" / "bracket.sldprt", self.dst / "bracket.step"),
                                    (self.src / "b" / "bracket.sldprt", self.dst / "bracket (2).step")])
        s = self.run_once(mirror_tree=False)
        self.assertEqual((s.done, s.skipped), (0, 2))
        m = Manifest.load(self.dst)
        self.assertTrue(m.existed)
        e = m.get(self.src / "b" / "bracket.sldprt", "step")
        self.assertEqual((e.target, e.outputs, e.adopted), ("bracket (2).step", ["bracket (2).step"], True))
        make_tree(self.src, ["0-new/bracket.sldprt"])
        later = self.by_source(self.run_once(mirror_tree=False))
        self.assertEqual(later["0-new/bracket.sldprt"].target.name, "bracket (3).step")
        self.assertEqual(later["a/bracket.sldprt"].status, STATUS_SKIPPED)

    def test_two_source_folders_one_destination(self):
        make_tree(self.src, ["bracket.sldprt"])
        other = self.d / "src2"
        make_tree(other, ["bracket.sldprt"])
        self.run_once()
        s = self.run_once(source_dir=str(other))
        j = s.jobs[0]
        self.assertEqual((j.status, j.target.name), (STATUS_DONE, "bracket (2).step"))
        self.assertEqual(len(Manifest.load(self.dst).entries), 2)

    def test_moved_source_keeps_its_record(self):                     # CC-37 (v1.2.1)
        """Until v1.2.0 a moved source got a new entry and `bracket (2).step`.
        The old path is gone and name, size and time match, so the entry is
        taken over: Skip skips, and the record holds one entry."""
        make_tree(self.src, ["old/bracket.sldprt"])
        self.run_once(mirror_tree=False)
        os.replace(self.src / "old", self.src / "new")
        s = self.run_once(mirror_tree=False)
        self.assertEqual((s.jobs[0].status, s.jobs[0].target.name), (STATUS_SKIPPED, "bracket.step"))
        m = Manifest.load(self.dst)
        self.assertEqual(list(m.entries), [f"{os.path.normcase(str(self.src / 'new' / 'bracket.sldprt'))}|step"])
        self.assertEqual(sorted(p.name for p in self.dst.glob("*.step")), ["bracket.step"])

    def test_keep_both_avoids_names_other_sources_hold(self):
        make_tree(self.src, ["a/bracket.sldprt", "b/bracket.sldprt", "c/bracket.sldprt"])
        self.run_once(mirror_tree=False)
        (self.dst / "bracket (2).step").unlink()                       # b's file is gone, b's name is not
        s = self.by_source(self.run_once(mirror_tree=False, existing=cfg.EXISTING_RENAME))
        a = s["a/bracket.sldprt"]
        self.assertEqual(a.status, STATUS_DONE)
        self.assertNotIn(a.outputs[0].name, ("bracket (2).step", "bracket (3).step"))
        self.assertEqual(s["b/bracket.sldprt"].outputs, [self.dst / "bracket (2).step"])

    def test_switching_the_folder_layout_plans_afresh(self):
        make_tree(self.src, ["sub/bracket.sldprt"])
        self.run_once(mirror_tree=False)
        s = self.run_once(mirror_tree=True)
        self.assertEqual(s.jobs[0].target, self.dst / "sub" / "bracket.step")
        self.assertEqual(s.jobs[0].status, STATUS_DONE)


class SkipRules(Base):
    """The Skip table of plan §2 M2."""

    def setUp(self):
        super().setUp()
        make_tree(self.src, ["bracket.sldprt"])

    def test_recorded_output_missing_converts_under_recorded_names(self):
        self.run_once()
        (self.dst / "bracket.step").unlink()
        s = self.run_once()
        self.assertEqual((s.jobs[0].status, s.jobs[0].target.name), (STATUS_DONE, "bracket.step"))

    def test_unrecorded_existing_is_skipped_with_a_note(self):
        self.dst.mkdir()
        Manifest(self.dst).save()                                     # a record exists, empty
        (self.dst / "bracket.step").write_text("someone else's")
        s = self.run_once()
        j = s.jobs[0]
        self.assertEqual((j.status, j.note), (STATUS_SKIPPED, NOTE_UNRECORDED))
        self.assertEqual((self.dst / "bracket.step").read_text(), "someone else's")

    def test_changed_source_is_skipped_with_a_note(self):             # Q-6
        self.run_once()
        (self.src / "bracket.sldprt").write_text("edited since")
        j = self.run_once().jobs[0]
        self.assertEqual((j.status, j.note), (STATUS_SKIPPED, NOTE_CHANGED))

    def test_window_preview_matches_the_run(self):
        self.run_once()
        make_tree(self.src, ["plate.sldprt"])
        st = server.AppState(cfg.Settings(source_dir=str(self.src), dest_dir=str(self.dst),
                                          source_format="sldprt", target_format="step"))
        st.refresh()
        rows = {r["file"]: r for r in st.snapshot()["rows"]}
        self.assertEqual((rows["bracket.sldprt"]["status"], rows["plate.sldprt"]["status"]),
                         (STATUS_SKIPPED, STATUS_QUEUED))
        s = self.by_source(self.run_once())
        self.assertEqual((s["bracket.sldprt"].status, s["plate.sldprt"].status),
                         (STATUS_SKIPPED, STATUS_DONE))


class DestinationEqualsSource(Base):
    """CC-23: outputs recorded in the manifest are not sources."""

    def test_recorded_outputs_are_left_out_of_the_scan(self):
        make_tree(self.src, ["a.step", "sub/b.step"])
        e = self.engine(source_format="step", target_format="stp", dest_dir=str(self.src))
        e.run(e.build_plan())
        self.assertTrue((self.src / "a.stp").exists())
        st = server.AppState(e.s)
        st.refresh()
        snap = st.snapshot()
        self.assertEqual(sorted(r["file"] for r in snap["rows"]), ["a.step", "b.step"])
        self.assertEqual(snap["detect"]["counts"]["step"], snap["counts"]["all"])


class CorruptManifest(Base):
    def test_corrupt_manifest_is_set_aside(self):
        make_tree(self.src, ["bracket.sldprt"])
        self.dst.mkdir()
        (self.dst / MANIFEST_NAME).write_text("{not json")
        st = server.AppState(cfg.Settings(source_dir=str(self.src), dest_dir=str(self.dst)))
        st.refresh()
        self.assertIn("could not be used", st.snapshot()["attention"][0]["title"])
        self.assertTrue((self.dst / MANIFEST_NAME).exists())          # a scan changes nothing
        s = self.run_once()
        self.assertIn("kept as .cadconvert-manifest.json.bad-", s.manifest_note)
        bad = [p for p in self.dst.iterdir() if p.name.startswith(MANIFEST_NAME + ".bad-")]
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0].read_text(), "{not json")              # never deleted
        self.assertTrue(Manifest.load(self.dst).existed)

    def test_paths_cannot_leave_the_destination(self):
        """A hand-edited manifest must not point Replace at a file elsewhere."""
        self.dst.mkdir()
        key = source_key(self.src / "bracket.sldprt", "step")
        for target in ("../outside.step", "/etc/passwd", "C:/x.step", "sub/../../x.step", ""):
            with self.subTest(target=target):
                (self.dst / MANIFEST_NAME).write_text(json.dumps(
                    {"version": 1, "entries": {key: {"target": target, "outputs": [target]}}}))
                m = Manifest.load(self.dst)
                self.assertFalse(m.existed)
                self.assertTrue(m.problem)

    def test_unknown_version_is_not_used(self):
        self.dst.mkdir()
        (self.dst / MANIFEST_NAME).write_text(json.dumps({"version": 2, "entries": {}}))
        self.assertTrue(Manifest.load(self.dst).problem)


class SeparateSheets(Base):
    """CC-22: the per-sheet export goes through the staging folder."""

    def setUp(self):
        super().setUp()
        make_tree(self.src, ["frame.slddrw"])
        self.app = ts.FakeApp()

    def run_sheets(self, **kw):
        e = self.engine(factory=sw_factory(self.app, self.d / "restore.json"),
                        source_format="slddrw", target_format="dxf",
                        dxf_sheets=cfg.DXF_SEPARATE, **kw)
        return e.run(e.build_plan())

    def sheets_on_disk(self):
        return sorted(p.name for p in self.dst.glob("frame*.dxf"))

    def test_separate_sheets_staged_and_committed_together(self):
        s = self.run_sheets()
        j = s.jobs[0]
        self.assertEqual(j.status, STATUS_DONE)
        self.assertEqual(sorted(p.name for p in j.outputs),
                         ["frame-Sheet1.dxf", "frame-Sheet2.dxf", "frame-Sheet3.dxf"])
        saves = [c[1] for c in self.app.log if c[0] == "SaveAs"]
        self.assertEqual(saves, ["frame-Sheet1.dxf", "frame-Sheet2.dxf", "frame-Sheet3.dxf"])
        self.assertIn(("ActivateSheet", "Sheet2"), self.app.log)
        self.assertEqual(self.app.prefs_i[902], 0)                     # active sheet only, read back
        self.assertEqual([p for p in self.dst.iterdir() if p.name.startswith(STAGE_PREFIX)], [])

    def test_failed_sheet_keeps_every_old_sheet(self):                # poc07
        self.run_sheets()
        self.app.fail_sheets, self.app.tag = {"Sheet2"}, " second run"
        s = self.run_sheets(existing=cfg.EXISTING_OVERWRITE)
        self.assertEqual(s.jobs[0].status, STATUS_FAILED)
        for n in ("Sheet1", "Sheet2", "Sheet3"):
            self.assertEqual((self.dst / f"frame-{n}.dxf").read_text(), f"out, sheet {n}")
        self.assertEqual([p for p in self.dst.iterdir() if p.name.startswith(STAGE_PREFIX)], [])

    def test_skip_checks_recorded_sheet_set(self):
        self.run_sheets()
        self.assertEqual(self.run_sheets().jobs[0].status, STATUS_SKIPPED)
        (self.dst / "frame-Sheet3.dxf").unlink()
        j = self.run_sheets().jobs[0]
        self.assertEqual(j.status, STATUS_DONE)
        self.assertEqual(len(j.outputs), 3)

    def test_removed_sheet_is_listed_as_no_longer_produced(self):
        self.run_sheets()
        self.app.sheet_names = ["Sheet1", "Sheet2"]
        j = self.run_sheets(existing=cfg.EXISTING_OVERWRITE).jobs[0]
        self.assertEqual(j.status, STATUS_DONE)
        self.assertIn("No longer produced, left in place: frame-Sheet3.dxf.", j.message)
        self.assertTrue((self.dst / "frame-Sheet3.dxf").exists())
        e = Manifest.load(self.dst).get(self.src / "frame.slddrw", "dxf")
        self.assertEqual(sorted(e.outputs), ["frame-Sheet1.dxf", "frame-Sheet2.dxf"])

    def test_keep_both_for_a_drawing_uses_a_new_stem(self):
        self.run_sheets()
        j = self.run_sheets(existing=cfg.EXISTING_RENAME).jobs[0]
        self.assertEqual(j.status, STATUS_DONE)
        self.assertNotIn("No longer produced", j.message)               # kept on purpose
        self.assertEqual(sorted(p.name for p in j.outputs),
                         ["frame (1)-Sheet1.dxf", "frame (1)-Sheet2.dxf", "frame (1)-Sheet3.dxf"])

    def test_previous_drawing_sheets_are_not_claimed(self):           # CC-12, structurally
        make_tree(self.src, ["frameB.slddrw"])
        s = self.run_sheets()
        a, b = sorted(s.jobs, key=lambda j: j.source.name)
        self.assertTrue(all(p.name.startswith("frame-") for p in a.outputs))
        self.assertTrue(all(p.name.startswith("frameB-") for p in b.outputs))

    def test_the_users_active_sheet_is_put_back(self):
        pythoncom.RUNNING["{CLSID-SldWorks.Application}"] = self.app     # attached
        s = ts.session(self.app, dxf_sheets=cfg.DXF_SEPARATE)
        src, dst = resolve_input("slddrw"), resolve_output("dxf")
        s.prepare(src, dst)
        model = ts.FakeModel(self.app, str(self.d / "mine.slddrw"), 3, "mine.slddrw")
        model.active = "Sheet2"
        self.d.joinpath("out").mkdir()
        s._save_sheets(model, self.d / "out" / "mine.dxf", "drawing", dst)
        self.assertEqual(model.active, "Sheet2")
        s.close()

    def test_sheet_names_are_made_safe_and_unique(self):
        names = [p.name for p in sheet_file_names(Path("frame.dxf"),
                                                  ["Sheet1", "A/B", "a_b", "x\x01y", "end. ", "  "])]
        self.assertEqual(names, ["frame-Sheet1.dxf", "frame-A_B.dxf", "frame-a_b (2).dxf",
                                 "frame-x_y.dxf", "frame-end.dxf", "frame-Sheet.dxf"])


if __name__ == "__main__":
    unittest.main()
