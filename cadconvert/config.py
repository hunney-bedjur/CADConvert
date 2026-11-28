"""Settings, persisted to %APPDATA%\\HunneyBedjursCADConvert\\settings.json.

Every key falls back to its default when missing or unrecognised, so a newer
release reads an older file without migration. A value that is present but
not accepted is reported (load() returns the reset keys), so the window and
the command line can say which saved setting was not used (CC-27). Writes go
through a .tmp sibling and Path.replace() (atomic on Windows and POSIX).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import APPDATA_FOLDER
from .formats import STEP_AP_DEFAULT, STEP_APS, resolve_input, resolve_output

EXISTING_SKIP = "skip"
EXISTING_OVERWRITE = "overwrite"
EXISTING_RENAME = "rename"

DXF_ACTIVE = "active"
DXF_ONE_FILE = "one_file"
DXF_SEPARATE = "separate"

MESH_SOLID = "solid"
MESH_SURFACE = "surface"
MESH_GRAPHICS = "graphics"

DEFAULT_SOURCE_FORMAT = "sldprt"         # format key; the window and the CLI start from it
DEFAULT_TARGET_FORMAT = "step"           # format key
DEFAULT_PROG_ID = "SldWorks.Application"  # version-independent ProgID: the newest registered release
RESTART_EVERY_DEFAULT = 50   # files between SOLIDWORKS restarts in an own instance; 0 = never
JSON_INDENT = 2              # settings.json is meant to be readable by hand


@dataclass
class Settings:
    # Run
    source_dir: str = ""
    dest_dir: str = ""
    source_format: str = DEFAULT_SOURCE_FORMAT
    target_format: str = DEFAULT_TARGET_FORMAT
    recursive: bool = True
    mirror_tree: bool = True
    existing: str = EXISTING_SKIP
    write_report: bool = True
    # SOLIDWORKS session
    prog_id: str = DEFAULT_PROG_ID           # e.g. SldWorks.Application.33 for 2025
    # v0.2.1: replaces "visible" (default hidden). A key name change, so an
    # older settings.json falls back to the safe default of a visible window.
    show_window: bool = True
    fast_mode: bool = False                  # hide documents + suspend redraw
    restart_every: int = RESTART_EVERY_DEFAULT   # files; 0 = never (own instance only)
    # Import
    use_3d_interconnect: bool = False
    mesh_import_as: str = MESH_SOLID
    # Export
    step_ap: int = STEP_AP_DEFAULT           # one of formats.STEP_APS
    dxf_sheets: str = DXF_SEPARATE

    @classmethod
    def defaults(cls) -> "Settings":
        return cls()


PROG_ID_RE = re.compile(r"SldWorks\.Application(\.\d{1,3})?")
FOLDER_KEYS = ("source_dir", "dest_dir")

_VALID = {
    "existing": {EXISTING_SKIP, EXISTING_OVERWRITE, EXISTING_RENAME},
    "dxf_sheets": {DXF_ACTIVE, DXF_ONE_FILE, DXF_SEPARATE},
    "mesh_import_as": {MESH_SOLID, MESH_SURFACE, MESH_GRAPHICS},
    # A saved 242 from v1.0.0 or earlier loads as the default (CC-19).
    "step_ap": set(STEP_APS),
}

# Format keys are checked against the registry and stored canonically
# ("stp" as a source is saved as "step"). An unknown key used to stop the
# window from starting (CC-27).
_CANONICAL = {
    "source_format": lambda v: resolve_input(v).key,
    "target_format": lambda v: resolve_output(v).key,
}


def settings_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / APPDATA_FOLDER


def settings_path() -> Path:
    return settings_dir() / "settings.json"


class _Reject(Exception):
    """A present value that is not accepted; the key falls back to its default."""


def _coerce(name: str, raw: Any, default: Any) -> Any:
    if isinstance(default, bool):
        if not isinstance(raw, bool):
            raise _Reject
        return raw
    if isinstance(default, int):
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise _Reject
        value = raw
    elif isinstance(default, str):
        if not isinstance(raw, str):
            raise _Reject
        value = raw
    else:
        raise _Reject
    canon = _CANONICAL.get(name)
    if canon is not None:
        try:
            value = canon(value)
        except KeyError:
            raise _Reject from None
    allowed = _VALID.get(name)
    if allowed is not None and value not in allowed:
        raise _Reject
    if name == "restart_every" and value < 0:
        raise _Reject
    # Only SOLIDWORKS ProgIDs: this string is passed to COM to create an
    # object, and any other registered class would be started instead (CC-10).
    if name == "prog_id" and not PROG_ID_RE.fullmatch(value):
        raise _Reject
    # Folders are stored absolute. A relative folder resolved against whatever
    # the working directory was at the time, so the window and the command
    # line could each read a different folder from one saved value (CC-29).
    if name in FOLDER_KEYS and value and not os.path.isabs(value):
        raise _Reject
    return value


def from_dict(data: Dict[str, Any], reset: Optional[List[str]] = None) -> Settings:
    """Settings from a dict. Keys whose value was present but not accepted are
    appended to `reset` (if given) and take their default."""
    s = Settings.defaults()
    if not isinstance(data, dict):
        return s
    for f in fields(Settings):
        if f.name not in data:
            continue
        try:
            setattr(s, f.name, _coerce(f.name, data[f.name], getattr(s, f.name)))
        except _Reject:
            if reset is not None:
                reset.append(f.name)
    return s


def load(path: Optional[Path] = None) -> Tuple[Settings, List[str]]:
    """(settings, reset_keys). reset_keys names every saved value that was not
    accepted and was replaced by its default; ["settings.json"] when the file
    exists but cannot be read as JSON."""
    path = path or settings_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Settings.defaults(), []
    except OSError:
        return Settings.defaults(), [path.name]
    try:
        data = json.loads(text)
    except ValueError:
        return Settings.defaults(), [path.name]
    reset: List[str] = []
    return from_dict(data, reset), reset


def raw_values(path: Optional[Path] = None) -> Dict[str, Any]:
    """The saved values as written, for logging what a reset replaced."""
    try:
        data = json.loads((path or settings_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(settings: Settings, path: Optional[Path] = None) -> Path:
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(asdict(settings), indent=JSON_INDENT), encoding="utf-8")
    tmp.replace(path)
    return path
