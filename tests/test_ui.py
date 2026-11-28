"""UI server logic without a browser: format detection, auto-switch, snapshot."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cadconvert import config as cfg  # noqa: E402
from cadconvert.ui.server import AppState, detect_formats, pair_info  # noqa: E402


def make(root, names):
    for n in names:
        p = root / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")


class UiLogicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        os.environ["APPDATA"] = str(self.root / "appdata")
        self.src = self.root / "in"
        make(self.src, ["a.sldprt", "b.SLDPRT", "s/c.sldprt", "g.slddrw", "m.prt", "~$a.sldprt"])

    def tearDown(self):
        self.tmp.cleanup()

    def test_detect_counts_shared_extensions(self):
        d = detect_formats(self.src, True, None)
        self.assertEqual(d["counts"]["sldprt"], 3)
        self.assertEqual(d["counts"]["slddrw"], 1)
        self.assertEqual((d["counts"]["creo"], d["counts"]["nx"]), (1, 1))   # .prt is shared
        self.assertEqual(d["folders"]["sldprt"], 2)
        self.assertEqual(detect_formats(self.src, False, None)["counts"]["sldprt"], 2)

    def test_auto_switch_from_empty_format(self):
        st = AppState(cfg.Settings(source_dir=str(self.src), dest_dir=str(self.root / "out"),
                                   source_format="step", target_format="sldprt"))
        st.refresh()
        self.assertEqual(st.s.source_format, "sldprt")
        self.assertEqual(st.s.target_format, "step")       # not sldprt -> sldprt
        self.assertIn("switched", st.notice)
        snap = st.snapshot()
        self.assertEqual((snap["queued"], snap["counts"]["all"]), (3, 3))
        self.assertEqual({r["tag"] for r in snap["rows"]}, {"Waiting"})

    def test_existing_outputs_show_as_skipped(self):
        out = self.root / "out"
        make(out, ["a.step"])
        st = AppState(cfg.Settings(source_dir=str(self.src), dest_dir=str(out),
                                   source_format="sldprt", target_format="step"))
        st.refresh()
        snap = st.snapshot()
        self.assertEqual((snap["queued"], snap["counts"]["skipped"]), (2, 1))
        skipped = [r for r in snap["rows"] if r["status"] == "skipped"][0]
        self.assertEqual((skipped["tag"], skipped["family"]), ("Skipped, exists", "wait"))
        self.assertTrue(skipped["open"])

    def test_strings_have_no_middots_or_arrows(self):
        st = AppState(cfg.Settings(source_dir=str(self.src), dest_dir=str(self.root / "out"),
                                   source_format="step", target_format="sldprt"))
        st.refresh()
        import json
        text = json.dumps(st.snapshot(), ensure_ascii=False)
        for ch in ("\u00b7", "\u2192"):
            self.assertNotIn(ch, text)

    def test_pairs(self):
        p = pair_info("slddrw")
        self.assertTrue(p["pdf"]["ok"])
        self.assertFalse(p["step"]["ok"])


if __name__ == "__main__":
    unittest.main()
