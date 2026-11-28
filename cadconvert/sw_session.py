"""SOLIDWORKS COM session (Windows, pywin32).

Uses late-bound (dynamic) dispatch throughout, so behaviour does not depend on
whether a makepy cache exists for the SOLIDWORKS type library. ByRef integer
arguments are passed as VARIANT(VT_BYREF | VT_I4); a null object argument as
VARIANT(VT_DISPATCH, None).

Two modes:
  attached  SOLIDWORKS was already running. Only the documents this tool
            opened are closed; a document that was already open, and any new
            unsaved document, is left open. SOLIDWORKS is left running; no
            automatic restart.
  own       This tool started SOLIDWORKS. It may restart it every N files to
            release memory, and exits it at the end.
User preferences changed for a run are restored on close in both modes.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from . import config as cfg
from . import coord
from .formats import (ASSEMBLY, DOC_TYPE_BY_KIND, DRAWING, KIND_BY_DOC_TYPE, OPEN_DXF,
                      OPEN_MESH, OPEN_NATIVE, PART, STEP_AP_DEFAULT, STEP_APS, InputFormat,
                      OutputFormat)
from .fsutil import stamp, stamped
from .limits import (SETTLE_S, START_POLL_S, START_TIMEOUT_S, STARTUP_DONE_POLL_S,
                     release_year)
from .sw_constants import SwConstants

log = logging.getLogger("cadconvert")

# HRESULTs that mean the SOLIDWORKS process is gone or wedged
_DEAD_HRESULTS = {
    -2147023174,  # RPC_S_SERVER_UNAVAILABLE
    -2147023170,  # RPC_S_CALL_FAILED
    -2147417848,  # RPC_E_DISCONNECTED
    -2147417856,  # RPC_E_SYS_CALL_FAILED
}
_HRESULT_MASK = 0xFFFFFFFF   # signed HRESULT to its unsigned 0x8007xxxx form
JOURNAL_VERSION = 2          # restore.json layout: one section per SOLIDWORKS revision (CC-40)

# Characters Windows forbids in file names, and control characters (sheet names
# go into file names in the per-sheet export).
_UNSAFE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_part(name: str, fallback: str = "Sheet") -> str:
    """A sheet name made safe as part of a file name: forbidden characters
    become "_", trailing dots and spaces (which Windows drops) are removed."""
    out = _UNSAFE_CHARS.sub("_", name).rstrip(". ").strip()
    return out or fallback


def sheet_file_names(target: Path, sheets: List[str]) -> List[Path]:
    """One file per sheet: <stem>-<sheet><ext> beside `target` (Q-5,
    CAD Convert's own names). Two sheets that become the same name get " (2)",
    " (3)", compared without case as Windows does."""
    seen: Set[str] = set()
    out: List[Path] = []
    for sheet in sheets:
        part, n = safe_part(str(sheet)), 1
        name = f"{target.stem}-{part}"
        while name.lower() in seen:
            n += 1
            name = f"{target.stem}-{part} ({n})"
        seen.add(name.lower())
        out.append(target.with_name(name + target.suffix))
    return out


# Readable names for the preferences a run changes (messages and the log).
PREF_LABELS = {
    "swStepAP": "STEP AP",
    "swDxfMultiSheetOption": "DXF/DWG sheet option",
    "swImportStlVrmlModelType": "mesh import body type",
    "swMultiCAD_Enable3DInterconnect": "3D Interconnect",
}


class ConversionError(Exception):
    """This file failed; the session is still usable."""


class SessionDead(Exception):
    """SOLIDWORKS stopped responding; the session must be restarted."""


class PreferenceError(RuntimeError):
    """SOLIDWORKS did not take a preference value (M5, CC-26). Exporting under
    a setting other than the one chosen would give wrong files with a clean
    report, so the run stops before the first file."""

    def __init__(self, name: str, wanted: Any, now: Any) -> None:
        self.name, self.wanted, self.now = name, wanted, now
        self.label = PREF_LABELS.get(name, name)
        self.title = f"SOLIDWORKS did not accept the {self.label} setting, so nothing was converted."
        self.row = f"Not converted: SOLIDWORKS did not accept the {self.label} setting."
        super().__init__(f"SOLIDWORKS did not accept {name} = {wanted}; it reads {now}.")


class JournalError(PreferenceError):
    """The original preference values could not be recorded, so none is
    changed: without the record a crash would leave them changed (CC-39)."""

    def __init__(self, path: Path, exc: BaseException) -> None:
        RuntimeError.__init__(self, f"The original SOLIDWORKS preferences could not be recorded "
                                    f"in {path} ({exc}), so none was changed.")
        self.name, self.wanted, self.now = path.name, None, None
        self.label = "preference record"
        self.title = ("CAD Convert could not record your SOLIDWORKS preferences before changing "
                      "them, so nothing was converted.")
        self.row = "Not converted: the original SOLIDWORKS preferences could not be recorded first."


def _call(obj: Any, name: str, *args: Any) -> Any:
    """Call a SOLIDWORKS method that returns a plain value.

    Dynamic dispatch sometimes invokes a no-argument method on attribute
    access (model.GetTitle yields the string). This accepts both forms. Do not
    use it for members that return COM objects.
    """
    attr = getattr(obj, name)
    if args:
        return attr(*args)
    return attr() if callable(attr) else attr


def _short(exc: BaseException) -> str:
    hr = _hresult(exc)
    args = getattr(exc, "args", ())
    text = args[1] if len(args) > 1 and isinstance(args[1], str) else str(exc)
    return f"{text} 0x{hr & _HRESULT_MASK:08X}" if isinstance(hr, int) else text


def _hresult(exc: BaseException) -> Optional[int]:
    hr = getattr(exc, "hresult", None)
    if hr is None and getattr(exc, "args", None):
        first = exc.args[0]
        if isinstance(first, int):
            hr = first
    return hr


class SolidWorksSession:
    SETTLE_SECONDS = SETTLE_S  # pause after startup before the first document (tests set 0)
    # Original preference values are journalled here before the first change
    # and the file is deleted once they are restored. If SOLIDWORKS or this
    # tool dies first, the next start restores them (CC-11). None = default
    # location in the settings folder.
    restore_path: Optional[Path] = None

    def __init__(self, settings: cfg.Settings) -> None:
        self.s = settings
        self.app: Any = None
        self.attached = False
        self.consts = SwConstants()
        self.revision = ""
        # Original preference values, kept across crash restarts so a value
        # this tool set is never mistaken for the user's own.
        self._originals: Dict[Tuple[str, int], Any] = {}
        self._names: Dict[Tuple[str, int], str] = {}   # preference names, for messages
        # Values read back after prepare(), by preference name: what is in
        # effect, which the window and the log report instead of the request.
        self.in_effect: Dict[str, Any] = {}
        # "STEP AP is 214, yours was 203" for each preference a restore could
        # not put back; restore.json is kept and tried again next start.
        self.restore_failures: List[str] = []
        self._doc_visible_off = False
        self._com = None
        self._prepared: Optional[Tuple[InputFormat, OutputFormat]] = None
        self.step = ""                     # last SOLIDWORKS call, for crash reports

    # ------------------------------------------------------------------ start
    @property
    def owns_instance(self) -> bool:
        return self.app is not None and not self.attached

    def start(self) -> str:
        import pythoncom  # type: ignore
        import pywintypes  # type: ignore
        import win32com.client.dynamic as dyn  # type: ignore

        self._com = pythoncom
        pythoncom.CoInitialize()
        prog_id = self.s.prog_id or cfg.DEFAULT_PROG_ID
        try:
            clsid = pywintypes.IID(prog_id)
        except pywintypes.com_error as exc:
            raise RuntimeError(
                f"'{prog_id}' is not registered. Is SOLIDWORKS installed?") from exc

        try:
            unk = pythoncom.GetActiveObject(clsid)
            self.app = dyn.Dispatch(unk.QueryInterface(pythoncom.IID_IDispatch))
            self.attached = True
            log.info("Attached to the running SOLIDWORKS session.")
        except pywintypes.com_error:
            log.info("Starting SOLIDWORKS (%s) ...", prog_id)
            self.app = dyn.Dispatch(prog_id)
            self.attached = False

        self._wait_ready(timeout=START_TIMEOUT_S)
        if not self.attached:
            self.app.Visible = bool(self.s.show_window)
        self.revision = str(_call(self.app, "RevisionNumber"))
        install_dir = str(_call(self.app, "GetExecutablePath") or "")
        self.consts.load_typelib(install_dir)
        self._recover_journal()
        return self.describe()

    def describe(self) -> str:
        year = ""
        try:
            year = str(release_year(int(self.revision.split(".")[0])))
        except (ValueError, IndexError):
            pass
        mode = "attached" if self.attached else "own instance"
        return f"SOLIDWORKS {year or self.revision}, {mode}"

    def _wait_ready(self, timeout: float) -> None:
        """Wait until SOLIDWORKS answers, then until its startup has finished.

        RevisionNumber answers while add-ins and the licence check are still
        loading; opening a document in that window can crash SOLIDWORKS.
        StartupProcessCompleted (SOLIDWORKS 2016+) reports the real end of
        startup. A short settle delay follows either way.
        """
        end = time.monotonic() + timeout
        last: Optional[BaseException] = None
        while time.monotonic() < end:
            try:
                _call(self.app, "RevisionNumber")
                break
            except Exception as exc:  # noqa: BLE001 - still starting
                last = exc
                time.sleep(START_POLL_S)
        else:
            raise RuntimeError(f"SOLIDWORKS did not become ready: {last}")
        while time.monotonic() < end:
            try:
                if bool(self.app.StartupProcessCompleted):
                    break
            except Exception:  # noqa: BLE001 - property missing on old releases
                break
            time.sleep(STARTUP_DONE_POLL_S)
        if not self.attached:
            time.sleep(self.SETTLE_SECONDS)

    def is_alive(self) -> bool:
        try:
            _call(self.app, "RevisionNumber")
            return True
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------- preferences
    # Set*UserPreference* returns True if the value was set (API Help). The
    # value read back afterwards is the authority, because late binding and
    # the test stand-ins can return None (M5, CC-26).
    def _set_toggle(self, name: str, value: bool) -> None:
        idx = self.consts.get(name)
        if idx is None:
            log.warning("Preference %s not available in this release; left unchanged.", name)
            return
        self._step = f"GetUserPreferenceToggle({name})"
        old = bool(_call(self.app, "GetUserPreferenceToggle", idx))
        self._originals.setdefault(("toggle", idx), old)
        self._names[("toggle", idx)] = name
        now = old
        if old != value:
            self._save_journal()
            self._step = f"SetUserPreferenceToggle({name})"
            ok = self.app.SetUserPreferenceToggle(idx, bool(value))
            now = bool(_call(self.app, "GetUserPreferenceToggle", idx))
            if ok is False or now != bool(value):
                raise PreferenceError(name, bool(value), now)
        self.in_effect[name] = now

    def _set_int(self, name: str, value: Optional[int]) -> None:
        idx = self.consts.get(name)
        if idx is None or value is None:
            log.warning("Preference %s not available in this release; left unchanged.", name)
            return
        self._step = f"GetUserPreferenceIntegerValue({name})"
        old = int(_call(self.app, "GetUserPreferenceIntegerValue", idx))
        self._originals.setdefault(("int", idx), old)
        self._names[("int", idx)] = name
        now = old
        if old != value:
            self._save_journal()
            self._step = f"SetUserPreferenceIntegerValue({name})"
            ok = self.app.SetUserPreferenceIntegerValue(idx, int(value))
            now = int(_call(self.app, "GetUserPreferenceIntegerValue", idx))
            if ok is False or now != int(value):
                raise PreferenceError(name, int(value), now)
        self.in_effect[name] = now

    def prepare(self, src: InputFormat, dst: OutputFormat) -> None:
        """Apply the run's import/export preferences (restored on close).
        Raises PreferenceError if SOLIDWORKS does not take one."""
        self._prepared = (src, dst)
        self.in_effect = {}
        if src.method != OPEN_NATIVE:
            self._set_toggle("swMultiCAD_Enable3DInterconnect", bool(self.s.use_3d_interconnect))
        if src.method == OPEN_MESH:
            member = {cfg.MESH_SOLID: "swImportStlVrmlModelType_Solid",
                      cfg.MESH_SURFACE: "swImportStlVrmlModelType_Surface",
                      cfg.MESH_GRAPHICS: "swImportStlVrmlModelType_Graphics"}[self.s.mesh_import_as]
            self._set_int("swImportStlVrmlModelType", self.consts.get(member))
        if dst.uses_step_ap:
            # Only the values SOLIDWORKS Save As accepts reach the preference (CC-19)
            ap = int(self.s.step_ap) if int(self.s.step_ap) in STEP_APS else STEP_AP_DEFAULT
            self._set_int("swStepAP", ap)
        if dst.sheet_option:
            # One file per sheet is done here, sheet by sheet, under names
            # CAD Convert chooses (see _save_sheets), so SOLIDWORKS is asked
            # for the active sheet only. Its own separate-sheet naming is not
            # relied on (C1).
            member = {cfg.DXF_ACTIVE: "swDxfActiveSheetOnly",
                      cfg.DXF_ONE_FILE: "swDxfMultiSheet",
                      cfg.DXF_SEPARATE: "swDxfActiveSheetOnly"}[self.s.dxf_sheets]
            self._set_int("swDxfMultiSheetOption", self.consts.get(member))
        if self.in_effect:
            log.info("In effect (read back from SOLIDWORKS): %s",
                     ", ".join(f"{k} = {v}" for k, v in self.in_effect.items()))
        if dst.needs_visible_window and not self.attached:
            # Raster export renders the graphics area; it must exist.
            self.app.Visible = True
        if self.s.fast_mode:
            try:
                self._step = "CommandInProgress"
                self.app.CommandInProgress = True
            except Exception:  # noqa: BLE001 - optional speed-up
                pass

    def _restore_prefs(self) -> None:
        if self._apply_prefs(self._originals, self._names):
            self._clear_journal()
        self._originals.clear()

    def _apply_prefs(self, prefs: Dict[Tuple[str, int], Any],
                     names: Dict[Tuple[str, int], str]) -> bool:
        """Put each preference back and read it back. On any mismatch the
        journal is kept (the caller does not clear it) and the failure is
        recorded in restore_failures for the window."""
        ok = True
        for (kind, idx), old in prefs.items():
            name = names.get((kind, idx), str(idx))
            want = bool(old) if kind == "toggle" else int(old)
            try:
                if kind == "toggle":
                    self.app.SetUserPreferenceToggle(idx, want)
                    now = bool(_call(self.app, "GetUserPreferenceToggle", idx))
                else:
                    self.app.SetUserPreferenceIntegerValue(idx, want)
                    now = int(_call(self.app, "GetUserPreferenceIntegerValue", idx))
            except Exception as exc:  # noqa: BLE001
                ok = False
                log.warning("Could not restore preference %s: %s", name, _short(exc))
                self.restore_failures.append(
                    f"{PREF_LABELS.get(name, name)} could not be set back to {want}")
                continue
            if now != want:
                ok = False
                log.warning("Preference %s not restored: it reads %s, the original was %s.",
                            name, now, want)
                self.restore_failures.append(
                    f"{PREF_LABELS.get(name, name)} is {now}, yours was {want}")
        return ok

    # ---------------------------------------------- preference journal
    # restore.json holds one section per SOLIDWORKS major revision:
    #   {"version": 2, "revisions": {"33": [[kind, index, value, name], ...]}}
    # A section is applied and removed only by a session on that revision; the
    # others stay until that release is used again (CC-40). The v1.1.x-v1.2.0
    # form {"revision": "33", "prefs": [...]} is read as one section.
    def _journal(self) -> Path:
        return self.restore_path or (cfg.settings_dir() / "restore.json")

    def _major(self) -> str:
        return self.revision.split(".")[0]

    def _read_journal(self) -> Dict[str, List[Any]]:
        """Sections by revision; {} when there is no journal. Raises
        ValueError for one that cannot be read as a journal, OSError when it
        cannot be read at all."""
        try:
            data = json.loads(self._journal().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if isinstance(data, dict) and data.get("version") == JOURNAL_VERSION:
            revs = data.get("revisions")
            if isinstance(revs, dict) and all(isinstance(v, list) for v in revs.values()):
                return {str(k): v for k, v in revs.items()}
        elif isinstance(data, dict) and "revision" in data and isinstance(data.get("prefs", []), list):
            return {str(data["revision"]): data.get("prefs", [])}
        raise ValueError("not a preference journal")

    def _set_journal_aside(self, why: BaseException) -> None:
        """An unreadable journal is renamed, never deleted: it may still be the
        only record of someone's preferences."""
        path = self._journal()
        try:
            bad = stamped(path, ".bad-" + stamp())
            os.replace(path, bad)
            log.warning("Set aside unreadable %s as %s: %s", path, bad.name, why)
        except OSError as exc:
            log.warning("Unreadable %s (%s) could not be set aside: %s", path, why, exc)

    def _write_journal(self, revs: Dict[str, List[Any]]) -> None:
        path = self._journal()
        if not revs:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": JOURNAL_VERSION, "revisions": revs}), encoding="utf-8")
        tmp.replace(path)

    def _save_journal(self) -> None:
        """Record the original values before the first change. Raises
        JournalError, and nothing is changed, if they cannot be recorded (CC-39)."""
        rows = [[k, i, v, self._names.get((k, i), "")] for (k, i), v in self._originals.items()]
        try:
            try:
                revs = self._read_journal()
            except ValueError as exc:
                self._set_journal_aside(exc)
                revs = {}
            revs[self._major()] = rows
            self._write_journal(revs)
        except OSError as exc:
            raise JournalError(self._journal(), exc) from exc

    def _clear_journal(self) -> None:
        """Remove this revision's section; the file goes with the last one."""
        try:
            revs = self._read_journal()
            revs.pop(self._major(), None)
            self._write_journal(revs)
        except (OSError, ValueError) as exc:
            log.warning("Could not update %s: %s", self._journal(), exc)

    def _recover_journal(self) -> None:
        """Restore preferences an interrupted run left changed in this release.

        Only the holder of the batch lock may do this. Then no other batch is
        running, so any journal found is a leftover, never a live run's. In
        v1.1.0 a second session (the CLI or --diagnose beside a running window)
        read the live journal and reset the running batch's STEP AP (CC-25).
        """
        path = self._journal()
        if not path.exists():
            return
        if not coord.batch_lock_held():
            log.warning("%s exists but this session does not hold the batch lock; "
                        "left for the batch that does.", path)
            return
        try:
            revs = self._read_journal()
        except (OSError, ValueError) as exc:
            self._set_journal_aside(exc)
            return
        others = sorted(r for r in revs if r != self._major())
        if others:
            log.info("%s also holds preferences for SOLIDWORKS revision %s; they are restored "
                     "when that release is used again.", path, ", ".join(others))
        rows = revs.get(self._major())
        if rows is None:
            return
        prefs: Dict[Tuple[str, int], Any] = {}
        names: Dict[Tuple[str, int], str] = {}
        for row in rows:
            try:
                k, i, v, *name = row          # name added in v1.1.1; older journals have none
                if k not in ("toggle", "int"):
                    continue
                prefs[(str(k), int(i))] = v
                if name and name[0]:
                    names[(str(k), int(i))] = str(name[0])
            except (TypeError, ValueError):
                log.warning("Ignoring an unreadable entry in %s: %r", path, row)
        if not prefs:
            self._clear_journal()
        elif self._apply_prefs(prefs, names):
            log.info("Restored %d SOLIDWORKS preference(s) an interrupted run left changed.",
                     len(prefs))
            self._clear_journal()

    # ------------------------------------------------------------ helpers
    def _byref_int(self) -> Any:
        from win32com.client import VARIANT  # type: ignore
        return VARIANT(self._com.VT_BYREF | self._com.VT_I4, 0)

    def _null_dispatch(self) -> Any:
        from win32com.client import VARIANT  # type: ignore
        return VARIANT(self._com.VT_DISPATCH, None)

    def _str_array(self, items: List[str]) -> Any:
        from win32com.client import VARIANT  # type: ignore
        return VARIANT(self._com.VT_ARRAY | self._com.VT_BSTR, list(items))

    def _open_titles(self) -> Set[str]:
        titles: Set[str] = set()
        docs = _call(self.app, "GetDocuments")
        for d in docs or ():
            try:
                titles.add(str(_call(d, "GetTitle")))
            except Exception:  # noqa: BLE001
                continue
        return titles

    def _doc_visible(self, visible: bool) -> None:
        for t in DOC_TYPE_BY_KIND.values():
            try:
                self.app.DocumentVisible(visible, t)
            except Exception:  # noqa: BLE001
                pass

    @property
    def _step(self) -> str:
        return self.step

    @_step.setter
    def _step(self, name: str) -> None:
        self.step = name
        log.debug("  -> %s", name)

    def _check_dead(self, exc: BaseException) -> None:
        if _hresult(exc) in _DEAD_HRESULTS or not self.is_alive():
            raise SessionDead(f"SOLIDWORKS stopped responding during {self.step} "
                              f"({_short(exc)}).") from exc

    # ----------------------------------------------------------- convert
    def convert(self, source: Path, target: Path, src: InputFormat,
                dst: OutputFormat) -> Tuple[str, str]:
        """Open `source`, save it as `target`. Returns (kind, warnings).

        The caller owns the outputs: it passes a target inside an empty
        staging folder and takes every file found there (output_txn, M1).

        Paths are made absolute with abspath, not resolve(): on Windows,
        resolve() turns a mapped drive (Z:\\) into its UNC path, and SOLIDWORKS
        then saw \\\\server\\share paths the user never chose (C2).
        """
        source = Path(os.path.abspath(source))
        target = Path(os.path.abspath(target))
        target.parent.mkdir(parents=True, exist_ok=True)
        hide = self.s.fast_mode and not dst.needs_visible_window
        model = None
        before: Set[str] = set()
        try:
            self._step = "GetDocuments"
            before = self._open_titles()
            if hide:
                self._step = "DocumentVisible"
                self._doc_visible(False)
                self._doc_visible_off = True
            model = self._open(source, src)
            self._step = "GetType"
            kind = KIND_BY_DOC_TYPE.get(int(_call(model, "GetType")), "")
            if kind not in dst.kinds:
                raise ConversionError(
                    f"Opened as a {kind or 'unknown document'}; {dst.label} can only be "
                    f"saved from a {'/'.join(sorted(dst.kinds))}.")
            if dst.sheet_option and self.s.dxf_sheets == cfg.DXF_SEPARATE and kind == DRAWING:
                warnings = self._save_sheets(model, target, kind, dst)
            else:
                warnings = self._save(model, target, kind, dst)
            return kind, warnings
        except (ConversionError, SessionDead):
            raise
        except Exception as exc:  # noqa: BLE001
            self._check_dead(exc)
            raise ConversionError(f"{type(exc).__name__}: {exc}") from exc
        finally:
            if self._doc_visible_off:
                self._doc_visible(True)
                self._doc_visible_off = False
            self._close_new(model, before)

    def _open(self, path: Path, src: InputFormat) -> Any:
        err, warn = self._byref_int(), self._byref_int()
        if src.method == OPEN_NATIVE:
            doc_type = {PART: "swDocPART", ASSEMBLY: "swDocASSEMBLY",
                        DRAWING: "swDocDRAWING"}[src.native_kind or PART]
            opts = (self.consts.require("swOpenDocOptions_Silent")
                    | self.consts.require("swOpenDocOptions_ReadOnly"))
            self._step = "OpenDoc6"
            model = self.app.OpenDoc6(str(path), self.consts.require(doc_type), opts, "", err, warn)
            if warn.value:
                log.info("  open warnings: %s",
                         self.consts.describe("swFileLoadWarning_e", warn.value) or warn.value)
        else:
            import_data = None
            try:
                self._step = "GetImportFileData"
                import_data = self.app.GetImportFileData(str(path))
            except Exception:  # noqa: BLE001 - not every format has import data
                import_data = None
            if src.method == OPEN_DXF or self.s.use_3d_interconnect:
                arg = ""
            else:
                arg = "r"
            self._step = "LoadFile4"
            model = self.app.LoadFile4(str(path), arg,
                                       import_data if import_data is not None else self._null_dispatch(),
                                       err)
        if model is None:
            detail = self.consts.describe("swFileLoadError_e", err.value) or f"error code {err.value}"
            raise ConversionError(f"Could not open: {detail}.")
        return model

    def _save(self, model: Any, target: Path, kind: str, dst: OutputFormat) -> str:
        err, warn = self._byref_int(), self._byref_int()
        opts = (self.consts.require("swSaveAsOptions_Silent")
                | self.consts.require("swSaveAsOptions_Copy"))
        export_data: Any = self._null_dispatch()
        if dst.all_sheets and kind == DRAWING:
            self._step = "ExportPdfData"
            pdf = self.app.GetExportFileData(self.consts.require("swExportPdfData"))
            sheets = list(_call(model, "GetSheetNames") or ())
            if pdf is not None and sheets:
                pdf.SetSheets(self.consts.require("swExportData_ExportSpecifiedSheets"),
                              self._str_array(sheets))
                export_data = pdf
        self._step = "Extension"
        ext = model.Extension
        self._step = "SaveAs"
        ok = ext.SaveAs(str(target), self.consts.require("swSaveAsCurrentVersion"),
                        opts, export_data, err, warn)
        if not ok or err.value:
            detail = self.consts.describe("swFileSaveError_e", err.value) or f"error code {err.value}"
            raise ConversionError(f"Save failed: {detail}.")
        return self.consts.describe("swFileSaveWarning_e", warn.value) if warn.value else ""

    def _save_sheets(self, model: Any, target: Path, kind: str, dst: OutputFormat) -> str:
        """One file per sheet, after SOLIDWORKS's own API example: activate
        each sheet and save the active sheet under a name chosen here. The
        document is open read-only and never saved. The sheet that was active
        is activated again at the end, in case the document is the user's."""
        self._step = "GetSheetNames"
        sheets = [str(x) for x in (_call(model, "GetSheetNames") or ())]
        if not sheets:
            return self._save(model, target, kind, dst)
        original = self._active_sheet(model)
        warnings: List[str] = []
        try:
            for sheet, out in zip(sheets, sheet_file_names(target, sheets), strict=True):
                self._step = f"ActivateSheet({sheet})"
                if model.ActivateSheet(sheet) is False:
                    raise ConversionError(f"Sheet {sheet} could not be activated.")
                w = self._save(model, out, kind, dst)
                if w:
                    warnings.append(f"{sheet}: {w}")
        finally:
            if original and original != self._active_sheet(model):
                try:
                    model.ActivateSheet(original)
                except Exception:  # noqa: BLE001 - the save result stands
                    log.warning("  could not reactivate sheet %s", original)
        return "; ".join(warnings)

    @staticmethod
    def _active_sheet(model: Any) -> str:
        try:
            sheet = model.GetCurrentSheet()
            return str(_call(sheet, "GetName")) if sheet is not None else ""
        except Exception:  # noqa: BLE001 - optional
            return ""

    def _close_new(self, model: Any, before: Set[str]) -> None:
        """Close the converted document and anything it pulled in, never a
        document the user already had or may be working on (CC-6).

        - The converted document is closed only if it was not open before this
          file started. If the user already had the source open, OpenDoc6
          returns their document; it is left open, with any unsaved edits.
        - Other documents that appeared during this file and have no path on
          disk (component documents created by an assembly import) are closed
          only in an own instance. In attached mode the user may have started
          a new, unsaved document during the file, and the two cannot be told
          apart, so they are left open and logged.
        - A new document that has a path is always left open and logged.
        """
        if not self.is_alive():
            return
        try:
            self._step = "CloseDoc"
            if model is not None:
                title = str(_call(model, "GetTitle"))
                if title in before:
                    log.info("  left open (was already open in SOLIDWORKS): %s", title)
                else:
                    self.app.CloseDoc(title)
            new = self._open_titles() - before
            if not new:
                return
            for d in _call(self.app, "GetDocuments") or ():
                title = str(_call(d, "GetTitle"))
                if title not in new:
                    continue
                if str(_call(d, "GetPathName") or ""):
                    log.info("  left open (has a path, may be yours): %s", title)
                elif self.attached:
                    log.info("  left open (attached session, may be yours): %s", title)
                else:
                    self.app.CloseDoc(title)
        except Exception as exc:  # noqa: BLE001
            log.warning("  could not close documents: %s", exc)

    # ------------------------------------------------------- lifecycle
    def restart(self) -> str:
        """Restart an own instance (memory release) or replace a dead one."""
        src_dst = self._prepared
        self.close(quit_app=not self.attached)
        self.start()
        if src_dst:
            self.prepare(*src_dst)
        return self.describe()

    def close(self, quit_app: Optional[bool] = None) -> None:
        if self.app is None:
            return
        alive = self.is_alive()
        if alive:
            if self.s.fast_mode:
                try:
                    self.app.CommandInProgress = False
                except Exception:  # noqa: BLE001
                    pass
            self._restore_prefs()
        # When the process is gone, the originals are kept: restart() calls
        # prepare() again on the new process and the final close restores them.
        if quit_app is None:
            quit_app = not self.attached
        if quit_app and alive:
            try:
                self.app.ExitApp()
            except Exception:  # noqa: BLE001
                pass
        self.app = None
        try:
            self._com.CoUninitialize()
        except Exception:  # noqa: BLE001
            pass
