"""Start with Windows, through the per-user Run key (no admin rights needed)."""

import sys
import winreg
from pathlib import Path

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE = "copy-typo"


def command() -> str:
    """Return the command line that starts the tray app from the current environment."""
    scripts = Path(sys.executable).parent
    exe = scripts / "copy-typo-gui.exe"
    if exe.exists():
        return f'"{exe}"'
    return f'"{scripts / "pythonw.exe"}" -m copy_typo'


def is_enabled() -> bool:
    """Return whether the Run entry points at this install (a stale entry counts as off)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, _VALUE)
    except OSError:
        return False
    return value == command()


def set_enabled(enabled: bool) -> None:
    """Add or remove the Run entry."""
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, _VALUE, 0, winreg.REG_SZ, command())
        else:
            try:
                winreg.DeleteValue(key, _VALUE)
            except FileNotFoundError:
                pass
