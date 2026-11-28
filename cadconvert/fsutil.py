"""Small file-name helpers shared by the destination record and the preference
journal. No SOLIDWORKS dependency."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

STAMP_FORMAT = "%Y%m%d-%H%M%S"   # local time, to the second, in set-aside and report names


def stamp() -> str:
    return datetime.now().strftime(STAMP_FORMAT)


def stamped(path: Path, suffix: str) -> Path:
    """`<path><suffix>`, or `<path><suffix>-2`, -3 ... if that name is taken,
    so a file set aside is never replaced by one set aside in the same second
    (CC-41)."""
    cand, n = path.with_name(path.name + suffix), 1
    while os.path.lexists(cand):
        n += 1
        cand = path.with_name(f"{path.name}{suffix}-{n}")
    return cand
