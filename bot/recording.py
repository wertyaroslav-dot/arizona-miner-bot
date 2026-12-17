"""Запись сессии шахтёра и её офлайн-воспроизведение (без GTA и без игрового ввода).

Формат файла — JSON Lines:
  {"kind": "header", "version": 1, "config": {...}, "app": {...}}
  {"kind": "tick", "t": 0.051, "player": {"pos": [x,y,z], "fwd": [x,y,z]} | null,
   "cam": {"dir": [x,y,z]} | null,
   "scan": {"ok": true, "ores": [[x,y,z], ...], "peds": [[x,y,z], ...]} |
           {"ok": false, "error": "..."} | отсутствует, если на этом шаге скана не было,
   "state": "approach|dig|patrol|idle|stale", "target": [x,y,z] | null,
   "action": {"run": bool, "key_down": [...], "key_up": [...], "mouse": [dx, dy]}}
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .gta_mem import CameraState, MemoryReadError, PlayerState, Vec3


class SessionRecorder:
    """Пишет заголовок и шаги сессии в JSONL."""

    def __init__(self, path: Path, header: dict[str, Any] | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("w", encoding="utf-8")
        if header is not None:
            self.write({"kind": "header", "version": 1, "wall": time.time(), **header})

    def write(self, record: dict[str, Any]) -> None:
        if self._fh is None:
            return
        self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._fh.flush()

    def close(self) -> None:
        fh, self._fh = self._fh, None
        if fh is not None:
            fh.close()


def load_recording(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    header: dict[str, Any] = {}
    steps: list[dict[str, Any]] = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ValueError(f"не удалось прочитать запись {path}: {exc}") from exc
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{i}: некорректный JSON: {exc}") from exc
        if not isinstance(rec, dict):
            raise ValueError(f"{path}:{i}: ожидается объект JSON")
        if rec.get("kind") == "header":
            header = rec
        elif rec.get("kind") == "tick":
            steps.append(rec)
    if not steps:
        raise ValueError(f"в записи {path} нет шагов (kind=tick)")
    return header, steps


def _vec(raw: Any) -> Vec3 | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        return None
    return Vec3(float(raw[0]), float(raw[1]), float(raw[2]))


class _ReplayMemory:
    """Подставная «память игры»: отдаёт наблюдения из записи шаг за шагом."""

    def __init__(self) -> None:
        self.step: dict[str, Any] | None = None
        self._last_scan: dict[str, Any] | None = None
        self.desync: list[str] = []

    def set_step(self, step: dict[str, Any]) -> None:
        self.step = step

    def player(self) -> PlayerState | None:
        step = self.step or {}
        raw = step.get("player")
        if not raw:
            return None
        pos, fwd = _vec(raw.get("pos")), _vec(raw.get("fwd"))
        if pos is None or fwd is None:
            return None
        return PlayerState(pos, fwd)

    def camera(self) -> CameraState | None:
        step = self.step or {}
        raw = step.get("cam")
        if not raw:
            return None
        d = _vec(raw.get("dir"))
        if d is None:
            return None
        pos = _vec(raw.get("pos")) or Vec3(0.0, 0.0, 0.0)
        return CameraState(pos, d)

    def ores(self, models: tuple[int, ...] = (3930,)) -> list[Vec3]:
        scan = (self.step or {}).get("scan")
        if scan is None:
            # в записи на этом шаге скана не было; терпим рассинхрон расписания, отдаём прошлый скан
            self.desync.append("вызов скана руды на шаге без записи скана")
            scan = self._last_scan
            if scan is None:
                raise MemoryReadError("в записи ещё не было ни одного скана")
        if not scan.get("ok", False):
            raise MemoryReadError(scan.get("error") or "ошибка чтения пула (из записи)")
        return [_vec(p) for p in scan.get("ores", []) if _vec(p) is not None]  # type: ignore[misc]

    def peds(self) -> list[Vec3]:
        scan = (self.step or {}).get("scan")
        if scan is None:
            scan = self._last_scan
            if scan is None:
                raise MemoryReadError("в записи ещё не было ни одного скана")
        if not scan.get("ok", False):
            raise MemoryReadError(scan.get("error") or "ошибка чтения пула (из записи)")
        self._last_scan = scan
        return [_vec(p) for p in scan.get("peds", []) if _vec(p) is not None]  # type: ignore[misc]

    def close(self) -> None:
        pass


@dataclass
class ReplayReport:
    steps: int
    events: list[dict[str, Any]] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    mismatches: list[str] = field(default_factory=list)
    desync: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "steps": self.steps,
            "events": self.events,
            "changes": self.changes,
            "mismatches": self.mismatches,
            "desync": self.desync,
        }


def replay_file(path: Path, config_dir: Path | None = None, logger: logging.Logger | None = None) -> ReplayReport:
    """Прогоняет запись через настоящую логику выбора цели MinerTask (без GTA и без ввода)."""
    from .journal import DecisionJournal
    from .tasks.base import Context
    from .tasks.miner import MinerTask, STATE_LABELS

    header, steps = load_recording(path)
    miner_cfg = dict((header.get("config") or {}).get("miner") or {})
    app_cfg = dict(header.get("app") or {})
    if config_dir is not None:
        app_cfg["_config_dir"] = str(config_dir)
    elif "_config_dir" not in app_cfg:
        app_cfg["_config_dir"] = str(Path(__file__).resolve().parent.parent)
    app_cfg.setdefault("window_title", "replay")

    log = (logger or logging.getLogger("replay")).getChild("miner")
    class _SilentInput:
        def key_down(self, key): pass
        def key_up(self, key): pass
        def key(self, key, hold=0.05): pass
        def mouse_rel(self, dx, dy): pass
        def click(self, x, y, button="left"): pass
        @property
        def held_keys(self): return frozenset()

    task = MinerTask(miner_cfg, app_cfg, _SilentInput(), log)
    task._record_path = None  # воспроизведение ничего не пишет поверх записи
    task.recorder = None
    fake_mem = _ReplayMemory()
    task._connect_fn = lambda _title: fake_mem
    journal = DecisionJournal()
    task.set_journal(journal)
    task.activate(0.0)
    ctx = Context(input=_SilentInput(), origin=(0, 0), size=(16, 16), is_foreground=True, now=0.0)
    frame = None
    report = ReplayReport(steps=len(steps))

    prev_state: str | None = None
    prev_target: Any = None
    for i, step in enumerate(steps, 1):
        ctx.now = float(step.get("t", 0.0))
        fake_mem.set_step(step)
        try:
            task.update(ctx, frame)  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001
            report.mismatches.append(f"шаг {i}: исключение при воспроизведении: {type(exc).__name__}: {exc}")
            break
        new_state = task.decision_state()
        new_target = task.target_pos()
        rec_state = step.get("state")
        rec_target = step.get("target")
        if rec_state is not None and rec_state != new_state:
            report.mismatches.append(
                f"шаг {i} (t={ctx.now:.2f}с): состояние в записи «{STATE_LABELS.get(rec_state, rec_state)}», "
                f"при воспроизведении «{STATE_LABELS.get(new_state, new_state)}»"
            )
        if new_state != prev_state or new_target != prev_target:
            target_txt = "нет" if new_target is None else f"({new_target[0]:.1f}, {new_target[1]:.1f}, {new_target[2]:.1f})"
            player = step.get("player") or {}
            pos = player.get("pos") if isinstance(player, dict) else None
            pos_txt = "?" if not pos else f"({pos[0]:.1f}, {pos[1]:.1f}, {pos[2]:.1f})"
            report.changes.append(
                f"шаг {i} (t={ctx.now:.2f}с, игрок {pos_txt}): состояние → «{STATE_LABELS.get(new_state, new_state)}», цель → {target_txt}"
            )
            prev_state, prev_target = new_state, new_target
        if "target" in step:
            expected = _vec(rec_target)
            actual = _vec(new_target)
            if (expected is None) != (actual is None) or (
                expected is not None and actual is not None and expected.dist(actual) > 0.01
            ):
                report.mismatches.append(f"шаг {i}: цель в записи {rec_target}, при воспроизведении {new_target}")
    # события журнала (причины смены цели/остановок) с привязкой к шагам по времени
    for ev in journal.to_jsonl():
        report.events.append(ev)
    report.desync = list(fake_mem.desync)
    return report
