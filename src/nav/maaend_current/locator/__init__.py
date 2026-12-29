"""Frame-only binding for MaaEnd MapLocator at b7c5f435daafe461907c8994e165cf280ee2b1e2."""

from __future__ import annotations

import ctypes as ct
import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
# BNAV v5 zone table, extracted from MaaEnd-AI a1a675cc. Tier -> base per BaseNavPack::ProjectToBase.
ZONES = json.loads((HERE / "projections.json").read_bytes())


@lru_cache(maxsize=256)
def _digest(path, size, mtime_ns):
    if path.suffix == ".json":
        return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_bundle(root):
    for relative, expected in json.loads((HERE / "resources.json").read_bytes()).items():
        path = root / relative
        info = path.stat()
        if _digest(path, info.st_size, info.st_mtime_ns) != expected:
            raise ValueError(f"MapNavigator 资源版本不匹配，{path}")
    return root


def bundle_root():
    # The two existing installations are content caches only. No release code is used for navigation.
    failure = None
    for directory in ("maaend_navigation/b7c5f435", "combat_720p/v3.7.0", "maaend/v3.7.0"):
        candidate = ROOT / "data" / directory
        if candidate.is_dir():
            try:
                return check_bundle(candidate)
            except (OSError, ValueError) as exc:
                failure = exc
    if failure is not None:
        raise ValueError(f"MapNavigator 资源校验失败，{failure}") from failure
    raise FileNotFoundError("缺少 MapNavigator 地图，请运行 scripts/setup_maaend_navigation.py")


def world_to_pixel(pose, goal):
    _, _, sx, tx, sy, ty, _ = ZONES[pose["zone_name"]]
    return goal[0] * sx + tx, ty - goal[1] * sy


def project(zone, x, y):
    if zone not in ZONES:
        raise ValueError(f"MapNavigator 缺少地图变换，{zone}")
    map_id, base, sx, tx, sy, ty, floor = ZONES[zone]
    if zone != base:
        x, y = x * sx + tx, y * sy + ty
    _, _, sx, tx, sy, ty, _ = ZONES[base]
    return {
        "map_id": map_id,
        "zone_name": base,
        "tier_id": zone if floor is not None else None,
        "x": (x - tx) / sx,
        "z": (ty - y) / sy,
        "y": floor,
        "map_px": (x, y),
        "pixels_per_meter": sx,
    }


class _Reading(ct.Structure):
    _fields_ = [(k, ct.c_double) for k in ("x", "y", "score", "camera", "arrow", "confidence")] + [
        ("zone", ct.c_char * 96)
    ]


class MapLocator:
    def __init__(self):
        root = bundle_root()
        models = root / "resource/model/map"
        self.navmesh_dir = models / "navmesh"
        with os.add_dll_directory(str(root / "maafw")):
            dll = ct.CDLL(str(ROOT / "assets/maaend_current/locator.dll"))
        if not hasattr(dll, "locator_abi") or dll.locator_abi() != 2 or ct.sizeof(_Reading) != 144:
            raise OSError("MapLocator 定位 DLL 接口版本不匹配")
        dll.locator_create.argtypes = [ct.c_char_p] * 3
        dll.locator_create.restype = ct.c_void_p
        dll.locator_free.argtypes = [ct.c_void_p]
        dll.locator_free.restype = None
        dll.locator_read.argtypes = [
            ct.c_void_p,
            ct.c_void_p,
            ct.c_int,
            ct.c_int,
            ct.POINTER(_Reading),
            ct.c_bool,
            ct.c_bool,
        ]
        dll.locator_read.restype = ct.c_int
        self.dll = dll
        paths = (
            root / "resource/image/MapLocator",
            models / "cls.onnx",
            models / "cameraorientation/polar_with_ref.onnx",
        )
        self.handle = dll.locator_create(*(str(path).encode("utf-8") for path in paths))
        if not self.handle:
            raise OSError("MaaEnd MapLocator 初始化失败，请检查地图与模型")

    def read(self, frame, *, precise=False, global_search=False):
        if frame.shape != (720, 1280, 3) or frame.dtype != np.uint8:
            raise ValueError("MapLocator 需要 1280×720 的 BGR 画面")
        frame = np.ascontiguousarray(frame)
        r = _Reading()
        status = self.dll.locator_read(
            self.handle,
            frame.ctypes.data,
            1280,
            720,
            ct.byref(r),
            precise,
            global_search,
        )
        if status < 0:
            raise OSError(f"MapLocator 处理画面失败 ({status})")
        heading = r.camera if precise else r.arrow
        if status or not 0 <= heading < 360 or (precise and not r.confidence >= 0.3):
            return None
        pose = project(r.zone.decode("utf-8"), r.x, r.y)
        pose.update(
            heading_deg=heading,
            camera_deg=r.camera if 0 <= r.camera < 360 else None,
            camera_confidence=r.confidence,
            arrow_deg=r.arrow,
            score=r.score,
        )
        return pose

    def close(self):
        if self.handle:
            self.dll.locator_free(self.handle)
            self.handle = None
