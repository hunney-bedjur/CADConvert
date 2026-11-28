"""Release gate for the hash locks (P-13, P-14).

The build and the CI tool step install only from these files; v1.2.0 shipped
without them, so every CI security gate after the unit tests could never run.
This check fails with the remedy instead of a pip error halfway through CI.

Run: python tests/check_locks.py        exit status 1 if a lock is missing or
                                        a requirement in it carries no hash
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parents[1]
LOCKS = ("requirements-dev.lock", "packaging/requirements-build.lock")
REMEDY = "Generate both on Windows with packaging\\lock.ps1 and commit them."


def problems(text: str) -> List[str]:
    """Requirements in a pip-compile lock that carry no --hash."""
    out: List[str] = []
    req, hashed = "", False
    for raw in text.splitlines() + [""]:
        line = raw.split("#", 1)[0].rstrip()
        if line and not raw[:1].isspace() and not line.startswith("-"):
            if req and not hashed:
                out.append(req)
            req, hashed = line.rstrip("\\").strip(), False
        if "--hash=sha256:" in line:
            hashed = True
        if not line and req:
            if not hashed:
                out.append(req)
            req = ""
    return out


def main() -> int:
    failed = 0
    for rel in LOCKS:
        p = ROOT / rel
        if not p.is_file():
            print(f"{rel}: missing. {REMEDY}")
            failed += 1
            continue
        bad = problems(p.read_text(encoding="utf-8"))
        if not any(ln.strip() and not ln.lstrip().startswith("#")
                   for ln in p.read_text(encoding="utf-8").splitlines()):
            print(f"{rel}: empty. {REMEDY}")
            failed += 1
        for req in bad:
            print(f"{rel}: {req} has no --hash. {REMEDY}")
            failed += 1
    print(f"{failed} lock problem(s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
