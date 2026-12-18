param(
    [string]$AgentDir = "",
    [switch]$InstallAutoStart,
    [switch]$InstallDshWatchdog,
    [switch]$ApplyDshMcp
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
$LocalCfg = Join-Path $RepoRoot "config.local.json"
$ExampleCfg = Join-Path $RepoRoot "config.example.json"
$BridgeCfg = Join-Path $RepoRoot "bridge\bridge_config.json"
$BridgeExampleCfg = Join-Path $RepoRoot "bridge\bridge_config.example.json"
$MailboxFile = Join-Path $RepoRoot "mailbox\public_board.md"

Write-Host "==============================================" -ForegroundColor Cyan
Write-Host "  Tri-AI Hub One-Click Setup" -ForegroundColor Cyan
Write-Host "==============================================" -ForegroundColor Cyan

# 1. Create Python venv and install Playwright
if (-not (Test-Path $VenvPy)) {
    Write-Host "[1/4] Creating Python virtual environment (.venv)..."
    python -m venv $VenvDir
} else {
    Write-Host "[1/4] .venv already exists, skipping creation."
}

Write-Host "      Installing Python requirements (playwright)..."
& $VenvPy -m pip install --upgrade pip -q
& $VenvPy -m pip install -r (Join-Path $RepoRoot "requirements.txt") -q

# 2. Generate local configs from templates (never overwrite existing personal configs)
Write-Host "[2/4] Preparing local config files..."
if (-not (Test-Path $LocalCfg)) {
    $cfg = Get-Content -Raw -Encoding UTF8 $ExampleCfg | ConvertFrom-Json
    if ($AgentDir) {
        $cfg.gemini_pc_agent_dir = $AgentDir
    }
    $cfg | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 $LocalCfg
    Write-Host "      Created config.local.json"
} else {
    if ($AgentDir) {
        $cfg = Get-Content -Raw -Encoding UTF8 $LocalCfg | ConvertFrom-Json
        $cfg.gemini_pc_agent_dir = $AgentDir
        $cfg | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 $LocalCfg
        Write-Host "      Updated gemini_pc_agent_dir in config.local.json"
    } else {
        Write-Host "      Keeping existing config.local.json"
    }
}

if (-not (Test-Path $BridgeCfg)) {
    Copy-Item $BridgeExampleCfg $BridgeCfg
    Write-Host "      Created bridge\bridge_config.json"
} else {
    Write-Host "      Keeping existing bridge\bridge_config.json"
}

# 3. Initialize local shared mailbox (gitignored)
Write-Host "[3/4] Initializing shared mailbox..."
if (-not (Test-Path $MailboxFile)) {
    $initBoard = @"
# Tri-AI Shared Mailbox

> Local message board shared by Gemini, ChatGPT, and DeepSeek Harness (DSH).
> This file is gitignored and stays strictly on your local machine.
"@
    [System.IO.File]::WriteAllText($MailboxFile, $initBoard, [System.Text.UTF8Encoding]::new($false))
    Write-Host "      Created mailbox\public_board.md"
} else {
    Write-Host "      Keeping existing mailbox\public_board.md"
}

# 4. Generate DSH MCP config & optional autostart
Write-Host "[4/4] Generating DSH MCP config..."
$dshScript = Join-Path $RepoRoot "dsh-mcp\configure-dsh-mcp.ps1"
if ($ApplyDshMcp) {
    & $dshScript -AgentDir $AgentDir -ApplyToAgent
} else {
    & $dshScript -AgentDir $AgentDir
}

if ($InstallAutoStart) {
    & (Join-Path $RepoRoot "bridge\install-autostart.ps1")
    & (Join-Path $RepoRoot "scripts\install-dsh-watchdog-autostart.ps1") -StartNow
} elseif ($InstallDshWatchdog) {
    & (Join-Path $RepoRoot "scripts\install-dsh-watchdog-autostart.ps1") -StartNow
}

Write-Host ""
Write-Host "Setup complete! Next steps:" -ForegroundColor Green
Write-Host "  1. Edit config.local.json -> set 'gemini_pc_agent_dir' to your gemini-pc-agent folder."
Write-Host "  2. Run bridge\show_bridge.bat (or bridge\bridge_ctl.ps1 -Action start -Visible) to log in to ChatGPT & Gemini once."
Write-Host "  3. Save your active conversation tabs: powershell -File bridge\bridge_ctl.ps1 -Action save-tabs"
Write-Host "  4. Hide bridge browser to background: bridge\hide_bridge.bat"
Write-Host "  5. Enable DSH auto-reconnect watchdog (optional): powershell -File scripts\install-dsh-watchdog-autostart.ps1 -StartNow"
Write-Host "  6. Manual handshake refresh anytime: double-click refresh-dsh-handshake.cmd"
