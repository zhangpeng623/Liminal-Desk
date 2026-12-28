param([string]$Python = "$PSScriptRoot/../.venv/Scripts/python.exe")
$ErrorActionPreference = 'Stop'
Push-Location "$PSScriptRoot/.."
try {
    # Use an isolated build dependency folder when present.
    $oldPath = $env:PYTHONPATH
    if (Test-Path .local/desk070-builddeps/PyInstaller) {
        $env:PYTHONPATH = (Resolve-Path .local/desk070-builddeps).Path
    }
    & $Python -m PyInstaller --noconfirm --onefile --windowed --name Liminal-Desk-Agent --specpath .local/desk070-build --workpath .local/desk070-build/work --distpath dist --paths desk desk/pc_agent.py
    if ($LASTEXITCODE -ne 0) { throw 'Windows build failed' }
} finally {
    $env:PYTHONPATH = $oldPath
    Pop-Location
}
