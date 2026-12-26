from __future__ import annotations

import argparse
import datetime as dt
import json
import os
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
        # ChatGPT can never write the mailbox (no local file tool), so the last
        # assistant turn is read straight from the DOM.
        "reply_selectors": [
            'div[data-message-author-role="assistant"]',
            '[data-transcript-key^="assistant-message"]',
            '[data-testid="conversation-turn-assistant"]',
            'div.markdown.prose',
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
        "reply_selectors": [
            "model-response message-content",
            "model-response",
            ".model-response-text",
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


def read_editor_text(loc) -> str:
    """Text currently sitting in a chat composer (contenteditable div or textarea)."""
    try:
        text = (loc.inner_text(timeout=800) or "").strip()
    except Exception:
        text = ""
    if text:
        return text
    try:
        return (loc.input_value(timeout=800) or "").strip()
    except Exception:
        return ""


MAILBOX_LOCK_SUFFIX = ".lock"
MAILBOX_LOCK_TIMEOUT_SEC = 8.0
MAILBOX_LOCK_STALE_SEC = 30.0


def acquire_mailbox_lock(mailbox_path: Path, timeout_sec: float = MAILBOX_LOCK_TIMEOUT_SEC) -> tuple[int | None, Path]:
    """Create ``<mailbox>.lock`` exclusively so two writers cannot interleave.

    Returns ``(fd, lock_path)``; ``fd`` is ``None`` when the lock could not be
    taken in time. A lock older than ``MAILBOX_LOCK_STALE_SEC`` is treated as
    left over from a crashed writer and reclaimed.
    """
    lock_path = mailbox_path.with_name(mailbox_path.name + MAILBOX_LOCK_SUFFIX)
    deadline = time.time() + timeout_sec
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
            return fd, lock_path
        except FileExistsError:
            try:
                if time.time() - lock_path.stat().st_mtime > MAILBOX_LOCK_STALE_SEC:
                    lock_path.unlink()
                    continue
            except OSError:
                pass
            if time.time() >= deadline:
                return None, lock_path
            time.sleep(0.05)
        except OSError:
            return None, lock_path


def release_mailbox_lock(fd: int | None, lock_path: Path) -> None:
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
    try:
        lock_path.unlink()
    except OSError:
        pass


def append_mailbox_block(mailbox_path: Path, block: str) -> int:
    """Append one prepared block under the mailbox lock; return the new size."""
    mailbox_path.parent.mkdir(parents=True, exist_ok=True)
    fd, lock_path = acquire_mailbox_lock(mailbox_path)
    try:
        with mailbox_path.open("a", encoding="utf-8") as f:
            f.write(block)
            f.flush()
    finally:
        release_mailbox_lock(fd, lock_path)
    return mailbox_path.stat().st_size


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
    return append_mailbox_block(mailbox_path, block)


BLOCK_SEPARATOR = "\n---\n"
BLOCK_HEADER_RE = re.compile(r"^###\s*\[[^\]]*\]\s*\S.*->", re.MULTILINE)
REPLY_POLL_SEC = 2.0
PAGE_SETTLE_POLLS = 2


def split_mailbox_blocks(text: str) -> list[str]:
    """Split raw mailbox text into individual message blocks."""
    normalized = text.replace("\r\n", "\n")
    return [chunk.strip() for chunk in normalized.split(BLOCK_SEPARATOR) if chunk.strip()]


def is_complete_message_block(block: str) -> bool:
    """A block only counts once its header and body are both fully written."""
    return bool(BLOCK_HEADER_RE.search(block)) and "**Message**" in block


def poll_mailbox_once(mailbox_path: Path, baseline_size: int) -> dict[str, Any] | None:
    """Return the newest complete block appended after ``baseline_size``, else None.

    Raw byte growth alone is a poor signal: any writer (or a half-flushed
    append) can trip it, and a multi-byte UTF-8 character split across the
    baseline offset decodes to garbage. So a block only counts once its header
    and its ``- **Message**:`` line are both visible.
    """
    try:
        cur_size = mailbox_path.stat().st_size
    except OSError:
        return None
    if cur_size == baseline_size:
        return None
    raw = mailbox_path.read_bytes()
    if cur_size > baseline_size:
        new_text = raw[baseline_size:].decode("utf-8", errors="replace")
    else:
        # Mailbox was truncated or rewritten; fall back to the whole file.
        new_text = raw.decode("utf-8", errors="replace")
    for block in reversed(split_mailbox_blocks(new_text)):
        if is_complete_message_block(block):
            return {"received": True, "reply_text": block, "new_size": cur_size}
    return None


def wait_for_mailbox_reply(mailbox_path: Path, baseline_size: int, timeout_sec: int, poll_sec: float = REPLY_POLL_SEC) -> dict[str, Any]:
    """Poll the mailbox until a complete new block shows up or the deadline passes."""
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        hit = poll_mailbox_once(mailbox_path, baseline_size)
        if hit is not None:
            return hit
        time.sleep(poll_sec)
    return {
        "received": False,
        "reply_text": "",
        "new_size": mailbox_path.stat().st_size if mailbox_path.exists() else 0,
    }


def append_captured_reply(mailbox_path: Path, sender: str, receiver: str, subject: str, body: str) -> int:
    """Mirror a DOM-captured reply into the mailbox so the board stays the record.

    The body is blockquoted line by line: a reply that happens to contain a
    bare ``---`` line must not split the block into two.
    """
    mailbox_path.parent.mkdir(parents=True, exist_ok=True)
    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    quoted = "\n".join(f"    > {line}" if line.strip() else "    >" for line in body.splitlines())
    block = (
        f"\n\n---\n\n"
        f"### [{now_str}] {sender} -> {receiver} | {subject}\n"
        f"- **Status**: `CAPTURED_FROM_PAGE`\n"
        f"- **Message**:\n"
        f"{quoted}\n"
        f"- **Mailbox**: `{mailbox_path}`\n"
    )
    return append_mailbox_block(mailbox_path, block)


REPLY_TEXT_JS = """
(el) => {
  const clone = el.cloneNode(true);
  clone.querySelectorAll('h4, [aria-hidden="true"], button, svg').forEach((n) => n.remove());
  return (clone.innerText || '').trim();
}
"""


def read_reply_state(page: Page, target: str) -> tuple[int, str]:
    """Return ``(number_of_assistant_messages, text_of_the_last_one)`` for a tab."""
    for sel in TARGET_SPECS[target].get("reply_selectors", []):
        try:
            loc = page.locator(sel)
            count = loc.count()
            if count == 0:
                continue
            node = loc.nth(count - 1)
            try:
                # Drop the message header ("ChatGPT 说：" / "You said:") and the
                # action icons, which live inside the same turn container.
                text = (node.evaluate(REPLY_TEXT_JS) or "").strip()
            except Exception:
                text = (node.inner_text(timeout=800) or "").strip()
            return count, text
        except Exception:
            continue
    return 0, ""


def wait_for_reply(
    page: Page | None,
    mailbox_path: Path,
    baseline_size: int,
    baseline_count: int,
    baseline_text: str,
    target: str,
    timeout_sec: int,
    mode: str = "auto",
    record_page_reply: bool = True,
    poll_sec: float = REPLY_POLL_SEC,
) -> dict[str, Any]:
    """Wait for the answer of a poked tab, from whichever source produces it first.

    Two independent sources are watched:

    * ``mailbox`` — the target appended a block to the shared board. Only a
      side that owns a local file tool can do this (Gemini, via
      gemini-pc-agent's MCP filesystem tools).
    * ``page``    — the target produced a new assistant turn in its own tab.
      This is the only path that works for ChatGPT, which has no local file
      tool at all, and it doubles as a fallback when the target forgot to
      write to the board.

    ``mode="auto"`` reports whichever source fires first, in ``reply_source``.
    """
    deadline = time.time() + max(0, int(timeout_sec))
    last_seen: str | None = None
    stable = 0

    while True:
        if mode in ("auto", "mailbox"):
            hit = poll_mailbox_once(mailbox_path, baseline_size)
            if hit is not None:
                hit["reply_source"] = "mailbox"
                return hit

        if page is not None and mode in ("auto", "page"):
            try:
                count, text = read_reply_state(page, target)
            except Exception:
                count, text = baseline_count, ""
            # A new turn raises the message count; some UIs instead rewrite the
            # last node in place, so text change alone also counts.
            changed = count > baseline_count or bool(text and text != baseline_text)
            if changed and text:
                if text == last_seen:
                    stable += 1
                else:
                    last_seen, stable = text, 1
                if stable >= PAGE_SETTLE_POLLS:
                    busy = None
                    try:
                        busy, _ = find_first_visible(page, TARGET_SPECS[target]["busy_selectors"], timeout_ms=200)
                    except Exception:
                        busy = None
                    if busy is None:
                        out: dict[str, Any] = {
                            "received": True,
                            "reply_text": text,
                            "reply_source": "page",
                            "page_messages": count,
                        }
                        if record_page_reply:
                            try:
                                out["mailbox_mirror_size"] = append_captured_reply(
                                    mailbox_path,
                                    sender=TARGET_SPECS[target]["display"],
                                    receiver="shared board",
                                    subject="page-capture",
                                    body=text,
                                )
                            except Exception as e:
                                out["mirror_error"] = str(e)
                        return out

        if time.time() >= deadline:
            break
        time.sleep(poll_sec)

    return {
        "received": False,
        "reply_text": "",
        "reply_source": "",
        "page_messages": baseline_count,
        "last_page_text": last_seen or "",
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
        # On a CDP connection ``browser.close()`` only disconnects; the real
        # shutdown is the ``Browser.close`` CDP command, which lets Chrome flush
        # its profile before exiting.
        try:
            session = browser.new_browser_cdp_session()
            session.send("Browser.close")
            return {"ok": True, "endpoint": endpoint, "closed": True, "method": "cdp:Browser.close"}
        except Exception as cdp_error:
            try:
                browser.close()
                return {
                    "ok": True,
                    "endpoint": endpoint,
                    "closed": True,
                    "method": "disconnect-only",
                    "note": f"Browser.close failed ({cdp_error}); the process may still be running",
                }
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
    reply_mode = getattr(args, "reply_mode", "auto")
    record_page_reply = not getattr(args, "no_record_page_reply", False)

    if args.mailbox_body:
        baseline_size = append_mailbox_message(
            mailbox_path=mailbox_path,
            sender=args.sender,
            receiver=spec["display"],
            subject=args.mailbox_subject,
            body=args.mailbox_body,
        )

    if args.text:
        trigger_text = args.text
    elif reply_mode == "page":
        trigger_text = (
            f"New message from {args.sender} in the shared mailbox. "
            f"Please read the latest entry in `{mailbox_path}` and answer it here in this chat."
        )
    else:
        trigger_text = (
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

        # Snapshot the conversation before sending so a new turn is detectable.
        baseline_count, baseline_text = read_reply_state(chosen, args.target)

        try:
            # Keep background silent — do not call bring_to_front()
            input_loc.click(timeout=3000)
            chosen.keyboard.press("Control+A")
            chosen.keyboard.press("Backspace")
            chosen.keyboard.insert_text(trigger_text)
            time.sleep(0.4)

            # Read back before sending: ProseMirror/quill occasionally swallow
            # Input.insertText, and a disabled send button means the previous
            # turn is still streaming. Either way the poke would silently no-op.
            typed = read_editor_text(input_loc)
            if not typed:
                return {
                    "ok": False,
                    "target": args.target,
                    "tab_url": chosen.url,
                    "input_selector": input_sel,
                    "error": "Trigger text did not land in the input box (insert_text swallowed); nothing was sent.",
                }

            send_loc, send_sel = find_first_visible(chosen, spec["send_selectors"], timeout_ms=1500)
            sent_via = "enter"
            if send_loc is not None:
                try:
                    if send_loc.is_enabled(timeout=1000):
                        send_loc.click(timeout=2000)
                        sent_via = f"button:{send_sel}"
                    else:
                        # Button stays disabled while a turn streams; Enter is the
                        # only other lever, so try it and verify the composer.
                        chosen.keyboard.press("Enter")
                        time.sleep(0.6)
                        if read_editor_text(input_loc):
                            return {
                                "ok": False,
                                "target": args.target,
                                "tab_url": chosen.url,
                                "input_selector": input_sel,
                                "send_selector": send_sel,
                                "error": "Send button stayed disabled and Enter did not submit; nothing was sent.",
                            }
                        sent_via = "enter:send-button-disabled"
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
            "reply_mode": reply_mode,
        }

        if args.wait_reply_sec > 0:
            wait = wait_for_reply(
                page=chosen,
                mailbox_path=mailbox_path,
                baseline_size=baseline_size,
                baseline_count=baseline_count,
                baseline_text=baseline_text,
                target=args.target,
                timeout_sec=args.wait_reply_sec,
                mode=reply_mode,
                record_page_reply=record_page_reply,
            )
            # Keep the old key for scripts that already read it.
            result["mailbox_wait"] = wait
            result["reply"] = wait

    return result


def main() -> int:
    cfg = load_bridge_config()
    default_port = int(cfg.get("port") or 9222)

    # 全局选项（--host/--port）必须写在子命令前面，否则 argparse 会当成子命令的参数报
    # "unrecognized arguments"。用 parents 让每个子命令也接受一份，两种写法都能用。
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--host", default=argparse.SUPPRESS, help="CDP host (default: 127.0.0.1)")
    common.add_argument("--port", type=int, default=argparse.SUPPRESS,
                        help=f"CDP port (default: {default_port})")

    parser = argparse.ArgumentParser(
        description="Tri-AI shared mailbox + silent CDP trigger tool",
        epilog="--host/--port 可以放在子命令前面，也可以放在子命令后面。",
    )
    parser.add_argument("--host", default="127.0.0.1", help="CDP host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=default_port, help=f"CDP port (default: {default_port})")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", parents=[common], help="Inspect bridge browser status and open AI tabs")
    sub.add_parser("check-idle", parents=[common], help="Check whether all open AI tabs are idle (not generating)")
    sub.add_parser("close", parents=[common], help="Gracefully close the bridge browser over CDP")

    p_rotate = sub.add_parser("rotate", parents=[common],
                              help="Open fresh conversation tabs and close old tabs in place")
    p_rotate.add_argument("--target", choices=["all", "chatgpt", "gemini"], default="all", help="Target tabs to rotate")
    p_rotate.add_argument("--force", action="store_true", help="Rotate even if a target tab appears busy")

    p_poke = sub.add_parser("poke", parents=[common],
                            help="Silently trigger target AI tab to read mailbox and reply")
    p_poke.add_argument("--target", choices=["chatgpt", "gemini"], required=True, help="Target web UI")
    p_poke.add_argument("--sender", default="Gemini", help="Sender display name")
    p_poke.add_argument("--mailbox", default="", help="Override shared mailbox markdown file path")
    p_poke.add_argument("--text", default="", help="Custom short prompt sent to target tab")
    p_poke.add_argument("--mailbox-subject", default="Notification", help="Subject when appending to mailbox")
    p_poke.add_argument("--mailbox-body", default="", help="Optional body to append to mailbox before triggering")
    p_poke.add_argument("--url-contains", default="", help="Optional URL substring filter to pick a specific tab")
    p_poke.add_argument("--wait-reply-sec", type=int, default=0, help="Seconds to wait for the target's answer")
    p_poke.add_argument(
        "--reply-mode",
        choices=["auto", "mailbox", "page"],
        default="auto",
        help=(
            "Where to look for the answer: mailbox = shared board only, "
            "page = the target tab's own DOM only (required for ChatGPT, which "
            "cannot write local files), auto = whichever fires first (default)"
        ),
    )
    p_poke.add_argument(
        "--no-record-page-reply",
        action="store_true",
        help="Do not mirror a page-captured reply back into the shared mailbox",
    )
    p_poke.add_argument("--force", action="store_true", help="Send even if target appears busy generating")

    args = parser.parse_args()
    # 子命令里没写 --host/--port 时，回落到顶层解析出来的值
    if not hasattr(args, "host"):
        args.host = parser.get_default("host")
    if not hasattr(args, "port"):
        args.port = parser.get_default("port")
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
