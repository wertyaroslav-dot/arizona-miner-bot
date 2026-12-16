"""Компьютерное зрение: поиск цветных пятен, полос и шаблонов на кадре."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from .errors import ConfigError


@dataclass(frozen=True)
class HsvRange:
    low: tuple[int, int, int]
    high: tuple[int, int, int]

    def mask(self, hsv: np.ndarray) -> np.ndarray:
        return cv2.inRange(hsv, np.array(self.low, np.uint8), np.array(self.high, np.uint8))

    @classmethod
    def from_cfg(cls, data: Any, where: str) -> "HsvRange":
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: ожидается словарь вида {{hsv_low: [H, S, V], hsv_high: [H, S, V]}}")
        low = _hsv_triplet(data.get("hsv_low"), f"{where}.hsv_low")
        high = _hsv_triplet(data.get("hsv_high"), f"{where}.hsv_high")
        for lo, hi, channel in zip(low, high, ("H", "S", "V")):
            if lo > hi:
                raise ConfigError(
                    f"{where}: {channel} в hsv_low больше, чем в hsv_high "
                    f"({lo} > {hi}). Для красного цвета, который «заворачивается» через 0/179, "
                    f"расширьте диапазон, например H от 0 до 12 (или от 168 до 179)."
                )
        return cls(low, high)


def _hsv_triplet(value: Any, where: str) -> tuple[int, int, int]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ConfigError(f"{where}: ожидается [H, S, V]")
    limits = (179, 255, 255)
    out = []
    for item, limit, channel in zip(value, limits, ("H", "S", "V")):
        if isinstance(item, bool) or not isinstance(item, (int, float)) or int(item) != item:
            raise ConfigError(f"{where}: {channel} должно быть целым числом, получено {item!r}")
        number = int(item)
        if not 0 <= number <= limit:
            raise ConfigError(f"{where}: {channel} должно быть в диапазоне 0..{limit}, получено {number}")
        out.append(number)
    return out[0], out[1], out[2]


def roi_pixels(shape: tuple[int, ...], roi: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
    """Переводит ROI в долях окна в пиксели кадра (x, y, w, h)."""
    height, width = shape[:2]
    x = min(int(round(roi[0] * width)), width - 1)
    y = min(int(round(roi[1] * height)), height - 1)
    w = max(1, min(int(round(roi[2] * width)), width - x))
    h = max(1, min(int(round(roi[3] * height)), height - y))
    return x, y, w, h


def crop_roi(frame: np.ndarray, roi: tuple[float, float, float, float]) -> np.ndarray:
    x, y, w, h = roi_pixels(frame.shape, roi)
    return frame[y:y + h, x:x + w]


@dataclass(frozen=True)
class Blob:
    cx: float
    cy: float
    area: int
    bbox: tuple[int, int, int, int]


def color_blob(region_bgr: np.ndarray, hsv_range: HsvRange, min_area: int = 1) -> Blob | None:
    """Самое крупное связное пятно цвета hsv_range. None, если пятна нет или оно меньше min_area."""
    if region_bgr.size == 0:
        return None
    hsv = cv2.cvtColor(region_bgr, cv2.COLOR_BGR2HSV)
    mask = hsv_range.mask(hsv)
    if cv2.countNonZero(mask) < min_area:
        return None
    count, _labels, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if count <= 1:
        return None
    areas = stats[1:, cv2.CC_STAT_AREA]
    idx = 1 + int(np.argmax(areas))
    area = int(stats[idx, cv2.CC_STAT_AREA])
    if area < min_area:
        return None
    bbox = (
        int(stats[idx, cv2.CC_STAT_LEFT]),
        int(stats[idx, cv2.CC_STAT_TOP]),
        int(stats[idx, cv2.CC_STAT_WIDTH]),
        int(stats[idx, cv2.CC_STAT_HEIGHT]),
    )
    return Blob(float(centroids[idx][0]), float(centroids[idx][1]), area, bbox)


def column_coverage(region_bgr: np.ndarray, hsv_range: HsvRange) -> float:
    """Доля столбцов области, в которых есть пиксели нужного цвета (мера заполнения полосы)."""
    if region_bgr.size == 0:
        return 0.0
    hsv = cv2.cvtColor(region_bgr, cv2.COLOR_BGR2HSV)
    mask = hsv_range.mask(hsv)
    columns = (mask > 0).any(axis=0)
    return float(columns.mean()) if columns.size else 0.0


def best_template(
    region_bgr: np.ndarray, template_bgr: np.ndarray, threshold: float
) -> tuple[float, tuple[int, int, int, int] | None]:
    """Ищет шаблон в области. Возвращает (лучшее совпадение, прямоугольник или None)."""
    if region_bgr.size == 0 or template_bgr.size == 0:
        return 0.0, None
    rh, rw = region_bgr.shape[:2]
    th, tw = template_bgr.shape[:2]
    if th > rh or tw > rw:
        return 0.0, None
    result = cv2.matchTemplate(region_bgr, template_bgr, cv2.TM_CCOEFF_NORMED)
    _min_val, max_val, _min_loc, max_loc = cv2.minMaxLoc(result)
    if max_val < threshold:
        return float(max_val), None
    return float(max_val), (int(max_loc[0]), int(max_loc[1]), int(tw), int(th))


def suggest_hsv_range(region_bgr: np.ndarray, s_floor: int = 70, v_floor: int = 50) -> HsvRange | None:
    """Подбирает HSV-диапазон по выделенной области (для калибровки)."""
    if region_bgr.size == 0:
        return None
    hsv = cv2.cvtColor(region_bgr, cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(np.float32)
    keep = (hsv[:, 1] >= s_floor) & (hsv[:, 2] >= v_floor)
    if int(keep.sum()) < 10:
        return None
    pixels = hsv[keep]
    angles = pixels[:, 0] * (2.0 * np.pi / 180.0)
    mean_angle = np.arctan2(np.sin(angles).mean(), np.cos(angles).mean()) % (2.0 * np.pi)
    diff = np.angle(np.exp(1j * (angles - mean_angle)))
    # OpenCV хранит Hue в 0..179 (полный круг = 180), поэтому радианы обратно переводим с коэффициентом 0.5
    hue_spread = float(np.degrees(np.sqrt((diff ** 2).mean()))) * 0.5
    hue_delta = max(3.0 * hue_spread, 6.0)
    mean_deg = float(np.degrees(mean_angle)) * 0.5
    h_lo = int(np.floor(mean_deg - hue_delta))
    h_hi = int(np.ceil(mean_deg + hue_delta))
    if h_lo < 0 or h_hi > 179:
        h_lo, h_hi = 0, 179
    h_lo = max(0, min(179, h_lo))
    h_hi = max(0, min(179, h_hi))
    s_lo, s_hi = np.percentile(pixels[:, 1], [2, 98])
    v_lo, v_hi = np.percentile(pixels[:, 2], [2, 98])
    low = (h_lo, max(0, int(np.floor(s_lo)) - 20), max(0, int(np.floor(v_lo)) - 20))
    high = (h_hi, min(255, int(np.ceil(s_hi)) + 20), min(255, int(np.ceil(v_hi)) + 20))
    return HsvRange(low, high)
