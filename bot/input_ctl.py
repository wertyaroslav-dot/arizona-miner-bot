"""Отправка клавиш и кликов мышью через pydirectinput (скан-коды, работает в играх)."""
from __future__ import annotations

import logging
import time

import pydirectinput

from .errors import ConfigError

_BUTTONS = {
    "left": "left",
    "right": "right",
    "middle": "middle",
    "primary": "left",
    "secondary": "right",
}
_KEY_ALIASES = {"return": "enter", "escape": "esc", "control": "ctrl", "lshift": "shift", "rshift": "shift"}


def validate_key(name: object, where: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"{where}: укажите имя клавиши строкой (например, space, enter, esc, shift, i, f1)")
    key = name.strip().lower()
    key = _KEY_ALIASES.get(key, key)
    if key not in pydirectinput.KEYBOARD_MAPPING:
        raise ConfigError(
            f"{where}: неизвестная клавиша {name!r}. Примеры: space, enter, esc, tab, shift, ctrl, "
            f"буквы a-z, цифры 1-9, f1-f12, backspace"
        )
    return key


def normalize_button(name: object, where: str) -> str:
    if not isinstance(name, str) or name.strip().lower() not in _BUTTONS:
        raise ConfigError(f"{where}: кнопка мыши должна быть left, right или middle, получено {name!r}")
    return _BUTTONS[name.strip().lower()]


class InputController:
    def __init__(
        self,
        dry_run: bool = False,
        logger: logging.Logger | None = None,
        failsafe: bool = True,
    ) -> None:
        self.dry_run = dry_run
        self.failsafe = failsafe
        self._log = logger or logging.getLogger("bot.input")
        self._held: set[str] = set()
        pydirectinput.PAUSE = 0.02
        pydirectinput.FAILSAFE = failsafe

    def _report(self, message: str) -> None:
        if self.dry_run:
            self._log.info("dry-run: %s", message)
        else:
            self._log.debug("%s", message)

    @staticmethod
    def _norm(key: str) -> str:
        return _KEY_ALIASES.get(key.lower(), key.lower())

    @property
    def held_keys(self) -> frozenset[str]:
        """Клавиши, которые бот зажал и ещё не отпустил."""
        return frozenset(self._held)

    def is_held(self, key: str) -> bool:
        return self._norm(key) in self._held

    def key_down(self, key: str) -> None:
        key = self._norm(key)
        self._report(f"зажать {key!r}")
        self._held.add(key)
        if self.dry_run:
            return
        pydirectinput.keyDown(key)

    def key_up(self, key: str) -> None:
        key = self._norm(key)
        if key not in self._held and not self.dry_run:
            # всё равно отправляем key_up: клавиша могла остаться зажатой с прошлого запуска/сбоя
            pass
        self._held.discard(key)
        self._report(f"отпустить {key!r}")
        if self.dry_run:
            return
        pydirectinput.keyUp(key)

    def release_all(self) -> list[str]:
        """Отпускает все клавиши, зажатые ботом, и сбрасывает флаги удержания."""
        released = sorted(self._held)
        self._held.clear()
        for key in released:
            self._report(f"отпустить {key!r} (сброс удержания)")
            if not self.dry_run:
                try:
                    pydirectinput.keyUp(key)
                except Exception:
                    self._log.exception("не удалось отпустить клавишу %r", key)
        return released

    def key(self, key: str, hold: float = 0.05) -> None:
        key = self._norm(key)
        self._report(f"клавиша {key!r}")
        if self.dry_run:
            return
        pydirectinput.keyDown(key)
        try:
            time.sleep(max(0.01, hold))
        finally:
            pydirectinput.keyUp(key)

    def mouse_rel(self, dx: float, dy: float) -> None:
        if abs(dx) < 0.5 and abs(dy) < 0.5:
            return
        self._log.debug("мышь относительно (%.1f, %.1f)", dx, dy)
        if self.dry_run:
            return
        pydirectinput.moveRel(int(round(dx)), int(round(dy)), relative=True)

    def click(self, x: int, y: int, button: str = "left") -> None:
        self._report(f"клик {button} в ({x}, {y})")
        if self.dry_run:
            return
        pydirectinput.click(x, y, button=_BUTTONS.get(button, "left"))

    def mouse_jitter(self, dx: int = 2, dy: int = 1) -> None:
        self._report(f"сдвиг мыши на ({dx}, {dy}) и обратно")
        if self.dry_run:
            return
        x, y = pydirectinput.position()
        pydirectinput.moveTo(x + dx, y + dy)
        time.sleep(0.03)
        pydirectinput.moveTo(x, y)
