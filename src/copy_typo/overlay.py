"""Animated ASCII terminal shown in the bottom-right corner while Claude is working."""

import ctypes
import logging
import random
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from . import win32

log = logging.getLogger(__name__)

_WM_SHOW = win32.WM_APP + 1
_WM_HIDE = win32.WM_APP + 2

_FRAME_MS = 30
_FADE_S = 0.15

# Layout, in character cells and in pixels at 96 DPI.
_COLS = 36
_INNER = _COLS - 4  # between "│ " and " │"
_BODY_ROWS = 4
_FONT_PX = 14
_PAD = 10
_SHADOW = 12
_RADIUS = 10
_MARGIN = 6

_FONTS = ("CascadiaMono.ttf", "consola.ttf", "cour.ttf")

Color = tuple[int, int, int]
_PANEL = (24, 24, 32, 240)
_EDGE = (62, 62, 82, 255)
_FRAME = (78, 80, 110)
_TITLE = (200, 204, 230)
_TEXT = (220, 222, 240)
_DIM = (88, 92, 122)
_ACCENT = (217, 119, 87)  # Claude orange
_GREEN = (152, 195, 121)
_LIGHTS = ((237, 106, 94), (245, 191, 79), (98, 197, 85))

_STEPS = (
    "checking every word",
    "unscrambling letters",
    "fixing apostrophes",
    "verb agreement",
    "singular and plural",
    "keeping your tone",
    "keeping your slang",
    "skipping urls and code",
    "sounding words out",
    "double-checking",
)
_SPINNER = "|/-\\"

# A terminal line: each character with the time (seconds after show) it appears.
Line = list[tuple[float, str, Color]]


def _script(model: str, rng: random.Random, duration: float = 120.0) -> list[Line]:
    # Type a command at human speed, then stream progress lines like a CLI would.
    t = 0.1
    line: Line = [(t, c, _GREEN) for c in "$ "]
    for c in f"claude -p --model {model}"[: _INNER - 3]:
        t += rng.uniform(0.012, 0.04)
        line.append((t, c, _TEXT))
    lines = [line]
    t += 0.2

    steps = ["reading draft"]
    while t < duration:
        if not steps:
            steps = rng.sample(_STEPS, len(_STEPS))
        text = steps.pop(0)
        line = [(t, c, _ACCENT) for c in "> "]
        for c in text + " ":
            t += 0.016
            line.append((t, c, _TEXT))
        # Leave room for " ok" and the cursor.
        for _ in range(_INNER - len(line) - 4):
            t += 0.012
            line.append((t, ".", _DIM))
        t += rng.uniform(0.15, 0.5)
        line += [(t, c, _GREEN) for c in " ok"]
        lines.append(line)
        t += 0.08
    return lines


