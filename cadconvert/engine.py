"""Batch runner. Independent of the UI; the CLI and the window both use it.

The session is injected (`session_factory`) so the run logic can be tested
without SOLIDWORKS, and so is the batch lock (`batch_lock`) so the Windows
mutex can be replaced by its in-memory stand-in.

Every output goes through an output transaction (output_txn, M1): SOLIDWORKS
saves into a private staging folder beside the final output and nothing
reaches a final name until the save has succeeded (CC-20). Since v1.2.0 that
includes DXF/DWG with one file per sheet, which the session exports sheet by
sheet under known names (CC-22).

The destination manifest (manifest, M2) records which source produced which
files. It fixes each source's output name (CC-21), makes Skip check every
recorded output (CC-22), and keeps outputs out of the scan when the
destination is the source (CC-23). Each commit is appended to the record at
once (CC-34); outputs never take a name another source's record holds
(CC-33); per-sheet outputs the record does not know are found by name
(CC-35). A batch holds the destination lock (coord.DestinationLock) for all
of it, so a batch from another user or computer cannot write to the same
folder at the same time (CC-46).
"""
from __future__ import annotations

import csv
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from . import config as cfg
from . import coord, output_txn
from .formats import DRAWING, InputFormat, OutputFormat, check_pair, resolve_input, resolve_output
from .fsutil import stamp
from .limits import MANIFEST_FLUSH_S
from .manifest import Manifest, source_changed
from .manifest import source_key as _source_key
from .scanner import (STATUS_DONE, STATUS_FAILED, STATUS_QUEUED, STATUS_RUNNING,
                      STATUS_SKIPPED, Job, free_name, plan, scan, select)
from .sw_session import ConversionError, PreferenceError, SessionDead

log = logging.getLogger("cadconvert")


def manifest_key(job: Job, target_key: str) -> str:
    return _source_key(job.source, target_key)


def _norm(p) -> str:
    return os.path.normcase(os.path.abspath(p))

ProgressFn = Callable[[int, int, Job], None]

MAX_CONSECUTIVE_CRASHES = 2     # SOLIDWORKS crashes on this many files in a row stop the batch
REPORT_PREFIX = "CADConvert_report_"   # + time stamp (fsutil.stamp) + optional -n + .csv
REPORT_SUFFIX = ".csv"
REPORT_DONE_STATUS = STATUS_DONE       # a report row with this status: CAD Convert wrote its outputs
REPORT_OUTPUT_SEPARATOR = "; "         # between output paths in the report's output column

# How an output that already exists stands against the manifest
EXISTS_NONE = "none"            # nothing there
EXISTS_RECORDED = "recorded"    # every recorded output of this source is present
EXISTS_PARTIAL = "partial"      # recorded, but an output is missing: converted again
EXISTS_UNRECORDED = "unrecorded"  # a file has the planned name but no record says whose

NOTE_UNRECORDED = ("Not in this folder's CAD Convert record, so it may not be this file's "
                   "output. Choose Replace to convert it.")
NOTE_CHANGED = ("The source has changed since it was converted. Skip leaves the output as "
                "it is; choose Replace to convert it again.")
NOTE_PARTIAL = "A recorded output is missing, so the file is converted again under the same names."


@dataclass
class RunSummary:
    found: int = 0
    done: int = 0
    skipped: int = 0
    failed: int = 0
    cancelled: bool = False
    aborted: str = ""            # set when the batch was stopped by repeated crashes
    pref_error: str = ""         # set when SOLIDWORKS refused a preference before the first file
    pref_label: str = ""         # readable name of that preference
    pref_title: str = ""         # one-line headline for the window
    restore_failures: List[str] = field(default_factory=list)   # preferences not put back
    in_effect: Dict[str, object] = field(default_factory=dict)  # preferences read back
    abandoned: bool = False      # the previous batch died while holding the batch lock
    manifest_note: str = ""      # the destination's record was set aside, or could not be written
    adopted: int = 0             # outputs found by name and recorded at the start (no record yet)
    manifest_set_aside: bool = False   # manifest_note says the record was unusable and set aside
    seconds: float = 0.0
    report: Optional[Path] = None
    session: str = ""
    jobs: List[Job] = field(default_factory=list)


