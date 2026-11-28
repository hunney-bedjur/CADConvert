<#
Compiles the hash-locked requirement files (P-13). Run on Windows with the
Python the build uses, whenever a .in file changes or a dependency is updated:

    powershell -ExecutionPolicy Bypass -File packaging\lock.ps1
    powershell -ExecutionPolicy Bypass -File packaging\lock.ps1 -Python "py -3.13"

Writes
    packaging\requirements-build.lock   from packaging\requirements-build.in
    requirements-dev.lock               from requirements-dev.in

pywin32 is Windows-only, so the build lock must be compiled on Windows.
--allow-unsafe pins setuptools and pip too: with --require-hashes every
package must be pinned, and PyInstaller depends on setuptools.
pip-tools itself runs in a throw-away environment (.lock-venv) and is the one
unpinned tool here; it produces the locks and is never part of a build.
Commit both .lock files.
#>
param([string]$Python = "py -3.13")
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$venv = Join-Path $Root ".lock-venv"
$py = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $py)) {
    $parts = $Python.Split(" ", [StringSplitOptions]::RemoveEmptyEntries)
    $launcher = $parts[0]; $launcherArgs = @($parts | Select-Object -Skip 1)
    & $launcher @launcherArgs -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "could not create $venv" }
}
& $py -m pip install --disable-pip-version-check -q pip-tools
if ($LASTEXITCODE -ne 0) { throw "could not install pip-tools" }

$common = @("--generate-hashes", "--allow-unsafe", "--strip-extras", "--quiet", "--resolver=backtracking")
& $py -m piptools compile @common --output-file packaging\requirements-build.lock packaging\requirements-build.in
if ($LASTEXITCODE -ne 0) { throw "compiling the build lock failed" }
& $py -m piptools compile @common --output-file requirements-dev.lock requirements-dev.in
if ($LASTEXITCODE -ne 0) { throw "compiling the dev lock failed" }
Write-Host "Wrote packaging\requirements-build.lock and requirements-dev.lock. Commit both." -ForegroundColor Green
