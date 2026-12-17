"""Главный цикл бота: захват кадра, горячие клавиши, команды из чата, управление задачами на лету.

Общий механизм сессии:
- пауза/потеря фокуса/сворачивание/ввод в чате -> приостановка задач: задачи отпускают
  зажатые клавиши (on_pause), движок дополнительно сбрасывает все удержания input.release_all();
  после возврата задачи заново определяют нужное движение (on_resume);
- остановка (ручная, горячая клавиша, команда, фриз/спек администратора, лимиты) ->
  request_stop(reason) -> выход из цикла -> задачи деактивируются, клавиши отпускаются,
  формируется один отчёт сессии (JSON + CSV) с причиной остановки.
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from typing import Callable

from .capture import WindowCapture
from .config import ConfigError, bool_value, resolve_path
from .ingame import IngameCommandListener, normalize_command
from .input_ctl import InputController
from .journal import DecisionJournal
from .profiles import DEFAULT_PROFILE_NAME, list_profiles, load_named_profile, profiles_dir
from .session import (
    STOP_ADMIN_FREEZE,
    STOP_ADMIN_SPEC,
    STOP_COMMAND,
    STOP_CTRL_C,
    STOP_HOTKEY,
    STOP_LIMIT_FAILURES,
    STOP_LIMIT_MINED,
    STOP_LIMIT_TIME,
    STOP_MANUAL,
    SessionLimits,
    SessionTracker,
    reason_label,
    report_paths,
)
from .signals import admin_signals_from_cfg
from .tasks.base import Context, Task, TaskSlot, build_slots

_VK: dict[str, int] = {f"f{i}": 0x6F + i for i in range(1, 13)}
_VK.update({chr(c): c for c in range(ord("A"), ord("Z") + 1)})
_VK.update({str(d): ord(str(d)) for d in range(10)})
_COMMAND_OPS = ("toggle", "on", "off", "pause", "resume", "stop", "status")


def parse_hotkey(name: object, where: str) -> int:
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"{where}: укажите клавишу, например F9")
    key = name.strip().lower()
    if key not in _VK:
        raise ConfigError(f"{where}: поддерживаются F1-F12, буквы A-Z и цифры 0-9, получено {name!r}")
    return _VK[key]


def _vk_down(vk: int) -> bool:
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


def _vk_name(vk: int) -> str:
    for name, code in _VK.items():
        if code == vk:
            return name.upper()
    return hex(vk)


class BotEngine:
    def __init__(
        self,
        cfg: dict,
        *,
        dry_run: bool = False,
        logger: logging.Logger | None = None,
        capture: WindowCapture | None = None,
        lenient: bool = False,
    ) -> None:
        self.cfg = cfg
        self.log = logger or logging.getLogger("bot")
        self.dry_run = bool(dry_run or bool_value(cfg.get("dry_run", False), "dry_run"))
        self.fps = float(cfg.get("fps", 10))
        self.only_foreground = bool_value(cfg.get("only_when_foreground", True), "only_when_foreground")
        self.focus_window = bool_value(cfg.get("focus_window", False), "focus_window")
        self.include_browser_windows = bool_value(
            cfg.get("include_browser_windows", False), "include_browser_windows"
        )
        self.input_failsafe = bool_value(cfg.get("input_failsafe", True), "input_failsafe")
        self.capture = capture or WindowCapture(
            cfg["window_title"], include_browser_windows=self.include_browser_windows
        )
        self.input = InputController(
            dry_run=self.dry_run,
            logger=self.log.getChild("input"),
            failsafe=self.input_failsafe,
        )
        hot = cfg.get("hotkeys") or {}
        if not isinstance(hot, dict):
            raise ConfigError("hotkeys: ожидается словарь")
        self.vk_toggle = parse_hotkey(hot.get("toggle_pause", "F9"), "hotkeys.toggle_pause")
        self.vk_stop = parse_hotkey(hot.get("stop", "F10"), "hotkeys.stop")

        # ---- сессия, журнал, лимиты, сигналы администратора, отчёт ----
        self.session = SessionTracker(limits=SessionLimits.from_cfg(cfg.get("session_limits")))
        self.journal = DecisionJournal()
        report_cfg = cfg.get("session_report") if isinstance(cfg.get("session_report"), dict) else {}
        self.report_enabled = bool_value(report_cfg.get("enabled", True), "session_report.enabled")
        report_dir = report_cfg.get("dir", "logs")
        if not isinstance(report_dir, str) or not report_dir.strip():
            raise ConfigError("session_report.dir: ожидается путь строкой")
        self.report_dir = resolve_path(cfg, report_dir)
        self.admin_monitor = admin_signals_from_cfg(cfg, resolve_path)

        self.slots: list[TaskSlot] = build_slots(cfg, self.input, self.log.getChild("tasks"), lenient=lenient)
        for slot in self.slots:
            task = slot.task
            if task is None:
                continue
            if hasattr(task, "set_session"):
                try:
                    task.set_session(self.session)
                except Exception:
                    self.log.exception("не удалось привязать сессию к задаче %s", slot.name)
            if hasattr(task, "set_journal"):
                try:
                    task.set_journal(self.journal)
                except Exception:
                    self.log.exception("не удалось привязать журнал к задаче %s", slot.name)

        # ---- профили шахты ----
        self.profiles_dir = profiles_dir(cfg)
        self.active_profile_name: str = DEFAULT_PROFILE_NAME
        self.profile_display: str = "Текущий конфиг (по умолчанию)"
        self.command_bindings = self._parse_command_bindings(cfg)
        self._cmd_listener: IngameCommandListener | None = None

        self._ctx = Context(input=self.input, origin=(0, 0), size=(0, 0), is_foreground=False, now=time.monotonic())
        self.manual_paused = False
        self._running = False
        self._stop_event = threading.Event()
        self._stop_reason: str = ""
        self._stop_detail: str = ""
        self._suspended: str | None = None
        self._screen_blocked: str | None = None  # 'focus'|'minimized' — пауза только экранных задач
        self.last_report: dict | None = None
        self.last_report_paths: tuple | None = None
        self._prev = {"toggle": False, "stop": False}
        self._warn_times: dict[str, float] = {}
        self._error_times: dict[str, float] = {}
        self.on_change: Callable[[], None] | None = None
        self.input.can_send = lambda: (
            not self._stop_event.is_set() and not self.paused
            and (not self.only_foreground or self._game_in_focus())
        )
        prof_name = cfg.get("profile") or ""
        if isinstance(prof_name, str) and prof_name.strip():
            ok, message = self.apply_mine_profile(prof_name.strip())
            if not ok:
                self.log.warning("профиль шахты %r не применён: %s", prof_name, message)

    # ---------- конфигурация команд ----------
    def _parse_command_bindings(self, cfg: dict) -> dict[str, str]:
        raw = cfg.get("commands") or {}
        if not isinstance(raw, dict):
            raise ConfigError("commands: ожидается словарь с enabled и bindings")
        if not bool_value(raw.get("enabled", False), "commands.enabled"):
            return {}
        bindings = raw.get("bindings")
        if not isinstance(bindings, dict) or not bindings:
            raise ConfigError(
                "commands.bindings: нужен непустой словарь {команда: действие}, например {'/mine': 'toggle:mine'}"
            )
        parsed: dict[str, str] = {}
        for command, action in bindings.items():
            if not isinstance(action, str) or not action.strip():
                raise ConfigError(f"commands.bindings[{command!r}]: действие должно быть непустой строкой")
            where = f"commands.bindings[{command!r}]"
            op, _, _arg = action.strip().partition(":")
            op = op.strip().lower()
            if op not in _COMMAND_OPS:
                raise ConfigError(
                    f"{where}: неизвестное действие {action!r}. Доступны: toggle:<задача>, on:<задача>, "
                    f"off:<задача>, pause, resume, stop, status"
                )
            cmd = normalize_command(command)
            if not cmd:
                raise ConfigError("commands.bindings: пустая команда")
            if cmd in parsed:
                raise ConfigError(f"commands.bindings: команда {command!r} указана дважды")
            parsed[cmd] = action.strip()
        return parsed

    # ---------- состояние и задачи ----------
    @property
    def running(self) -> bool:
        return self._running

    @property
    def paused(self) -> bool:
        return bool(self.manual_paused or time.monotonic() < self._ctx.resume_at)

    @property
    def stop_reason(self) -> str:
        return self._stop_reason

    @property
    def stop_detail(self) -> str:
        return self._stop_detail

    @property
    def suspended_reason(self) -> str | None:
        return self._suspended

    @property
    def last_stop_text(self) -> str:
        if not self._stop_reason:
            return ""
        return reason_label(self._stop_reason, self._stop_detail)

    @property
    def chat_input_active(self) -> bool:
        return bool(self._cmd_listener.chat_input_active) if self._cmd_listener is not None else False

    def _find_slot(self, name: str) -> TaskSlot | None:
        for slot in self.slots:
            if slot.name == name:
                return slot
        return None

    def enabled_tasks(self) -> list[Task]:
        return [slot.task for slot in self.slots if slot.enabled and slot.task is not None]

    def _notify(self) -> None:
        callback = self.on_change
        if callback is not None:
            try:
                callback()
            except Exception:
                pass

    def _game_in_focus(self) -> bool:
        try:
            return self.capture.is_foreground()
        except Exception:
            return False

    def _clear_chat_input(self, count: int) -> None:
        """Стирает набранную в чате строку и закрывает чат (вызывается из потока команд)."""
        for _ in range(max(0, min(int(count), 64))):
            self.input.key("backspace", 0.02)
        self.input.key("esc", 0.05)

    def set_task_enabled(self, name: str, enabled: bool) -> tuple[bool, str]:
        slot = self._find_slot(name)
        if slot is None:
            return False, f"задача {name!r} не найдена"
        if enabled and slot.task is None:
            return False, f"задача {slot.name} недоступна: {slot.error}"
        if slot.enabled == enabled:
            return True, f"задача {slot.name} уже {'включена' if enabled else 'выключена'}"
        assert slot.task is not None
        now = time.monotonic()
        if enabled:
            slot.task.activate(now)
            slot.enabled = True
        else:
            slot.enabled = False
            try:
                slot.task.on_pause(now, "disabled")
            except Exception:
                pass
            slot.task.deactivate(now)
            self.input.release_all()
        message = f"задача {slot.name}: {'включена' if enabled else 'выключена'}"
        self.log.info("%s", message)
        self._notify()
        return True, message

    def set_paused(self, paused: bool) -> None:
        self._ctx.now = time.monotonic()
        if paused:
            if not self.paused:
                self.manual_paused = True
                self.log.info("пауза (продолжить — %s или команда /bot)", _vk_name(self.vk_toggle))
                self._notify()
            return
        was_paused = self.manual_paused or self.paused
        self.manual_paused = False
        self._ctx.resume_at = 0.0
        if was_paused:
            self.log.info("выполнение продолжено")
            self._notify()

    def toggle_pause(self) -> bool:
        self.set_paused(not self.paused)
        return self.paused

    # ---------- общий механизм остановки сессии ----------
    def request_stop(self, reason: str = STOP_MANUAL, detail: str = "") -> None:
        """Единая точка остановки: ручная, F10, команда, фриз/спек, лимиты."""
        if not self._stop_reason:
            self._stop_reason = reason
            self._stop_detail = detail
            label = reason_label(reason, detail)
            self.log.info("остановка сессии: %s", label)
            self.journal.event("stop", f"остановка: {label}", coords=self._task_coords(), detail=detail)
            self._notify()
        self._stop_event.set()

    def _task_coords(self):
        miner = self._miner_task()
        pos = getattr(miner, "_last_player_pos", None)
        return (pos.x, pos.y, pos.z) if pos is not None else None

    def notify_admin_signal(self, kind: str, text: str = "") -> None:
        """Официальное уведомление: фриз администратором ('freeze') или наблюдение ('spec')."""
        if kind in ("freeze", "admin_freeze"):
            code = STOP_ADMIN_FREEZE
        elif kind in ("spec", "admin_spec"):
            code = STOP_ADMIN_SPEC
        else:
            return
        if self._stop_reason == code:
            return  # повторное уведомление не создаёт второй отчёт
        self.journal.event(
            "admin",
            f"уведомление администратора: {reason_label(code)}",
            coords=self._task_coords(),
            detail=text.strip()[:300],
        )
        self.log.warning("получено уведомление администратора (%s): %s", kind, text.strip()[:200])
        self.request_stop(code, detail=text.strip()[:200])

    def _check_limits(self, now: float) -> None:
        lim = self.session.limits
        if not lim.enabled or self._stop_event.is_set():
            return
        if (lim.max_duration_min > 0 and self.session.active and self.session.started_at is not None
                and now - self.session.started_at >= lim.max_duration_min * 60.0):
            self.request_stop(STOP_LIMIT_TIME, f"{lim.max_duration_min:g} мин")
        elif lim.max_confirmed > 0 and self.session.confirmed_mined >= lim.max_confirmed:
            self.request_stop(STOP_LIMIT_MINED, f"{self.session.confirmed_mined} ≥ {lim.max_confirmed} ед.")
        elif lim.max_consecutive_failures > 0 and self.session.consecutive_failures >= lim.max_consecutive_failures:
            self.request_stop(STOP_LIMIT_FAILURES, f"{self.session.consecutive_failures} подряд ≥ {lim.max_consecutive_failures}")

    def _suspend(self, reason: str) -> None:
        """Приостановка выполнения: задачи отпускают клавиши, движок сбрасывает все удержания."""
        if self._suspended is not None:
            return
        self._suspended = reason
        now = time.monotonic()
        self._ctx.now = now
        for slot in self.slots:
            if not slot.enabled or slot.task is None:
                continue
            try:
                slot.task.on_pause(now, reason)
            except Exception:
                self.log.exception("ошибка on_pause в задаче %s", slot.name)
        released = self.input.release_all()
        detail = f"отпущено клавиш: {', '.join(released)}" if released else ""
        if reason in ("manual_pause", "auto_pause"):
            self.journal.event("pause", "пауза: выполнение приостановлено, клавиши отпущены", detail=detail)
        elif reason == "focus":
            self.log.info("окно игры не в фокусе — выполнение приостановлено, клавиши отпущены")
            self.journal.event("focus", "потерян фокус окна игры — выполнение приостановлено, клавиши отпущены", detail=detail)
        elif reason == "minimized":
            self.journal.event("focus", "окно игры не найдено или свёрнуто — выполнение приостановлено, клавиши отпущены", detail=detail)
        elif reason == "chat_input":
            self.journal.event("focus", "ввод в чате игры — движение приостановлено, клавиши отпущены", detail=detail)
        self._notify()

    def _resume(self) -> None:
        reason = self._suspended
        if reason is None:
            return
        self._suspended = None
        now = time.monotonic()
        self._ctx.now = now
        for slot in self.slots:
            if not slot.enabled or slot.task is None:
                continue
            try:
                slot.task.on_resume(now, reason)
            except Exception:
                self.log.exception("ошибка on_resume в задаче %s", slot.name)
        labels = {
            "manual_pause": "пауза", "auto_pause": "автопауза", "focus": "возврат фокуса окна игры",
            "minimized": "окно игры восстановлено", "chat_input": "ввод в чате завершён",
        }
        self.log.info("выполнение продолжено (после: %s)", labels.get(reason, reason))
        self.journal.event("resume", f"возобновление после: {labels.get(reason, reason)}")
        self._notify()

    def _memory_tasks_enabled(self) -> bool:
        """Есть ли включённые задачи, читающие память игры (работают без экрана и фокуса)."""
        return any(
            slot.enabled and slot.task is not None and getattr(slot.task, "memory_only", False)
            for slot in self.slots
        )

    def _set_screen_block(self, reason: str | None) -> None:
        """Потеря фокуса/сворачивание окна: на паузу ставятся только экранные задачи.

        Задачи, читающие память игры (miner), продолжают работать — им кадр и фокус не нужны.
        """
        if reason == self._screen_blocked:
            return
        prev, self._screen_blocked = self._screen_blocked, reason
        now = time.monotonic()
        self._ctx.now = now
        for slot in self.slots:
            task = slot.task
            if task is None or getattr(task, "memory_only", False) or not slot.enabled:
                continue
            try:
                if reason is not None:
                    task.on_pause(now, reason)
                else:
                    task.on_resume(now, prev or "focus")
            except Exception:
                self.log.exception("ошибка %s в задаче %s", "on_pause" if reason else "on_resume", slot.name)
        if reason is not None and prev is None:
            txt = (
                "потерян фокус окна игры — экранные задачи приостановлены (задачи по памяти работают)"
                if reason == "focus" else
                "окно игры не найдено или свёрнуто — экранные задачи приостановлены (задачи по памяти работают)"
            )
            self.journal.event("focus", txt)
            self._notify()
        elif reason is None and prev is not None:
            self.journal.event("resume", "фокус/окно игры восстановлены — экранные задачи продолжены")
            self._notify()

    def _stop_and_report(self) -> None:
        now = time.monotonic()
        self._ctx.now = now
        for slot in self.slots:
            task = slot.task
            if task is None:
                continue
            try:
                task.deactivate(now)
            except Exception:
                pass
        self.input.release_all()
        self._suspended = None
        self._screen_blocked = None
        if self.session.started_wall is None or self.last_report is not None:
            return  # отчёт уже сформирован — повторно не пишем (одна сессия = один отчёт)
        reason = self._stop_reason or STOP_MANUAL
        detail = self._stop_detail
        data = self.session.finish(reason, detail, now=now)
        self.last_report = data
        label = reason_label(reason, detail)
        self.log.info(
            "сессия завершена: причина — %s; длительность %.1f с, движение %.1f с, простой %.1f с, "
            "подтверждённая добыча %d (%.1f/ч)",
            label, data["duration_s"], data["moving_s"], data["idle_s"], data["confirmed_mined"], data["confirmed_per_hour"],
        )
        self.journal.set_state("сессия остановлена", reason=label)
        self.journal.event("stop", f"сессия завершена: {label}", detail=f"добыча: {data['confirmed_mined']}")
        if self.report_enabled:
            try:
                jp, cp = report_paths(self.report_dir, self.session.started_wall)
                self.session.write_json(jp)
                self.session.write_csv(cp)
                self.last_report_paths = (jp, cp)
                self.log.info("отчёт сессии сохранён: %s (CSV: %s)", jp, cp)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("не удалось сохранить отчёт сессии: %s", exc)

    # ---------- профили шахты ----------
    def _miner_task(self) -> Task | None:
        slot = self._find_slot("miner")
        return slot.task if slot is not None and slot.task is not None else None

    def profile_names(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = [(DEFAULT_PROFILE_NAME, "Текущий конфиг (по умолчанию)")]
        for prof in list_profiles(self.profiles_dir):
            out.append((prof["name"], prof.get("description") or prof["name"]))
        return out

    def apply_mine_profile(self, name: str) -> tuple[bool, str]:
        if self.running:
            return False, "остановите сессию перед сменой профиля"
        try:
            prof = load_named_profile(self.cfg, name or DEFAULT_PROFILE_NAME)
        except ConfigError as exc:
            return False, str(exc)
        if prof["name"] != DEFAULT_PROFILE_NAME:
            task = self._miner_task()
            if task is None or not hasattr(task, "apply_profile"):
                return False, "задача miner недоступна — профиль не применён"
            try:
                task.apply_profile(prof)
            except ConfigError as exc:
                return False, str(exc)
        else:
            task = self._miner_task()
            if task is not None and hasattr(task, "apply_profile"):
                try:
                    task.apply_profile(prof)
                except ConfigError as exc:
                    return False, str(exc)
        self.active_profile_name = prof["name"]
        self.profile_display = "Текущий конфиг (по умолчанию)" if prof["name"] == DEFAULT_PROFILE_NAME else prof["name"]
        self.log.info("профиль шахты: %s", self.profile_display)
        self.journal.event("profile", f"применён профиль шахты: {self.profile_display}")
        self._notify()
        return True, f"профиль шахты: {self.profile_display}"

    def status_lines(self) -> list[str]:
        if self._running:
            state = "пауза" if self.paused else "работает"
        else:
            state = "остановлен"
        lines = [f"бот: {state}"]
        if not self._running and self._stop_reason:
            lines.append(f"причина остановки: {self.last_stop_text}")
        if self.session.started_wall is not None:
            lines.append(
                f"сессия: добыча {self.session.confirmed_mined}, движение {self.session.moving_s:.1f} с, простой {self.session.idle_s:.1f} с"
            )
        if self._suspended:
            lines.append(f"приостановлено: {self._suspended}")
        lines.append(f"профиль шахты: {self.profile_display}")
        for slot in self.slots:
            if slot.task is None:
                lines.append(f"{slot.name}: недоступна ({slot.error})")
            else:
                lines.append(f"{slot.name}: {'вкл' if slot.enabled else 'выкл'}")
        if self.command_bindings:
            lines.append("команды: " + ", ".join(sorted(self.command_bindings)))
        return lines

    def handle_command(self, command: str, action: str) -> None:
        op, _, arg = action.strip().partition(":")
        op = op.strip().lower()
        arg = arg.strip()
        if op == "toggle":
            slot = self._find_slot(arg)
            if slot is None:
                self.log.warning("команда %s: задача %r не найдена", command, arg)
                return
            ok, message = self.set_task_enabled(arg, not slot.enabled)
            if not ok:
                self.log.warning("команда %s: %s", command, message)
        elif op in ("on", "off"):
            ok, message = self.set_task_enabled(arg, op == "on")
            if not ok:
                self.log.warning("команда %s: %s", command, message)
        elif op == "pause":
            self.toggle_pause()
        elif op == "resume":
            self.set_paused(False)
        elif op == "stop":
            self.log.info("команда %s: остановка бота", command)
            self.request_stop(STOP_COMMAND, f"команда {command}")
        elif op == "status":
            for line in self.status_lines():
                self.log.info("%s", line)
        else:
            self.log.warning("команда %s: неизвестное действие %r", command, action)

    # ---------- служебное ----------
    def _edge(self, name: str, vk: int) -> bool:
        down = _vk_down(vk)
        was = self._prev[name]
        self._prev[name] = down
        return down and not was

    def _warn_throttled(self, key: str, message: str) -> None:
        now = time.monotonic()
        if now - self._warn_times.get(key, -1e9) >= 5.0:
            self._warn_times[key] = now
            self.log.warning(message)

    def _log_task_error(self, name: str, exc: Exception) -> None:
        now = time.monotonic()
        if now - self._error_times.get(name, -1e9) >= 10.0:
            self._error_times[name] = now
            self.log.exception(
                "ошибка в задаче «%s» (повторные сообщения — не чаще раза в 10 с): %s", name, exc
            )

    def run(self) -> None:
        if self._running:
            self.log.warning("движок уже запущен")
            return
        self._running = True
        self._stop_event.clear()
        self._stop_reason = ""
        self._stop_detail = ""
        self._suspended = None
        self._screen_blocked = None
        self.last_report = None
        self.last_report_paths = None
        self.manual_paused = False
        ctx = self._ctx
        ctx.resume_at = 0.0
        ctx.now = time.monotonic()
        self.session.start(ctx.now)
        self.journal.set_state("работает", reason="сессия запущена")

        for slot in self.slots:
            if slot.enabled and slot.task is not None:
                try:
                    slot.task.activate(ctx.now)
                except Exception:
                    self.log.exception("ошибка активации задачи %s", slot.name)

        if self.command_bindings:
            try:
                self._cmd_listener = IngameCommandListener(
                    self.command_bindings,
                    is_game_active=self._game_in_focus,
                    on_command=self.handle_command,
                    logger=self.log.getChild("commands"),
                    # В dry-run чат не чистим: Enter не подавляется, сервер увидит строку как обычно.
                    clear_input=None if self.dry_run else self._clear_chat_input,
                    suppress_enter=not self.dry_run,
                )
                self._cmd_listener.start()
            except Exception as exc:
                self._cmd_listener = None
                self.log.warning("не удалось запустить прослушивание команд из игры: %s", exc)

        if self.focus_window and not self.dry_run and not self.capture.focus():
            self.log.warning("не удалось перевести окно игры в фокус")

        period = 1.0 / self.fps
        next_frame = 0.0
        self.log.info(
            "бот запущен: задач %d, fps %.0f, режим %s; %s — пауза/продолжить, %s — выход",
            len(self.enabled_tasks()),
            self.fps,
            "DRY-RUN (ввод в игру не отправляется)" if self.dry_run else "боевой",
            _vk_name(self.vk_toggle),
            _vk_name(self.vk_stop),
        )
        if self.command_bindings:
            self.log.info(
                "команды в чате игры: %s",
                "; ".join(f"{cmd} → {action}" for cmd, action in self.command_bindings.items()),
            )
        self._notify()
        try:
            while not self._stop_event.is_set():
                ctx.now = time.monotonic()
                if self._edge("toggle", self.vk_toggle):
                    self.toggle_pause()
                    next_frame = 0.0
                if self._edge("stop", self.vk_stop):
                    self.log.info("остановка по горячей клавише %s", _vk_name(self.vk_stop))
                    self.request_stop(STOP_HOTKEY, f"клавиша {_vk_name(self.vk_stop)}")
                    break
                if self.admin_monitor is not None:
                    signal = self.admin_monitor.poll()
                    if signal is not None:
                        self.notify_admin_signal(signal[0], signal[1])
                        if self._stop_event.is_set():
                            break
                self._check_limits(ctx.now)
                if self._stop_event.is_set():
                    break
                if self.manual_paused or ctx.tasks_paused():
                    self._suspend("manual_pause" if self.manual_paused else "auto_pause")
                    self.session.tick(ctx.now, moving=False)
                    time.sleep(0.02 if self.manual_paused else 0.05)
                    continue
                if ctx.now < next_frame:
                    time.sleep(min(0.01, next_frame - ctx.now))
                    continue

                got = self.capture.grab()
                frame = None
                origin = (0, 0)
                width = height = 0
                if got is not None:
                    frame, (left, top, width, height) = got
                    origin = (left, top)
                foreground = self._game_in_focus()
                if self.only_foreground and not foreground:
                    self._suspend("minimized" if frame is None else "focus")
                    self.input.release_all()
                    self.session.tick(ctx.now, moving=False)
                    time.sleep(0.05)
                    continue
                screen_ok = frame is not None and (foreground or not self.only_foreground)

                if self.chat_input_active:
                    self._suspend("chat_input")
                    continue

                # Потеря фокуса/сворачивание: экранные задачи на паузе, задачи по памяти игры (miner) работают.
                screen_reason = None
                if not screen_ok:
                    screen_reason = "minimized" if frame is None else "focus"
                    self._warn_throttled(
                        "minimized" if frame is None else "focus",
                        "окно игры не найдено или свёрнуто — экранные задачи ждут (задачи по памяти работают)"
                        if frame is None else
                        "окно игры не в фокусе — экранные задачи ждут (задачи по памяти работают)",
                    )
                self._set_screen_block(screen_reason)
                if frame is None and not self._memory_tasks_enabled():
                    time.sleep(0.3)
                    continue

                next_frame = ctx.now + period
                self._resume()
                ctx.now = time.monotonic()
                ctx.origin = origin
                ctx.size = (width, height)
                ctx.is_foreground = foreground
                ctx.chat_input_active = self.chat_input_active
                for slot in list(self.slots):
                    if self._stop_event.is_set() or self.paused:
                        break
                    if not slot.enabled or slot.task is None:
                        continue
                    if self._screen_blocked and not getattr(slot.task, "memory_only", False):
                        continue  # экранная задача на паузе: нет фокуса/кадра
                    try:
                        slot.task.update(ctx, frame)
                    except Exception as exc:
                        self._log_task_error(slot.name, exc)
        except KeyboardInterrupt:
            self.log.info("остановлено с клавиатуры (Ctrl+C)")
            self.request_stop(STOP_CTRL_C, "Ctrl+C")
        finally:
            self._stop_and_report()
            self.close()
            self._running = False
            self.log.info("бот остановлен")
            self._notify()

    def close(self) -> None:
        listener, self._cmd_listener = self._cmd_listener, None
        if listener is not None:
            listener.stop()
        now = time.monotonic()
        for slot in self.slots:
            task = slot.task
            if task is None:
                continue
            try:
                task.deactivate(now)
            except Exception:
                pass
            try:
                task.close()
            except Exception:
                pass
        try:
            self.input.release_all()
        except Exception:
            pass
        self.capture.close()
