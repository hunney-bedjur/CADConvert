"""Installer and frozen-build checks that run without Windows, PyInstaller or Inno Setup.

They hold the values that must agree across files (version, AppId, mutex,
executable names, logo files under the licence exclusion) and simulate the
two frozen-build conditions that differ from a source run.
"""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cadconvert import __version__, coord, paths  # noqa: E402
from cadconvert.ui import desktop  # noqa: E402

ISS = (ROOT / "packaging" / "installer.iss").read_text(encoding="utf-8")
SPEC = (ROOT / "packaging" / "cadconvert.spec").read_text(encoding="utf-8")
BUILD = (ROOT / "packaging" / "build.ps1").read_text(encoding="utf-8")
APP_ID = "D2D34659-9AFB-4886-AA9A-CE0FC1EC88C0"   # fixed for the life of the app


class Identity(unittest.TestCase):
    def test_version_agrees_everywhere(self):
        self.assertIn(f'#define MyAppVersion "{__version__}"', ISS)
        readme = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(readme, f"# hunney_bedjur's CAD CONVERT — v{__version__}")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertEqual(re.search(r"^## v(\S+)", changelog, re.M).group(1), __version__)

    def test_app_id_never_changes(self):
        self.assertIn("AppId={{" + APP_ID + "}", ISS)
        self.assertEqual(ISS.count("AppId="), 1)

    def test_mutex_matches(self):
        # Setup waits for the window and for a command-line batch (M4)
        self.assertIn(f"AppMutex={coord.APP_MUTEX},{coord.BATCH_MUTEX}", ISS)
        self.assertEqual(desktop.APP_MUTEX, coord.APP_MUTEX)

    def test_executable_names_match(self):
        for exe in ("HunneyBedjursCADConvert", "cadconvert-cli"):
            self.assertIn(f'name="{exe}"', SPEC)
            self.assertIn(f"{exe}.exe", ISS)
            self.assertIn(f"{exe}.exe", BUILD)

    def test_static_files_are_bundled(self):
        self.assertIn('"cadconvert/ui/static"', SPEC)

    def test_every_logo_file_is_under_the_licence_exclusion(self):
        licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
        images = [p for p in ROOT.rglob("*") if p.suffix.lower() in (".png", ".ico")
                  and ".git" not in p.parts]
        self.assertTrue(images)
        for p in images:
            self.assertIn(p.relative_to(ROOT).as_posix(), licence, p)


class LockedBuild(unittest.TestCase):
    """P-13: the build installs only hash-locked wheels; CI pins actions by SHA."""

    def test_build_installs_from_the_hash_lock_only(self):
        self.assertIn("--require-hashes", BUILD)
        self.assertIn('"--only-binary", ":all:"', BUILD)
        self.assertIn("requirements-build.lock", BUILD)
        self.assertNotIn("requirements-build.txt", BUILD)
        self.assertTrue((ROOT / "packaging" / "requirements-build.in").is_file())
        self.assertTrue((ROOT / "requirements-dev.in").is_file())
        self.assertIn("--generate-hashes", (ROOT / "packaging" / "lock.ps1").read_text(encoding="utf-8"))

    def test_lock_gate_runs_first_in_ci(self):                       # P-14 (v1.2.1)
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("python tests/check_locks.py", ci)
        self.assertLess(ci.index("check_locks.py"), ci.index("unittest discover"))

    def test_lock_check_finds_an_unhashed_requirement(self):
        sys.path.insert(0, str(ROOT / "tests"))
        import check_locks
        hashed = "ruff==0.6.9 \\\n    --hash=sha256:" + "a" * 64 + "\n"
        self.assertEqual(check_locks.problems(hashed), [])
        self.assertEqual(check_locks.problems(hashed + "pip-audit==2.7.3\n"), ["pip-audit==2.7.3"])

    def test_build_records_its_inputs(self):
        for key in ("[dependencies]", "lockfile_sha256=", "iscc=", "installer_sha256=", "commit="):
            self.assertIn(key, BUILD)

    def test_every_action_is_pinned_to_a_commit(self):
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        uses = re.findall(r"uses:\s*(\S+)(.*)", ci)
        self.assertTrue(uses)
        for ref, comment in uses:
            self.assertRegex(ref, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$", ref)
            self.assertRegex(comment, r"#\s*v\d", ref)

    def test_ci_runs_the_strict_gates(self):
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("--require-spec", ci)
        self.assertIn("check_literals.py", ci)
        self.assertIn("pip-audit", ci)
        self.assertIn("--version=", ci)                        # Inno Setup pinned
        self.assertIn("compare_buildinfo.py", ci)              # G-12

    def test_compare_buildinfo(self):
        sys.path.insert(0, str(ROOT / "packaging"))
        import compare_buildinfo as cb
        a = "[build]\nbuilt=1\n\n[dependencies]\npython=3.13.1\nlockfile_sha256=AB\n"
        b = "[build]\nbuilt=2\n\n[dependencies]\npython=3.13.1\nlockfile_sha256=AB\n"
        self.assertEqual(cb.compare(a, b), [])                 # [build] may differ
        self.assertTrue(cb.compare(a, b.replace("AB", "CD")))
        self.assertTrue(cb.compare(a, "[build]\nbuilt=2\n"))


class FrozenBuild(unittest.TestCase):
    def test_static_dir_follows_meipass(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(sys, "_MEIPASS", d, create=True):
                self.assertEqual(paths.static_dir(), Path(d) / "cadconvert" / "ui" / "static")
        self.assertTrue((paths.static_dir() / "index.html").is_file())   # source run

    def run_entry(self, *args):
        code = ("import runpy, sys; sys.stdout = None; sys.stderr = None; "
                f"sys.argv = ['HunneyBedjursCADConvert.exe', *{list(args)!r}]; "
                f"runpy.run_path({str(ROOT / 'packaging' / 'entry.py')!r}, run_name='__main__')")
        env = {**os.environ, "APPDATA": tempfile.mkdtemp()}
        return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                              capture_output=True, text=True, timeout=60)

    def test_windowed_entry_survives_missing_streams(self):
        """No console: stdout and stderr are None (the BABELFISH failure)."""
        for args, rc in ((("--version",), 0), (("--list-formats",), 0), (("--bogus",), 2)):
            r = self.run_entry(*args)
            self.assertEqual(r.returncode, rc, (args, r.stdout, r.stderr))
            self.assertNotIn("Traceback", r.stderr)

    def test_self_test_passes_from_source(self):
        r = subprocess.run([sys.executable, "-m", "cadconvert", "--self-test"], cwd=ROOT,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("self-test passed", r.stdout)


if __name__ == "__main__":
    unittest.main()
