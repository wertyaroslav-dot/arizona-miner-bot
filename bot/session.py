"""Сессия бота: единый механизм завершения, отчёт (JSON/CSV) и лимиты.

Используется движком для ручной остановки, горячей клавиши, команд из чата,
фриза/спека администратором и срабатывания лимитов.
"""
from __future__ import annotations

import csv
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import ConfigError, bool_value, number_value

# Коды причин завершения сессии (общие для Python-ядра и Lua-скрипта).
STOP_MANUAL = "manual"
STOP_HOTKEY = "hotkey"
STOP_COMMAND = "command"
STOP_CTRL_C = "ctrl_c"
STOP_ADMIN_FREEZE = "admin_freeze"
STOP_ADMIN_SPEC = "admin_spec"
STOP_LIMIT_TIME = "limit_time"
STOP_LIMIT_MINED = "limit_confirmed_mined"
STOP_LIMIT_FAILURES = "limit_consecutive_failures"
STOP_ERROR = "error"
STOP_WINDOW_CLOSED = "window_closed"

STOP_REASON_LABELS: dict[str, str] = {
    STOP_MANUAL: "ручная остановка",
    STOP_HOTKEY: "горячая клавиша выхода",
    STOP_COMMAND: "команда из чата",
    STOP_CTRL_C: "остановка с клавиатуры (Ctrl+C)",
    STOP_ADMIN_FREEZE: "заморозка администратором",
    STOP_ADMIN_SPEC: "администратор в режиме наблюдения (спек)",
    STOP_LIMIT_TIME: "сработал лимит времени сессии",
    STOP_LIMIT_MINED: "сработал лимит подтверждённой добычи",
    STOP_LIMIT_FAILURES: "сработал лимит последовательных неудач",
    STOP_ERROR: "аварийная остановка из-за ошибки",
    STOP_WINDOW_CLOSED: "окно игры закрыто",
}

# Типы руды, которые достоверно определяет Lua-скрипт (по игровому тексту "stone + N" и т.п.).
ORE_TYPE_KEYS = ("stone", "bronze", "silver", "gold", "metal")


def reason_label(code: str, detail: str = "") -> str:
    label = STOP_REASON_LABELS.get(code, code or "неизвестно")
    return f"{label} ({detail})" if detail else label


@dataclass
class SessionLimits:
    enabled: bool = False
    max_duration_min: float = 0.0
    max_confirmed: int = 0
    max_consecutive_failures: int = 0

    @classmethod
    def from_cfg(cls, cfg: Any, where: str = "session_limits") -> "SessionLimits":
        if cfg is None:
            return cls()
        if not isinstance(cfg, dict):
            raise ConfigError(f"{where}: ожидается словарь")
        enabled = bool_value(cfg.get("enabled", False), f"{where}.enabled")
        max_duration = number_value(cfg.get("max_duration_min", 0), f"{where}.max_duration_min", minimum=0.0, maximum=100000.0)
        max_mined = number_value(cfg.get("max_confirmed", 0), f"{where}.max_confirmed", minimum=0.0, maximum=1e9)
        max_fail = number_value(cfg.get("max_consecutive_failures", 0), f"{where}.max_consecutive_failures", minimum=0.0, maximum=1e9)
        if max_duration != int(max_duration):
            raise ConfigError(f"{where}.max_duration_min: ожидается целое число минут")
        if max_mined != int(max_mined) or max_fail != int(max_fail):
            raise ConfigError(f"{where}: лимиты по добыче и неудачам должны быть целыми")
        return cls(enabled, float(max_duration), int(max_mined), int(max_fail))

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "max_duration_min": self.max_duration_min,
            "max_confirmed": self.max_confirmed,
            "max_consecutive_failures": self.max_consecutive_failures,
        }


