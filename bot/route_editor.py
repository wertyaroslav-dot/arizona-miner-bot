"""Координатные маршруты шахты: загрузка, правка, проверка и сохранение копии.

Формат совпадает со штатным загрузчиком задачи miner:
  {"name": "...", "points": [[x, y, z], ...]}
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ConfigError
from .gta_mem import Vec3
from .tasks.miner import _load_patrol_route


@dataclass
class RouteIssues:
    duplicates: set[int] = field(default_factory=set)   # индексы точек-дубликатов (обе пары)
    long_edges: set[int] = field(default_factory=set)   # индекс начала длинного перехода
    steep_edges: set[int] = field(default_factory=set)  # индекс начала резкого перепада высоты
    edge_lengths: list[float] = field(default_factory=list)
    edge_dz: list[float] = field(default_factory=list)

    def has_any(self) -> bool:
        return bool(self.duplicates or self.long_edges or self.steep_edges)


def find_issues(points: list[Vec3], dup_tol: float = 1.0, max_edge: float = 12.0, max_dz: float = 4.0, *, loop: bool = False) -> RouteIssues:
    issues = RouteIssues()
    n = len(points)
    for i in range(n):
        for j in range(i + 1, n):
            if points[i].dist(points[j]) < dup_tol:
                issues.duplicates.add(i)
                issues.duplicates.add(j)
    for i in range(n if loop and n > 1 else max(0, n - 1)):
        a, b = points[i], points[(i + 1) % n]
        dist = a.dist(b)
        dz = abs(b.z - a.z)
        issues.edge_lengths.append(dist)
        issues.edge_dz.append(dz)
        if dist > max_edge:
            issues.long_edges.add(i)
        if dz > max_dz:
            issues.steep_edges.add(i)
    return issues


@dataclass
class RouteDoc:
    points: list[Vec3]
    name: str = "маршрут"
    path: Path | None = None
    dirty: bool = False
    loop: bool = True

    @classmethod
    def load(cls, path: Path) -> "RouteDoc":
        points = _load_patrol_route(Path(path))
        name = Path(path).stem
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("name"), str) and data["name"].strip():
                name = data["name"].strip()
        except (OSError, json.JSONDecodeError):
            pass
        return cls(points=points, name=name, path=Path(path))

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "points": [[round(p.x, 3), round(p.y, 3), round(p.z, 3)] for p in self.points],
        }

    def save(self, dest: Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
        # проверяем, что сохранённый файл читается штатным загрузчиком
        _load_patrol_route(dest)
        self.dirty = False
        return dest

    def save_copy(self, dest: Path) -> Path:
        return self.save(dest)

    # ---- операции редактирования ----
    def move_point(self, idx: int, x: float | None = None, y: float | None = None, z: float | None = None) -> None:
        p = self.points[idx]
        self.points[idx] = Vec3(
            p.x if x is None else float(x),
            p.y if y is None else float(y),
            p.z if z is None else float(z),
        )
        self.dirty = True

    def delete_point(self, idx: int) -> Vec3:
        if len(self.points) <= 2:
            raise ConfigError("в маршруте должно остаться минимум 2 точки")
        removed = self.points.pop(idx)
        self.dirty = True
        return removed

    def reorder(self, src_idx: int, dst_idx: int) -> None:
        if not (0 <= src_idx < len(self.points)) or not (0 <= dst_idx < len(self.points)):
            raise IndexError("индекс точки вне маршрута")
        if src_idx == dst_idx:
            return
        p = self.points.pop(src_idx)
        self.points.insert(dst_idx, p)
        self.dirty = True

    def shift(self, idx: int, delta: int) -> int:
        """Сдвинуть точку в порядке маршрута на delta (например, -1 — выше). Возвращает новый индекс."""
        dst = max(0, min(len(self.points) - 1, idx + delta))
        self.reorder(idx, dst)
        return dst

    def insert_after(self, idx: int, pos: Vec3) -> int:
        self.points.insert(idx + 1, pos)
        self.dirty = True
        return idx + 1

    def bounds(self) -> tuple[float, float, float, float, float, float]:
        xs = [p.x for p in self.points]
        ys = [p.y for p in self.points]
        zs = [p.z for p in self.points]
        if not xs:
            return 0.0, 1.0, 0.0, 1.0, 0.0, 1.0
        return min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)

    def summary(self) -> dict:
        issues = find_issues(self.points, loop=self.loop)
        total = sum(issues.edge_lengths)
        return {
            "points": len(self.points),
            "length_m": round(total, 1),
            "duplicates": sorted(issues.duplicates),
            "long_edges": sorted(issues.long_edges),
            "steep_edges": sorted(issues.steep_edges),
            "z_min": min(p.z for p in self.points),
            "z_max": max(p.z for p in self.points),
        }


def height_color(z: float, z_min: float, z_max: float) -> str:
    """Цвет точки по высоте (синий — низ, красный — верх) для карты в меню."""
    span = z_max - z_min
    t = 0.5 if span < 1e-6 else (z - z_min) / span
    t = max(0.0, min(1.0, t))
    # синий (40,80,220) -> зелёный (40,180,90) -> жёлтый (230,190,40) -> красный (220,60,50)
    stops = [(0.0, (40, 80, 220)), (0.35, (40, 180, 90)), (0.7, (230, 190, 40)), (1.0, (220, 60, 50))]
    for k in range(len(stops) - 1):
        t0, c0 = stops[k]
        t1, c1 = stops[k + 1]
        if t0 <= t <= t1:
            f = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
            r = int(round(c0[0] + (c1[0] - c0[0]) * f))
            g = int(round(c0[1] + (c1[1] - c0[1]) * f))
            b = int(round(c0[2] + (c1[2] - c0[2]) * f))
            return f"#{r:02x}{g:02x}{b:02x}"
    return "#888888"


def haversine_xy(a: Vec3, b: Vec3) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)
