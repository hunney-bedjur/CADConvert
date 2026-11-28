"""CAD Convert desktop window.

A local HTTP server (127.0.0.1, random port, per-launch token) serves the UI
page and a small JSON API over the engine. The page opens in an Edge (or
Chrome) app window: no tabs, no address bar. The server exits when the window
has gone and no batch is running (see _watchdog and M7 in the CHANGELOG).

Run:  python -m cadconvert          (no arguments)
      python -m cadconvert.ui.server --no-window --port 8765   (testing)
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import APP_NAME, __version__
from .. import config as cfg
from .. import coord
from ..cli import EXIT_CANCELLED
from ..engine import EXISTS_NONE, EXISTS_PARTIAL, EXISTS_RECORDED, EXISTS_UNRECORDED, Engine
from ..manifest import Manifest
from ..formats import (FALLBACK_TARGETS, INPUT_FORMATS, OUTPUT_FORMATS, STEP_APS, InputFormat, check_pair,
                       resolve_input, resolve_output, same_format)
from ..limits import BYE_GRACE_S, CONSOLE_CLOSE_WAIT_S, IDLE_LIMIT_S, WATCHDOG_TICK_S
from ..paths import static_dir
from ..scanner import (STATUS_DONE, STATUS_FAILED, STATUS_QUEUED, STATUS_RUNNING,
                       STATUS_SKIPPED, Job, Walker, iter_candidates)
from . import desktop

log = logging.getLogger("cadconvert")
STATIC = static_dir()          # source tree or the installed bundle
MAX_ROWS = 3000                # rows sent to the page; the CSV report has every row
MAX_BODY = 64 * 1024           # bytes; every request body is a small JSON object (CC-14)
TOKEN_BYTES = 16               # per-launch token entropy, before URL-safe encoding
SECONDS_PER_MINUTE = 60
ESTIMATE_MIN_FILES = 2         # converted files needed before the window estimates the time left

INPUT_GROUPS = {
    "sldprt": "SOLIDWORKS", "sldasm": "SOLIDWORKS", "slddrw": "SOLIDWORKS",
    "prtdot": "SOLIDWORKS", "asmdot": "SOLIDWORKS", "drwdot": "SOLIDWORKS",
    "inventor": "Other CAD", "catia": "Other CAD", "creo": "Other CAD", "nx": "Other CAD",
    "solidedge": "Other CAD", "cadkey": "Other CAD",
    "stl": "Mesh", "obj": "Mesh", "off": "Mesh", "ply": "Mesh", "3mf": "Mesh", "vrml": "Mesh",
    "dxf": "2D", "dwg": "2D",
}
OUTPUT_GROUPS = {"native": "SOLIDWORKS", "neutral": "Neutral 3D", "mesh": "Mesh & visual",
                 "visual": "Mesh & visual", "document": "Documents & 2D", "2d": "Documents & 2D",
                 "image": "Images"}

# Names the window uses for settings keys, for messages about saved values.
SETTING_LABELS = {
    "source_dir": "Source folder", "dest_dir": "Save to", "source_format": "Convert from",
    "target_format": "Convert to", "recursive": "Include subfolders",
    "mirror_tree": "Keep folder tree", "existing": "If the output already exists",
    "write_report": "Write a CSV report", "prog_id": "SOLIDWORKS release",
    "show_window": "Show the SOLIDWORKS window", "fast_mode": "Fast mode",
    "restart_every": "Restart SOLIDWORKS after", "use_3d_interconnect": "Use 3D Interconnect",
    "mesh_import_as": "Open mesh files as", "step_ap": "STEP application protocol",
    "dxf_sheets": "Drawings with several sheets", "settings.json": "The settings file",
}


class Conflict(RuntimeError):
    """The request is refused in the current phase (HTTP 409)."""


NOT_WHILE_RUNNING = "Not while a batch is running."


def _fix_target(s: cfg.Settings) -> None:
    """Keep the target valid for the source, and different from it."""
    src = resolve_input(s.source_format)
    cur = resolve_output(s.target_format)
    if check_pair(src, cur)[0] and not same_format(src, cur):
        return
    for pref in FALLBACK_TARGETS:
        o = resolve_output(pref)
        if check_pair(src, o)[0] and not same_format(src, o):
            s.target_format = pref
            return


def _mark_existing(jobs: List[Job]) -> None:
    """Note which planned files are on disk, once per scan or run, so a poll
    never stats every row (CC-38). Call outside the state lock."""
    for j in jobs:
        try:
            j.target_exists = j.target.exists()
        except OSError:
            j.target_exists = False


def _session_factory():
    if os.environ.get("CADCONVERT_DEMO") == "1":
        from .demo import DemoSession
        return DemoSession
    from ..sw_session import SolidWorksSession
    return SolidWorksSession


def _notice(key: str, title: str, body: str) -> Dict[str, str]:
    """An attention block for the page: one line of what, one of what next."""
    return {"key": key, "title": title, "body": body}


def reset_notice(reset_keys: List[str]) -> Optional[Dict[str, str]]:
    if not reset_keys:
        return None
    names = ", ".join(SETTING_LABELS.get(k, k) for k in reset_keys)
    return _notice("reset", f"Some saved settings could not be used and were reset: {names}.",
                   "They are back at their defaults. The values that were not used are "
                   "in the log. Set them again if you need them.")


class AppState:
    def __init__(self, settings: cfg.Settings, reset_keys: Optional[List[str]] = None,
                 walker: Walker = iter_candidates) -> None:
        self.lock = threading.RLock()
        self.s = settings
        self.walker = walker             # the one folder walk per scan (CC-23); injectable for tests
        self.jobs: List[Job] = []
        self.phase = "idle"              # idle | running | done | stopped
        self.error: Optional[Dict[str, str]] = None
        self.notice = ""
        self.startup_attention: List[Dict[str, str]] = [n for n in [reset_notice(reset_keys or [])] if n]
        self.scan_attention: List[Dict[str, str]] = []
        self.run_attention: List[Dict[str, str]] = []
        self.in_effect: Dict[str, Any] = {}
        self.session_text = ""
        self.engine: Optional[Engine] = None
        self.run_started = 0.0
        self.run_finished = 0.0
        self.current: Optional[int] = None
        self.current_since = 0.0
        self.report = ""
        self.detect: Dict[str, Any] = {}
        self.last_ping = time.monotonic()  # last request of any kind except /api/bye
        self.bye_at = 0.0                  # when the page last said goodbye; 0 = never
        self.releases = desktop.solidworks_releases()
        self.retried: set = set()        # job indices re-run with Retry
        # per job, at scan time: (what exists by the manifest, note for the row) (CC-15, M2)
        self.preview: List[Tuple[str, str]] = []
        self._gen = 0                    # bumped per refresh and per run; a stale scan is discarded
        self.scanning = False            # a folder walk is in progress (list state, spec V6)
        self.planning = False            # Convert is reading the folder, outside the lock (CC-38)
        self.worker: Optional[threading.Thread] = None   # the batch thread; joined on exit (CC-34)
        self.session_obj: Any = None     # live session, for the phase named in the Work tag

    # ------------------------------------------------------------- scan
    def refresh(self) -> None:
        """Detect formats in the source folder, then plan the current pair.

        The folder walk runs outside the state lock, on a copy of the settings,
        so /api/state keeps answering while a large or network folder is read
        (CC-15). A result is discarded if another refresh or a run started in
        the meantime (CC-30). `scanning` is cleared on every way out, including
        an unexpected error, so the window is never left reading forever (CC-27).
        """
        with self.lock:
            if self.phase == "running":
                return
            self._gen += 1
            gen = self._gen
            s = cfg.from_dict(asdict(self.s))
            self.error = None
            self.notice = ""
            self.scan_attention = []
            self.run_attention = []
            self.in_effect = {}
            self.detect = {}
            self.jobs = []
            self.preview = []
            self.retried = set()
            self.report = ""
            self.phase = "idle"
            self.scanning = True
        result = None
        try:
            result = self._scan(s)
        except Exception as exc:  # noqa: BLE001 - shown in the window, not lost
            log.exception("scan failed")
            result = ({}, [], [], "", {"title": "The source folder could not be read.",
                                       "body": f"{type(exc).__name__}: {exc}"}, [])
        finally:
            with self.lock:
                if gen == self._gen and self.phase != "running":
                    self.scanning = False
                    if result is not None:
                        detect, jobs, preview, notice, error, attention = result
                        self.s.source_format, self.s.target_format = s.source_format, s.target_format
                        self.detect, self.jobs, self.preview = detect, jobs, preview
                        self.notice, self.error, self.scan_attention = notice, error, attention

    def _scan(self, s: cfg.Settings) -> Tuple[Dict[str, Any], List[Job], List[Tuple[str, str]], str,
                                              Optional[Dict[str, str]], List[Dict[str, str]]]:
        src = Path(s.source_dir) if s.source_dir else None
        if not (src and src.is_dir()):
            return {}, [], [], "", None, []
        dest = Path(s.dest_dir) if s.dest_dir else None
        try:
            candidates = self.walker(src, s.recursive, dest)
        except OSError as exc:
            return {}, [], [], "", {"title": "The source folder could not be read.",
                                    "body": str(exc)}, []
        # Read only: a scan never writes to the destination. Recorded outputs
        # are left out before counting, so summary and plan agree (CC-23).
        manifest = Manifest.load(dest) if dest else Manifest(src)
        candidates = manifest.without_outputs(candidates)
        detect = count_formats(candidates)
        notice = ""
        counts = detect.get("counts", {})
        if counts.get(s.source_format, 0) == 0 and counts:
            best = max(INPUT_FORMATS, key=lambda f: (counts.get(f.key, 0),
                                                     -INPUT_FORMATS.index(f)))
            old = resolve_input(s.source_format).label
            s.source_format = best.key
            notice = (f"No {old} files here; switched From to {best.label} "
                      f"({counts[best.key]} found).")
            _fix_target(s)
        jobs: List[Job] = []
        preview: List[Tuple[str, str]] = []
        attention: List[Dict[str, str]] = []
        error: Optional[Dict[str, str]] = None
        if manifest.problem:
            attention.append(_notice(
                "manifest", f"This folder's conversion record could not be used: {manifest.problem}.",
                "It is set aside, not deleted, when the next batch starts, and a new one is "
                "begun. Until then outputs are named as before v1.2.0."))
        if s.dest_dir:
            try:
                engine = Engine(s, session_factory=_session_factory())
                jobs = engine.build_plan(candidates, manifest)
                preview = engine.preview(jobs, manifest)
                for j, (state, _) in zip(jobs, preview, strict=True):
                    if state == EXISTS_RECORDED:       # show the recorded files, every sheet
                        e = manifest.resolve(j.source, engine.dst_fmt.key)
                        j.outputs = [manifest.abs(o) for o in e.outputs] if e else []
                    elif state == EXISTS_UNRECORDED:   # per-sheet files found by name (CC-35)
                        j.outputs = list(engine.claimed(j))
                _mark_existing(jobs)
            except Exception as exc:  # noqa: BLE001
                error = {"title": "The source folder could not be read.", "body": str(exc)}
        return detect, jobs, preview, notice, error, attention

    def _fix_target(self) -> None:
        _fix_target(self.s)

    # -------------------------------------------------------------- run
    def start_run(self, retry_index: Optional[int] = None) -> None:
        if retry_index is not None:
            self._start_retry(retry_index)
            return
        with self.lock:
            if self.phase == "running" or self.planning:
                raise Conflict("A batch is already running.")
            # The engine gets its own copy: no handler can reach a running
            # batch's settings (M3.3, CC-24).
            settings = cfg.from_dict(asdict(self.s))
            # A scan already walking the folder is discarded when it lands (CC-30).
            self._gen += 1
            gen = self._gen
            self.planning, self.scanning = True, True
        # Validate and walk the folder outside the lock, so /api/state keeps
        # answering on a large or network folder (CC-38).
        try:
            engine = Engine(settings, session_factory=self._wrapped_factory())
            problems = engine.validate()
            if problems:
                raise RuntimeError(" ".join(problems))
            src, dest = Path(settings.source_dir), Path(settings.dest_dir)
            jobs = engine.build_plan(self.walker(src, settings.recursive, dest))
            _mark_existing(jobs)
        except BaseException:
            with self.lock:
                self.planning = False
                if gen == self._gen:
                    self.scanning = False
            raise
        with self.lock:
            self.planning = False
            if gen != self._gen:
                raise Conflict("The settings changed while the folder was read. Press Convert again.")
            self.jobs = jobs
            self.preview = []
            self.retried = set()
            self.report = ""
            self._begin(engine, jobs, full_run=True)

    def _start_retry(self, retry_index: int) -> None:
        with self.lock:
            if self.phase == "running" or self.planning:
                raise Conflict("A batch is already running.")
            # Enforced here, not only by the page showing Retry on failed
            # rows (CC-8): any other row may point at a file the user owns.
            if (isinstance(retry_index, bool) or not isinstance(retry_index, int)
                    or not 0 <= retry_index < len(self.jobs)):
                raise RuntimeError("That row no longer exists. Rescan and try again.")
            job = self.jobs[retry_index]
            if job.status != STATUS_FAILED:
                raise RuntimeError("Only a failed file can be retried.")
            settings = cfg.from_dict(asdict(self.s))
            settings.write_report = False
            self._gen += 1
            engine = Engine(settings, session_factory=self._wrapped_factory())
            self.retried.add(retry_index)
            # No clean-up of the final name: a failed attempt never writes
            # there (M1), so the old clock-based guess is gone (CC-20).
            job.status, job.message, job.seconds, job.outputs = STATUS_QUEUED, "", 0.0, []
            self._begin(engine, [job], full_run=False)

    def _begin(self, engine: Engine, run_jobs: List[Job], full_run: bool) -> None:
        """Start the batch thread. Called with the lock held."""
        self.engine = engine
        self.phase = "running"
        self.scanning = False
        self.error = None
        self.notice = ""
        self.run_attention = []
        self.in_effect = {}
        self.run_started = time.monotonic()
        self.run_finished = 0.0
        cfg.save(self.s)
        # Not a daemon: on Ctrl+C the process waits for the current file to
        # finish and the record to be written (CC-34).
        self.worker = threading.Thread(target=self._worker, args=(engine, run_jobs, full_run),
                                       name="cadconvert-batch")
        self.worker.start()

    def join_worker(self, timeout: Optional[float] = None) -> bool:
        """Wait for the batch thread; True when none is running any more."""
        w = self.worker
        if w is not None and w.is_alive():
            w.join(timeout)
            return not w.is_alive()
        return True

    def _wrapped_factory(self):
        base = _session_factory()
        state = self

        def factory(settings):
            sess = base(settings)
            state.session_obj = sess
            orig_start, orig_restart = sess.start, sess.restart

            def start():
                text = orig_start()
                state.session_text = text
                return text

            def restart():
                text = orig_restart()
                state.session_text = text
                return text
            sess.start, sess.restart = start, restart
            return sess
        return factory

    def _progress(self, i: int, total: int, job: Job) -> None:
        with self.lock:
            if job.status == STATUS_RUNNING:
                self.current = self.jobs.index(job) if job in self.jobs else None
                self.current_since = time.monotonic()
            elif self.current is not None and self.jobs[self.current] is job:
                self.current = None

    def _worker(self, engine: Engine, jobs: List[Job], full_run: bool) -> None:
        try:
            summary = engine.run(jobs, progress=self._progress, full_plan=full_run)
            _mark_existing(jobs)                 # outside the lock (CC-38)
            with self.lock:
                stopped = summary.cancelled or summary.aborted or summary.pref_error
                self.phase = "stopped" if stopped else "done"
                self.in_effect = dict(summary.in_effect)
                if full_run and summary.report:
                    self.report = str(summary.report)
                if summary.pref_error:
                    self.error = {
                        "title": summary.pref_title or
                                 f"SOLIDWORKS did not accept the {summary.pref_label} setting, "
                                 f"so nothing was converted.",
                        "body": f"{summary.pref_error} Files saved under another setting than "
                                f"the one chosen would be wrong. Check the setting in Settings, "
                                f"then press Convert again."}
                elif summary.aborted:
                    title, _, last = summary.aborted.partition(" Last error: ")
                    self.error = {"title": title,
                                  "body": f"{last} Open one of these files in SOLIDWORKS and save it "
                                          f"as the target format by hand. If that also crashes, the "
                                          f"problem is in SOLIDWORKS or the file. If it works, open "
                                          f"the log and send it, so the failing call can be traced."}
                if summary.restore_failures:
                    self.run_attention.append(_notice(
                        "restore",
                        "SOLIDWORKS preferences were not restored: "
                        + "; ".join(summary.restore_failures) + ".",
                        "CAD Convert tries again the next time it starts SOLIDWORKS. Until "
                        "then, check them in SOLIDWORKS under Tools, Options before exporting "
                        "by hand."))
                if summary.manifest_note:
                    if not summary.manifest_set_aside:
                        body = ("The outputs were written. Until the record can be written, Skip "
                                "may show them as files CAD Convert did not make.")
                    elif summary.adopted:
                        body = (f"{summary.adopted} output file(s) already in the folder were "
                                f"recorded again from their names.")
                    else:
                        body = "No output already in the folder could be recorded from its name."
                    self.run_attention.append(_notice("manifest-run", summary.manifest_note, body))
                if summary.abandoned:
                    self.run_attention.append(_notice(
                        "abandoned", "The previous CAD Convert batch ended without finishing.",
                        "Any SOLIDWORKS preferences it changed were restored when this batch "
                        "started SOLIDWORKS."))
        except coord.BatchBusy as exc:         # also DestinationBusy (CC-46)
            with self.lock:
                self.phase = "idle"
                if not full_run:
                    for j in jobs:
                        j.status, j.message = STATUS_FAILED, "Not retried: another batch is running."
                self.error = {"title": str(exc),
                              "body": "Nothing was converted. Press Convert again when the "
                                      "other batch has finished."}
        except coord.DestinationUnavailable as exc:
            with self.lock:
                self.phase = "idle"
                if not full_run:
                    for j in jobs:
                        j.status, j.message = STATUS_FAILED, "Not retried: the destination cannot be written."
                self.error = {"title": "The destination folder cannot be written to.",
                              "body": f"{exc} Nothing was converted. Check the folder and your "
                                      f"access to it, then press Convert again."}
        except ImportError as exc:
            with self.lock:
                self.phase = "idle"
                self.error = {"title": "pywin32 is not installed, so SOLIDWORKS cannot be driven.",
                              "body": f"Close this window and run run_cadconvert.bat once; it offers "
                                      f"to install pywin32. ({exc})"}
        except Exception as exc:  # noqa: BLE001
            log.exception("run failed")
            with self.lock:
                self.phase = "idle"
                self.error = {"title": "SOLIDWORKS could not be started.",
                              "body": f"{type(exc).__name__}: {exc}. Check that SOLIDWORKS opens "
                                      f"normally and its licence is active, then press Convert again."}
        finally:
            with self.lock:
                self.current = None
                self.run_finished = time.monotonic()
                self.engine = None

    def resolve_open(self, body: Dict[str, Any]) -> Path:
        """The only paths /api/open will open: a row's output, the report,
        the log or the settings file. The page never supplies a path (CC-9)."""
        what = body.get("what")
        with self.lock:
            if what == "row":
                i = body.get("row")
                if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(self.jobs):
                    raise RuntimeError("That row no longer exists.")
                j = self.jobs[i]
                p = j.outputs[0] if j.outputs else j.target
                # Containment is checked on resolved paths (links followed);
                # the path opened is the one the user chose, not its UNC form (C2).
                dest = Path(self.s.dest_dir).resolve() if self.s.dest_dir else None
                rp = p.resolve()
                if dest is None or (rp != dest and dest not in rp.parents):
                    raise RuntimeError("Only files in the destination folder are opened.")
                return Path(os.path.abspath(p))
            if what == "report" and self.report:
                return Path(self.report)
        if what == "log":
            return cfg.settings_dir() / "cadconvert.log"
        if what == "settings":
            return cfg.settings_path()
        raise RuntimeError("Nothing to open.")

    def stop(self) -> None:
        with self.lock:
            if self.engine is not None:
                self.engine.cancel_event.set()

    # -------------------------------------------------------- serialise
    def snapshot(self) -> Dict[str, Any]:
        """State for the page. Row tags follow the v3.1 status model (§6):
        wait, work, attn, done, fault. Strings use commas, no middle dots or
        arrows (v3.1 §7, check V3)."""
        with self.lock:
            now = time.monotonic()
            dest = Path(self.s.dest_dir) if self.s.dest_dir else None
            idle = self.phase == "idle"
            counts = {"all": len(self.jobs), "waiting": 0, "converted": 0, "skipped": 0,
                      "issues": 0, "failed": 0}
            rows: List[Dict[str, Any]] = []
            crashes: List[str] = []
            done_secs: List[float] = []
            for i, j in enumerate(self.jobs):
                status, message = j.status, j.message
                state, note = self.preview[i] if i < len(self.preview) else (EXISTS_NONE, "")
                known = state != EXISTS_NONE
                exists = idle and status == STATUS_QUEUED and known
                if exists and self.s.existing == cfg.EXISTING_SKIP:
                    if state == EXISTS_PARTIAL:
                        message, exists = note, False         # converted again
                    else:
                        status, message = STATUS_SKIPPED, note
                if status == STATUS_QUEUED:
                    tag, fam = "Waiting", "wait"
                    counts["waiting"] += 1
                    if exists and self.s.existing == cfg.EXISTING_OVERWRITE:
                        message = "The existing file will be replaced."
                    elif exists:
                        message = "An output with this name exists; the new file is saved beside it."
                elif status == STATUS_RUNNING:
                    tag, fam = _phase(getattr(self.session_obj, "step", "")), "work"
                elif status == STATUS_SKIPPED:
                    tag, fam = "Skipped, exists", "wait"
                    counts["skipped"] += 1
                    # Only a reason worth reading: not recorded, or the source changed (M2, Q-6)
                    message = note if j.status == STATUS_QUEUED else j.note
                elif status == STATUS_DONE:
                    done_secs.append(j.seconds)
                    counts["converted"] += 1
                    if i in self.retried:
                        tag, fam = "Converted on retry", "attn"
                        counts["issues"] += 1
                    else:
                        tag, fam = "Converted", "done"
                    if j.message.startswith("Warnings:"):
                        tag, fam = "Converted, warnings", "attn"
                        counts["issues"] += 1
                else:
                    stopped = message.startswith("Not converted: batch stopped")
                    tag, fam = ("Batch stopped" if stopped else "Failed"), "fault"
                    counts["failed"] += 1
                    counts["issues"] += 1
                    if message.startswith("SOLIDWORKS stopped responding"):
                        crashes.append(j.source.name)
                if i >= MAX_ROWS:
                    continue
                out = j.outputs[0] if j.outputs else j.target
                if status == STATUS_RUNNING:
                    secs = f"{now - self.current_since:.0f} s"
                elif status == STATUS_DONE:
                    secs = f"{j.seconds:.1f} s"
                else:
                    secs = ""
                more = f", and {len(j.outputs) - 1} more" if len(j.outputs) > 1 else ""
                rows.append({
                    "i": i, "file": j.source.name,
                    "folder": "" if str(j.relative.parent) == "." else str(j.relative.parent),
                    "kind": j.doc_kind, "status": status, "tag": tag, "family": fam,
                    "output": (_rel(out, dest) + more) if dest and status != STATUS_FAILED else "",
                    "time": secs, "message": message,
                    "open": bool(j.outputs) or (j.target_exists and status in (STATUS_QUEUED, STATUS_SKIPPED)),
                    "retry": status == STATUS_FAILED,
                })
            finished = counts["converted"] + counts["skipped"] + counts["failed"]
            elapsed = ((self.run_finished or now) - self.run_started) if self.run_started else 0.0
            position = min(len(self.jobs), finished + (1 if self.current is not None else 0))
            estimate = ""
            if self.phase == "running" and len(done_secs) >= ESTIMATE_MIN_FILES:
                left = counts["waiting"] + (1 if self.current is not None else 0)
                avg = sum(done_secs) / len(done_secs)
                mins = avg * left / SECONDS_PER_MINUTE
                span = "under a minute" if mins < 1 else f"about {mins:.0f} min"
                estimate = (f"{span[0].upper()}{span[1:]} left, from the average of the "
                            f"{len(done_secs)} files converted so far.")
            effective = self.in_effect
            if self.phase == "running":
                effective = dict(getattr(self.session_obj, "in_effect", {}) or {})
            return {
                "settings": asdict(self.s), "phase": self.phase, "error": self.error,
                "notice": self.notice, "session": self.session_text, "detect": self.detect,
                "attention": self.startup_attention + self.scan_attention + self.run_attention,
                # Values SOLIDWORKS reports after the run set them (M5), by setting key
                "in_effect": {"step_ap": effective["swStepAP"]} if "swStepAP" in effective else {},
                "rows": rows, "truncated": max(0, len(self.jobs) - MAX_ROWS), "counts": counts,
                "queued": counts["waiting"], "finished": finished, "position": position,
                "elapsed": elapsed, "estimate": estimate, "report": self.report,
                "crashes": crashes, "releases": self.releases, "scanning": self.scanning,
            }


# Work-tag text names the phase (spec v3.1 §6: CAD Convert work = Opening, Saving),
# taken from the last SOLIDWORKS call the session made. Closing the document is
# shown as part of the save (Q-3): the spec names two phases, and users see one.
_SAVING_STEPS = ("ExportPdfData", "Extension", "SaveAs", "GetSheetNames", "CloseDoc",
                 "ActivateSheet")


def _phase(step: str) -> str:
    if step.startswith(_SAVING_STEPS):
        return "Saving"
    return "Opening"


def _rel(p: Path, base: Optional[Path]) -> str:
    try:
        return str(p.relative_to(base)) if base else str(p)
    except ValueError:
        return str(p)


def count_formats(candidates: List[Path]) -> Dict[str, Any]:
    """Count files per source format, with folder and size totals, from the
    walker's list: the same list the plan filters, so the two agree (CC-23)."""
    by_ext: Dict[str, List[str]] = {}
    for f in INPUT_FORMATS:
        for e in f.extensions:
            by_ext.setdefault(e, []).append(f.key)
    counts: Dict[str, int] = {}
    sizes: Dict[str, int] = {}
    dirs_with: Dict[str, set] = {}
    for p in candidates:
        try:
            size = os.path.getsize(p)
        except OSError:
            size = 0
        for key in by_ext.get(p.suffix.lower(), ()):
            counts[key] = counts.get(key, 0) + 1
            sizes[key] = sizes.get(key, 0) + size
            dirs_with.setdefault(key, set()).add(os.path.normcase(str(p.parent)))
    return {"counts": counts, "sizes": sizes,
            "folders": {k: len(v) for k, v in dirs_with.items()}}


