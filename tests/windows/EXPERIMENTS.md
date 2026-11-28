# Checks that need Windows or SOLIDWORKS

The unit tests run without SOLIDWORKS. The checks below settle what only a
real installation can show. Run them on **copies**, never on project data.
Record each result in the next technical report, under *Proven by
measurement* or *Not proven*. Identifiers follow the remediation plan
(E = experiment, G = release gate).

`sw_probe.py` in this folder scripts E-1, E-3 and E-7. It takes the batch
lock and restores every preference it changes.

| ID | Release | Question | Procedure | Expected | Gate |
|---|---|---|---|---|---|
| E-2 | v1.1.1 | Does a crash during a save leave a file? | Convert a large assembly to STEP. During the save, end `SLDWORKS.exe` in Task Manager. Then run the same batch again. | After the crash: no file of that name in the destination, at most one `.~cc-<number>` folder. After the second run: no `.~cc-*` folder, the file converted. | G-1 |
| E-3 | v1.1.1 | Does SOLIDWORKS refuse an invalid preference value? | `python tests\windows\sw_probe.py e3` | A line giving the return value and the value read back. Either result is acceptable; the read-back design holds both ways. Do not use AP242 (CC-19). | G-7 (record) |
| E-4 | v1.1.1 | Does staging work on a mapped drive, and with a target open elsewhere? | Batch from and to the mapped drive (`Z:`) with *Replace*. Then open one target in eDrawings and run again. | First run converts. Second run: that file fails with *could not be written … Is one open in another program?*, its old file unchanged; the others convert. The log shows `Z:\` paths, not `\\server\share`. | — |
| E-5 | v1.1.1 | Does the window stay honest when minimized? | Open the window, minimize it for 10 min, restore it. Then minimize for 2 h with Edge *Sleeping tabs* at its default, and restore. | After 10 min: a live window. After 2 h: a live window, or *CAD Convert is not answering*. Never a window that looks live but no longer updates. | G-9 |
| E-8 | v1.1.1 | Is a second batch refused? | Start a batch in the window. While it runs: `cadconvert-cli --diagnose <a copy>.SLDPRT --to step`. | *Another CAD Convert batch is running (window or command line).* STEP AP in SOLIDWORKS *Tools > Options* unchanged during the window's batch. | G-6 |
| — | v1.1.1 | Second launch | With the window open and a batch running, close the window. Start CAD Convert again from the Start menu. | A window opens on the running batch. | — |
| — | v1.1.1 | Installer waits for a command-line batch | Run a long CLI batch; start the v1.1.1 installer. | Setup asks to close CAD Convert. | — |
| E-1 | v1.2.0 | How does SOLIDWORKS name separate-sheet DXF files, and does it overwrite? | `python tests\windows\sw_probe.py e1 <three-sheet copy>.SLDDRW C:\scratch\e1` | The file names after each of the two saves, and whether the second save overwrote or added files. Settles C1 and Q-5. | — |
| E-6 | v1.2.0 | Does the per-sheet export match SOLIDWORKS's own? | Export one three-sheet drawing with v1.2.0 (*One file per sheet*) and by hand in SOLIDWORKS with *Export all sheets to separate files*. Compare entity counts per DXF (open each in a DXF viewer, or count `ENTITIES` records). | Same sheets, same entity counts. | G-3 |
| E-7 | v1.2.0 | Which formats write companion files? | `python tests\windows\sw_probe.py e7 <part copy>.SLDPRT C:\scratch\e7` | The files each target writes. Any format with more than one file is committed as a set (M1). | — |
| E-9 | v1.2.1 | Does closing the console during a batch keep the record? | From source, start the window, run a batch of ten parts, and close the console window with its X while a file converts. | The destination's record (`.cadconvert-manifest.json` plus `.pending`) lists every output on disk. At most one `.~cc-*` folder; the next batch removes it and restores any changed preference. CC-34 | — |
| E-10 | v1.2.1 | Is the staging folder hidden? | During a conversion, `attrib` the `.~cc-<number>` folder in the destination. | `H` is set. CC-45 | — |
| E-11 | v1.2.1 | Does the launcher ignore modules in the working folder? | Make a folder holding `json.py` with `open(r"C:\scratch\PWNED","w")`. `cd` into it and run `<source folder>\run_cadconvert.bat --src . --dst out --from step --to sldprt --dry-run`; then `python -m cadconvert --version` with `PYTHONPATH` set to the source folder. | No `C:\scratch\PWNED` after either. CC-32 | — |
| E-12 | v1.2.1 | Does a commit refuse a name taken during the move? | `python -m unittest tests.test_a3_regressions.NoClobberMove -v` on Windows (exercises `os.rename`, not the POSIX hard link). | Both tests pass. CC-42 | — |
| E-13 | v1.2.2 | Does the destination lock hold across computers? | Two PCs, one shared network folder as destination, a demo session on each (`set CADCONVERT_DEMO=1`). Start a batch of 20 files on PC 1; while it runs, press Convert on PC 2. | PC 2 shows *Another CAD Convert batch is writing to this destination folder*; PC 1 finishes every file, its `.~cc-*` folder is never removed early, and the record holds all 20. CC-46 | — |
| E-14 | v1.2.2 | Is the lock released when the process is killed? | Start a batch into a local folder, then end the CAD Convert process in Task Manager. Look for `.cadconvert.lock` (show hidden files) and start the batch again. | The lock file is gone (delete-on-close) and the second batch runs. Repeat on a network folder. CC-46 | — |
| E-15 | v1.2.2 | Do two Windows users on one PC block each other in one folder? | Two signed-in users (fast user switching), one shared destination, a demo batch in each at the same time. | The second is refused by the destination lock; the batch mutex alone would not have stopped it. CC-46, review A4 U-2 | — |

## Gates that run without SOLIDWORKS

| Gate | Check | Where |
|---|---|---|
| G-1 (part) | `test_failed_save_leaves_nothing_at_final_name`, `test_keyboard_interrupt_leaves_destination_unchanged`, `test_keep_both_failure_leaves_no_litter` | `tests/test_output_txn.py` |
| G-4 | Summary count equals planned count for every combination of subfolders on/off and destination inside, equal to, or outside the source | `tests/test_a2_regressions.py` |
| G-5 | `/api/browse` refused with 409 when a batch started during the dialog | `tests/test_a2_regressions.py` |
| G-6 (part) | Real kernel mutex: busy, then abandoned | `tests/test_coordination.py`, Windows CI job |
| G-8 | An unknown format key in `settings.json` starts with a notice | `tests/test_a2_regressions.py` |
| G-10 | Relative `--src` stored as a full path | `tests/test_a2_regressions.py` |
| G-11 | Spec check fails on injected violations, passes the real page | `tests/test_a2_regressions.py` |
| G-12 | Two CI builds of one commit record identical inputs | CI job `reproducible-inputs` |
