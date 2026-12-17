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

# Only explicit statements about the local player. The game log also carries player chat.
_ADMIN_PREFIX = r"администратор\s+(?:(?:[\w.-]+)(?:\[\d+\])?\s+)?"
_NOTICE_END = r"(?=[\s.!]|$)"
DEFAULT_FREEZE_PATTERNS = (
    r"^вы\s+(?:были\s+)?заморожены\s+администратором" + _NOTICE_END,
    r"^" + _ADMIN_PREFIX + r"заморозил\s+вас" + _NOTICE_END,
)
DEFAULT_SPEC_PATTERNS = (
    r"^" + _ADMIN_PREFIX + r"(?:начал\s+наблюдение|наблюдает|следит)\s+за\s+вами" + _NOTICE_END,
    r"^за\s+вами\s+наблюдает\s+администратор" + _NOTICE_END,
)
_LOG_PREFIX = re.compile(r"^(?:\[?\d{2}:\d{2}:\d{2}\]?\s+)?\[CHAT\]\s*")
_SERVER_PREFIX = re.compile(r"^\[(?:сервер|администрация)\]\s*[:\-]?\s*", re.IGNORECASE)
_COLOR_TAG = re.compile(r"\{(?:[0-9a-f]{6}|[0-9a-f]{8})\}", re.IGNORECASE)
_RELEASE_NOTICE = re.compile(r"снят|размороз|окончен|заверш[её]н", re.IGNORECASE)


class AdminSignalMonitor:
    """Читает новые строки файла-источника и ищет уведомления о фризе/спеке."""

    def __init__(
        self,
        path: Path | None,
        freeze_patterns: list[str] | tuple[str, ...] | None = None,
        spec_patterns: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        self.path = Path(path) if path else None
        self._custom_freeze = bool(freeze_patterns)
        self._custom_spec = bool(spec_patterns)
        self.freeze_re = [re.compile(p, re.IGNORECASE) for p in (freeze_patterns or DEFAULT_FREEZE_PATTERNS)]
        self.spec_re = [re.compile(p, re.IGNORECASE) for p in (spec_patterns or DEFAULT_SPEC_PATTERNS)]
        self._offset = 0
        self._initialized = False
        self._carry = b""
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
        notice = _LOG_PREFIX.sub("", text.strip())
        notice = _SERVER_PREFIX.sub("", _COLOR_TAG.sub("", notice).strip()).strip()
        if "?" in notice or _RELEASE_NOTICE.search(notice):
            return None
        if any(rx.search(text if self._custom_freeze else notice) for rx in self.freeze_re):
            return "freeze"
        if any(rx.search(text if self._custom_spec else notice) for rx in self.spec_re):
            return "spec"
        return None

    def poll_bytes(self, data: bytes) -> tuple[str, str] | None:
        """Разбирает полные строки UTF-8 и CP1251 из лога."""
        raw = self._carry + data
        lines = raw.split(b"\n")
        self._carry = lines.pop()
        for line in lines:
            try:
                decoded = line.decode("utf-8")
            except UnicodeDecodeError:
                decoded = line.decode("cp1251", errors="replace")
            kind = self.classify(decoded)
            if kind:
                return kind, decoded.strip()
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
            self._carry = b""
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
