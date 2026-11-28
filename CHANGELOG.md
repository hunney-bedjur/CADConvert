# Changelog

Defect IDs (CC-n) refer to the project's defect register. CC-5 to CC-18 come
from the security and release audit of v0.3.1 (audit A1, 2026-11-20);
CC-32 to CC-45 and P-14 from review A3 of v1.2.0 (2026-11-25); CC-46 to
CC-51 and P-15 from review A4 of v1.2.1 (2026-11-28).

## v1.2.2 (2026-11-28)

Fixes from review A4 (CC-46 to CC-51, P-15). A PATCH: each change stops
incorrect behaviour and adds no capability. Three behaviours change as a
result and are stated here: a second batch into a destination that another
batch is writing to is refused (CC-46); the first batch into a destination
without a record no longer records files that no earlier report lists
(CC-47); a batch stopped with Ctrl+C exits 130 instead of 0 (CC-48). Tested
without SOLIDWORKS or Windows; E-13 to E-15 (`tests/windows/EXPERIMENTS.md`)
have not been run. The hash locks still have to be generated on Windows
(P-14).

Destination and outputs:

- **CC-46** Everything that writes to a destination rested on the batch
  mutex, which one Windows user on one computer shares and nothing else.
  Two computers (or two signed-in users) converting into one network folder
  each removed the other's live staging folder as a crash leftover, each
  rewrote the record without the other's entries, and under *Replace* one
  overwrote the other's output of the same name. A batch now holds
  `<destination>/.cadconvert.lock` open exclusively for its whole run
  (`coord.DestinationLock`): CreateFileW with share mode 0 and
  delete-on-close on Windows, which a network share enforces and which the
  system releases when the process ends; flock(2) elsewhere. A second batch
  is refused before SOLIDWORKS starts, with *Another CAD Convert batch is
  writing to this destination folder*. A destination that cannot be created
  or written now stops the batch before SOLIDWORKS starts, instead of
  failing every row. Batches whose destinations are nested are not kept
  apart (README, Known limits).
- **CC-47** On a destination with no record, the first batch recorded every
  file that had a planned output name as that source's output, with no sign
  that CAD Convert had made it: a supplier's `bracket.step` beside
  `bracket.sldprt` became "converted", the window's note saying it was not
  in the record disappeared, and with destination = source the file dropped
  out of every later scan. A file is now adopted only when a
  `CADConvert_report_*.csv` in the destination lists it as that source's
  output, for the same target format, with status `done`; the same rule
  covers per-sheet files found by name. The window's preview applies it too,
  in memory, so preview and run agree. Records written by v1.2.0 or v1.2.1
  are left as they are.
