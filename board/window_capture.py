"""Capturing the class window during a live class (docs/BOARD_DESIGN.md §4), Windows only, standard library (ctypes).

The meeting's own window is captured, not the screen: the student switches to EduStream, so a screen grab would
photograph the dashboard. PrintWindow with PW_RENDERFULLCONTENT asks the window to draw itself, which also works
while other windows cover it (browsers and Zoom/Teams draw with DirectComposition). What breaks it, and how each is
told apart (each becomes a slot state):
  * minimised: Windows stops drawing it                         -> IsIconic           -> "minimised"
  * closed: the handle is gone                                  -> IsWindow           -> "closed"
  * the class is a background tab of a browser window: the window shows another tab; its title is that tab's
    title, so a title unlike the one chosen at Start             -> "hidden"
"""

from __future__ import annotations

import ctypes
import re
import sys
from ctypes import wintypes

from PIL import Image

PW_RENDERFULLCONTENT = 2
DWMWA_CLOAKED = 14
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
SAME_TITLE = 0.5                # share of the Start title's words still in the title: below this, another tab


_DPI_SET = False


def _user32():
    """user32, with this process made DPI-aware first: with display scaling (125 %, 150 %) an unaware process gets
    scaled-down window sizes, and the capture was cut off on the right (found on this laptop, 10 Dec)."""
    global _DPI_SET
    if sys.platform != "win32":
        raise OSError("window capture needs Windows")
    user32 = ctypes.windll.user32
    if not _DPI_SET:
        _DPI_SET = True
        try:
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # per monitor, version 2
        except (AttributeError, OSError):
            pass
    return user32


def title_of(hwnd: int) -> str:
    user32 = _user32()
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _cloaked(hwnd: int) -> bool:
    value = ctypes.c_int(0)
    try:
        ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
    except OSError:
        return False
    return bool(value.value)


def list_windows() -> list[dict]:
    """Visible top-level windows with a title ({hwnd, title}), the way the taskbar shows them."""
    user32 = _user32()
    found: list[dict] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        if user32.IsWindowVisible(hwnd) and not _cloaked(hwnd):
            if not user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
                title = title_of(hwnd)
                if title.strip() and title not in ("Program Manager",):
                    found.append({"hwnd": int(hwnd), "title": title})
        return True

    user32.EnumWindows(visit, 0)
    return found


def _words(title: str) -> set[str]:
    return {w.lower() for w in re.findall(r"\w+", title) if len(w) > 1}


def same_window_content(start_title: str, now_title: str) -> bool:
    """Is the window still showing what was chosen at Start? (a browser's title follows its active tab)"""
    start = _words(start_title)
    if not start:
        return True
    return len(start & _words(now_title)) / len(start) >= SAME_TITLE


def state(hwnd: int, start_title: str) -> str | None:
    """None when a picture can be taken, else why not: closed, minimised or hidden."""
    user32 = _user32()
    if not user32.IsWindow(hwnd):
        return "closed"
    if user32.IsIconic(hwnd):
        return "minimised"
    if not same_window_content(start_title, title_of(hwnd)):
        return "hidden"
    return None


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def grab(hwnd: int) -> Image.Image | None:
    """The window as it draws itself (also when covered); None if it could not be drawn."""
    user32, gdi32 = _user32(), ctypes.windll.gdi32
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return None
    window_dc = user32.GetWindowDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
    old = gdi32.SelectObject(mem_dc, bitmap)
    try:
        if not user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT):
            return None
        header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        buffer = ctypes.create_string_buffer(width * height * 4)
        if not gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer, ctypes.byref(header), 0):
            return None
        image = Image.frombuffer("RGB", (width, height), buffer, "raw", "BGRX", 0, 1)
        return image.copy()
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, window_dc)


def crop_fraction(image: Image.Image, box: tuple[float, float, float, float] | None) -> Image.Image:
    """Crop by fractions of the window (left, top, right, bottom in 0..1), so the box survives a resize."""
    if not box:
        return image
    left, top, right, bottom = box
    w, h = image.size
    return image.crop((round(left * w), round(top * h), round(right * w), round(bottom * h)))


def parse_box(text: str | None) -> tuple[float, float, float, float] | None:
    if not text:
        return None
    parts = [float(p) for p in text.split(",")]
    if len(parts) != 4 or not (0 <= parts[0] < parts[2] <= 1 and 0 <= parts[1] < parts[3] <= 1):
        raise ValueError("the board box is left,top,right,bottom as fractions of the window, e.g. 0.1,0.1,0.9,0.85")
    return parts[0], parts[1], parts[2], parts[3]
