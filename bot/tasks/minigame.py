from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from ..config import bool_value, fraction_value, int_value, number_value, parse_roi
from ..errors import ConfigError
from ..input_ctl import validate_key
from ..vision import Blob, HsvRange, color_blob, crop_roi, roi_pixels
from .base import Context, Task, register


@dataclass
class MiniZone:
    name: str
    roi: tuple[float, float, float, float]
    trigger: HsvRange
    min_area: int
    require_frames: int
    aim: str
    zone_range: tuple[float, float] | None
    zone_color: HsvRange | None
    zone_pad: float
    press: str | None
    click: bool
    cooldown: float
    presence: int = field(default=0)
    next_at: float = field(default=0.0)

    @property
    def press_label(self) -> str:
        return "ЛКМ по маркеру" if self.click else f"клавиша {self.press!r}"

    @classmethod
    def from_cfg(cls, data: Any, where: str) -> "MiniZone":
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: ожидается словарь зоны мини-игры")
        name = data.get("name", "мини-игра")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"{where}.name: укажите непустое имя")

        click = bool_value(data.get("click", False), f"{where}.click")
        press = None
        if not click:
            press = validate_key(data.get("press", "space"), f"{where}.press")

        aim = data.get("aim", "zone_center")
        if aim not in ("zone_color", "zone_range"):
            raise ConfigError(
                f"{where}.aim: ожидается 'zone_color' (зона задана цветом на экране) "
                f"или 'zone_range' (зона — доля ширины ROI)"
            )

        zone_range: tuple[float, float] | None = None
        zone_color: HsvRange | None = None
        if aim == "zone_color":
            zone_color = HsvRange.from_cfg(data.get("zone_color"), f"{where}.zone_color")
        else:
            zone = data.get("zone")
            if not isinstance(zone, (list, tuple)) or len(zone) != 2:
                raise ConfigError(f"{where}.zone: для aim: zone_range нужна пара долей [от, до] в пределах 0..1")
            lo = fraction_value(zone[0], f"{where}.zone[0]")
            hi = fraction_value(zone[1], f"{where}.zone[1]")
            if lo >= hi:
                raise ConfigError(f"{where}.zone: левая граница должна быть меньше правой")
            zone_range = (lo, hi)

        return cls(
            name=name,
            roi=parse_roi(data.get("roi"), f"{where}.roi"),
            trigger=HsvRange.from_cfg(data.get("trigger_color"), f"{where}.trigger_color"),
            min_area=int_value(data.get("min_area", 30), f"{where}.min_area", minimum=1),
            require_frames=int_value(data.get("require_presence_frames", 1), f"{where}.require_presence_frames", minimum=1),
            aim=aim,
            zone_range=zone_range,
            zone_color=zone_color,
            zone_pad=fraction_value(data.get("zone_pad", 0.1), f"{where}.zone_pad"),
            press=press,
            click=click,
            cooldown=number_value(data.get("cooldown", 0.6), f"{where}.cooldown", minimum=0.05, maximum=60.0),
        )

    def trigger_in_zone(self, region, blob: Blob) -> bool:
        if self.aim == "zone_range":
            assert self.zone_range is not None
            fraction = blob.cx / max(1, region.shape[1])
            return self.zone_range[0] <= fraction <= self.zone_range[1]
        assert self.zone_color is not None
        zone = color_blob(region, self.zone_color, min_area=1)
        if zone is None:
            return False
        _x, _y, bw, _bh = zone.bbox
        pad = self.zone_pad * bw
        left = zone.bbox[0] + pad
        right = zone.bbox[0] + bw - pad
        if right <= left:
            left = right = zone.bbox[0] + bw / 2.0
        return left <= blob.cx <= right


@register("minigame")
class MinigameTask(Task):
    """Мини-игра (рыбалка и т.п.): жмёт клавишу/кликает, когда цветной маркер входит в зону."""

    name = "minigame"

    def __init__(self, cfg, app_cfg, input_ctl, logger) -> None:
        super().__init__(cfg, app_cfg, input_ctl, logger)
        zones = cfg.get("rois")
        if not isinstance(zones, list) or not zones:
            raise ConfigError("tasks.minigame.rois: нужен непустой список зон")
        self.zones = [MiniZone.from_cfg(item, f"tasks.minigame.rois[{i}]") for i, item in enumerate(zones)]

    def update(self, ctx: Context, frame) -> None:
        for zone in self.zones:
            if ctx.now < zone.next_at:
                continue
            region = crop_roi(frame, zone.roi)
            blob = color_blob(region, zone.trigger, zone.min_area)
            if blob is None:
                zone.presence = 0
                continue
            zone.presence += 1
            if zone.presence < zone.require_frames:
                continue
            if not zone.trigger_in_zone(region, blob):
                continue
            self.log.info("«%s»: маркер в зоне (%.0f, %.0f) — %s", zone.name, blob.cx, blob.cy, zone.press_label)
            if zone.click:
                rx, ry, _rw, _rh = roi_pixels(frame.shape, zone.roi)
                ctx.input.click(
                    ctx.origin[0] + rx + int(round(blob.cx)),
                    ctx.origin[1] + ry + int(round(blob.cy)),
                )
            else:
                ctx.input.key(zone.press or "space")
            zone.presence = 0
            zone.next_at = time.monotonic() + zone.cooldown
