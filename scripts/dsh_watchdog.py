from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wintypes
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from refresh_handshake import load_config, probe_agent_local, probe_dsh  # noqa: E402

LOG_DIR = REPO_ROOT / "logs"
LOG_FILE = LOG_DIR / "dsh_watchdog.log"
PID_FILE = LOG_DIR / "dsh_watchdog.pid"
MAX_LOG_BYTES = 512 * 1024
CREATE_NO_WINDOW = 0x08000000


def log(msg: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if LOG_FILE.exists() and LOG_FILE.stat().st_size > MAX_LOG_BYTES:
        try:
            tail = LOG_FILE.read_bytes()[-MAX_LOG_BYTES // 2 :]
            LOG_FILE.write_bytes(tail)
        except OSError:
            pass
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    try:
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass
    if sys.stdout and not getattr(sys.stdout, "closed", False):
        try:
            sys.stdout.write(line)
            sys.stdout.flush()
        except Exception:
            pass


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_single_instance() -> bool:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if PID_FILE.is_file():
        try:
            old_pid = int(PID_FILE.read_text(encoding="utf-8").strip())
            if old_pid != os.getpid() and is_pid_alive(old_pid):
                return False
        except Exception:
            pass
    try:
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass
    return True


def release_single_instance() -> None:
    try:
        if PID_FILE.is_file() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
            PID_FILE.unlink()
    except OSError:
        pass


def get_listening_pid_for_port(port: int) -> int | None:
    """Return the PID listening on the given TCP IPv4 port on Windows without spawning subprocesses."""
    if os.name != "nt" or port <= 0:
        return None
    try:
        AF_INET = 2
        TCP_TABLE_OWNER_PID_LISTENER = 3

        class MIB_TCPROW_OWNER_PID(ctypes.Structure):
            _fields_ = [
                ("dwState", wintypes.DWORD),
                ("dwLocalAddr", wintypes.DWORD),
                ("dwLocalPort", wintypes.DWORD),
                ("dwRemoteAddr", wintypes.DWORD),
                ("dwRemotePort", wintypes.DWORD),
                ("dwOwningPid", wintypes.DWORD),
            ]

        iphlpapi = ctypes.windll.iphlpapi
        size = wintypes.DWORD(0)
        iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
        if size.value == 0:
            return None
        buf = ctypes.create_string_buffer(size.value)
        ret = iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
        if ret != 0:
            return None
        num_entries = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD)).contents.value
        row_size = ctypes.sizeof(MIB_TCPROW_OWNER_PID)
        offset = ctypes.sizeof(wintypes.DWORD)
        for i in range(num_entries):
            row = MIB_TCPROW_OWNER_PID.from_buffer_copy(buf, offset + i * row_size)
            local_port = socket.ntohs(row.dwLocalPort & 0xFFFF)
            if local_port == port:
                return int(row.dwOwningPid)
    except Exception:
        return None
    return None


def scan_agent_log_for_dsh_error(err_log: Path, last_offset: int) -> tuple[bool, int]:
    """Check newly appended bytes of gemini-pc-agent server.err.log for dsh-as-mcp fetch failures."""
    if not err_log.is_file():
        return False, 0
    try:
        size = err_log.stat().st_size
        if size < last_offset:
            last_offset = 0
        if size == last_offset:
            return False, size
        with err_log.open("rb") as fh:
            fh.seek(last_offset)
            chunk = fh.read(min(size - last_offset, 256 * 1024))
        text = chunk.decode("utf-8", errors="ignore")
        hit = "[dsh-as-mcp] request failed:" in text
        return hit, size
    except OSError:
        return False, last_offset


def agent_log_activity(agent_dir: Path) -> int:
    """Total byte size of the agent logs.

    Used as a cheap liveness signal: while the agent keeps writing, a restart
    would very likely cut an in-flight Gemini <-> DSH MCP call in half.
    """
    total = 0
    for name in ("server.log", "server.err.log"):
        try:
            total += (agent_dir / "logs" / name).stat().st_size
        except OSError:
            pass
    return total


