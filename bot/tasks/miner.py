"""Шахта (карьер Arizona RP) по памяти GTA: авто-поиск руды, бег к ней и добыча ALT.

Логика перенесена из MoonLoader-скрипта Ultimate Miner v2.1.1-opt (ownedflow) и адаптирована
под внешнее управление (без MoonLoader): руда ищется в пуле объектов игры (модель 3930),
камера доворачивается мышью по замкнутому циклу (ошибка курса читается из памяти),
бег — клавишей W, добыча — ALT; когда руды рядом нет, бот идёт по маршруту патруля.

Отличия от первой версии:
- ошибка чтения пула объектов НЕ считается «руды нет»: последнее достоверное состояние
  помечается устаревшим, движение/решения приостанавливаются до восстановления чтения;
- исчезновение объекта после попытки добычи учитывается отдельно от подтверждённой награды;
- журнал решений, запись/воспроизведение сессии, отчёт сессии, лимиты, профили.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import bool_value, number_value, resolve_path
from ..errors import ConfigError
from ..gta_mem import CameraState, GtaMemory, MemoryReadError, PlayerState, Vec3
from ..input_ctl import validate_key
from ..journal import DecisionJournal
from ..profiles import NAV_KEYS
from .base import Context, Task, register

STATE_LABELS: dict[str, str] = {
    "approach": "бегу к руде",
    "dig": "добыча",
    "patrol": "патруль по маршруту",
    "idle": "ожидание (руды рядом нет)",
    "stale": "ошибка чтения пула — данные устарели",
    "paused": "пауза",
}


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
        if not all(math.isfinite(value) for value in item):
            raise ConfigError(f"маршрут {path}: точка [{i}] содержит нечисловую координату")
        points.append(Vec3(*map(float, item)))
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
    memory_only = True  # читает память GTA (игрок, камера, пул объектов, педы) — экран/фокус не нужны

    def __init__(self, cfg, app_cfg, input_ctl, logger) -> None:
        super().__init__(cfg, app_cfg, input_ctl, logger)
        where = "tasks.miner"
        self._default_navigation = self._navigation_settings(cfg)
        for key, value in self._default_navigation.items():
            setattr(self, key, value)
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
        self.ore_models = self._default_models = tuple(raw_models)

        window_title = app_cfg.get("window_title", "Arizona RP")
        if not isinstance(window_title, str) or not window_title.strip():
            raise ConfigError(f"{where}: в window_title должна быть строка-регулярка окна игры")
        self.window_title = window_title
        route_file = cfg.get("route_file", "")
        if not isinstance(route_file, str):
            raise ConfigError(f"{where}.route_file: ожидается путь строкой или пусто")
        self.route_file = self._default_route_file = route_file.strip()
        self.route: list[Vec3] | None = None
        if self.route_file:
            self.route = _load_patrol_route(resolve_path(app_cfg, self.route_file))

        # область поиска (профиль): центр [x, y] и радиус; пусто — вся шахта
        self.search_area_center: tuple[float, float] | None = None
        self.search_area_radius: float | None = None

        # запись сессии (JSONL) для офлайн-воспроизведения
        rec_file = cfg.get("record_file", "")
        if not isinstance(rec_file, str):
            raise ConfigError(f"{where}.record_file: ожидается путь строкой или пусто")
        self._record_path: Path | None = resolve_path(app_cfg, rec_file) if rec_file.strip() else None
        self._record_cfg = dict(cfg)
        self._record_app = dict(app_cfg)
        self.recorder = None
        self._record_t0: float | None = None

        self._mem: GtaMemory | None = None
        self._connect_fn = GtaMemory.connect
        self._next_connect = 0.0
        self._lost_since: float | None = None
        self._warn_at: dict[str, float] = {}

        self._ores: list[Vec3] = []
        self._peds: list[Vec3] = []
        self._next_scan = 0.0
        self._scan_seq = 0
        # состояние скана: ok / error; пустой список руды при ok — достоверный результат
        self._scan_ok = True
        self._scan_error: str | None = None
        self._scan_failures = 0
        self._stale = False
        self._stale_since: float | None = None
        self._last_good_scan_at: float | None = None
        self._scan_stats = {"ok": 0, "empty": 0, "error": 0}
        self._pending_rec_scan: dict[str, Any] | None = None

        self._steer = SteerController(self.steer_gain, self.steer_tolerance, self.steer_max_step)
        self._state = "moving"
        self._target: _OreTarget | None = None
        self._running = False
        self._bans: dict[tuple[int, int, int], float] = {}
        self._next_pick_at = 0.0
        self._dig_started = 0.0
        self._dig_presses = 0
        self._missing_scans = 0
        self._presence_seq = 0
        self._next_dig_press = 0.0

        self._route_idx = 0
        self._resync = True
        self._route_idx_since = 0.0
        self._route_best_dist = math.inf
        self._last_goal_distance = math.inf
        self._route_done = False
        self._route_done_logged = False

        self._bounces = 0
        self._stuck_pos: Vec3 | None = None
        self._next_stuck_check = 0.0
        self._next_stats: float | None = None
        self.cycles = 0

        self.journal: DecisionJournal | None = None
        self._session = None  # SessionTracker (ставит движок)
        self._paused_at: float | None = None
        self._last_reason = ""
        self._last_player_pos: Vec3 | None = None
        self._logged_occupied: dict[tuple[int, int, int], float] = {}
        self._next_session_tick = 0.0

    # ---------- интеграция с движком ----------
    def set_journal(self, journal: DecisionJournal | None) -> None:
        self.journal = journal

    def set_session(self, tracker) -> None:
        self._session = tracker
        if tracker is not None and not getattr(tracker, "ore_types_note", ""):
            tracker.ore_types_note = (
                "Python-шахтёр читает только память игры и не различает типы руды; "
                "типы достоверно определяет Lua-скрипт по игровому тексту (камень/бронза/серебро/золото/металл)"
            )

    def decision_state(self) -> str:
        """Код текущего решения (для журнала/записи/воспроизведения)."""
        if self._paused_at is not None:
            return "paused"
        if self._stale:
            return "stale"
        if self._state == "digging":
            return "dig"
        if self._target is not None:
            return "approach"
        if self.route is not None and not self._route_done:
            return "patrol"
        return "idle"

    def target_pos(self) -> tuple[float, float, float] | None:
        if self._target is None:
            return None
        return (self._target.pos.x, self._target.pos.y, self._target.pos.z)

    def snapshot(self) -> dict[str, Any]:
        """Краткий снимок для меню/журнала."""
        return {
            "state": self.decision_state(),
            "state_label": STATE_LABELS.get(self.decision_state(), self.decision_state()),
            "target": self.target_pos(),
            "ores": len(self._ores),
            "scan_ok": self._scan_ok and not self._stale,
            "scan_error": self._scan_error,
            "cycles": self.cycles,
        }

    def _j_event(self, kind: str, reason: str, coords=None, detail: str = "") -> None:
        if self.journal is not None:
            self.journal.event(kind, reason, coords=coords, detail=detail)
        self._last_reason = reason

    def _j_target(self, target: Vec3 | None, reason: str) -> None:
        if self.journal is not None:
            self.journal.set_target(target, reason)

    def _sync_journal_state(self, now: float) -> None:
        if self.journal is None:
            return
        code = self.decision_state()
        self.journal.set_state(STATE_LABELS.get(code, code), coords=self._last_player_pos, reason=self._last_reason)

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
        self._last_goal_distance = math.inf
        self._next_stuck_check = now + self.stuck_time

    def _ensure_memory(self, now: float) -> bool:
        if self._mem is not None:
            return True
        if now < self._next_connect:
            return False
        self._next_connect = now + 1.0
        try:
            mem = self._connect_fn(self.window_title)
        except Exception as exc:  # noqa: BLE001
            self._warn_throttled("game", "не удалось подключиться к памяти игры: %s", exc)
            return False
        if mem is None:
            self._warn_throttled("game", "процесс игры не найден (окно %r) — жду", self.window_title)
            return False
        self._mem = mem
        self.log.info("память GTA подключена (pid %s)", getattr(mem, "pid", "?"))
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

    def _in_search_area(self, pos: Vec3) -> bool:
        if self.search_area_center is None or self.search_area_radius is None:
            return True
        cx, cy = self.search_area_center
        return math.hypot(pos.x - cx, pos.y - cy) <= self.search_area_radius

    # ---------- скан пула ----------
    def _scan(self, now: float) -> None:
        mem = self._mem
        if mem is None:
            return
        try:
            ores = mem.ores(self.ore_models)
            peds = mem.peds()
        except MemoryReadError as exc:
            self._on_scan_error(now, str(exc))
            return
        except Exception as exc:  # noqa: BLE001 — любая ошибка чтения не равна «руды нет»
            self._on_scan_error(now, f"{type(exc).__name__}: {exc}")
            return
        # успешный скан (пустой список — достоверный результат «руды нет»)
        self._ores = list(ores)
        self._peds = list(peds)
        self._scan_ok = True
        self._scan_error = None
        self._scan_failures = 0
        self._scan_seq += 1
        self._last_good_scan_at = now
        self._scan_stats["ok" if self._ores else "empty"] += 1
        self._pending_rec_scan = {
            "ok": True,
            "ores": [[round(o.x, 2), round(o.y, 2), round(o.z, 2)] for o in self._ores],
            "peds": [[round(o.x, 2), round(o.y, 2), round(o.z, 2)] for o in self._peds],
        }
        if self._stale:
            self._stale = False
            shift = (now - self._stale_since) if self._stale_since is not None else 0.0
            self._stale_since = None
            if self._state == "digging":
                self._dig_started += shift
            if self._target is not None:
                self._target.started += shift
            if self._route_idx_since:
                self._route_idx_since += shift
            self.log.info("чтение пула восстановлено (пауза %.1f с) — состояние снова актуально", shift)
            self._j_event("scan", f"чтение пула восстановлено (простой {shift:.1f} с)", self._last_player_pos)
        # присутствие текущей цели по свежему скану
        if self._target is not None and self._scan_seq != self._presence_seq:
            self._presence_seq = self._scan_seq
            if self._ore_exists(self._ores, self._target.pos):
                self._missing_scans = 0
            else:
                self._missing_scans += 1

    def _on_scan_error(self, now: float, message: str) -> None:
        self._scan_ok = False
        self._scan_error = message
        self._scan_failures += 1
        self._scan_stats["error"] += 1
        self._pending_rec_scan = {"ok": False, "error": message}
        if not self._stale:
            self._stale = True
            self._stale_since = now
            self._release()  # действия, которым нужны свежие координаты, приостанавливаем
            self.log.warning("не удалось прочитать пул объектов — данные устарели, действия приостановлены: %s", message)
            self._j_event("scan", "не удалось прочитать пул объектов — данные устарели, действия приостановлены",
                          self._last_player_pos, detail=message)
        else:
            self._warn_throttled("scan_err", "чтение пула всё ещё недоступно: %s", message)

    # ---------- запись сессии ----------
    def _recorder_header(self) -> dict[str, Any] | None:
        if self._record_path is None:
            return None
        from ..recording import SessionRecorder

        return SessionRecorder(  # type: ignore[return-value]
            self._record_path,
            header={
                "config": {"miner": self._record_cfg},
                "app": {"window_title": self._record_app.get("window_title", ""),
                        "_config_dir": self._record_app.get("_config_dir", "")},
            },
        )

    def _record_tick(self, now: float, player: PlayerState | None, cam: CameraState | None) -> None:
        rec = self.recorder
        if rec is None:
            return
        if self._record_t0 is None:
            self._record_t0 = now
        scan, self._pending_rec_scan = self._pending_rec_scan, None
        tick: dict[str, Any] = {
            "kind": "tick",
            "t": round(now - self._record_t0, 4),
            "player": None if player is None else {
                "pos": [round(player.pos.x, 3), round(player.pos.y, 3), round(player.pos.z, 3)],
                "fwd": [round(player.fwd.x, 4), round(player.fwd.y, 4), round(player.fwd.z, 4)],
            },
            "cam": None if cam is None else {"dir": [round(cam.dir.x, 4), round(cam.dir.y, 4), round(cam.dir.z, 4)]},
            "state": self.decision_state(),
            "target": self.target_pos(),
            "action": {"run": bool(self._running)},
        }
        if scan is not None:
            tick["scan"] = scan
        rec.write(tick)

    # ---------- основной цикл ----------
    def update(self, ctx: Context, frame) -> None:
        now = ctx.now
        if self._next_stats is None and self.stats_every > 0:
            self._next_stats = now + self.stats_every
        if self._next_stats is not None and now >= self._next_stats:
            self._next_stats = now + self.stats_every
            self.log.info(
                "шахта (память): циклов добычи %d, руды в пуле: %d, состояние %s, скан ok=%d empty=%d error=%d",
                self.cycles, len(self._ores), STATE_LABELS.get(self.decision_state(), self.decision_state()),
                self._scan_stats["ok"], self._scan_stats["empty"], self._scan_stats["error"],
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
                try:
                    mem.close()
                except Exception:
                    pass
                self._mem = None
                self._next_connect = now + 1.0
                self._lost_since = None
            self._record_tick(now, None, None)
            self._sync_journal_state(now)
            return
        self._lost_since = None
        self._last_player_pos = player.pos

        if now >= self._next_scan:
            self._next_scan = now + self.scan_interval
            self._scan(now)

        if self._stale:
            # ошибка чтения пула: никаких решений по устаревшим координатам
            self._release()
            self._record_tick(now, player, cam)
            self._session_tick(now, moving=False)
            self._sync_journal_state(now)
            return

        if self._state == "digging":
            self._update_digging(ctx, player, now)
            self._after_update(now, player, cam)
            return

        if self._target is not None and self._missing_scans >= self.confirm_scans:
            self.log.info("руда исчезла (добыта/убрана не нами) — ищу следующую")
            self._drop_target("руда исчезла без нашей добычи (добыта другим или убрана) — ищу следующую")
            self._reset_nav(player, now)

        if self._target is None:
            if now < self._next_pick_at:
                self._release()
                self._after_update(now, player, cam)
                return
            self._choose_target(player, now)

        if self._target is not None:
            self._approach_ore(ctx, player, cam, now)
        elif self.route is not None and not self._route_done:
            self._follow_route(ctx, player, cam, now)
        else:
            self._release()
        self._after_update(now, player, cam)

    def _after_update(self, now: float, player: PlayerState, cam: CameraState) -> None:
        self._record_tick(now, player, cam)
        self._session_tick(now, moving=self._running)
        self._sync_journal_state(now)

    def _session_tick(self, now: float, moving: bool) -> None:
        session = self._session
        if session is None or not session.active:
            return
        if now - self._next_session_tick >= 0.1 or not moving:
            self._next_session_tick = now
            try:
                session.tick(now, moving)
            except Exception:  # noqa: BLE001
                pass

    def _drop_target(self, reason: str) -> None:
        if self._target is not None:
            self._j_target(None, reason)
            self._j_event("target", "цель снята", self._target.pos, detail=reason)
        self._target = None
        self._missing_scans = 0
        self._resync = True
        self._state = "moving"

    def _choose_target(self, player: PlayerState, now: float) -> None:
        best: Vec3 | None = None
        best_d = self.search_radius
        for pos in self._ores:
            key = _ore_key(pos)
            if self._bans.get(key, 0.0) > now:
                continue
            if abs(pos.z - player.pos.z) > self.max_dz:
                continue
            if not self._in_search_area(pos):
                continue
            dist = player.pos.dist(pos)
            if dist >= best_d:
                continue
            if self.occupied_radius > 0 and self._is_occupied(player.pos, pos):
                self._bans[key] = now + 6.0
                if now - self._logged_occupied.get(key, -1e9) > 10.0:
                    self._logged_occupied[key] = now
                    self._j_event("target", "точка занята другим игроком — пропускаю", pos)
                continue
            best, best_d = pos, dist
        if best is None:
            if self._target is None and self.route is None:
                self._release()
            return
        self._target = _OreTarget(best, _ore_key(best), now)
        self._missing_scans = 0
        self._presence_seq = self._scan_seq
        self._state = "moving"
        self._reset_nav(player, now)
        self._last_reason = f"выбрана ближайшая свободная руда, {best_d:.1f} м"
        self._j_target(best, self._last_reason)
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
        self._steer_and_run(ctx, player, cam.yaw, bearing, now, d3)
        if self._target is not None and now - target.started > self.run_timeout:
            self.log.warning("не дошёл до руды за %.0f с — пропускаю её на %.0f с", self.run_timeout, self.ban_time)
            if self._session is not None:
                self._session.add_failure()
            self._j_event("fail", f"не дошёл до руды за {self.run_timeout:.0f} с — бан на {self.ban_time:.0f} с", target.pos)
            self._bans[target.key] = now + self.ban_time
            self._drop_target(f"не дошёл до руды за {self.run_timeout:.0f} с — пропускаю")
            self._reset_nav(player, now)

    def _start_digging(self, ctx: Context, dist: float, now: float) -> None:
        target = self._target
        assert target is not None
        self._release()
        self._state = "digging"
        self._dig_started = now
        self._dig_presses = 0
        self._missing_scans = 0
        self._presence_seq = self._scan_seq
        self._next_dig_press = now + self.dig_retry
        self._last_reason = f"у руды в {dist:.1f} м — жму {self.dig_key}"
        self.log.info(
            "у руды (%.1f, %.1f, %.1f) в %.1f м — жму %s",
            target.pos.x, target.pos.y, target.pos.z, dist, self.dig_key,
        )
        ctx.input.key(self.dig_key, self.dig_key_hold)
        self._dig_presses += 1

    def _update_digging(self, ctx: Context, player: PlayerState, now: float) -> None:
        target = self._target
        if target is None:
            self._state = "moving"
            return
        elapsed = now - self._dig_started
        if self._missing_scans >= self.confirm_scans:
            self._finish_digging(now, f"руда исчезла после {self._dig_presses} нажатий {self.dig_key} за {elapsed:.1f} с")
            return
        if elapsed >= self.dig_timeout:
            self.log.warning("руда не исчезла за %.0f с — бросаю, бан на 5 с", self.dig_timeout)
            if self._session is not None:
                self._session.add_failure()
            self._j_event("fail", f"руда не исчезла за {self.dig_timeout:.0f} с — бросаю (бан 5 с)", target.pos)
            self._bans[target.key] = now + 5.0
            self._drop_target(f"руда не исчезла за {self.dig_timeout:.0f} с")
            self._reset_nav(player, now)
            return
        exists = self._ore_exists(self._ores, target.pos)
        if exists and now >= self._next_dig_press:
            ctx.input.key(self.dig_key, self.dig_key_hold)
            self._dig_presses += 1
            self._next_dig_press = now + self.dig_retry

    def _finish_digging(self, now: float, reason: str) -> None:
        self.cycles += 1
        self.log.info("%s; всего циклов: %d", reason, self.cycles)
        if self._target is not None:
            self._j_event("mined", "руда исчезла без подтверждения награды", self._target.pos, detail=reason)
        if self._session is not None:
            self._session.unverified_mined += 1
            self._session.reset_failures()
        self._target = None
        self._missing_scans = 0
        self._state = "moving"
        self._resync = True
        self._next_pick_at = now + self.post_dig_delay
        self._steer.reset()
        self._j_target(None, "руда исчезла — выбираю следующую")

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
        self._route_best_dist = math.inf
        self._route_idx_since = now
        return True

    def _follow_route(self, ctx: Context, player: PlayerState, cam: CameraState, now: float) -> None:
        route = self.route
        assert route is not None
        n = len(route)
        if self._resync:
            same_level = [i for i, point in enumerate(route) if abs(point.z - player.pos.z) < 4.0]
            self._route_idx = min(same_level or range(n), key=lambda i: route[i].dist(player.pos))
            self._route_best_dist = math.inf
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
        route_distance = route[self._route_idx].dist(player.pos)
        if route_distance + self.stuck_min_move < self._route_best_dist:
            self._route_best_dist = route_distance
            self._route_idx_since = now
        if not self._running:
            self._route_idx_since = now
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
            dx, dy = tw.x - player.pos.x, tw.y - player.pos.y
            next_dx, next_dy = nw.x - tw.x, nw.y - tw.y
            if dx * next_dx + dy * next_dy < 0 or tw.dist(nw) > 12.0:
                break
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
            if self._session is not None:
                self._session.add_failure()
            self._j_event("fail", f"застрял на пути к руде — бан на {self.ban_time:.0f} с", self._target.pos)
            self._bans[self._target.key] = now + self.ban_time
            self._drop_target(f"застрял — пропускаю руду на {self.ban_time:.0f} с")
        elif self.route is not None:
            self.log.info("застрял на маршруте — пропускаю 3 точки")
            self._j_event("fail", "застрял на маршруте — пропускаю 3 точки", self._last_player_pos)
            for _ in range(3):
                if not self._advance_route(now):
                    break

    def _steer_and_run(
        self, ctx: Context, player: PlayerState, cam_yaw: float, bearing: float, now: float,
        goal_distance: float | None = None,
    ) -> None:
        err = _wrap180(bearing - cam_yaw)
        dx = self._steer.update(err)
        if dx != 0:
            ctx.input.mouse_rel(dx, 0.0)
        turn_limit = max(self.steer_tolerance * 2.5, 12.0)
        if abs(err) <= turn_limit + (5.0 if self._running else 0.0):
            if not self._running:
                ctx.input.key_down(self.run_key)
                self._running = True
        elif self._running:
            ctx.input.key_up(self.run_key)
            self._running = False

        if not self._running:
            self._stuck_pos = player.pos
            self._last_goal_distance = goal_distance if goal_distance is not None else math.inf
            self._next_stuck_check = now + self.stuck_time
        if now >= self._next_stuck_check:
            moved = player.pos.dist2d(self._stuck_pos) if self._stuck_pos is not None else math.inf
            progress = self._last_goal_distance - goal_distance if goal_distance is not None else moved
            if progress < self.stuck_min_move:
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
            self._last_goal_distance = goal_distance if goal_distance is not None else math.inf
            self._next_stuck_check = now + self.stuck_time

    # ---------- пауза/возврат фокуса: отпустить клавиши и заново определить движение ----------
    def on_pause(self, now: float, reason: str) -> None:
        self._release()
        self._running = False  # флаг удержания W сбрасывается всегда (клавиши могли отпустить и снаружи)
        self._steer.reset()
        self._paused_at = now
        self._j_event("pause", f"пауза: {reason}", self._last_player_pos)
        self._sync_journal_state(now)

    def on_resume(self, now: float, reason: str) -> None:
        if self._paused_at is not None:
            shift = max(0.0, now - self._paused_at)
            if self._state == "digging":
                self._dig_started += shift
            if self._target is not None:
                self._target.started += shift
            if self._route_idx_since:
                self._route_idx_since += shift
            self._paused_at = None
        self._steer.reset()
        self._running = False  # движение определится заново по свежим координатам
        self._bounces = 0
        self._stuck_pos = None
        self._next_stuck_check = now + self.stuck_time
        # после паузы/возврата фокуса — свежий скан и заново определить нужное движение
        self._next_scan = 0.0
        self._resync = True
        self._next_pick_at = 0.0
        self._j_event("resume", f"возобновление: {reason}", self._last_player_pos)
        self._sync_journal_state(now)

    # ---------- профили ----------
    @staticmethod
    def _navigation_settings(cfg: dict) -> dict:
        where = "tasks.miner"
        values = {}
        values["scan_interval"] = number_value(cfg.get("scan_interval", 0.5), f"{where}.scan_interval", minimum=0.1, maximum=5.0)
        values["search_radius"] = number_value(cfg.get("search_radius", 60.0), f"{where}.search_radius", minimum=3.0, maximum=150.0)
        values["occupied_radius"] = number_value(cfg.get("occupied_radius", 4.0), f"{where}.occupied_radius", minimum=0.0, maximum=20.0)
        values["arrive_dist"] = number_value(cfg.get("arrive_dist", 1.7), f"{where}.arrive_dist", minimum=0.5, maximum=5.0)
        values["route_arrive"] = number_value(cfg.get("route_arrive", 3.0), f"{where}.route_arrive", minimum=0.5, maximum=8.0)
        values["look_ahead"] = number_value(cfg.get("look_ahead", 7.0), f"{where}.look_ahead", minimum=0.0, maximum=30.0)
        values["max_dz"] = number_value(cfg.get("max_dz", 6.0), f"{where}.max_dz", minimum=0.5, maximum=30.0)
        values["dig_key"] = validate_key(cfg.get("dig_key", "alt"), f"{where}.dig_key")
        values["dig_key_hold"] = number_value(cfg.get("dig_key_hold", 0.1), f"{where}.dig_key_hold", minimum=0.01, maximum=2.0)
        values["dig_retry"] = number_value(cfg.get("dig_retry", 1.0), f"{where}.dig_retry", minimum=0.2, maximum=10.0)
        values["dig_timeout"] = number_value(cfg.get("dig_timeout", 15.0), f"{where}.dig_timeout", minimum=1.0, maximum=120.0)
        values["post_dig_delay"] = number_value(cfg.get("post_dig_delay", 0.4), f"{where}.post_dig_delay", minimum=0.0, maximum=30.0)
        values["run_key"] = validate_key(cfg.get("run_key", "w"), f"{where}.run_key")
        values["steer_tolerance"] = number_value(cfg.get("steer_tolerance", 4.0), f"{where}.steer_tolerance", minimum=0.5, maximum=45.0)
        values["steer_gain"] = number_value(cfg.get("steer_gain", 3.0), f"{where}.steer_gain", minimum=-40.0, maximum=40.0)
        if values["steer_gain"] == 0:
            raise ConfigError(f"{where}.steer_gain: не может быть 0 (укажите, например, 3.0 или -3.0)")
        values["steer_max_step"] = number_value(cfg.get("steer_max_step", 220.0), f"{where}.steer_max_step", minimum=10.0, maximum=2000.0)
        values["stuck_time"] = number_value(cfg.get("stuck_time", 1.8), f"{where}.stuck_time", minimum=0.3, maximum=10.0)
        values["stuck_min_move"] = number_value(cfg.get("stuck_min_move", 0.6), f"{where}.stuck_min_move", minimum=0.05, maximum=5.0)
        values["max_bounces"] = int(number_value(cfg.get("max_bounces", 3), f"{where}.max_bounces", minimum=1.0, maximum=20.0))
        values["ban_time"] = number_value(cfg.get("ban_time", 30.0), f"{where}.ban_time", minimum=1.0, maximum=600.0)
        values["skip_after"] = number_value(cfg.get("skip_after", 4.0), f"{where}.skip_after", minimum=1.0, maximum=30.0)
        values["run_timeout"] = number_value(cfg.get("run_timeout", 25.0), f"{where}.run_timeout", minimum=2.0, maximum=300.0)
        values["route_loop"] = bool_value(cfg.get("route_loop", True), f"{where}.route_loop")
        values["confirm_scans"] = int(number_value(cfg.get("confirm_scans", 2), f"{where}.confirm_scans", minimum=1.0, maximum=10.0))
        return values

    def apply_profile(self, profile: dict[str, Any]) -> None:
        raw = dict(self._default_navigation)
        raw.update({key: value for key, value in (profile.get("navigation") or {}).items() if key in NAV_KEYS})
        settings = self._navigation_settings(raw)
        area = profile.get("search_area") or {}
        center, radius = area.get("center"), area.get("radius")
        area_center = tuple(number_value(value, "профиль.search_area.center") for value in center) if center else None
        area_radius = number_value(radius, "профиль.search_area.radius", minimum=0.001) if radius is not None else None
        models = tuple(profile.get("ore_models") or self._default_models)
        route_file = profile.get("route_file", self._default_route_file).strip()
        route = _load_patrol_route(resolve_path(self.app, route_file)) if route_file else None

        self._release()
        for key, value in settings.items():
            setattr(self, key, value)
        self.search_area_center = area_center
        self.search_area_radius = area_radius
        self.ore_models = models
        self.route_file, self.route = route_file, route
        self._route_done = self._route_done_logged = False
        self._resync = True
        self._target = None
        self._missing_scans = 0
        self._state = "moving"
        self._steer = SteerController(self.steer_gain, self.steer_tolerance, self.steer_max_step)
        self._next_scan = 0.0
        self._record_cfg.update(settings, ore_models=list(models), route_file=route_file)

    # ---------- жизненный цикл ----------
    def activate(self, now: float) -> None:
        self._steer.reset()
        self._next_connect = now
        self._next_scan = 0.0
        self._resync = True
        self._paused_at = None
        if self.recorder is None and self._record_path is not None:
            try:
                self.recorder = self._recorder_header()
                self._record_t0 = None
            except Exception as exc:  # noqa: BLE001
                self.log.warning("не удалось начать запись сессии: %s", exc)

    def deactivate(self, now: float) -> None:
        self._release()

    def close(self) -> None:
        self._release()
        rec, self.recorder = self.recorder, None
        if rec is not None:
            try:
                rec.close()
            except Exception:
                pass
        mem, self._mem = self._mem, None
        if mem is not None:
            try:
                mem.close()
            except Exception:
                pass
