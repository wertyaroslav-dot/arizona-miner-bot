"""Захват клиентской области окна игры (Windows, mss + pywin32)."""
from __future__ import annotations

import re

import mss
import numpy as np
import win32con
import win32gui

from .errors import ConfigError

# Окна браузеров/лаунчеров не должны перехватывать поиск игрового окна, даже если заголовок совпал.
_EXCLUDED_CLASS_PARTS = (
    "chrome_widgetwin",
    "mozillawindowclass",
    "applicationframewindow",
    "ieframe",
    "operaWindowClass".lower(),
)


def _is_excluded_class(hwnd: int) -> bool:
    try:
        cls = win32gui.GetClassName(hwnd).lower()
    except Exception:
        return False
    return any(part in cls for part in _EXCLUDED_CLASS_PARTS)


class WindowCapture:
    def __init__(self, title_regex: str, include_browser_windows: bool = False) -> None:
        try:
            self._re = re.compile(title_regex, re.IGNORECASE)
        except re.error as exc:
            raise ConfigError(f"window_title: некорректное регулярное выражение: {exc}") from exc
        self.include_browser_windows = include_browser_windows
        self._sct = None
        self._hwnd: int | None = None
        self._title = ""

    def _screen(self):
        if self._sct is None:
            self._sct = mss.mss()
        return self._sct

    def find(self) -> int | None:
        if self._hwnd and win32gui.IsWindow(self._hwnd) and win32gui.IsWindowVisible(self._hwnd):
            return self._hwnd
        self._hwnd = None
        self._title = ""
        found: list[tuple[int, str]] = []

        def callback(hwnd: int, _param: object) -> bool:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if not self.include_browser_windows and _is_excluded_class(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd)
            if title and self._re.search(title):
                found.append((hwnd, title))
            return True

        win32gui.EnumWindows(callback, None)
        if not found:
            return None
        restored = [item for item in found if not win32gui.IsIconic(item[0])]
        self._hwnd, self._title = (restored or found)[0]
        return self._hwnd

    @property
    def title(self) -> str:
        return self._title

    @staticmethod
    def list_candidates() -> list[str]:
        """Видимые окна, похожие на игру (для диагностики)."""
        titles: list[str] = []

        def callback(hwnd: int, _param: object) -> bool:
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd)
                if title and re.search(r"gta|samp|arizona|sa-mp|san andreas|лаунчер|launcher", title, re.IGNORECASE):
                    try:
                        cls = win32gui.GetClassName(hwnd)
                    except Exception:
                        cls = "?"
                    titles.append(f"{title} [{cls}]")
            return True

        win32gui.EnumWindows(callback, None)
        return titles

    def client_rect(self) -> tuple[int, int, int, int] | None:
        """Экранные координаты клиентской области: (left, top, width, height)."""
        hwnd = self.find()
        if not hwnd or win32gui.IsIconic(hwnd):
            return None
        _left, _top, right, bottom = win32gui.GetClientRect(hwnd)
        width, height = right, bottom
        if width <= 0 or height <= 0:
            return None
        sx, sy = win32gui.ClientToScreen(hwnd, (0, 0))
        return int(sx), int(sy), int(width), int(height)

    def is_foreground(self) -> bool:
        hwnd = self.find()
        return bool(hwnd) and win32gui.GetForegroundWindow() == hwnd

    def focus(self) -> bool:
        hwnd = self.find()
        if not hwnd:
            return False
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
            return True
        except Exception:
            return False

    def grab(self) -> tuple[np.ndarray, tuple[int, int, int, int]] | None:
        rect = self.client_rect()
        if rect is None:
            return None
        left, top, width, height = rect
        shot = self._screen().grab({"left": left, "top": top, "width": width, "height": height})
        frame = np.asarray(shot, dtype=np.uint8)[:, :, :3].copy()
        return frame, rect

    def close(self) -> None:
        sct, self._sct = self._sct, None
        if sct is not None:
            try:
                sct.close()
            except Exception:
                pass