class _Renderer:
    # Draws frames for one DPI scale; the shadow and panel are drawn once and reused.

    def __init__(self, scale: float) -> None:
        px = round(_FONT_PX * scale)
        self.font = _load_font(px)
        ascent, descent = self.font.getmetrics()
        self.cell_w = self.font.getlength("M")
        # Box-drawing glyphs span ascent + descent, so this row height joins the vertical bars.
        self.cell_h = ascent + descent
        self.shadow = round(_SHADOW * scale)
        pad = round(_PAD * scale)
        self.origin = (self.shadow + pad, self.shadow + pad)
        panel_w = round(_COLS * self.cell_w) + 2 * pad
        panel_h = (_BODY_ROWS + 2) * self.cell_h + 2 * pad
        self.size = (panel_w + 2 * self.shadow, panel_h + 2 * self.shadow)
        self.base = self._base(panel_w, panel_h, round(_RADIUS * scale))

    def _base(self, w: int, h: int, radius: int) -> Image.Image:
        s = self.shadow
        img = Image.new("RGBA", self.size, (0, 0, 0, 0))
        shadow = Image.new("RGBA", self.size, (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle((s, s + s // 3, s + w, s + h + s // 3), radius, fill=(0, 0, 0, 110))
        img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(s / 2.5)))
        panel = Image.new("RGBA", self.size, (0, 0, 0, 0))
        ImageDraw.Draw(panel).rounded_rectangle((s, s, s + w - 1, s + h - 1), radius, fill=_PANEL, outline=_EDGE)
        return Image.alpha_composite(img, panel)

    def frame(self, lines: list[Line], t: float) -> Image.Image:
        img = self.base.copy()
        draw = ImageDraw.Draw(img)

        def put(row: int, col: int, text: str, color: Color) -> None:
            x, y = self.origin
            draw.text((x + col * self.cell_w, y + row * self.cell_h), text, font=self.font, fill=color)

        # Title bar: ┌─ copy-typo ───── ● ● ● ┐
        title = " copy-typo "
        put(0, 0, "┌─", _FRAME)
        put(0, 2, title, _TITLE)
        put(0, 2 + len(title), "─" * (_COLS - 2 - len(title) - 9), _FRAME)
        for i, color in enumerate(_LIGHTS):
            put(0, _COLS - 8 + 2 * i, "●", color)
        put(0, _COLS - 2, "─┐", _FRAME)

        # Body: the last few lines that have started, each showing the characters typed so far.
        started = [line for line in lines if line[0][0] <= t][-_BODY_ROWS:]
        last_typed = 0.0
        for row in range(_BODY_ROWS):
            put(row + 1, 0, "│", _FRAME)
            put(row + 1, _COLS - 1, "│", _FRAME)
            if row >= len(started):
                continue
            col = 2
            for when, char, color in started[row]:
                if when > t:
                    break
                put(row + 1, col, char, color)
                col += 1
                last_typed = max(last_typed, when)
            cursor = (row + 1, col)

        # Block cursor: solid while typing, blinking while waiting.
        if started and (t - last_typed < 0.4 or int(t / 0.53) % 2 == 0):
            row, col = cursor
            x, y = self.origin
            x0 = x + col * self.cell_w
            y0 = y + row * self.cell_h
            draw.rectangle((x0, y0 + 1, x0 + self.cell_w - 1, y0 + self.cell_h - 2), fill=_ACCENT)

        # Status bar: └─ / fixing typos ──────── 1.4s ─┘
        bottom = _BODY_ROWS + 1
        status = " fixing typos "
        elapsed = f" {t:.1f}s "
        put(bottom, 0, "└─ ", _FRAME)
        put(bottom, 3, _SPINNER[int(t * 10) % len(_SPINNER)], _ACCENT)
        put(bottom, 4, status, _TITLE)
        fill = _COLS - 4 - len(status) - len(elapsed) - 2
        put(bottom, 4 + len(status), "─" * fill, _FRAME)
        put(bottom, 4 + len(status) + fill, elapsed, _DIM)
        put(bottom, _COLS - 2, "─┘", _FRAME)
        return img


def _load_font(px: int) -> ImageFont.FreeTypeFont:
    fonts = Path(r"C:\Windows\Fonts")
    for name in _FONTS:
        if (fonts / name).exists():
            return ImageFont.truetype(str(fonts / name), px)
    return ImageFont.load_default(size=px)


def _premultiplied_bgra(img: Image.Image) -> bytes:
    # UpdateLayeredWindow wants premultiplied alpha in BGRA order.
    r, g, b, a = img.split()
    r, g, b = (ImageChops.multiply(c, a) for c in (r, g, b))
    return Image.merge("RGBA", (r, g, b, a)).tobytes("raw", "BGRA")


class Overlay(threading.Thread):
    """The overlay window and its message loop; `show` and `hide` are safe from any thread."""

    def __init__(self) -> None:
        super().__init__(name="overlay", daemon=True)
        self._thread_id = 0
        self._ready = threading.Event()
        self._model = ""
        self._hwnd = None
        self._timer = 0
        self._renderers: dict[float, _Renderer] = {}
        self._renderer: _Renderer | None = None
        self._pos = (0, 0)
        self._lines: list[Line] = []
        self._shown_at = 0.0
        self._hidden_at: float | None = None

    def start_and_wait(self) -> bool:
        """Start the thread and return whether the window was created."""
        self.start()
        self._ready.wait()
        return self._hwnd is not None

    @contextmanager
    def showing(self, model: str) -> Iterator[None]:
        """Show the overlay for the duration of the `with` block."""
        self.show(model)
        try:
            yield
        finally:
            self.hide()

    def show(self, model: str) -> None:
        self._model = model
        self._post(_WM_SHOW)

    def hide(self) -> None:
        self._post(_WM_HIDE)

    def stop(self) -> None:
        self._post(win32.WM_QUIT)

    def _post(self, message: int) -> None:
        if self._thread_id:
            win32.PostThreadMessageW(self._thread_id, message, 0, 0)

    def run(self) -> None:
        # Render at the monitor's real resolution instead of being bitmap-stretched by Windows.
        win32.SetThreadDpiAwarenessContext(win32.DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
        # Layered, topmost, click-through and never activated, so the target app keeps the focus
        # and the paste still lands.
        self._hwnd = win32.CreateWindowExW(
            win32.WS_EX_LAYERED | win32.WS_EX_TRANSPARENT | win32.WS_EX_TOPMOST
            | win32.WS_EX_TOOLWINDOW | win32.WS_EX_NOACTIVATE,
            "STATIC", None, win32.WS_POPUP, 0, 0, 0, 0, None, None, None, None,
        )
        self._thread_id = win32.GetCurrentThreadId()
        if not self._hwnd:
            log.error(f"could not create overlay window: {ctypes.FormatError(ctypes.get_last_error())}")
            self._thread_id = 0
            self._ready.set()
            return
        self._ready.set()

        msg = wintypes.MSG()
        try:
            while win32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                try:
                    if msg.message == _WM_SHOW:
                        self._on_show()
                    elif msg.message == _WM_HIDE:
                        self._hidden_at = time.monotonic()
                    elif msg.message == win32.WM_TIMER and not msg.hWnd:
                        self._tick()
                    else:
                        win32.DispatchMessageW(ctypes.byref(msg))
                except Exception:
                    log.exception("overlay failed")
                    self._stop_animation()
        finally:
            win32.DestroyWindow(self._hwnd)

    def _on_show(self) -> None:
        monitor = win32.MonitorFromWindow(win32.GetForegroundWindow(), win32.MONITOR_DEFAULTTOPRIMARY)
        info = win32.MONITORINFO(cbSize=ctypes.sizeof(win32.MONITORINFO))
        win32.GetMonitorInfoW(monitor, ctypes.byref(info))
        dpi_x, dpi_y = wintypes.UINT(96), wintypes.UINT(96)
        win32.GetDpiForMonitor(monitor, win32.MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
        scale = dpi_x.value / 96
        if scale not in self._renderers:
            self._renderers[scale] = _Renderer(scale)
        self._renderer = self._renderers[scale]

        # The shadow is transparent padding, so let it overlap the margin.
        w, h = self._renderer.size
        inset = self._renderer.shadow - round(_MARGIN * scale)
        work = info.rcWork
        self._pos = (work.right - w + inset, work.bottom - h + inset)

        self._lines = _script(self._model, random.Random())
        self._shown_at = time.monotonic()
        self._hidden_at = None
        self._tick()
        win32.SetWindowPos(
            self._hwnd, win32.HWND_TOPMOST, *self._pos, w, h, win32.SWP_NOACTIVATE | win32.SWP_SHOWWINDOW
        )
        if not self._timer:
            self._timer = win32.SetTimer(None, 0, _FRAME_MS, None)

    def _tick(self) -> None:
        now = time.monotonic()
        opacity = min(1.0, (now - self._shown_at) / _FADE_S)
        if self._hidden_at is not None:
            opacity = min(opacity, 1.0 - (now - self._hidden_at) / _FADE_S)
            if opacity <= 0:
                self._stop_animation()
                return
        self._push(self._renderer.frame(self._lines, now - self._shown_at), opacity)

    def _stop_animation(self) -> None:
        if self._timer:
            win32.KillTimer(None, self._timer)
            self._timer = 0
        win32.ShowWindow(self._hwnd, win32.SW_HIDE)

    def _push(self, img: Image.Image, opacity: float) -> None:
        w, h = img.size
        header = win32.BITMAPINFOHEADER(
            biSize=ctypes.sizeof(win32.BITMAPINFOHEADER),
            biWidth=w,
            biHeight=-h,  # top-down rows, like Pillow
            biPlanes=1,
            biBitCount=32,
            biCompression=win32.BI_RGB,
        )
        bits = wintypes.LPVOID()
        dc = win32.CreateCompatibleDC(None)
        bitmap = win32.CreateDIBSection(dc, ctypes.byref(header), win32.DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
        if not bitmap:
            win32.DeleteDC(dc)
            raise OSError(ctypes.get_last_error(), "CreateDIBSection failed")
        old = win32.SelectObject(dc, bitmap)
        try:
            data = _premultiplied_bgra(img)
            ctypes.memmove(bits, data, len(data))
            blend = win32.BLENDFUNCTION(win32.AC_SRC_OVER, 0, round(255 * max(0.0, opacity)), win32.AC_SRC_ALPHA)
            win32.UpdateLayeredWindow(
                self._hwnd, None, ctypes.byref(wintypes.POINT(*self._pos)), ctypes.byref(wintypes.SIZE(w, h)),
                dc, ctypes.byref(wintypes.POINT(0, 0)), 0, ctypes.byref(blend), win32.ULW_ALPHA,
            )
        finally:
            win32.SelectObject(dc, old)
            win32.DeleteObject(bitmap)
            win32.DeleteDC(dc)
