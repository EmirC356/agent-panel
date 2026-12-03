# agent-panel setup. Run from PowerShell:
#   cd C:\dev\tools\agent-panel
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1            # venv + deps + hooks + shortcut
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1 -Startup   # ...and start with Windows
param([switch]$Startup, [switch]$NoHooks)
$ErrorActionPreference = "Stop"
$App = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $App

$Py  = Join-Path $App ".venv\Scripts\python.exe"
$Pyw = Join-Path $App ".venv\Scripts\pythonw.exe"
$Uv  = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $Uv) {
    foreach ($c in @("$env:USERPROFILE\.local\bin\uv.exe", "$env:USERPROFILE\.cargo\bin\uv.exe")) {
        if (Test-Path $c) { $Uv = $c; break }
    }
}

if (-not (Test-Path $Py)) {
    Write-Host "creating .venv (Python 3.12)"
    if ($Uv) {
        & $Uv venv --python 3.12 .venv
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        py -3.12 -m venv .venv
    } else {
        # uv-managed or python.org install, without uv/py on PATH
        $cands = @(Get-ChildItem "$env:APPDATA\uv\python\cpython-3.12*\python.exe" -ErrorAction SilentlyContinue) +
                 @(Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -ErrorAction SilentlyContinue)
        if (-not $cands) { throw "No Python 3.12 found. Install it with: uv python install 3.12" }
        & $cands[0].FullName -m venv .venv
    }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $Py)) { throw "creating .venv failed" }
}

Write-Host "installing PySide6, psutil, pywin32"
if ($Uv) {
    & $Uv pip install --python $Py -r requirements.txt -q    # uv venvs have no pip
} else {
    & $Py -m pip install --upgrade pip -q
    & $Py -m pip install -r requirements.txt -q
}
if ($LASTEXITCODE -ne 0) { throw "installing packages failed" }

if (-not $NoHooks) { & $Py scripts\install_hooks.py }

function New-Shortcut($Path) {
    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($Path)
    $s.TargetPath = $Pyw
    $s.Arguments = "-m agent_panel"
    $s.WorkingDirectory = $App
    $s.Description = "agent-panel"
    $s.Save()
    Write-Host "shortcut: $Path"
}
New-Shortcut (Join-Path $App "agent-panel.lnk")
New-Shortcut (Join-Path ([Environment]::GetFolderPath("Programs")) "agent-panel.lnk")   # Start menu
if ($Startup) { New-Shortcut (Join-Path ([Environment]::GetFolderPath("Startup")) "agent-panel.lnk") }

Write-Host ""
Write-Host "Done. Start it from the Start menu (agent-panel) or:  $Pyw -m agent_panel"
Write-Host "Then click [+ add project] and pick a project folder, or [edit] -> discover."
