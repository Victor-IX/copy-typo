"""Remove the entry our own Ctrl+C adds to Windows clipboard history (Win+V)."""

import asyncio
import logging
import time

from winrt.windows.applicationmodel.datatransfer import (
    Clipboard,
    ClipboardHistoryItem,
    ClipboardHistoryItemsResultStatus,
    StandardDataFormats,
)

log = logging.getLogger(__name__)


def is_enabled() -> bool:
    """Return whether Windows clipboard history (Win+V) is turned on."""
    try:
        return Clipboard.is_history_enabled()
    except OSError:
        return False


async def _items() -> list[ClipboardHistoryItem]:
    result = await Clipboard.get_history_items_async()
    if result.status != ClipboardHistoryItemsResultStatus.SUCCESS:
        return []
    return list(result.items)


def current_ids() -> set[str]:
    """Return the ids of the entries now in clipboard history."""
    return {item.id for item in asyncio.run(_items())}


def _normalize(text: str) -> str:
    return text.replace("\r\n", "\n")


async def _remove(known_ids: set[str], text: str, timeout: float) -> bool:
    target = _normalize(text)
    deadline = time.monotonic() + timeout
    # The history service records new clipboard content asynchronously, so poll.
    while time.monotonic() < deadline:
        for item in await _items():
            if item.id in known_ids:
                continue
            content = item.content
            if content.contains(StandardDataFormats.text) and _normalize(await content.get_text_async()) == target:
                return Clipboard.delete_item_from_history(item)
        await asyncio.sleep(0.15)
    return False


def remove_new_entry(known_ids: set[str], text: str, timeout: float = 3.0) -> None:
    """Delete the history entry for `text` that appeared after `known_ids` was taken."""
    try:
        removed = asyncio.run(_remove(known_ids, text, timeout))
        log.info(f"history entry removed: {removed}")
    except Exception:
        log.exception("failed to clean clipboard history")
