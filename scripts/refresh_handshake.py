from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_CONFIG = REPO_ROOT / "config.local.json"
EXAMPLE_CONFIG = REPO_ROOT / "config.example.json"


def load_config() -> dict:
    for path in (LOCAL_CONFIG, EXAMPLE_CONFIG):
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception:
                pass
    return {}


def probe_dsh(dsh_url: str, timeout_sec: float = 12.0) -> tuple[bool, str]:
    """Send a standard MCP initialize probe to verify DSH MCP is listening."""
    payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "tri-ai-refresh-handshake", "version": "1.0"},
            },
        }
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    deadline = time.time() + timeout_sec
    last_err = "unknown"
    while time.time() < deadline:
        try:
            req = urllib.request.Request(dsh_url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=4) as resp:
                sid = resp.headers.get("Mcp-Session-Id") or ""
                body = resp.read().decode("utf-8", errors="ignore")
                if "serverInfo" in body or "protocolVersion" in body or resp.status == 200:
                    return True, f"HTTP {resp.status} (session={sid[:12] or 'ok'})"
        except urllib.error.HTTPError as he:
            if he.code in (401, 403):
                return True, f"HTTP {he.code} (online, Bearer auth enabled)"
            last_err = f"HTTP {he.code}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(1.0)
    return False, last_err


def probe_agent_local(admin_url: str, timeout_sec: float = 10.0) -> tuple[bool, str]:
    """Verify local gemini-pc-agent admin port is listening."""
    deadline = time.time() + timeout_sec
    last_err = "not listening"
    while time.time() < deadline:
        try:
            req = urllib.request.Request(admin_url, method="GET")
            with urllib.request.urlopen(req, timeout=3) as resp:
                return True, f"HTTP {resp.status}"
        except urllib.error.HTTPError as he:
            return True, f"HTTP {he.code} (listening)"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.8)
    return False, last_err


def main() -> int:
    cfg = load_config()
    agent_dir = Path(os.environ.get("GEMINI_PC_AGENT_DIR") or cfg.get("gemini_pc_agent_dir") or "")
    start_mode = str(os.environ.get("GEMINI_PC_AGENT_MODE") or cfg.get("agent_start_mode") or "tailscale")
    admin_url = str(os.environ.get("GEMINI_PC_AGENT_ADMIN_URL") or cfg.get("agent_admin_url") or "http://127.0.0.1:8768/")
    dsh_url = str(os.environ.get("DSH_AS_MCP_URL") or cfg.get("dsh_mcp_url") or "http://127.0.0.1:8790/mcp")
    start_ps1 = agent_dir / "start.ps1"

    print("==============================================")
    print("  Tri-AI Hub: Refresh DSH <-> PC Agent Handshake")
    print("==============================================")
    print()

    print(f"[1/3] Probing DSH MCP ({dsh_url})...")
    dsh_ok, dsh_info = probe_dsh(dsh_url, timeout_sec=12.0)
    if dsh_ok:
        print(f"      [OK] DSH ready: {dsh_info}")
    else:
        print(f"      [WARN] DSH not detected ({dsh_info})")
        print("      Hint: Start DeepSeek Harness first, then re-run this script.")

    print()
    print(f"[2/3] Restarting gemini-pc-agent ({agent_dir})...")
    if not start_ps1.is_file():
        print(f"      [ERR] start.ps1 not found at: {start_ps1}")
        print("      Please set 'gemini_pc_agent_dir' in config.local.json (or run setup.ps1).")
        return 1

    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(start_ps1),
        "-Mode",
        start_mode,
    ]
    res = subprocess.run(cmd, cwd=str(agent_dir))
    if res.returncode != 0:
        print(f"      [WARN] start.ps1 exited with code {res.returncode}, verifying services...")

    print()
    print("[3/3] Verifying local PC Agent & DSH MCP status...")
    ag_ok, ag_info = probe_agent_local(admin_url, timeout_sec=10.0)
    dsh_ok2, dsh_info2 = probe_dsh(dsh_url, timeout_sec=5.0)
    print(f"      PC Agent : {'[OK] ' + ag_info if ag_ok else '[FAIL] ' + ag_info}")
    print(f"      DSH MCP  : {'[OK] ' + dsh_info2 if dsh_ok2 else '[FAIL] ' + dsh_info2}")

    print()
    if ag_ok and dsh_ok2:
        print("  >>> Handshake refreshed! If Gemini Web does not reconnect automatically,")
        print("      press F5 or toggle the custom MCP app once.")
        return 0
    print("  >>> Some services are not ready. Check DSH or gemini-pc-agent logs\\watchdog.log.")
    return 1


if __name__ == "__main__":
    rc = main()
    print()
    # Only pause for a human double-clicking the .cmd; never block when invoked
    # from automation, a scheduler, or a pipe.
    if sys.stdin is not None and sys.stdin.isatty():
        try:
            input("Press Enter to close...")
        except (EOFError, KeyboardInterrupt):
            pass
    raise SystemExit(rc)
