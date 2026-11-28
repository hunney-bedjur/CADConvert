<#
Builds CAD Convert into a Windows installer.

  1. a build virtual environment (.build-venv), installed only from the
     hash-locked packaging\requirements-build.lock (P-13)
  2. unit tests, the UI spec check against the spec's token block, and the
     literal check
  3. PyInstaller: dist\HunneyBedjursCADConvert\ (both executables)
  4. missing-module check on the PyInstaller warnings, and a self-test of the
     frozen build (PyInstaller does not fail on a missing local import)
  5. Inno Setup: dist\installer\CADConvert_v<version>_Setup.exe
  6. dist\BUILDINFO.txt: commit, Python, lock hash, ISCC version, installer hash

Run from anywhere:  packaging\build.bat           (wraps this script)
Options:            -Python "py -3.13"  -SkipTests  -SkipInstaller
Needs:              64-bit Python 3.10+ (3.13 recommended), Inno Setup 6.3+ or 7,
                    and packaging\requirements-build.lock (made by packaging\lock.ps1)
#>
param(
    [string]$Python = "py -3",
    [switch]$SkipTests,
    [switch]$SkipInstaller
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Step($text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }
function Fail($text) { Write-Host "BUILD FAILED: $text" -ForegroundColor Red; exit 1 }
function Run($exe, [string[]]$argList) {
    & $exe @argList
    if ($LASTEXITCODE -ne 0) { Fail "$exe $($argList -join ' ') exited with $LASTEXITCODE" }
}

# ---- 1. build environment ----------------------------------------------------
Step "Build environment"
$venv = Join-Path $Root ".build-venv"
$py = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $py)) {
    $parts = $Python.Split(" ", [StringSplitOptions]::RemoveEmptyEntries)
    $launcher = $parts[0]; $launcherArgs = @($parts | Select-Object -Skip 1)
    Run $launcher ($launcherArgs + @("-m", "venv", $venv))
}
$bits = & $py -c "import struct, sys; print(struct.calcsize('P') * 8, sys.version_info >= (3, 10))"
if ($bits -ne "64 True") { Fail "need 64-bit Python 3.10 or later (SOLIDWORKS is 64-bit); got: $bits" }
$lock = "packaging\requirements-build.lock"
if (-not (Test-Path $lock)) {
    Fail "$lock is missing. Run packaging\lock.ps1 once on Windows and commit the lock files."
}
# The two pip secure-install measures: every package pinned with a hash, and
# wheels only, so no setup.py from an sdist runs during the build (P-13).
Run $py @("-m", "pip", "install", "--disable-pip-version-check", "-q",
          "--require-hashes", "--only-binary", ":all:", "-r", $lock)

# ---- 2. tests ----------------------------------------------------------------
if (-not $SkipTests) {
    Step "Tests"
    Run $py @("-m", "unittest", "discover", "-s", "tests")
    Run $py @("tests\check_spec_v31.py", "tests\spec\ui-v3.1-tokens.txt", "--require-spec")
    Run $py @("tests\check_literals.py")
}

# ---- 3. freeze -----------------------------------------------------------------
$version = (& $py -c "import cadconvert; print(cadconvert.__version__)").Trim()
Step "PyInstaller, CAD Convert $version"
Run $py @("packaging\make_version_info.py", "build\version_info.txt")
foreach ($d in @("build\pyinstaller", "dist\HunneyBedjursCADConvert")) {
    if (Test-Path $d) { Remove-Item -Recurse -Force $d }
}
Run $py @("-m", "PyInstaller", "packaging\cadconvert.spec", "--noconfirm", "--clean",
          "--distpath", "dist", "--workpath", "build\pyinstaller")

# ---- 4. post-build checks ---------------------------------------------------------
Step "Post-build checks"
$warn = Get-ChildItem "build\pyinstaller" -Recurse -Filter "warn-*.txt" | Select-Object -First 1
if ($warn) {
    $missing = Select-String -Path $warn.FullName -Pattern "missing module named '?([A-Za-z0-9_.]+)" -AllMatches |
        ForEach-Object { $_.Matches } | ForEach-Object { $_.Groups[1].Value }
    # win32com.gen_py is always reported (it is generated at run time) and is not needed:
    # CAD Convert uses late-bound dispatch only.
    $ours = $missing | Where-Object { $_ -match '^(cadconvert(\..+)?|pythoncom|pywintypes|win32com|win32com\.client(\.dynamic)?)$' }
    if ($ours) { Fail "PyInstaller could not find: $($ours -join ', ') (see $($warn.FullName))" }
    Write-Host "Missing-module warnings: $(@($missing).Count), none in CAD Convert or pywin32."
} else {
    Write-Host "No PyInstaller warnings file found; relying on the self-test." -ForegroundColor Yellow
}
$bundle = "dist\HunneyBedjursCADConvert"
foreach ($exe in @("HunneyBedjursCADConvert.exe", "cadconvert-cli.exe")) {
    if (-not (Test-Path (Join-Path $bundle $exe))) { Fail "$exe was not built" }
}
$cli = Join-Path $bundle "cadconvert-cli.exe"
$reported = (& $cli --version | Out-String).Trim()
if ($reported -ne "CAD Convert $version") { Fail "the built exe reports '$reported', expected 'CAD Convert $version'" }
Run $cli @("--self-test")

# ---- 5. installer -------------------------------------------------------------------
if ($SkipInstaller) { Write-Host "Skipped the installer. Bundle: $bundle"; exit 0 }
Step "Inno Setup"
$iscc = @(
    "${env:ProgramFiles(x86)}\Inno Setup 7\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 7\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $iscc) { $found = Get-Command ISCC.exe -ErrorAction SilentlyContinue; if ($found) { $iscc = $found.Source } }
if (-not $iscc) { Fail "Inno Setup (ISCC.exe) not found. Install Inno Setup 6.3 or later, or run with -SkipInstaller." }
$isccVersion = (Get-Item $iscc).VersionInfo.ProductVersion
Write-Host "ISCC $isccVersion ($iscc)"
Run $iscc @("/Q", "/DMyAppVersion=$version", "packaging\installer.iss")
$setup = "dist\installer\CADConvert_v${version}_Setup.exe"
if (-not (Test-Path $setup)) { Fail "Inno Setup finished but $setup is missing" }

# ---- 6. provenance -------------------------------------------------------------------
# [dependencies] must be identical for two builds of one commit (G-12,
# packaging\compare_buildinfo.py); [build] differs per build.
$commit = "unknown (not a git checkout)"
if (Get-Command git -ErrorAction SilentlyContinue) {
    $c = (& git rev-parse HEAD 2>$null)
    if ($LASTEXITCODE -eq 0 -and $c) { $commit = $c.Trim() }
}
$pyVersion = (& $py -c "import platform; print(platform.python_version())").Trim()
$lines = @(
    "[build]",
    "version=$version",
    "commit=$commit",
    "built=$((Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'))",
    "installer=$(Split-Path -Leaf $setup)",
    "installer_sha256=$((Get-FileHash -Algorithm SHA256 $setup).Hash)",
    "",
    "[dependencies]",
    "python=$pyVersion",
    "lockfile=$lock",
    "lockfile_sha256=$((Get-FileHash -Algorithm SHA256 $lock).Hash)",
    "iscc=$isccVersion"
)
Set-Content -Path "dist\BUILDINFO.txt" -Value $lines -Encoding utf8
Write-Host ""
Get-Content "dist\BUILDINFO.txt" | Write-Host
Write-Host ""
Write-Host "Done: $setup" -ForegroundColor Green
