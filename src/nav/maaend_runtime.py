"""Task boundary for the two opt-in MaaEnd coordinate navigators."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from threading import RLock

from src.core.NavConfig import NAV_ENGINE_AUGUST, NAV_ENGINE_CURRENT


@dataclass(frozen=True, slots=True)
class NavigationRequest:
    goal: tuple[float, float]
    map_id: str
    goal_y: float | None
    goal_tier: str | None
    stop_distance: float | None
    timeout: float
    plan_only: bool
    waypoints: tuple[tuple[float, float], ...]


def _waypoints(raw):
    if not raw or not raw.strip():
        return ()
    try:
        points = json.loads(raw)
        if not isinstance(points, list) or any(
            not isinstance(point, list)
            or len(point) != 2
            or any(type(n) not in (float, int) or not math.isfinite(n) for n in point)
            for point in points
        ):
            raise ValueError
        return tuple((float(x), float(z)) for x, z in points)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("MapTracker 途经点应是世界坐标列表，例如 [[10,20],[12,25]]") from exc


class NavigationStopped(Exception):
    pass


class NavigationRuntime:
    def __init__(self, task, request):
        self.task = task
        self.request = request
        self.deadline = self.now() + request.timeout
        self._held = {}
        self._lock = RLock()
        self._cancelled = False
        self.locator = None

    def now(self):
        return self.task.active_time()

    def stopped(self):
        return self._cancelled or self.now() >= self.deadline

    def _check(self, *, input_required=False):
        if self.stopped():
            raise NavigationStopped("导航中止或超时")
        if input_required and self.request.plan_only:
            raise NavigationStopped("仅规划模式禁止移动")

    def sleep(self, seconds):
        self._check()
        self.task.sleep(min(max(0.0, seconds), max(0.0, self.deadline - self.now())))

    def frame(self):
        self._check()
        frame = self.task.next_frame()
        self._check()
        if frame is None or frame.ndim != 3 or frame.shape[2] < 3:
            raise NavigationStopped("导航未取得有效画面")
        if frame.shape[:2] != (720, 1280):
            import cv2

            frame = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
        return frame[:, :, :3]

    def pose(self, *, precise=False, global_search=False):
        return self.locator.read(self.frame(), precise=precise, global_search=global_search)

    def key_down(self, key):
        with self._lock:
            self._check(input_required=True)
            if key in self._held:
                return
            mapped = self.task._resolve_config_key(key, "common")
            backend = getattr(getattr(self.task, "executor", None), "interaction", None)
            before = getattr(backend, "key_down_rejections", 0)
            self._held[key] = mapped
            if self.task.send_key_down(mapped) is False or getattr(backend, "key_down_rejections", 0) != before:
                raise NavigationStopped(f"导航按键 {key} 未生效")

    def key_up(self, key):
        with self._lock:
            if key in self._held:
                self.task.send_key_up(self._held[key])
                del self._held[key]

    def press(self, key, duration=0.05):
        self.key_down(key)
        try:
            self.sleep(duration)
        finally:
            self.key_up(key)

    def move(self, dx, dy=0):
        self._check(input_required=True)
        if self.task.active_and_send_mouse_delta(dx=round(dx), dy=round(dy), steps=1, delay=0) is False:
            raise NavigationStopped("导航转向未获得前台焦点")

    def cancel(self):
        self._cancelled = True
        with self._lock:
            for key in list(self._held):
                try:
                    self.key_up(key)
                except Exception as exc:
                    self.warn(f"导航释放 {key} 失败，{exc}")

    def log(self, text):
        self.task.log_info(text)

    def warn(self, text):
        self.task.log_warning(text)


def run_navigation(
    task,
    engine,
    goal,
    *,
    map_id="",
    goal_y=None,
    goal_tier=None,
    stop_distance=None,
    timeout=180.0,
    plan_only=False,
    waypoints="",
):
    runtime = None
    try:
        if engine == NAV_ENGINE_AUGUST:
            from src.nav.maaend_aug import navigate
        elif engine == NAV_ENGINE_CURRENT:
            from src.nav.maaend_current import navigate
        else:
            raise ValueError(f"未知坐标导航引擎 {engine}，请重新选择")
        if not all(math.isfinite(v) for v in (*goal, goal_y, stop_distance, timeout) if v is not None):
            raise ValueError("导航坐标、距离与时限必须是有限数值")
        if stop_distance is not None and stop_distance < 0:
            raise ValueError("停止距离应大于或等于零")
        request = NavigationRequest(
            goal,
            map_id.strip(),
            goal_y,
            goal_tier,
            stop_distance,
            max(1.0, timeout),
            plan_only,
            _waypoints(waypoints) if engine == NAV_ENGINE_AUGUST else (),
        )
        runtime = NavigationRuntime(task, request)
        task._maaend_runtime = runtime
        runtime.log(f"{engine} 开始{'规划' if plan_only else '导航'}，目标 {goal}")
        if engine == NAV_ENGINE_CURRENT:
            from src.nav.maaend_current.locator import MapLocator

            runtime.locator = MapLocator()
            runtime.navmesh_dir = runtime.locator.navmesh_dir
        ok = bool(navigate(runtime, request)) and not runtime.stopped()
        (runtime.log if ok else runtime.warn)(f"{engine} {'完成' if ok else '未完成'}")
        return ok
    except (NavigationStopped, ValueError, ImportError, OSError) as exc:
        task.log_warning(f"{engine} 停止，{exc}")
        return False
    finally:
        if runtime is not None:
            task._maaend_runtime = None
            runtime.cancel()
            if runtime.locator is not None:
                runtime.locator.close()
