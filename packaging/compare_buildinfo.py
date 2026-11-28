"""G-12: two builds of one commit must record the same build inputs.

Compares the [dependencies] sections of two BUILDINFO.txt files written by
packaging/build.ps1. The [build] section (time, installer hash) is expected to
differ and is ignored.

Run: python packaging/compare_buildinfo.py first/BUILDINFO.txt second/BUILDINFO.txt
Exit status 1 when the sections differ or a file has none.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional

SECTION = "dependencies"


def section(text: str, name: str = SECTION) -> Optional[Dict[str, str]]:
    """key=value pairs of one [name] section, or None when absent."""
    out: Optional[Dict[str, str]] = None
    current = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip()
            if current == name:
                out = {}
            continue
        if current == name and "=" in line and out is not None:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


def compare(a: str, b: str) -> List[str]:
    sa, sb = section(a), section(b)
    if sa is None or sb is None:
        return [f"no [{SECTION}] section in {'the first' if sa is None else 'the second'} file"]
    return [f"{k}: {sa.get(k)!r} != {sb.get(k)!r}" for k in sorted(set(sa) | set(sb))
            if sa.get(k) != sb.get(k)]


def main(argv: List[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    diffs = compare(*(Path(p).read_text(encoding="utf-8-sig") for p in argv))
    for d in diffs:
        print("DIFFERS", d)
    print("dependency sections identical" if not diffs else f"{len(diffs)} difference(s)")
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
