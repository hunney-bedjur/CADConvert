"""Entry point for the installed build (PyInstaller).

The windowed executable has no console, so sys.stdout and sys.stderr are None
and the first write to either fails ('NoneType' object has no attribute
'write', seen in the BABELFISH windowed build). Both are pointed at os.devnull
before anything else is imported. The log file still records everything.
"""
import os
import sys

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115

from cadconvert.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
