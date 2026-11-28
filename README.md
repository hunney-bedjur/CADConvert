# hunney_bedjur's CAD CONVERT — v1.2.2

Batch CAD file conversion driven by SOLIDWORKS. Point it at a folder, choose a
source and a target format, and it opens every matching file in SOLIDWORKS,
saves it in the target format and writes a CSV report of what happened.

> **Verification status.** The v1.0.0 installer was built and has converted
> files on a real SOLIDWORKS installation. v1.1.1 to v1.2.2 fix the defects
> found in three reviews and pass their tests without SOLIDWORKS. The checks
> that need SOLIDWORKS or Windows (`tests/windows/EXPERIMENTS.md`, E-1 to
> E-15) have not been run yet, so v1.2.2 is unproven on a real installation.
> The per-sheet DXF/DWG export (v1.2.0) is unproven until E-6. Most of the
> format pairs listed below have not each been tried on real files; try a new
> pair on a small folder of copies first.

## Install

**From the installer:** run `CADConvert_v1.2.2_Setup.exe`, from this
repository's Releases page when one is published, or built yourself (see
[Building the installer](#building-the-installer)). It installs for the
current user without administrator rights, adds *CAD Convert* to the Start
menu, and warns if SOLIDWORKS is not installed. Needs 64-bit Windows 10 or 11
with SOLIDWORKS installed and licensed; Python is bundled.

**From source:** Windows with SOLIDWORKS, Python 3.10 or later (64-bit), and
pywin32 (`pip install -r requirements.txt`; the launcher offers to install it).
Clone or download this repository, then double-click `run_cadconvert.bat`.

## Use

Start **CAD Convert** from the Start menu (or `run_cadconvert.bat` from
source). The window opens in an Edge app window (Chrome, or the default
browser, if Edge is absent). From source, keep the console open; it closes
with the window.

1. **Source folder**: type or paste a path and press Enter, or use Browse.
   The line under it says what was found. If the folder holds no files of the
   chosen format, CAD Convert switches to the format it does hold and says so.
2. **Include subfolders** and **Keep folder tree**: scan subfolders, and
   recreate them under the destination.
3. **Convert from** lists the formats in the folder first, with counts.
   **Convert to** greys out targets the source cannot produce, with the reason.
4. **Save to**, and **If the output already exists**: Skip, Replace or Keep
   both. SOLIDWORKS saves into a staging folder (`.~cc-<number>`, hidden
   in Explorer) beside the output, and the file is moved to its name only after the save
   succeeded. A failed or interrupted conversion leaves the destination as it
   was: no partial file, and with Replace the old file kept. A drawing's
   sheets are saved together: if one fails, none is written.

   The destination keeps a record of which source made which files
   (`.cadconvert-manifest.json`). *Skip* skips a file when every output
   recorded for it is still there, every sheet of a drawing included; if one
   is missing, the file is converted again under the same names. A file of
   the planned name that the record does not know is skipped with a note,
   and so is a source changed since its conversion; choose *Replace* to
   convert either. Each source keeps its output name, so adding a file never
   renumbers the others. The record follows the file, not its path: the same
   folder opened as `Z:\` or as `\\server\share`, or moved or renamed,
   keeps its names, and Skip skips it. No output ever lands on a file the
   record holds for another source, even with Replace; it gets `(2)` instead.
5. **Convert *n* files** (Alt+C or Ctrl+Enter). During a run the button
   becomes a run panel with position, elapsed time, an estimate and
   **Stop after this file**.
6. Each row shows its status. A failure writes its reason under the row and
   offers **Retry**. **Show** filters to Issues or Converted.

Keyboard: Ctrl+, opens Settings; F6 moves between the band, the setup panel and
the file list; arrow keys move through the list; Esc closes menus and dialogs.

Settings (gear or Ctrl+,): SOLIDWORKS release, window shown or hidden, fast
mode, restart interval, mesh import body type, 3D Interconnect, STEP AP203 or AP214,
DXF/DWG sheets, CSV report, and where the settings and log files are.

While a batch runs, the settings, the folders and Convert are locked; the
window and the server both refuse a change. If SOLIDWORKS does not accept a
preference CAD Convert sets (STEP AP, for example), nothing is converted and
the window says which one. The summary line shows the value SOLIDWORKS
reports after the run, not only the one requested.

Only one batch runs at a time across the window and the command line. A
second one is refused with *Another CAD Convert batch is running*. Starting
CAD Convert a second time opens the window of the one already running, which
also brings back a batch whose window was closed. If the window loses its
server, it says *CAD Convert is not answering* instead of showing stale rows.

### Command line

Installed: Start menu, *CAD Convert command line*, or `cadconvert-cli.exe` in
the install folder. From source: `run_cadconvert.bat` or `python run_cadconvert.py`.
Do not start it as `python -m cadconvert` from a folder of other people's
files: `-m` lets Python import a module from the current folder.

```bat
cadconvert-cli --src "D:\Vendor\STEP" --dst "D:\Vendor\SW" --from step --to sldprt
```

 Options not given come from the
saved settings, which the window also writes; the console says when a folder
comes from there.

| Option | Effect |
|---|---|
| `--src`, `--dst` | Source folder to scan; destination folder for outputs |
| `--from`, `--to` | Format keys. `--list-formats` shows all; `--targets-for step` shows the valid targets for one source |
| `--no-subfolders` | Scan the source folder only (default: include subfolders) |
| `--flat` | Put every output in the destination root (default: mirror the source tree) |
| `--existing skip\|overwrite\|rename` | Existing output: skip it (default), replace it, or keep both as `name (1)` |
| `--step-ap 203\|214` | STEP application protocol (default 214). AP242 is not available: SOLIDWORKS writes it only through MBD's Publish STEP 242 |
| `--dxf-sheets separate\|one_file\|active` | Multi-sheet drawings to DXF/DWG (default separate) |
| `--mesh-as solid\|surface\|graphics` | STL/OBJ/OFF/PLY/3MF/VRML import body type (default solid) |
| `--interconnect` | Import third-party files through 3D Interconnect (default off) |
| `--hidden` | Run SOLIDWORKS without its window (default: shown) |
| `--fast` | Hide documents and suspend redraws while converting (default off) |
| `--diagnose FILE` | Convert one file with the window shown and every SOLIDWORKS call printed |
| `--prog-id SldWorks.Application.34` | Pick an installed release (33 = 2025, 34 = 2026) |
| `--restart-every N` | Restart SOLIDWORKS every N files to release memory (default 50; own instance only) |
| `--dry-run` | List source and output paths; opens nothing |
| `--save-defaults` | Store the given options for later runs |

Ctrl+C stops after the current file; a second Ctrl+C aborts. The same holds
for the window's console. Folders given on the command line are stored as
full paths, resolved against the folder the command was typed in. A value
that cannot be used (an unknown format key, a ProgID that is not
SOLIDWORKS's, a negative restart count) stops the run with exit status 2;
nothing is converted or saved.

| Exit status | Meaning |
|---|---|
| 0 | Every file converted or skipped, or nothing to do |
| 1 | A file failed, SOLIDWORKS could not be run, or another batch is writing to the destination |
| 2 | A value cannot be used (unknown format, impossible pair, missing folder) |
| 130 | Stopped with Ctrl+C before every file was done (until v1.2.1 this exited 0) |

### Files CAD Convert writes

| File | Where |
|---|---|
| Converted files | The destination folder |
| `CADConvert_report_<date-time>.csv` | The destination folder |
| `settings.json`, `cadconvert.log` | `%APPDATA%\HunneyBedjursCADConvert\`. Every key of `settings.json` is listed with its default in `settings.example.json`. The log is rotated at 5 MB, three old logs kept (`cadconvert.log.1` to `.3`) |
| `restore.json` | Same folder, only while a run has SOLIDWORKS preferences changed; removed when they are restored. It holds one section per SOLIDWORKS release, so a section left by one release waits for that release. If it cannot be written, no preference is changed and nothing is converted. An unreadable copy is renamed `restore.json.bad-<date-time>` |
| `.cadconvert-manifest.json` | The destination folder: which source produced which files. Each converted file is also appended at once to `.cadconvert-manifest.json.pending`, folded into the record later, so a killed process loses no record. A copy that cannot be read is renamed `.cadconvert-manifest.json.bad-<date-time>` (with `-2`, `-3` if that name is taken), never deleted |
| `instance.json` | Same folder, while the window runs: its local port and token, so a second launch can open the same window. Removed at exit |
| `window\` | Same folder: the Edge profile for the app window |
| `.~cc-<number>\` | Beside each output, for the length of one file's conversion; hidden in Explorer. A crashed run's leftovers are removed by the next run |
| `.cadconvert.lock` | The destination folder, hidden, for as long as a batch writes there. It stops a second batch, from this or another computer, writing to the same folder at the same time. Windows removes it when the batch ends, also if the process is killed |

Nothing is sent over the network. The window talks to a server on
`127.0.0.1` that accepts only requests carrying a per-launch token.

## Formats

**Source (`--from`)**

| Group | Keys |
|---|---|
| SOLIDWORKS | `sldprt` `sldasm` `slddrw` `prtdot` `asmdot` `drwdot` |
| Neutral 3D | `step` (.step .stp), `iges`, `parasolid` (.x_t .x_b .xmt_txt .xmt_bin), `acis` (.sat .sab .asat .asab), `vda`, `ifc`, `jt`, `rhino` (.3dm), `dxf3d` |
| Third-party native | `inventor` (.ipt .iam), `catia` (.CATPart .CATProduct), `creo` (.prt .asm), `nx` (.prt), `solidedge` (.par .psm .asm), `cadkey` (.ckd) |
| Mesh | `stl`, `obj`, `off`, `ply` (.ply .ply2), `3mf`, `vrml` (.wrl) |
| 2D | `dxf`, `dwg` (imported as drawings) |

**Target (`--to`)**

| Group | Keys | From |
|---|---|---|
| SOLIDWORKS | `sldprt`, `sldasm`, `slddrw` | part or assembly, assembly, drawing |
| Neutral 3D | `step` `stp` `iges` `x_t` `x_b` `sat` `ifc` `3dxml`, `vda` | part or assembly; part |
| Mesh and visual | `stl` `3mf` `wrl` `glb` `gltf` `cgr` `hcg` `hsf`, `eprt` `easm` `edrw` | part or assembly; per kind |
| Documents and 2D | `pdf`, `ai`, `dxf` `dwg` | all (drawings: every sheet); part or assembly; drawing |
| Raster | `jpg` `png` `tif` `psd` | all |

A pair that can never work (drawing to STEP) is refused before SOLIDWORKS
starts. A pair that works for some files (STEP to `.sldasm` needs the STEP to
hold an assembly) runs, and files that open as the wrong kind fail with that
reason. Translator availability depends on the SOLIDWORKS release and licence.

## How it runs SOLIDWORKS

- **Attached**: if SOLIDWORKS is already open, CAD Convert uses it. It closes
  only the documents it opened. A file you already have open is converted from
  the open document and left open; new unsaved documents are never closed.
  SOLIDWORKS is never restarted or exited.
- **Own instance**: otherwise CAD Convert starts SOLIDWORKS (window shown by
  default), restarts it every N files, and exits it at the end.
- Preferences changed for the run (STEP AP, DXF sheet option, mesh import
  type, 3D Interconnect) are restored at the end. Their original values are
  saved first, so they are restored at the next start if SOLIDWORKS or
  CAD Convert stopped before it could.
- Native files open with `OpenDoc6` (silent, read-only); others with
  `LoadFile4`. Saves use `ModelDocExtension.SaveAs`. Drawings to PDF include
  every sheet.
- Error and warning codes are read from the installed `swconst.tlb` and
  reported by name.
- One file failing never stops the batch. If SOLIDWORKS stops responding, the
  file is marked failed, SOLIDWORKS is restarted and the batch continues; two
  crashes in a row stop it.

## Known limits

- Exports the active configuration only.
- With `--dxf-sheets separate`, each sheet is saved as `<drawing>-<sheet>.dxf`
  (or `.dwg`), sheet by sheet; before v1.2.0 SOLIDWORKS chose the names.
  Characters Windows does not allow in a name become `_`. Sheets whose
  names collide get `(2)`, `(3)`, and so does a sheet file whose name
  another drawing's record holds (`Frame` sheet `Weld-Detail` and
  `Frame-Weld` sheet `Detail` both make `Frame-Weld-Detail.dxf`).
- A destination written before v1.2.0 has no record. The first batch records
  an existing file as a source's output only when an earlier
  `CADConvert_report_*.csv` in that folder lists it as that source's
  converted output. Any other file with a planned name (a supplier's own
  STEP file beside its part, say) stays unrecorded: *Skip* leaves it and says
  so, *Replace* overwrites it. From then on names are fixed.
- One batch at a time per destination folder, from any computer. Two batches
  whose destinations are nested (one folder inside the other) are not kept
  apart; give each batch its own destination.
- A moved source keeps its record when its old path is gone and its name,
  size and modification time are unchanged. A copy beside the original is a
  new source. Records whose source and files are all gone are removed at the
  start of a batch.
- While a drawing's sheets are being moved into place, a program watching
  the folder can briefly see some new and some old sheets; the end state is
  all new or all old.
- DXF/DWG import uses SOLIDWORKS's default sheet, scale and units.
- `.prt` and `.asm` are shared by several CAD systems; SOLIDWORKS detects the
  source from the file.
- No per-file timeout: a hung import blocks until SOLIDWORKS returns.
- In attached mode, components created by importing a neutral assembly stay
  open in your session; close them without saving, or close SOLIDWORKS before
  a run so CAD Convert starts its own instance.

## Development

```bat
pip install --require-hashes -r requirements-dev.lock
python tests/check_locks.py
python -m unittest discover -s tests -v
python tests/check_spec_v31.py tests/spec/ui-v3.1-tokens.txt --require-spec
python tests/check_literals.py
python tests/e2e_ui.py
```

The unit tests need only the standard library. Python 3.10 or later.

| Suite | Covers |
|---|---|
| `tests/test_manifest.py` (22) | The destination record: stable names, Skip rules, legacy adoption, a corrupt or unsafe record set aside, destination = source; the per-sheet export (CC-21, CC-22, CC-23) |
| `tests/test_engine.py` (26) | Format registry, scan, plan, name clashes, existing-file rules, cancel, restart cadence, report, settings, CLI |
| `tests/test_session.py` (13) | SOLIDWORKS call wiring against a scripted stand-in: ByRef VARIANTs, preference set and restore, PDF sheets, document clean-up, attached and own instance |
| `tests/test_ui.py` (5) | Format detection, automatic format switch, existing-file preview, pair rules |
| `tests/test_hardening.py` (26) | Regression tests for the v0.3.2 security fixes, scan state, phase names and the STEP AP limit |
| `tests/test_output_txn.py` (17) | Staging, commit and rollback, Ctrl+C, leftover sweep, paths passed to SOLIDWORKS (CC-20) |
| `tests/test_coordination.py` (13) | Batch mutex, journal recovery under it, second launch (CC-25). Two tests use real kernel objects and run on Windows only |
| `tests/test_a2_regressions.py` (31) | Regression tests for review A2: route guard, verified preferences, start-up, liveness, absolute folders, stale scans, single sources, spec-check mutations |
| `tests/test_a3_regressions.py` (32) | Regression tests for review A3: launcher import path, per-sheet name clashes, Ctrl+C and the pending record, unrecorded sheets, CLI values, moved sources, no file I/O under the state lock, the preference journal, same-second names, no-clobber moves, log rotation, code-standard checks, the hidden staging folder (CC-32 to CC-45). One test runs on Windows only |
| `tests/test_a4_regressions.py` (17) | Regression tests for review A4: destination lock across processes and computers, adoption only with report evidence, Ctrl+C exit status, a folder with an output's name, single stamp format, no current-folder browser lookup, README version (CC-46 to CC-51, P-15) |
| `tests/test_packaging.py` (16) | Version, AppId, mutex and executable names agree across the build files; logo files under the licence exclusion; hash-locked build, pinned actions, build provenance; frozen-build paths and the windowed entry point |
| `tests/check_spec_v31.py` | The window against the UI design system v3.1, rules V2 to V9 and the §2.1 tokens in `tests/spec/` |
| `tests/check_literals.py` | No unnamed numeric literal in `cadconvert/` |
| `tests/check_locks.py` | Both hash locks committed, every requirement hashed (P-14). Fails until `packaging\lock.ps1` has been run |
| `tests/e2e_ui.py` | The window end to end in headless Chrome with a demo session (needs playwright) |
| `tests/windows/EXPERIMENTS.md` | Checks that need SOLIDWORKS or Windows, E-1 to E-15 |

Try the window without SOLIDWORKS: `set CADCONVERT_DEMO=1`, then
`python run_cadconvert.py`. Each "conversion" writes a small text file at the
target path, so point it at scratch folders. A source name containing `fail`,
`crash` or `partial` fails in that way; `CADCONVERT_DEMO_REFUSE=1` makes the
STEP AP preference refused.

```
cadconvert/
  formats.py       source and target registry, pair rules, STEP_APS
  limits.py        every timeout, interval and release range, named
  scanner.py       the one folder walk, output path plan, clash naming
  output_txn.py    staging folder, commit with rollback, leftover sweep
  manifest.py      the destination record of which source made which files
  fsutil.py        time-stamped names that never replace an earlier file
  coord.py         app and batch mutexes, destination lock
  config.py        settings.json (atomic writes, defaults on bad values)
  sw_constants.py  enum values from swconst.tlb
  sw_session.py    SOLIDWORKS COM session: open, save, preferences, clean-up
  engine.py        batch runner, existing-file rules, CSV report
  cli.py           command line; no arguments opens the window
  ui/server.py     local server and JSON API over the engine
  ui/desktop.py    folder dialog, opening files, Edge app window
  ui/demo.py       stand-in session, only with CADCONVERT_DEMO=1
  ui/static/       the window (index.html) and the logo
  paths.py         bundled-file locations, source or installed
packaging/         PyInstaller spec, Inno Setup script, build scripts, icon
run_cadconvert.py  start from source (the working folder is not on sys.path)
settings.example.json  every settings.json key with its default
tests/             unit, regression, packaging and UI tests, pywin32 stand-ins
```

### Building the installer

On Windows, with 64-bit Python 3.10 or later (3.13 recommended) and
[Inno Setup](https://jrsoftware.org/isinfo.php) 6.3 or later:

```bat
powershell -ExecutionPolicy Bypass -File packaging\lock.ps1     (once, and after a dependency change)
packaging\build.bat
```

`lock.ps1` compiles `packaging\requirements-build.in` and `requirements-dev.in`
into `.lock` files with exact versions and SHA-256 hashes; commit them. The
build installs only from the lock, with `--require-hashes --only-binary :all:`.
It then runs the tests and checks, freezes the app into
`dist\HunneyBedjursCADConvert\`, checks the build for missing modules and runs
the frozen exe's self-test, compiles
`dist\installer\CADConvert_v<version>_Setup.exe`, and writes
`dist\BUILDINFO.txt` (commit, Python, lock hash, ISCC version, installer hash).
Options: `-Python "py -3.13"`, `-SkipTests`, `-SkipInstaller`.

| File | Role |
|---|---|
| `packaging/cadconvert.spec` | PyInstaller, onedir: `HunneyBedjursCADConvert.exe` (window) and `cadconvert-cli.exe` (console) in one bundle |
| `packaging/entry.py` | Entry point; gives the windowed exe null output streams |
| `packaging/installer.iss` | Inno Setup script. `AppId` is fixed for the life of the app |
| `packaging/make_version_info.py` | Windows version resource from `cadconvert.__version__` |
| `packaging/build.ps1`, `build.bat` | The build, end to end |
| `packaging/lock.ps1`, `requirements-build.in` | The hash-locked build inputs |
| `packaging/compare_buildinfo.py` | Compares two builds' recorded inputs (CI runs it on two builds of one commit) |

The version lives in `cadconvert/__init__.py` only; the build passes it to
PyInstaller and Inno Setup. The executables are not code-signed, so Windows
SmartScreen warns on first run; sign them with your own certificate if you
distribute the installer.

Changes are listed in `CHANGELOG.md`. Security reports: see `SECURITY.md`.

## Licence

MIT, see `LICENSE`. The hunney_bedjur logo is **not** covered by the MIT
licence; see the Exclusion section of `LICENSE` and `TRADEMARKS.md`.

SOLIDWORKS is a trademark of Dassault Systèmes SolidWorks Corporation.
CAD Convert is not affiliated with or endorsed by Dassault Systèmes or any
other CAD vendor named here.
