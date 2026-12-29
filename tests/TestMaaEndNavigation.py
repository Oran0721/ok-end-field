"""The existing task and its coordinate callers must agree on engine selection."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from src.core.NavConfig import (
    DEFAULT_NAV_CONFIG,
    NAV_CONFIG_TYPE,
    NAV_ENGINE_AUGUST,
    NAV_ENGINE_CURRENT,
    NAV_ENGINE_GRID,
    NAV_ENGINE_KEY,
    NAV_MAP_ID_KEY,
    NAV_PLAN_ONLY_KEY,
    NAV_WAYPOINTS_KEY,
)
from src.nav.maaend_current.locator import project, world_to_pixel
from src.nav.maaend_runtime import run_navigation
from src.tasks.navigation.MinimapNavigateToPoint import MinimapNavigateToPoint
from src.tasks.navigation.mixin.grid_navigation_mixin import GridNavigationMixin
from src.tasks.onetime.EnvironmentMonitoringRoute import NavigatedObservationRoute


class Task(GridNavigationMixin):
    def __init__(self, engine=None):
        self.settings = {} if engine is None else {NAV_ENGINE_KEY: engine}
        self.config = {"目标X": 25, "目标Z": 50, "目标楼层(可选)": ""}
        self.clock = 0
        self.events = []
        self.log_info = Mock()
        self.log_warning = Mock()
        self.ensure_runtime_position_service = Mock(return_value=None)
        self.in_world = Mock(return_value=True)
        self._run_plan_only = Mock(return_value=True)
        self.next_frame = Mock(return_value=np.zeros((720, 1280, 3), np.uint8))

    def _grid_nav_config(self):
        return self.settings

    def active_time(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += seconds

    def _resolve_config_key(self, key, category):
        return f"{category}:{key}"

    def send_key_down(self, key):
        self.events.append(("down", key))

    def send_key_up(self, key):
        self.events.append(("up", key))

    def active_and_send_mouse_delta(self, **kwargs):
        self.events.append(("move", kwargs["dx"]))


class TestMaaEndNavigation(unittest.TestCase):
    def test_choices_keep_default_without_any_new_config(self):
        self.assertEqual(DEFAULT_NAV_CONFIG[NAV_ENGINE_KEY], NAV_ENGINE_GRID)
        self.assertEqual(
            NAV_CONFIG_TYPE[NAV_ENGINE_KEY],
            {"type": "drop_down", "options": [NAV_ENGINE_GRID, NAV_ENGINE_AUGUST, NAV_ENGINE_CURRENT]},
        )
        for initial in (None, NAV_ENGINE_GRID):
            task = Task(initial)
            with patch("src.nav.maaend_runtime.run_navigation", side_effect=AssertionError):
                self.assertFalse(task.navigate_grid_to((0, 0)))
                task.ensure_runtime_position_service.assert_called_once_with(force_start=True)
                task.settings[NAV_PLAN_ONLY_KEY] = True
                self.assertTrue(MinimapNavigateToPoint.run.__wrapped__(task))
                task._run_plan_only.assert_called_once_with((25, 50), "")

    def test_engine_switch_and_arguments_do_not_leak(self):
        task = Task(NAV_ENGINE_AUGUST)
        task.settings[NAV_WAYPOINTS_KEY] = "[[11,22]]"
        with (
            patch("src.nav.maaend_aug.navigate", return_value=True) as old,
            patch("src.nav.maaend_current.navigate", return_value=True) as current,
            patch("src.nav.maaend_current.locator.MapLocator") as locator,
        ):
            self.assertTrue(
                task.navigate_grid_to(
                    (1, 2), map_id="map01", goal_y=4, goal_tier="__main__", stop_distance=6, timeout=20
                )
            )
            request = old.call_args.args[1]
            self.assertEqual(
                (
                    request.goal,
                    request.map_id,
                    request.goal_y,
                    request.goal_tier,
                    request.stop_distance,
                    request.timeout,
                ),
                ((1, 2), "map01", 4, "__main__", 6, 20),
            )
            self.assertFalse(request.waypoints)
            locator.assert_not_called()
            task.settings[NAV_ENGINE_KEY] = NAV_ENGINE_CURRENT
            task.settings[NAV_PLAN_ONLY_KEY] = True
            self.assertTrue(MinimapNavigateToPoint.run.__wrapped__(task))
            self.assertTrue(current.call_args.args[1].plan_only)
            self.assertFalse(current.call_args.args[1].waypoints)
            locator.return_value.close.assert_called_once()
            task.ensure_runtime_position_service.assert_not_called()
            task.settings[NAV_ENGINE_KEY] = NAV_ENGINE_GRID
            self.assertTrue(MinimapNavigateToPoint.run.__wrapped__(task))
            task._run_plan_only.assert_called_once()
            self.assertIsNone(task._maaend_runtime)
            self.assertEqual((old.call_count, current.call_count), (1, 1))

    def test_old_debug_waypoints_are_explicit(self):
        task = Task(NAV_ENGINE_AUGUST)
        task.settings.update(
            {NAV_PLAN_ONLY_KEY: True, NAV_MAP_ID_KEY: "map02_lv002", NAV_WAYPOINTS_KEY: "[[12,3],[5,6]]"}
        )
        with patch("src.nav.maaend_aug.navigate", return_value=True) as old:
            self.assertTrue(MinimapNavigateToPoint.run.__wrapped__(task))
            req = old.call_args.args[1]
            self.assertEqual(req.waypoints, ((12, 3), (5, 6)))
            self.assertTrue(req.plan_only)
            self.assertEqual(req.map_id, "map02_lv002")
            for bad in ("null", "{}", "[[NaN,1]]", "[1,2]", "[[true,1]]", "[[1,2,3]]"):
                task.settings[NAV_WAYPOINTS_KEY] = bad
                self.assertFalse(MinimapNavigateToPoint.run.__wrapped__(task))
            old.assert_called_once()

    def test_guards_plan_only_at_input_boundary(self):
        task = Task()
        for call in (lambda rt: rt.move(7), lambda rt: rt.press("shift"), lambda rt: rt.key_down("w")):
            with patch("src.nav.maaend_aug.navigate", side_effect=lambda rt, _req, call=call: call(rt)):
                self.assertFalse(run_navigation(task, NAV_ENGINE_AUGUST, (1, 2), plan_only=True))
        self.assertFalse(task.events)

    def test_pause_and_failure_release_all_mapped_keys(self):
        task = Task(NAV_ENGINE_AUGUST)

        def drive(rt, _request):
            rt.key_down("w")
            rt.key_down("a")
            task.pause()
            self.assertTrue(rt.stopped())
            rt.move(3)

        with patch("src.nav.maaend_aug.navigate", side_effect=drive):
            self.assertFalse(task.navigate_grid_to((8, 9)))
        self.assertEqual(task.events, [(e, "common:" + k) for e in ("down", "up") for k in ("w", "a")])

        def abort(rt, _request):
            rt.key_down("w")
            raise RuntimeError("task cancelled")

        with (
            patch("src.nav.maaend_aug.navigate", side_effect=abort),
            self.assertRaisesRegex(RuntimeError, "task cancelled"),
        ):
            task.navigate_grid_to((8, 9))
        self.assertEqual(task.events[-1], ("up", "common:w"))
        self.assertIsNone(task._maaend_runtime)

    def test_timeout_no_fallback_or_stale_input(self):
        task = Task(NAV_ENGINE_AUGUST)

        def delay(rt, _req):
            rt.sleep(100)
            rt.key_down("w")

        with patch("src.nav.maaend_aug.navigate", side_effect=delay):
            self.assertFalse(task.navigate_grid_to((1, 1), timeout=2))
        self.assertEqual(task.clock, 2)
        self.assertFalse(run_navigation(task, "unknown", (1, 2)))
        with patch("src.nav.maaend_current.locator.MapLocator", side_effect=FileNotFoundError("no resources")):
            self.assertFalse(run_navigation(task, NAV_ENGINE_CURRENT, (1, 2)))
        task.ensure_runtime_position_service.assert_not_called()
        self.assertFalse(task.events)

    def test_environment_route_does_not_boot_host_pose(self):
        task = Task(NAV_ENGINE_AUGUST)
        route = NavigatedObservationRoute(task)
        route.goal = (1.0, 2.0)
        with patch("src.nav.maaend_aug.navigate", return_value=True):
            route.navigate_to_observation()
        task.ensure_runtime_position_service.assert_not_called()

    def test_projection_from_tier_to_base_then_world(self):
        pose = project("Wuling_L2_254", 12.0, 8.0)
        self.assertEqual(pose["map_px"], (940.0, 1896.0))
        self.assertEqual(pose["zone_name"], "map02base")
        self.assertEqual(world_to_pixel(pose, (pose["x"], pose["z"])), pose["map_px"])
        self.assertEqual(world_to_pixel(pose, (0.0, 0.0)), (1632.0, 1344.0))
        self.assertEqual(world_to_pixel(project("ValleyIV_Base", 0.0, 0.0), (0.0, 0.0)), (720.0, 630.0))
        with self.assertRaises(ValueError):
            project("unknown", 0.0, 0.0)

    def test_wrong_map_stops_before_motion_and_closes_locator(self):
        task = Task(NAV_ENGINE_CURRENT)
        locator = SimpleNamespace(
            read=Mock(return_value={**project("ValleyIV_Base", 300, 300), "heading_deg": 10.0}), close=Mock(), navmesh_dir=None
        )
        with patch("src.nav.maaend_current.locator.MapLocator", return_value=locator):
            self.assertFalse(task.navigate_grid_to((1, 2), map_id="map02"))
        locator.close.assert_called_once()
        self.assertFalse(task.events)
