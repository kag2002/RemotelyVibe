$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoDir = (Resolve-Path (Join-Path $ScriptDir "..\..")).Path
$VenvPythonW = Join-Path $RepoDir ".venv\Scripts\pythonw.exe"
$HiddenVbs = Join-Path $ScriptDir "start_hidden.vbs"
$TaskName = "RemotelyVibeBot"

if (-not (Test-Path $VenvPythonW)) {
    Write-Error "Chưa có .venv. Hãy chạy .\scripts\windows\setup.ps1 trước."
    exit 1
}

try {
    $Action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "`"$HiddenVbs`"" -WorkingDirectory $RepoDir
    $Trigger = New-ScheduledTaskTrigger -AtLogOn
    $Settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Days 0) `
        -RestartCount 999 `
        -RestartInterval (New-TimeSpan -Minutes 1)

    Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "Đã cài đặt Scheduled Task '$TaskName' (chạy ngầm khi đăng nhập, tự khởi động lại nếu lỗi)."
} catch {
    Write-Warning "Không thể tạo Scheduled Task ($($_.Exception.Message)). Chuyển sang tạo shortcut trong thư mục Startup..."
    $StartupDir = [Environment]::GetFolderPath("Startup")
    $ShortcutPath = Join-Path $StartupDir "RemotelyVibeBot.lnk"
    $WshShell = New-Object -ComObject WScript.Shell
    $Shortcut = $WshShell.CreateShortcut($ShortcutPath)
    $Shortcut.TargetPath = "wscript.exe"
    $Shortcut.Arguments = "`"$HiddenVbs`""
    $Shortcut.WorkingDirectory = $RepoDir
    $Shortcut.WindowStyle = 7
    $Shortcut.Save()
    Start-Process -FilePath "wscript.exe" -ArgumentList "`"$HiddenVbs`"" -WorkingDirectory $RepoDir
    Write-Host "Đã cài đặt Startup shortcut: $ShortcutPath"
}
