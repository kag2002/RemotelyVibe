param(
    [switch]$Background
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoDir = (Resolve-Path (Join-Path $ScriptDir "..\..")).Path
Set-Location $RepoDir

$VenvPython = Join-Path $RepoDir ".venv\Scripts\python.exe"
$VenvPythonW = Join-Path $RepoDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Error "Chưa có .venv. Hãy chạy .\scripts\windows\setup.ps1 trước."
    exit 1
}

New-Item -ItemType Directory -Force -Path "logs" | Out-Null

if ($Background) {
    $Exe = if (Test-Path $VenvPythonW) { $VenvPythonW } else { $VenvPython }
    $proc = Start-Process -FilePath $Exe -ArgumentList "-u", "run.py" -WorkingDirectory $RepoDir -WindowStyle Hidden -PassThru
    $proc.Id | Out-File -FilePath (Join-Path $RepoDir "logs\bot.pid") -Encoding ascii
    Write-Host "RemotelyVibe đang chạy ngầm (PID: $($proc.Id))"
} else {
    & $VenvPython -u run.py
}
