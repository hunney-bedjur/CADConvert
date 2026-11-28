"""Windows desktop helpers for the UI: folder dialog, opening files, app window,
installed SOLIDWORKS releases. Each degrades to a clear error elsewhere."""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import coord
from ..limits import (DIALOG_TIMEOUT_S, INSTANCE_PROBE_S, INSTANCE_WAIT_POLL_S, INSTANCE_WAIT_S,
                      SW_REVISION_RANGE, release_year)

IS_WINDOWS = os.name == "nt"
_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0   # CREATE_NO_WINDOW
_MB_ICONERROR = 0x10                            # MessageBoxW: error icon, OK button
WINDOW_SIZE = (1200, 900)                       # px; first size of the app window


def _system_exe(*parts: str) -> str:
    """Full path under %SystemRoot%, so CreateProcess never searches the
    current directory or PATH for a same-named program (CC-16). No drive
    letter is assumed when Windows sets neither variable (CC-44)."""
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if not root:
        raise RuntimeError("Windows did not set SystemRoot, so the system programs cannot be found.")
    return os.path.join(root, *parts)


# Console control events (SetConsoleCtrlHandler) after which Windows ends the
# process about 5 s later whatever the handler does.
_CTRL_CLOSE_EVENT = 2
_CTRL_LOGOFF_EVENT = 5
_CTRL_SHUTDOWN_EVENT = 6
_console_handlers: List[Any] = []      # keeps the ctypes callbacks alive


def on_console_close(callback: Callable[[], None]) -> bool:
    """Run `callback` when the console window is closed, the user signs out or
    Windows shuts down, so a batch can finish its file and its record (CC-34).
    Ctrl+C is left to Python. Returns False where this does not apply."""
    if not IS_WINDOWS:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

        def handler(event: int) -> bool:
            if event not in (_CTRL_CLOSE_EVENT, _CTRL_LOGOFF_EVENT, _CTRL_SHUTDOWN_EVENT):
                return False
            try:
                callback()
            except Exception:  # noqa: BLE001 - nothing can be shown at this point
                pass
            return True
        fn = handler_type(handler)
        _console_handlers.append(fn)
        return bool(ctypes.windll.kernel32.SetConsoleCtrlHandler(fn, True))
    except (OSError, AttributeError):
        return False


# The script is a constant. The dialog title and start folder reach it only
# through environment variables, so no character in a folder name can end a
# PowerShell string literal (CC-5: PowerShell also treats U+2018-U+201B as
# single quotes, which made the old doubling of U+0027 insufficient).
_BROWSE_SCRIPT = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    "Add-Type -AssemblyName System.Windows.Forms;"
    "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
    "$d.Description=$env:CADCONVERT_DIALOG_TITLE;"
    "$d.ShowNewFolderButton=$true;"
    "if($env:CADCONVERT_DIALOG_START){$d.SelectedPath=$env:CADCONVERT_DIALOG_START};"
    "$o=New-Object System.Windows.Forms.Form -Property @{TopMost=$true;ShowInTaskbar=$false};"
    "if($d.ShowDialog($o) -eq [System.Windows.Forms.DialogResult]::OK){$d.SelectedPath}"
)


def browse_command() -> List[str]:
    enc = base64.b64encode(_BROWSE_SCRIPT.encode("utf-16-le")).decode("ascii")
    return [_system_exe("System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
            "-NoProfile", "-NonInteractive", "-STA", "-EncodedCommand", enc]


def browse_folder(title: str, initial: str = "") -> Optional[str]:
    """Native folder dialog, kept on top. Returns None if cancelled.

    Runs a fixed PowerShell script (System.Windows.Forms.FolderBrowserDialog)
    in its own STA process, so it never shares COM state with SOLIDWORKS.
    """
    if not IS_WINDOWS:
        raise RuntimeError("The folder dialog is available on Windows only; type the path instead.")
    start = initial if initial and Path(initial).is_dir() else ""
    env = {**os.environ, "CADCONVERT_DIALOG_TITLE": title, "CADCONVERT_DIALOG_START": start}
    proc = subprocess.run(browse_command(), env=env, capture_output=True, timeout=DIALOG_TIMEOUT_S,
                          creationflags=_NO_WINDOW)
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    return out or None


def open_path(path: str, select: bool = False) -> None:
    """Open a file with its default program, or show it in Explorer.

    Callers pass paths the server resolved itself (see server.resolve_open);
    nothing here accepts a path from the page.
    """
    p = Path(path)
    if not IS_WINDOWS:
        raise RuntimeError("Opening files is available on Windows only.")
    if not p.exists():
        raise FileNotFoundError(f"Not found: {path}")
    if select and p.is_file():
        subprocess.Popen([_system_exe("explorer.exe"), "/select,", str(p)])
    else:
        os.startfile(str(p))  # type: ignore[attr-defined]


APP_MUTEX = coord.APP_MUTEX          # = AppMutex in packaging/installer.iss
BATCH_MUTEX = coord.BATCH_MUTEX
_app_instance: Optional[coord.AppInstance] = None


def hold_app_mutex() -> bool:
    """Create the app mutex for the life of the process. Inno Setup's AppMutex
    checks it, so setup and uninstall ask the user to close CAD Convert first.

    Returns True when this is the first instance, False when another window
    process already holds it (CreateMutexW reported ERROR_ALREADY_EXISTS).
    """
    global _app_instance
    if _app_instance is None:
        try:
            _app_instance = coord.AppInstance()
        except OSError:
            return True              # no mutex: behave as v1.1.0 did, as the only instance
    return _app_instance.first


# --- second launch: show the running window again (M4, Q-2) -----------------------
INSTANCE_FILE = "instance.json"      # pid, port and token of the running window's server
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{8,128}")
_PORT_MAX = 65535                    # highest TCP port number


def write_instance(folder: Path, port: int, token: str) -> Path:
    """Publish the running server for a second launch. Same-user folder, and
    deleted at exit; the cost of being able to reopen a closed window (Q-2)."""
    path = Path(folder) / INSTANCE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"pid": os.getpid(), "port": int(port), "token": token}),
                   encoding="utf-8")
    tmp.replace(path)
    return path


