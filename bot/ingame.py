"""Команды, набираемые в чате игры.

На Windows клавиатура слушается низкоуровневым хуком pynput (win32_event_filter):
он вызывается синхронно для каждого нажатия, поэтому буфер строки не отстаёт от ввода.
Когда набранная строка совпадает с командой и нажат Enter, событие подавляется
(игра/сервер его не получают), а рабочий поток стирает строку Backspace'ами,
закрывает чат Esc и выполняет действие.
"""
from __future__ import annotations

import logging
import queue
import sys
import threading
from typing import Callable

_VK_TO_CHAR: dict[int, str] = {0x41 + i: chr(ord("a") + i) for i in range(26)}
_VK_TO_CHAR.update({0x30 + i: str(i) for i in range(10)})
_VK_TO_CHAR.update(
    {
        0x20: " ",
        # VK-коды не зависят от раскладки: на русской раскладке та же клавиша даёт «.», но VK тот же.
        0xBF: "/",
        0xBE: ".",
        0xBC: ",",
        0xBD: "-",
        0xBB: "=",
        0xBA: ";",
        0xDE: "'",
        0xDB: "[",
        0xDD: "]",
        0xDC: "\\",
        0xC0: "`",
    }
)
_ENTER_VK = 0x0D
_BACKSPACE_VK = 0x08
_ESC_VK = 0x1B
_T_VK = 0x54
_KEYDOWN_MESSAGES = (0x0100, 0x0104)  # WM_KEYDOWN, WM_SYSKEYDOWN
_MAX_LINE = 64


def _vk_of(key) -> int | None:
    vk = getattr(key, "vk", None)
    if vk is None:
        value = getattr(key, "value", None)
        vk = getattr(value, "vk", None)
    return vk if isinstance(vk, int) else None


def normalize_command(text: str) -> str:
    return " ".join(str(text).strip().lower().split())


class CommandBuffer:
    """Собирает набранную строку по VK-кодам клавиш и сверяет её с привязками при Enter."""

    def __init__(self, bindings: dict[str, str]) -> None:
        self.bindings = {normalize_command(cmd): action.strip() for cmd, action in bindings.items()}
        self._chars: list[str] = []

    def reset(self) -> None:
        self._chars.clear()

    def _finish_line(self) -> tuple[str, int]:
        raw = "".join(self._chars)
        count = len(raw)
        self._chars.clear()
        line = " ".join(raw.strip().lower().split())
        # SA-MP открывает чат клавишей T и вставляет букву «t» в начало строки ввода.
        if line.startswith("t/"):
            line = line[1:]
        return line, count

    def feed(self, vk: int) -> tuple[str, str, int] | None:
        """Обрабатывает нажатие клавиши.

        При Enter возвращает (команда, действие, число символов строки в чате),
        если набранная строка совпала с привязкой; иначе None. Буфер при Enter очищается.
        """
        if vk == _ENTER_VK:
            line, count = self._finish_line()
            action = self.bindings.get(line)
            return (line, action, count) if action is not None else None
        if vk in (_BACKSPACE_VK, _ESC_VK):
            if vk == _ESC_VK:
                self._chars.clear()
            elif self._chars:
                self._chars.pop()
            return None
        if vk == _T_VK:
            # Клавиша T открывает чат. Пока персонаж ходил (W/A/S/D), в буфере мог накопиться
            # мусор — сбрасываем его, если это не продолжение уже набираемой команды.
            raw = "".join(self._chars)
            if not (raw.startswith("t/") or raw.startswith("/")):
                self._chars.clear()
            if len(self._chars) < _MAX_LINE:
                self._chars.append("t")
            return None
        char = _VK_TO_CHAR.get(vk)
        if char is not None and len(self._chars) < _MAX_LINE:
            self._chars.append(char)
        return None


class IngameCommandListener:
    def __init__(
        self,
        bindings: dict[str, str],
        is_game_active: Callable[[], bool],
        on_command: Callable[[str, str], None],
        logger: logging.Logger | None = None,
        clear_input: Callable[[int], None] | None = None,
        suppress_enter: bool = True,
    ) -> None:
        self._buf = CommandBuffer(bindings)
        self._is_game_active = is_game_active
        self._on_command = on_command
        self._log = logger or logging.getLogger("bot.commands")
        self._clear_input = clear_input
        self._suppress = bool(suppress_enter)
        self._listener = None
        self._jobs: "queue.Queue" = queue.Queue()
        self._worker: threading.Thread | None = None
        self._chat_open = False

    @property
    def chat_input_active(self) -> bool:
        """Открыт ли чат игры (T открывает, Enter/Esc закрывают) — по нажатиям пользователя."""
        return self._chat_open

    # ---------- обработка ----------
    def _enqueue(self, command: str, action: str, count: int, suppressed: bool) -> None:
        note = " (Enter подавлен, чат очищается)" if suppressed else ""
        self._log.info("команда из чата: %s → %s%s", command, action, note)
        self._jobs.put((command, action, count))

    def _handle_vk(self, vk: int) -> bool:
        """Пишет клавишу в буфер; при совпадении команды ставит её в очередь.

        Возвращает True, если событие нужно подавить (тогда Enter не дойдёт до игры).
        Вызывается синхронно из хука, поэтому ничего не блокирует.
        """
        if vk == _T_VK:
            self._chat_open = True
        elif vk in (_ENTER_VK, _ESC_VK):
            self._chat_open = False
        result = self._buf.feed(vk)
        if result is None:
            return False
        command, action, count = result
        suppressed = self._suppress and self._clear_input is not None
        self._enqueue(command, action, count, suppressed)
        return suppressed

    def _worker_loop(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            command, action, count = job
            if self._clear_input is not None:
                try:
                    self._clear_input(count)
                except Exception as exc:
                    self._log.debug("не удалось очистить чат: %s", exc)
            try:
                self._on_command(command, action)
            except Exception as exc:
                self._log.exception("ошибка выполнения команды %s: %s", command, exc)

    # ---------- жизненный цикл ----------
    def start(self) -> None:
        self.stop()
        self._jobs = queue.Queue()
        self._worker = threading.Thread(target=self._worker_loop, name="bot-commands", daemon=True)
        self._worker.start()

        from pynput import keyboard

        if sys.platform == "win32":
            def win32_filter(msg, data) -> bool:
                if msg not in _KEYDOWN_MESSAGES:
                    return True
                if not self._is_game_active():
                    self._buf.reset()
                    self._chat_open = False
                    return True
                try:
                    vk = int(data.vkCode)
                except Exception:
                    return True
                if self._handle_vk(vk):
                    # suppress_event() бросает исключение, которое pynput превращает в подавление
                    # события на уровне системы — игра не получает Enter.
                    self._listener.suppress_event()
                return True

            self._listener = keyboard.Listener(win32_event_filter=win32_filter)
        else:
            def on_press(key) -> None:
                if not self._is_game_active():
                    self._buf.reset()
                    self._chat_open = False
                    return
                vk = _vk_of(key)
                if vk is not None:
                    self._handle_vk(vk)

            self._listener = keyboard.Listener(on_press=on_press)
        self._listener.start()

    def stop(self) -> None:
        listener, self._listener = self._listener, None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
        jobs = self._jobs
        jobs.put(None)
        worker, self._worker = self._worker, None
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=1.0)
