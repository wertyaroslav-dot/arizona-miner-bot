"""Профили шахт: именованный набор «маршрут + область поиска + параметры навигации».

Текущий config.yaml всегда доступен как профиль по умолчанию («Текущий конфиг»).
Профили хранятся в каталоге profiles/ (JSON), поддерживают импорт/экспорт.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from .config import ConfigError, resolve_path

# Параметры навигации/поиска, которые переносятся в профиль и обратно в задачу miner.
NAV_KEYS: tuple[str, ...] = (
    "search_radius", "occupied_radius", "max_dz", "arrive_dist", "route_arrive", "look_ahead",
    "scan_interval", "steer_tolerance", "steer_gain", "steer_max_step", "stuck_time", "stuck_min_move",
    "max_bounces", "ban_time", "skip_after", "run_timeout", "route_loop", "confirm_scans",
    "dig_key", "dig_key_hold", "dig_retry", "dig_timeout", "post_dig_delay", "run_key",
)

DEFAULT_PROFILE_NAME = "__default__"


def profiles_dir(cfg: dict) -> Path:
    raw = cfg.get("profiles_dir", "profiles")
    if not isinstance(raw, str) or not raw.strip():
        raw = "profiles"
    return resolve_path(cfg, raw)


def default_profile_from_config(cfg: dict) -> dict[str, Any]:
    """Профиль по умолчанию = текущие настройки tasks.miner из config.yaml."""
    tasks = cfg.get("tasks") if isinstance(cfg.get("tasks"), dict) else {}
    miner = tasks.get("miner") if isinstance(tasks.get("miner"), dict) else {}
    nav = {k: copy.deepcopy(miner[k]) for k in NAV_KEYS if k in miner}
    area = miner.get("search_area") if isinstance(miner.get("search_area"), dict) else None
    models = miner.get("ore_models")
    return {
        "name": DEFAULT_PROFILE_NAME,
        "description": "Текущий config.yaml (профиль по умолчанию)",
        "route_file": miner.get("route_file", "") if isinstance(miner.get("route_file", ""), str) else "",
        "search_area": copy.deepcopy(area) if area else None,
        "navigation": nav,
        "ore_models": list(models) if isinstance(models, (list, tuple)) else None,
    }


def _valid_name(name: str) -> str:
    name = name.strip()
    if not name or name == DEFAULT_PROFILE_NAME:
        raise ConfigError("профиль: недопустимое имя")
    if not re.fullmatch(r"[\w\-. ]{1,64}", name, flags=re.UNICODE):
        raise ConfigError("профиль: имя может содержать буквы, цифры, пробел, точку, дефис и подчёркивание (до 64 символов)")
    return name


def _profile_path(directory: Path, name: str) -> Path:
    return directory / f"{name}.json"


def normalize_profile(data: Any, where: str = "профиль") -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ConfigError(f"{where}: ожидается объект JSON")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"{where}: нужно непустое имя профиля (name)")
    nav = data.get("navigation") or {}
    if not isinstance(nav, dict):
        raise ConfigError(f"{where}.navigation: ожидается объект")
    area = data.get("search_area")
    if area is not None:
        if not isinstance(area, dict):
            raise ConfigError(f"{where}.search_area: ожидается объект или null")
        center = area.get("center")
        if center is not None:
            if (
                not isinstance(center, (list, tuple))
                or len(center) != 2
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in center)
            ):
                raise ConfigError(f"{where}.search_area.center: ожидается [x, y]")
        radius = area.get("radius")
        if radius is not None and (isinstance(radius, bool) or not isinstance(radius, (int, float)) or radius <= 0):
            raise ConfigError(f"{where}.search_area.radius: ожидается положительное число")
    route_file = data.get("route_file", "")
    if route_file is None:
        route_file = ""
    if not isinstance(route_file, str):
        raise ConfigError(f"{where}.route_file: ожидается путь строкой")
    models = data.get("ore_models")
    if models is not None and (
        not isinstance(models, (list, tuple)) or not models
        or any(isinstance(m, bool) or not isinstance(m, int) or m <= 0 for m in models)
    ):
        raise ConfigError(f"{where}.ore_models: ожидается список положительных чисел")
    return {
        "name": name.strip(),
        "description": str(data.get("description", "")),
        "route_file": route_file.strip(),
        "search_area": None if area is None else {
            "center": None if area.get("center") is None else [float(area["center"][0]), float(area["center"][1])],
            "radius": None if area.get("radius") is None else float(area["radius"]),
        },
        "navigation": dict(nav),
        "ore_models": None if models is None else [int(m) for m in models],
    }


def load_profile_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"не удалось прочитать профиль {path}: {exc}") from exc
    return normalize_profile(data, f"профиль {Path(path).name}")


def list_profiles(directory: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not directory.exists():
        return out
    for path in sorted(directory.glob("*.json")):
        try:
            prof = load_profile_file(path)
        except ConfigError:
            continue
        prof["_file"] = str(path)
        out.append(prof)
    return out


def save_profile(directory: Path, profile: dict[str, Any]) -> Path:
    prof = normalize_profile(profile)
    if prof["name"] == DEFAULT_PROFILE_NAME:
        raise ConfigError("профиль: имя «__default__» зарезервировано")
    _valid_name(prof["name"])
    directory.mkdir(parents=True, exist_ok=True)
    path = _profile_path(directory, prof["name"])
    payload = {k: v for k, v in prof.items() if not k.startswith("_")}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def delete_profile(directory: Path, name: str) -> bool:
    path = _profile_path(directory, name)
    if path.exists():
        path.unlink()
        return True
    return False


def import_profile(src: Path, directory: Path, name: str | None = None) -> dict[str, Any]:
    prof = load_profile_file(src)
    if name:
        prof["name"] = name.strip()
    save_profile(directory, prof)
    return prof


def export_profile(directory: Path, name: str, dest: Path) -> Path:
    if name == DEFAULT_PROFILE_NAME:
        raise ConfigError("профиль по умолчанию (config.yaml) экспортируется через --from-config")
    src = _profile_path(directory, name)
    if not src.exists():
        raise ConfigError(f"профиль {name!r} не найден в {directory}")
    prof = load_profile_file(src)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps({k: v for k, v in prof.items() if not k.startswith("_")}, ensure_ascii=False, indent=2), encoding="utf-8")
    return dest


def apply_profile_to_task(task: Any, profile: dict[str, Any]) -> None:
    """Применяет профиль к задаче miner (обёртка над task.apply_profile)."""
    if not hasattr(task, "apply_profile"):
        raise ConfigError("задача не поддерживает профили (нет apply_profile)")
    task.apply_profile(normalize_profile(profile))


def load_named_profile(cfg: dict, name: str) -> dict[str, Any]:
    """Профиль по имени: '' / '__default__' — профиль из config.yaml, иначе файл profiles/<name>.json."""
    if not name or name == DEFAULT_PROFILE_NAME:
        return default_profile_from_config(cfg)
    path = _profile_path(profiles_dir(cfg), name)
    if not path.exists():
        raise ConfigError(f"профиль {name!r} не найден: {path}")
    return load_profile_file(path)
