"""SOLIDWORKS enumeration values.

Values are read at run time from swconst.tlb in the SOLIDWORKS install folder,
so the tool uses the numbers of whichever release is installed. FALLBACK holds
values that have been stable across releases and are documented in the API
help; it is used only when the type library cannot be read. A preference with
no resolvable value is skipped with a logged warning, never guessed.
"""
from __future__ import annotations

import logging
import os
from typing import Dict, Iterable, List, Optional

log = logging.getLogger("cadconvert")

FALLBACK: Dict[str, int] = {
    # swDocumentTypes_e
    "swDocPART": 1, "swDocASSEMBLY": 2, "swDocDRAWING": 3,
    # swOpenDocOptions_e
    "swOpenDocOptions_Silent": 1, "swOpenDocOptions_ReadOnly": 2,
    # swSaveAsVersion_e / swSaveAsOptions_e
    "swSaveAsCurrentVersion": 0,
    "swSaveAsOptions_Silent": 1, "swSaveAsOptions_Copy": 2,
    # swExportDataFileType_e
    "swExportPdfData": 1,
    # swExportDataSheetsToExport_e
    "swExportData_ExportCurrentSheet": 1,
    "swExportData_ExportAllSheets": 2,
    "swExportData_ExportSpecifiedSheets": 3,
    # swImportStlVrmlModelType_e (0 graphics, 1 surface, 2 solid as reported
    # on the SOLIDWORKS forum; normally superseded by the type library)
    "swImportStlVrmlModelType_Graphics": 0,
    "swImportStlVrmlModelType_Surface": 1,
    "swImportStlVrmlModelType_Solid": 2,
}

# TYPEATTR as a tuple (older pywin32): cVars, the number of enum members, is item 7
_TYPEATTR_CVARS = 7

# Enumerations decoded into readable error / warning text
FLAG_ENUMS = ("swFileLoadError_e", "swFileLoadWarning_e",
              "swFileSaveError_e", "swFileSaveWarning_e")


class SwConstants:
    def __init__(self) -> None:
        self.values: Dict[str, int] = {}
        self.enums: Dict[str, Dict[str, int]] = {}
        self.source = "fallback"

    # -- loading ------------------------------------------------------------
    def load_typelib(self, install_dir: Optional[str]) -> bool:
        """Read every enum in swconst.tlb. Returns True on success."""
        if not install_dir:
            return False
        candidates = [os.path.join(install_dir, "swconst.tlb"),
                      os.path.join(os.path.dirname(install_dir.rstrip("\\/")), "swconst.tlb")]
        path = next((c for c in candidates if os.path.isfile(c)), None)
        if path is None:
            log.warning("swconst.tlb not found under %s; using built-in values.", install_dir)
            return False
        try:
            import pythoncom  # type: ignore
            tlb = pythoncom.LoadTypeLib(path)
            for i in range(tlb.GetTypeInfoCount()):
                if tlb.GetTypeInfoType(i) != pythoncom.TKIND_ENUM:
                    continue
                enum_name = tlb.GetDocumentation(i)[0]
                info = tlb.GetTypeInfo(i)
                attr = info.GetTypeAttr()
                count = getattr(attr, "cVars", None)
                if count is None:
                    count = attr[_TYPEATTR_CVARS]
                members: Dict[str, int] = {}
                for j in range(count):
                    vd = info.GetVarDesc(j)
                    name = info.GetNames(vd.memid)[0]
                    try:
                        members[name] = int(vd.value)
                    except (TypeError, ValueError):
                        continue
                self.enums[enum_name] = members
                self.values.update(members)
            self.source = path
            log.info("Read %d enumerations from %s", len(self.enums), path)
            return True
        except Exception as exc:  # noqa: BLE001 - any COM/typelib failure
            log.warning("Could not read %s (%s); using built-in values.", path, exc)
            return False

    # -- lookup ---------------------------------------------------------------
    def get(self, name: str) -> Optional[int]:
        if name in self.values:
            return self.values[name]
        return FALLBACK.get(name)

    def require(self, name: str) -> int:
        v = self.get(name)
        if v is None:
            raise KeyError(f"SOLIDWORKS constant {name} is not available.")
        return v

    def decode_flags(self, enum_name: str, value: int) -> List[str]:
        """Bit-flag value -> member names. Unknown bits are shown as hex."""
        if not value:
            return []
        members = self.enums.get(enum_name, {})
        names: List[str] = []
        rest = value
        for name, bit in sorted(members.items(), key=lambda kv: kv[1]):
            if bit > 0 and (bit & (bit - 1)) == 0 and value & bit:
                names.append(name)
                rest &= ~bit
        if rest:
            names.append(f"0x{rest:X}")
        return names

    def describe(self, enum_name: str, value: int) -> str:
        """'swFileNotFoundError (code 2)', or '' when the enum is not loaded."""
        if not value or enum_name not in self.enums:
            return ""
        names = self.decode_flags(enum_name, value)
        return f"{', '.join(names)} (code {value})"


def first_available(consts: SwConstants, names: Iterable[str]) -> Optional[int]:
    for n in names:
        v = consts.get(n)
        if v is not None:
            return v
    return None
