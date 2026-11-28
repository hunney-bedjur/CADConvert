"""Timeouts, intervals and ranges, one named value each (Coding Standard §4).

Every value that bounds how long CAD Convert waits, how often it looks, or
which SOLIDWORKS releases it recognises lives here, with its unit and meaning.
"""
from __future__ import annotations

# --- Local server and window liveness (M7) -------------------------------------
IDLE_LIMIT_S = 1800        # s; exit when no request at all arrived for this long and no batch runs
BYE_GRACE_S = 10           # s; after the window says goodbye, exit if nothing else arrives within this
WATCHDOG_TICK_S = 2        # s; how often the watchdog looks at the two conditions above

# --- SOLIDWORKS start-up --------------------------------------------------------
START_TIMEOUT_S = 180      # s; longest wait for SOLIDWORKS to answer and finish starting
START_POLL_S = 2           # s; between attempts to reach a SOLIDWORKS that is still starting
STARTUP_DONE_POLL_S = 1    # s; between checks of StartupProcessCompleted
SETTLE_S = 3.0             # s; pause after an own instance has started, before the first document

# --- Desktop helpers -------------------------------------------------------------
DIALOG_TIMEOUT_S = 600     # s; longest a folder dialog may stay open
INSTANCE_PROBE_S = 2.0     # s; HTTP timeout when checking that a running window's server answers
INSTANCE_WAIT_S = 5.0      # s; how long a second launch waits for the first to publish instance.json
INSTANCE_WAIT_POLL_S = 0.25  # s; between looks for instance.json during that wait

# --- Destination manifest (M2) -----------------------------------------------------
MANIFEST_FLUSH_S = 2.0     # s; least time between two full manifest rewrites during a batch (always
                           # written at the end). Each committed job is appended to the pending
                           # file at once, so a killed process loses no record (CC-34)

# --- Shutdown (CC-34) ----------------------------------------------------------------
CONSOLE_CLOSE_WAIT_S = 4.0  # s; on console close, logoff or shutdown, wait this long for the running
                            # file to finish (Windows ends the process about 5 s after the event)

# --- Log file (CC-43) ----------------------------------------------------------------
LOG_MAX_BYTES = 5_000_000  # bytes; cadconvert.log is rotated at this size
LOG_BACKUPS = 3            # rotated logs kept: cadconvert.log.1 to .3

# --- SOLIDWORKS releases -----------------------------------------------------------
SW_REVISION_RANGE = (20, 40)   # major revisions probed in the registry, inclusive: 2012 to 2032
SW_YEAR_OFFSET = 1992          # release year = major revision + this (33 is SOLIDWORKS 2025)


def release_year(revision: int) -> int:
    """SOLIDWORKS release year for a major revision number (33 -> 2025)."""
    return SW_YEAR_OFFSET + int(revision)
