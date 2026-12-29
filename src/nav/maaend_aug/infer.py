"""MapTrackerInfer, port of default/infer*.go and pkg/minicv at f0839b23.
Copyright (c) 2026 Harry Huang. AGPL-3.0, see LICENSE and README.md.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np

from .maps import ASSETS, Point, catalog, read_image, root, scaled_map


@dataclass(frozen=True)
class Hit:
    name: str
    point: Point
    rot: int
    loc_conf: float
    rot_conf: float
    mode: str


class InferState:
    """One session's convinced/pending locations, in original level pixels."""

    def __init__(self):
        self.convinced: Hit | None = None
        self.last_hit = -math.inf
        self.pending: Hit | None = None
        self.first_hit = -math.inf
        self.count = 0

    def stable(self, now: float) -> bool:
        return self.convinced is not None and now - self.last_hit < 2 and self.count == 0

    def accept(self, hit: Hit, now: float) -> bool:
        def close(old):
            return old is not None and root(hit.name) == root(old.name) and math.dist(hit.point, old.point) < 20

        if close(self.convinced):
            self.convinced, self.last_hit = hit, now
            return True
        if close(self.pending):
            self.pending = hit
            self.count += 1
            if now - self.first_hit < 1 and self.count < 3:
                return False
        elif now - self.last_hit < 2:
            self.pending, self.first_hit, self.count = hit, now, 1
            return False
        self.convinced, self.last_hit = hit, now
        self.pending, self.count = None, 0
        return True


def _offset(a, b, c) -> float:
    if min(a, b, c) <= 0 or max(a, c) > b:
        return 0.0
    den = 2 * (math.log(a) + math.log(c) - 2 * math.log(b))
    return (math.log(a) - math.log(c)) / den if den <= -1e-12 else 0.0


def _peak(scores: np.ndarray) -> tuple[float, float, float]:
    # Go MatchTemplateInArea uses a stride of three and a ±2 refinement.
    _, _, _, (x, y) = cv2.minMaxLoc(scores[::3, ::3])
    x, y = x * 3, y * 3
    left, top = max(x - 2, 0), max(y - 2, 0)
    _, best, _, (dx, dy) = cv2.minMaxLoc(scores[top : y + 3, left : x + 3])
    x, y = left + dx, top + dy
    h, w = scores.shape
    fx = _offset(scores[y, max(0, x - 1)], best, scores[y, min(w - 1, x + 1)])
    fy = _offset(scores[max(0, y - 1), x], best, scores[min(h - 1, y + 1), x])
    return x + fx, y + fy, best


def _match(name: str, needle: np.ndarray, scale: float, center: Point | None):
    image, ox, oy = scaled_map(name, scale)
    h, w = needle.shape[:2]
    x, y = 0, 0
    if center is not None:
        cx = math.floor((center[0] - ox) * scale + 0.5) - w // 2
        cy = math.floor((center[1] - oy) * scale + 0.5) - h // 2
        r = max(1, int(20 * scale))
        x, y = max(cx - r, 0), max(cy - r, 0)
        if cx + r < 0 or cy + r < 0:
            return None
        image = image[y : cy + r + h, x : cx + r + w]
    if image.shape[0] < h or image.shape[1] < w:
        return None
    # minicv subtracts a single RGB mean. Flatten channels into columns to
    # avoid OpenCV's default three independent per-channel means.
    scores = cv2.matchTemplate(image.reshape(image.shape[0], -1), needle.reshape(h, -1), cv2.TM_CCOEFF_NORMED)
    dx, dy, score = _peak(scores[:, ::3])
    px = ox + (x + dx + w / 2) / scale
    py = oy + (y + dy + h / 2) / scale
    return score, (math.floor(px * 10 + 0.5) / 10, math.floor(py * 10 + 0.5) / 10)


