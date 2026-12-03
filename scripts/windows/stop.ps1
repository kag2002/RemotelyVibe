$ErrorActionPreference = "SilentlyContinue"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoDir = (Resolve-Path (Join-Path $ScriptDir "..\..")).Path
$PidFile = Join-Path $RepoDir "logs\bot.pid"

if (Test-Path $PidFile) {
    $BotPid = (Get-Content $PidFile -Raw).Trim()
    if ($BotPid) {
        Stop-Process -Id ([int]$BotPid) -Force -ErrorAction SilentlyContinue
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -match "python") -and ($_.CommandLine -match "remotelyvibe|run\.py")
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}

Write-Host "Đã dừng RemotelyVibe."