def clear_instance(folder: Path) -> None:
    """Remove instance.json if this process wrote it."""
    info = read_instance(folder)
    if info is not None and info.get("pid") == os.getpid():
        try:
            (Path(folder) / INSTANCE_FILE).unlink()
        except OSError:
            pass


def read_instance(folder: Path) -> Optional[Dict[str, Any]]:
    """The published instance, or None when missing, unreadable or malformed."""
    try:
        info = json.loads((Path(folder) / INSTANCE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict):
        return None
    port, token = info.get("port"), info.get("token")
    if (isinstance(port, bool) or not isinstance(port, int) or not 0 < port <= _PORT_MAX
            or not isinstance(token, str) or not _TOKEN_RE.fullmatch(token)):
        return None
    return info


def probe_instance(info: Dict[str, Any], timeout: float = INSTANCE_PROBE_S) -> bool:
    """True when the published server answers an authorised ping, so the
    token is only ever put into a URL for a server that accepts it. A file
    left by a killed process points at a port nothing (or something else)
    listens on and fails here."""
    port = info["port"]
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        c.request("POST", "/api/ping", body=b"{}",
                  headers={"Host": f"127.0.0.1:{port}", "X-Token": info["token"],
                           "Content-Type": "application/json"})
        ok = c.getresponse().status == http.client.OK
        c.close()
        return ok
    except (OSError, http.client.HTTPException):
        return False


def reopen_existing_window(folder: Path, profile_dir: Path,
                           wait_s: float = INSTANCE_WAIT_S,
                           poll_s: float = INSTANCE_WAIT_POLL_S) -> bool:
    """Open a new app window on the running instance's server. Waits up to
    `wait_s` for a first instance that is still starting to publish itself.
    Returns False when no answering instance was found."""
    deadline = time.monotonic() + wait_s
    while True:
        info = read_instance(folder)
        if info is not None and probe_instance(info):
            url = f"http://127.0.0.1:{info['port']}/?t={info['token']}"
            cmd = app_window_command(url, profile_dir)
            try:
                if cmd:
                    subprocess.Popen(cmd)
                else:
                    import webbrowser
                    webbrowser.open(url)
            except OSError:
                return False
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_s)


def show_error(title: str, text: str) -> None:
    """A message box, for failures before the window exists (M6.6). The
    windowed build has no console, so without this it would die silently."""
    if not IS_WINDOWS:
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, _MB_ICONERROR)
    except (OSError, AttributeError):
        pass


def solidworks_releases() -> List[Tuple[str, str]]:
    """[(prog_id, label)] for registered SOLIDWORKS releases, newest first."""
    found: List[Tuple[str, str]] = []
    if not IS_WINDOWS:
        return found
    import winreg
    low, high = SW_REVISION_RANGE
    for rev in range(high, low - 1, -1):
        prog = f"SldWorks.Application.{rev}"
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog))
            found.append((prog, f"SOLIDWORKS {release_year(rev)}"))
        except OSError:
            continue
    return found


def app_window_command(url: str, profile_dir: Path) -> Optional[List[str]]:
    """Edge (or Chrome) in app mode: a plain window with no tabs or address bar."""
    candidates: List[str] = []
    if IS_WINDOWS:
        for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                     os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            candidates += [os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                           os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")]
    else:
        # Off Windows only. On Windows, shutil.which() puts the current folder
        # ahead of PATH, so a supplier folder holding msedge.exe would be
        # started (CC-51); the install folders above cover Edge and Chrome
        # there, and webbrowser.open() handles the rest.
        for name in ("msedge", "google-chrome", "chromium", "chrome"):
            w = shutil.which(name)
            if w:
                candidates.append(w)
    exe = next((c for c in candidates if c and os.path.isfile(c)), None)
    if exe is None:
        return None
    profile_dir.mkdir(parents=True, exist_ok=True)
    return [exe, f"--app={url}", f"--user-data-dir={profile_dir}",
            f"--window-size={WINDOW_SIZE[0]},{WINDOW_SIZE[1]}",
            "--no-first-run", "--no-default-browser-check", "--disable-features=Translate"]


def python_info() -> str:
    return f"Python {sys.version.split()[0]}"
