"""The copy -> fix -> paste workflow triggered by the hotkey."""

import logging
import re
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext

from . import clipboard, history, keys, llm, rich, win32
from .config import Config

log = logging.getLogger(__name__)

Notify = Callable[[str], None]
# Wraps the Claude call, e.g. to show the overlay while it runs.
Working = Callable[[], AbstractContextManager]

# How long the target app gets to start reading the pasted clipboard.
_PASTE_TIMEOUT = 5.0
_EDGE_WHITESPACE = re.compile(r"^(\s*)(.*?)(\s*)$", re.DOTALL)


def _same(a: str, b: str) -> bool:
    return a.replace("\r\n", "\n") == b.replace("\r\n", "\n")


def _rich_document(selected: str, log_text: bool) -> rich.Document | None:
    try:
        data = clipboard.get_html()
    except clipboard.ClipboardError:
        log.exception("could not read the HTML copy")
        return None
    if not data:
        return None
    if log_text:
        log.info(f"debug copied html: {data.decode('utf-8', errors='replace')!r}")
    doc = rich.parse(data)
    if doc is None or not doc.matches(selected):
        log.info("HTML copy unusable, falling back to plain text")
        return None
    return doc


def fix_selection(cfg: Config, notify: Notify, working: Working = nullcontext) -> None:
    """Copy the selection, fix its typos and paste the result over it.

    Args:
        cfg: The app settings.
        notify: Shows a message to the user.
        working: Context manager wrapped around the Claude call.
    """
    target_window = win32.GetForegroundWindow()
    if not keys.wait_for_modifiers_released():
        notify("Release the hotkey keys to start the fix.")
        return

    original = clipboard.snapshot()
    known_history = None
    if cfg.remove_copy_from_history and history.is_enabled():
        try:
            known_history = history.current_ids()
        except Exception:
            log.exception("could not read clipboard history")

    seq = clipboard.sequence_number()
    keys.send_ctrl("c")
    if not clipboard.wait_for_change(seq, timeout=1.0):
        # Nothing was copied, so the clipboard is untouched and needs no restore.
        notify("No text selected.")
        return

    keep_result_on_clipboard = False
    try:
        selected = clipboard.get_text()
        if selected and known_history is not None:
            threading.Thread(target=history.remove_new_entry, args=(known_history, selected), daemon=True).start()
        if not selected or not selected.strip():
            notify("No text selected.")
            return

        doc = _rich_document(selected, cfg.log_text) if cfg.keep_formatting else None
        text = doc.text if doc else selected

        # Keep the selection's surrounding whitespace exactly; the model only sees the core.
        lead, core, trail = _EDGE_WHITESPACE.match(text).groups()
        if cfg.notify_on_send:
            notify(f"Sending {len(core)} characters to Claude...")
        started = time.monotonic()
        with working():
            fixed = lead + llm.fix_text(core, cfg).strip() + trail
        elapsed = time.monotonic() - started
        log.info(f"fixed {len(core)} chars in {elapsed:.2f}s ({'html' if doc else 'plain'})")

        html = None
        if doc and not _same(fixed, text):
            patch = doc.apply(fixed)
            if patch.dropped:
                log.info(f"skipped {patch.dropped} edits touching protected markup")
            fixed, html = patch.text, patch.html
            if cfg.log_text:
                log.info(f"debug pasted html: {html.decode('utf-8', errors='replace')!r}")

        if _same(fixed, text):
            if cfg.notify_when_unchanged or cfg.notify_on_done:
                notify("No typos found.")
            return

        if win32.GetForegroundWindow() != target_window:
            clipboard.set_text(fixed, html)
            keep_result_on_clipboard = True
            notify("You switched windows, so nothing was replaced. The corrected text is on the clipboard.")
            return
        def press() -> None:
            if html is not None:
                # Teams links the selected text when HTML with a link is pasted over it.
                keys.send_delete()
            keys.send_ctrl("v")

        # Restore only once the target app has read the clipboard: apps like Teams paste
        # asynchronously, and a fixed delay can make them paste the restored old content.
        with clipboard.Offer(fixed, html) as offer:
            if not offer.paste(press, _PASTE_TIMEOUT, cfg.restore_delay_ms / 1000):
                log.warning(f"the target app did not read the clipboard within {_PASTE_TIMEOUT:.0f}s")
        if cfg.notify_on_done:
            notify(f"Typos fixed in {elapsed:.1f}s.")
    finally:
        if not keep_result_on_clipboard:
            clipboard.restore(original)
