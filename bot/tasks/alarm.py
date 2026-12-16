from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from ..config import bool_value, int_value, number_value, parse_roi
from ..errors import ConfigError
from ..feedback import beep
from ..vision import HsvRange, color_blob, crop_roi
from .base import Context, Task, register


@dataclass
class AlarmTrigger:
    name: str
    roi: tuple[float, float, float, float]
    color: HsvRange
    min_area: int
    cooldown: float
    sound: bool
    pause_tasks: bool
    next_at: float = field(default=0.0)

    @classmethod
    def from_cfg(cls, data: Any, where: str) -> "AlarmTrigger":
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: ожидается словарь триггера")
        name = data.get("name", "тревога")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"{where}.name: укажите непустое имя")
        return cls(
            name=name,
            roi=parse_roi(data.get("roi"), f"{where}.roi"),
            color=HsvRange.from_cfg(data.get("color"), f"{where}.color"),
            min_area=int_value(data.get("min_area", 10), f"{where}.min_area", minimum=1),
            cooldown=number_value(data.get("cooldown", 10), f"{where}.cooldown", minimum=0.05, maximum=3600.0),
            sound=bool_value(data.get("sound", True), f"{where}.sound"),
            pause_tasks=bool_value(data.get("pause_tasks", False), f"{where}.pause_tasks"),
        )


@register("alarm")
class AlarmTask(Task):
    """Цветовой триггер: появился цвет в ROI (розыск, капча, экран смерти и т.п.) — сигнал и пауза."""

    name = "alarm"

    def __init__(self, cfg, app_cfg, input_ctl, logger) -> None:
        super().__init__(cfg, app_cfg, input_ctl, logger)
        self.pause_seconds = number_value(cfg.get("pause_seconds", 0), "tasks.alarm.pause_seconds", minimum=0.0, maximum=86400.0)
        raw = cfg.get("triggers")
        if not isinstance(raw, list) or not raw:
            raise ConfigError("tasks.alarm.triggers: нужен непустой список триггеров")
        self.triggers = [AlarmTrigger.from_cfg(item, f"tasks.alarm.triggers[{i}]") for i, item in enumerate(raw)]

    def update(self, ctx: Context, frame) -> None:
        for trg in self.triggers:
            if ctx.now < trg.next_at:
                continue
            region = crop_roi(frame, trg.roi)
            blob = color_blob(region, trg.color, trg.min_area)
            if blob is None:
                continue
            self.log.warning("тревога «%s»: цвет найден (площадь %d px, центр %.0f, %.0f)", trg.name, blob.area, blob.cx, blob.cy)
            if trg.sound:
                beep(urgent=trg.pause_tasks)
            if trg.pause_tasks:
                ctx.pause_tasks(self.pause_seconds)
                if self.pause_seconds > 0:
                    self.log.warning("задачи приостановлены на %.0f с (продолжить раньше — F9)", self.pause_seconds)
                else:
                    self.log.warning("задачи приостановлены до нажатия F9")
            trg.next_at = time.monotonic() + trg.cooldown
