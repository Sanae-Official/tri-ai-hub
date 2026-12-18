param(
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

$BridgeDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TargetVbs = Join-Path $BridgeDir "start_hidden.vbs"
$StartupDir = [Environment]::GetFolderPath("Startup")
$ShortcutPath = Join-Path $StartupDir "Tri-AI-Bridge-AutoStart.lnk"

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
$sc.WorkingDirectory = $BridgeDir
$sc.Description = "Tri-AI Hub Silent CDP Bridge AutoStart"
$sc.Save()

Write-Output "Installed startup shortcut: $ShortcutPath"