@lru_cache(maxsize=5)
def _pointer_bank(step: int):
    pointer = read_image(ASSETS / "Pointer.png").astype(np.float32)
    mask = np.any(pointer != [0, 255, 0], axis=2)
    centered = np.where(mask[..., None], pointer - pointer[mask].mean(), 0)
    centered /= np.linalg.norm(centered)
    # ImageRotate uses (w/2, h/2) and integer truncation of the inverse map.
    y, x = np.indices((25, 25)) - 12.5
    angles = np.radians(np.arange(0, 360, step))[:, None, None]
    cos, sin = np.cos(angles), np.sin(angles)
    sx = (x * cos + y * sin + 12.5).astype(int)
    sy = (-x * sin + y * cos + 12.5).astype(int)
    valid = (sx >= 0) & (sx < 25) & (sy >= 0) & (sy < 25)
    index = np.where(valid, sy * 25 + sx, 625)
    return centered, np.repeat(mask[..., None], 3, axis=2).astype(np.float32), index


def rotation(patch: np.ndarray, step: int = 3) -> tuple[int, float]:
    tpl, mask, index = _pointer_bank(step)
    pixels = np.zeros((626, 3), np.float32)
    pixels[:625] = patch.reshape(625, 3)
    # Stack all rotated patches for three correlations; discard every score
    # whose window straddles the boundary between two consecutive rotations.
    stack = pixels[index].reshape(-1, 25, 3)
    h, w = 26 - tpl.shape[0], 26 - tpl.shape[1]

    def correlate(image, kernel):
        values = cv2.matchTemplate(image, kernel, cv2.TM_CCORR)
        return values[np.arange(len(index))[:, None] * 25 + np.arange(h)]

    total = correlate(stack, mask)
    variance = correlate(stack * stack, mask) - total * total / mask.sum()
    scores = correlate(stack, tpl) / np.sqrt(np.maximum(variance, 1.0))
    scores[variance < 1.0] = 0
    # Same 3-pixel coarse pass and 5x5 refinement as masked minicv.
    coarse = scores[:, ::3, ::3]
    y, x = np.divmod(coarse.reshape(len(index), -1).argmax(axis=1), coarse.shape[2])
    ys = np.clip(3 * y[:, None, None] + np.arange(-2, 3)[:, None], 0, h - 1)
    xs = np.clip(3 * x[:, None, None] + np.arange(-2, 3), 0, w - 1)
    best = scores[np.arange(len(index))[:, None, None], ys, xs].max(axis=(1, 2))
    i = int(best.argmax())
    return (-i * step) % 360, float(best[i])


class Tracker:
    def __init__(self, names, precision=0.7, threshold=0.4):
        self.names = tuple(n for n in catalog() if root(n) in names)
        self.state = InferState()
        self.precision = precision
        self.threshold = threshold

    def infer(self, frame: np.ndarray, now: float) -> Hit | None:
        if frame is None or frame.ndim != 3 or frame.shape[2] < 3:
            return None
        if frame.shape[:2] != (720, 1280):
            frame = cv2.resize(frame, (1280, 720))
        # Radius is inclusive on both ends in ImageCropSquareByRadius.
        side = int(81 * self.precision)
        mini = cv2.resize(frame[71:152, 68:149, :3], (side, side))
        if mini.std() < 1e-6:
            return None
        step = max(2, min(6, math.floor(6.5 - self.precision * 4)))
        rot, conf = rotation(frame[99:124, 96:121, :3], step)
        old = self.state.convinced if self.state.stable(now) else None
        for prior in [old, None] if old else [None]:
            best = None
            for name in self.names:
                if prior and root(name) != root(prior.name):
                    continue
                match = _match(name, mini, self.precision, prior.point if prior else None)
                if match and (best is None or match[0] > best.loc_conf):
                    mode = "FastSearchHit" if prior else "FullSearchHit"
                    best = Hit(name, match[1], rot, match[0], conf, mode)
            if best and best.loc_conf > self.threshold:
                if self.state.accept(best, now) and conf > self.threshold:
                    return best
                break
        return None
