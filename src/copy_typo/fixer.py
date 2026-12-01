"""The copy -> fix -> paste workflow triggered by the hotkey."""

import contextlib
import logging
import re
import threading
import time
from collections.abc import Callable

from . import clipboard, history, keys, llm, win32
from .config import Config

log = logging.getLogger(__name__)

Notify = Callable[[str], None]
# Wraps the Claude call, e.g. to show the overlay while it runs.
Working = Callable[[], contextlib.AbstractContextManager]

_EDGE_WHITESPACE = re.compile(r"^(\s*)(.*?)(\s*)$", re.DOTALL)


def _same(a: str, b: str) -> bool:
    return a.replace("\r\n", "\n") == b.replace("\r\n", "\n")


def fix_selection(cfg: Config, notify: Notify, working: Working = contextlib.nullcontext) -> None:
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

        # Keep the selection's surrounding whitespace exactly; the model only sees the core.
        lead, core, trail = _EDGE_WHITESPACE.match(selected).groups()
        if cfg.notify_on_send:
            notify(f"Sending {len(core)} characters to Claude...")
        started = time.monotonic()
        with working():
            fixed = lead + llm.fix_text(core, cfg).strip() + trail
        elapsed = time.monotonic() - started
        log.info("fixed %d chars in %.2fs", len(core), elapsed)

        if _same(fixed, selected):
            if cfg.notify_when_unchanged or cfg.notify_on_done:
                notify("No typos found.")
            return

        clipboard.set_text(fixed)
        if win32.GetForegroundWindow() != target_window:
            keep_result_on_clipboard = True
            notify("You switched windows, so nothing was replaced. The corrected text is on the clipboard.")
            return
        keys.send_ctrl("v")
        if cfg.notify_on_done:
            notify(f"Typos fixed in {elapsed:.1f}s.")
        time.sleep(cfg.restore_delay_ms / 1000)
    finally:
        if not keep_result_on_clipboard:
            clipboard.restore(original)
