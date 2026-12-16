"""Базовые сущности задач: действия, контекст кадра, реестр задач."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from ..config import bool_value, fraction_value, number_value
from ..errors import ConfigError
from ..input_ctl import InputController, normalize_button, validate_key


@dataclass(frozen=True)
class Action:
    type: str
    value: str | None = None
    x: float = 0.0
    y: float = 0.0
    button: str = "left"
    delay: float = 0.0

    @classmethod
    def from_cfg(cls, data: Any, where: str) -> "Action":
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: ожидается словарь действия, например {{type: key, value: i, delay: 0.4}}")
        kind = data.get("type")
        delay = number_value(data.get("delay", 0.0), f"{where}.delay", minimum=0.0, maximum=30.0)
        if kind == "key":
            return cls(kind, value=validate_key(data.get("value"), f"{where}.value"), delay=delay)
        if kind == "click":
            button = normalize_button(data.get("button", "left"), f"{where}.button")
            x = fraction_value(data.get("x"), f"{where}.x")
            y = fraction_value(data.get("y"), f"{where}.y")
            return cls(kind, x=x, y=y, button=button, delay=delay)
        if kind == "wait":
            return cls(kind, delay=max(delay, 0.01))
        raise ConfigError(f"{where}.type: ожидается 'key', 'click' или 'wait', получено {kind!r}")


def parse_actions(value: Any, where: str) -> list[Action]:
    if not isinstance(value, list) or not value:
        raise ConfigError(f"{where}: нужен непустой список действий")
    return [Action.from_cfg(item, f"{where}[{i}]") for i, item in enumerate(value)]


def run_actions(
    actions: list[Action],
    frame_shape: tuple[int, ...],
    input_ctl: InputController,
    origin: tuple[int, int] = (0, 0),
) -> None:
    height, width = frame_shape[:2]
    ox, oy = origin
    for action in actions:
        if action.type == "key":
            input_ctl.key(action.value or "")
        elif action.type == "click":
            input_ctl.click(
                ox + int(round(action.x * width)),
                oy + int(round(action.y * height)),
                button=action.button,
            )
        if action.delay > 0:
            time.sleep(action.delay)


@dataclass
class Context:
    input: InputController
    origin: tuple[int, int]
    size: tuple[int, int]
    is_foreground: bool
    now: float
    resume_at: float = 0.0
    chat_input_active: bool = False

    def pause_tasks(self, seconds: float) -> None:
        """seconds > 0 — автопродолжение через N секунд; seconds <= 0 — до нажатия F9."""
        target = float("inf") if seconds <= 0 else self.now + seconds
        self.resume_at = max(self.resume_at, target)

    def tasks_paused(self) -> bool:
        return self.now < self.resume_at


class Task:
    name = "task"
    # True — задача читает память игры и работает без захвата экрана/фокуса окна (например, miner)
    memory_only: bool = False

    def __init__(
        self,
        cfg: dict[str, Any],
        app_cfg: dict[str, Any],
        input_ctl: InputController,
        logger: logging.Logger,
    ) -> None:
        self.cfg = cfg
        self.app = app_cfg
        self.input = input_ctl
        self.log = logger

    def update(self, ctx: Context, frame: np.ndarray) -> None:
        raise NotImplementedError

    def activate(self, now: float) -> None:
        """Вызывается при включении задачи на лету или старте движка."""

    def on_pause(self, now: float, reason: str) -> None:
        """Пауза/потеря фокуса/сворачивание: задача обязана отпустить зажатые клавиши и сбросить флаги удержания."""

    def on_resume(self, now: float, reason: str) -> None:
        """Возврат к работе после паузы/фокуса: задача заново определяет нужное движение."""

    def deactivate(self, now: float) -> None:
        """Вызывается при выключении задачи на лету или остановке движка."""

    def close(self) -> None:
        pass


@dataclass
class TaskSlot:
    name: str
    task: Task | None = None
    enabled: bool = False
    error: str | None = None


_REGISTRY: dict[str, type[Task]] = {}


def register(name: str):
    def decorator(cls: type[Task]) -> type[Task]:
        _REGISTRY[name] = cls
        return cls

    return decorator


def _import_task_modules() -> None:
    from . import afk as _afk  # noqa: F401
    from . import alarm as _alarm  # noqa: F401
    from . import bars as _bars  # noqa: F401
    from . import minigame as _minigame  # noqa: F401
    from . import mine as _mine  # noqa: F401
    from . import miner as _miner  # noqa: F401
    from . import watcher as _watcher  # noqa: F401


def build_slots(
    app_cfg: dict[str, Any],
    input_ctl: InputController,
    logger: logging.Logger,
    *,
    lenient: bool = False,
) -> list[TaskSlot]:
    """Создаёт слоты всех задач из конфига.

    Включённые задачи обязаны быть корректными (иначе ConfigError).
    Выключенные: если конфиг неполный/невалидный, слот получает error и task=None —
    такую задачу нельзя включить на лету, но бот из-за неё не падает.
    """
    _import_task_modules()
    raw = app_cfg.get("tasks") or {}
    if not isinstance(raw, dict):
        raise ConfigError("tasks: ожидается словарь задач")
    slots: list[TaskSlot] = []
    for name, task_cfg in raw.items():
        where = f"tasks.{name}"
        if task_cfg is None:
            task_cfg = {}
        if not isinstance(task_cfg, dict):
            raise ConfigError(f"{where}: ожидается словарь настроек задачи")
        enabled = bool_value(task_cfg.get("enabled", False), f"{where}.enabled")
        if name not in _REGISTRY:
            if enabled:
                raise ConfigError(f"{where}: неизвестная задача. Доступны: {', '.join(sorted(_REGISTRY))}")
            continue
        cls = _REGISTRY[name]
        if enabled:
            try:
                task = cls(task_cfg, app_cfg, input_ctl, logger.getChild(name))
            except ConfigError as exc:
                if not lenient:
                    raise
                logger.warning("задача %s включена, но недоступна: %s", name, exc)
                slots.append(TaskSlot(name, None, False, str(exc)))
            else:
                slots.append(TaskSlot(name, task, True, None))
        else:
            try:
                task = cls(task_cfg, app_cfg, input_ctl, logger.getChild(name))
            except ConfigError as exc:
                slots.append(TaskSlot(name, None, False, str(exc)))
            else:
                slots.append(TaskSlot(name, task, False, None))
    return slots


def build_tasks(
    app_cfg: dict[str, Any],
    input_ctl: InputController,
    logger: logging.Logger,
) -> list[Task]:
    return [slot.task for slot in build_slots(app_cfg, input_ctl, logger) if slot.enabled and slot.task is not None]
