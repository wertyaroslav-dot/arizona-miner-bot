from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from ..config import fraction_value, number_value, parse_roi
from ..errors import ConfigError
from ..vision import HsvRange, column_coverage, crop_roi
from .base import Action, Context, Task, parse_actions, register, run_actions


@dataclass
class BarMonitor:
    name: str
    roi: tuple[float, float, float, float]
    color: HsvRange
    min_fill: float
    cooldown: float
    actions: list[Action]
    next_at: float = field(default=0.0)

    @classmethod
    def from_cfg(cls, data: Any, where: str) -> "BarMonitor":
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: ожидается словарь монитора")
        name = data.get("name", "полоса")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"{where}.name: укажите непустое имя")
        min_fill = fraction_value(data.get("min_fill"), f"{where}.min_fill")
        if min_fill <= 0:
            raise ConfigError(f"{where}.min_fill: порог должен быть > 0 (например, 0.25 = 25% полосы)")
        return cls(
            name=name,
            roi=parse_roi(data.get("roi"), f"{where}.roi"),
            color=HsvRange.from_cfg(data.get("color"), f"{where}.color"),
            min_fill=min_fill,
            cooldown=number_value(data.get("cooldown", 5), f"{where}.cooldown", minimum=0.0, maximum=3600.0),
            actions=parse_actions(data.get("actions"), f"{where}.actions"),
        )


@register("bars")
class BarsTask(Task):
    """Следит за заполнением цветных полос (здоровье, броня, голод, жажда)."""

    name = "bars"

    def __init__(self, cfg, app_cfg, input_ctl, logger) -> None:
        super().__init__(cfg, app_cfg, input_ctl, logger)
        monitors = cfg.get("monitors")
        if not isinstance(monitors, list) or not monitors:
            raise ConfigError("tasks.bars.monitors: нужен непустой список мониторов")
        self.monitors = [BarMonitor.from_cfg(item, f"tasks.bars.monitors[{i}]") for i, item in enumerate(monitors)]

    def update(self, ctx: Context, frame) -> None:
        for mon in self.monitors:
            if ctx.now < mon.next_at:
                continue
            region = crop_roi(frame, mon.roi)
            fill = column_coverage(region, mon.color)
            if fill >= mon.min_fill:
                continue
            self.log.warning(
                "«%s»: заполнение %.0f%% ниже порога %.0f%% — выполняю действия",
                mon.name, fill * 100, mon.min_fill * 100,
            )
            run_actions(mon.actions, frame.shape, ctx.input, ctx.origin)
            mon.next_at = time.monotonic() + mon.cooldown
