"""Сигналы администратора: официальные уведомления сервера о фризе/наблюдении (спеке).

Что известно о сигналах:
- Python-шахтёр (bot/tasks/miner.py) читает только память GTA — в памяти нет признака
  «персонаж заморожен администратором» или «за вами наблюдают», поэтому собственного
  официального сигнала у него нет.
- Lua-скрипт (MoonLoader / SAMP.Lua) получает серверные сообщения чата (hook.onServerMessage)
  и гейм-тексты — это единственный доступный клиенту официальный канал таких уведомлений.
- Для Python сделан необязательный монитор файла-источника (например, лога Lua-скрипта
  ai_log.txt, куда пишутся строки чата) с настраиваемыми шаблонами. По умолчанию выключен.
- Отдельного официального события SA-MP «администратор начал наблюдение (спек)» клиенту не
  приходит; распознаётся только текст уведомления, если сервер его присылает.

Отличать от лага/застревания/потери фокуса: эти события обрабатываются отдельно
(пауза/обход/возобновление), а сигнал администратора — это полная остановка сессии.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

# Встроенные шаблоны (регистр не важен). Сервер может формулировать иначе — шаблоны настраиваются.
DEFAULT_FREEZE_PATTERNS = (
    r"заморож\w*",
    r"замороз\w*",
    r"\bфриз\w*",
    r"заблокирован\w*\s+(?:управлени|персонаж)",
)
DEFAULT_SPEC_PATTERNS = (
    r"наблюд\w*\s+за\s+вами",
    r"следит\s+за\s+вами",
    r"слежк\w*\s+за\s+вами",
    r"режим\w*\s+наблюдени\w*",
    r"взял\w*\s+вас\s+на\s+спек",
    r"спектейт",
    r"\bspectate\b",
)


class AdminSignalMonitor:
    """Читает новые строки файла-источника и ищет уведомления о фризе/спеке."""

    def __init__(
        self,
        path: Path | None,
        freeze_patterns: list[str] | tuple[str, ...] | None = None,
        spec_patterns: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        self.path = Path(path) if path else None
        self.freeze_re = [re.compile(p, re.IGNORECASE) for p in (freeze_patterns or DEFAULT_FREEZE_PATTERNS)]
        self.spec_re = [re.compile(p, re.IGNORECASE) for p in (spec_patterns or DEFAULT_SPEC_PATTERNS)]
        self._offset = 0
        self._initialized = False
        self._carry = ""
        if self.path is not None:
            self._init_offset()

    def _init_offset(self) -> None:
        assert self.path is not None
        try:
            self._offset = self.path.stat().st_size if self.path.exists() else 0
        except OSError:
            self._offset = 0
        self._initialized = True

    def classify(self, text: str) -> str | None:
        # сообщения о снятии фриза/окончании наблюдения — не повод останавливать сессию
        if re.search(r"снят|размороз|окончен|завершён|завершен", text, re.IGNORECASE):
            return None
        for rx in self.freeze_re:
            if rx.search(text):
                return "freeze"
        for rx in self.spec_re:
            if rx.search(text):
                return "spec"
        return None

    def poll_bytes(self, data: bytes) -> tuple[str, str] | None:
        """Разбирает новые байты; возвращает первую подходящую строку ('freeze'|'spec', строка)."""
        text = self._carry + data.decode("utf-8", errors="replace")
        lines = text.splitlines(keepends=True)
        self._carry = ""
        if lines and not lines[-1].endswith(("\n", "\r")):
            self._carry = lines.pop()
        for line in lines:
            kind = self.classify(line)
            if kind:
                return kind, line.strip()
        return None

    def poll(self) -> tuple[str, str] | None:
        if self.path is None:
            return None
        try:
            size = self.path.stat().st_size
        except OSError:
            return None
        if size < self._offset:
            # файл перезаписали/усекли — читаем с начала
            self._offset = 0
            self._carry = ""
        if size == self._offset:
            return None
        try:
            with self.path.open("rb") as fh:
                fh.seek(self._offset)
                data = fh.read()
                self._offset = fh.tell()
        except OSError:
            return None
        return self.poll_bytes(data)


def admin_signals_from_cfg(cfg: dict, resolve_path_fn) -> AdminSignalMonitor | None:
    """Создаёт монитор по секции admin_signals конфига (None — выключен)."""
    raw = cfg.get("admin_signals")
    if not isinstance(raw, dict) or not raw.get("enabled", False):
        return None
    src = raw.get("source_file", "")
    if not isinstance(src, str) or not src.strip():
        return None

    def _patterns(key: str):
        value = raw.get(key)
        if isinstance(value, (list, tuple)) and value:
            return [str(v) for v in value if str(v).strip()]
        return None

    return AdminSignalMonitor(resolve_path_fn(cfg, src), _patterns("freeze_patterns"), _patterns("spec_patterns"))


__all__ = [
    "AdminSignalMonitor", "admin_signals_from_cfg", "DEFAULT_FREEZE_PATTERNS", "DEFAULT_SPEC_PATTERNS", "time",
]