@dataclass
class SessionTracker:
    """Учёт времени сессии, подтверждённой добычи, движения/простоя и причины завершения."""

    limits: SessionLimits = field(default_factory=SessionLimits)
    started_at: float | None = None  # time.monotonic()
    started_wall: float | None = None  # time.time()
    ended_wall: float | None = None
    ended_at: float | None = None
    moving_s: float = 0.0
    idle_s: float = 0.0
    confirmed_mined: int = 0
    unverified_mined: int = 0
    ore_types: dict[str, int] = field(default_factory=dict)
    ore_types_note: str = ""
    consecutive_failures: int = 0
    max_consecutive_failures_seen: int = 0
    end_reason: str = ""
    end_detail: str = ""
    _last_tick: float | None = None

    def start(self, now: float, wall: float | None = None) -> None:
        self.started_at = now
        self.started_wall = time.time() if wall is None else wall
        self.ended_wall = None
        self.ended_at = None
        self.moving_s = 0.0
        self.idle_s = 0.0
        self.confirmed_mined = 0
        self.unverified_mined = 0
        self.ore_types = {}
        self.consecutive_failures = 0
        self.max_consecutive_failures_seen = 0
        self.end_reason = ""
        self.end_detail = ""
        self._last_tick = now

    @property
    def active(self) -> bool:
        return self.started_at is not None and self.ended_wall is None

    def tick(self, now: float, moving: bool) -> None:
        """Начисляет время с прошлого тика в 'движение' или 'простой'."""
        if not self.active:
            return
        last = self._last_tick if self._last_tick is not None else now
        dt = max(0.0, now - last)
        self._last_tick = now
        if moving:
            self.moving_s += dt
        else:
            self.idle_s += dt

    def add_confirmed(self, ore_type: str | None = None) -> None:
        self.confirmed_mined += 1
        self.consecutive_failures = 0
        if ore_type:
            self.ore_types[ore_type] = self.ore_types.get(ore_type, 0) + 1

    def add_failure(self) -> None:
        self.consecutive_failures += 1
        self.max_consecutive_failures_seen = max(self.max_consecutive_failures_seen, self.consecutive_failures)

    def reset_failures(self) -> None:
        self.consecutive_failures = 0

    def finish(self, reason: str, detail: str = "", now: float | None = None, wall: float | None = None) -> dict[str, Any]:
        if self.ended_wall is None:
            if now is None and wall is not None and self.started_at is not None and self.started_wall is not None:
                now = self.started_at + max(0.0, wall - self.started_wall)
            self.ended_at = time.monotonic() if now is None else now
            self.tick(self.ended_at, moving=False)
            self.ended_wall = time.time() if wall is None else wall
            self.end_reason = reason
            self.end_detail = detail
        elif not self.end_reason:
            self.end_reason = reason
            self.end_detail = detail
        return self.to_dict()

    @property
    def duration_s(self) -> float:
        if self.started_at is None:
            return 0.0
        end = self.ended_at if self.ended_at is not None else time.monotonic()
        return max(0.0, end - self.started_at)

    def to_dict(self) -> dict[str, Any]:
        duration = self.duration_s
        hours = duration / 3600.0
        per_hour = (self.confirmed_mined / hours) if hours > 0 else 0.0
        return {
            "started_at": _iso(self.started_wall),
            "ended_at": _iso(self.ended_wall),
            "duration_s": round(duration, 2),
            "moving_s": round(self.moving_s, 2),
            "idle_s": round(self.idle_s, 2),
            "confirmed_mined": self.confirmed_mined,
            "unverified_mined": self.unverified_mined,
            "confirmed_per_hour": round(per_hour, 1),
            "ore_types": dict(self.ore_types),
            "ore_types_note": self.ore_types_note,
            "max_consecutive_failures": self.max_consecutive_failures_seen,
            "end_reason": self.end_reason,
            "end_reason_label": reason_label(self.end_reason, self.end_detail),
            "end_detail": self.end_detail,
            "limits": self.limits.to_dict(),
        }

    def write_json(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def write_csv(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = self.to_dict()
        header = [
            "started_at", "ended_at", "duration_s", "moving_s", "idle_s",
            "confirmed_mined", "unverified_mined", "confirmed_per_hour", "end_reason", "end_detail",
            *[f"ore_{k}" for k in ORE_TYPE_KEYS],
        ]
        with path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(header)
            writer.writerow([
                data["started_at"], data["ended_at"], data["duration_s"], data["moving_s"], data["idle_s"],
                data["confirmed_mined"], data["unverified_mined"], data["confirmed_per_hour"], data["end_reason"], data["end_detail"],
                *[data["ore_types"].get(k, "") for k in ORE_TYPE_KEYS],
            ])
        return path


def _iso(wall: float | None) -> str:
    if wall is None:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(wall))


def report_paths(directory: Path, started_wall: float | None, prefix: str = "session") -> tuple[Path, Path]:
    """Уникальные пути отчёта (не перезаписывают существующие файлы, даже если сессии в одну секунду)."""
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(started_wall or time.time()))
    base = directory / f"{prefix}_{stamp}"
    candidate, k = base, 1
    while candidate.with_suffix(".json").exists() or candidate.with_suffix(".csv").exists():
        k += 1
        candidate = directory / f"{prefix}_{stamp}-{k}"
    return candidate.with_suffix(".json"), candidate.with_suffix(".csv")
