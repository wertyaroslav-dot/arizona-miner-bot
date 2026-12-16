from __future__ import annotations

import random

from ..config import number_value, parse_interval
from ..errors import ConfigError
from ..input_ctl import validate_key
from .base import Context, Task, register


@register("afk")
class AfkTask(Task):
    """Анти-AFK: раз в N секунд слегка двигает мышь или нажимает клавишу."""

    name = "afk"

    def __init__(self, cfg, app_cfg, input_ctl, logger) -> None:
        super().__init__(cfg, app_cfg, input_ctl, logger)
        self.interval = parse_interval(cfg.get("interval", [25, 45]), "tasks.afk.interval")
        self.mode = cfg.get("mode", "jitter")
        if self.mode not in ("jitter", "key"):
            raise ConfigError("tasks.afk.mode: ожидается 'jitter' (сдвиг мыши) или 'key' (нажатие клавиши)")
        self.key = validate_key(cfg.get("key", "shift"), "tasks.afk.key") if self.mode == "key" else None
        self.hold = number_value(cfg.get("hold", 0.05), "tasks.afk.hold", minimum=0.01, maximum=2.0)
        self._next = 0.0

    def update(self, ctx: Context, frame) -> None:
        if ctx.now < self._next:
            return
        if self.mode == "jitter":
            ctx.input.mouse_jitter()
            self.log.info("анти-AFK: лёгкий сдвиг мыши")
        else:
            ctx.input.key(self.key or "shift", self.hold)
            self.log.info("анти-AFK: нажата клавиша %s", self.key)
        self._next = ctx.now + random.uniform(*self.interval)
