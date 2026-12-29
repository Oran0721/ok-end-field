"""MapTracker resources and the ok-end-field world XZ → level pixel bridge.

Derived from MaaEnd f0839b23, maptracker/internal/resource.go.
Copyright (c) 2026 Harry Huang. AGPL-3.0, see LICENSE and README.md.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

ASSETS = Path(__file__).resolve().parents[3] / "assets" / "maaend_aug"
# Layout pixels from the top left. Each 128 m tile occupies 600 layout
# pixels and exactly 97.5 Tracker pixels *before* PNG dimension rounding.
ORIGINS = {"map01": (4800, 4200), "map02": (9600, 8400)}
PIXELS_PER_METER = 97.5 / 128
Point = tuple[float, float]


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def catalog() -> dict[str, tuple[int, int, int, int]]:
    boxes = _json(ASSETS / "map_bbox_data.json")
    return {path.stem: tuple(boxes[path.stem]) for path in sorted((ASSETS / "map").glob("*.png"))}


@lru_cache(maxsize=1)
def scene_tiers() -> dict[str, str]:
    return _json(ASSETS / "scene_tiers.json")


def root(name: str) -> str:
    return name.split("_tier_")[0]


def read_image(path: Path) -> np.ndarray:
    img = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"地图资源解码失败 {path.name}")
    return img


@lru_cache(maxsize=80)
def scaled_map(name: str, precision: float) -> tuple[np.ndarray, int, int]:
    x, y, right, bottom = catalog()[name]
    image = read_image(ASSETS / "map" / f"{name}.png")
    # resource.go expands the non-empty bbox by 40 px before scaling it.
    x, y = max(0, x - 40), max(0, y - 40)
    crop = image[y : bottom + 40, x : right + 40]
    h, w = crop.shape[:2]
    return cv2.resize(crop, (int(w * precision), int(h * precision))), x, y


@dataclass(frozen=True)
class Level:
    name: str
    size: Point
    origin: Point

    def pixels(self, goal: Point) -> Point:
        return self.origin[0] + goal[0] * PIXELS_PER_METER, self.origin[1] - goal[1] * PIXELS_PER_METER

    def contains(self, point: Point) -> bool:
        return all(0 <= v < bound for v, bound in zip(point, self.size, strict=True))


@lru_cache(maxsize=2)
def levels(region: str) -> tuple[Level, ...]:
    if region not in ORIGINS:
        raise ValueError(f"历史 MapTracker 暂无该世界坐标标定 {region}")
    ox, oy = ORIGINS[region]
    layout = _json(ASSETS / f"{region}_layout.json")
    scale = 97.5 / layout["tile_w"]
    result = []
    for name, rect in layout["levels"].items():
        if name in catalog():
            origin = (ox - rect["x"]) * scale, (oy - rect["y"]) * scale
            size = rect["width"] * scale, rect["height"] * scale
            result.append(Level(name, size, origin))
    return tuple(result)
