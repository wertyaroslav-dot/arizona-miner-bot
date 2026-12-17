from __future__ import annotations

import math

from pathlib import Path
from typing import Any

import yaml

from .errors import ConfigError

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_config(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    if not p.is_absolute() and not p.exists():
        p = PROJECT_ROOT / p
    if not p.exists():
        raise ConfigError(f"файл конфигурации не найден: {p}")
    try:
        with p.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"не удалось разобрать YAML ({p}): {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("корень config.yaml должен быть словарём")
    data["_config_dir"] = str(p.resolve().parent)

    title = data.get("window_title")
    if not isinstance(title, str) or not title.strip():
        raise ConfigError("window_title: укажите непустую строку (регулярное выражение заголовка окна)")
    data["fps"] = number_value(data.get("fps", 10), "fps", minimum=0.5, maximum=60)
    if not isinstance(data.get("tasks", {}), dict):
        raise ConfigError("tasks: ожидается словарь задач")
    if not isinstance(data.get("hotkeys", {}), dict):
        raise ConfigError("hotkeys: ожидается словарь")
    return data


def number_value(value: Any, where: str, *, minimum: float | None = None, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{where}: ожидается число, получено {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ConfigError(f"{where}: ожидается конечное число")
    if minimum is not None and number < minimum:
        raise ConfigError(f"{where}: должно быть >= {minimum}")
    if maximum is not None and number > maximum:
        raise ConfigError(f"{where}: должно быть <= {maximum}")
    return number


def int_value(value: Any, where: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where}: ожидается целое число, получено {value!r}")
    if minimum is not None and value < minimum:
        raise ConfigError(f"{where}: должно быть >= {minimum}")
    return value


def bool_value(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: ожидается true или false, получено {value!r}")
    return value


def fraction_value(value: Any, where: str) -> float:
    return number_value(value, where, minimum=0.0, maximum=1.0)


def parse_roi(value: Any, where: str) -> tuple[float, float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ConfigError(f"{where}: ROI задаётся списком [x, y, w, h] в долях окна (0..1)")
    x, y, w, h = (fraction_value(v, f"{where}[{i}]") for i, v in enumerate(value))
    if w <= 0 or h <= 0:
        raise ConfigError(f"{where}: ширина и высота ROI должны быть > 0")
    if x + w > 1.0001 or y + h > 1.0001:
        raise ConfigError(f"{where}: ROI выходит за границы окна (нужно x+w <= 1 и y+h <= 1)")
    return x, y, w, h


def parse_interval(value: Any, where: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ConfigError(f"{where}: ожидается пара [минимум, максимум] в секундах")
    low = number_value(value[0], f"{where}[0]", minimum=0.05)
    high = number_value(value[1], f"{where}[1]", minimum=0.05)
    if low > high:
        raise ConfigError(f"{where}: минимум больше максимума")
    return low, high


def resolve_path(app_cfg: dict[str, Any], value: str) -> Path:
    p = Path(value)
    if not p.is_absolute():
        base = app_cfg.get("_config_dir")
        p = Path(base) / p if base else p
    return p
