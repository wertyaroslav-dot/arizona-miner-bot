"""Маршрут для шахты: формат файла записи и воспроизведение ввода."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .errors import ConfigError
from .input_ctl import validate_key


@dataclass(frozen=True)
class RouteEvent:
    t: float
    type: str
    key: str | None = None
    dx: float = 0.0
    dy: float = 0.0

    def to_dict(self) -> dict:
        if self.type == "move":
            return {"t": round(self.t, 4), "type": "move", "dx": round(self.dx, 2), "dy": round(self.dy, 2)}
        return {"t": round(self.t, 4), "type": self.type, "key": self.key}


class Route:
    def __init__(self, events: list[RouteEvent], duration: float) -> None:
        self.events = events
        self.duration = duration

    @classmethod
    def load(cls, path: Path) -> "Route":
        if not path.exists():
            raise ConfigError(
                f"файл маршрута не найден: {path} "
                f"(запишите его: python -m bot record --out routes/mine.json)"
            )
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"не удалось прочитать маршрут {path}: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("events"), list):
            raise ConfigError(f"маршрут {path}: ожидается объект JSON с полем events")

        events: list[RouteEvent] = []
        for i, raw in enumerate(data["events"]):
            where = f"маршрут {path.name}, событие [{i}]"
            if not isinstance(raw, dict):
                raise ConfigError(f"{where}: ожидается объект")
            kind = raw.get("type")
            t = raw.get("t")
            if isinstance(t, bool) or not isinstance(t, (int, float)) or t < 0:
                raise ConfigError(f"{where}: некорректное время t={t!r}")
            if kind in ("key_down", "key_up"):
                events.append(RouteEvent(float(t), kind, key=validate_key(raw.get("key"), f"{where}.key")))
            elif kind == "move":
                dx, dy = raw.get("dx", 0), raw.get("dy", 0)
                if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (dx, dy)):
                    raise ConfigError(f"{where}: dx и dy должны быть числами")
                events.append(RouteEvent(float(t), "move", dx=float(dx), dy=float(dy)))
            else:
                raise ConfigError(f"{where}: неизвестный тип {kind!r} (ожидается key_down, key_up или move)")
        if not events:
            raise ConfigError(f"маршрут {path}: нет событий")

        events.sort(key=lambda e: e.t)
        duration = data.get("duration", events[-1].t)
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration < events[-1].t:
            duration = events[-1].t
        if duration <= 0:
            raise ConfigError(f"маршрут {path}: нулевая длительность")

        # Незакрытые key_down закрываем в конце, чтобы бот не «залип» на клавише.
        held: list[str] = []
        for event in events:
            if event.type == "key_down" and event.key not in held:
                held.append(event.key or "")
            elif event.type == "key_up" and event.key in held:
                held.remove(event.key or "")
        for key in held:
            events.append(RouteEvent(float(duration), "key_up", key=key))
        events.sort(key=lambda e: e.t)
        return cls(events, float(duration))

    @staticmethod
    def save(path: Path, events: Iterable[RouteEvent], duration: float) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        ordered = sorted(events, key=lambda e: e.t)
        payload = {"version": 1, "duration": round(duration, 3), "events": [e.to_dict() for e in ordered]}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


class RoutePlayer:
    """Воспроизводит маршрут с паузой (на время добычи) и зацикливанием."""

    def __init__(self, route: Route, loop: bool = True, speed: float = 1.0) -> None:
        if speed <= 0:
            raise ConfigError("route_speed: должно быть > 0")
        self.route = route
        self.loop = loop
        self.speed = speed
        self._idx = 0
        self._start: float | None = None
        self._paused = False
        self._saved_elapsed = 0.0
        self._held: set[str] = set()
        self._held_on_pause: set[str] = set()
        self.finished = False

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def active(self) -> bool:
        return self._start is not None and not self._paused and not self.finished

    def _release_all(self, input_ctl) -> None:
        for key in sorted(self._held):
            input_ctl.key_up(key)
        self._held.clear()

    def step(self, now: float, input_ctl, look_sensitivity: float = 1.0, walk_mouse: bool = True) -> bool:
        """Применяет события, время которых наступило. False — маршрут завершён (loop=False)."""
        if self.finished:
            return False
        if self._paused:
            return True
        if self._start is None:
            self._start = now
        elapsed = (now - self._start) * self.speed
        events = self.route.events
        if elapsed >= self.route.duration:
            if self.loop:
                self._release_all(input_ctl)
                self._start = now
                self._idx = 0
                elapsed = 0.0
            else:
                self._release_all(input_ctl)
                self.finished = True
                return False
        while self._idx < len(events) and events[self._idx].t <= elapsed:
            event = events[self._idx]
            self._idx += 1
            if event.type == "key_down":
                key = event.key or ""
                input_ctl.key_down(key)
                self._held.add(key)
            elif event.type == "key_up":
                key = event.key or ""
                if key in self._held:
                    input_ctl.key_up(key)
                    self._held.discard(key)
            elif event.type == "move" and walk_mouse:
                input_ctl.mouse_rel(event.dx * look_sensitivity, event.dy * look_sensitivity)
        return True

    def pause(self, now: float, input_ctl) -> None:
        if self._start is None or self._paused or self.finished:
            return
        self._saved_elapsed = (now - self._start) * self.speed
        self._held_on_pause = set(self._held)
        self._paused = True
        self._release_all(input_ctl)

    def resume(self, now: float, input_ctl) -> None:
        if not self._paused:
            return
        self._start = now - self._saved_elapsed / self.speed
        self._paused = False
        for key in sorted(self._held_on_pause):
            input_ctl.key_down(key)
            self._held.add(key)
        self._held_on_pause.clear()

    def release(self, input_ctl) -> None:
        """Отпускает зажатые клавиши, не завершая маршрут."""
        self._release_all(input_ctl)

    def stop(self, input_ctl) -> None:
        self._release_all(input_ctl)
        self.finished = True
        self._paused = False
