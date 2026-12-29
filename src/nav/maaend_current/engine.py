"""ctypes host for MaaEnd's single-leg Recast planner and desktop controller."""
from __future__ import annotations

import ctypes as c
from functools import cache
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DLL = ROOT / 'assets/maaend_current/maaend_current.dll'


class NavigationError(RuntimeError):
    pass


class Command(c.Structure):
    _fields_ = [
        ('forward', c.c_int), ('reset_ms', c.c_int), ('jump_ms', c.c_int), ('sprint_ms', c.c_int),
        ('yaw_count', c.c_int), ('yaw', c.c_int * 3), ('index', c.c_int), ('replan', c.c_int),
        ('wait_ms', c.c_int), ('dash_ms', c.c_int), ('target', c.c_double), ('remaining', c.c_double), ('cross_track', c.c_double),
    ]


@cache
def _library():
    try:
        dll = c.CDLL(str(DLL))
        dll.current_abi.argtypes = []
        dll.current_abi.restype = c.c_int
        if dll.current_abi() != 4 or c.sizeof(Command) != 72:
            raise NavigationError('MaaEnd v2 导航 DLL 接口版本不匹配')
        dll.current_plan.argtypes = [c.POINTER(c.c_void_p), *([c.c_char_p] * 4), *([c.c_double] * 6), c.c_int]
        dll.current_plan.restype = c.c_int
        dll.current_tick.argtypes = [c.c_void_p, *([c.c_double] * 6), c.POINTER(Command)]
        dll.current_tick.restype = c.c_int
        dll.current_deck.argtypes = [c.c_char_p, c.c_char_p, *([c.c_double] * 4)]
        dll.current_deck.restype = c.c_int
        dll.current_detour.argtypes = [c.c_void_p]
        dll.current_detour.restype = c.c_int
        dll.current_point.argtypes = [c.c_void_p, c.c_int, c.POINTER(c.c_double)]
        dll.current_point.restype = None
        dll.current_free.argtypes = [c.c_void_p]
        dll.current_free.restype = None
    except (AttributeError, OSError) as exc:
        raise NavigationError(f'MaaEnd v2 导航 DLL 加载失败 {DLL} ({exc})') from exc
    return dll


def _height(value):
    return float(value) if value is not None else math.nan


def on_deck(directory, pose, goal_y):
    result = _library().current_deck(str(Path(directory).resolve()).encode(), pose['zone_name'].encode(),
                                     *pose['map_px'], _height(pose.get('y')), goal_y)
    if result < 0:
        raise NavigationError('MaaEnd v2 当前位置的可走面缺失或多层重叠，目标高度未核实')
    return bool(result)


class Route:
    """One native controller instance. Caller owns it until close()."""

    def __init__(self, directory, pose, target, goal_y=None, goal_tier=None, allow_jump=True):
        self.dll = _library()
        self.handle = c.c_void_p()
        zone = pose['zone_name']
        self.count = self.dll.current_plan(
            c.byref(self.handle), str(Path(directory).resolve()).encode(), zone.encode(),
            (pose.get('tier_id') or '').encode(), (goal_tier or '').encode(),
            *pose['map_px'], _height(pose.get('y')), *target, _height(goal_y), allow_jump,
        )
        if self.count <= 0:
            reason = {
                -1: f'网格加载失败 {directory}', -2: f'楼层与 {zone} 不匹配 {pose.get("tier_id")} → {goal_tier}',
                -3: 'Recast 未找到可行走路线，请检查起终点、楼层和网格版本', -4: '未生成有效航点',
                -5: '原生规划异常',
            }.get(self.count, f'错误码 {self.count}')
            raise NavigationError(f'MaaEnd v2 {reason}')

    def point(self, index):
        if not self.handle.value or not 0 <= index < self.count:
            raise IndexError(index)
        xy = (c.c_double * 2)()
        self.dll.current_point(self.handle, index, xy)
        return tuple(xy)

    def tick(self, pose, elapsed):
        if not self.handle.value:
            raise NavigationError('航线已释放')
        command = Command()
        status = self.dll.current_tick(self.handle, *pose['map_px'], _height(pose.get('y')),
                                       pose['heading_deg'], _height(pose.get('camera_deg', pose['heading_deg'])),
                                       elapsed, c.byref(command))
        if status < 0:
            raise NavigationError('MaaEnd v2 航线跟踪状态异常')
        return status, command

    def detour(self):
        if not self.handle.value:
            raise NavigationError('航线已释放')
        return bool(self.dll.current_detour(self.handle))

    def close(self):
        if self.handle.value:
            self.dll.current_free(self.handle)
            self.handle.value = None
