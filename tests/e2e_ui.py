"""End-to-end UI check (spec v3.1 window): real server, demo session, headless Chrome.

Not part of `unittest discover` (needs playwright and Chrome).
Run: python tests/e2e_ui.py [screenshot_dir]
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp())
OUT.mkdir(parents=True, exist_ok=True)
CHROME = os.environ.get("CHROME") or next(
    (w for w in map(shutil.which, ("google-chrome", "chromium", "chrome", "msedge")) if w), None)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def text(pg, sel):
    return pg.inner_text(sel)


def main():
    work = Path(tempfile.mkdtemp())
    # Neutral, invented names only: nothing from a real project may ship (P-4).
    src, dst, appdata = work / "Demo Assembly" / "rev2", work / "Demo Assembly" / "STEP", work / "appdata"
    for rel in ["Bracket.SLDPRT", "Plate.SLDPRT", "Hinge Pin_fail.SLDPRT",
                "sub/Arm.sldprt", "sub/Clip.sldprt",
                "sub/old/Arm v1.sldprt", "Demo Assembly.SLDASM", "Demo Assembly GA.SLDDRW", "notes.txt"]:
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x" * 4096)
    (appdata / "HunneyBedjursCADConvert").mkdir(parents=True)
    (appdata / "HunneyBedjursCADConvert" / "settings.json").write_text(json.dumps(
        {"source_dir": str(src), "dest_dir": str(dst), "source_format": "step",
         "target_format": "sldprt"}))

    port, token = free_port(), "testtoken"
    env = {**os.environ, "APPDATA": str(appdata), "CADCONVERT_DEMO": "1"}
    srv = subprocess.Popen([sys.executable, "-m", "cadconvert.ui.server", "--no-window",
                            "--port", str(port), "--token", token], cwd=ROOT, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(1.5)
    errors = []
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(executable_path=CHROME)
            pg = b.new_page(viewport={"width": 1280, "height": 800})
            pg.on("pageerror", lambda e: errors.append(str(e)))
            expected = []    # status codes a step provokes on purpose
            quiet = []       # set once the server is stopped on purpose (step 10)
            pg.on("console", lambda m: m.type == "error" and "403" not in m.text and not quiet
                  and not any(f"status of {c}" in m.text for c in expected) and errors.append(m.text))
            pg.goto(f"http://127.0.0.1:{port}/?t={token}")
            pg.wait_for_timeout(1200)

            # 1. ready: auto-switch to SOLIDWORKS Part -> STEP, notice block, one Crown button
            assert text(pg, "#fromv") == "SOLIDWORKS Part", text(pg, "#fromv")
            assert text(pg, "#tov") == "STEP"
            assert "Found 6 SOLIDWORKS Part files in 3 folders" in text(pg, "#srchelp"), text(pg, "#srchelp")
            assert "switched From" in text(pg, "#diags")
            pg.screenshot(path=str(OUT / "v3_1_ready.png"))
            assert text(pg, "#primary") == "Convert 6 files", repr(text(pg, "#primary"))
            assert pg.locator(".btn.primary:visible").count() == 1                      # V1
            assert pg.title() == "CAD Convert — rev2"
            assert pg.evaluate("location.search") == ""                  # token left the address (CC-18)
            pg.reload(); pg.wait_for_timeout(1200)
            assert text(pg, "#primary") == "Convert 6 files"              # still authorised after reload
            pg.screenshot(path=str(OUT / "v3_1_ready.png"))

            # 2. menus: folder formats first with counts; drawing-only targets disabled
            pg.click("#from")
            m = text(pg, "#frommenu")
            assert m.startswith("In this folder") and "6 files" in m, m[:120]
            pg.screenshot(path=str(OUT / "v3_2_from.png"))
            pg.keyboard.press("Escape")
            pg.click("#to")
            off = pg.locator("#tomenu .it[aria-disabled=true]").all_inner_texts()
            assert any("DXF" in t for t in off), off
            pg.screenshot(path=str(OUT / "v3_3_to.png"))
            pg.keyboard.press("Escape")

            # 3. subfolders off/on
            pg.click("#subs"); pg.wait_for_timeout(500)
            assert text(pg, "#primary") == "Convert 3 files", text(pg, "#primary")
            pg.click("#subs"); pg.wait_for_timeout(500)

            # 4. run: run panel replaces the Crown button (V1), crimson count
            pg.click("#primary")
            pg.wait_for_timeout(1900)
            assert pg.locator(".runpanel .pos").count() == 1
            assert " of 6" in text(pg, ".runpanel .pos")
            worktags = pg.locator("#rows .tag.f-work").all_inner_texts()
            assert worktags and set(worktags) <= {"Opening", "Saving"}, worktags          # spec §6 phase names
            assert pg.locator(".btn.primary:visible").count() == 0
            # CC-24: a settings change during the run is refused with 409, not applied
            expected.append(409)
            r = pg.evaluate("""fetch('/api/settings', {method: 'POST', headers: {'X-Token': '%s',
                'Content-Type': 'application/json'}, body: JSON.stringify({existing: 'overwrite'})})
                .then(r => r.status)""" % token)
            assert r == 409, r
            expected.remove(409)
            pg.screenshot(path=str(OUT / "v3_4_running.png"))
            for _ in range(40):
                pg.wait_for_timeout(500)
                if pg.locator(".runpanel").count() == 0:
                    break
            assert text(pg, "#nconv") == "5" and text(pg, "#nissues") == "1", (text(pg, "#nconv"), text(pg, "#nissues"))
            assert (dst / "sub" / "old" / "Arm v1.step").exists()
            assert "CADConvert_report_" in text(pg, "#report")
            assert "Could not open" in text(pg, "#rows")             # fault message on its own line
            # a converted row cannot be retried through the API (CC-8)
            expected.append(400)
            r = pg.evaluate("""fetch('/api/retry', {method: 'POST', headers: {'X-Token': '%s',
                'Content-Type': 'application/json'}, body: JSON.stringify({index: 0})}).then(r => r.status)""" % token)
            assert r == 400, r
            expected.remove(400)
            pg.click(".item[data-i='0']")
            pg.screenshot(path=str(OUT / "v3_5_done.png"))

            # 4b. an action error stays as a diagnostic block (spec §1), not a toast
            expected.append(400)
            pg.click("#rows [data-open]"); pg.wait_for_timeout(500)
            expected.remove(400)
            assert "The file could not be opened." in text(pg, "#diags"), text(pg, "#diags")
            assert pg.locator("#toast").count() == 0
            pg.click("#diags [data-dismiss=local]"); pg.wait_for_timeout(200)
            assert "could not be opened" not in text(pg, "#diags")

            # 4c. F6 cycles band, setup, list (spec §8)
            pg.click("#sum")
            pg.keyboard.press("F6"); assert pg.evaluate("document.activeElement.closest('.band') !== null")
            pg.keyboard.press("F6"); assert pg.evaluate("document.activeElement.closest('.setup') !== null")
            pg.keyboard.press("F6"); assert pg.evaluate("document.activeElement.closest('#list') !== null")

            # 5. issues filter + retry (demo fails it again)
            pg.click("#filter button[data-f=issues]")
            assert pg.locator("#rows .item").count() == 1
            pg.click("[data-retry]")
            pg.wait_for_timeout(2600)
            assert text(pg, "#nissues") == "1"
            pg.click("#filter button[data-f=all]")

            # 6. scan again: only the failed file is left
            assert text(pg, "#primary") == "Scan the folder again"
            pg.click("#primary"); pg.wait_for_timeout(800)
            assert text(pg, "#primary") == "Convert 1 file", text(pg, "#primary")
            assert "5 outputs already exist" in text(pg, "#dsthelp"), text(pg, "#dsthelp")
            pg.click("#existing button[data-v=overwrite]"); pg.wait_for_timeout(600)
            assert text(pg, "#primary") == "Convert 6 files"

            # 7. settings: Ctrl+, opens; AP203 saved; no AP242 (CC-19); Escape closes
            pg.keyboard.press("Control+Comma")
            pg.wait_for_timeout(200)
            assert pg.is_visible("#scrim")
            pg.click(".rail button[data-p=exp]")
            assert pg.locator("#s_ap button[data-v='242']").count() == 0
            pg.click("#s_ap button[data-v='203']")
            pg.screenshot(path=str(OUT / "v3_6_settings.png"))
            pg.click(".rail button[data-p=sw]")
            pg.screenshot(path=str(OUT / "v3_7_settings_sw.png"))
            pg.click("#ssave"); pg.wait_for_timeout(600)
            saved = json.loads((appdata / "HunneyBedjursCADConvert" / "settings.json").read_text())
            assert saved["step_ap"] == 203 and saved["existing"] == "overwrite", saved
            assert saved["show_window"] is True and saved["fast_mode"] is False
            assert "AP203" in text(pg, "#sum")

            # 8. missing folder: field error + empty state
            pg.fill("#src", str(work / "nope")); pg.press("#src", "Enter"); pg.wait_for_timeout(600)
            assert "was not found" in text(pg, "#srchelp")
            assert pg.is_disabled("#primary")
            assert "was not found" in text(pg, "#rows")
            pg.screenshot(path=str(OUT / "v3_8_missing.png"))

            # 9. no-token request refused
            assert pg.evaluate("fetch('/api/state').then(r => r.status)") == 403

            # 10. CC-28: the server goes away; within a few poll intervals the
            # window says so instead of showing a stale view
            quiet.append(True)
            srv.terminate()
            srv.wait(5)
            for _ in range(20):
                pg.wait_for_timeout(500)
                if "CAD Convert is not answering." in text(pg, "#diags"):
                    break
            assert "CAD Convert is not answering." in text(pg, "#diags"), text(pg, "#diags")
            pg.screenshot(path=str(OUT / "v3_9_gone.png"))
            b.close()
    finally:
        srv.terminate()
        out = srv.communicate(timeout=5)[0]
    if errors:
        print("PAGE ERRORS:", errors)
        print(out)
        sys.exit(1)
    print("UI e2e OK; screenshots in", OUT)


if __name__ == "__main__":
    main()
