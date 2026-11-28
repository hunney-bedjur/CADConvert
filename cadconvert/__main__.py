"""`python -m cadconvert`.

`-m` puts the working folder first on sys.path, so a module there (a supplier
folder holding json.py) would be imported in place of the standard library.
That entry is removed here, before anything else is imported, unless it is the
folder that holds the package (CC-32). runpy and the package's own __init__
are imported before this file runs and are not covered: run_cadconvert.py,
which never puts the working folder on sys.path, is the safe way to start.
"""
import os
import sys

_ROOT = os.path.normcase(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CWD = os.path.normcase(os.path.abspath(os.getcwd()))
sys.path[:] = [p for p in sys.path
               if os.path.normcase(os.path.abspath(p or os.curdir)) in (_ROOT,)
               or os.path.normcase(os.path.abspath(p or os.curdir)) != _CWD]

from .cli import main  # noqa: E402 - sys.path must be cleaned first

sys.exit(main())
