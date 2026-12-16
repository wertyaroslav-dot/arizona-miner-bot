"""Запись маршрута: слушает клавиатуру и мышь (pynput) и сохраняет таймлайн событий."""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from pathlib import Path

from .errors import ConfigError
from .route import Route, RouteEvent

_VK_TO_KEY: dict[int, str] = {0x41 + i: chr(ord("a") + i) for i in range(26)}
_VK_TO_KEY.update({0x30 + i: str(i) for i in range(10)})
_VK_TO_KEY.update({0x70 + i: f"f{i + 1}" for i in range(12)})
_VK_TO_KEY.update(
    {
        0x20: "space",
        0x0D: "enter",
        0x1B: "esc",
        0x09: "tab",
        0x08: "backspace",
        0x10: "shift",
        0xA0: "shift",
        0xA1: "shift",
        0x11: "ctrl",
        0xA2: "ctrl",
        0xA3: "ctrl",
        0x12: "alt",
        0xA4: "alt",
        0xA5: "alt",
        0x25: "left",
        0x26: "up",
        0x27: "right",
        0x28: "down",
    }
)

# Служебные клавиши и переключение раскладки/окон не должны попадать в маршрут.
_DEFAULT_IGNORED = {"alt", "tab", "esc", "f9", "f10"}
_MOUSE_FLUSH_INTERVAL = 0.02


def _vk_of(key) -> int | None:
    vk = getattr(key, "vk", None)
    if vk is None:
        value = getattr(key, "value", None)
        vk = getattr(value, "vk", None)
    return vk if isinstance(vk, int) else None


class RouteRecorder:
    """Копит события ввода с метками времени (секунды от начала записи)."""

    def __init__(self, *, stop_key: str = "f10", capture_mouse: bool = True) -> None:
        from .engine import parse_hotkey

        self.stop_vk = parse_hotkey(stop_key, "record.stop_key")
        self.stop_name = stop_key.strip().lower()
        self.ignored = set(_DEFAULT_IGNORED) | {self.stop_name}
        self.capture_mouse = capture_mouse
        self.events: list[RouteEvent] = []
        self.held: set[str] = set()
        self.stop_requested = False
        self._lock = threading.Lock()
        self._pending = [0.0, 0.0]
        self._last_pos: tuple[int, int] | None = None
        self._last_flush = 0.0
        self._center = (0, 0)
        if capture_mouse:
            self._center = (
                ctypes.windll.user32.GetSystemMetrics(0) // 2,
                ctypes.windll.user32.GetSystemMetrics(1) // 2,
            )

    def handle_key(self, vk: int | None, pressed: bool, t: float) -> bool:
        """Возвращает True, если нажата клавиша остановки записи."""
        if vk is None:
            return False
        name = _VK_TO_KEY.get(vk)
        if vk == self.stop_vk or name == self.stop_name:
            self.stop_requested = True
            return True
        if name is None or name in self.ignored:
            return False
        with self._lock:
            if pressed:
                if name not in self.held:
                    self.held.add(name)
                    self.events.append(RouteEvent(t, "key_down", key=name))
            elif name in self.held:
                self.held.discard(name)
                self.events.append(RouteEvent(t, "key_up", key=name))
        return False

    def handle_mouse(self, x: int, y: int, t: float) -> None:
        if not self.capture_mouse:
            return
        with self._lock:
            prev = self._last_pos
            self._last_pos = (x, y)
            if prev is None:
                return
            dx = x - prev[0]
            dy = y - prev[1]
            # Игры центрируют курсор (SetCursorPos) — прыжок в центр экрана не является движением мыши.
            cx, cy = self._center
            jump_to_center = abs(x - cx) <= 3 and abs(y - cy) <= 3 and abs(dx) + abs(dy) > 12
            if not jump_to_center:
                self._pending[0] += dx
                self._pending[1] += dy
        self.flush_mouse(t, force=False)

    def flush_mouse(self, t: float, force: bool = True) -> None:
        if not self.capture_mouse:
            return
        with self._lock:
            if not force and t - self._last_flush < _MOUSE_FLUSH_INTERVAL:
                return
            dx, dy = self._pending[0], self._pending[1]
            self._pending[0] = self._pending[1] = 0.0
            self._last_flush = t
            if abs(dx) >= 0.01 or abs(dy) >= 0.01:
                self.events.append(RouteEvent(t, "move", dx=dx, dy=dy))

    def finish(self, t: float) -> tuple[list[RouteEvent], float]:
        """Завершает запись: дописывает отпускание зажатых клавиш и возвращает (события, длительность)."""
        self.flush_mouse(t, force=True)
        with self._lock:
            for name in sorted(self.held):
                self.events.append(RouteEvent(t, "key_up", key=name))
            self.held.clear()
            events = sorted(self.events, key=lambda e: e.t)
        last_t = events[-1].t if events else 0.0
        return events, max(t, last_t, 0.001)


def record_route(
    out_path: Path,
    *,
    stop_key: str = "f10",
    duration: float = 0.0,
    delay: float = 3.0,
    capture_mouse: bool = True,
    logger: logging.Logger | None = None,
) -> Route:
    """Пишет ввод до нажатия stop_key или до истечения duration секунд после старта записи."""
    from pynput import keyboard, mouse

    log = logger or logging.getLogger("bot.record")
    rec = RouteRecorder(stop_key=stop_key, capture_mouse=capture_mouse)
    start_at = [0.0]
    stop_event = threading.Event()

    def now() -> float:
        return time.monotonic() - start_at[0]

    def on_press(key) -> bool | None:
        if rec.handle_key(_vk_of(key), True, now()):
            stop_event.set()
            return False
        return None

    def on_release(key) -> None:
        rec.handle_key(_vk_of(key), False, now())

    def on_move(x: int, y: int) -> None:
        rec.handle_mouse(x, y, now())

    if delay > 0:
        log.info("запись начнётся через %.0f с — переключитесь в окно игры", delay)
        time.sleep(delay)
    else:
        log.info("запись началась — переключитесь в окно игры")

    kb_listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    mouse_listener = mouse.Listener(on_move=on_move) if capture_mouse else None

    timer = None
    if duration and duration > 0:
        timer = threading.Timer(duration, stop_event.set)
        timer.daemon = True

    start_at[0] = time.monotonic()
    kb_listener.start()
    if mouse_listener is not None:
        mouse_listener.start()
    if timer is not None:
        timer.start()

    try:
        try:
            while not stop_event.wait(0.05):
                rec.flush_mouse(now(), force=True)
        except KeyboardInterrupt:
            log.info("запись остановлена с клавиатуры (Ctrl+C)")
        events, total = rec.finish(now())
    finally:
        if timer is not None:
            timer.cancel()
        for listener in (kb_listener, mouse_listener):
            if listener is not None:
                try:
                    listener.stop()
                except Exception:
                    pass
    if not events:
        raise ConfigError("запись пустая: не записано ни одного нажатия/движения — маршрут не сохранён")
    Route.save(out_path, events, total)
    return Route.load(out_path)