class Engine:
    def __init__(self, settings: cfg.Settings,
                 session_factory: Optional[Callable[[cfg.Settings], object]] = None,
                 batch_lock: Callable[[], coord.BatchLock] = coord.BatchLock,
                 dest_lock: Callable[[Path], coord.DestinationLock] = coord.DestinationLock) -> None:
        self.s = settings
        self.src_fmt: InputFormat = resolve_input(settings.source_format)
        self.dst_fmt: OutputFormat = resolve_output(settings.target_format)
        if session_factory is None:
            from .sw_session import SolidWorksSession
            session_factory = SolidWorksSession
        self._factory = session_factory
        self._batch_lock = batch_lock
        self._dest_lock = dest_lock
        self.cancel_event = threading.Event()
        # Per-sheet outputs on disk that no record holds, by normcased source
        # path (CC-35). Filled by preview() and at the start of a run.
        self._claims: Dict[str, List[Path]] = {}

    @property
    def per_sheet(self) -> bool:
        """One file per drawing sheet, named <stem>-<sheet> (CC-22)."""
        return (self.dst_fmt.sheet_option and self.s.dxf_sheets == cfg.DXF_SEPARATE
                and DRAWING in self.src_fmt.kinds)

    # ------------------------------------------------------------- plan
    def validate(self) -> List[str]:
        problems: List[str] = []
        if not self.s.source_dir or not Path(self.s.source_dir).is_dir():
            problems.append(f"Source folder not found: {self.s.source_dir or '(none)'}")
        if not self.s.dest_dir:
            problems.append("No destination folder set.")
        ok, reason = check_pair(self.src_fmt, self.dst_fmt)
        if not ok:
            problems.append(reason)
        return problems

    def load_manifest(self) -> Manifest:
        return Manifest.load(Path(self.s.dest_dir))

    def build_plan(self, candidates: Optional[Iterable[Path]] = None,
                   manifest: Optional[Manifest] = None) -> List[Job]:
        """Plan the run. `candidates` is the walker's list when the caller has
        already walked the folder (the window's scan), so it is read once.
        Files the destination's manifest records as outputs are left out."""
        src, dst = Path(self.s.source_dir), Path(self.s.dest_dir)
        manifest = manifest if manifest is not None else self.load_manifest()
        if candidates is None:
            files = scan(src, self.src_fmt, self.s.recursive, exclude=dst)
        else:
            files = select(candidates, self.src_fmt)
        files = manifest.without_outputs(files)
        return plan(files, src, dst, self.dst_fmt, self.s.mirror_tree, manifest)

    def _entry(self, job: Job, manifest: Manifest):
        """The job's manifest entry, if it is for the name this plan gave
        (an entry from another folder layout does not count)."""
        entry = manifest.resolve(job.source, self.dst_fmt.key)
        if entry is None:
            return None
        return entry if _norm(manifest.abs(entry.target)) == _norm(job.target) else None

    def existing_state(self, job: Job, manifest: Manifest) -> str:
        """What exists for `job` in the destination, by the manifest."""
        entry = self._entry(job, manifest)
        if entry is not None and entry.outputs:
            present = [manifest.abs(o).exists() for o in entry.outputs]
            return EXISTS_RECORDED if all(present) else EXISTS_PARTIAL
        if job.target.exists() or self.claimed(job):
            return EXISTS_UNRECORDED
        return EXISTS_NONE

    def claimed(self, job: Job) -> List[Path]:
        """Per-sheet files on disk that are this job's by name and that no
        record holds (CC-35)."""
        return self._claims.get(_norm(job.source), [])

    def sheet_claims(self, jobs: List[Job], manifest: Manifest) -> Dict[str, List[Path]]:
        """For one file per sheet: assign each `<stem>-<anything><ext>` file in
        the jobs' target folders that no record holds to the job with the
        longest matching stem, so `frame-weld-Sheet1.dxf` is Frame-Weld's, not
        Frame's. Each target folder is listed once."""
        if not self.per_sheet or not jobs:
            return {}
        owned = set(manifest.owners())
        ext = self.dst_fmt.extension.lower()
        by_folder: Dict[str, List[Job]] = {}
        for j in jobs:
            by_folder.setdefault(_norm(j.target.parent), []).append(j)
        claims: Dict[str, List[Path]] = {}
        for folder_jobs in by_folder.values():
            folder = folder_jobs[0].target.parent
            try:
                names = [e.name for e in os.scandir(folder) if e.is_file()]
            except OSError:
                continue
            stems = sorted(((j.target.stem.lower() + "-", j) for j in folder_jobs),
                           key=lambda sj: len(sj[0]), reverse=True)
            for name in sorted(names, key=str.lower):
                low = name.lower()
                if not low.endswith(ext) or _norm(folder / name) in owned:
                    continue
                for prefix, j in stems:
                    if low.startswith(prefix) and len(low) > len(prefix) + len(ext):
                        claims.setdefault(_norm(j.source), []).append(folder / name)
                        break
        return claims

    def preview(self, jobs: List[Job], manifest: Manifest) -> List[Tuple[str, str]]:
        """(state, note) per job, for the window before a run."""
        out: List[Tuple[str, str]] = []
        if not manifest.existed:
            # In memory only (a scan writes nothing), so the window shows what
            # the run will do with the same files (CC-47).
            self.adopt_legacy(jobs, manifest)
        self._claims = self.sheet_claims(jobs, manifest)
        for j in jobs:
            state = self.existing_state(j, manifest)
            out.append((state, self._note(j, state, manifest)))
        return out

    def _note(self, job: Job, state: str, manifest: Manifest) -> str:
        if state == EXISTS_UNRECORDED:
            return NOTE_UNRECORDED
        if state == EXISTS_PARTIAL:
            return NOTE_PARTIAL
        if state == EXISTS_RECORDED:
            entry = self._entry(job, manifest)
            if entry is not None and source_changed(entry, job.source):
                return NOTE_CHANGED
        return ""

    # -------------------------------------------------------------- run
    def run(self, jobs: List[Job], progress: Optional[ProgressFn] = None,
            full_plan: bool = True) -> RunSummary:
        """Run the batch. Raises coord.BatchBusy if another batch is running.
        `full_plan` is False for a retry of single rows: then records of
        sources missing from `jobs` are not retired."""
        summary = RunSummary(found=len(jobs), jobs=jobs)
        t0 = time.monotonic()
        # The batch lock is a thread-owned mutex: acquired and released here,
        # on the thread that runs the batch (M4).
        with self._batch_lock() as lock:
            if lock.abandoned:
                summary.abandoned = True
                log.warning("The previous CAD Convert batch ended without finishing. "
                            "Preferences it changed are restored when SOLIDWORKS starts.")
            # Everything the batch writes to the destination happens under its
            # lock, which other users and other computers see too (CC-46).
            if jobs:
                with self._dest_lock(Path(self.s.dest_dir)):
                    self._run_locked(jobs, progress, summary, full_plan)

        for j in jobs:
            if j.status == STATUS_DONE:
                summary.done += 1
            elif j.status == STATUS_SKIPPED:
                summary.skipped += 1
            elif j.status == STATUS_FAILED:
                summary.failed += 1
        summary.seconds = time.monotonic() - t0
        if self.s.write_report and jobs:
            summary.report = self.write_report(summary)
        return summary

    def _open_manifest(self, jobs: List[Job], summary: RunSummary,
                       full_plan: bool = True) -> Manifest:
        """The destination's manifest for this run, under the batch lock.

        An unusable one is set aside and a new one started. A destination
        written before v1.2.0 has none: the outputs that exist under the names
        this plan gave (the v1.1.0 order), and the sheet files found by name
        (CC-35), are recorded now if an earlier report lists them as that
        source's outputs (adopt_legacy, CC-47), so they keep those names from
        here on. Entries of sources reached by another path are taken over,
        and those of sources gone with all their files are retired (CC-37).
        """
        m = self.load_manifest()
        if m.problem:
            summary.manifest_set_aside = True
            try:
                bad = m.set_aside()
                kept = f"It was kept as {bad.name}, and a new one started." if bad else \
                    "A new one was started."
                summary.manifest_note = (f"This folder's conversion record could not be used: "
                                         f"{m.problem}. {kept}")
            except OSError as exc:
                summary.manifest_note = (f"This folder's conversion record could not be used "
                                         f"({m.problem}) or set aside ({exc}).")
            log.warning("%s", summary.manifest_note)
            m = Manifest(m.dest)
        if m.existed:
            for j in jobs:
                m.resolve(j.source, self.dst_fmt.key)
            if full_plan:
                gone = m.retire(Path(self.s.source_dir), [j.source for j in jobs])
                if gone:
                    log.info("Retired %d record(s) whose source and outputs are gone.", len(gone))
        else:
            summary.adopted = self.adopt_legacy(jobs, m)
        self._claims = self.sheet_claims(jobs, m)
        if m.dirty:
            self._flush(m, summary, force=True)
        return m

    def report_evidence(self) -> Dict[str, set]:
        """Outputs earlier CAD Convert batches wrote, by the CSV reports in
        the destination folder: normcased source path -> normcased output
        paths, from rows of this target format whose status is done. A report
        that cannot be read is passed over."""
        dest = Path(self.s.dest_dir)
        made: Dict[str, set] = {}
        try:
            reports = sorted(dest.glob(f"{REPORT_PREFIX}*{REPORT_SUFFIX}"))
        except OSError:
            return made
        for rp in reports:
            try:
                with rp.open(newline="", encoding="utf-8-sig") as fh:
                    for row in csv.DictReader(fh):
                        if (row.get("status") != REPORT_DONE_STATUS
                                or row.get("to") != self.dst_fmt.key or not row.get("source")):
                            continue
                        outs = {_norm(o) for o in (row.get("output") or "").split(REPORT_OUTPUT_SEPARATOR)
                                if o.strip()}
                        made.setdefault(_norm(row["source"]), set()).update(outs)
            except (OSError, UnicodeDecodeError, csv.Error) as exc:
                log.info("Report %s not used as a record of earlier outputs: %s", rp.name, exc)
        return made

    def adopt_legacy(self, jobs: List[Job], m: Manifest) -> int:
        """Record outputs of a destination written before v1.2.0, which has no
        record. A file is recorded as a source's output only when an earlier
        CAD Convert report lists it as that source's converted output; any
        other file with a planned name stays unrecorded, as the window shows
        it (CC-47). v1.2.0 and v1.2.1 recorded every file with a planned name,
        a supplier's own STEP file included. Returns the files recorded."""
        made = self.report_evidence()
        if not made:
            return 0
        claims = self.sheet_claims(jobs, m)
        adopted = 0
        for j in jobs:
            if j.status == STATUS_FAILED or _norm(j.target) == _norm(j.source):
                continue
            proven = made.get(_norm(j.source), set())
            if not proven:
                continue
            found = [j.target] if j.target.exists() else claims.get(_norm(j.source), [])
            found = [f for f in found if _norm(f) in proven]
            if found:
                m.record(j.source, self.dst_fmt.key, j.target, found, adopted=True)
                adopted += len(found)
        return adopted

    def _flush(self, m: Manifest, summary: RunSummary, force: bool = False) -> None:
        """Write the manifest when it changed, at most every MANIFEST_FLUSH_S
        during the run and always at the end (force)."""
        if not m.dirty:
            return
        now = time.monotonic()
        if not force and now - self._last_flush < MANIFEST_FLUSH_S:
            return
        try:
            m.save()
            self._last_flush = now
        except OSError as exc:
            summary.manifest_note = f"This folder's conversion record could not be written ({exc})."
            log.warning("%s", summary.manifest_note)

    @staticmethod
    def _append(m: Manifest, summary: RunSummary, key: str) -> None:
        """Make one committed job's record durable at once (CC-34)."""
        try:
            m.append(key)
        except OSError as exc:
            summary.manifest_note = f"This folder's conversion record could not be written ({exc})."
            log.warning("%s", summary.manifest_note)

    def _run_locked(self, jobs: List[Job], progress: Optional[ProgressFn],
                    summary: RunSummary, full_plan: bool = True) -> None:
        total = len(jobs)
        session = None
        converted_since_restart = 0
        crashes_in_a_row = 0
        self._last_flush = 0.0
        manifest: Optional[Manifest] = None
        try:
            if jobs:
                manifest = self._open_manifest(jobs, summary, full_plan)
            # Settle skip-existing up front so SOLIDWORKS is not started
            # for a batch where every output is already there.
            if self.s.existing == cfg.EXISTING_SKIP:
                for j in jobs:
                    if j.status == STATUS_QUEUED:
                        self._resolve_existing(j, manifest)
            todo = [j for j in jobs if j.status == STATUS_QUEUED]
            if not todo:
                for i, job in enumerate(jobs, 1):
                    self._emit(progress, i, total, job)
                return
            # Holding the batch lock, nothing else is staging: every staging
            # folder in the folders this plan writes to is a crash leftover.
            output_txn.sweep({j.target.parent for j in todo})
            session = self._factory(self.s)
            summary.session = session.start()
            log.info("%s", summary.session)
            try:
                session.prepare(self.src_fmt, self.dst_fmt)
            except PreferenceError as exc:
                self._refuse_all(jobs, exc, summary)
                return

            for i, job in enumerate(jobs, 1):
                if self.cancel_event.is_set():
                    summary.cancelled = True
                    break
                if job.status != STATUS_QUEUED:
                    self._emit(progress, i, total, job)
                    continue
                target = self._resolve_existing(job, manifest)
                if target is None:
                    self._emit(progress, i, total, job)
                    continue

                job.status = STATUS_RUNNING
                self._emit(progress, i, total, job)
                started = time.monotonic()
                stop = False
                stage: Optional[Path] = None
                planned = job.target
                try:
                    try:
                        stage = output_txn.make_stage(target.parent)
                    except OSError as exc:
                        raise ConversionError(
                            f"Could not write to {target.parent}: {exc}") from exc
                    kind, warnings = session.convert(job.source, stage / target.name,
                                                     self.src_fmt, self.dst_fmt)
                    files = output_txn.produced(stage)
                    if not files:
                        raise ConversionError(
                            "SOLIDWORKS reported success but no output file was written.")
                    files, renamed = self._unique_outputs(files, job, manifest, target.parent)
                    outputs = output_txn.commit(
                        files, target.parent, stage,
                        replace=self.s.existing == cfg.EXISTING_OVERWRITE,
                        own=self._own_outputs(job, manifest, target))
                    # Before job.target moves to the first output: the
                    # manifest entry is matched on the planned name.
                    gone = self._no_longer_produced(job, manifest, outputs) if target == planned else ""
                    job.outputs, job.doc_kind = list(outputs), kind
                    job.target = target if target in job.outputs else job.outputs[0]
                    job.status = STATUS_DONE
                    job.message = f"Warnings: {warnings}" if warnings else ""
                    for extra in (renamed, gone):
                        if extra:
                            job.message = (job.message + " " if job.message else "") + extra
                    key = manifest.record(job.source, self.dst_fmt.key, planned, outputs)
                    self._append(manifest, summary, key)
                    self._flush(manifest, summary)
                    converted_since_restart += 1
                    crashes_in_a_row = 0
                except (ConversionError, output_txn.CommitError) as exc:
                    job.status, job.message = STATUS_FAILED, str(exc)
                    crashes_in_a_row = 0
                except SessionDead as exc:
                    job.status, job.message = STATUS_FAILED, str(exc)
                    crashes_in_a_row += 1
                    if crashes_in_a_row >= MAX_CONSECUTIVE_CRASHES:
                        summary.aborted = (f"SOLIDWORKS crashed on {crashes_in_a_row} files in a "
                                           f"row, so the batch was stopped. Last error: {exc}")
                        log.error("%s", summary.aborted)
                        for j in jobs[i:]:
                            if j.status == STATUS_QUEUED:
                                j.status = STATUS_FAILED
                                j.message = "Not converted: batch stopped after repeated SOLIDWORKS crashes."
                        stop = True
                    else:
                        log.warning("%s Restarting.", exc)
                        if self._restart(session, summary, jobs, i):
                            converted_since_restart = 0
                        else:
                            stop = True
                except Exception as exc:  # noqa: BLE001 - never abort the batch
                    job.status, job.message = STATUS_FAILED, f"{type(exc).__name__}: {exc}"
                finally:
                    # Also on Ctrl+C: the destination keeps only what was committed.
                    output_txn.discard(stage)
                job.seconds = time.monotonic() - started
                log.info("[%d/%d] %-7s %s%s", i, total, job.status, job.relative,
                         f"  ({job.message})" if job.message else "")
                self._emit(progress, i, total, job)
                if stop:
                    break

                n = self.s.restart_every
                if (n and session.owns_instance and converted_since_restart >= n
                        and i < total):
                    log.info("Restarting SOLIDWORKS after %d files to release memory.", n)
                    if not self._restart(session, summary, jobs, i):
                        break
                    converted_since_restart = 0
        finally:
            try:
                if manifest is not None:
                    self._flush(manifest, summary, force=True)
            finally:
                if session is not None:
                    try:
                        session.close()
                    finally:
                        summary.restore_failures = list(getattr(session, "restore_failures", []))
                        summary.in_effect = dict(getattr(session, "in_effect", {}) or {})

    @staticmethod
    def _refuse_all(jobs: List[Job], exc: PreferenceError, summary: RunSummary) -> None:
        """SOLIDWORKS did not take a preference: convert nothing (M5, CC-26)."""
        summary.pref_error, summary.pref_label, summary.pref_title = str(exc), exc.label, exc.title
        log.error("%s Nothing was converted.", exc)
        for j in jobs:
            if j.status == STATUS_QUEUED:
                j.status = STATUS_FAILED
                j.message = exc.row

    @staticmethod
    def _restart(session, summary: RunSummary, jobs: List[Job], index: int) -> bool:
        """Restart SOLIDWORKS. On failure, fail the remaining queued jobs."""
        try:
            summary.session = session.restart()
            return True
        except PreferenceError as exc:
            log.error("After restarting, %s", exc)
            summary.pref_error, summary.pref_label, summary.pref_title = str(exc), exc.label, exc.title
            why = f"{exc.row.rstrip('.')} after restarting."
        except Exception as exc:  # noqa: BLE001
            log.error("SOLIDWORKS could not be restarted: %s", exc)
            why = "Not converted: SOLIDWORKS could not be restarted."
        for j in jobs[index:]:
            if j.status == STATUS_QUEUED:
                j.status = STATUS_FAILED
                j.message = why
        return False

    def _resolve_existing(self, job: Job, manifest: Manifest) -> Optional[Path]:
        """Apply the existing-file rule. None means the job was skipped.

        Skip means "this source's recorded outputs are all present" (M2): a
        drawing's every sheet, not a file of the planned name (CC-22).
        """
        target = job.target
        state = self.existing_state(job, manifest)
        if state == EXISTS_NONE:
            return target
        entry = self._entry(job, manifest)
        if self.s.existing == cfg.EXISTING_SKIP:
            if state == EXISTS_PARTIAL:
                return target                       # converted again under the recorded names
            job.status = STATUS_SKIPPED
            job.message = "Output already exists."
            job.note = self._note(job, state, manifest)
            job.outputs = ([manifest.abs(o) for o in entry.outputs]
                           if state == EXISTS_RECORDED and entry is not None
                           else self.claimed(job) or [target])
            return None
        if self.s.existing == cfg.EXISTING_RENAME:
            if state == EXISTS_PARTIAL and not target.exists() and not any(
                    manifest.abs(o).exists() for o in entry.outputs):
                return target                       # nothing of this source is left to keep
            # A numbered name no file has and no other source holds. The
            # planned name itself is reserved so a numbered one is always
            # chosen, also for a drawing whose sheets exist under other names.
            key = manifest_key(job, self.dst_fmt.key)
            reserved = {p for p, owner in manifest.owners().items() if owner != key}
            reserved.add(os.path.normcase(os.path.abspath(target)))
            new = free_name(target, reserved)
            job.message = f"Saved beside the existing output, as {new.stem}."
            return new
        if target.exists() and not target.is_file():
            job.status = STATUS_FAILED
            job.message = output_txn.not_a_file_message(target.name)
            return None
        if target.exists() and not os.access(target, os.W_OK):
            job.status = STATUS_FAILED
            job.message = f"Could not replace existing output: {target.name} is read-only."
            return None
        return target   # replaced only when the new files are committed (output_txn.commit)

    def _unique_outputs(self, files: List[Path], job: Job, manifest: Manifest,
                        folder: Path) -> Tuple[List[Path], str]:
        """Rename staged files whose final name another source's record holds
        to the first free `name (n)`, so no output, even under Replace, lands
        on a file recorded for a different source. Per-sheet names can clash
        across drawings (`A` sheet `B-C`, `A-B` sheet `C`), and the plan cannot
        see sheet names (CC-33). Returns (files, note for the row)."""
        key = manifest_key(job, self.dst_fmt.key)
        owners = manifest.owners()

        def foreign(p: Path) -> bool:
            return owners.get(_norm(p), key) != key

        staged = {f.name.lower() for f in files}
        out: List[Path] = []
        notes: List[str] = []
        for f in files:
            if foreign(folder / f.name):
                stem, ext, n = Path(f.name).stem, Path(f.name).suffix, 1
                while True:
                    n += 1
                    name = f"{stem} ({n}){ext}"
                    final = folder / name
                    if name.lower() in staged or foreign(final):
                        continue
                    if final.exists() and owners.get(_norm(final)) != key:
                        continue
                    break
                new = f.with_name(name)
                os.rename(f, new)
                staged.add(name.lower())
                notes.append(f"{f.name} is another file's output, so this one was saved as {name}.")
                f = new
            out.append(f)
        return out, " ".join(notes)

    def _own_outputs(self, job: Job, manifest: Manifest, target: Path) -> set:
        """Files recorded as this source's outputs under the name it is saved
        to now: they may be replaced even under Skip, when a recorded output
        was missing and the source is converted again (M2)."""
        entry = self._entry(job, manifest)
        if entry is None or os.path.normcase(os.path.abspath(target)) != os.path.normcase(
                os.path.abspath(job.target)):
            return set()
        return {os.path.normcase(os.path.abspath(manifest.abs(o))) for o in entry.outputs}

    def _no_longer_produced(self, job: Job, manifest: Manifest, outputs: List[Path]) -> str:
        """Files this source produced last time and not this time (a sheet
        removed from a drawing). They stay on disk; the row and the report
        list them."""
        entry = self._entry(job, manifest)
        if entry is None:
            return ""
        now = {os.path.normcase(os.path.abspath(p)) for p in outputs}
        gone = [manifest.abs(o) for o in entry.outputs
                if os.path.normcase(os.path.abspath(manifest.abs(o))) not in now
                and manifest.abs(o).exists()]
        if not gone:
            return ""
        return "No longer produced, left in place: " + ", ".join(p.name for p in gone) + "."

    @staticmethod
    def _emit(progress: Optional[ProgressFn], i: int, total: int, job: Job) -> None:
        if progress is not None:
            try:
                progress(i, total, job)
            except Exception:  # noqa: BLE001 - a UI callback must not stop a run
                log.exception("progress callback failed")

    # ----------------------------------------------------------- report
    def write_report(self, summary: RunSummary) -> Optional[Path]:
        dest = Path(self.s.dest_dir)
        when = stamp()
        try:
            dest.mkdir(parents=True, exist_ok=True)
            # Exclusive create: a second batch in the same second gets -2, -3
            # instead of replacing the first one's report (CC-41).
            n = 1
            while True:
                path = dest / (f"{REPORT_PREFIX}{when}{REPORT_SUFFIX}" if n == 1
                               else f"{REPORT_PREFIX}{when}-{n}{REPORT_SUFFIX}")
                try:
                    fh = path.open("x", newline="", encoding="utf-8-sig")
                    break
                except FileExistsError:
                    n += 1
            with fh:
                w = csv.writer(fh)
                w.writerow(["source", "from", "to", "status", "document", "output",
                            "seconds", "message"])
                for j in summary.jobs:
                    outs = REPORT_OUTPUT_SEPARATOR.join(str(p) for p in j.outputs) or str(j.target)
                    w.writerow([str(j.source), self.src_fmt.key, self.dst_fmt.key, j.status,
                                j.doc_kind, outs, f"{j.seconds:.1f}", j.message])
            return path
        except OSError as exc:
            log.warning("Could not write report: %s", exc)
            return None
