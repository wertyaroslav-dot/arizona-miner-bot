"""Звуковые уведомления (winsound) в отдельном потоке, чтобы не тормозить цикл бота."""
from __future__ import annotations

import threading

try:
    import winsound
except ImportError:  # не Windows
    winsound = None  # type: ignore[assignment]


def beep(urgent: bool = False) -> None:
    if winsound is None:
        return

    def run() -> None:
        try:
            if urgent:
                for _ in range(3):
                    winsound.Beep(1400, 150)
                    winsound.Beep(900, 100)
            else:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:
            pass

    threading.Thread(target=run, daemon=True).start()
