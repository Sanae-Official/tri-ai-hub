param(
    [switch]$Uninstall,
    [switch]$StartNow
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$TargetPy = Join-Path $ScriptDir "dsh_watchdog.py"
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

function Resolve-PythonW {
    param([string]$Root)

    $candidates = @(
        (Join-Path $Root ".venv\Scripts\pythonw.exe")
    )

    $cmdPyw = Get-Command pythonw.exe -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -and $_.Source -notlike "*\WindowsApps\*" } |
        Select-Object -ExpandProperty Source
    if ($cmdPyw) { $candidates += $cmdPyw }

    $cmdPy = Get-Command python.exe -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -and $_.Source -notlike "*\WindowsApps\*" } |
        Select-Object -ExpandProperty Source
    foreach ($py in $cmdPy) {
        $siblingPyw = Join-Path (Split-Path -Parent $py) "pythonw.exe"
        if (Test-Path $siblingPyw) { $candidates += $siblingPyw }
    }

    $candidates += (Join-Path $Root ".venv\Scripts\python.exe")
    if ($cmdPy) { $candidates += $cmdPy }

    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) {
            return $c
        }
    }
    throw "Could not locate pythonw.exe or python.exe. Please install Python 3 or create .venv first."
}

$PythonExe = Resolve-PythonW -Root $RepoRoot

$wsh = New-Object -ComObject WScript.Shell
$sc = $wsh.CreateShortcut($ShortcutPath)
$sc.TargetPath = $PythonExe
$sc.Arguments = "`"$TargetPy`""
$sc.WorkingDirectory = $RepoRoot
$sc.WindowStyle = 7
$sc.Description = "Tri-AI Hub DSH Auto-Reconnect Watchdog"
$sc.Save()

Write-Output "Installed startup shortcut: $ShortcutPath"
Write-Output "Target: $PythonExe `"$TargetPy`""

if ($StartNow) {
    Start-Process -FilePath $PythonExe -ArgumentList "`"$TargetPy`"" -WorkingDirectory $RepoRoot -WindowStyle Hidden
    Write-Output "Started DSH watchdog in background."
}
