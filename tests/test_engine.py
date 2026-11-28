"""Engine, scanner, formats and config tests. No SOLIDWORKS needed.

Run:  python -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cadconvert import config as cfg  # noqa: E402
from cadconvert.engine import Engine  # noqa: E402
from cadconvert.formats import (INPUT_FORMATS, OUTPUT_FORMATS, OUTPUTS, check_pair,  # noqa: E402
                                compatible_outputs, resolve_input, resolve_output)
from cadconvert.scanner import plan, scan  # noqa: E402
from cadconvert.sw_session import ConversionError, SessionDead  # noqa: E402


class FakeSession:
    """Stands in for SolidWorksSession. Writes a small file per conversion."""
    instances = []

    def __init__(self, settings):
        self.s = settings
        self.started = self.closed = 0
        self.restarts = 0
        self.prepared = None
        self.fail_names = set()
        self.dead_names = set()
        self.wrong_kind = set()
        self.attached = False
        FakeSession.instances.append(self)

    @property
    def owns_instance(self):
        return not self.attached

    def start(self):
        self.started += 1
        return "FAKE SOLIDWORKS (own instance)"

    def prepare(self, src, dst):
        self.prepared = (src.key, dst.key)

    def convert(self, source, target, src, dst):
        name = Path(source).name
        if name in self.fail_names:
            raise ConversionError("Could not open: swGenericError.")
        if name in self.dead_names:
            raise SessionDead("SOLIDWORKS stopped responding (test).")
        if name in self.wrong_kind:
            raise ConversionError("Opened as a assembly; VDAFS can only be saved from a part.")
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_text(f"converted from {source}")
        return "part", ""

    def restart(self):
        self.restarts += 1
        return "FAKE SOLIDWORKS (restarted)"

    def close(self, quit_app=None):
        self.closed += 1


def make_tree(root: Path, names):
    for n in names:
        p = root / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")


class FormatTests(unittest.TestCase):
    def test_keys_unique(self):
        self.assertEqual(len({f.key for f in INPUT_FORMATS}), len(INPUT_FORMATS))
        self.assertEqual(len({f.key for f in OUTPUT_FORMATS}), len(OUTPUT_FORMATS))

    def test_extensions_lowercase_dotted(self):
        for f in INPUT_FORMATS:
            for e in f.extensions:
                self.assertTrue(e.startswith(".") and e == e.lower(), (f.key, e))
        for o in OUTPUT_FORMATS:
            self.assertTrue(o.extension.startswith(".") and o.extension == o.extension.lower())

    def test_every_input_has_a_target(self):
        for f in INPUT_FORMATS:
            self.assertTrue(compatible_outputs(f), f.key)

    def test_pairs(self):
        self.assertTrue(check_pair(resolve_input("step"), resolve_output("sldprt"))[0])
        self.assertFalse(check_pair(resolve_input("sldprt"), resolve_output("dxf"))[0])
        self.assertFalse(check_pair(resolve_input("slddrw"), resolve_output("step"))[0])
        ok, why = check_pair(resolve_input("step"), resolve_output("sldasm"))
        self.assertTrue(ok)
        self.assertIn("assembly", why)

    def test_aliases(self):
        self.assertEqual(resolve_input(".STP").key, "step")
        self.assertEqual(resolve_input("igs").key, "iges")
        self.assertEqual(resolve_output("parasolid").key, "x_t")
        self.assertEqual(resolve_output(".jpeg").key, "jpg")
        with self.assertRaises(KeyError):
            resolve_input("nonsense")

    def test_raster_needs_window(self):
        for k in ("jpg", "png", "tif", "psd"):
            self.assertTrue(OUTPUTS[k].needs_visible_window)


class ScanPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = self.root / "in"
        make_tree(self.src, ["a.step", "B.STP", "sub/c.step", "sub/deep/d.stp",
                             "sub/a.step", "~$lock.step", "notes.txt", ".hidden/e.step"])

    def tearDown(self):
        self.tmp.cleanup()

    def test_scan_recursive_case_insensitive(self):
        files = scan(self.src, resolve_input("step"), recursive=True)
        names = sorted(p.relative_to(self.src).as_posix() for p in files)
        self.assertEqual(names, ["B.STP", "a.step", "sub/a.step", "sub/c.step", "sub/deep/d.stp"])

    def test_scan_top_only(self):
        files = scan(self.src, resolve_input("step"), recursive=False)
        self.assertEqual(sorted(p.name for p in files), ["B.STP", "a.step"])

    def test_scan_excludes_destination_inside_source(self):
        dst = self.src / "out"
        make_tree(dst, ["old.step"])
        files = scan(self.src, resolve_input("step"), recursive=True, exclude=dst)
        self.assertFalse(any("out" in p.parts for p in files))

    def test_plan_mirror(self):
        files = scan(self.src, resolve_input("step"), True)
        jobs = plan(files, self.src, self.root / "out", resolve_output("x_t"), mirror_tree=True)
        targets = sorted(j.target.relative_to(self.root / "out").as_posix() for j in jobs)
        self.assertEqual(targets, ["B.x_t", "a.x_t", "sub/a.x_t", "sub/c.x_t", "sub/deep/d.x_t"])

    def test_plan_flat_disambiguates(self):
        make_tree(self.src, ["a.stp"])
        files = scan(self.src, resolve_input("step"), True)
        jobs = plan(files, self.src, self.root / "out", resolve_output("sldprt"), mirror_tree=False)
        names = [j.target.name for j in jobs]
        self.assertEqual(len(names), len({n.lower() for n in names}), names)
        self.assertIn("a (2).sldprt", names)
        self.assertIn("a (3).sldprt", names)

    def test_plan_refuses_overwriting_source(self):
        files = scan(self.src, resolve_input("step"), False)
        jobs = plan(files, self.src, self.src, resolve_output("step"), True)
        a = next(j for j in jobs if j.source.name == "a.step")
        self.assertEqual(a.status, "skipped")


class EngineTests(unittest.TestCase):
    def setUp(self):
        FakeSession.instances.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src, self.dst = self.root / "in", self.root / "out"
        make_tree(self.src, ["p1.step", "p2.step", "sub/p3.stp", "sub/p4.step"])

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self, **kw):
        s = cfg.Settings(source_dir=str(self.src), dest_dir=str(self.dst),
                         source_format="step", target_format="sldprt", **kw)
        return Engine(s, session_factory=FakeSession)

    def test_full_run_and_report(self):
        e = self.engine()
        seen = []
        summary = e.run(e.build_plan(), progress=lambda i, n, j: seen.append((i, j.status)))
        self.assertEqual((summary.found, summary.done, summary.failed), (4, 4, 0))
        self.assertTrue((self.dst / "sub" / "p3.sldprt").exists())
        self.assertTrue(summary.report and summary.report.exists())
        rows = summary.report.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(len(rows), 5)
        self.assertIn(("running"), [s for _, s in seen])
        sess = FakeSession.instances[0]
        self.assertEqual((sess.started, sess.closed), (1, 1))
        self.assertEqual(sess.prepared, ("step", "sldprt"))

    def test_skip_existing(self):
        e = self.engine()
        e.run(e.build_plan())
        e2 = self.engine()
        s2 = e2.run(e2.build_plan())
        self.assertEqual((s2.done, s2.skipped), (0, 4))

    def test_rename_existing(self):
        e = self.engine()
        e.run(e.build_plan())
        e2 = self.engine(existing=cfg.EXISTING_RENAME)
        s2 = e2.run(e2.build_plan())
        self.assertEqual(s2.done, 4)
        self.assertTrue((self.dst / "p1 (1).sldprt").exists())

    def test_overwrite_existing(self):
        e = self.engine()
        e.run(e.build_plan())
        (self.dst / "p1.sldprt").write_text("stale")
        e2 = self.engine(existing=cfg.EXISTING_OVERWRITE)
        s2 = e2.run(e2.build_plan())
        self.assertEqual(s2.done, 4)
        self.assertIn("converted from", (self.dst / "p1.sldprt").read_text())

    def test_failure_is_isolated(self):
        orig_init = FakeSession.__init__

        def init(self, settings):
            orig_init(self, settings)
            self.fail_names = {"p2.step"}
        FakeSession.__init__ = init
        try:
            e = self.engine()
            s = e.run(e.build_plan())
        finally:
            FakeSession.__init__ = orig_init
        self.assertEqual((s.done, s.failed), (3, 1))
        failed = [j for j in s.jobs if j.status == "failed"][0]
        self.assertIn("swGenericError", failed.message)

    def test_dead_session_restarts_and_continues(self):
        orig_init = FakeSession.__init__

        def init(self, settings):
            orig_init(self, settings)
            self.dead_names = {"p1.step"}
        FakeSession.__init__ = init
        try:
            e = self.engine()
            s = e.run(e.build_plan())
        finally:
            FakeSession.__init__ = orig_init
        self.assertEqual((s.done, s.failed), (3, 1))
        self.assertEqual(FakeSession.instances[0].restarts, 1)

    def test_repeated_crashes_stop_the_batch(self):
        orig_init = FakeSession.__init__

        def init(self, settings):
            orig_init(self, settings)
            self.dead_names = {"p1.step", "p2.step"}
        FakeSession.__init__ = init
        try:
            e = self.engine()
            s = e.run(e.build_plan())
        finally:
            FakeSession.__init__ = orig_init
        self.assertIn("2 files in a row", s.aborted)
        self.assertEqual((s.done, s.failed), (0, 4))
        self.assertEqual(FakeSession.instances[0].restarts, 1)
        self.assertIn("batch stopped", s.jobs[-1].message)

    def test_periodic_restart(self):
        e = self.engine(restart_every=2)
        e.run(e.build_plan())
        self.assertEqual(FakeSession.instances[0].restarts, 1)   # after file 2, not after the last

    def test_cancel(self):
        e = self.engine()
        jobs = e.build_plan()

        def cb(i, n, j):
            if j.status == "done":
                e.cancel_event.set()
        s = e.run(jobs, progress=cb)
        self.assertTrue(s.cancelled)
        self.assertEqual(s.done, 1)

    def test_nothing_to_do_does_not_start_solidworks(self):
        e = self.engine()
        e.run(e.build_plan())
        FakeSession.instances.clear()
        e2 = self.engine()
        e2.run(e2.build_plan())
        self.assertEqual(FakeSession.instances, [])

    def test_validate(self):
        s = cfg.Settings(source_dir=str(self.root / "missing"), dest_dir="",
                         source_format="slddrw", target_format="step")
        problems = Engine(s, session_factory=FakeSession).validate()
        self.assertEqual(len(problems), 3)


class ConfigTests(unittest.TestCase):
    def test_round_trip_and_bad_values(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "settings.json"
            s = cfg.Settings(source_dir=os.path.abspath(d), step_ap=203, dxf_sheets="one_file")
            cfg.save(s, p)
            self.assertEqual(cfg.load(p), (s, []))
            p.write_text('{"step_ap": 999, "existing": "explode", "recursive": "yes", '
                         '"restart_every": -4, "unknown_key": 1, "visible": false, "show_window": true}')
            t, reset = cfg.load(p)
            self.assertEqual((t.step_ap, t.existing, t.recursive, t.restart_every, t.show_window),
                             (214, "skip", True, 50, True))
            self.assertEqual(sorted(reset), ["existing", "recursive", "restart_every", "step_ap"])
            p.write_text('{"step_ap": 242}')            # saved by v1.0.0 (CC-19)
            self.assertEqual(cfg.load(p)[0].step_ap, 214)
            p.write_text("{corrupt")
            self.assertEqual(cfg.load(p), (cfg.Settings(), ["settings.json"]))
            self.assertEqual(cfg.load(Path(d) / "missing.json"), (cfg.Settings(), []))

    def test_format_keys_are_canonical(self):                         # M6.1
        s = cfg.from_dict({"source_format": "STP", "target_format": "parasolid"})
        self.assertEqual((s.source_format, s.target_format), ("step", "x_t"))
        self.assertEqual(cfg.from_dict({"target_format": "stp"}).target_format, "stp")


class CliTests(unittest.TestCase):
    def test_dry_run_and_listing(self):
        from cadconvert import cli
        with tempfile.TemporaryDirectory() as d:
            os.environ["APPDATA"] = d
            src = Path(d) / "in"
            make_tree(src, ["a.igs", "b.iges"])
            rc = cli.main(["--src", str(src), "--dst", str(Path(d) / "out"),
                           "--from", "iges", "--to", "step", "--dry-run"])
            self.assertEqual(rc, 0)
            self.assertFalse((Path(d) / "out").exists())
            self.assertEqual(cli.main(["--list-formats"]), 0)
            self.assertEqual(cli.main(["--targets-for", "slddrw"]), 0)
            rc = cli.main(["--src", str(src), "--dst", str(Path(d) / "out"),
                           "--from", "slddrw", "--to", "step", "--dry-run"])
            self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
