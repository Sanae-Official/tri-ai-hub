param(
    [switch]$Uninstall,
    [switch]$StartNow
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TargetVbs = Join-Path $ScriptDir "start_dsh_watchdog.vbs"
$StartupDir = [Environment]::GetFolderPath("Startup")
$ShortcutPath = Join-Path $StartupDir "Tri-AI-DSH-Watchdog.lnk"

if ($Uninstall) {
    if (Test-Path $ShortcutPath) {
        Remove-Item $ShortcutPath -Force
        Write-Output "Removed startup shortcut: $ShortcutPath"
    } else {
        Write-Output "Startup shortcut not found."
    }
    exit 0
}

$wsh = New-Object -ComObject WScript.Shell
$sc = $wsh.CreateShortcut($ShortcutPath)
$sc.TargetPath = "wscript.exe"
$sc.Arguments = "`"$TargetVbs`""
$sc.WorkingDirectory = $ScriptDir
$sc.Description = "Tri-AI Hub DSH Auto-Reconnect Watchdog"
$sc.Save()

Write-Output "Installed startup shortcut: $ShortcutPath"

if ($StartNow) {
    Start-Process -FilePath "wscript.exe" -ArgumentList "`"$TargetVbs`"" -WorkingDirectory $ScriptDir
    Write-Output "Started DSH watchdog in background."
}
