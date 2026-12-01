"""Clipboard snapshot/restore and writes that stay out of Windows clipboard history."""

import contextlib
import ctypes
import struct
import time

from . import win32

CF_UNICODETEXT = 13
CF_HTML = win32.RegisterClipboardFormatW("HTML Format")
GMEM_MOVEABLE = 0x0002

# Standard formats whose handles are GDI objects rather than HGLOBAL memory, so they
# can't be copied byte-for-byte. Windows re-synthesizes most of them (e.g. CF_BITMAP
# from CF_DIB) when we restore the memory-based formats.
_UNCOPYABLE = {2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E}

# Registered formats that tell clipboard history, cloud clipboard and clipboard
# managers to ignore an entry.
# https://learn.microsoft.com/windows/win32/dataxchg/clipboard-formats#cloud-clipboard-and-clipboard-history-formats
_EXCLUDE_FROM_MONITORS = win32.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
_CAN_INCLUDE_IN_HISTORY = win32.RegisterClipboardFormatW("CanIncludeInClipboardHistory")
_CAN_UPLOAD_TO_CLOUD = win32.RegisterClipboardFormatW("CanUploadToCloudClipboard")
_PRIVACY_FORMATS = {_EXCLUDE_FROM_MONITORS, _CAN_INCLUDE_IN_HISTORY, _CAN_UPLOAD_TO_CLOUD}

Snapshot = list[tuple[int, bytes]]


class ClipboardError(RuntimeError):
    pass


@contextlib.contextmanager
def _opened(attempts: int = 25):
    # A message-only window gives the clipboard a real owner; with a NULL owner
    # SetClipboardData is documented to fail after EmptyClipboard.
    hwnd = win32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, win32.HWND_MESSAGE, None, None, None)
    try:
        for _ in range(attempts):
            if win32.OpenClipboard(hwnd):
                break
            time.sleep(0.02)
        else:
            raise ClipboardError("Could not open the clipboard (another app is holding it).")
        try:
            yield
        finally:
            win32.CloseClipboard()
    finally:
        if hwnd:
            win32.DestroyWindow(hwnd)


def _read(fmt: int) -> bytes | None:
    handle = win32.GetClipboardData(fmt)
    if not handle:
        return None
    size = win32.GlobalSize(handle)
    if not size:
        return None
    ptr = win32.GlobalLock(handle)
    if not ptr:
        return None
    try:
        return ctypes.string_at(ptr, size)
    finally:
        win32.GlobalUnlock(handle)


def _write(fmt: int, data: bytes) -> None:
    handle = win32.GlobalAlloc(GMEM_MOVEABLE, max(len(data), 1))
    if not handle:
        raise ClipboardError("GlobalAlloc failed.")
    ptr = win32.GlobalLock(handle)
    if not ptr:
        win32.GlobalFree(handle)
        raise ClipboardError("GlobalLock failed.")
    ctypes.memmove(ptr, data, len(data))
    win32.GlobalUnlock(handle)
    if not win32.SetClipboardData(fmt, handle):
        # On success the system owns the memory; on failure it's still ours.
        win32.GlobalFree(handle)
        raise ClipboardError(f"SetClipboardData failed for format {fmt}.")


def _mark_private() -> None:
    zero = struct.pack("<I", 0)
    _write(_EXCLUDE_FROM_MONITORS, zero)
    _write(_CAN_INCLUDE_IN_HISTORY, zero)
    _write(_CAN_UPLOAD_TO_CLOUD, zero)


def sequence_number() -> int:
    return win32.GetClipboardSequenceNumber()


def wait_for_change(previous: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if sequence_number() != previous:
            return True
        time.sleep(0.01)
    return False


def snapshot() -> Snapshot:
    """Copy every memory-based format currently on the clipboard."""
    items: Snapshot = []
    with _opened():
        fmt = win32.EnumClipboardFormats(0)
        while fmt:
            if fmt not in _UNCOPYABLE and not (0x200 <= fmt <= 0x3FF):
                data = _read(fmt)
                if data is not None:
                    items.append((fmt, data))
            fmt = win32.EnumClipboardFormats(fmt)
    return items


def restore(items: Snapshot) -> None:
    """Put a snapshot back without creating a new clipboard history entry."""
    with _opened():
        win32.EmptyClipboard()
        if not items:
            return
        for fmt, data in items:
            if fmt not in _PRIVACY_FORMATS:
                try:
                    _write(fmt, data)
                except ClipboardError:
                    pass  # Best effort: one odd format shouldn't lose the rest.
        _mark_private()


def get_text() -> str | None:
    with _opened():
        data = _read(CF_UNICODETEXT)
    if data is None:
        return None
    return data.decode("utf-16-le", errors="replace").split("\0", 1)[0]


def get_html() -> bytes | None:
    """The raw CF_HTML bytes (header + UTF-8 document), if the copy offered HTML."""
    with _opened():
        return _read(CF_HTML)


def set_text(text: str, html: bytes | None = None) -> None:
    """Replace the clipboard with text (and optionally CF_HTML) that clipboard history ignores."""
    data = (text.replace("\r\n", "\n").replace("\n", "\r\n") + "\0").encode("utf-16-le")
    with _opened():
        win32.EmptyClipboard()
        _write(CF_UNICODETEXT, data)
        if html is not None:
            _write(CF_HTML, html)
        _mark_private()
