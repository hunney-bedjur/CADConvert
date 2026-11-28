"""Destination manifest (M2): which source produced which outputs.

`<destination>/.cadconvert-manifest.json` records, per source and target
format, the output name the source was given and the files it produced. It
gives three things v1.1.0 lacked:

- stable names (CC-21): a source keeps its recorded name for good, and a new
  source never takes a name another source holds;
- a real Skip (CC-21, CC-22): "this source's recorded outputs are all
  present", including every sheet of a drawing, not "a file of this name";
- destination = source (CC-23): recorded outputs are left out of the scan.

Two files, both hidden from the scanner (leading dot):

  .cadconvert-manifest.json          the full record, rewritten atomically
                                     (temporary sibling, then os.replace)
  .cadconvert-manifest.json.pending  one JSON line per change since that
                                     rewrite, appended and flushed as each job
                                     commits. A process killed mid-batch loses
                                     no record; the next load replays it, and
                                     the next rewrite folds it in (CC-34)

A source is identified by its absolute path. When that path has no entry, an
entry for the same file reached by another path (a mapped drive and its UNC
path, a junction), or for a moved file (old path gone, same name, size and
modification time) is taken over, so Skip does not convert it again under a
new name (CC-37). Entries whose source and outputs are all gone are retired.

A record that cannot be read, has another schema, or names a path outside the
destination is set aside as `.cadconvert-manifest.json.bad-<time>` (with a
number added if that name is taken) and a new one is started; it is never
deleted. Run-time writes need the batch lock (coord.BatchLock).
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Set, Tuple

from .fsutil import stamp, stamped

log = logging.getLogger("cadconvert")

MANIFEST_NAME = ".cadconvert-manifest.json"
PENDING_SUFFIX = ".pending"    # + to MANIFEST_NAME: changes since the last full rewrite
SCHEMA_VERSION = 1
BAD_SUFFIX = ".bad-"           # + time stamp, for a manifest set aside
KEY_SEPARATOR = "|"            # between the source path and the target format key


class ManifestError(ValueError):
    """The manifest cannot be used: unreadable, another schema, or unsafe paths."""


@dataclass
class Entry:
    target: str                          # the source's output name, relative to the destination
    outputs: List[str] = field(default_factory=list)   # files produced, relative
    source_size: int = 0
    source_mtime_ns: int = 0
    converted: Optional[str] = None      # local time of the conversion; None when adopted
    adopted: bool = False                # recorded from an output that existed before v1.2.0


def _norm(p) -> str:
    return os.path.normcase(os.path.abspath(p))


def source_key(source: Path, target_key: str) -> str:
    """The entry key: absolute source path (case-folded on Windows) and the
    target format. Two source folders writing to one destination stay apart."""
    return f"{_norm(source)}{KEY_SEPARATOR}{target_key}"


def split_key(key: str) -> Tuple[str, str]:
    """(normcased source path, target format key)."""
    path, _, target = key.rpartition(KEY_SEPARATOR)
    return path, target


def _check_rel(rel: object, dest: Path) -> str:
    """A relative path that stays inside `dest`, or ManifestError. A hand-edited
    manifest must not be able to point Replace at a file elsewhere."""
    if not isinstance(rel, str) or not rel:
        raise ManifestError("a path is empty or not text")
    pp = PurePosixPath(rel)
    if pp.is_absolute() or ".." in pp.parts or ":" in rel or "\\" in rel:
        raise ManifestError(f"path {rel!r} leaves the destination folder")
    full = _norm(dest / Path(*pp.parts))
    root = _norm(dest)
    if os.path.commonpath([full, root]) != root:
        raise ManifestError(f"path {rel!r} leaves the destination folder")
    return rel


def _parse_entry(key: object, e: object, dest: Path) -> Entry:
    if not isinstance(key, str) or KEY_SEPARATOR not in key or not isinstance(e, dict):
        raise ManifestError("an entry is malformed")
    outputs = e.get("outputs", [])
    size, mtime = e.get("source_size", 0), e.get("source_mtime_ns", 0)
    converted = e.get("converted")
    if (not isinstance(outputs, list) or isinstance(size, bool) or not isinstance(size, int)
            or isinstance(mtime, bool) or not isinstance(mtime, int)
            or not (converted is None or isinstance(converted, str))):
        raise ManifestError("an entry is malformed")
    return Entry(target=_check_rel(e.get("target"), dest),
                 outputs=[_check_rel(o, dest) for o in outputs],
                 source_size=size, source_mtime_ns=mtime, converted=converted,
                 adopted=bool(e.get("adopted", False)))


def _parse(data: object, dest: Path) -> Dict[str, Entry]:
    if not isinstance(data, dict) or data.get("version") != SCHEMA_VERSION:
        raise ManifestError("unknown format or version")
    raw = data.get("entries")
    if not isinstance(raw, dict):
        raise ManifestError("no entries")
    return {key: _parse_entry(key, e, dest) for key, e in raw.items()}


def _replay(text: str, entries: Dict[str, Entry], dest: Path) -> None:
    """Apply the pending lines to `entries`. A last line cut short by a killed
    process is ignored; any other bad line makes the record unusable."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    for i, line in enumerate(lines):
        try:
            change = json.loads(line)
        except ValueError:
            if i == len(lines) - 1:
                log.warning("Ignored an incomplete last line in the pending record.")
                return
            raise ManifestError(f"pending change {i + 1} is not valid") from None
        if not isinstance(change, dict):
            raise ManifestError(f"pending change {i + 1} is not valid")
        key, e = change.get("key"), change.get("entry")
        if e is None:
            if not isinstance(key, str):
                raise ManifestError(f"pending change {i + 1} is not valid")
            entries.pop(key, None)
        else:
            entries[key] = _parse_entry(key, e, dest)


