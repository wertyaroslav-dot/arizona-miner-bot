from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..config import bool_value, number_value, parse_roi, resolve_path
from ..errors import ConfigError
from ..feedback import beep
from ..vision import best_template, crop_roi
from .base import Context, Task, register


@dataclass
class WatchTemplate:
    label: str
    image: np.ndarray
    sound: bool
    pause_tasks: bool
    size_warned: bool = field(default=False)


@register("watcher")
class WatcherTask(Task):
    """Ищет заданные картинки-шаблоны в области чата/экрана и подаёт сигнал."""

    name = "watcher"

    def __init__(self, cfg, app_cfg, input_ctl, logger) -> None:
        super().__init__(cfg, app_cfg, input_ctl, logger)
        self.roi = parse_roi(cfg.get("roi"), "tasks.watcher.roi")
        self.threshold = number_value(cfg.get("threshold", 0.85), "tasks.watcher.threshold", minimum=0.3, maximum=1.0)
        self.cooldown = number_value(cfg.get("cooldown", 5), "tasks.watcher.cooldown", minimum=0.05, maximum=3600.0)
        self.pause_seconds = number_value(cfg.get("pause_seconds", 30), "tasks.watcher.pause_seconds", minimum=0.0, maximum=86400.0)
        self.save_debug = bool_value(cfg.get("save_debug", False), "tasks.watcher.save_debug")

        raw = cfg.get("templates")
        if not isinstance(raw, list) or not raw:
            raise ConfigError("tasks.watcher.templates: нужен непустой список шаблонов вида {file: templates/admin.png, label: АДМИН}")
        self.templates: list[WatchTemplate] = []
        for i, item in enumerate(raw):
            where = f"tasks.watcher.templates[{i}]"
            if not isinstance(item, dict):
                raise ConfigError(f"{where}: ожидается словарь {{file: ..., label: ...}}")
            file_value = item.get("file")
            if not isinstance(file_value, str) or not file_value.strip():
                raise ConfigError(f"{where}.file: укажите путь к картинке-шаблону")
            path = resolve_path(app_cfg, file_value)
            if not path.exists():
                raise ConfigError(f"{where}.file: файл шаблона не найден: {path}")
            image = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if image is None:
                raise ConfigError(f"{where}.file: не удалось открыть картинку {path}")
            label = item.get("label", Path(file_value).stem)
            if not isinstance(label, str) or not label.strip():
                raise ConfigError(f"{where}.label: укажите непустую подпись")
            self.templates.append(
                WatchTemplate(
                    label=label,
                    image=image,
                    sound=bool_value(item.get("sound", True), f"{where}.sound"),
                    pause_tasks=bool_value(item.get("pause_tasks", False), f"{where}.pause_tasks"),
                )
            )
        self._next = 0.0

    def update(self, ctx: Context, frame) -> None:
        if ctx.now < self._next:
            return
        region = crop_roi(frame, self.roi)
        for template in self.templates:
            th, tw = template.image.shape[:2]
            rh, rw = region.shape[:2]
            if th > rh or tw > rw:
                if not template.size_warned:
                    self.log.warning(
                        "шаблон «%s» (%dx%d) больше области ROI (%dx%d) — уменьшите шаблон или увеличьте ROI",
                        template.label, tw, th, rw, rh,
                    )
                    template.size_warned = True
                continue
            score, rect = best_template(region, template.image, self.threshold)
            if rect is None:
                continue
            self.log.warning("шаблон «%s» найден (совпадение %.2f, позиция %s)", template.label, score, rect)
            if template.sound:
                beep(urgent=template.pause_tasks)
            if template.pause_tasks:
                ctx.pause_tasks(self.pause_seconds)
                if self.pause_seconds > 0:
                    self.log.warning("задачи приостановлены на %.0f с (продолжить раньше — F9)", self.pause_seconds)
                else:
                    self.log.warning("задачи приостановлены до нажатия F9")
            if self.save_debug:
                self._save_debug(frame, template.label)
            self._next = time.monotonic() + self.cooldown
            break

    def _save_debug(self, frame: np.ndarray, label: str) -> None:
        try:
            debug_dir = resolve_path(self.app, "debug")
            debug_dir.mkdir(parents=True, exist_ok=True)
            safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in label)
            path = debug_dir / f"watcher_{safe}_{time.strftime('%Y%m%d_%H%M%S')}.png"
            cv2.imwrite(str(path), frame)
            self.log.info("кадр сохранён: %s", path)
        except Exception as exc:
            self.log.debug("не удалось сохранить отладочный кадр: %s", exc)
