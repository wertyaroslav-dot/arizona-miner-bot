"""Шахта (карьер Arizona RP) по памяти GTA: авто-поиск руды, бег к ней и добыча ALT.

Логика перенесена из MoonLoader-скрипта Ultimate Miner v2.1.1-opt (ownedflow) и адаптирована
под внешнее управление (без MoonLoader): руда ищется в пуле объектов игры (модель 3930),
камера доворачивается мышью по замкнутому циклу (ошибка курса читается из памяти),
бег — клавишей W, добыча — ALT; когда руды рядом нет, бот идёт по маршруту патруля.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from pathlib import Path

from ..config import bool_value, number_value, resolve_path
from ..errors import ConfigError
from ..gta_mem import CameraState, GtaMemory, PlayerState, Vec3
from ..input_ctl import validate_key
from .base import Context, Task, register


def _wrap180(angle: float) -> float:
    return (angle + 180.0) % 360.0 - 180.0


def _ore_key(pos: Vec3) -> tuple[int, int, int]:
    return int(round(pos.x)), int(round(pos.y)), int(round(pos.z))


def _load_patrol_route(path: Path) -> list[Vec3]:
    if not path.exists():
        raise ConfigError(f"файл маршрута не найден: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"не удалось прочитать маршрут {path}: {exc}") from exc
    raw = data.get("points") if isinstance(data, dict) else data
    if not isinstance(raw, list) or len(raw) < 2:
        raise ConfigError(f"маршрут {path}: нужен список points минимум из 2 точек [x, y, z]")
    points: list[Vec3] = []
    for i, item in enumerate(raw):
        if (
            not isinstance(item, (list, tuple))
            or len(item) != 3
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in item)
        ):
            raise ConfigError(f"маршрут {path}: точка [{i}] должна быть [x, y, z]")
        points.append(Vec3(float(item[0]), float(item[1]), float(item[2])))
    return points


class SteerController:
    """Пропорциональный доворот камеры мышью с самонастройкой «пикселей на градус»."""

    def __init__(self, gain: float = 3.0, tolerance: float = 4.0, max_step: float = 220.0) -> None:
        self.gain = gain if gain != 0 else 3.0
        self.tolerance = tolerance
        self.max_step = max_step
        self._pending_u = 0.0
        self._pending_err: float | None = None

    def reset(self) -> None:
        self._pending_u = 0.0
        self._pending_err = None

    def update(self, err: float) -> int:
        """err — ошибка курса в градусах (цель минус текущий yaw), >0 — нужно увеличить yaw.

        Возвращает dx для mouse_rel (пиксели, >0 — мышь вправо); 0 — уже в допуске.
        """
        self._adapt(err)
        if abs(err) <= self.tolerance:
            self._pending_u = 0.0
            self._pending_err = None
            return 0
        u = self.gain * err
        if u > self.max_step:
            u = self.max_step
        elif u < -self.max_step:
            u = -self.max_step
        self._pending_u = u
        self._pending_err = err
        return int(round(u))

    def _adapt(self, err: float) -> None:
        if self._pending_err is None or abs(self._pending_u) < 3.0:
            return
        prev = self._pending_err
        self._pending_err = None
        if abs(prev) < 1e-6:
            return
        # При линейной модели err_new = prev * (1 - s * gain), где s — градусов на пиксель.
        effect = 1.0 - err / prev
        if abs(effect) < 0.02:
            return
        factor = max(-4.0, min(4.0, 1.0 / effect))
        if factor < 0:
            factor = max(-4.0, min(-0.25, factor))
        self.gain = max(-40.0, min(40.0, self.gain * factor))


@dataclass
class _OreTarget:
    pos: Vec3
    key: tuple[int, int, int]
    started: float


@register("miner")
class MinerTask(Task):
    name = "miner"

    def __init__(self, cfg, app_cfg, input_ctl, logger) -> None:
        super().__init__(cfg, app_cfg, input_ctl, logger)
        where = "tasks.miner"
        self.scan_interval = number_value(cfg.get("scan_interval", 0.5), f"{where}.scan_interval", minimum=0.1, maximum=5.0)
        self.search_radius = number_value(cfg.get("search_radius", 60.0), f"{where}.search_radius", minimum=3.0, maximum=150.0)
        self.occupied_radius = number_value(cfg.get("occupied_radius", 4.0), f"{where}.occupied_radius", minimum=0.0, maximum=20.0)
        self.arrive_dist = number_value(cfg.get("arrive_dist", 1.7), f"{where}.arrive_dist", minimum=0.5, maximum=5.0)
        self.route_arrive = number_value(cfg.get("route_arrive", 3.0), f"{where}.route_arrive", minimum=0.5, maximum=8.0)
        self.look_ahead = number_value(cfg.get("look_ahead", 7.0), f"{where}.look_ahead", minimum=0.0, maximum=30.0)
        self.max_dz = number_value(cfg.get("max_dz", 6.0), f"{where}.max_dz", minimum=0.5, maximum=30.0)
        self.dig_key = validate_key(cfg.get("dig_key", "alt"), f"{where}.dig_key")
        self.dig_key_hold = number_value(cfg.get("dig_key_hold", 0.1), f"{where}.dig_key_hold", minimum=0.01, maximum=2.0)
        self.dig_retry = number_value(cfg.get("dig_retry", 1.0), f"{where}.dig_retry", minimum=0.2, maximum=10.0)
        self.dig_timeout = number_value(cfg.get("dig_timeout", 15.0), f"{where}.dig_timeout", minimum=1.0, maximum=120.0)
        self.post_dig_delay = number_value(cfg.get("post_dig_delay", 0.4), f"{where}.post_dig_delay", minimum=0.0, maximum=30.0)
        self.run_key = validate_key(cfg.get("run_key", "w"), f"{where}.run_key")
        self.steer_tolerance = number_value(cfg.get("steer_tolerance", 4.0), f"{where}.steer_tolerance", minimum=0.5, maximum=45.0)
        self.steer_gain = number_value(cfg.get("steer_gain", 3.0), f"{where}.steer_gain", minimum=-40.0, maximum=40.0)
        if self.steer_gain == 0:
            raise ConfigError(f"{where}.steer_gain: не может быть 0 (укажите, например, 3.0 или -3.0)")
        self.steer_max_step = number_value(cfg.get("steer_max_step", 220.0), f"{where}.steer_max_step", minimum=10.0, maximum=2000.0)
        self.stuck_time = number_value(cfg.get("stuck_time", 1.8), f"{where}.stuck_time", minimum=0.3, maximum=10.0)
        self.stuck_min_move = number_value(cfg.get("stuck_min_move", 0.6), f"{where}.stuck_min_move", minimum=0.05, maximum=5.0)
        self.max_bounces = int(number_value(cfg.get("max_bounces", 3), f"{where}.max_bounces", minimum=1.0, maximum=20.0))
        self.ban_time = number_value(cfg.get("ban_time", 30.0), f"{where}.ban_time", minimum=1.0, maximum=600.0)
        self.skip_after = number_value(cfg.get("skip_after", 4.0), f"{where}.skip_after", minimum=1.0, maximum=30.0)
        self.run_timeout = number_value(cfg.get("run_timeout", 25.0), f"{where}.run_timeout", minimum=2.0, maximum=300.0)
        self.route_loop = bool_value(cfg.get("route_loop", True), f"{where}.route_loop")
        self.stats_every = number_value(cfg.get("stats_every", 300.0), f"{where}.stats_every", minimum=0.0, maximum=86400.0)

        raw_models = cfg.get("ore_models", [3930])
        if isinstance(raw_models, int) and not isinstance(raw_models, bool):
            raw_models = [raw_models]
        if (
            not isinstance(raw_models, (list, tuple))
            or not raw_models
            or any(isinstance(m, bool) or not isinstance(m, int) or m <= 0 for m in raw_models)
        ):
            raise ConfigError(f"{where}.ore_models: нужен непустой список моделей-чисел, например [3930]")
        self.ore_models = tuple(raw_models)

        window_title = app_cfg.get("window_title", "Arizona RP")
        if not isinstance(window_title, str) or not window_title.strip():
            raise ConfigError(f"{where}: в window_title должна быть строка-регулярка окна игры")
        self.window_title = window_title
        route_file = cfg.get("route_file", "")
        if not isinstance(route_file, str):
            raise ConfigError(f"{where}.route_file: ожидается путь строкой или пусто")
        self.route: list[Vec3] | None = None
        if route_file.strip():
            self.route = _load_patrol_route(resolve_path(app_cfg, route_file))

        self._mem: GtaMemory | None = None
        self._next_connect = 0.0
        self._lost_since: float | None = None
        self._warn_at: dict[str, float] = {}

        self._ores: list[Vec3] = []
        self._peds: list[Vec3] = []
        self._next_scan = 0.0
        self._scan_seq = 0

        self._steer = SteerController(self.steer_gain, self.steer_tolerance, self.steer_max_step)
        self._state = "moving"
        self._target: _OreTarget | None = None
        self._running = False
        self._bans: dict[tuple[int, int, int], float] = {}
        self._next_pick_at = 0.0
        self._dig_started = 0.0
        self._dig_scan_seq = 0
        self._next_dig_press = 0.0

        self._route_idx = 0
        self._resync = True
        self._route_idx_since = 0.0
        self._route_done = False
        self._route_done_logged = False

        self._bounces = 0
        self._stuck_pos: Vec3 | None = None
        self._next_stuck_check = 0.0
        self._next_stats: float | None = None
        self.cycles = 0

    # ---------- утилиты ----------
    def _warn_throttled(self, key: str, message: str, *args) -> None:
        now = time.monotonic()
        if now - self._warn_at.get(key, -1e9) >= 10.0:
            self._warn_at[key] = now
            self.log.warning(message, *args)

    def _release(self) -> None:
        if self._running:
            self._running = False
            self.input.key_up(self.run_key)

    def _reset_nav(self, player: PlayerState, now: float) -> None:
        self._steer.reset()
        self._bounces = 0
        self._stuck_pos = player.pos
        self._next_stuck_check = now + self.stuck_time

    def _ensure_memory(self, now: float) -> bool:
        if self._mem is not None:
            return True
        if now < self._next_connect:
            return False
        self._next_connect = now + 1.0
        mem = GtaMemory.connect(self.window_title)
        if mem is None:
            self._warn_throttled("game", "процесс игры не найден (окно %r) — жду", self.window_title)
            return False
        self._mem = mem
        self.log.info("память GTA подключена (pid %d)", mem.pid)
        return True

    @staticmethod
    def _ore_exists(ores: list[Vec3], pos: Vec3) -> bool:
        return any(o.dist2d(pos) < 1.3 and abs(o.z - pos.z) < 2.0 for o in ores)

    def _is_occupied(self, player_pos: Vec3, ore_pos: Vec3) -> bool:
        for ped in self._peds:
            if ped.dist2d(player_pos) < 1.5 and abs(ped.z - player_pos.z) < 2.5:
                continue  # это сам игрок
            if ped.dist2d(ore_pos) < self.occupied_radius and abs(ped.z - ore_pos.z) < 3.0:
                return True
        return False

    # ---------- основной цикл ----------
    def update(self, ctx: Context, frame) -> None:
        now = ctx.now
        if self._next_stats is None and self.stats_every > 0:
            self._next_stats = now + self.stats_every
        if self._next_stats is not None and now >= self._next_stats:
            self._next_stats = now + self.stats_every
            self.log.info(
                "шахта (память): циклов добычи %d, руды в пуле: %d, состояние %s",
                self.cycles, len(self._ores), self._state,
            )

        if not self._ensure_memory(now):
            return
        if ctx.chat_input_active:
            self._release()
            return
        mem = self._mem
        assert mem is not None
        player = mem.player()
        cam = mem.camera()
        if player is None or cam is None:
            self._release()
            if self._lost_since is None:
                self._lost_since = now
            elif now - self._lost_since > 5.0:
                # игра закрыта/перезапущена — переподключимся
                self.log.info("связь с игрой потеряна — переподключаюсь")
                mem.close()
                self._mem = None
                self._next_connect = now + 1.0
                self._lost_since = None
            return
        self._lost_since = None

        if now >= self._next_scan:
            self._next_scan = now + self.scan_interval
            try:
                self._ores = mem.ores(self.ore_models)
                self._peds = mem.peds()
            except Exception as exc:
                self.log.debug("ошибка чтения пула: %s", exc)
                self._ores = []
                self._peds = []
            self._scan_seq += 1

        if self._state == "digging":
            self._update_digging(ctx, player, now)
            return

        if self._target is not None and not self._ore_exists(self._ores, self._target.pos):
            self.log.info("руда исчезла (добыта/убрана) — ищу следующую")
            self._target = None
            self._resync = True
            self._reset_nav(player, now)

        if self._target is None:
            if now < self._next_pick_at:
                self._release()
                return
            self._choose_target(player, now)

        if self._target is not None:
            self._approach_ore(ctx, player, cam, now)
        elif self.route is not None and not self._route_done:
            self._follow_route(ctx, player, cam, now)
        else:
            self._release()

    def _choose_target(self, player: PlayerState, now: float) -> None:
        best: Vec3 | None = None
        best_d = self.search_radius
        for pos in self._ores:
            key = _ore_key(pos)
            if self._bans.get(key, 0.0) > now:
                continue
            if abs(pos.z - player.pos.z) > self.max_dz:
                continue
            dist = player.pos.dist(pos)
            if dist >= best_d:
                continue
            if self.occupied_radius > 0 and self._is_occupied(player.pos, pos):
                self._bans[key] = now + 6.0
                continue
            best, best_d = pos, dist
        if best is None:
            return
        self._target = _OreTarget(best, _ore_key(best), now)
        self._reset_nav(player, now)
        self.log.info("цель: руда (%.1f, %.1f, %.1f), %.1f м", best.x, best.y, best.z, best_d)

    def _approach_ore(self, ctx: Context, player: PlayerState, cam: CameraState, now: float) -> None:
        target = self._target
        assert target is not None
        d2 = player.pos.dist2d(target.pos)
        d3 = player.pos.dist(target.pos)
        if d3 <= self.arrive_dist or (d2 <= self.arrive_dist and abs(target.pos.z - player.pos.z) <= 2.5):
            self._release()
            self._start_digging(ctx, d3, now)
            return
        bearing = math.degrees(math.atan2(target.pos.y - player.pos.y, target.pos.x - player.pos.x)) % 360.0
        self._steer_and_run(ctx, player, cam.yaw, bearing, now)
        if self._target is not None and now - target.started > self.run_timeout:
            self.log.warning("не дошёл до руды за %.0f с — пропускаю её на %.0f с", self.run_timeout, self.ban_time)
            self._bans[target.key] = now + self.ban_time
            self._target = None
            self._resync = True
            self._release()
            self._reset_nav(player, now)

    def _start_digging(self, ctx: Context, dist: float, now: float) -> None:
        target = self._target
        assert target is not None
        self._release()
        self._state = "digging"
        self._dig_started = now
        self._dig_scan_seq = self._scan_seq
        self._next_dig_press = now + self.dig_retry
        self.log.info(
            "у руды (%.1f, %.1f, %.1f) в %.1f м — жму %s",
            target.pos.x, target.pos.y, target.pos.z, dist, self.dig_key,
        )
        ctx.input.key(self.dig_key, self.dig_key_hold)

    def _update_digging(self, ctx: Context, player: PlayerState, now: float) -> None:
        target = self._target
        if target is None:
            self._state = "moving"
            return
        elapsed = now - self._dig_started
        exists = self._ore_exists(self._ores, target.pos)
        if not exists and self._scan_seq > self._dig_scan_seq:
            self._finish_digging(now, f"руда добыта за {elapsed:.1f} с")
            return
        if elapsed >= self.dig_timeout:
            self.log.warning("руда не исчезла за %.0f с — бросаю, бан на 5 с", self.dig_timeout)
            self._bans[target.key] = now + 5.0
            self._target = None
            self._state = "moving"
            self._resync = True
            self._reset_nav(player, now)
            return
        if exists and now >= self._next_dig_press:
            ctx.input.key(self.dig_key, self.dig_key_hold)
            self._next_dig_press = now + self.dig_retry

    def _finish_digging(self, now: float, reason: str) -> None:
        self.cycles += 1
        self.log.info("%s; всего циклов: %d", reason, self.cycles)
        self._target = None
        self._state = "moving"
        self._resync = True
        self._next_pick_at = now + self.post_dig_delay
        self._steer.reset()

    def _advance_route(self, now: float) -> bool:
        route = self.route
        assert route is not None
        nxt = self._route_idx + 1
        if nxt >= len(route):
            if not self.route_loop:
                self._route_done = True
                return False
            nxt = 0
        self._route_idx = nxt
        self._route_idx_since = now
        return True

    def _follow_route(self, ctx: Context, player: PlayerState, cam: CameraState, now: float) -> None:
        route = self.route
        assert route is not None
        n = len(route)
        if self._resync:
            self._route_idx = min(range(n), key=lambda i: route[i].dist2d(player.pos))
            self._resync = False
            self._route_idx_since = now
            self._reset_nav(player, now)

        guard = 0
        while guard < n:
            wp = route[self._route_idx]
            if wp.dist2d(player.pos) < self.route_arrive and abs(wp.z - player.pos.z) < 4.0:
                if not self._advance_route(now):
                    self._release()
                    if not self._route_done_logged:
                        self._route_done_logged = True
                        self.log.info("маршрут пройден (route_loop: false) — жду руду рядом")
                    return
                guard += 1
            else:
                break
        if now - self._route_idx_since > self.skip_after:
            if not self._advance_route(now):
                self._release()
                return

        ti = self._route_idx
        tw = route[ti]
        total = tw.dist2d(player.pos)
        steps = 0
        while total < self.look_ahead and steps < 8:
            ni = ti + 1
            if ni >= n:
                if not self.route_loop:
                    break
                ni = 0
            nw = route[ni]
            total += tw.dist2d(nw)
            ti, tw = ni, nw
            steps += 1

        bearing = math.degrees(math.atan2(tw.y - player.pos.y, tw.x - player.pos.x)) % 360.0
        self._steer_and_run(ctx, player, cam.yaw, bearing, now)

    def _hop(self, ctx: Context) -> None:
        self._release()
        side = "a" if self._bounces % 2 == 0 else "d"
        ctx.input.key("space", 0.05)
        ctx.input.key(side, 0.3)

    def _on_stuck(self, ctx: Context, now: float) -> None:
        self._steer.reset()
        if self._target is not None:
            self.log.warning("не могу подойти к руде — бан на %.0f с", self.ban_time)
            self._bans[self._target.key] = now + self.ban_time
            self._target = None
            self._resync = True
        elif self.route is not None:
            self.log.info("застрял на маршруте — пропускаю 3 точки")
            for _ in range(3):
                if not self._advance_route(now):
                    break

    def _steer_and_run(self, ctx: Context, player: PlayerState, cam_yaw: float, bearing: float, now: float) -> None:
        err = _wrap180(bearing - cam_yaw)
        dx = self._steer.update(err)
        if dx != 0:
            ctx.input.mouse_rel(dx, 0.0)
        if abs(err) <= max(self.steer_tolerance * 2.5, 12.0):
            if not self._running:
                ctx.input.key_down(self.run_key)
                self._running = True
        elif self._running:
            ctx.input.key_up(self.run_key)
            self._running = False

        if now >= self._next_stuck_check:
            moved = player.pos.dist2d(self._stuck_pos) if self._stuck_pos is not None else 999.0
            if moved < self.stuck_min_move:
                self._bounces += 1
                self.log.info(
                    "застрял (сдвиг %.1f м) — прыжок и шаг в сторону (%d/%d)",
                    moved, self._bounces, self.max_bounces,
                )
                self._hop(ctx)
                if self._bounces >= self.max_bounces:
                    self._on_stuck(ctx, now)
                    self._bounces = 0
            else:
                self._bounces = 0
            self._stuck_pos = player.pos
            self._next_stuck_check = now + self.stuck_time

    # ---------- жизненный цикл ----------
    def activate(self, now: float) -> None:
        self._steer.reset()
        self._next_connect = now

    def deactivate(self, now: float) -> None:
        self._release()

    def close(self) -> None:
        self._release()
        mem, self._mem = self._mem, None
        if mem is not None:
            try:
                mem.close()
            except Exception:
                pass
