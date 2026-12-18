param(
    [string]$AgentDir = "",
    [string]$DshUrl = "http://127.0.0.1:8790/mcp",
    [switch]$ApplyToAgent
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$LocalCfgPath = Join-Path $RepoRoot "config.local.json"
$OutPath = Join-Path $ScriptDir "mcp_servers.json"

if (-not $AgentDir -and (Test-Path $LocalCfgPath)) {
    try {
        $cfg = Get-Content -Raw -Encoding UTF8 $LocalCfgPath | ConvertFrom-Json
        if ($cfg.gemini_pc_agent_dir) { $AgentDir = [string]$cfg.gemini_pc_agent_dir }
        if ($cfg.dsh_mcp_url) { $DshUrl = [string]$cfg.dsh_mcp_url }
    } catch {}
}

$nodeCmd = Get-Command node -ErrorAction SilentlyContinue
$nodeExe = if ($nodeCmd) { $nodeCmd.Source } elseif (Test-Path "C:\Program Files\nodejs\node.exe") { "C:\Program Files\nodejs\node.exe" } else { "" }
if (-not $nodeExe) {
    throw "node.exe not found. Please install Node.js first."
}

$dshMjs = Join-Path $env:USERPROFILE ".dsh\profiles\desktop\node_modules\dsh-as-mcp\bin\mcp-stdio.mjs"
if (-not (Test-Path $dshMjs)) {
    Write-Warning "DSH mcp-stdio.mjs not found at default path: $dshMjs"
    Write-Warning "Generating template anyway; update the path after installing DeepSeek Harness (dsh-as-mcp)."
}

$payload = [ordered]@{
    servers = @(
        [ordered]@{
            id        = "dsh"
            name      = "DSH as MCP"
            transport = "stdio"
            command   = $nodeExe
            args      = @($dshMjs)
            url       = ""
            headers   = @{}
            env       = [ordered]@{
                DSH_AS_MCP_URL = $DshUrl
            }
            enabled   = $true
        }
    )
}

$jsonText = $payload | ConvertTo-Json -Depth 6
[System.IO.File]::WriteAllText($OutPath, $jsonText, [System.Text.UTF8Encoding]::new($false))
Write-Output "Generated: $OutPath"

if ($ApplyToAgent) {
    if (-not $AgentDir -or -not (Test-Path $AgentDir)) {
        Write-Warning "AgentDir not found ($AgentDir); skipped copying to gemini-pc-agent."
        exit 0
    }
    $target = Join-Path $AgentDir "mcp_servers.json"
    if (Test-Path $target) {
        $bak = "$target.bak-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
        Copy-Item $target $bak -Force
        Write-Output "Backed up existing mcp_servers.json -> $bak"
    }
    Copy-Item $OutPath $target -Force
    Write-Output "Applied DSH MCP config -> $target"
}
