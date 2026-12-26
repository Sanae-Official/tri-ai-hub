param(
    [string]$AgentDir = "",
    [string]$DshUrl = "http://127.0.0.1:8790/mcp",
    [string]$DshMcpScript = "",
    [switch]$ApplyToAgent
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$LocalCfgPath = Join-Path $RepoRoot "config.local.json"
$OutPath = Join-Path $ScriptDir "mcp_servers.json"

$ConfiguredMcpScript = ""
if (-not $AgentDir -and (Test-Path $LocalCfgPath)) {
    try {
        $cfg = Get-Content -Raw -Encoding UTF8 $LocalCfgPath | ConvertFrom-Json
        if ($cfg.gemini_pc_agent_dir) { $AgentDir = [string]$cfg.gemini_pc_agent_dir }
        if ($cfg.dsh_mcp_url) { $DshUrl = [string]$cfg.dsh_mcp_url }
        if ($cfg.dsh_as_mcp_script) { $ConfiguredMcpScript = [string]$cfg.dsh_as_mcp_script }
    } catch {}
}

function Resolve-NodeExe {
    $cmd = Get-Command node -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($c in @(
            "C:\Program Files\nodejs\node.exe",
            "C:\Program Files (x86)\nodejs\node.exe",
            (Join-Path $env:LOCALAPPDATA "Programs\nodejs\node.exe")
        )) {
        if ($c -and (Test-Path -LiteralPath $c)) { return $c }
    }
    return ""
}

function Resolve-DshMcpScript {
    # Priority: explicit -DshMcpScript > DSH_AS_MCP_STDIO env > config.local.json > auto-detect.
    foreach ($candidate in @($DshMcpScript, $env:DSH_AS_MCP_STDIO, $ConfiguredMcpScript)) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) { return (Resolve-Path -LiteralPath $candidate).Path }
    }

    $candidates = @()
    $profilesRoot = Join-Path $env:USERPROFILE ".dsh\profiles"
    if (Test-Path -LiteralPath $profilesRoot) {
        $candidates += @(Get-ChildItem -LiteralPath $profilesRoot -Directory -ErrorAction SilentlyContinue |
            ForEach-Object { Join-Path $_.FullName "node_modules\dsh-as-mcp\bin\mcp-stdio.mjs" })
    }
    if ($env:APPDATA) {
        $candidates += (Join-Path $env:APPDATA "npm\node_modules\dsh-as-mcp\bin\mcp-stdio.mjs")
    }
    $npmCmd = Get-Command npm -ErrorAction SilentlyContinue
    if ($npmCmd) {
        try {
            $npmRoot = (& $npmCmd.Source root -g 2>$null | Select-Object -First 1)
            if ($npmRoot) {
                $candidates += (Join-Path $npmRoot.Trim() "dsh-as-mcp\bin\mcp-stdio.mjs")
                $candidates += (Join-Path $npmRoot.Trim() "dsh-as-mcp\mcp-stdio.mjs")
            }
        } catch {}
    }
    $candidates += (Join-Path $env:USERPROFILE ".dsh\profiles\desktop\node_modules\dsh-as-mcp\bin\mcp-stdio.mjs")

    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) { return (Resolve-Path -LiteralPath $c).Path }
    }
    return ""
}

$nodeExe = Resolve-NodeExe
if (-not $nodeExe) {
    throw "node.exe not found. Please install Node.js first."
}

$dshMjs = Resolve-DshMcpScript
if ($dshMjs) {
    Write-Output "Resolved dsh-as-mcp entry: $dshMjs"
} else {
    $dshMjs = Join-Path $env:USERPROFILE ".dsh\profiles\desktop\node_modules\dsh-as-mcp\bin\mcp-stdio.mjs"
    Write-Warning "dsh-as-mcp not found (looked in every ~/.dsh/profiles/*/node_modules and the global npm root)."
    Write-Warning "Install it (npm i -g dsh-as-mcp), or pass -DshMcpScript <path>, or set DSH_AS_MCP_STDIO."
    Write-Warning "Generating the config with a placeholder path: $dshMjs"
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
