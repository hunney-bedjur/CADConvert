"""Output transaction (M1): stage, verify, commit, clean up.

Nothing SOLIDWORKS writes reaches a final name until the conversion has
succeeded and every produced file is accounted for. A failure, an exception
or Ctrl+C leaves the destination as it was (CC-20).

  stage    a private folder beside the final output, on the same volume, so
           the final move is a rename and never a copy
  save     SOLIDWORKS saves under the real output name inside it; it picks its
           translator from the extension and names any extra files after it
  verify   every regular file in the staging folder is an output
  commit   move them to their final names; on any error put every previous
           file back (all or nothing for the files of one job)
  clean    remove the staging folder in `finally`, including on Ctrl+C

Windows os.replace() is MoveFileExW with MOVEFILE_REPLACE_EXISTING: source and
destination must be on one volume, and it fails while another program holds
the destination open without delete sharing (a file open in eDrawings). A
move that must not replace anything uses os.rename on Windows (MoveFileExW
without that flag, which fails on an existing name) and a hard link on POSIX,
so a file that appears after the existence check is never overwritten (CC-42).
"""
from __future__ import annotations

import errno
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Iterable, List, Optional, Set, Tuple

log = logging.getLogger("cadconvert")

STAGE_PREFIX = ".~cc-"       # leading dot: the scanner never lists it
BACKUP_SUFFIX = ".previous"  # an output being replaced is parked under this, in the staging folder
_STAGE_RE = re.compile(re.escape(STAGE_PREFIX) + r"\d+")
_FILE_ATTRIBUTE_HIDDEN = 0x2  # Win32 SetFileAttributesW: hide the staging folder in Explorer (CC-45)


class NotAFileError(FileExistsError):
    """The final name is taken by a folder (or another non-file), which a
    commit never moves (CC-49)."""


def not_a_file_message(name: str, lead: bool = True) -> str:
    """Row text for an output name taken by a folder; `lead` capitalises it."""
    text = (f"the destination has a folder named {name}, so nothing was written. "
            f"Rename or move that folder, then convert again.")
    return text[0].upper() + text[1:] if lead else text


class CommitError(Exception):
    """The conversion succeeded but its files could not be moved into place.
    The previous files are unchanged unless `kept` names where one was left."""

    def __init__(self, message: str, kept: Optional[Path] = None) -> None:
        super().__init__(message)
        self.kept = kept


def stage_dir(dest_folder: Path, pid: Optional[int] = None) -> Path:
    """Staging folder for this process beside the outputs in `dest_folder`.
    The name is short on purpose: mirrored trees already approach the
    260-character path limit."""
    return Path(dest_folder) / f"{STAGE_PREFIX}{os.getpid() if pid is None else pid}"


def is_stage_name(name: str) -> bool:
    return bool(_STAGE_RE.fullmatch(name))


def make_stage(dest_folder: Path) -> Path:
    """Create the destination folder and an empty staging folder inside it.
    Raises OSError (read-only destination, path too long) before SOLIDWORKS
    is asked to do anything."""
    dest_folder = Path(dest_folder)
    dest_folder.mkdir(parents=True, exist_ok=True)
    stage = stage_dir(dest_folder)
    if stage.exists():                       # left by an earlier job of this process
        shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir()
    hide(stage)
    return stage


def hide(path: Path) -> None:
    """Set the hidden attribute on Windows; a leading dot hides a name from
    the scanner only, not from Explorer (CC-45). Best effort: a folder that
    cannot be hidden still works."""
    if os.name != "nt":
        return
    try:
        import ctypes
        if not ctypes.windll.kernel32.SetFileAttributesW(str(path), _FILE_ATTRIBUTE_HIDDEN):
            log.debug("Could not hide %s", path)
    except (OSError, AttributeError) as exc:
        log.debug("Could not hide %s: %s", path, exc)


def move_no_clobber(src: Path, dst: Path) -> None:
    """Move `src` to `dst`, raising FileExistsError if `dst` exists at the
    moment of the move, not only at an earlier check (CC-42)."""
    if os.name == "nt":
        os.rename(src, dst)                  # MoveFileExW without REPLACE_EXISTING
        return
    try:
        os.link(src, dst)                    # fails with FileExistsError on an existing name
    except FileExistsError:
        raise
    except OSError:
        # No hard links on this file system (FAT, some network shares): the
        # check and the move are separate steps there.
        if os.path.lexists(dst):
            raise FileExistsError(errno.EEXIST, "File exists", str(dst)) from None
        os.rename(src, dst)
        return
    os.unlink(src)


def produced(stage: Path) -> List[Path]:
    """Every regular file in the staging folder: the outputs, including any
    companion files a translator wrote beside the main one."""
    return sorted((p for p in stage.iterdir()
                   if p.is_file() and not p.name.endswith(BACKUP_SUFFIX)),
                  key=lambda p: p.name.lower())


