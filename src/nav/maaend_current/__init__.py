"""Single-goal MaaEnd MapNavigator, pinned to b7c5f435. See README.md."""
from __future__ import annotations

import json
import math
from functools import cache

from .engine import ROOT, NavigationError, Route, on_deck
from .locator import ZONES, world_to_pixel

__all__ = ['navigate']


@cache
def _scene_regions():
    path = ROOT / 'assets/nav-grid-data/navigation/localization/layers/catalog.json'
    try:
        rows = json.loads(path.read_bytes())['layers']
        return {row['id']: int(row['region_id']) for row in rows}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise NavigationError(f'读取目标楼层名称目录失败 {path} ({exc})') from exc


def resolve_tier(zone, tier):
    """Translate host scene names by region ID, never by floor display number."""
    if tier is None:
        return None
    if tier in ('', '__main__', zone):
        return ''
    if tier.startswith('scene_'):
        region = _scene_regions().get(tier)
        options = [name for name, row in ZONES.items() if row[1] == zone and row[-1] is not None
                   and name.endswith((f'_{region}', f'Tier{region}'))]
        if len(options) == 1:
            return options[0]
    elif tier in ZONES and ZONES[tier][1] == zone:
        return tier if ZONES[tier][-1] is not None else ''
    raise NavigationError(f'MaaEnd v2 未找到 {zone} 对应的目标楼层 {tier}')


def _valid(pose):
    if not pose or pose.get('zone_name') not in ZONES:
        return False
    xy = pose.get('map_px')
    if xy is None or len(xy) != 2:
        return False
    values = [*xy, pose.get('x'), pose.get('z'), pose.get('heading_deg'), pose.get('pixels_per_meter')]
    if pose.get('y') is not None:
        values.append(pose['y'])
    return (all(n is not None and math.isfinite(n) for n in values)
            and pose['pixels_per_meter'] > 0 and 0 <= pose['heading_deg'] < 360)


def _at_goal(pose, goal, tier, radius):
    if tier is not None and (pose.get('tier_id') or '') != tier:
        return False
    return math.dist(pose['map_px'], goal) <= radius


def navigate(runtime, request) -> bool:
    """Follow one destination. World XZ and radius are in metres at this boundary."""
    route = None
    held = False
    started = runtime.now()

    def stopped():
        return runtime.stopped() or runtime.now() - started >= request.timeout

    def release():
        nonlocal held
        if held:
            runtime.key_up('w')
            held = False

    try:
        if len(request.goal) != 2 or not all(math.isfinite(n) for n in request.goal):
            raise NavigationError('MaaEnd v2 目标世界坐标无效')
        if request.goal_y is not None and not math.isfinite(request.goal_y):
            raise NavigationError('MaaEnd v2 目标高度无效')
        if request.stop_distance is not None and not (0 <= request.stop_distance < math.inf):
            raise NavigationError('MaaEnd v2 到达半径应为非负数')
        zone = None
        lost_since = None
        replans = 0
        first_tick = 0.0
        allow_jump = True
        next_global = 0.0
        while not stopped():
            tick = runtime.now()
            if lost_since is not None and tick >= next_global:
                pose = runtime.pose(global_search=True)
                next_global = tick + 0.12
            else:
                pose = runtime.pose()
            if stopped():
                return False
            if not _valid(pose):
                release()
                if lost_since is None:
                    lost_since = tick
                    runtime.warn('MaaEnd v2 暂时丢失定位，已停止前进')
                if runtime.now() - lost_since >= (10 if zone is None else 30):
                    raise NavigationError('MaaEnd v2 等待定位超时')
                runtime.sleep(0.1)
                continue
            if request.map_id and request.map_id not in (pose['map_id'], pose['zone_name']):
                raise NavigationError(f'MaaEnd v2 当前地图 {pose["map_id"]} 与目标 {request.map_id} 不符')
            if zone is None:
                zone = pose['zone_name']
                tier = resolve_tier(zone, request.goal_tier)
                goal = world_to_pixel(pose, request.goal)
                # navi_config.h kStrictArrivalLookaheadRadius, in base pixels.
                radius = request.stop_distance * pose['pixels_per_meter'] if request.stop_distance else 2.0
            if zone != pose['zone_name']:
                raise NavigationError(f'MaaEnd v2 导航区域变化 {zone} → {pose["zone_name"]}')
            if lost_since is not None and route is not None:
                route.close()
                route = None
            lost_since = None
            # Same XY can be a different deck. Never infer success from the planned path.
            arrived = _at_goal(pose, goal, tier, radius)
            if arrived:
                release()
                if request.goal_y is not None and not on_deck(runtime.navmesh_dir, pose, request.goal_y):
                    raise NavigationError('MaaEnd v2 已到达目标平面坐标，但当前可走面与目标高度不符')
                if stopped():
                    return False
                runtime.log('MaaEnd v2 已进入目标范围')
                return True
            if route is None:
                if replans > 3:
                    raise NavigationError('MaaEnd v2 路线恢复次数已达上限')
                route = Route(runtime.navmesh_dir, pose, goal, request.goal_y, tier, allow_jump)
                first_tick = runtime.now()
                runtime.log(f'MaaEnd v2 Recast {zone} 生成 {route.count} 个航点，目标 {goal}，楼层 {tier or zone}')
                if stopped():
                    return False
                if request.plan_only:
                    return True
                # Never drive from the pre-load image after a long synchronous plan.
                if first_tick - tick >= 0.18:
                    continue
            status, command = route.tick(pose, runtime.now() - first_tick)
            if stopped():
                return False
            if status == 2:
                release()
                if not route.detour():
                    raise NavigationError('MaaEnd v2 连续跳跃脱困失败，禁区绕行无路可走')
                runtime.log('MaaEnd v2 已绕开受阻位置')
                continue
            if status == 1:
                allow_jump = False
                release()
                route.close()
                route = None
                replans += 1
                runtime.warn(f'MaaEnd v2 偏离路线或移动受阻，重新规划 {replans}/3')
                continue
            if command.reset_ms or not command.forward:
                release()
                if command.reset_ms:
                    runtime.sleep(command.reset_ms / 1000)
            if command.forward and not held and not stopped():
                held = True
                runtime.key_down('w')
            for delta in command.yaw[:command.yaw_count]:
                if stopped():
                    return False
                runtime.move(delta, 0)
            if command.wait_ms and not stopped():
                runtime.sleep(command.wait_ms / 1000)
            if command.sprint_ms and not stopped():
                runtime.press('shift', command.sprint_ms / 1000)
            if command.dash_ms and not stopped():
                runtime.sleep(command.dash_ms / 1000)
            if command.jump_ms and not stopped():
                runtime.press('space', command.jump_ms / 1000)
            remaining = 0.033 - (runtime.now() - tick)
            if remaining > 0 and not stopped():
                runtime.sleep(remaining)
        return False
    except NavigationError as exc:
        runtime.warn(str(exc))
        return False
    finally:
        try:
            release()
        finally:
            if route is not None:
                route.close()
