"""Инструменты калибровки: снимок окна с сеткой и интерактивное выделение области."""
from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np

from .capture import WindowCapture
from .config import resolve_path
from .errors import ConfigError
from .vision import suggest_hsv_range


def grab_for_debug(app_cfg: dict, logger: logging.Logger | None = None) -> tuple[np.ndarray, str]:
    capture = WindowCapture(
        app_cfg["window_title"],
        include_browser_windows=bool(app_cfg.get("include_browser_windows", False)),
    )
    try:
        got = capture.grab()
        if got is None:
            candidates = capture.list_candidates()
            hint = f" Похожие окна: {'; '.join(candidates)}." if candidates else " Похожих окон не найдено — запустите игру."
            raise ConfigError(
                f"окно игры не найдено (window_title: {app_cfg['window_title']!r}) или оно свёрнуто.{hint}"
            )
        frame, _rect = got
        return frame, capture.title
    finally:
        capture.close()


def add_grid(frame: np.ndarray, step: float = 0.05) -> np.ndarray:
    out = frame.copy()
    height, width = out.shape[:2]
    color = (0, 255, 255)
    count = int(round(1.0 / step))
    for i in range(1, count):
        x = int(round(i * step * width))
        y = int(round(i * step * height))
        thick = 2 if i % 2 == 0 else 1
        cv2.line(out, (x, 0), (x, height), color, thick)
        cv2.line(out, (0, y), (width, y), color, thick)
        if i % 2 == 0:
            label = f"{i * step:.1f}"
            for origin in ((x + 3, 18), (4, max(14, y - 4))):
                cv2.putText(out, label, origin, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3, cv2.LINE_AA)
                cv2.putText(out, label, origin, cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
    return out


def save_snapshot(app_cfg: dict, out_path: str | Path, grid: bool = True, logger: logging.Logger | None = None) -> Path:
    frame, title = grab_for_debug(app_cfg, logger)
    image = add_grid(frame) if grid else frame
    path = Path(out_path)
    if not path.is_absolute():
        path = Path.cwd() / path
    path.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(path), image):
        raise ConfigError(f"не удалось сохранить снимок: {path}")
    if logger:
        logger.info("снимок окна «%s» (%dx%d) сохранён: %s", title, frame.shape[1], frame.shape[0], path)
    return path


def pick_region(app_cfg: dict, template_out: str | None = None, logger: logging.Logger | None = None) -> int:
    frame, _title = grab_for_debug(app_cfg, logger)
    height, width = frame.shape[:2]
    scale = min(1.0, 1400 / width, 860 / height)
    if scale < 1.0:
        shown = cv2.resize(frame, (int(width * scale), int(height * scale)), interpolation=cv2.INTER_AREA)
    else:
        shown = frame.copy()

    window = "Калибровка: выделите область мышью, Enter — подтвердить, Esc — отмена"
    cv2.namedWindow(window, cv2.WINDOW_AUTOSIZE)
    rx, ry, rw, rh = cv2.selectROI(window, shown, showCrosshair=True, fromCenter=False)
    cv2.destroyAllWindows()
    if rw <= 0 or rh <= 0:
        print("Выделение отменено.")
        return 1

    fx = max(0, min(width - 1, int(round(rx / scale))))
    fy = max(0, min(height - 1, int(round(ry / scale))))
    fw = max(1, min(width - fx, int(round(rw / scale))))
    fh = max(1, min(height - fy, int(round(rh / scale))))
    roi = (fx / width, fy / height, fw / width, fh / height)

    print("\n--- Вставьте в config.yaml ---")
    print(f"roi: [{roi[0]:.4f}, {roi[1]:.4f}, {roi[2]:.4f}, {roi[3]:.4f}]   # {fw}x{fh} px в окне {width}x{height}")

    crop = frame[fy:fy + fh, fx:fx + fw]
    hsv_range = suggest_hsv_range(crop)
    if hsv_range is not None:
        low = ", ".join(str(v) for v in hsv_range.low)
        high = ", ".join(str(v) for v in hsv_range.high)
        print(f"color: {{hsv_low: [{low}], hsv_high: [{high}]}}")
        print("# (для minigame используйте ключи trigger_color / zone_color с тем же значением)")
        print("# Если цвет «заворачивается» через красный (H около 0/179) или область разноцветная —")
        print("# проверьте диапазон командой snap + dry-run и при необходимости сузьте/расширьте вручную.")
    else:
        print("# Не удалось подобрать HSV-диапазон: в области мало ярких насыщенных пикселей.")
        print("# Задайте color вручную или используйте область как шаблон (--template).")
    print("------------------------------\n")

    if template_out:
        path = resolve_path(app_cfg, template_out)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(path), crop):
            raise ConfigError(f"не удалось сохранить шаблон: {path}")
        print(f"Шаблон сохранён: {path}")
        print("Добавьте его в tasks.watcher.templates, например:")
        print(f"  - {{file: {template_out}, label: \"{path.stem}\", sound: true, pause_tasks: true}}")
    return 0
