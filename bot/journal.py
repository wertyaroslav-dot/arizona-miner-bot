"""Журнал решений: текущее состояние, цель и последние события (без спама повторами)."""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .gta_mem import Vec3


@dataclass(frozen=True)
class JournalEvent:
    wall: float
    coords: tuple[float, float, float] | None
    kind: str
    reason: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "time": time.strftime("%H:%M:%S", time.localtime(self.wall)),
            "wall": round(self.wall, 3),
            "coords": None if self.coords is None else [round(v, 2) for v in self.coords],
            "kind": self.kind,
            "reason": self.reason,
            "detail": self.detail,
        }

    def line(self) -> str:
        t = time.strftime("%H:%M:%S", time.localtime(self.wall))
        c = ""
        if self.coords is not None:
            c = f" ({self.coords[0]:.1f}, {self.coords[1]:.1f}, {self.coords[2]:.1f})"
        extra = f" [{self.detail}]" if self.detail else ""
        return f"{t} {self.kind}{c}: {self.reason}{extra}"


def _coords(pos: Any) -> tuple[float, float, float] | None:
    if pos is None:
        return None
    if isinstance(pos, Vec3):
        return (pos.x, pos.y, pos.z)
    if isinstance(pos, (tuple, list)) and len(pos) == 3:
        return (float(pos[0]), float(pos[1]), float(pos[2]))
    return None


@dataclass
class DecisionJournal:
    """Хранит последнее состояние/цель и историю событий.

    Повторяющееся состояние записывается один раз — при переходе.
    """

    max_events: int = 60
    state: str = "остановлен"
    state_detail: str = ""
    target: tuple[float, float, float] | None = None
    target_reason: str = ""
    events: deque[JournalEvent] = field(default_factory=deque)
    listeners: list[Any] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not isinstance(self.events, deque):
            self.events = deque(maxlen=self.max_events)
        else:
            self.events = deque(self.events, maxlen=self.max_events)

    def _emit(self, event: JournalEvent) -> None:
        self.events.append(event)
        for cb in list(self.listeners):
            try:
                cb(event)
            except Exception:
                pass

    def event(self, kind: str, reason: str, coords: Any = None, detail: str = "", wall: float | None = None) -> JournalEvent | None:
        """Разовое событие (смена цели, ошибка чтения, потеря фокуса, остановка)."""
        ev = JournalEvent(wall if wall is not None else time.time(), _coords(coords), kind, reason, detail)
        self._emit(ev)
        return ev

    def set_state(self, state: str, coords: Any = None, reason: str = "", wall: float | None = None) -> bool:
        """Смена состояния; повтор того же состояния игнорируется. True — была запись."""
        if state == self.state:
            return False
        prev = self.state
        self.state = state
        self.state_detail = reason
        self._emit(JournalEvent(
            wall if wall is not None else time.time(), _coords(coords), "state",
            f"{prev} → {state}", reason,
        ))
        return True

    def set_target(self, target: Any, reason: str, wall: float | None = None) -> bool:
        """Смена цели (None — цели нет). Повтор той же цели не пишется."""
        new = _coords(target)
        if new == self.target:
            return False
        self.target = new
        self.target_reason = reason
        self._emit(JournalEvent(
            wall if wall is not None else time.time(), new, "target",
            ("цель: руда" if new is not None else "цель снята"), reason,
        ))
        return True

    def recent(self, limit: int = 12) -> list[str]:
        evs = list(self.events)[-limit:]
        return [e.line() for e in evs]

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "state_detail": self.state_detail,
            "target": self.target,
            "target_reason": self.target_reason,
            "events": [e.to_dict() for e in list(self.events)[-12:]],
        }

    def to_jsonl(self) -> list[dict[str, Any]]:
        return [e.to_dict() for e in self.events]
