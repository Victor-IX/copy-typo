"""Hotkey parsing and synthetic keystrokes."""

import ctypes
import time

from . import win32

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

VK_CONTROL = 0x11
VK_DELETE = 0x2E
_MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, LWin, RWin

_MODIFIERS = {
    "ctrl": MOD_CONTROL, "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN, "windows": MOD_WIN,
}

_NAMED_KEYS = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "insert": 0x2D,
    "pause": 0x13, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "backspace": 0x08, "delete": 0x2E, "escape": 0x1B, "esc": 0x1B,
}


def parse_hotkey(spec: str) -> tuple[int, int]:
    """Parse e.g. "ctrl+alt+space" into (RegisterHotKey modifiers, virtual-key code)."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    if not parts:
        raise ValueError("Empty hotkey.")
    mods = 0
    for part in parts[:-1]:
        if part not in _MODIFIERS:
            raise ValueError(f"Unknown modifier {part!r} in hotkey {spec!r}.")
        mods |= _MODIFIERS[part]
    key = parts[-1]
    if key in _NAMED_KEYS:
        vk = _NAMED_KEYS[key]
    elif len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    elif key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x70 + int(key[1:]) - 1
    else:
        raise ValueError(f"Unknown key {key!r} in hotkey {spec!r}.")
    if not mods:
        raise ValueError(f"Hotkey {spec!r} needs at least one modifier.")
    return mods | MOD_NOREPEAT, vk


def wait_for_modifiers_released(timeout: float = 2.0) -> bool:
    """Wait until the user lets go of the hotkey, so Ctrl+C isn't sent as Ctrl+Alt+C."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(win32.GetAsyncKeyState(vk) & 0x8000 for vk in _MODIFIER_VKS):
            return True
        time.sleep(0.01)
    return False


def _send(events: list[tuple[int, int]]) -> None:
    inputs = (win32.INPUT * len(events))()
    for inp, (code, flags) in zip(inputs, events):
        inp.type = win32.INPUT_KEYBOARD
        inp.ki.wVk = code
        inp.ki.dwFlags = flags
    sent = win32.SendInput(len(events), inputs, ctypes.sizeof(win32.INPUT))
    if sent != len(events):
        raise OSError(ctypes.get_last_error(), "SendInput was blocked (is the target app running as administrator?)")


def send_ctrl(letter: str) -> None:
    """Send Ctrl+<letter> to the focused window."""
    vk = ord(letter.upper())
    _send([(VK_CONTROL, 0), (vk, 0), (vk, win32.KEYEVENTF_KEYUP), (VK_CONTROL, win32.KEYEVENTF_KEYUP)])


def send_delete() -> None:
    """Send Delete to the focused window."""
    _send([(VK_DELETE, 0), (VK_DELETE, win32.KEYEVENTF_KEYUP)])
