"""Общие заглушки для тестов: ввод, память GTA, захват окна, сборка miner/движка."""
from __future__ import annotations

import logging
import math
from pathlib import Path

import numpy as np

from bot.engine import BotEngine
from bot.gta_mem import CameraState, MemoryReadError, PlayerState, Vec3
from bot.tasks.base import Context
from bot.tasks.miner import MinerTask

ROOT = Path(__file__).resolve().parent.parent


class FakeInput:
    """Записывает вызовы ввода, отслеживает удержания (как InputController, но без ОС)."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self._held: set[str] = set()

    @property
    def held_keys(self) -> frozenset[str]:
        return frozenset(self._held)

    def is_held(self, key: str) -> bool:
        return key in self._held

    def key_down(self, key: str) -> None:
        self.calls.append(("down", key))
        self._held.add(key)

    def key_up(self, key: str) -> None:
        self.calls.append(("up", key))
        self._held.discard(key)

    def key(self, key: str, hold: float = 0.05) -> None:
        self.calls.append(("key", key))

    def mouse_rel(self, dx: float, dy: float) -> None:
        self.calls.append(("mouse", dx, dy))

    def click(self, x: int, y: int, button: str = "left") -> None:
        self.calls.append(("click", x, y))

    def release_all(self) -> list[str]:
        released = sorted(self._held)
        self._held.clear()
        for k in released:
            self.calls.append(("up", k))
        return released

    def count(self, kind: str, key: str | None = None) -> int:
        return sum(1 for c in self.calls if c[0] == kind and (key is None or (len(c) > 1 and c[1] == key)))


class FakeMemory:
    """Подставная память GTA: игрок/камера/руда/педы + управляемые ошибки чтения пула."""

    def __init__(self) -> None:
        self.pid = 4242
        self.player_state: PlayerState | None = None
        self.cam_state: CameraState | None = None
        self.ores_list: list[Vec3] = []
        self.peds_list: list[Vec3] = []
        self.fail: str | None = None  # None | 'ores' | 'peds' | 'pool' | 'player' | 'camera'
        self.closed = False
        self.ores_calls = 0
        self.peds_calls = 0

    def player(self) -> PlayerState | None:
        if self.fail == "player":
            return None
        return self.player_state

    def camera(self) -> CameraState | None:
        if self.fail == "camera":
            return None
        return self.cam_state

    def ores(self, models=(3930,)) -> list[Vec3]:
        self.ores_calls += 1
        if self.fail in ("ores", "pool"):
            raise MemoryReadError("тест: ошибка чтения пула объектов")
        return list(self.ores_list)

    def peds(self) -> list[Vec3]:
        self.peds_calls += 1
        if self.fail in ("peds", "pool"):
            raise MemoryReadError("тест: ошибка чтения пула педов")
        return list(self.peds_list)

    def close(self) -> None:
        self.closed = True


def player_at(x: float, y: float, z: float, fwd: tuple[float, float, float] = (1.0, 0.0, 0.0)) -> PlayerState:
    return PlayerState(Vec3(x, y, z), Vec3(*fwd))


def camera_yaw(yaw_deg: float, pos: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> CameraState:
    r = math.radians(yaw_deg)
    return CameraState(Vec3(*pos), Vec3(math.cos(r), math.sin(r), 0.0))


MINER_CFG_BASE: dict = dict(
    scan_interval=0.5, search_radius=60.0, occupied_radius=0.0, arrive_dist=1.7, route_arrive=3.0,
    look_ahead=7.0, max_dz=6.0, dig_key="alt", dig_key_hold=0.1, dig_retry=1.0, dig_timeout=5.0,
    post_dig_delay=0.4, run_key="w", steer_tolerance=4.0, steer_gain=3.0, steer_max_step=220.0,
    stuck_time=1.8, stuck_min_move=0.6, max_bounces=3, ban_time=30.0, skip_after=4.0, run_timeout=25.0,
    route_loop=True, stats_every=0.0, confirm_scans=2, ore_models=[3930],
)


def make_miner(mem: FakeMemory, overrides: dict | None = None, app_cfg: dict | None = None,
               input_ctl=None, record_file: Path | None = None):
    cfg = dict(MINER_CFG_BASE)
    cfg.update(overrides or {})
    if record_file is not None:
        cfg["record_file"] = str(record_file)
    app = {"window_title": "test", "_config_dir": str(ROOT)}
    if app_cfg:
        app.update(app_cfg)
    inp = input_ctl or FakeInput()
    task = MinerTask(cfg, app, inp, logging.getLogger("test.miner"))
    task._connect_fn = lambda _title: mem
    task.activate(0.0)
    return task, inp


class FakeCapture:
    def __init__(self, width: int = 8, height: int = 8) -> None:
        self.foreground = True
        self.frame = np.zeros((height, width, 3), dtype=np.uint8)
        self.grab_calls = 0
        self.title = "fake"
        self.closed = False

    def grab(self):
        self.grab_calls += 1
        return self.frame, (0, 0, self.frame.shape[1], self.frame.shape[0])

    def is_foreground(self) -> bool:
        return self.foreground

    def focus(self) -> bool:
        return True

    def close(self) -> None:
        self.closed = True

    def list_candidates(self):
        return []


def make_engine(tmpdir: Path, tasks: dict | None = None, extra: dict | None = None, dry_run: bool = True):
    cfg = {
        "window_title": "Arizona RP", "fps": 20, "dry_run": True, "only_when_foreground": True,
        "hotkeys": {"toggle_pause": "F9", "stop": "F10"}, "commands": {"enabled": False},
        "tasks": tasks if tasks is not None else {"miner": dict(MINER_CFG_BASE, enabled=True)},
        "session_report": {"enabled": True, "dir": str(tmpdir)},
        "session_limits": {"enabled": False},
    }
    if extra:
        cfg.update(extra)
    cap = FakeCapture()
    eng = BotEngine(cfg, dry_run=dry_run, logger=logging.getLogger("test.engine"), capture=cap, lenient=True)
    return eng, cap


def attach_fake_memory(engine: BotEngine, mem: FakeMemory) -> MinerTask:
    task = engine._miner_task()
    assert task is not None
    task._connect_fn = lambda _title: mem
    return task


def build_failure_example(path: Path):
    """Прогоняет реальный MinerTask по сценарию со сбоем чтения пула и пишет запись сессии (JSONL).

    Сценарий: руда видна -> идём к ней (W) -> приближаемся -> добыча (ALT) ->
    ошибка чтения пула (данные устарели, W отпущена) -> та же руда снова видна ->
    руда исчезла -> подтверждённая добыча (2 свежих скана).
    Возвращает (task, journal, FakeMemory, FakeInput, ctx).
    """
    import logging as _logging

    from bot.journal import DecisionJournal
    from bot.session import SessionTracker

    mem = FakeMemory()
    mem.player_state = player_at(0.0, 0.0, 0.0)
    mem.cam_state = camera_yaw(0.0)
    ore = Vec3(10.0, 0.0, 0.0)
    mem.ores_list = [ore]
    cfg = dict(MINER_CFG_BASE)
    cfg.update(scan_interval=0.5, dig_retry=0.4, dig_timeout=5.0, confirm_scans=2)
    cfg["record_file"] = str(path)
    app = {"window_title": "Arena RP", "_config_dir": str(ROOT)}
    inp = FakeInput()
    task = MinerTask(cfg, app, inp, _logging.getLogger("test.example"))
    task._connect_fn = lambda _t: mem
    task.activate(0.0)
    journal = DecisionJournal()
    task.set_journal(journal)
    session = SessionTracker()
    session.start(0.0, wall=1000.0)
    task.set_session(session)
    ctx = Context(input=inp, origin=(0, 0), size=(8, 8), is_foreground=True, now=0.0)

    # (t, player_x, ores_list, fail)
    timeline = [
        (0.0, 0.0, [ore], None),
        (0.1, 1.5, [ore], None),
        (0.2, 3.0, [ore], None),
        (0.3, 4.5, [ore], None),
        (0.4, 6.0, [ore], None),
        (0.5, 7.5, [ore], None),           # скан №1: руда видна
        (0.6, 8.6, [ore], None),           # прибыли (d3=1.4 <= 1.7) -> ALT
        (0.7, 8.6, [ore], None),
        (1.0, 8.6, [ore], "pool"),          # скан №2: ошибка чтения пула (устарело)
        (1.2, 8.6, [ore], "pool"),
        (1.5, 8.6, [ore], None),            # скан №3: та же руда снова видна
        (1.6, 8.6, [ore], None),
        (2.0, 8.6, [], None),               # скан №4: руды нет (1-й свежий скан)
        (2.5, 8.6, [], None),               # скан №5: подтверждено -> добыча
        (2.7, 8.6, [], None),
    ]
    for t, px, ores, fail in timeline:
        mem.player_state = player_at(px, 0.0, 0.0)
        mem.ores_list = list(ores)
        mem.fail = fail
        ctx.now = t
        task.update(ctx, None)  # type: ignore[arg-type]
    if task.recorder is not None:
        task.recorder.close()
    session.finish("admin_freeze", "пример записи со сбоем (офлайн)", now=2.7, wall=1002.7)
    return task, journal, mem, inp, ctx
