"""Command line front end.

Example:
    python run_cadconvert.py --src "D:\\Vendor\\STEP" --dst "D:\\Vendor\\SW" --from step --to sldprt
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import signal
import sys
from pathlib import Path
from typing import List, Optional

from . import APP_NAME, __version__
from . import config as cfg
from . import coord
from .engine import Engine
from .formats import (STEP_AP_DEFAULT, STEP_APS, check_pair, compatible_outputs, format_table,
                      resolve_input, resolve_output)
from .limits import LOG_BACKUPS, LOG_MAX_BYTES
from .scanner import STATUS_FAILED, STATUS_QUEUED, STATUS_SKIPPED

log = logging.getLogger("cadconvert")

EXIT_OK = 0          # everything converted, or nothing to do
EXIT_FAILED = 1      # a file failed, or SOLIDWORKS could not be run
EXIT_USAGE = 2       # bad arguments: unknown format, impossible pair, missing folder
EXIT_CANCELLED = 130  # stopped with Ctrl+C before every file was done (128 + SIGINT, CC-48)
EXIT_HELP = (f"Exit status: {EXIT_OK} every file converted or skipped, or nothing to do; "
             f"{EXIT_FAILED} a file failed or SOLIDWORKS could not be run; {EXIT_USAGE} a value "
             f"cannot be used; {EXIT_CANCELLED} stopped with Ctrl+C before every file was done.")


class UsageError(ValueError):
    """A command-line value that cannot be used; exit status 2 (CC-36)."""


def setup_logging(verbose: bool) -> Path:
    log_dir = cfg.settings_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "cadconvert.log"
    log.setLevel(logging.DEBUG)
    log.handlers.clear()
    # Rotated, so a log written on every run stays bounded (CC-43). DEBUG
    # stays in the file: the crash advice asks for the failing COM call.
    fh = logging.handlers.RotatingFileHandler(log_path, maxBytes=LOG_MAX_BYTES,
                                              backupCount=LOG_BACKUPS, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
    fh.setLevel(logging.DEBUG)
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(logging.Formatter("%(message)s"))
    ch.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.addHandler(fh)
    log.addHandler(ch)
    return log_path


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cadconvert",
        description=f"{APP_NAME} {__version__} - convert every file of one CAD format in a "
                    "folder to another format using SOLIDWORKS.",
        epilog=EXIT_HELP)
    p.add_argument("--src", help="Source folder to scan.")
    p.add_argument("--dst", help="Destination folder for converted files.")
    p.add_argument("--from", dest="source_format", help="Source format key, e.g. step, iges, sldprt.")
    p.add_argument("--to", dest="target_format", help="Target format key, e.g. sldprt, x_t, pdf.")
    g = p.add_argument_group("scan and output")
    g.add_argument("--no-subfolders", dest="recursive", action="store_false", default=None,
                   help="Scan the source folder only, not its subfolders.")
    g.add_argument("--subfolders", dest="recursive", action="store_true", default=None)
    g.add_argument("--flat", dest="mirror_tree", action="store_false", default=None,
                   help="Put every output directly in the destination folder.")
    g.add_argument("--mirror", dest="mirror_tree", action="store_true", default=None,
                   help="Recreate the source subfolder structure (default).")
    g.add_argument("--existing", choices=["skip", "overwrite", "rename"],
                   help="What to do when an output file already exists (default skip).")
    g.add_argument("--no-report", dest="write_report", action="store_false", default=None,
                   help="Do not write the CSV report into the destination folder.")
    o = p.add_argument_group("SOLIDWORKS options")
    o.add_argument("--step-ap", type=int, choices=list(STEP_APS),
                   help=f"STEP application protocol: {' or '.join(map(str, STEP_APS))} "
                        f"(default {STEP_AP_DEFAULT}).")
    o.add_argument("--dxf-sheets", choices=["active", "one_file", "separate"],
                   help="Multi-sheet drawings to DXF/DWG.")
    o.add_argument("--mesh-as", dest="mesh_import_as", choices=["solid", "surface", "graphics"],
                   help="Import STL/OBJ/3MF/... as solid, surface or graphics bodies.")
    o.add_argument("--interconnect", dest="use_3d_interconnect", action="store_true", default=None,
                   help="Import third-party files through 3D Interconnect.")
    o.add_argument("--no-interconnect", dest="use_3d_interconnect", action="store_false", default=None)
    o.add_argument("--hidden", dest="show_window", action="store_false", default=None,
                   help="Run SOLIDWORKS without its window (default: window shown).")
    o.add_argument("--fast", dest="fast_mode", action="store_true", default=None,
                   help="Hide documents and suspend redraws while converting. Faster; "
                        "some releases crash with it.")
    o.add_argument("--prog-id", help="COM ProgID, e.g. SldWorks.Application.33 to pick SOLIDWORKS 2025.")
    o.add_argument("--restart-every", type=int,
                   help="Restart SOLIDWORKS after N files (own instance only; 0 = never).")
    m = p.add_argument_group("other")
    m.add_argument("--dry-run", action="store_true", help="List what would be converted; open nothing.")
    m.add_argument("--diagnose", metavar="FILE",
                   help="Convert one file with the SOLIDWORKS window shown, printing every API call.")
    m.add_argument("--list-formats", action="store_true", help="Show every source and target format.")
    m.add_argument("--targets-for", metavar="FORMAT", help="List targets valid for one source format.")
    m.add_argument("--save-defaults", action="store_true",
                   help="Store these options as the defaults for later runs.")
    m.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)   # build check
    m.add_argument("-v", "--verbose", action="store_true")
    m.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    return p


FLAGS = {"source_dir": "--src", "dest_dir": "--dst", "source_format": "--from",
         "target_format": "--to", "existing": "--existing", "step_ap": "--step-ap",
         "dxf_sheets": "--dxf-sheets", "mesh_import_as": "--mesh-as", "prog_id": "--prog-id",
         "restart_every": "--restart-every"}


def _why(key: str, value: object) -> str:
    """Why a command-line value was refused, in the words the user typed."""
    flag = FLAGS.get(key, key)
    if key in ("source_format", "target_format"):
        try:
            (resolve_input if key == "source_format" else resolve_output)(str(value))
        except KeyError as exc:
            return f"{flag}: {exc.args[0]}"
    if key == "prog_id":
        return (f"{flag} {value!r} is not a SOLIDWORKS ProgID. Use SldWorks.Application, or "
                f"SldWorks.Application.<release number> such as SldWorks.Application.33.")
    if key == "restart_every":
        return f"{flag} must be 0 (never) or a number of files, not {value!r}."
    return f"{flag} {value!r} cannot be used."


def apply_args(settings: cfg.Settings, args: argparse.Namespace) -> cfg.Settings:
    """`settings` with the command line applied. Raises UsageError for any
    value given on the command line that settings validation refuses: until
    v1.2.0 it was replaced by the default and the run went ahead (CC-36)."""
    mapping = {
        "src": "source_dir", "dst": "dest_dir", "source_format": "source_format",
        "target_format": "target_format", "recursive": "recursive", "mirror_tree": "mirror_tree",
        "existing": "existing", "write_report": "write_report", "step_ap": "step_ap",
        "dxf_sheets": "dxf_sheets", "mesh_import_as": "mesh_import_as",
        "use_3d_interconnect": "use_3d_interconnect", "show_window": "show_window",
        "fast_mode": "fast_mode",
        "prog_id": "prog_id", "restart_every": "restart_every",
    }
    data = {k: getattr(settings, k) for k in mapping.values()}
    given = set()
    for arg, key in mapping.items():
        val = getattr(args, arg, None)
        if val is not None:
            given.add(key)
            # Stored absolute, against the folder the command was typed in.
            # abspath, not resolve(): resolve() turns a mapped drive into its
            # UNC path (C2). A relative folder used to be saved as typed and
            # read later against another working folder (CC-29).
            data[key] = (os.path.abspath(os.path.expanduser(val))
                         if key in cfg.FOLDER_KEYS else val)
    rejected: List[str] = []
    out = cfg.from_dict({**settings.__dict__, **data}, rejected)
    bad = [k for k in rejected if k in given]
    if bad:
        raise UsageError(" ".join(_why(k, data[k]) for k in bad))
    return out


def main(argv: Optional[List[str]] = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        from .ui.server import main as ui_main   # no arguments: open the window
        return ui_main()
    args = build_parser().parse_args(argv)
    if args.self_test:
        return self_test()
    if args.list_formats:
        print(format_table())
        return EXIT_OK
    if args.targets_for:
        try:
            src = resolve_input(args.targets_for)
        except KeyError as exc:
            print(exc.args[0])
            return EXIT_USAGE
        for o in compatible_outputs(src):
            _, why = check_pair(src, o)
            print(f"  {o.key:<8} {o.label:<28} {o.extension:<8} {why}")
        return EXIT_OK

    log_path = setup_logging(args.verbose or bool(args.diagnose))
    saved, reset = cfg.load()
    if reset:
        raw = cfg.raw_values()
        log.warning("Saved settings not used, reset to defaults: %s",
                    ", ".join(f"{k}={raw.get(k)!r}" for k in reset))
    try:
        settings = apply_args(saved, args)
    except UsageError as exc:
        log.error("%s", exc)
        return EXIT_USAGE
    if args.diagnose:
        return diagnose(Path(args.diagnose), settings,
                        args.target_format or cfg.DEFAULT_TARGET_FORMAT, log_path,
                        args.source_format)
    # Folders not given on the command line come from the last saved settings,
    # which the window also writes. Say so, so a run never lands in an
    # unexpected folder unannounced (CC-17).
    for flag, given, key in (("--src", args.src, "source_dir"), ("--dst", args.dst, "dest_dir")):
        if given is None and getattr(settings, key):
            log.warning("%s not given; using the saved folder %s", flag, getattr(settings, key))
    engine = Engine(settings)                # keys were validated by apply_args

    problems = engine.validate()
    if problems:
        for p in problems:
            log.error(p)
        return EXIT_USAGE
    _, partial = check_pair(engine.src_fmt, engine.dst_fmt)
    if partial:
        log.warning(partial)

    if args.save_defaults:
        log.info("Defaults saved to %s", cfg.save(settings))

    jobs = engine.build_plan()
    log.info("%s %s | %s -> %s | %d file(s) found in %s",
             APP_NAME, __version__, engine.src_fmt.label, engine.dst_fmt.label,
             len(jobs), settings.source_dir)
    if not jobs:
        return EXIT_OK
    if args.dry_run:
        for j in jobs:
            flag = "" if j.status == STATUS_QUEUED else f"  [{j.status}: {j.message}]"
            exists = "  [exists]" if j.target.exists() else ""
            log.info("  %s  ->  %s%s%s", j.relative, j.target, exists, flag)
        return EXIT_OK

    def on_sigint(signum, frame):  # noqa: ARG001
        if engine.cancel_event.is_set():
            raise KeyboardInterrupt
        log.warning("Stopping after the current file (Ctrl+C again to abort).")
        engine.cancel_event.set()

    signal.signal(signal.SIGINT, on_sigint)
    try:
        summary = engine.run(jobs)
    except ImportError as exc:
        log.error("pywin32 is missing (%s). Install it with:  py -m pip install pywin32", exc)
        return EXIT_FAILED
    except RuntimeError as exc:
        log.error("%s", exc)
        return EXIT_FAILED
    except Exception as exc:  # noqa: BLE001 - e.g. COM error while starting SOLIDWORKS
        log.error("Could not run SOLIDWORKS: %s: %s", type(exc).__name__, exc)
        log.error("Details are in %s", log_path)
        log.debug("traceback", exc_info=True)
        return EXIT_FAILED

    log.info("")
    log.info("Done %d, skipped %d, failed %d, %d found, %.0f s%s",
             summary.done, summary.skipped, summary.failed, summary.found, summary.seconds,
             ", cancelled" if summary.cancelled else "")
    if summary.pref_error:
        log.error("%s Nothing was converted.", summary.pref_error)
    for line in summary.restore_failures:
        log.warning("SOLIDWORKS preference not restored: %s. Tried again next time.", line)
    if summary.in_effect:
        log.info("In effect: %s", ", ".join(f"{k} = {v}" for k, v in summary.in_effect.items()))
    for j in summary.jobs:
        if j.status == STATUS_FAILED:
            log.info("  FAILED  %s: %s", j.relative, j.message)
        elif j.status == STATUS_SKIPPED and j.note:
            log.info("  SKIPPED %s: %s", j.relative, j.note)
    if summary.manifest_note:
        log.warning("%s", summary.manifest_note)
    if summary.report:
        log.info("Report: %s", summary.report)
    log.info("Log:    %s", log_path)
    # A stopped batch is not a success, even with no failed file: until
    # v1.2.1 it exited 0 with files left unconverted (CC-48).
    unfinished = sum(1 for j in summary.jobs if j.status == STATUS_QUEUED)
    if summary.cancelled or unfinished:
        log.warning("Stopped before %d file(s) were converted.", unfinished)
        return EXIT_CANCELLED
    return EXIT_FAILED if summary.failed else EXIT_OK


def self_test() -> int:
    """Check an installed build has its data files and modules (packaging/build.ps1).
    Starts nothing and writes nothing."""
    from .paths import is_frozen, static_dir
    from .ui import server
    problems = []
    for name in ("index.html", "hunney_bedjur_transparent.png", "hunney_bedjur_transparent@2x.png"):
        if not (static_dir() / name).is_file():
            problems.append(f"missing {static_dir() / name}")
    try:
        server._csp()
        from . import sw_constants, sw_session  # noqa: F401
        from .ui import demo, desktop  # noqa: F401
        if sys.platform == "win32":
            import pythoncom  # noqa: F401
            import pywintypes  # noqa: F401
            import win32com.client.dynamic  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        problems.append(f"{type(exc).__name__}: {exc}")
    for p in problems:
        print("SELF-TEST FAIL:", p)
    print(f"{APP_NAME} {__version__} self-test {'failed' if problems else 'passed'}"
          f" ({'installed build' if is_frozen() else 'source'})")
    return EXIT_FAILED if problems else EXIT_OK


def diagnose(path: Path, settings: cfg.Settings, target: str, log_path: Path,
             source_format: Optional[str] = None) -> int:
    """One file, safe settings, every SOLIDWORKS call echoed to the console."""
    import tempfile
    from .formats import INPUT_FORMATS, resolve_input, resolve_output
    from .sw_session import ConversionError, SessionDead, SolidWorksSession
    try:
        dst = resolve_output(target)
        src = (resolve_input(source_format) if source_format else
               next((f for f in INPUT_FORMATS if path.suffix.lower() in f.extensions), None))
    except KeyError as exc:
        log.error(exc.args[0])
        return EXIT_USAGE
    if not path.is_file() or src is None or path.suffix.lower() not in src.extensions:
        log.error("Not a file CAD Convert can open as %s: %s",
                  src.label if src else "a known format", path)
        return EXIT_USAGE
    settings.show_window, settings.fast_mode = True, False
    out = Path(tempfile.mkdtemp(prefix="cadconvert_diag_")) / (path.stem + dst.extension)
    log.info("DIAGNOSE  %s  ->  %s", path, out)
    log.info("Python %s | %s", sys.version.split()[0], sys.executable)
    # --diagnose changes SOLIDWORKS preferences too, so it takes the batch
    # lock: beside a running batch it is refused instead of resetting that
    # batch's preferences (CC-25).
    try:
        lock = coord.BatchLock().__enter__()
    except coord.BatchBusy as exc:
        log.error("%s", exc)
        return EXIT_FAILED
    session = SolidWorksSession(settings)
    try:
        log.info("%s", session.start())
        log.info("Startup finished; preparing.")
        session.prepare(src, dst)
        kind, warnings = session.convert(path, out, src, dst)
        written = sorted(p.name for p in out.parent.iterdir())
        log.info("OK: %s saved in %s: %s %s", kind, out.parent, ", ".join(written) or "(nothing)",
                 f"(warnings: {warnings})" if warnings else "")
        return EXIT_OK
    except (ConversionError, SessionDead) as exc:
        log.error("FAILED at %s: %s", session.step or "start", exc)
        return EXIT_FAILED
    except Exception as exc:  # noqa: BLE001
        log.error("FAILED at %s: %s: %s", session.step or "start", type(exc).__name__, exc)
        log.debug("traceback", exc_info=True)
        return EXIT_FAILED
    finally:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass
        lock.__exit__(None, None, None)
        log.info("Full log: %s", log_path)


if __name__ == "__main__":
    sys.exit(main())
