"""Clipboard snapshot/restore and writes that stay out of Windows clipboard history."""

import ctypes
import struct
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ctypes import wintypes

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

# How long clipboard monitors get to react to a delayed-rendering offer before the paste.
_MONITOR_GRACE = 0.1

Snapshot = list[tuple[int, bytes]]


class ClipboardError(RuntimeError):
    """The clipboard could not be opened, read or written."""


def _message_window() -> int | None:
    return win32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, win32.HWND_MESSAGE, None, None, None)


@contextmanager
def _opened(owner: int | None = None, attempts: int = 25) -> Iterator[None]:
    # A message-only window gives the clipboard a real owner; with a NULL owner
    # SetClipboardData is documented to fail after EmptyClipboard.
    hwnd = owner or _message_window()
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
        if hwnd and not owner:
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
    """Return the clipboard sequence number, which changes on every write."""
    return win32.GetClipboardSequenceNumber()


def wait_for_change(previous: int, timeout: float) -> bool:
    """Wait for the sequence number to move past `previous`; return False on timeout."""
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
    """Return the clipboard text, or None if it holds none."""
    with _opened():
        data = _read(CF_UNICODETEXT)
    if data is None:
        return None
    return data.decode("utf-16-le", errors="replace").split("\0", 1)[0]


def get_html() -> bytes | None:
    """Return the raw CF_HTML bytes (header and UTF-8 document), or None if there are none."""
    with _opened():
        return _read(CF_HTML)


def _formats(text: str, html: bytes | None) -> dict[int, bytes]:
    data = {CF_UNICODETEXT: (text.replace("\r\n", "\n").replace("\n", "\r\n") + "\0").encode("utf-16-le")}
    if html is not None:
        data[CF_HTML] = html
    return data


def set_text(text: str, html: bytes | None = None) -> None:
    """Replace the clipboard with text (and optionally CF_HTML) that clipboard history ignores."""
    with _opened():
        win32.EmptyClipboard()
        for fmt, data in _formats(text, html).items():
            _write(fmt, data)
        _mark_private()


class Offer:
    """Clipboard text (and optional CF_HTML) served on demand, so the caller sees when it is pasted."""

    # Delayed rendering: Windows asks for the data only when an app reads it, so the old
    # clipboard can be restored without racing the target app. The requests arrive as
    # messages to a window of the creating thread, so use an Offer from one thread only.

    def __init__(self, text: str, html: bytes | None = None) -> None:
        self._data = _formats(text, html)
        self._serving = False
        self._read = False
        self._hwnd = _message_window()
        if not self._hwnd:
            raise ClipboardError("Could not create the clipboard owner window.")
        self._proc = win32.WNDPROC(self._wndproc)  # kept alive for as long as the window
        self._default = win32.SetWindowLongPtrW(self._hwnd, win32.GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p))

    def __enter__(self) -> "Offer":
        try:
            with _opened(self._hwnd):
                win32.EmptyClipboard()
                for fmt in self._data:
                    win32.SetClipboardData(fmt, None)  # returns NULL for delayed rendering
                _mark_private()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Destroy the owner window, rendering any unread formats first if it still owns the clipboard."""
        self._serving = True
        win32.DestroyWindow(self._hwnd)

    def paste(self, press: Callable[[], None], timeout: float, settle: float) -> bool:
        """Call `press` and serve the paste.

        Args:
            press: Sends the paste keystroke, e.g. Ctrl+V.
            timeout: Seconds to wait for the target app's first read.
            settle: Seconds to keep serving the other formats after that read.

        Returns:
            Whether the target app read the clipboard.
        """
        # Clipboard monitors (remote desktop sync, clipboard managers) read every new entry at
        # once, which would look like the paste. Refuse their reads until the press; Windows
        # asks again on the next read, so nothing is lost.
        self._pump_for(_MONITOR_GRACE)
        self._serving = True
        press()
        deadline = time.monotonic() + timeout
        while not self._read and time.monotonic() < deadline:
            self._pump()
        if self._read:
            self._pump_for(settle)
        return self._read

    def _pump_for(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self._pump()

    def _pump(self) -> None:
        msg = wintypes.MSG()
        while win32.PeekMessageW(ctypes.byref(msg), None, 0, 0, win32.PM_REMOVE):
            win32.DispatchMessageW(ctypes.byref(msg))
        time.sleep(0.005)

    def _render(self, fmt: int) -> None:
        data = self._data.pop(fmt, None)
        if data is not None:
            _write(fmt, data)

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        try:
            if msg == win32.WM_RENDERFORMAT:
                if self._serving:
                    self._read = True
                    self._render(wparam)
                return 0
            if msg == win32.WM_RENDERALLFORMATS:
                with _opened(hwnd):
                    if win32.GetClipboardOwner() == hwnd:
                        for fmt in list(self._data):
                            self._render(fmt)
                return 0
        except ClipboardError:
            return 0
        return win32.CallWindowProcW(self._default, hwnd, msg, wparam, lparam)