def detect_formats(src: Path, recursive: bool, exclude: Optional[Path],
                   walker: Walker = iter_candidates) -> Dict[str, Any]:
    """Count files per source format, plus folder and size totals."""
    return count_formats(walker(Path(src), recursive, exclude))


def meta() -> Dict[str, Any]:
    return {
        "app": APP_NAME, "version": __version__,
        "inputs": [{"key": f.key, "label": f.label, "exts": list(f.extensions),
                    "kinds": sorted(f.kinds), "note": f.note,
                    "group": INPUT_GROUPS.get(f.key, "Neutral 3D")} for f in INPUT_FORMATS],
        "outputs": [{"key": o.key, "label": o.label, "ext": o.extension, "kinds": sorted(o.kinds),
                     "note": o.note, "group": OUTPUT_GROUPS[o.family]} for o in OUTPUT_FORMATS],
        "step_aps": list(STEP_APS),
        "settings_path": str(cfg.settings_path()),
        "log_path": str(cfg.settings_dir() / "cadconvert.log"),
        "python": desktop.python_info(),
        "windows": desktop.IS_WINDOWS,
    }


def pair_info(src_key: str) -> Dict[str, Dict[str, str]]:
    src: InputFormat = resolve_input(src_key)
    out = {}
    for o in OUTPUT_FORMATS:
        ok, why = check_pair(src, o)
        out[o.key] = {"ok": ok, "why": why}
    return out