- **CC-49** *Replace* moved a folder whose name was an output's name
  (`bracket.step\`) into the hidden staging folder, reported the file as
  converted, and kept the staging folder for good. A folder is never moved:
  the row fails with *The destination has a folder named bracket.step*,
  before SOLIDWORKS opens the file, and a commit refuses one the same way.

Command line:

- **CC-48** A batch stopped with Ctrl+C left files unconverted and exited 0,
  the status for "everything converted". It now exits 130 (128 + SIGINT, the
  status the window's console already used), and `--help` lists every exit
  status.

Security:

- **CC-51** When neither Edge nor Chrome was found in its install folders,
  the window looked for them with `shutil.which()`, which on Windows searches
  the current folder before `PATH`; from source, that is the folder the
  command was typed in. On Windows the lookup is gone; `webbrowser.open()`
  opens the window when no browser is found.

Code and documentation:

- **CC-50** The report's time stamp format was written out again in
  `engine.py` beside `fsutil.STAMP_FORMAT`; the report now uses
  `fsutil.stamp()`, and its name parts are named constants.
- **P-15** README named the v1.2.0 installer and a verification status from
  before v1.2.1. Both updated, and `tests/test_a4_regressions.py` checks that
  every installer name in README carries the current version.
- `coord.py` says what the batch mutex covers (one user on one computer).
- 17 new tests in `tests/test_a4_regressions.py`; two existing tests follow
  the moved code (report stamp; unwritable destination now stops the batch),
  and the legacy-adoption test now carries a v1.1.0 report.

## v1.2.1 (2026-11-26)

Fixes from review A3 (CC-32 to CC-45, P-14). A PATCH: each change stops
incorrect behaviour and adds no capability. Two behaviours change as a
result and are stated here: a moved source keeps its record (CC-37), and an
invalid command-line value now stops the run (CC-36). Tested without
SOLIDWORKS or Windows; E-9 to E-12 (`tests/windows/EXPERIMENTS.md`) have not
been run. The hash locks still have to be generated on Windows (P-14).

Security:

- **CC-32** From source, a `.py` file in the folder the command was typed in
  (`json.py` in a supplier's folder) was imported in place of the standard
  library: `python -m` puts the working folder first on `sys.path`, and
  since CC-29 the launcher runs there. `run_cadconvert.bat` now starts the new
  `run_cadconvert.py` by full path, whose own folder is `sys.path[0]`, and
  runs its Python checks and pip only between `pushd` and `popd` of its own
  folder. `PYTHONPATH` is no longer set. `cadconvert/__main__.py` removes the
  working folder from `sys.path` before importing anything else, for anyone
  still typing `python -m cadconvert`; README and SECURITY say why
  `run_cadconvert.py` is the way to start.

Destination record and outputs:

- **CC-33** Per-sheet names are not unique across drawings: `Frame` with
  sheet `Weld-Detail` and `Frame-Weld` with sheet `Detail` both made
  `Frame-Weld-Detail.dxf`, and *Replace* overwrote one drawing's sheet with
  the other's under a clean report. Before the commit, a staged file whose
  name the record holds for another source is renamed to the first free
  `name (n)`, and the row says so. *Replace* never covers a file recorded for
  a different source. Names are stable across runs.
- **CC-34** Ctrl+C in the window's console ended a running batch mid-file
  (daemon worker), leaving committed outputs unrecorded, the staging folder
  behind and SOLIDWORKS open. The server now waits for the current file, then
  exits; a second Ctrl+C quits at once. Closing the console, signing out or
  shutting down gets the same, within the 4 s Windows allows
  (`CONSOLE_CLOSE_WAIT_S`; not run on Windows, E-9). Each committed job is
  appended and flushed to `.cadconvert-manifest.json.pending` at once; the
  full record is still rewritten at most every 2 s and at the end. A load
  replays the pending changes and ignores a last line cut short by a killed
  process.
- **CC-35** One-file-per-sheet outputs the record did not hold (record set
  aside as unreadable, lost, or written before v1.2.0) were invisible to
  *Skip* and to adoption: every drawing was converted and then failed on
  every later run. Files named `<drawing>-*.dxf` (or `.dwg`) in the target
  folder that no record holds are now given to the drawing with the longest
  matching name; *Skip* skips with the not-in-record note, without opening
  SOLIDWORKS, and a destination without a record adopts them. The window's
  note after a set-aside record says how many files were recorded again,
  instead of always claiming they were.
- **CC-37** The record keyed sources by absolute path only: the same folder
  as `Z:\` and `\\server\share`, through a junction, or after a rename was a
  new set of sources, and *Skip* converted everything again as `name (2)`.
  An entry is now taken over by the same file under another path (same file
  index, size and modification time; a file system that reports no file
  index proves nothing), or by a moved file (old path gone, same name, size
  and time, one candidate only). Entries whose source and recorded files are
  all gone are retired at the start of a full batch, so their names are free.
  `test_source_moved_gets_a_new_entry_and_the_old_is_kept` pinned the old
  behaviour and is replaced by `test_moved_source_keeps_its_record`.
- **CC-41** The CSV report and a set-aside record were named to the second;
  a second batch in the same second replaced the first one's report, and a
  second set-aside replaced the first `.bad-` file. Reports are created
  exclusively, with `-2`, `-3` added; set-aside names likewise (`fsutil.py`).
- **CC-42** `commit()` checked that a name was free, then moved with
  `os.replace`, which overwrites: a file another program saved in between was
  replaced under *Skip* or *Keep both*. The move is now no-clobber
  (`os.rename` on Windows, a hard link on POSIX, with a checked rename where
  the file system has no hard links), and a clash rolls the job back.
- **CC-45** The staging folder is hidden in Explorer (`FILE_ATTRIBUTE_HIDDEN`);
  until now the README called it hidden and nothing hid it (E-10).

SOLIDWORKS preferences:

- **CC-39** A failure to write `restore.json` was logged, and the preference
  was changed anyway, so a crash could leave it changed with nothing to
  restore it. The batch now stops before any change, with its own message
  in the window and on every row (`JournalError`).
- **CC-40** A journal written by another SOLIDWORKS release was deleted
  unapplied. `restore.json` now holds one section per major revision; a
  session applies and removes only its own, and the others wait for their
  release. An unreadable journal is set aside, never deleted. The v1.1.x to
  v1.2.0 layout is still read.

Command line:

- **CC-36** A value settings validation refused (`--from stepp`, `--to x_tt`,
  `--prog-id WScript.Shell`, `--restart-every -5`) was replaced by the default
  and the run went ahead with exit status 0; with `--save-defaults` the reset
  value was saved. It now stops the run with exit status 2, a message naming
  the option, and nothing saved. The unreachable `KeyError` handler around
  `Engine` is removed.

Window and log:

- **CC-38** *Convert* walked the source folder while holding the state lock,
  so polls waited for the walk (2.95 s in the A3 PoC with 20 ms per listing),
  and every poll called `stat()` on every row's target (3,000 per poll). The
  CHANGELOG for v0.3.2 said both were fixed (CC-15). Planning now runs
  outside the lock (a settings change during it aborts the start with *Press
  Convert again*), and each job's `target_exists` is set once per scan and
  per run.
- **CC-43** `cadconvert.log` grew by about 350 bytes per converted file,
  forever. It is now rotated at 5 MB with three old logs kept
  (`LOG_MAX_BYTES`, `LOG_BACKUPS`). DEBUG stays in the file, because the
  crash advice asks for the failing COM call.

Code standard and build:

- **CC-44** No call site compares format keys any more: `OutputFormat` has
  `uses_step_ap`, `sheet_option` and `all_sheets`, and
  `formats.FALLBACK_TARGETS` names the window's fallback targets. One
  `DEFAULT_PROG_ID` and named default formats in `config.py`. No `C:\Windows`
  fallback: without `SystemRoot` the folder dialog fails with a message.
  `manifest_key` moved below the imports; CI lints with `E402` too.
  `settings.example.json` lists every `settings.json` key with its default,
  and a test keeps it equal to `Settings`.
- **P-14** v1.2.0 shipped without `requirements-dev.lock` and
  `packaging/requirements-build.lock`, so CI could never pass its tool step.
  `tests/check_locks.py` now runs first in CI and fails with the remedy. The
  locks themselves need Windows and the network (`packaging\lock.ps1`); they
  are still not in this release.

Tests: 201 (3 skipped on Linux: two Win32 mutex tests and the hidden
attribute). New: `tests/test_a3_regressions.py` (32), two packaging tests,
one hardening test. Changed to the new behaviour: the moved-source test, the
CC-29 launcher test, the browse-command path test, and three commit tests
whose fault injection now covers the no-clobber move.

## v1.2.0 (2026-11-24)

The second part of remediation plan D1: the destination manifest (M2) and the
per-sheet DXF/DWG export. A MINOR: a new file in the user's destination folder
and a changed DXF/DWG export path change how the tool is used. Tested without
SOLIDWORKS; E-1 and E-6 (`tests/windows/EXPERIMENTS.md`) have not been run.

- **CC-21** The destination keeps `.cadconvert-manifest.json`, recording for
  each source and target format the output name it was given and the files
  it produced. A recorded source keeps its name for good; a new source takes
  the first name no recorded source holds and, for a numbered name, no file
  has. Adding `0-new/bracket.sldprt` beside two recorded brackets now gives
  `bracket (3).step` instead of renaming the others' outputs. A destination
  without a record keeps the names it has: the first batch records them.
  *Keep both* avoids names other sources hold. The interim notice from
  v1.1.1 is removed.
- **CC-22** One file per sheet is exported sheet by sheet: each sheet is
  activated and saved as `<drawing>-<sheet>.dxf` (Q-5, CAD Convert's own
  names) into the staging folder, and all sheets are committed together, so a
  failure leaves every previous sheet as it was. The sheet that was active is
  activated again afterwards. *Skip* checks every recorded sheet; files for
  sheets removed from a drawing stay on disk and are listed in the row and
  the report as no longer produced. The session no longer guesses outputs
  from the folder (`_sheet_files`, `_outputs` removed); the engine takes them
  from the staging folder.
- **CC-23** With the destination equal to the source, files recorded as
  outputs are left out of the scan.
- *Skip* follows the record: all recorded outputs present, skipped; one
  missing, converted again under the recorded names; a file of the planned
  name that the record does not know, skipped with a note; a source changed
  since it was converted, skipped with a note (Q-6). The window shows the
  same before a run.
- A record that cannot be read, has another version, or names a path outside
  the destination is set aside as `.cadconvert-manifest.json.bad-<time>` when
  the next batch starts, a new one is begun, and the window says so. It is
  never deleted.

## v1.1.1 (2026-11-24)

Fixes from review A2 (CC-20 to CC-31, P-12, P-13), following remediation plan
D1. A PATCH: each change stops incorrect behaviour and adds no capability.
Tested without SOLIDWORKS; the Windows and SOLIDWORKS checks E-2 to E-5 and
E-8 are in `tests/windows/EXPERIMENTS.md` and have not been run.

Output files:

- **CC-20** SOLIDWORKS now saves into a private staging folder beside the
  output (`.~cc-<pid>`, same volume), under the real output name. The file is
  moved to its final name only after the save succeeded; a failure, a crash
  or Ctrl+C leaves the destination as it was. With *Replace* the old file is
  parked and put back if the move fails, for every file of the job together.
  Companion files a translator writes are committed with the output. A
  destination that cannot be written fails the file before SOLIDWORKS saves.
  Leftover staging folders from a crashed run are removed at the next run,
  in the folders that run writes to. The retry clean-up that guessed by file
  time is removed.
- **CC-22** (interim) DXF/DWG with one file per sheet is still written in
  place, because SOLIDWORKS names those files itself. The window, Settings
  and the README now say so. The per-sheet export arrives in v1.2.0.
- **CC-23** One folder walk serves both the summary and the plan, so their
  counts agree and a network folder is read once. The destination is left
  out of the scan only when it is strictly inside the source; with the
  destination equal to the source, top-level files are no longer dropped.
- **CC-21** (interim) With *Keep folder tree* off, the window says when files
  share names, because their numbers follow name order. v1.2.0 records the
  assignment.

Running a batch:

- **CC-24** One table in the server decides which requests are refused during
  a batch (`409`, *Not while a batch is running.*). The folder dialog checks
  again when it closes. The running batch works on its own copy of the
  settings.
- **CC-25** A batch mutex (`HunneyBedjursCADConvert.Batch`) is held by every
  process that changes SOLIDWORKS preferences: the window's batch, the
  command line and `--diagnose`. A second one is refused. Preferences are
  restored from `restore.json` only by the holder, so a second session can no
  longer reset a running batch's STEP AP. The installer waits for both
  mutexes. Starting the window a second time opens the running instance's
  window (`instance.json` in the settings folder while it runs).
- **CC-26** Every preference change is read back from SOLIDWORKS. If one is not
  taken, nothing is converted and the window names the preference. A restore
  that does not take keeps `restore.json` and is reported; it is tried again
  next time. The window and the log show the values in effect.
- **CC-30** A scan that was still reading the folder when a batch started is
  discarded when it finishes.

Start-up and the window:

- **CC-27** Format keys in `settings.json` are checked and stored in canonical
  form; an unknown key falls back to the default and the window names it,
  instead of the window failing to start. A scan error can no longer leave
  the window reading forever. `GET` errors answer `500` with a reason. A
  failure before the window exists is logged and shown in a message box.
- **CC-28** The server exits when the window has gone, and only then: after the
  page's goodbye (`pagehide`) and 10 s without a reload, or after 30 min with
  no request at all. A minimized window is no longer taken for a closed one.
  After three failed polls the window says *CAD Convert is not answering*. A
  window that becomes visible asks for the state at once.
- **CC-29** Folders are stored as full paths. `--src` and `--dst` are resolved
  against the folder the command was typed in, and `run_cadconvert.bat` no
  longer changes into its own folder. A relative folder saved by v1.1.0 loads
  as unset, with a notice. Paths are made absolute with `abspath`, not
  `resolve()`, which turned a mapped drive into its UNC path (C2).

Code and gates:

- **CC-31** Timeouts, intervals and the release range live in
  `cadconvert/limits.py`; `formats.STEP_APS` is the only list of STEP
  protocols, and the window draws the AP buttons from it.
  `tests/check_literals.py` fails on any unnamed numeric literal.
- **P-12** The UI check is rewritten against the spec: any `border-left` over
  1 px fails, crimson is allowed only where spec §10 lists it, and middle dots
  and arrows are searched in the Python sources too. The §2.1 token block is
  committed in `tests/spec/`, and CI fails without it. Mutation tests prove
  the checker catches each violation. The format menu's selection mark is now
  a `::before` bar (spec amendment pending, Q-3); the crimson outline on an
  open menu button is removed; the command-line summary uses commas; closing
  a document is shown as *Saving*.
- **P-13** The build installs only from `packaging/requirements-build.lock`
  (hashes, wheels only), made by `packaging/lock.ps1`. CI pins every action to
  a commit SHA, installs its tools from `requirements-dev.lock`, runs
  `pip-audit`, pins Inno Setup 6.7.2, builds twice and compares the two
  `dist/BUILDINFO.txt` files. Dependabot keeps the pins current.
- Python 3.10 or later (Q-4). 3.9 left upstream support in October 2025.

## v1.1.0 (2026-11-23)

- **CC-19** Converting to STEP with AP242 selected crashed the export.
  SOLIDWORKS Save As writes STEP AP203 or AP214; AP242 is written only by the
  MBD command Publish STEP 242, which CAD Convert does not use. AP242 is
  removed from Settings and from `--step-ap`. A `settings.json` that still
  holds 242 loads as AP214, and the session refuses to pass any other value
  to SOLIDWORKS. Importing AP242 files is unaffected.
- Confirmed on a real SOLIDWORKS installation with the v1.0.0 installer:
  files convert. CC-3 (SOLIDWORKS stopping on every file in v0.2.0) is closed.

## v1.0.0 (2026-11-21)

First installable release. Conversion behaviour is unchanged from v0.3.2.
Not yet run against SOLIDWORKS at the time of release; see v1.1.0.

- Windows installer: PyInstaller onedir build with two executables,
  `HunneyBedjursCADConvert.exe` (the window, no console) and
  `cadconvert-cli.exe` (command line and `--diagnose`), packaged by Inno Setup
  as `CADConvert_v1.0.0_Setup.exe`. Per-user install by default, 64-bit only,
  Start menu entries for the window and the command line, optional desktop
  icon, licence shown during setup, warning when SOLIDWORKS is not registered.
  Upgrades replace the bundle wholesale. Settings in `%APPDATA%` are kept on
  uninstall.
- Installer identity, fixed from this release: AppId
  `{D2D34659-9AFB-4886-AA9A-CE0FC1EC88C0}`, settings folder
  `%APPDATA%\HunneyBedjursCADConvert\`.
- `packaging/build.ps1` (with `build.bat`): build environment, tests,
  PyInstaller, a missing-module check on the PyInstaller warnings, a version
  and self-test check of the frozen executable, then Inno Setup.
- Bundled files resolve through `cadconvert/paths.py` (`sys._MEIPASS` in an
  installed build). The windowed executable starts with null output streams.
- The window holds a named mutex, so setup and uninstall ask for it to be
  closed first.
- Program and installer icon `packaging/cadconvert.ico` (16–256 px, from the
  logo; under the licence's logo exclusion).
- `cadconvert --self-test` (hidden) checks an installed build's data files and
  modules.
- New test suite `tests/test_packaging.py`.

## v0.3.2 (2026-11-21)

Security and data safety:

- **CC-5** The folder dialog's PowerShell script is now a constant. The start
  folder and title reach it through environment variables, so a folder name
  containing a typographic apostrophe (`’`) can no longer end a string literal
  and run as script.
- **CC-6** With SOLIDWORKS already open (attached mode), a document the user
  already had open is left open after its file is converted, and new unsaved
  documents are no longer closed. Closing those is limited to an instance
  CAD Convert started itself.
- **CC-7** *Replace* writes the new output beside the old one and swaps it in
  only after SOLIDWORKS reports success. A failed conversion leaves the
  previous output untouched.
- **CC-8** Retry is enforced on the server: only a failed row, by a valid
  index. A leftover file is deleted only if the failed attempt wrote it.
- **CC-9** The page can no longer ask the server to open an arbitrary path.
  It names a row, the report, the log or the settings file, and the server
  resolves the path itself, refusing anything outside the destination folder.
- **CC-10** Only `SldWorks.Application` ProgIDs are accepted from settings.
- **CC-11** Original SOLIDWORKS preferences are written to `restore.json`
  before the first change and restored on the next start if SOLIDWORKS or
  CAD Convert stopped before restoring them.
- **CC-12** Separate-sheet DXF/DWG outputs are identified by comparing the
  folder before and after the save, not by file times, so the previous
  drawing's sheets are no longer credited to the next, and a network share's
  clock cannot cause a false failure.
- **CC-13** The server rejects requests whose `Host` is not its own address,
  and sends `Content-Security-Policy`, `X-Frame-Options`,
  `X-Content-Type-Options` and `Referrer-Policy`.
- **CC-14** Request bodies over 64 KB or with a negative length are refused.
- **CC-15** Folder scans run outside the state lock, so the window keeps
  updating while a large or network folder is read. Output existence is
  checked once per scan instead of on every poll.
- **CC-16** PowerShell and Explorer are started by full path.
- **CC-17** The command line says when it uses a source or destination folder
  from saved settings. `--diagnose` honours `--from` and reports an unknown
  `--to` without a traceback.
- **CC-18** The token is compared in constant time and removed from the
  address bar after the page loads.

UI, re-audited against hunney_bedjur Desktop UI Design System v3.1:

- Work tags name the phase, *Opening* or *Saving*, from the live SOLIDWORKS
  call (spec §6).
- Errors from an action appear as a diagnostic block that stays until
  dismissed, in place of a toast that disappeared after 6 s (spec §1, §7).
- New list state while a folder is being read (spec V6).
- F6 and Shift+F6 move between the band, the setup panel and the file list
  (spec §8).
- Each failure during a run is announced to screen readers (spec §8).
- A batch that finishes while the window is in the background marks the
  window title until the window is focused (spec §9).
- Control, row and tag heights are minimums, so larger Windows text sizes
  grow them instead of clipping (spec §8). Column-heading row uses the
  control height token.
- Kept by decision: the full-figure logo at 40 px in the band (spec §4.1
  specifies the head only at 36 px; changed at the owner's request in v0.3.1).

Release:

- MIT licence, with the hunney_bedjur logo excluded (`LICENSE`).
- Trademark and non-affiliation notice (`TRADEMARKS.md`), security policy
  (`SECURITY.md`), `.gitignore`, `.gitattributes`, CI on Windows.
- `requirements.txt` pins pywin32 312 with a Windows marker; the launcher
  installs from it. Development tools in `requirements-dev.txt`.
- Test fixtures use invented names only. Removed two unused copies of the
  full logo.

## v0.3.1 (2026-11-20)

- **CC-4** The band logo looked cropped. Replaced by the full figure on a
  transparent 40 px square.

## v0.3.0 (2026-11-20)

- Window rebuilt to the hunney_bedjur Desktop UI Design System v3.1: crown
  band with claw mark and crimson rule, status chip, setup on the left and the
  batch on the right, run panel in place of the primary button during a run,
  five status families, row messages under the row, diagnostic blocks, Show
  filter with counts, settings rail.

## v0.2.1 (2026-11-19)

- **CC-3** SOLIDWORKS 2026 stopped responding on every file. Fast mode off and
  the SOLIDWORKS window shown by default; startup waits for SOLIDWORKS to
  finish loading; every API call is traced; two crashes in a row stop the
  batch; `--diagnose FILE`.

## v0.2.0 (2026-11-19)

- Desktop window (local server and an Edge app window). Format detection with
  automatic switch of the source format.

## v0.1.1 (2026-11-19)

- **CC-1** Double-clicking the launcher closed the window at once.

## v0.1.0 (2026-11-19)

- Conversion engine and command line.
