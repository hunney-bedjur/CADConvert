# Security policy

CAD Convert runs on one Windows machine. Its window talks to a server bound to
`127.0.0.1` on a random port; every API call needs a per-launch token, and the
server rejects requests whose `Host` header is not its own address.

## Reporting a vulnerability

Report it privately through **GitHub: Security, then Report a vulnerability**
on this repository. Please do not open a public issue for a security problem.

Include the version (`python run_cadconvert.py --version`, or `cadconvert-cli --version`), what an attacker needs
(local access, a crafted file or folder name, a web page the user visits), and
steps to reproduce. Reports are acknowledged within 14 days.

## Supported versions

Only the latest release receives fixes.

## Scope

In scope: the local server and its API, file handling in the source and
destination folders, the folder dialog and other subprocesses, and the
handling of SOLIDWORKS documents and preferences. Out of scope: SOLIDWORKS
itself and its translators.

## Known limits

- While the window runs, `%APPDATA%\HunneyBedjursCADConvert\instance.json`
  holds the server's port and token, so a second launch can reopen the
  window. The folder belongs to the signed-in user, and the file is deleted
  at exit. If the process is killed, the file stays until the next launch
  replaces it; the token in it no longer opens anything once the server is
  gone. A second launch checks that the server accepts the token before it
  puts it in a window address.
- The destination record `.cadconvert-manifest.json` decides which files a
  source may replace. Every path in it must be relative and stay inside the
  destination; a record that names any other path is set aside unused, so a
  hand-edited record cannot point *Replace* at a file elsewhere.
  The same check covers `.cadconvert-manifest.json.pending`.
- From source, start CAD Convert with `run_cadconvert.bat` or
  `python run_cadconvert.py`. Started as `python -m cadconvert`, Python puts
  the current folder first on its import path before CAD Convert runs;
  `cadconvert/__main__.py` removes it at once, but a planted `cadconvert`
  package in that folder would still be imported first. Never run `-m` from a
  folder of files you did not make.
- A batch holds `.cadconvert.lock` in its destination folder open
  exclusively, so a second batch from this or another computer cannot write
  there at the same time. Anyone who can write to that folder can hold the
  file open and so stop CAD Convert batches into it. This denies service and
  grants no access; it is out of scope.
- CAD Convert uses two named mutexes, `HunneyBedjursCADConvert` and
  `HunneyBedjursCADConvert.Batch`. Code already running as the same user can
  create them first and so stop CAD Convert from starting a window or a
  batch. This denies service and grants no access; it is out of scope.