# ------------------------------------------------------------------ HTTP
def _csp() -> str:
    """Content-Security-Policy with a hash for each inline script (CC-13)."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    hashes = ["'sha256-" + base64.b64encode(hashlib.sha256(m.encode("utf-8")).digest()).decode() + "'"
              for m in re.findall(r"<script>(.*?)</script>", html, flags=re.S)]
    return ("default-src 'none'; img-src 'self'; connect-src 'self'; style-src 'unsafe-inline'; "
            f"script-src {' '.join(hashes)}; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'")


# --- POST routes and what each may do while a batch runs (M3, CC-24) ------------
# The dispatch table and the policy are one table, so a route cannot exist
# without a policy. tests/test_hardening.py iterates it.
RUN_ALLOWED = True
RUN_REFUSED = False

POST_ROUTES: Dict[str, Tuple[str, bool]] = {
    "/api/settings": ("post_settings", RUN_REFUSED),
    "/api/browse": ("post_browse", RUN_REFUSED),
    "/api/rescan": ("post_rescan", RUN_REFUSED),
    "/api/run": ("post_run", RUN_REFUSED),
    "/api/retry": ("post_retry", RUN_REFUSED),
    "/api/stop": ("post_stop", RUN_ALLOWED),
    "/api/open": ("post_open", RUN_ALLOWED),
    "/api/ping": ("post_ping", RUN_ALLOWED),
    "/api/bye": ("post_bye", RUN_ALLOWED),
}
GET_ROUTES = {"/api/meta", "/api/state", "/api/pairs"}   # read-only; allowed in every phase

RESCAN_KEYS = {"source_dir", "dest_dir", "source_format", "recursive", "mirror_tree",
               "target_format", "existing"}


class Handler(BaseHTTPRequestHandler):
    state: AppState
    token: str
    port: int = 0
    csp: str = ""
    browse: Callable[[str, str], Optional[str]] = staticmethod(desktop.browse_folder)
    server_version = "CADConvert"
    sys_version = ""

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if ctype.startswith("text/html") and self.csp:
            self.send_header("Content-Security-Policy", self.csp)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: Any, code: int = HTTPStatus.OK) -> None:
        self._send(code, json.dumps(data).encode("utf-8"), "application/json")

    def _authorised(self) -> bool:
        sent = self.headers.get("X-Token") or ""
        if not hmac.compare_digest(sent.encode("utf-8"), self.token.encode("utf-8")):
            self._json({"error": "forbidden"}, HTTPStatus.FORBIDDEN)
            return False
        return True

    def _host_ok(self) -> bool:
        """Reject any Host but this server's own, which defeats DNS rebinding (CC-13)."""
        host = (self.headers.get("Host") or "").lower()
        if host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            return True
        self._send(HTTPStatus.MISDIRECTED_REQUEST, b"misdirected request", "text/plain")
        return False

    def do_GET(self) -> None:  # noqa: N802
        # Any failure answers 500 with a reason; v1.1.0 dropped the
        # connection, and the page saw only a network error (CC-27).
        try:
            self._get()
        except Exception as exc:  # noqa: BLE001
            log.exception("GET %s failed", self.path)
            self._json({"error": f"{type(exc).__name__}: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _get(self) -> None:
        if not self._host_ok():
            return
        path = self.path.split("?")[0]
        if path == "/":
            self._send(HTTPStatus.OK, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path in ("/logo.png", "/logo@2x.png", "/favicon.png"):
            # The logo is not MIT-licensed (LICENSE, Exclusion); a fork may
            # remove the files, and the window then shows the app name only.
            name = "hunney_bedjur_transparent.png" if path == "/logo.png" else "hunney_bedjur_transparent@2x.png"
            if (STATIC / name).is_file():
                self._send(HTTPStatus.OK, (STATIC / name).read_bytes(), "image/png")
            else:
                self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
        elif path.startswith("/api/"):
            if not self._authorised():
                return
            self.state.last_ping = time.monotonic()
            if path == "/api/meta":
                self._json(meta())
            elif path == "/api/state":
                self._json(self.state.snapshot())
            elif path == "/api/pairs":
                self._json(pair_info(self.state.s.source_format))
            else:
                self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
        else:
            self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")

    def do_POST(self) -> None:  # noqa: N802
        if not self._host_ok() or not self._authorised():
            return
        st = self.state
        path = self.path.split("?")[0]
        route = POST_ROUTES.get(path)
        if route is None:
            self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        method, allowed_during_run = route
        if path != "/api/bye":
            st.last_ping = time.monotonic()
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= MAX_BODY:
                self._json({"error": "request too large"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                self.close_connection = True
                return
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object.")
            # The policy check, under the lock, before dispatch. Handlers that
            # wait (the folder dialog) check again afterwards.
            with st.lock:
                if st.phase == "running" and not allowed_during_run:
                    raise Conflict(NOT_WHILE_RUNNING)
            result = getattr(self, method)(st, body)
            self._json(result)
        except Conflict as exc:
            self._json({"error": str(exc)}, HTTPStatus.CONFLICT)
        except Exception as exc:  # noqa: BLE001 - report to the page
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    # --- POST handlers: (state, body) -> JSON result ------------------------
    def post_settings(self, st: AppState, body: Dict[str, Any]) -> Any:
        with st.lock:
            if st.phase == "running":
                raise Conflict(NOT_WHILE_RUNNING)
            rejected: List[str] = []
            new = cfg.from_dict({**asdict(st.s), **body}, rejected)
            bad = [k for k in rejected if k in body]
            if bad:
                names = ", ".join(SETTING_LABELS.get(k, k) for k in bad)
                hint = (" Type the full path, starting with the drive letter."
                        if set(bad) & set(cfg.FOLDER_KEYS) else "")
                raise ValueError(f"{names}: that value is not accepted, so nothing was changed.{hint}")
            st.s = new
            if "source_format" in body:
                st._fix_target()
            cfg.save(st.s)
        if RESCAN_KEYS & set(body):
            st.refresh()
        return st.snapshot()

    def post_browse(self, st: AppState, body: Dict[str, Any]) -> Any:
        which = body.get("which", "source")
        key = "source_dir" if which == "source" else "dest_dir"
        title = ("Choose the SOURCE folder (files to convert)" if which == "source"
                 else "Choose the DESTINATION folder (converted files go here)")
        picked = self.browse(title, getattr(st.s, key) or st.s.source_dir)
        if picked:
            with st.lock:
                # The dialog can stay open for minutes; a batch may have
                # started meanwhile (M3.2). Its settings are a copy, but the
                # saved folder must not change under it either.
                if st.phase == "running":
                    raise Conflict(NOT_WHILE_RUNNING)
                setattr(st.s, key, os.path.abspath(picked))
                cfg.save(st.s)
            st.refresh()
        return st.snapshot()

    def post_rescan(self, st: AppState, body: Dict[str, Any]) -> Any:
        st.refresh()
        return st.snapshot()

    def post_run(self, st: AppState, body: Dict[str, Any]) -> Any:
        st.start_run()
        return st.snapshot()

    def post_retry(self, st: AppState, body: Dict[str, Any]) -> Any:
        idx = body.get("index")
        if isinstance(idx, bool) or not isinstance(idx, int):
            raise RuntimeError("Retry needs the row number of a failed file.")
        st.start_run(retry_index=idx)
        return st.snapshot()

    def post_stop(self, st: AppState, body: Dict[str, Any]) -> Any:
        st.stop()
        return st.snapshot()

    def post_open(self, st: AppState, body: Dict[str, Any]) -> Any:
        desktop.open_path(str(st.resolve_open(body)), bool(body.get("select")))
        return {"ok": True}

    def post_ping(self, st: AppState, body: Dict[str, Any]) -> Any:
        return {"ok": True}

    def post_bye(self, st: AppState, body: Dict[str, Any]) -> Any:
        """The page is going away (pagehide). Not proof the window closed: a
        reload says goodbye and pings again at once."""
        with st.lock:
            st.bye_at = time.monotonic()
        return {"ok": True}


def should_exit(running: bool, now: float, last_request: float, bye_at: float) -> bool:
    """The server exits when the window has gone, and only then (M7).

    - A batch is running: never.
    - The page said goodbye and nothing arrived within BYE_GRACE_S: the
      window was closed (a reload would have pinged again).
    - Nothing at all for IDLE_LIMIT_S: the browser crashed or was killed. This
      is far above Chromium's one wake-up per minute for hidden pages, so a
      minimized window is not mistaken for a closed one (CC-28).
    """
    if running:
        return False
    if bye_at and bye_at >= last_request and now - bye_at >= BYE_GRACE_S:
        return True
    return now - last_request >= IDLE_LIMIT_S


def _watchdog(server: ThreadingHTTPServer, state: AppState,
              clock: Callable[[], float] = time.monotonic,
              sleep: Callable[[float], None] = time.sleep) -> None:
    while True:
        sleep(WATCHDOG_TICK_S)
        with state.lock:
            running = state.phase == "running"
            last, bye = state.last_ping, state.bye_at
        if should_exit(running, clock(), last, bye):
            log.info("Window closed; exiting.")
            server.shutdown()
            return


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="cadconvert-ui")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--no-window", action="store_true", help="Do not open a window (testing).")
    ap.add_argument("--token", default="", help=argparse.SUPPRESS)   # tests only
    args = ap.parse_args(argv)
    try:
        return _serve(args)
    except Exception as exc:  # noqa: BLE001 - a windowed app must not die silently (M6.6)
        log.exception("CAD Convert could not start.")
        log_path = cfg.settings_dir() / "cadconvert.log"
        if not args.no_window:
            desktop.show_error(f"{APP_NAME} could not start",
                               f"{type(exc).__name__}: {exc}\n\nDetails are in the log:\n{log_path}")
        return 1


def _serve(args: argparse.Namespace) -> int:
    from ..cli import setup_logging
    log_path = setup_logging(verbose=False)
    folder = cfg.settings_dir()
    if not args.no_window and not desktop.hold_app_mutex():
        # Another window process is running: show its window again, which
        # also brings back a batch whose window was closed (Q-2).
        if desktop.reopen_existing_window(folder, folder / "window"):
            log.info("CAD Convert is already running; opened its window again.")
            return 0
        desktop.show_error(f"{APP_NAME} is already running",
                           "Another CAD Convert window is starting or is not answering. "
                           "Wait a moment and start CAD Convert again.")
        return 1
    settings, reset = cfg.load()
    if reset:
        raw = cfg.raw_values()
        log.warning("Saved settings not used, reset to defaults: %s",
                    ", ".join(f"{k}={raw.get(k)!r}" for k in reset))
    state = AppState(settings, reset_keys=reset)
    state.refresh()
    Handler.state = state
    Handler.token = args.token or secrets.token_urlsafe(TOKEN_BYTES)
    Handler.csp = _csp()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    Handler.port = server.server_address[1]
    url = f"http://127.0.0.1:{server.server_address[1]}/?t={Handler.token}"

    print(f"{APP_NAME} {__version__} - hunney_bedjur")
    print("The window is open. Keep this console open; it closes with the window.")
    print(f"Log: {log_path}")
    if not args.no_window:
        desktop.write_instance(folder, Handler.port, Handler.token)
        cmd = desktop.app_window_command(url, folder / "window")
        try:
            if cmd:
                subprocess.Popen(cmd)
            else:
                webbrowser.open(url)
        except OSError:
            webbrowser.open(url)
        threading.Thread(target=_watchdog, args=(server, state), daemon=True).start()
    else:
        print(url)
        sys.stdout.flush()
    def close_console() -> None:          # console closed, logoff or shutdown (CC-34)
        state.stop()
        state.join_worker(CONSOLE_CLOSE_WAIT_S)
    desktop.on_console_close(close_console)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        state.stop()
        if not state.join_worker(0):
            print("Stopping after the current file. Press Ctrl+C again to quit at once.")
            sys.stdout.flush()
            try:
                state.join_worker()
            except KeyboardInterrupt:
                log.warning("Quit during a file at the user's request.")
                os._exit(EXIT_CANCELLED)
        server.server_close()
        if not args.no_window:
            desktop.clear_instance(folder)
    return 0


if __name__ == "__main__":
    sys.exit(main())
