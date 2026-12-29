"""Start menu shortcut, so Windows search finds the app."""

import ctypes
import os
from pathlib import Path

from . import win32


def add_shortcut(target: Path) -> None:
    """Create the copy-typo shortcut to `target`, replacing the existing one."""
    shortcut = Path(os.environ["APPDATA"], r"Microsoft\Windows\Start Menu\Programs\copy-typo.lnk")
    link = ctypes.c_void_p()
    file = ctypes.c_void_p()
    win32.CoInitialize(None)
    try:
        win32.CoCreateInstance(
            win32.CLSID_ShellLink, None, win32.CLSCTX_INPROC_SERVER, win32.IID_IShellLinkW, ctypes.byref(link)
        )
        win32.IShellLinkW_SetPath(link, str(target))
        win32.IShellLinkW_SetDescription(link, "Fix typos in the selected text")
        win32.IUnknown_QueryInterface(link, win32.IID_IPersistFile, ctypes.byref(file))
        win32.IPersistFile_Save(file, str(shortcut), True)
    finally:
        for pointer in (file, link):
            if pointer:
                win32.IUnknown_Release(pointer)
        win32.CoUninitialize()
