from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

BRIDGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BRIDGE_DIR.parent
DEFAULT_CONFIG_PATH = BRIDGE_DIR / "bridge_config.json"
DEFAULT_MAILBOX_PATH = REPO_ROOT / "mailbox" / "public_board.md"

TARGET_SPECS: dict[str, dict[str, Any]] = {
    "chatgpt": {
        "display": "ChatGPT",
        "host_hints": ["chatgpt.com", "chat.openai.com"],
        "input_selectors": [
            "#prompt-textarea",
            'div[id="prompt-textarea"][contenteditable="true"]',
            'div.ProseMirror[contenteditable="true"]',
            'textarea[data-id="root"]',
        ],
        "send_selectors": [
            'button[data-testid="send-button"]',
            'button[aria-label*="Send" i]',
            'button[aria-label*="发送"]',
        ],
        "busy_selectors": [
            'button[data-testid="stop-button"]',
            'button[aria-label*="Stop" i]',
            'button[aria-label*="停止"]',
        ],
    },
    "gemini": {
        "display": "Gemini",
        "host_hints": ["gemini.google.com"],
        "input_selectors": [
            'div.ql-editor[contenteditable="true"]',
            'rich-textarea div[contenteditable="true"]',
            'div[role="textbox"][contenteditable="true"]',
        ],
        "send_selectors": [
            "button.send-button",
            'button[aria-label*="Send" i]',
            'button[aria-label*="发送"]',
        ],
        "busy_selectors": [
            'button[aria-label*="Stop" i]',
            'button[aria-label*="停止"]',
        ],
    },
}


