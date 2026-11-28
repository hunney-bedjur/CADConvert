"""Folder scan and job planning. No SOLIDWORKS dependency.

One walker, iter_candidates(), lists every file with a known source
extension. The window's summary counts that list and the plan filters it, so
the two always count the same files and a network folder is read once (CC-23).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set

from .formats import INPUT_FORMATS, InputFormat, OutputFormat
from .manifest import Manifest, source_key

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_SKIPPED = "skipped"
STATUS_FAILED = "failed"

# Every extension some source format uses, lower case.
KNOWN_EXTENSIONS = frozenset(e for f in INPUT_FORMATS for e in f.extensions)


@dataclass
class Job:
    source: Path
    relative: Path               # source path relative to the source root
    target: Path                 # planned output path
    status: str = STATUS_QUEUED
    message: str = ""
    seconds: float = 0.0
    outputs: List[Path] = field(default_factory=list)   # files actually written
    doc_kind: str = ""
    clash: bool = False          # shares its output name with another source (numbered)
    note: str = ""               # shown under a skipped row: why it was skipped
    target_exists: bool = False  # the planned file was on disk at the last scan or run; the
                                 # window reads this instead of a stat per row per poll (CC-38)


Walker = Callable[[Path, bool, Optional[Path]], List[Path]]


def _is_temp(name: str) -> bool:
    """Lock files (~$) and hidden names, including CAD Convert's own staging
    folders and files (leading dot)."""
    return name.startswith("~$") or name.startswith(".")


def _norm(p) -> str:
    return os.path.normcase(os.path.abspath(p))


def strictly_inside(child: Optional[Path], parent: Path) -> bool:
    """True when `child` is a folder below `parent`, not `parent` itself."""
    if child is None:
        return False
    c, p = _norm(child), _norm(parent)
    if c == p:
        return False
    try:
        return os.path.commonpath([c, p]) == p
    except ValueError:            # different drives
        return False


def iter_candidates(source_dir: Path, recursive: bool,
                    exclude: Optional[Path] = None) -> List[Path]:
    """Every file under source_dir with a known source extension, sorted.

    `exclude` (normally the destination folder) is left out only when it lies
    strictly inside the source. When it is the source itself, nothing is
    excluded: v1.1.0 excluded the root and so dropped every top-level file
    (CC-23).
    """
    source_dir = Path(source_dir)
    if not source_dir.is_dir():
        raise FileNotFoundError(f"Source folder not found: {source_dir}")
    excl = _norm(exclude) if strictly_inside(exclude, source_dir) else None
    found: List[Path] = []

    def wanted(name: str) -> bool:
        return not _is_temp(name) and os.path.splitext(name)[1].lower() in KNOWN_EXTENSIONS

    if recursive:
        for root, dirs, files in os.walk(source_dir):
            dirs[:] = [d for d in dirs if not _is_temp(d)
                       and (excl is None or _norm(os.path.join(root, d)) != excl)]
            found.extend(Path(root) / n for n in files if wanted(n))
    else:
        found = [p for p in source_dir.iterdir() if wanted(p.name) and p.is_file()]
    return sorted(found, key=lambda p: str(p).lower())


def select(candidates: Iterable[Path], fmt: InputFormat) -> List[Path]:
    """The candidates whose extension belongs to `fmt` (case-insensitive)."""
    exts = {e.lower() for e in fmt.extensions}
    return [p for p in candidates if p.suffix.lower() in exts]


def scan(source_dir: Path, fmt: InputFormat, recursive: bool,
         exclude: Optional[Path] = None, walker: Walker = iter_candidates) -> List[Path]:
    """Files under source_dir whose extension belongs to fmt."""
    return select(walker(Path(source_dir), recursive, exclude), fmt)


def plan(files: List[Path], source_dir: Path, dest_dir: Path,
         target: OutputFormat, mirror_tree: bool,
         manifest: Optional[Manifest] = None) -> List[Job]:
    """Map each source file to an output path; disambiguate name clashes.

    Two sources mapping to one output (part.step + part.stp, or same-named
    files from different subfolders when the tree is flattened) get " (2)",
    " (3)" ... so neither overwrites the other.

    With a manifest (M2, CC-21):
      1. a source with an entry keeps its recorded name, for good; so does the
         same file reached by another path, or moved (Manifest.resolve, CC-37);
      2. a new source takes the first name that no recorded source holds, no
         earlier source in this plan took, and, for a numbered name, no file
         on disk has. Its plain name it takes even if a file exists there; the
         existing-file rule then decides (Skip: skipped, as not recorded);
    Without one (a destination written before v1.2.0):
      3. names follow name order, as v1.1.0 assigned them, so existing outputs
         keep the names they already have; the first batch records them.
    """
    source_dir, dest_dir = Path(source_dir), Path(dest_dir)
    use = manifest is not None and manifest.existed
    # Take over entries first, so the names they hold belong to the new keys
    found = {src: manifest.resolve(src, target.key) for src in files} if use else {}
    owners: Dict[str, str] = manifest.owners() if use else {}
    jobs: List[Job] = []
    taken: Set[str] = set()
    first_by_name: dict = {}
    for src in files:
        rel = src.relative_to(source_dir)
        folder = dest_dir / rel.parent if mirror_tree else dest_dir
        base = folder / (src.stem + target.extension)
        key = source_key(src, target.key)
        out: Optional[Path] = None
        entry = found.get(src)
        if entry is not None:
            recorded = manifest.abs(entry.target)
            # A recorded name in another folder (Keep folder tree switched
            # since) is not reused; the source is planned afresh.
            if _norm(recorded.parent) == _norm(folder) and _norm(recorded) not in taken:
                out = recorded
        if out is None:
            out, n = base, 1
            while not _free(out, base, key, taken, owners, use):
                n += 1
                out = folder / f"{src.stem} ({n}){target.extension}"
        taken.add(_norm(out))
        job = Job(source=src, relative=rel, target=out)
        bkey = _norm(base)
        if bkey in first_by_name:
            job.clash = first_by_name[bkey].clash = True
        else:
            first_by_name[bkey] = job
        if _norm(out) == _norm(src):
            job.status = STATUS_SKIPPED
            job.message = "Output would overwrite the source file."
        jobs.append(job)
    return jobs


def _free(cand: Path, base: Path, key: str, taken: Set[str], owners: Dict[str, str],
          use_manifest: bool) -> bool:
    c = _norm(cand)
    if c in taken:
        return False
    if not use_manifest:
        return True                                  # v1.1.0 order-based naming
    owner = owners.get(c)
    if owner is not None and owner != key:
        return False                                 # another source holds this name
    return cand == base or owner == key or not cand.exists()


def free_name(path: Path, reserved: Optional[Set[str]] = None) -> Path:
    """First 'name (n).ext' that does not exist and is not in `reserved`
    (normcased absolute paths another source holds)."""
    reserved = reserved or set()
    if not path.exists() and _norm(path) not in reserved:
        return path
    n = 1
    while True:
        cand = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not cand.exists() and _norm(cand) not in reserved:
            return cand
        n += 1
