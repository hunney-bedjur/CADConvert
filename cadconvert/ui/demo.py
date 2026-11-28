"""Stand-in SOLIDWORKS session for trying the window without SOLIDWORKS.

Enabled only by the environment variable CADCONVERT_DEMO=1. Each "conversion"
waits briefly and writes a small text file at the target path. Never enabled
by default. Failure hooks, by source file name:

  fail      the open fails (ConversionError)
  crash     SOLIDWORKS stops responding (SessionDead)
  partial   half the output is written, then the save fails: the staging
            folder must leave nothing at the final name (CC-20)

and by environment variable:

  CADCONVERT_DEMO_REFUSE=1    SOLIDWORKS does not take the STEP AP value, so
                              the run stops before the first file (CC-26)
  CADCONVERT_DEMO_NORESTORE=1 a preference is reported as not restored
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from ..sw_session import ConversionError, PreferenceError, SessionDead

STEP_SECONDS = 0.3        # s; pause per phase, so the window shows Opening and Saving
START_SECONDS = 0.5       # s; pause for the stand-in start-up
DEMO_TEXT = "CAD Convert demo output from {source}\n"
PARTIAL_CHARS = 12        # characters a "partial" save writes before it fails


class DemoSession:
    def __init__(self, settings):
        self.s = settings
        self.attached = False
        self.step = ""
        self.in_effect = {}
        self.restore_failures = []

    @property
    def owns_instance(self):
        return True

    def start(self):
        time.sleep(START_SECONDS)
        return "Demo session, no SOLIDWORKS used"

    def prepare(self, src, dst):
        self.in_effect = {}
        if dst.uses_step_ap:
            if os.environ.get("CADCONVERT_DEMO_REFUSE") == "1":
                raise PreferenceError("swStepAP", int(self.s.step_ap), 0)
            self.in_effect["swStepAP"] = int(self.s.step_ap)

    def convert(self, source, target, src, dst):
        self.step = "OpenDoc6"          # the window names the phase from this
        time.sleep(STEP_SECONDS)
        self.step = "SaveAs"
        time.sleep(STEP_SECONDS)
        stem = Path(source).stem.lower()
        if "crash" in stem:
            raise SessionDead("SOLIDWORKS stopped responding during OpenDoc6 "
                              "(The remote procedure call failed. 0x800706BE).")
        if "fail" in stem:
            raise ConversionError("Could not open: swGenericError (code 1).")
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        text = DEMO_TEXT.format(source=source)
        if "partial" in stem:
            Path(target).write_text(text[:PARTIAL_CHARS])
            raise ConversionError("Save failed: swGenericSaveError (code 1).")
        Path(target).write_text(text)
        return "part", ""

    def restart(self):
        return "Demo session, restarted"

    def close(self, quit_app=None):
        if os.environ.get("CADCONVERT_DEMO_NORESTORE") == "1":
            self.restore_failures.append(f"STEP AP is {self.s.step_ap}, yours was 203")