def commit(files: Iterable[Path], dest_folder: Path, stage: Path,
           replace: bool, own: Optional[Set[str]] = None) -> List[Path]:
    """Move staged files to `dest_folder` under the same names.

    An existing file is replaced when replace=True, or when its normcased
    absolute path is in `own` (recorded as this source's output, M2). It is
    parked in the staging folder first, and every parked file is restored if
    any move fails. Any other existing name is refused (it appeared while
    converting, or belongs to something else). Ctrl+C during the moves rolls
    back too, then propagates.
    """
    own = own or set()
    files = list(files)
    moved: List[Path] = []
    backups: List[Tuple[Path, Path]] = []
    current = files[0].name if files else ""
    try:
        for p in files:
            current = p.name
            final = Path(dest_folder) / p.name
            if final.exists():
                # A folder is never parked: v1.2.1 moved a user's folder named
                # like the output into the hidden staging folder (CC-49).
                if not final.is_file():
                    raise NotAFileError(errno.EEXIST, "Not a file", str(final))
                if not replace and os.path.normcase(os.path.abspath(final)) not in own:
                    raise FileExistsError(f"{final.name} already exists")
                bak = stage / (p.name + BACKUP_SUFFIX)
                os.replace(final, bak)
                backups.append((bak, final))
            # The name is free now (it never existed, or it was parked just
            # above). A file another program creates in between is not
            # replaced: the move fails and everything rolls back (CC-42).
            move_no_clobber(p, final)
            moved.append(final)
    except BaseException as exc:
        kept = _rollback(moved, backups)
        if not isinstance(exc, OSError):
            raise                                       # KeyboardInterrupt and the like
        if isinstance(exc, NotAFileError):
            msg = f"Converted, but {not_a_file_message(current, lead=False)}"
        elif isinstance(exc, FileExistsError):
            msg = (f"Converted, but {current} already exists in the destination and was not "
                   f"made by this run, so nothing was written. Choose Replace to overwrite it.")
        else:
            msg = (f"Converted, but {current} could not be written ({exc}). The previous "
                   f"files are unchanged. Is one open in another program?")
        if kept is not None:
            msg = (f"Converted, but {current} could not be written ({exc}), and the previous "
                   f"file could not be put back. It is kept at {kept}.")
        raise CommitError(msg, kept) from exc
    # Committed: the previous files are no longer needed.
    for bak, _ in backups:
        try:
            bak.unlink()
        except OSError as exc:
            log.warning("Could not remove the replaced file %s: %s", bak, exc)
    return moved


def _rollback(moved: List[Path], backups: List[Tuple[Path, Path]]) -> Optional[Path]:
    """Undo a partial commit. Returns the path of a previous file that could
    not be restored (it stays in the staging folder), or None."""
    for f in moved:
        try:
            f.unlink()
        except OSError as exc:
            log.warning("Could not remove %s after a failed commit: %s", f, exc)
    kept: Optional[Path] = None
    for bak, final in reversed(backups):
        try:
            os.replace(bak, final)
        except OSError as exc:
            log.error("Could not restore %s from %s: %s", final, bak, exc)
            kept = bak
    return kept


def discard(stage: Optional[Path]) -> None:
    """Remove a staging folder, unless it holds a previous output that could
    not be restored, which is never deleted."""
    if stage is None or not stage.exists():
        return
    if any(p.name.endswith(BACKUP_SUFFIX) for p in stage.iterdir()):
        log.error("Kept %s: it holds a previous output that could not be restored.", stage)
        return
    shutil.rmtree(stage, ignore_errors=True)


def sweep(folders: Iterable[Path]) -> List[Path]:
    """Remove staging folders a crashed run left behind in `folders`.

    Call only while holding the batch lock (coord.BatchLock) and the
    destination lock (coord.DestinationLock): then no other batch, from this
    or another computer, is writing to the destination, and this process has
    not staged anything yet, so every `.~cc-<pid>` folder found is a leftover.
    v1.2.1 relied on the batch lock alone and removed another computer's live
    staging folder (CC-46). Only the folders the plan writes
    to are looked at, never the whole tree. Returns the folders removed.
    """
    removed: List[Path] = []
    seen = set()
    for folder in folders:
        key = os.path.normcase(os.path.abspath(folder))
        if key in seen:
            continue
        seen.add(key)
        try:
            entries = [p for p in Path(folder).iterdir() if p.is_dir() and is_stage_name(p.name)]
        except OSError:
            continue
        for p in entries:
            before = p.exists()
            discard(p)
            if before and not p.exists():
                removed.append(p)
                log.info("Removed %s, left by an interrupted run.", p)
    return removed
