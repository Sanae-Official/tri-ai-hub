param(
    [ValidateSet("start", "stop", "reset", "recycle", "rotate", "hide", "show", "status", "save-tabs")]
    [string]$Action = "status",
    [switch]$Visible,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

$BridgeDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $BridgeDir
$ProfileDir = Join-Path $BridgeDir "chrome-profile"
$ConfigPath = Join-Path $BridgeDir "bridge_config.json"
$ExampleConfigPath = Join-Path $BridgeDir "bridge_config.example.json"
$PokePy = Join-Path $BridgeDir "poke.py"

function Get-PythonExe {
    $candidates = @(
        (Join-Path $RepoRoot ".venv\Scripts\python.exe"),
        (Join-Path $BridgeDir ".venv\Scripts\python.exe")
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { return $c }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "Python not found. Run setup.ps1 first to create .venv."
}

if (-not (Test-Path $ProfileDir)) {
    New-Item -ItemType Directory -Path $ProfileDir -Force | Out-Null
}

function Load-Config {
    $path = if (Test-Path $ConfigPath) { $ConfigPath } elseif (Test-Path $ExampleConfigPath) { $ExampleConfigPath } else { $null }
    if ($path) {
        return (Get-Content -Raw -Encoding UTF8 $path | ConvertFrom-Json)
    }
    return [PSCustomObject]@{
        port = 9222
        hide_on_start = $true
        mailbox_path = "../mailbox/public_board.md"
        urls = @("https://chatgpt.com/", "https://gemini.google.com/app")
    }
}

function Get-ChromeExe {
    $cands = @(
        "C:\Program Files\Google\Chrome\Application\chrome.exe",
        "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    )
    $exe = $cands | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $exe) { throw "Chrome or Edge executable not found." }
    return $exe
}

function Get-BridgeChromePids {
    $procs = Get-CimInstance Win32_Process -Filter "Name='chrome.exe' OR Name='msedge.exe'" -ErrorAction SilentlyContinue
    $matched = @()
    $needle = $ProfileDir.ToLowerInvariant()
    foreach ($p in $procs) {
        if ($p.CommandLine -and $p.CommandLine.ToLowerInvariant().Contains($needle)) {
            $matched += [int]$p.ProcessId
        }
    }
    return $matched
}

$win32Code = @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public static class BridgeWin32 {
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

    [DllImport("user32.dll")]
    public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr hWnd);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

    public static int SetVisibilityForPids(int[] pids, bool show) {
        var pidSet = new HashSet<uint>();
        foreach (int p in pids) pidSet.Add((uint)p);
        int count = 0;
        EnumWindows((hWnd, lParam) => {
            uint pid;
            GetWindowThreadProcessId(hWnd, out pid);
            if (!pidSet.Contains(pid)) return true;
            var cls = new StringBuilder(128);
            GetClassName(hWnd, cls, cls.Capacity);
            if (cls.ToString() == "Chrome_WidgetWin_1") {
                ShowWindow(hWnd, show ? 9 : 0);
                if (show) SetForegroundWindow(hWnd);
                count++;
            }
            return true;
        }, IntPtr.Zero);
        return count;
    }
}
"@

if (-not ("BridgeWin32" -as [type])) {
    Add-Type -TypeDefinition $win32Code -Language CSharp
}

function Set-BridgeVisibility([bool]$Show) {
    $pids = Get-BridgeChromePids
    if ($pids.Count -eq 0) {
        Write-Output "NO_BRIDGE_CHROME_PROCESS"
        return 0
    }
    $n = [BridgeWin32]::SetVisibilityForPids([int[]]$pids, $Show)
    Write-Output ("WINDOW_" + $(if ($Show) { "SHOWN" } else { "HIDDEN" }) + " count=$n")
    return $n
}

function Stop-Bridge {
    $pids = Get-BridgeChromePids
    if ($pids.Count -eq 0) {
        Write-Output "STOP: already stopped."
        return
    }
    foreach ($procId in $pids) {
        Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Milliseconds 1200
    Write-Output "STOP: terminated $($pids.Count) bridge process(es)."
}

function Start-Bridge([bool]$ForceVisible) {
    $cfg = Load-Config
    $port = [int]$cfg.port
    $existing = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    if ($existing) {
        Write-Output "START: already listening on port $port (PID=$($existing[0].OwningProcess))."
        if (-not $ForceVisible -and $cfg.hide_on_start) {
            [void](Set-BridgeVisibility -Show $false)
        } elseif ($ForceVisible) {
            [void](Set-BridgeVisibility -Show $true)
        }
        return
    }

    $exe = Get-ChromeExe
    $urls = @($cfg.urls)
    if ($urls.Count -eq 0) {
        $urls = @("https://chatgpt.com/", "https://gemini.google.com/app")
    }
    $urlArgs = ($urls | ForEach-Object { "`"$_`"" }) -join " "
    $cmdLine = "`"$exe`" --remote-debugging-port=$port --user-data-dir=`"$ProfileDir`" --no-first-run --no-default-browser-check --disable-background-timer-throttling --disable-backgrounding-occluded-windows --disable-renderer-backgrounding $urlArgs"

    $res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmdLine }
    if ($res.ReturnValue -ne 0) {
        throw "Failed to launch detached Chrome (ReturnValue=$($res.ReturnValue))."
    }
    Write-Output "START: launched detached Chrome PID=$($res.ProcessId) on port $port."

    $deadline = (Get-Date).AddSeconds(15)
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
        if ($conn) { $ready = $true; break }
        Start-Sleep -Milliseconds 400
    }
    if (-not $ready) {
        Write-Output "WARN: port $port not listening after 15s."
        return
    }

    if (-not $ForceVisible -and $cfg.hide_on_start) {
        for ($i = 0; $i -lt 10; $i++) {
            Start-Sleep -Milliseconds 300
            $n = Set-BridgeVisibility -Show $false
            if ($n -gt 0) { break }
        }
    }
}

function Get-BridgeStatus {
    $env:PYTHONIOENCODING = "utf-8"
    $py = Get-PythonExe
    & $py $PokePy status
}

function Save-CurrentTabs {
    $env:PYTHONIOENCODING = "utf-8"
    $py = Get-PythonExe
    $raw = & $py $PokePy status
    $obj = $raw | ConvertFrom-Json
    if (-not $obj.ok) {
        throw "Bridge is not running; cannot save tabs."
    }
    $urls = @()
    foreach ($t in $obj.tabs) {
        if ($t.target -eq "chatgpt" -or $t.target -eq "gemini") {
            $urls += $t.url
        }
    }
    if ($urls.Count -eq 0) {
        throw "No chatgpt/gemini tabs found to save."
    }
    $cfg = Load-Config
    $cfg.urls = $urls
    $cfg | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 $ConfigPath
    Write-Output "SAVED_TABS: $($urls -join ', ')"
}

function Recycle-Bridge([bool]$ForceVisible, [bool]$ForceRecycle) {
    $cfg = Load-Config
    $port = [int]$cfg.port
    $existing = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue

    if ($existing -and -not $ForceRecycle) {
        try {
            $env:PYTHONIOENCODING = "utf-8"
            $py = Get-PythonExe
            $raw = & $py $PokePy check-idle
            $obj = $raw | ConvertFrom-Json
            if ($obj -and $obj.ok -and (-not $obj.idle)) {
                Write-Output "RECYCLE: skipped because a bridge conversation is currently generating a reply (pass -Force to override)."
                return
            }
        } catch {
            Write-Output "RECYCLE: idle check warning ($_); proceeding with recycle."
        }
    }

    # Only persist specific conversation URLs (/c/... or /app/<id>); never overwrite locked sessions with generic homepages
    if ($existing -and (Test-Path $ConfigPath)) {
        try {
            $env:PYTHONIOENCODING = "utf-8"
            $py = Get-PythonExe
            $stRaw = & $py $PokePy status
            $stObj = $stRaw | ConvertFrom-Json
            if ($stObj -and $stObj.ok -and $stObj.tabs) {
                $specific = @()
                foreach ($t in $stObj.tabs) {
                    if (($t.target -eq "chatgpt" -and $t.url -match "/c/") -or ($t.target -eq "gemini" -and $t.url -match "/app/[^/?#]+")) {
                        $specific += $t.url
                    }
                }
                if ($specific.Count -ge 2) {
                    $cfg.urls = $specific
                    $cfg | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 $ConfigPath
                }
            }
        } catch {}
    }

    Stop-Bridge
    Start-Bridge -ForceVisible $ForceVisible
    Write-Output "RECYCLE: recycled bridge Chrome memory while preserving existing conversation URLs."
    Get-BridgeStatus
}

function Rotate-Bridge([bool]$ForceVisible, [bool]$ForceRotate) {
    $cfg = Load-Config
    $port = [int]$cfg.port
    $existing = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue

    if ($existing -and -not $ForceRotate) {
        try {
            $env:PYTHONIOENCODING = "utf-8"
            $py = Get-PythonExe
            $raw = & $py $PokePy check-idle
            $obj = $raw | ConvertFrom-Json
            if ($obj -and $obj.ok -and (-not $obj.idle)) {
                Write-Output "ROTATE: skipped because a bridge conversation is currently generating a reply (pass -Force to override)."
                return
            }
        } catch {
            Write-Output "ROTATE: idle check warning ($_); proceeding with recycle."
        }
    }

    $freshUrls = @()
    if ($cfg.PSObject.Properties.Name -contains "fresh_urls" -and $cfg.fresh_urls -and @($cfg.fresh_urls).Count -gt 0) {
        $freshUrls = @($cfg.fresh_urls)
    } else {
        $freshUrls = @("https://chatgpt.com/", "https://gemini.google.com/app")
    }

    if (Test-Path $ConfigPath) {
        $cfg.urls = $freshUrls
        $cfg | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 $ConfigPath
    }

    Stop-Bridge
    Start-Bridge -ForceVisible $ForceVisible
    Write-Output ("ROTATE: recycled old bridge Chrome and started fresh conversations (" + ($freshUrls -join ", ") + ").")
    Get-BridgeStatus
}

switch ($Action) {
    "start"     { Start-Bridge -ForceVisible ([bool]$Visible); Get-BridgeStatus }
    "stop"      { Stop-Bridge }
    "reset"     { Stop-Bridge; Start-Bridge -ForceVisible ([bool]$Visible); Get-BridgeStatus }
    "recycle"   { Recycle-Bridge -ForceVisible ([bool]$Visible) -ForceRecycle ([bool]$Force) }
    "rotate"    { Rotate-Bridge -ForceVisible ([bool]$Visible) -ForceRotate ([bool]$Force) }
    "hide"      { [void](Set-BridgeVisibility -Show $false) }
    "show"      { [void](Set-BridgeVisibility -Show $true) }
    "status"    { Get-BridgeStatus }
    "save-tabs" { Save-CurrentTabs }
}
