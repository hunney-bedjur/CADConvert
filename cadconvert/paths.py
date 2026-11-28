"""Where CAD Convert's bundled files are, from source or from an installed build.

A PyInstaller build unpacks the package and its data files under
sys._MEIPASS; a source checkout keeps them beside the code. Every file the
app reads from its own install goes through here (UI spec v3.1 §9).
"""
from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def bundle_root() -> Path:
    """The folder that holds the `cadconvert` package directory."""
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) if base else Path(__file__).resolve().parent.parent


def static_dir() -> Path:
    return bundle_root() / "cadconvert" / "ui" / "static"
