$ErrorActionPreference = "SilentlyContinue"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

& (Join-Path $ScriptDir "stop.ps1")

if (Get-ScheduledTask -TaskName "RemotelyVibeBot" -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName "RemotelyVibeBot" -Confirm:$false
    Write-Host "Đã gỡ Scheduled Task 'RemotelyVibeBot'."
}

$StartupShortcut = Join-Path ([Environment]::GetFolderPath("Startup")) "RemotelyVibeBot.lnk"
if (Test-Path $StartupShortcut) {
    Remove-Item $StartupShortcut -Force
    Write-Host "Đã gỡ Startup shortcut: $StartupShortcut"
}
