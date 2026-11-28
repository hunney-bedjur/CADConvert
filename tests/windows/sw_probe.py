"""Probes for experiments that need a real SOLIDWORKS (tests/windows/EXPERIMENTS.md).

Windows with SOLIDWORKS and pywin32 only. Run on copies, never on project
data. Each probe takes the batch lock, so it refuses to run beside a batch,
and restores every preference it changes.

    python tests\\windows\\sw_probe.py e3
    python tests\\windows\\sw_probe.py e1 C:\\copies\\three_sheets.SLDDRW C:\\scratch\\e1
    python tests\\windows\\sw_probe.py e7 C:\\copies\\bracket.SLDPRT C:\\scratch\\e7

e3  SetUserPreferenceIntegerValue(swDxfMultiSheetOption, 99): return value and read-back
e1  a drawing saved to DXF twice with "export all sheets to separate files":
    the folder listing after each save (names, overwrite or new files)
e7  one part saved to every part-capable target format, each into its own
    empty folder: the files each format writes

Prints a plain report; paste it into the next technical report.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from cadconvert import config as cfg  # noqa: E402
from cadconvert import coord  # noqa: E402
from cadconvert.formats import (DRAWING, OUTPUT_FORMATS, PART, resolve_input,  # noqa: E402
                                resolve_output)
from cadconvert.sw_session import SolidWorksSession, _call  # noqa: E402

INVALID_VALUE = 99           # not a member of swDxfMultiSheetOption_e (E-3)
SAVES = 2                    # E-1 saves the drawing this many times to one name


def listing(folder: Path) -> str:
    files = sorted(p for p in folder.iterdir() if p.is_file())
    return "\n".join(f"    {p.name}  {p.stat().st_size} bytes  mtime_ns={p.stat().st_mtime_ns}"
                     for p in files) or "    (empty)"


def e3(session: SolidWorksSession) -> None:
    name = "swDxfMultiSheetOption"
    idx = session.consts.get(name)
    if idx is None:
        print(f"E-3: {name} not in swconst.tlb; cannot probe.")
        return
    app = session.app
    before = int(_call(app, "GetUserPreferenceIntegerValue", idx))
    try:
        ret = app.SetUserPreferenceIntegerValue(idx, INVALID_VALUE)
        after = int(_call(app, "GetUserPreferenceIntegerValue", idx))
    finally:
        app.SetUserPreferenceIntegerValue(idx, before)
        restored = int(_call(app, "GetUserPreferenceIntegerValue", idx))
    print(f"E-3: {name} before={before} Set(..., {INVALID_VALUE}) returned {ret!r}, "
          f"read back {after}; restored to {restored}")


def e1(session: SolidWorksSession, drawing: Path, out: Path) -> None:
    session.s.dxf_sheets = cfg.DXF_SEPARATE
    src, dst = resolve_input("slddrw"), resolve_output("dxf")
    session.prepare(src, dst)                 # sets swDxfSeparateSheets, read back
    out.mkdir(parents=True, exist_ok=True)
    print(f"E-1: in effect {session.in_effect}")
    model = session._open(drawing, src)
    try:
        sheets = list(_call(model, "GetSheetNames") or ())
        print(f"E-1: {drawing.name} has sheets {sheets}")
        for n in range(1, SAVES + 1):
            try:
                warn = session._save(model, out / f"{drawing.stem}.dxf", DRAWING, dst)
                print(f"E-1: save {n} returned (warnings: {warn or 'none'}); folder now:")
            except Exception as exc:  # noqa: BLE001 - report, do not stop
                print(f"E-1: save {n} failed: {exc}; folder now:")
            print(listing(out))
    finally:
        session._close_new(model, set())


def e7(session: SolidWorksSession, part: Path, out: Path) -> None:
    src = resolve_input("sldprt")
    for o in OUTPUT_FORMATS:
        if PART not in o.kinds:
            continue
        folder = out / o.key
        folder.mkdir(parents=True, exist_ok=True)
        try:
            session.prepare(src, o)
            session.convert(part, folder / (part.stem + o.extension), src, o)
            print(f"E-7: {o.key:<7} ok")
        except Exception as exc:  # noqa: BLE001
            print(f"E-7: {o.key:<7} failed: {exc}")
        print(listing(folder))


def main(argv) -> int:
    if not argv or argv[0] not in ("e1", "e3", "e7"):
        print(__doc__)
        return 2
    probe = argv[0]
    with coord.BatchLock():
        session = SolidWorksSession(cfg.Settings(show_window=True))
        print(session.start())
        try:
            if probe == "e3":
                e3(session)
            elif probe == "e1":
                e1(session, Path(argv[1]).absolute(), Path(argv[2]).absolute())
            else:
                e7(session, Path(argv[1]).absolute(), Path(argv[2]).absolute())
        finally:
            session.close()
            if session.restore_failures:
                print("NOT RESTORED:", "; ".join(session.restore_failures))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
