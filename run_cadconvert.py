"""Start CAD Convert from a source checkout: python run_cadconvert.py [options]

Run as a script, Python puts this file's folder first on sys.path, not the
folder the command was typed in, so a .py file in a folder of supplier files
cannot be imported in place of the standard library or of CAD Convert
(CC-32). `python -m cadconvert` puts the working folder first; use this file,
or run_cadconvert.bat, instead. With no options it opens the window.
"""
import sys

from cadconvert.cli import main

if __name__ == "__main__":
    sys.exit(main())
