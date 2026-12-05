param([string]$Python = "python")
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
Push-Location $Root
try {
    & $Python -c 'import sys,struct; assert sys.platform == "win32" and struct.calcsize("P") == 8 and sys.version_info[:2] == (3,12), "Requires native Windows x64 Python 3.12"'
    if ($LASTEXITCODE -ne 0) { throw "Windows x64 Python 3.12 is required" }
    & $Python -m venv build/windows/venv
    if ($LASTEXITCODE -ne 0) { throw "venv creation failed" }
    $BuildPython = Join-Path $Root "build/windows/venv/Scripts/python.exe"
    & $BuildPython -m pip install --disable-pip-version-check --require-hashes -r requirements-build-windows.lock
    if ($LASTEXITCODE -ne 0) { throw "locked dependency installation failed" }
    & $BuildPython -m pip check
    if ($LASTEXITCODE -ne 0) { throw "dependency validation failed" }
    & $BuildPython tools/build_windows_sidecar.py
    if ($LASTEXITCODE -ne 0) { throw "sidecar build or validation failed" }
    Push-Location desktop
    try {
        node scripts/prepare-windows-runtime.mjs
        if ($LASTEXITCODE -ne 0) { throw "runtime preparation failed" }
    } finally { Pop-Location }
} finally { Pop-Location }
