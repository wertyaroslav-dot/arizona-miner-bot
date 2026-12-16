"""Шахта (карьер Arizona RP): автодобыча руды по ALT и воспроизведение маршрута по точкам руды."""
from __future__ import annotations

import cv2
import numpy as np

from ..config import bool_value, number_value, parse_roi, resolve_path
from ..errors import ConfigError
from ..input_ctl import validate_key
from ..route import Route, RoutePlayer
from ..vision import best_template, crop_roi
from .base import Context, Task, register


def _load_template(app_cfg: dict, value, where: str) -> np.ndarray:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}: укажите путь к картинке-шаблону")
    path = resolve_path(app_cfg, value)
    if not path.exists():
        raise ConfigError(f"{where}: файл шаблона не найден: {path}")
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise ConfigError(f"{where}: не удалось открыть картинку {path}")
    if float(image.std()) < 1.0:
        raise ConfigError(
            f"{where}: шаблон {path} однотонный — выделите фрагмент с текстом/узором "
            f"(на однотонной картинке matchTemplate даёт ложные 100%)"
        )
    return image


@register("mine")
class MineTask(Task):
    name = "mine"

    def __init__(self, cfg, app_cfg, input_ctl, logger) -> None:
        super().__init__(cfg, app_cfg, input_ctl, logger)
        where = "tasks.mine"

        self.prompt_roi = parse_roi(cfg.get("prompt_roi"), f"{where}.prompt_roi")
        self.prompt_image = _load_template(app_cfg, cfg.get("prompt_template"), f"{where}.prompt_template")
        self.prompt_threshold = number_value(
            cfg.get("prompt_threshold", 0.80), f"{where}.prompt_threshold", minimum=0.3, maximum=1.0
        )
        self.prompt_recheck = number_value(
            cfg.get("prompt_recheck", 0.25), f"{where}.prompt_recheck", minimum=0.02, maximum=5.0
        )
        self.dig_key = validate_key(cfg.get("dig_key", "alt"), f"{where}.dig_key")
        self.dig_time = number_value(cfg.get("dig_time", 6.5), f"{where}.dig_time", minimum=0.5, maximum=120.0)
        self.key_hold = number_value(cfg.get("key_hold", 0.06), f"{where}.key_hold", minimum=0.01, maximum=2.0)
        self.post_dig_delay = number_value(
            cfg.get("post_dig_delay", 0.4), f"{where}.post_dig_delay", minimum=0.0, maximum=30.0
        )

        done_template = cfg.get("done_template", "")
        if not isinstance(done_template, str):
            raise ConfigError(f"{where}.done_template: ожидается путь строкой или пусто")
        if done_template.strip():
            self.done_image: np.ndarray | None = _load_template(app_cfg, done_template, f"{where}.done_template")
            self.done_roi = parse_roi(cfg.get("done_roi", list(self.prompt_roi)), f"{where}.done_roi")
            self.done_threshold = number_value(
                cfg.get("done_threshold", 0.80), f"{where}.done_threshold", minimum=0.3, maximum=1.0
            )
        else:
            self.done_image = None
            self.done_roi = self.prompt_roi
            self.done_threshold = 0.80

        self.look_sensitivity = number_value(
            cfg.get("look_sensitivity", 1.0), f"{where}.look_sensitivity", minimum=0.05, maximum=10.0
        )
        self.walk_mouse = bool_value(cfg.get("walk_mouse", True), f"{where}.walk_mouse")
        self.dig_while_walking = bool_value(cfg.get("dig_while_walking", True), f"{where}.dig_while_walking")
        self.stats_every = number_value(cfg.get("stats_every", 300), f"{where}.stats_every", minimum=0.0, maximum=86400.0)

        route_file = cfg.get("route_file", "")
        if not isinstance(route_file, str):
            raise ConfigError(f"{where}.route_file: ожидается путь строкой или пусто")
        self.player: RoutePlayer | None = None
        if route_file.strip():
            route = Route.load(resolve_path(app_cfg, route_file))
            loop = bool_value(cfg.get("route_loop", True), f"{where}.route_loop")
            speed = number_value(cfg.get("route_speed", 1.0), f"{where}.route_speed", minimum=0.2, maximum=3.0)
            self.player = RoutePlayer(route, loop=loop, speed=speed)

        self._state = "walking" if self.player is not None else "search"
        self._dig_started = 0.0
        self._paused_at: float | None = None
        self._ignore_prompt_until = 0.0
        self._next_prompt_check = 0.0
        self._next_stats: float | None = None
        self.cycles = 0

    def update(self, ctx: Context, frame) -> None:
        if self._next_stats is None and self.stats_every > 0:
            self._next_stats = ctx.now + self.stats_every
        if self._next_stats is not None and ctx.now >= self._next_stats:
            self._next_stats = ctx.now + self.stats_every
            self.log.info("шахта: циклов добычи %d, состояние %s", self.cycles, self._state)

        if self._state == "digging":
            self._update_digging(ctx, frame)
            return

        if self._state == "walking" and self.player is not None:
            if not self.player.step(ctx.now, ctx.input, self.look_sensitivity, self.walk_mouse):
                self.log.info("маршрут завершён (route_loop: false) — остаюсь на месте и жду руду")
                self._state = "search"
            if not self.dig_while_walking:
                return

        if ctx.now < self._ignore_prompt_until or ctx.now < self._next_prompt_check:
            return
        self._next_prompt_check = ctx.now + self.prompt_recheck
        region = crop_roi(frame, self.prompt_roi)
        score, rect = best_template(region, self.prompt_image, self.prompt_threshold)
        if rect is None:
            return
        self._start_digging(ctx, score)

    def _start_digging(self, ctx: Context, score: float) -> None:
        if self.player is not None and self._state == "walking":
            self.player.pause(ctx.now, ctx.input)
        self.log.info("руда рядом (совпадение %.2f) — жму %s", score, self.dig_key)
        ctx.input.key(self.dig_key, self.key_hold)
        self._state = "digging"
        self._dig_started = ctx.now
        self._next_prompt_check = 0.0

    def _update_digging(self, ctx: Context, frame) -> None:
        elapsed = ctx.now - self._dig_started
        if self.done_image is not None and elapsed >= 0.3:
            region = crop_roi(frame, self.done_roi)
            score, rect = best_template(region, self.done_image, self.done_threshold)
            if rect is not None:
                self._finish_digging(ctx, elapsed, f"результат на экране, совпадение {score:.2f}")
                return
        if elapsed >= self.dig_time:
            self._finish_digging(ctx, elapsed, f"таймер {self.dig_time:g} с")

    def _finish_digging(self, ctx: Context, elapsed: float, reason: str) -> None:
        self.cycles += 1
        self.log.info("добыча завершена за %.1f с (%s); всего циклов: %d", elapsed, reason, self.cycles)
        keep_walking = self.player is not None and not self.player.finished
        self._state = "walking" if keep_walking else "search"
        self._ignore_prompt_until = ctx.now + self.post_dig_delay
        self._next_prompt_check = 0.0
        if self.player is not None:
            self.player.resume(ctx.now, ctx.input)

    def activate(self, now: float) -> None:
        if self.player is not None and self._state == "walking" and self.player.paused:
            self.player.resume(now, self.input)

    def on_pause(self, now: float, reason: str) -> None:
        # пауза/потеря фокуса/сворачивание: отпускаем клавиши маршрута и замораживаем таймеры
        if self.player is not None and self._state == "walking":
            self.player.pause(now, self.input)
        self._paused_at = now

    def on_resume(self, now: float, reason: str) -> None:
        if getattr(self, "_paused_at", None) is not None:
            shift = max(0.0, now - self._paused_at)
            if self._state == "digging":
                self._dig_started += shift
            self._paused_at = None
        if self.player is not None and self._state == "walking" and self.player.paused:
            # продолжение с того же места: заново применяем нужные клавиши маршрута
            self.player.resume(now, self.input)

    def deactivate(self, now: float) -> None:
        if self.player is not None and self._state == "walking":
            self.player.pause(now, self.input)

    def close(self) -> None:
        if self.player is not None:
            self.player.release(self.input)
