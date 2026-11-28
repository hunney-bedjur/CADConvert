"""SolidWorksSession wiring tests against a scripted SOLIDWORKS stand-in.

Checks call shapes (ByRef VARIANTs, null dispatch, LoadFile4 ArgString),
preference set/restore, drawing-to-PDF sheet selection, document clean-up and
attached-vs-own lifecycle. It cannot prove SOLIDWORKS's own behaviour; that
needs a run on a machine with SOLIDWORKS.
"""
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "stubs"))
sys.path.insert(0, str(HERE.parent))

import pythoncom  # noqa: E402  (stub)
from win32com.client import VARIANT  # noqa: E402  (stub)
from win32com.client import dynamic  # noqa: E402  (stub)

from cadconvert import config as cfg  # noqa: E402
from cadconvert.formats import resolve_input, resolve_output  # noqa: E402
from cadconvert.sw_session import ConversionError, SessionDead, SolidWorksSession  # noqa: E402

SolidWorksSession.SETTLE_SECONDS = 0

PREFS = {"swMultiCAD_Enable3DInterconnect": 900, "swStepAP": 901,
         "swDxfMultiSheetOption": 902, "swImportStlVrmlModelType": 903,
         "swDxfActiveSheetOnly": 0, "swDxfMultiSheet": 1, "swDxfSeparateSheets": 2}


class FakeExt:
    def __init__(self, model):
        self.model = model

    def SaveAs(self, path, version, opts, data, err, warn):
        """Saves the active sheet (a drawing with the active-sheet DXF option)."""
        app = self.model.app
        assert isinstance(err, VARIANT) and err.varianttype == pythoncom.VT_BYREF | pythoncom.VT_I4
        assert isinstance(warn, VARIANT)
        app.log.append(("SaveAs", Path(path).name, version, opts, data))
        if "nosave" in self.model.path or self.model.active in app.fail_sheets:
            err.value = 1
            return False
        Path(path).write_text(f"out{app.tag}, sheet {self.model.active}")
        return True


class FakeModel:
    def __init__(self, app, path, doc_type, title, on_disk=True):
        self.app, self.path, self.doc_type, self._title = app, path, doc_type, title
        self.on_disk = on_disk
        self.Extension = FakeExt(self)
        self.active = self.sheets()[0]

    def sheets(self):
        return self.app.sheet_names

    def ActivateSheet(self, name):
        self.app.log.append(("ActivateSheet", name))
        if name not in self.sheets():
            return False
        self.active = name
        return True

    def GetCurrentSheet(self):
        model = self

        class Sheet:
            def GetName(self):
                return model.active
        return Sheet()

    # dynamic dispatch quirk: no-arg methods arrive as values
    @property
    def GetType(self):
        return self.doc_type

    @property
    def GetTitle(self):
        return self._title

    @property
    def GetPathName(self):
        return self.path if self.on_disk else ""

    @property
    def GetSheetNames(self):
        return tuple(self.sheets())


class FakePdf:
    def __init__(self):
        self.sheets = None

    def SetSheets(self, which, names):
        self.sheets = (which, names)
        return True


class FakeApp:
    def __init__(self):
        self.log = []
        self.prefs_t = {900: True}
        self.prefs_i = {901: 203, 902: 0, 903: 0}
        self.docs = []
        self.Visible = True
        self.CommandInProgress = False
        self.exited = False
        self.pdf = FakePdf()
        # Preference indices SOLIDWORKS will not change: `refuse` returns False,
        # `ignore` returns True but keeps the old value (read-back must catch it).
        self.refuse = set()
        self.ignore = set()
        self.sheet_names = ["Sheet1", "Sheet2", "Sheet3"]   # drawings opened from now on
        self.fail_sheets = set()                            # SaveAs fails while one of these is active
        self.tag = ""                                       # written into every output, to tell runs apart

    dead = False

    @property
    def RevisionNumber(self):
        if self.dead:
            import pywintypes
            raise pywintypes.com_error(-2147023174, "The RPC server is unavailable.")
        return "33.2.0"
    GetExecutablePath = "C:\\Program Files\\SOLIDWORKS Corp\\SOLIDWORKS"

    def GetUserPreferenceToggle(self, idx):
        return self.prefs_t[idx]

    def SetUserPreferenceToggle(self, idx, v):
        self.log.append(("SetToggle", idx, v))
        if idx in self.refuse:
            return False
        if idx not in self.ignore:
            self.prefs_t[idx] = v
        return True

    def GetUserPreferenceIntegerValue(self, idx):
        return self.prefs_i[idx]

    def SetUserPreferenceIntegerValue(self, idx, v):
        self.log.append(("SetInt", idx, v))
        if idx in self.refuse:
            return False
        if idx not in self.ignore:
            self.prefs_i[idx] = v
        return True

    def DocumentVisible(self, v, t):
        self.log.append(("DocVisible", v, t))

    @property
    def GetDocuments(self):
        return tuple(self.docs)

    def OpenDoc6(self, path, doc_type, opts, config, err, warn):
        assert err.varianttype == pythoncom.VT_BYREF | pythoncom.VT_I4
        self.log.append(("OpenDoc6", Path(path).name, doc_type, opts, config))
        if "missing" in path:
            err.value = 2
            return None
        m = FakeModel(self, path, doc_type, Path(path).name)
        self.docs.append(m)
        return m

    def GetImportFileData(self, path):
        if path.endswith(".stl"):
            raise RuntimeError("no import data for mesh")
        return "IMPORTDATA"

    def LoadFile4(self, path, arg, data, err):
        self.log.append(("LoadFile4", Path(path).name, arg, data))
        is_asm = "asm" in Path(path).stem
        m = FakeModel(self, "", 2 if is_asm else 1, Path(path).stem, on_disk=False)
        self.docs.append(m)
        if is_asm:   # an assembly import creates unsaved component documents
            self.docs.append(FakeModel(self, "", 1, "comp1", on_disk=False))
            self.docs.append(FakeModel(self, "", 1, "comp2", on_disk=False))
        return m

    def GetExportFileData(self, kind):
        assert kind == 1
        return self.pdf

    def CloseDoc(self, title):
        self.log.append(("CloseDoc", title))
        self.docs = [d for d in self.docs if d._title != title]

    def ExitApp(self):
        self.exited = True