class Manifest:
    def __init__(self, dest: Path, entries: Optional[Dict[str, Entry]] = None,
                 existed: bool = False, problem: str = "") -> None:
        self.dest = Path(dest)
        self.entries: Dict[str, Entry] = entries or {}
        self.existed = existed            # a readable manifest was found
        self.problem = problem            # why an existing manifest could not be used
        self.dirty = False
        self._index: Optional[Dict[Tuple[str, str], List[str]]] = None   # (file name, target) -> keys
        self.rekeyed: List[Tuple[str, str]] = []   # (old key, new key) for entries taken over

    # ------------------------------------------------------------- files
    @property
    def path(self) -> Path:
        return self.dest / MANIFEST_NAME

    @property
    def pending_path(self) -> Path:
        return self.dest / (MANIFEST_NAME + PENDING_SUFFIX)

    @classmethod
    def load(cls, dest: Path) -> "Manifest":
        """Read the destination's manifest and replay its pending changes.
        Never raises: a missing record gives an empty manifest, an unusable
        one an empty manifest with `problem` set."""
        m = cls(dest)
        texts: List[Optional[str]] = []
        for p in (m.path, m.pending_path):
            try:
                texts.append(p.read_text(encoding="utf-8"))
            except FileNotFoundError:
                texts.append(None)
            except OSError as exc:
                m.problem = f"it could not be read ({exc})"
                return m
        full, pending = texts
        if full is None and pending is None:
            return m
        try:
            entries = _parse(json.loads(full), m.dest) if full is not None else {}
            if pending is not None:
                _replay(pending, entries, m.dest)
            m.entries, m.existed = entries, True
        except (ValueError, TypeError) as exc:
            m.problem = f"it is not a valid record ({exc})"
            m.entries = {}
        return m

    def set_aside(self) -> Optional[Path]:
        """Rename an unusable manifest (and its pending changes) so a new one
        can start. Returns the new name of the record, or None when there was
        nothing to set aside."""
        if not self.problem:
            return None
        suffix = BAD_SUFFIX + stamp()
        bad: Optional[Path] = None
        if self.path.exists():
            bad = stamped(self.path, suffix)
            os.replace(self.path, bad)
        if self.pending_path.exists():
            pend = (bad.with_name(bad.name + PENDING_SUFFIX) if bad is not None
                    else stamped(self.pending_path, suffix))
            os.replace(self.pending_path, pend)
            bad = bad or pend
        if bad is not None:
            log.warning("Set %s aside as %s: %s", self.path, bad.name, self.problem)
        return bad

    def save(self) -> None:
        """Write the full record atomically (a temporary sibling, then
        os.replace), then drop the pending changes it now contains."""
        self.dest.mkdir(parents=True, exist_ok=True)
        data = {"version": SCHEMA_VERSION,
                "entries": {k: asdict(e) for k, e in sorted(self.entries.items())}}
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)
        try:
            self.pending_path.unlink()
        except FileNotFoundError:
            pass
        self.dirty = False
        self.existed = True

    def append(self, *keys: str) -> None:
        """Append the current state of `keys` (removed ones as null) to the
        pending record and flush it to disk. Raises OSError."""
        self.dest.mkdir(parents=True, exist_ok=True)
        lines = "".join(json.dumps({"key": k, "entry": asdict(self.entries[k])
                                    if k in self.entries else None}, ensure_ascii=False) + "\n"
                        for k in keys)
        with open(self.pending_path, "a", encoding="utf-8") as fh:
            fh.write(lines)
            fh.flush()
            os.fsync(fh.fileno())
        self.existed = True

    # ------------------------------------------------------------- paths
    def rel(self, p: Path) -> str:
        return Path(os.path.relpath(os.path.abspath(p), os.path.abspath(self.dest))).as_posix()

    def abs(self, rel: str) -> Path:
        return self.dest / Path(*PurePosixPath(rel).parts)

    # ------------------------------------------------------------- queries
    def get(self, source: Path, target_key: str) -> Optional[Entry]:
        return self.entries.get(source_key(source, target_key))

    def resolve(self, source: Path, target_key: str) -> Optional[Entry]:
        """The source's entry. When its path has none, the entry of the same
        file under another path, or of a moved file, is taken over (CC-37).
        In memory only; the batch writes it with the rest of the record."""
        key = source_key(source, target_key)
        e = self.entries.get(key)
        if e is not None:
            return e
        old = self._same_file(source, target_key)
        if old is None:
            return None
        e = self.entries.pop(old)
        self.entries[key] = e
        self._index = None
        self.dirty = True
        self.rekeyed.append((old, key))
        log.info("Record of %s taken over from %s.", source, split_key(old)[0])
        return e

    def _same_file(self, source: Path, target_key: str) -> Optional[str]:
        """Key of the one entry recorded for this file under another path."""
        if self._index is None:
            self._index = {}
            for k in self.entries:
                path, tk = split_key(k)
                self._index.setdefault((os.path.basename(path), tk), []).append(k)
        cands = self._index.get((os.path.normcase(os.path.basename(source)), target_key), [])
        if not cands:
            return None
        try:
            st = os.stat(source)
        except OSError:
            return None
        found: List[str] = []
        for k in cands:
            old, e = split_key(k)[0], self.entries[k]
            if not e.source_mtime_ns or (e.source_size, e.source_mtime_ns) != (st.st_size, st.st_mtime_ns):
                continue
            try:
                o = os.stat(old)
            except FileNotFoundError:
                found.append(k)                          # moved: old path gone, same name, size, time
                continue
            except OSError:
                continue
            # Same file by another path (mapped drive and UNC path, junction,
            # link). A file system that reports no file index (0) proves nothing.
            if o.st_ino and (o.st_ino, o.st_dev) == (st.st_ino, st.st_dev):
                found.append(k)
        return found[0] if len(found) == 1 else None

    def owners(self) -> Dict[str, str]:
        """normcased absolute path -> key of the entry that holds the name,
        for every recorded target and output."""
        out: Dict[str, str] = {}
        for key, e in self.entries.items():
            for rel in [e.target, *e.outputs]:
                out.setdefault(_norm(self.abs(rel)), key)
        return out

    def recorded_outputs(self) -> Set[str]:
        """normcased absolute paths of every recorded output file."""
        return {_norm(self.abs(rel)) for e in self.entries.values() for rel in e.outputs}

    def without_outputs(self, candidates: Iterable[Path]) -> List[Path]:
        """The scan's candidates minus files recorded as outputs (CC-23)."""
        recorded = self.recorded_outputs()
        return [p for p in candidates if _norm(p) not in recorded]

    # ------------------------------------------------------------- changes
    def record(self, source: Path, target_key: str, target: Path, outputs: Iterable[Path],
               adopted: bool = False) -> str:
        """Record `source`'s outputs; returns the entry key."""
        try:
            st = os.stat(source)
            size, mtime = st.st_size, st.st_mtime_ns
        except OSError:
            size, mtime = 0, 0
        key = source_key(source, target_key)
        self.entries[key] = Entry(
            target=self.rel(target), outputs=[self.rel(p) for p in outputs],
            source_size=size, source_mtime_ns=mtime,
            converted=None if adopted else datetime.now().isoformat(timespec="seconds"),
            adopted=adopted)
        self._index = None
        self.dirty = True
        return key

    def retire(self, source_root: Path, present: Iterable[Path]) -> List[str]:
        """Remove entries for sources under `source_root` that are gone and
        whose recorded files are all gone too, so their names are free again.
        `present` lists the sources the caller knows exist (no stat for those).
        Returns the removed keys."""
        root = _norm(source_root)
        here = {_norm(p) for p in present}
        gone: List[str] = []
        for key, e in self.entries.items():
            path = split_key(key)[0]
            if path in here:
                continue
            try:
                if os.path.commonpath([path, root]) != root:
                    continue
            except ValueError:                           # another drive
                continue
            if os.path.lexists(path):
                continue
            if any(self.abs(rel).exists() for rel in [e.target, *e.outputs]):
                continue
            gone.append(key)
        for key in gone:
            del self.entries[key]
        if gone:
            self._index = None
            self.dirty = True
        return gone


def source_changed(entry: Entry, source: Path) -> bool:
    """True when the source's size or modification time differs from the
    recorded one (Q-6: Skip still skips, with a note)."""
    if entry.adopted:
        return False
    try:
        st = os.stat(source)
    except OSError:
        return False
    return (st.st_size, st.st_mtime_ns) != (entry.source_size, entry.source_mtime_ns)