def load_bridge_config() -> dict[str, Any]:
    if DEFAULT_CONFIG_PATH.is_file():
        try:
            return json.loads(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8-sig"))
        except Exception:
            pass
    return {"port": 9222, "mailbox_path": str(DEFAULT_MAILBOX_PATH)}


def resolve_mailbox_path(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    cfg = load_bridge_config()
    raw = str(cfg.get("mailbox_path") or "").strip()
    if not raw:
        return DEFAULT_MAILBOX_PATH
    p = Path(raw)
    return p.resolve() if p.is_absolute() else (BRIDGE_DIR / p).resolve()


def detect_target(url: str) -> str:
    low = (url or "").lower()
    for name, spec in TARGET_SPECS.items():
        if any(h in low for h in spec["host_hints"]):
            return name
    return "other"


def collect_pages(browser) -> list[Page]:
    pages: list[Page] = []
    for ctx in browser.contexts:
        for p in ctx.pages:
            pages.append(p)
    return pages


def find_first_visible(page: Page, selectors: list[str], timeout_ms: int = 1500):
    for sel in selectors:
        loc = page.locator(sel).first
        try:
            if loc.count() > 0 and loc.is_visible(timeout=timeout_ms):
                return loc, sel
        except Exception:
            continue
    return None, None


def append_mailbox_message(mailbox_path: Path, sender: str, receiver: str, subject: str, body: str) -> int:
    mailbox_path.parent.mkdir(parents=True, exist_ok=True)
    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    block = (
        f"\n\n---\n\n"
        f"### [{now_str}] {sender} -> {receiver} | {subject}\n"
        f"- **Status**: `PENDING`\n"
        f"- **Message**: {body}\n"
        f"- **Mailbox**: `{mailbox_path}`\n"
    )
    with mailbox_path.open("a", encoding="utf-8") as f:
        f.write(block)
    return mailbox_path.stat().st_size


BLOCK_SEPARATOR = "\n---\n"
BLOCK_HEADER_RE = re.compile(r"^###\s*\[[^\]]*\]\s*\S.*->", re.MULTILINE)


def split_mailbox_blocks(text: str) -> list[str]:
    """Split raw mailbox text into individual message blocks."""
    normalized = text.replace("\r\n", "\n")
    return [chunk.strip() for chunk in normalized.split(BLOCK_SEPARATOR) if chunk.strip()]


def is_complete_message_block(block: str) -> bool:
    """A block only counts once its header and body are both fully written."""
    return bool(BLOCK_HEADER_RE.search(block)) and "**Message**" in block


def wait_for_mailbox_reply(mailbox_path: Path, baseline_size: int, timeout_sec: int, poll_sec: float = 2.0) -> dict[str, Any]:
    """Poll for a complete message block appended after ``baseline_size``.

    Raw byte growth alone is a poor signal: any writer (or a half-flushed
    append) can trip it, and a multi-byte UTF-8 character split across the
    baseline offset decodes to garbage. So we only report a reply once a full
    block (``### [ts] A -> B | subject`` + ``- **Message**: ...``) is visible.
    """
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if mailbox_path.exists():
            cur_size = mailbox_path.stat().st_size
            if cur_size != baseline_size:
                raw = mailbox_path.read_bytes()
                if cur_size > baseline_size:
                    new_text = raw[baseline_size:].decode("utf-8", errors="replace")
                else:
                    # Mailbox was truncated or rewritten; fall back to the whole file.
                    new_text = raw.decode("utf-8", errors="replace")
                for block in reversed(split_mailbox_blocks(new_text)):
                    if is_complete_message_block(block):
                        return {"received": True, "reply_text": block, "new_size": cur_size}
        time.sleep(poll_sec)
    return {
        "received": False,
        "reply_text": "",
        "new_size": mailbox_path.stat().st_size if mailbox_path.exists() else 0,
    }


def make_cdp_endpoint(host: str, port: int) -> str:
    return f"http://{host}:{port}"


def cmd_status(host: str, port: int) -> dict[str, Any]:
    endpoint = make_cdp_endpoint(host, port)
    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(endpoint, timeout=5000)
        except Exception as e:
            return {"ok": False, "endpoint": endpoint, "error": f"Failed to connect to CDP browser: {e}"}
        tabs = []
        for idx, page in enumerate(collect_pages(browser)):
            url = page.url
            try:
                title = page.title()
            except Exception:
                title = ""
            tabs.append({"index": idx, "target": detect_target(url), "title": title, "url": url})
        return {"ok": True, "endpoint": endpoint, "tab_count": len(tabs), "tabs": tabs}


def cmd_check_idle(host: str, port: int) -> dict[str, Any]:
    endpoint = make_cdp_endpoint(host, port)
    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(endpoint, timeout=5000)
        except Exception as e:
            return {"ok": False, "idle": True, "endpoint": endpoint, "error": f"Failed to connect to CDP browser: {e}"}

        busy_tabs = []
        checked = 0
        for idx, page in enumerate(collect_pages(browser)):
            target = detect_target(page.url)
            if target not in TARGET_SPECS:
                continue
            checked += 1
            busy_loc, busy_sel = find_first_visible(page, TARGET_SPECS[target]["busy_selectors"], timeout_ms=400)
            if busy_loc is not None:
                busy_tabs.append({"index": idx, "target": target, "url": page.url, "selector": busy_sel})

        return {
            "ok": True,
            "idle": len(busy_tabs) == 0,
            "checked_tabs": checked,
            "busy_tabs": busy_tabs,
        }


def cmd_close(host: str, port: int) -> dict[str, Any]:
    """Ask the bridge browser to shut itself down over CDP (graceful, keeps cookies)."""
    endpoint = make_cdp_endpoint(host, port)
    playwright = sync_playwright().start()
    try:
        try:
            browser = playwright.chromium.connect_over_cdp(endpoint, timeout=5000)
        except Exception as e:
            return {
                "ok": True,
                "endpoint": endpoint,
                "already_closed": True,
                "note": f"Nothing to close: {e}",
            }
        try:
            browser.close()
            return {"ok": True, "endpoint": endpoint, "closed": True}
        except Exception as e:
            return {"ok": False, "endpoint": endpoint, "error": f"Failed to close bridge browser: {e}"}
    finally:
        try:
            playwright.stop()
        except Exception:
            pass


def cmd_rotate(args: argparse.Namespace) -> dict[str, Any]:
    endpoint = make_cdp_endpoint(args.host, args.port)
    default_fresh = {
        "chatgpt": "https://chatgpt.com/",
        "gemini": "https://gemini.google.com/app",
    }
    targets = ["chatgpt", "gemini"] if args.target == "all" else [args.target]

    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(endpoint, timeout=5000)
        except Exception as e:
            return {"ok": False, "endpoint": endpoint, "error": f"Failed to connect to CDP browser: {e}"}

        if not browser.contexts:
            return {"ok": False, "endpoint": endpoint, "error": "No browser context available."}
        ctx = browser.contexts[0]
        old_pages = collect_pages(browser)

        if not args.force:
            busy_tabs = []
            for page in old_pages:
                t = detect_target(page.url)
                if t in targets:
                    busy_loc, busy_sel = find_first_visible(page, TARGET_SPECS[t]["busy_selectors"], timeout_ms=400)
                    if busy_loc is not None:
                        busy_tabs.append({"target": t, "url": page.url, "selector": busy_sel})
            if busy_tabs:
                return {
                    "ok": False,
                    "busy": True,
                    "busy_tabs": busy_tabs,
                    "error": "One or more target tabs are currently generating a reply (skipped; retry later or pass --force).",
                }

        opened = []
        new_pages: list[Page] = []
        for t in targets:
            fresh_url = default_fresh[t]
            new_page = ctx.new_page()
            try:
                new_page.goto(fresh_url, wait_until="domcontentloaded", timeout=20000)
            except Exception:
                pass
            new_pages.append(new_page)
            opened.append({"target": t, "url": new_page.url})

        closed_count = 0
        for page in old_pages:
            t = detect_target(page.url)
            # Only rotate the tabs we actually replaced; never touch unrelated tabs.
            if t in targets:
                try:
                    page.close()
                    closed_count += 1
                except Exception:
                    pass

        return {
            "ok": True,
            "rotated_targets": targets,
            "opened": opened,
            "closed_old_tabs": closed_count,
        }


def cmd_poke(args: argparse.Namespace) -> dict[str, Any]:
    spec = TARGET_SPECS[args.target]
    endpoint = make_cdp_endpoint(args.host, args.port)
    mailbox_path = resolve_mailbox_path(args.mailbox)
    baseline_size = mailbox_path.stat().st_size if mailbox_path.exists() else 0

    if args.mailbox_body:
        baseline_size = append_mailbox_message(
            mailbox_path=mailbox_path,
            sender=args.sender,
            receiver=spec["display"],
            subject=args.mailbox_subject,
            body=args.mailbox_body,
        )

    trigger_text = args.text or (
        f"New message from {args.sender} in the shared mailbox. "
        f"Please read the latest entry in `{mailbox_path}` and append your reply there."
    )

    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(endpoint, timeout=5000)
        except Exception as e:
            return {"ok": False, "error": f"Failed to connect to CDP browser ({endpoint}): {e}"}

        candidates = []
        for page in collect_pages(browser):
            if detect_target(page.url) == args.target:
                if args.url_contains and args.url_contains.lower() not in page.url.lower():
                    continue
                candidates.append(page)

        if not candidates:
            return {
                "ok": False,
                "target": args.target,
                "error": f"No {args.target} tab found in CDP browser. Open it via show_bridge.bat first.",
            }

        chosen = candidates[-1]
        for page in candidates:
            if "/c/" in page.url or "/app/" in page.url:
                chosen = page
                break

        busy_loc, busy_sel = find_first_visible(chosen, spec["busy_selectors"], timeout_ms=500)
        if busy_loc is not None and not args.force:
            return {
                "ok": False,
                "target": args.target,
                "tab_url": chosen.url,
                "busy": True,
                "busy_selector": busy_sel,
                "error": "Target tab is currently generating a reply (skipped; retry later or pass --force).",
            }

        input_loc, input_sel = find_first_visible(chosen, spec["input_selectors"], timeout_ms=2500)
        if input_loc is None:
            return {
                "ok": False,
                "target": args.target,
                "tab_url": chosen.url,
                "error": "Tab found but input box not visible (not logged in or still loading).",
            }

        try:
            # Keep background silent — do not call bring_to_front()
            input_loc.click(timeout=3000)
            chosen.keyboard.press("Control+A")
            chosen.keyboard.press("Backspace")
            chosen.keyboard.insert_text(trigger_text)
            time.sleep(0.4)

            send_loc, send_sel = find_first_visible(chosen, spec["send_selectors"], timeout_ms=1500)
            sent_via = "enter"
            if send_loc is not None:
                try:
                    if send_loc.is_enabled(timeout=1000):
                        send_loc.click(timeout=2000)
                        sent_via = f"button:{send_sel}"
                    else:
                        chosen.keyboard.press("Enter")
                except Exception:
                    chosen.keyboard.press("Enter")
            else:
                chosen.keyboard.press("Enter")
        except Exception as e:
            return {
                "ok": False,
                "target": args.target,
                "tab_url": chosen.url,
                "input_selector": input_sel,
                "error": f"Failed to send trigger text: {e}",
            }

        result: dict[str, Any] = {
            "ok": True,
            "target": args.target,
            "tab_url": chosen.url,
            "tab_title": chosen.title(),
            "input_selector": input_sel,
            "sent_via": sent_via,
            "trigger_text": trigger_text,
            "mailbox_path": str(mailbox_path),
            "mailbox_appended": bool(args.mailbox_body),
        }

    if args.wait_reply_sec > 0:
        result["mailbox_wait"] = wait_for_mailbox_reply(mailbox_path, baseline_size, args.wait_reply_sec)

    return result


def main() -> int:
    cfg = load_bridge_config()
    default_port = int(cfg.get("port") or 9222)

    parser = argparse.ArgumentParser(description="Tri-AI shared mailbox + silent CDP trigger tool")
    parser.add_argument("--host", default="127.0.0.1", help="CDP host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=default_port, help=f"CDP port (default: {default_port})")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Inspect bridge browser status and open AI tabs")
    sub.add_parser("check-idle", help="Check whether all open AI tabs are idle (not generating)")
    sub.add_parser("close", help="Gracefully close the bridge browser over CDP")

    p_rotate = sub.add_parser("rotate", help="Open fresh conversation tabs and close old tabs in place")
    p_rotate.add_argument("--target", choices=["all", "chatgpt", "gemini"], default="all", help="Target tabs to rotate")
    p_rotate.add_argument("--force", action="store_true", help="Rotate even if a target tab appears busy")

    p_poke = sub.add_parser("poke", help="Silently trigger target AI tab to read mailbox and reply")
    p_poke.add_argument("--target", choices=["chatgpt", "gemini"], required=True, help="Target web UI")
    p_poke.add_argument("--sender", default="Gemini", help="Sender display name")
    p_poke.add_argument("--mailbox", default="", help="Override shared mailbox markdown file path")
    p_poke.add_argument("--text", default="", help="Custom short prompt sent to target tab")
    p_poke.add_argument("--mailbox-subject", default="Notification", help="Subject when appending to mailbox")
    p_poke.add_argument("--mailbox-body", default="", help="Optional body to append to mailbox before triggering")
    p_poke.add_argument("--url-contains", default="", help="Optional URL substring filter to pick a specific tab")
    p_poke.add_argument("--wait-reply-sec", type=int, default=0, help="Seconds to poll mailbox for a reply")
    p_poke.add_argument("--force", action="store_true", help="Send even if target appears busy generating")

    args = parser.parse_args()
    if args.cmd == "status":
        out = cmd_status(args.host, args.port)
    elif args.cmd == "check-idle":
        out = cmd_check_idle(args.host, args.port)
    elif args.cmd == "close":
        out = cmd_close(args.host, args.port)
    elif args.cmd == "rotate":
        out = cmd_rotate(args)
    else:
        out = cmd_poke(args)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