def session(app, **kw):
    dynamic.FACTORY["app"] = lambda: app
    # a fresh preference journal per session, outside the user's settings folder
    SolidWorksSession.restore_path = Path(tempfile.mkdtemp()) / "restore.json"
    s = SolidWorksSession(cfg.Settings(**kw))
    s.start()
    s.consts.values.update(PREFS)
    return s


class SessionTests(unittest.TestCase):
    def setUp(self):
        pythoncom.RUNNING.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def touch(self, name):
        p = self.d / name
        p.write_text("x")
        return p

    def test_own_instance_lifecycle_and_describe(self):
        app = FakeApp()
        s = session(app)
        self.assertFalse(s.attached)
        self.assertEqual(s.describe(), "SOLIDWORKS 2025, own instance")
        self.assertTrue(app.Visible)                      # window shown by default (v0.2.1)
        s.close()
        self.assertTrue(app.exited)

    def test_attached_does_not_exit(self):
        app = FakeApp()
        pythoncom.RUNNING["{CLSID-SldWorks.Application}"] = app
        s = session(app)
        self.assertTrue(s.attached)
        self.assertTrue(app.Visible)                      # user's window untouched
        s.close()
        self.assertFalse(app.exited)

    def test_native_open_and_save(self):
        app = FakeApp()
        s = session(app)
        src, dst = resolve_input("sldprt"), resolve_output("step")
        s.prepare(src, dst)
        kind, _ = s.convert(self.touch("bracket.sldprt"), self.d / "o" / "bracket.step", src, dst)
        self.assertEqual(kind, "part")
        self.assertTrue((self.d / "o" / "bracket.step").exists())
        op = next(c for c in app.log if c[0] == "OpenDoc6")
        self.assertEqual(op[2:], (1, 3, ""))              # swDocPART, Silent|ReadOnly
        sv = next(c for c in app.log if c[0] == "SaveAs")
        self.assertEqual(sv[2:4], (0, 3))                 # current version, Silent|Copy
        self.assertIsInstance(sv[4], VARIANT)              # null ExportData
        self.assertEqual(sv[4].varianttype, pythoncom.VT_DISPATCH)
        self.assertEqual(app.prefs_i[901], 214)            # STEP AP applied
        self.assertNotIn(("SetToggle", 900, False), app.log)   # native: interconnect untouched
        self.assertEqual(app.docs, [])
        s.close()
        self.assertEqual(app.prefs_i[901], 203)            # restored

    def test_import_assembly_closes_components(self):
        app = FakeApp()
        s = session(app)
        src, dst = resolve_input("step"), resolve_output("sldasm")
        s.prepare(src, dst)
        kind, _ = s.convert(self.touch("pump_asm.step"), self.d / "pump_asm.sldasm", src, dst)
        self.assertEqual(kind, "assembly")
        lf = next(c for c in app.log if c[0] == "LoadFile4")
        self.assertEqual(lf[2:], ("r", "IMPORTDATA"))
        self.assertEqual(app.docs, [])                     # assembly + 2 components closed
        self.assertFalse(app.prefs_t[900])                 # interconnect off for the run
        s.close()
        self.assertTrue(app.prefs_t[900])                  # restored

    def test_users_own_document_is_left_open(self):
        app = FakeApp()
        pythoncom.RUNNING["{CLSID-SldWorks.Application}"] = app
        s = session(app)
        users = FakeModel(app, "C:\\work\\mine.sldprt", 1, "mine.sldprt")
        src, dst = resolve_input("step"), resolve_output("sldprt")
        s.prepare(src, dst)
        orig = app.LoadFile4

        def load_and_user_opens(*a):
            m = orig(*a)
            app.docs.append(users)          # user opens a file mid-conversion
            return m
        app.LoadFile4 = load_and_user_opens
        s.convert(self.touch("x.step"), self.d / "x.sldprt", src, dst)
        self.assertIn(users, app.docs)

    def test_wrong_kind_is_reported_and_closed(self):
        app = FakeApp()
        s = session(app)
        src, dst = resolve_input("step"), resolve_output("vda")
        s.prepare(src, dst)
        with self.assertRaises(ConversionError) as cm:
            s.convert(self.touch("big_asm.step"), self.d / "big_asm.vda", src, dst)
        self.assertIn("assembly", str(cm.exception))
        self.assertEqual(app.docs, [])

    def test_open_failure_message(self):
        app = FakeApp()
        s = session(app)
        src, dst = resolve_input("sldprt"), resolve_output("x_t")
        s.prepare(src, dst)
        with self.assertRaises(ConversionError) as cm:
            s.convert(self.d / "missing.sldprt", self.d / "missing.x_t", src, dst)
        self.assertIn("error code 2", str(cm.exception))

    def test_save_failure_message(self):
        app = FakeApp()
        s = session(app)
        src, dst = resolve_input("sldprt"), resolve_output("x_t")
        s.prepare(src, dst)
        with self.assertRaises(ConversionError) as cm:
            s.convert(self.touch("nosave.sldprt"), self.d / "nosave.x_t", src, dst)
        self.assertIn("Save failed", str(cm.exception))
        self.assertEqual(app.docs, [])

    def test_drawing_pdf_all_sheets(self):
        app = FakeApp()
        s = session(app)
        src, dst = resolve_input("slddrw"), resolve_output("pdf")
        s.prepare(src, dst)
        s.convert(self.touch("ga.slddrw"), self.d / "ga.pdf", src, dst)
        which, names = app.pdf.sheets
        self.assertEqual(which, 3)                         # specified sheets
        self.assertEqual(names.value, ["Sheet1", "Sheet2", "Sheet3"])
        sv = next(c for c in app.log if c[0] == "SaveAs")
        self.assertIs(sv[4], app.pdf)

    def test_dxf_sheet_option_and_mesh_import(self):
        app = FakeApp()
        s = session(app, dxf_sheets="one_file")
        s.prepare(resolve_input("slddrw"), resolve_output("dxf"))
        self.assertEqual(app.prefs_i[902], 1)
        s.close()
        app2 = FakeApp()
        s2 = session(app2, mesh_import_as="surface")
        src, dst = resolve_input("stl"), resolve_output("step")
        s2.prepare(src, dst)
        self.assertEqual(app2.prefs_i[903], 1)
        s2.convert(self.touch("scan.stl"), self.d / "scan.step", src, dst)
        lf = next(c for c in app2.log if c[0] == "LoadFile4")
        self.assertEqual(lf[2], "r")
        self.assertEqual(lf[3].varianttype, pythoncom.VT_DISPATCH)   # no import data -> null

    def test_safe_mode_by_default(self):
        app = FakeApp()
        s = session(app)
        s.prepare(resolve_input("sldprt"), resolve_output("step"))
        s.convert(self.touch("a.sldprt"), self.d / "a.step", resolve_input("sldprt"), resolve_output("step"))
        self.assertFalse(any(c[0] == "DocVisible" for c in app.log))
        self.assertFalse(app.CommandInProgress)

    def test_crash_names_the_call_and_keeps_originals(self):
        app = FakeApp()
        s = session(app)
        src, dst = resolve_input("sldprt"), resolve_output("step")
        s.prepare(src, dst)
        self.assertEqual(app.prefs_i[901], 214)

        def crash(*a):
            app.dead = True
            import pywintypes
            raise pywintypes.com_error(-2147023170, "The remote procedure call failed.")
        app.OpenDoc6 = crash
        with self.assertRaises(SessionDead) as cm:
            s.convert(self.touch("b.sldprt"), self.d / "b.step", src, dst)
        self.assertIn("during OpenDoc6", str(cm.exception))
        self.assertIn("0x800706BE", str(cm.exception))
        # new process after restart: prefs at our value must not become "original"
        app2 = FakeApp()
        app2.prefs_i[901] = 214
        dynamic.FACTORY["app"] = lambda: app2
        s.close()
        s.start()
        s.consts.values.update(PREFS)
        s.prepare(src, dst)
        s.close()
        self.assertEqual(app2.prefs_i[901], 203)          # user's original restored

    def test_docs_hidden_for_neutral_but_not_for_images(self):
        app = FakeApp()
        s = session(app, fast_mode=True)
        s.prepare(resolve_input("sldprt"), resolve_output("x_b"))
        s.convert(self.touch("a.sldprt"), self.d / "a.x_b", resolve_input("sldprt"), resolve_output("x_b"))
        self.assertIn(("DocVisible", False, 1), app.log)
        self.assertIn(("DocVisible", True, 1), app.log)
        app.log.clear()
        s.prepare(resolve_input("sldprt"), resolve_output("png"))
        self.assertTrue(app.Visible)                       # raster needs the window
        s.convert(self.touch("b.sldprt"), self.d / "b.png", resolve_input("sldprt"), resolve_output("png"))
        self.assertNotIn(("DocVisible", False, 1), app.log)


if __name__ == "__main__":
    unittest.main()
