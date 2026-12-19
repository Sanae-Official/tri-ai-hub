param(
    [int]$Hours = 0,
    [switch]$FreshConversations,
    [switch]$Uninstall,
    [switch]$RunNow
)

$ErrorActionPreference = "Stop"

$BridgeDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BridgeCtl = Join-Path $BridgeDir "bridge_ctl.ps1"
$ConfigPath = Join-Path $BridgeDir "bridge_config.json"
$ExampleConfigPath = Join-Path $BridgeDir "bridge_config.example.json"
$TaskName = "Tri-AI-Bridge-AutoRotate"

if ($Uninstall) {
    schtasks.exe /Delete /TN $TaskName /F 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Output "Removed scheduled task: $TaskName"
    } else {
        Write-Output "Scheduled task not found: $TaskName"
    }
    exit 0
}

if ($Hours -le 0) {
    $cfgPath = if (Test-Path $ConfigPath) { $ConfigPath } elseif (Test-Path $ExampleConfigPath) { $ExampleConfigPath } else { $null }
    if ($cfgPath) {
        try {
            $cfg = Get-Content -Raw -Encoding UTF8 $cfgPath | ConvertFrom-Json
            if ($cfg.rotate_interval_hours -and [int]$cfg.rotate_interval_hours -gt 0) {
                $Hours = [int]$cfg.rotate_interval_hours
            }
        } catch {}
    }
    if ($Hours -le 0) { $Hours = 8 }
}

$modeAction = if ($FreshConversations) { "rotate" } else { "recycle" }
$taskCmd = "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$BridgeCtl`" -Action $modeAction"
schtasks.exe /Create /TN $TaskName /TR $taskCmd /SC HOURLY /MO $Hours /F | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Failed to create scheduled task $TaskName (exit code $LASTEXITCODE)."
}

Write-Output "Installed scheduled task: $TaskName (every $Hours hour(s), action=$modeAction)"
Write-Output "Command: $taskCmd"

if ($RunNow) {
    Write-Output "Running initial bridge $modeAction now..."
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $BridgeCtl -Action $modeAction
}
