"""Главный цикл бота: захват кадра, горячие клавиши, команды из чата, управление задачами на лету."""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from typing import Callable

from .capture import WindowCapture
from .config import bool_value
from .errors import ConfigError
from .ingame import IngameCommandListener, normalize_command
from .input_ctl import InputController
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

        self.slots: list[TaskSlot] = build_slots(cfg, self.input, self.log.getChild("tasks"), lenient=lenient)
        self.command_bindings = self._parse_command_bindings(cfg)
        self._cmd_listener: IngameCommandListener | None = None

        self._ctx = Context(input=self.input, origin=(0, 0), size=(0, 0), is_foreground=False, now=time.monotonic())
        self.manual_paused = False
        self._running = False
        self._stop_event = threading.Event()
        self._prev = {"toggle": False, "stop": False}
        self._warn_times: dict[str, float] = {}
        self._error_times: dict[str, float] = {}
        self.on_change: Callable[[], None] | None = None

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
            slot.task.deactivate(now)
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

    def status_lines(self) -> list[str]:
        state = "пауза" if self.paused else ("работает" if self._running else "остановлен")
        lines = [f"бот: {state}"]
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
            self.request_stop()
        elif op == "status":
            for line in self.status_lines():
                self.log.info("%s", line)
        else:
            self.log.warning("команда %s: неизвестное действие %r", command, action)

    def request_stop(self) -> None:
        self._stop_event.set()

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
        self.manual_paused = False
        ctx = self._ctx
        ctx.resume_at = 0.0
        ctx.now = time.monotonic()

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
                    break
                if self.manual_paused:
                    time.sleep(0.02)
                    continue
                if ctx.tasks_paused():
                    time.sleep(0.05)
                    continue
                if ctx.now < next_frame:
                    time.sleep(min(0.01, next_frame - ctx.now))
                    continue
                next_frame = ctx.now + period

                got = self.capture.grab()
                if got is None:
                    self._warn_throttled("window", "окно игры не найдено или свёрнуто — жду")
                    time.sleep(0.3)
                    continue
                frame, (left, top, width, height) = got
                foreground = self.capture.is_foreground()
                if self.only_foreground and not foreground:
                    self._warn_throttled("focus", "окно игры не в фокусе — задачи не выполняются")
                    continue

                ctx.now = time.monotonic()
                ctx.origin = (left, top)
                ctx.size = (width, height)
                ctx.is_foreground = foreground
                ctx.chat_input_active = self.chat_input_active
                for slot in list(self.slots):
                    if not slot.enabled or slot.task is None:
                        continue
                    try:
                        slot.task.update(ctx, frame)
                    except Exception as exc:
                        self._log_task_error(slot.name, exc)
        except KeyboardInterrupt:
            self.log.info("остановлено с клавиатуры (Ctrl+C)")
        finally:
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
        self.capture.close()
