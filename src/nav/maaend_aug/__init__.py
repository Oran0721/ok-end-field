"""Historical Go MapTracker coordinate navigation, ported from MaaEnd f0839b23.
Copyright (c) 2026 Harry Huang. AGPL-3.0, see LICENSE and README.md.
"""

from __future__ import annotations

import re

from .infer import Tracker
from .maps import ORIGINS, PIXELS_PER_METER, catalog, levels, root, scene_tiers
from .move import follow
from .navmesh import load_mesh


def _goal_tier(raw):
    if raw is None or not str(raw).strip():
        return None
    text = str(raw).strip().lower()
    if text in ("__main__", "base", "ground", "地表"):
        return 0
    match = re.fullmatch(r"(?:(?:map0[12]_lv\d{3}_)?tier_?)?(\d+)", text)
    if not match:
        raise ValueError("历史导航的楼层请填写数字层号，地表为 0")
    return int(match[1])


def _plan(runtime, request):
    selected = request.map_id.strip().lower()
    region = selected.split("_")[0]
    choices = {
        level.name: level
        for r in ([region] if region else ORIGINS)
        for level in levels(r)
        if selected in ("", r, level.name)
    }
    if not choices:
        raise ValueError(f"历史导航未找到指定分区 {selected}")
    if request.goal_y is not None:
        runtime.warn("历史 MapTracker 仅使用世界 XZ 与目标层，未使用高度 Y")
    tier_text = str(request.goal_tier if request.goal_tier is not None else "").strip().lower()
    if tier_text.startswith("scene_"):
        if tier_text not in scene_tiers():
            raise ValueError(f"历史导航没有对应的楼层资源 {tier_text}")
        tier_text = scene_tiers()[tier_text]
    tier = _goal_tier(tier_text)
    tracker = Tracker(choices)
    hit = tracker.infer(runtime.frame(), runtime.now())
    if hit is None:
        raise ValueError("历史 MapTracker 未同时识别小地图位置和角色指针")
    name = root(hit.name)
    level = choices[name]
    if tier_text.startswith("map") and root(tier_text) != name:
        raise ValueError(f"目标层 {tier_text} 与当前分区 {name} 不符")
    tracker.names = tuple(n for n in tracker.names if root(n) == name)
    required_name = None if tier is None else (f"{name}_tier_{tier}" if tier else name)
    if required_name and required_name not in catalog():
        raise ValueError(f"历史导航未找到目标层 {required_name}")
    via = request.waypoints
    targets = [level.pixels(p) for p in (*via, request.goal)]
    if not all(level.contains(point) for point in targets):
        raise ValueError(f"途经点或目标超出当前分区 {name}，历史导航仅支持单分区路线")
    if via:
        route = targets
        method = "MapTrackerMove"
    else:
        route = load_mesh(name).path(hit.point, targets[-1], tier)
        method = "MapTrackerGoal"
    runtime.log(
        f"{method} {hit.name} 起点 {hit.point}，朝向 {hit.rot}°，定位 {hit.loc_conf:.3f}，"
        f"指针 {hit.rot_conf:.3f}，共 {len(route)} 点，目标像素 {tuple(round(v, 2) for v in route[-1])}"
    )
    return tracker, route, required_name


def navigate(runtime, request) -> bool:
    """Use only the supplied frames and task adapter. No shared locator state."""
    if runtime.stopped():
        return False
    try:
        tracker, route, required_name = _plan(runtime, request)
    except (OSError, ValueError) as exc:
        runtime.warn(str(exc))
        return False
    if runtime.stopped():
        return False
    if request.plan_only:
        return True

    def measure():
        return tracker.infer(runtime.frame(), runtime.now())

    tolerance = request.stop_distance
    if tolerance is not None:
        tolerance *= PIXELS_PER_METER
    return follow(runtime, measure, route, tolerance, required_name)
