"""Tray app: registers the global hotkey and runs the fixer."""

import argparse
import ctypes
import logging
import os
import sys
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from ctypes import wintypes
from pathlib import Path

import pystray
from PIL import Image, ImageDraw, ImageFont

from . import autostart, config, fixer, keys, llm, overlay, start_menu, win32

log = logging.getLogger("copy_typo")

_IDLE_COLOR = "#2563eb"
_BUSY_COLOR = "#d97706"


def _icon_image(color: str) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((2, 2, 62, 62), radius=14, fill=color)
    draw.text((32, 34), "Aa", font=ImageFont.load_default(size=32), fill="white", anchor="mm")
    return img


class HotkeyListener(threading.Thread):
    """Global hotkey registration with its own message loop thread."""

    _ID = 1

    def __init__(self, spec: str, callback: Callable[[], None]) -> None:
        super().__init__(name="hotkey", daemon=True)
        self._mods, self._vk = keys.parse_hotkey(spec)
        self._callback = callback
        self._thread_id = 0
        self._registered = threading.Event()
        self.error: str | None = None

    def start_and_wait(self) -> bool:
        """Start the thread and return whether the hotkey was registered."""
        self.start()
        self._registered.wait()
        return self.error is None

    def run(self) -> None:
        self._thread_id = win32.GetCurrentThreadId()
        if not win32.RegisterHotKey(None, self._ID, self._mods, self._vk):
            self.error = ctypes.FormatError(ctypes.get_last_error())
            self._registered.set()
            return
        self._registered.set()
        msg = wintypes.MSG()
        try:
            while win32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == win32.WM_HOTKEY and msg.wParam == self._ID:
                    self._callback()
        finally:
            win32.UnregisterHotKey(None, self._ID)

    def stop(self) -> None:
        if self._thread_id:
            win32.PostThreadMessageW(self._thread_id, win32.WM_QUIT, 0, 0)


class App:
    """The tray icon, its menu and the hotkey that triggers a fix."""

    def __init__(self, cfg: config.Config) -> None:
        self.cfg = cfg
        self._busy = threading.Lock()
        self._hotkey: HotkeyListener | None = None
        self._overlay: overlay.Overlay | None = None
        self.icon = pystray.Icon(
            "copy-typo",
            _icon_image(_IDLE_COLOR),
            f"copy-typo ({cfg.hotkey})",
            menu=pystray.Menu(
                pystray.MenuItem(f"Fix selection: {cfg.hotkey}", None, enabled=False),
                pystray.Menu.SEPARATOR,
                self._toggle("Keep formatting and emoji", "keep_formatting"),
                self._toggle("Show overlay while working", "show_overlay"),
                self._toggle("Notify when sent to Claude", "notify_on_send"),
                self._toggle("Notify when done", "notify_on_done"),
                self._toggle("Log text for debugging", "log_text"),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Start with Windows", self._toggle_autostart, checked=lambda _: autostart.is_enabled()),
                pystray.MenuItem("Open config folder", self._open_config),
                pystray.MenuItem("Quit", self._quit),
            ),
        )

    def run(self) -> None:
        self.icon.run(setup=self._setup)

    def _setup(self, icon: pystray.Icon) -> None:
        icon.visible = True
        # Started even when disabled, so the tray toggle works without a restart.
        self._overlay = overlay.Overlay()
        if not self._overlay.start_and_wait():
            self._overlay = None
        try:
            self._hotkey = HotkeyListener(self.cfg.hotkey, self._on_hotkey)
        except ValueError as e:
            self._notify(f"Invalid hotkey in config: {e}")
            return
        if not self._hotkey.start_and_wait():
            self._notify(f"Could not register {self.cfg.hotkey}: {self._hotkey.error}")
            return
        log.info(f"listening on {self.cfg.hotkey}")

    def _on_hotkey(self) -> None:
        # Ignore presses while a fix is running instead of queueing them.
        if self._busy.acquire(blocking=False):
            threading.Thread(target=self._fix, name="fix", daemon=True).start()

    def _fix(self) -> None:
        self.icon.icon = _icon_image(_BUSY_COLOR)
        try:
            fixer.fix_selection(self.cfg, self._notify, self._working)
        except llm.LLMError as e:
            log.warning(f"{e}")
            self._notify(str(e))
        except Exception as e:
            log.exception("fix failed")
            self._notify(f"Something went wrong: {e}")
        finally:
            self.icon.icon = _icon_image(_IDLE_COLOR)
            self._busy.release()

    def _working(self) -> AbstractContextManager:
        if self._overlay and self.cfg.show_overlay:
            return self._overlay.showing(self.cfg.model)
        return nullcontext()

    def _notify(self, message: str) -> None:
        log.info(f"notify: {message}")
        try:
            self.icon.notify(message, "copy-typo")
        except Exception:
            log.exception("notification failed")

    def _toggle(self, text: str, option: str) -> pystray.MenuItem:
        # A checkable item bound to a boolean config option, saved on click.
        def flip(icon: pystray.Icon) -> None:
            try:
                config.set_option(self.cfg, option, not getattr(self.cfg, option))
            except OSError:
                log.exception(f"could not save {option}")
            icon.update_menu()

        return pystray.MenuItem(text, flip, checked=lambda _: getattr(self.cfg, option))

    def _toggle_autostart(self, icon: pystray.Icon) -> None:
        try:
            autostart.set_enabled(not autostart.is_enabled())
        except OSError as e:
            log.exception("could not change autostart")
            self._notify(f"Could not change Start with Windows: {e}")
        icon.update_menu()

    def _open_config(self) -> None:
        os.startfile(config.CONFIG_DIR)

    def _quit(self) -> None:
        if self._hotkey:
            self._hotkey.stop()
        if self._overlay:
            self._overlay.stop()
        self.icon.stop()


def _single_instance() -> bool:
    # Keep the handle alive for the process lifetime; Windows frees it on exit.
    global _mutex
    _mutex = win32.CreateMutexW(None, False, "Local\\copy-typo")
    return ctypes.get_last_error() != win32.ERROR_ALREADY_EXISTS


def _register_install() -> None:
    # On every start, so the paths follow the folder when the user moves it.
    try:
        start_menu.add_shortcut(Path(sys.executable).with_name("copy-typo-gui.exe"))
        autostart.repair()
    except OSError:
        log.exception("could not register the app with Windows")


def main() -> None:
    parser = argparse.ArgumentParser(prog="copy-typo", description=__doc__)
    parser.add_argument("--fix", metavar="TEXT", help="print the corrected TEXT and exit (no tray, no hotkey)")
    args = parser.parse_args()

    cfg = config.load()

    if args.fix is not None:
        print(llm.fix_text(args.fix, cfg))
        return

    logging.basicConfig(
        filename=config.LOG_FILE,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        encoding="utf-8",
    )
    if not _single_instance():
        log.info("already running, exiting")
        return
    # Only the released exe is an install; a source checkout leaves Windows alone.
    if getattr(sys, "frozen", False):
        _register_install()
    App(cfg).run()