def refresh_agent_handshake(agent_dir: Path, start_mode: str, admin_url: str) -> tuple[bool, str]:
    start_ps1 = agent_dir / "start.ps1"
    if not start_ps1.is_file():
        return False, f"start.ps1 not found at {start_ps1}"
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-WindowStyle",
        "Hidden",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(start_ps1),
        "-Mode",
        start_mode,
    ]
    creationflags = CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        res = subprocess.run(
            cmd,
            cwd=str(agent_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            timeout=60,
        )
    except Exception as exc:
        return False, f"failed to launch start.ps1: {exc}"

    ok, info = probe_agent_local(admin_url, timeout_sec=12.0)
    if ok:
        return True, f"restarted (exit={res.returncode}, admin={info})"
    return False, f"restart finished (exit={res.returncode}) but admin probe failed: {info}"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Tri-AI Hub DSH <-> PC Agent Auto-Reconnect Watchdog")
    parser.add_argument("--interval", type=float, default=None, help="Polling interval in seconds (default: 15)")
    parser.add_argument("--cooldown", type=float, default=None, help="Minimum seconds between refreshes (default: 90)")
    parser.add_argument(
        "--quiet-sec",
        type=float,
        default=None,
        help="Only restart the agent after its logs have been idle this long (default: 20, 0 disables)",
    )
    parser.add_argument(
        "--max-defer-sec",
        type=float,
        default=None,
        help="Stop deferring and restart anyway after this many seconds (default: 300)",
    )
    parser.add_argument("--once", action="store_true", help="Run a single status probe and exit")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cfg = load_config()
    agent_dir = Path(os.environ.get("GEMINI_PC_AGENT_DIR") or cfg.get("gemini_pc_agent_dir") or "")
    start_mode = str(os.environ.get("GEMINI_PC_AGENT_MODE") or cfg.get("agent_start_mode") or "tailscale")
    admin_url = str(os.environ.get("GEMINI_PC_AGENT_ADMIN_URL") or cfg.get("agent_admin_url") or "http://127.0.0.1:8768/")
    dsh_url = str(os.environ.get("DSH_AS_MCP_URL") or cfg.get("dsh_mcp_url") or "http://127.0.0.1:8790/mcp")
    interval = float(args.interval if args.interval is not None else cfg.get("dsh_watchdog_interval_sec", 15))
    cooldown = float(args.cooldown if args.cooldown is not None else cfg.get("dsh_watchdog_cooldown_sec", 90))
    quiet_sec = float(args.quiet_sec if args.quiet_sec is not None else cfg.get("dsh_watchdog_quiet_sec", 20))
    max_defer = float(
        args.max_defer_sec if args.max_defer_sec is not None else cfg.get("dsh_watchdog_max_defer_sec", 300)
    )
    interval = max(5.0, interval)
    cooldown = max(20.0, cooldown)
    quiet_sec = max(0.0, quiet_sec)
    max_defer = max(quiet_sec, max_defer)

    parsed_dsh = urlparse(dsh_url)
    dsh_port = parsed_dsh.port or (443 if parsed_dsh.scheme == "https" else 80)
    err_log = agent_dir / "logs" / "server.err.log"

    if args.once:
        dsh_ok, dsh_info = probe_dsh(dsh_url, timeout_sec=3.0)
        ag_ok, ag_info = probe_agent_local(admin_url, timeout_sec=3.0)
        dsh_pid = get_listening_pid_for_port(dsh_port)
        summary = {
            "dsh_url": dsh_url,
            "dsh_online": dsh_ok,
            "dsh_info": dsh_info,
            "dsh_port_pid": dsh_pid,
            "agent_dir": str(agent_dir),
            "agent_online": ag_ok,
            "agent_info": ag_info,
            "agent_log_bytes": agent_log_activity(agent_dir),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if (dsh_ok and ag_ok) else 1

    if not acquire_single_instance():
        log("another dsh_watchdog instance is already running; exiting")
        return 0

    try:
        log(
            f"dsh_watchdog started (dsh={dsh_url}, port={dsh_port}, "
            f"interval={interval:.0f}s, cooldown={cooldown:.0f}s, quiet={quiet_sec:.0f}s, mode={start_mode})"
        )
        prev_online, dsh_info = probe_dsh(dsh_url, timeout_sec=3.0)
        prev_pid = get_listening_pid_for_port(dsh_port) if prev_online else None
        log_offset = err_log.stat().st_size if err_log.is_file() else 0
        prev_activity = agent_log_activity(agent_dir)
        last_activity_ts = time.time()
        last_refresh_ts = 0.0
        log(f"initial state: dsh_online={prev_online} ({dsh_info}), dsh_pid={prev_pid}")
        pending_reason: str | None = None
        pending_since = 0.0

        while True:
            time.sleep(interval)
            cur_online, cur_info = probe_dsh(dsh_url, timeout_sec=3.0)
            cur_pid = get_listening_pid_for_port(dsh_port) if cur_online else None
            dsh_err_hit, log_offset = scan_agent_log_for_dsh_error(err_log, log_offset)
            cur_activity = agent_log_activity(agent_dir)
            if cur_activity != prev_activity:
                prev_activity = cur_activity
                last_activity_ts = time.time()

            reason = None
            if not prev_online and cur_online:
                reason = f"DSH recovered online ({cur_info}, pid={cur_pid})"
            elif prev_online and cur_online and prev_pid and cur_pid and cur_pid != prev_pid:
                reason = f"DSH listener PID changed ({prev_pid} -> {cur_pid})"
            elif cur_online and dsh_err_hit:
                reason = "detected [dsh-as-mcp] request failed in server.err.log while DSH is online"

            if prev_online and not cur_online:
                log(f"DSH went offline ({cur_info}); waiting for recovery")

            if reason and pending_reason is None:
                pending_reason, pending_since = reason, time.time()
                log(f"handshake refresh requested: {reason}")

            if pending_reason is not None:
                now = time.time()
                idle_for = now - last_activity_ts
                waited = now - pending_since
                elapsed = now - last_refresh_ts
                if elapsed < cooldown:
                    log(f"dropping refresh ({pending_reason}) due to cooldown ({elapsed:.0f}s < {cooldown:.0f}s)")
                    pending_reason = None
                elif quiet_sec > 0 and idle_for < quiet_sec and waited < max_defer:
                    # The agent is still writing logs, so a Gemini <-> DSH call is
                    # probably in flight; restarting now would cut it in half.
                    log(
                        f"deferring refresh ({pending_reason}): agent logs active {idle_for:.0f}s ago, "
                        f"quiet window {quiet_sec:.0f}s, deferred {waited:.0f}s/{max_defer:.0f}s"
                    )
                else:
                    if quiet_sec > 0 and idle_for < quiet_sec:
                        log(f"defer budget exhausted after {waited:.0f}s; refreshing anyway ({pending_reason})")
                    log(f"triggering silent handshake refresh: {pending_reason}")
                    ok, msg = refresh_agent_handshake(agent_dir, start_mode, admin_url)
                    pending_reason = None
                    last_refresh_ts = time.time()
                    last_activity_ts = time.time()
                    prev_activity = agent_log_activity(agent_dir)
                    if err_log.is_file():
                        log_offset = err_log.stat().st_size
                    log(f"refresh result: {'OK' if ok else 'FAIL'} - {msg}")

            prev_online = cur_online
            prev_pid = cur_pid
    except KeyboardInterrupt:
        log("dsh_watchdog stopped by user")
        return 0
    finally:
        release_single_instance()


if __name__ == "__main__":
    raise SystemExit(main())
