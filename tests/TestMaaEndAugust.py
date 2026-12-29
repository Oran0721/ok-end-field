"""Offline MapTracker regression tests. Frames are composites of bundled PNGs."""

import math
import unittest
from types import SimpleNamespace

import numpy as np

from src.nav.maaend_aug import navigate
from src.nav.maaend_aug.infer import Hit, InferState, Tracker, rotation
from src.nav.maaend_aug.maps import ASSETS, PIXELS_PER_METER, catalog, levels, read_image
from src.nav.maaend_aug.move import Desktop, Steering, Turn, delta, follow, impulse
from src.nav.maaend_aug.navmesh import load_mesh, parse_mesh

NAME = "map02_lv002"


def frame(name=NAME, x=424, y=840, quarter_turns=0):
    big = read_image(ASSETS / "map" / f"{name}.png")
    pointer = read_image(ASSETS / "Pointer.png")
    mask = np.any(pointer != [0, 255, 0], axis=2)
    image = np.zeros((720, 1280, 3), np.uint8)
    image[71:152, 68:149] = big[y - 40 : y + 41, x - 40 : x + 41]
    small = image[99:124, 96:121]
    small[3:21, 6:19][mask] = pointer[mask]
    small[:] = np.rot90(small, -quarter_turns).copy()
    return image


def world(x, y):
    return (x - 1267.5) / PIXELS_PER_METER, (292.5 - y) / PIXELS_PER_METER


def request(**overrides):
    options = {
        "goal": world(323.085, 871.413),
        "map_id": NAME,
        "goal_y": None,
        "goal_tier": None,
        "stop_distance": None,
        "timeout": 30.0,
        "plan_only": True,
        "waypoints": (),
    }
    return SimpleNamespace(**(options | overrides))


def hit(x, y, heading=0):
    return Hit(NAME, (x, y), heading, 0.91, 0.88, "FullSearchHit")


class FakeRuntime:
    def __init__(self, image=None, timeout=30):
        self.image = image
        self.timeout = timeout
        self.time = 0.0
        self.events = []
        self.logs = []
        self.held = set()

    def frame(self):
        return self.image

    def stopped(self):
        return self.time >= self.timeout

    def now(self):
        return self.time

    def log(self, text):
        self.logs.append(text)

    warn = log

    def sleep(self, delay):
        self.time += delay

    def press(self, key, duration):
        self.events.append(("press", key))
        self.time += duration

    def key_down(self, key):
        self.held.add(key)
        self.events.append(("down", key))

    def key_up(self, key):
        self.held.remove(key)
        self.events.append(("up", key))

    def move(self, dx, dy):
        self.events.append(("mouse", dx, dy))


class TestAugustLocator(unittest.TestCase):
    def test_upstream_entity_coordinate_pairs(self):
        # raw_location XZ and map_location pairs from ZmdMap/maaend_entities.json.
        for name, xz, xy in [
            ("map01_lv001", (-313.116, -146.283), (443.99367, 306.4265)),
            (NAME, (-969.081, -219.276), (529.33283, 459.52664)),
            ("map02_lv008", (55.139, 1238.362), (724.50041, 421.71645)),
        ]:
            level = next(item for item in levels(name[:5]) if item.name == name)
            self.assertLess(math.dist(level.pixels(xz), xy), 1e-5)
        self.assertEqual(len(levels("map01")) + len(levels("map02")), 14)
        self.assertEqual(len(catalog()), 69)

    def test_real_map_composite_full_then_fast(self):
        tracker = Tracker([NAME])
        for t, x, mode in [(0.0, 424, "FullSearchHit"), (0.1, 426, "FastSearchHit"), (2.1, 426, "FullSearchHit")]:
            match = tracker.infer(frame(x=x), t)
            self.assertEqual(match.name, NAME)
            self.assertEqual(match.mode, mode)
            self.assertLess(math.dist(match.point, (x, 840)), 1.0)
            self.assertGreater(match.loc_conf, 0.8)
            self.assertEqual(match.rot, 0)
        self.assertIsNone(tracker.infer(np.zeros((720, 1280, 3), np.uint8), 3.0))

    def test_masked_pointer_clockwise(self):
        for turn in range(4):
            angle, confidence = rotation(frame(quarter_turns=turn)[99:124, 96:121])
            self.assertLessEqual(abs(delta(angle, turn * 90)), 3)
            self.assertGreater(confidence, 0.7)

    def test_pending_takeover_by_count_or_time(self):
        state = InferState()
        self.assertTrue(state.accept(hit(10, 10), 0))
        self.assertFalse(state.accept(hit(30, 10), 0.1))
        self.assertFalse(state.stable(0.15))
        self.assertFalse(state.accept(hit(31, 10), 0.2))
        self.assertTrue(state.accept(hit(32, 10), 0.3))
        self.assertTrue(state.stable(0.4))
        self.assertFalse(state.accept(hit(100, 10), 0.5))
        self.assertTrue(state.accept(hit(101, 10), 1.5))
        self.assertTrue(state.accept(hit(200, 10), 3.5))


class TestAugustMesh(unittest.TestCase):
    def test_all_shipped_meshes_and_known_route(self):
        for i, count in [(2, 1170), (4, 405), (5, 442), (6, 447), (7, 332)]:
            self.assertEqual(len(load_mesh(f"map02_lv{i:03d}").points), count)
        mesh = load_mesh(NAME)
        path = mesh.path((424.5, 840), mesh.points[2])
        self.assertEqual(len(path), 21)
        self.assertEqual(path[:3], [(424.5, 840), (424.128, 840.021), (427.848, 845.153)])
        self.assertEqual(path[-1], (323.085, 871.413))
        with self.assertRaises(ValueError):
            mesh.path(path[0], path[-1], 999)

    def test_attachment_order_direction_hidden_and_cutoff(self):
        text = """[MapTrackerNavMesh.Meta]
Version=1
Encoding=UTF-8
Name=fixture
[MapTrackerNavMesh.Vertices]
V1=X0,Y0,T0,E0,F()
V2=X5,Y0,T0,E0,F()
V3=X50,Y0,T0,E0,F()
V4=X49,Y0,T0,E0,F(H)
[MapTrackerNavMesh.Edges]
E1=S1,D3,B0,C100,F()
E2=S2,D3,B0,C1,F()
E3=S3,D4,B1,C1,F()
"""
        mesh = parse_mesh(text, "fixture")
        self.assertNotIn(4, mesh.points)
        self.assertEqual(mesh.path((1, 0), (50, 0)), [(1, 0), (0, 0), (50, 0)])
        with self.assertRaises(ValueError):
            mesh.path((50, 0), (1, 0))
        with self.assertRaises(ValueError):
            mesh.path((-20, 0), (50, 0))


class TestAugustMovement(unittest.TestCase):
    def test_turn_learning_and_gait(self):
        self.assertEqual(delta(350, 10), 20)
        self.assertEqual(delta(0, 180), 180)
        control = Steering()
        self.assertEqual(control.command(90, 30), ("walk", 225))
        self.assertEqual(control.command(3, 11), ("sprint", 4))
        self.assertEqual(control.command(-15, 2), ("run", -23))
        control.turn = Turn(hit(0, 0, 355), 45, 0, 0.2)
        self.assertFalse(control.update(hit(0, 1, 25), 0.2))
        self.assertTrue(control.update(hit(0, 1, 25), 0.21))
        self.assertAlmostEqual(control.speed, 2.5 + 1.25 * (0.135 + 0.247 * 0.2), places=6)

    def test_diagonal_pulse_and_release(self):
        action = impulse(-1.0, -2.0, 0)
        scale = 1 - 0.325 / math.sqrt(5)
        self.assertAlmostEqual(action.right, -scale * math.sqrt(2) / 1.2)
        self.assertAlmostEqual(action.forward, -action.right + scale / 1.2)
        runtime = FakeRuntime()
        Desktop(runtime).pulse(action)
        self.assertEqual(runtime.events, [("press", "ctrl"), ("down", "w"), ("down", "a"), ("up", "a"), ("up", "w")])
        self.assertFalse(runtime.held)

    def test_follow_fine_approach(self):
        runtime = FakeRuntime()
        results = iter([hit(0, 0), hit(19, 0, 90), hit(19, 0, 90), hit(20, 0, 90)])
        self.assertTrue(follow(runtime, lambda: next(results), [(20, 0)]))
        self.assertIn(("mouse", 225, 0), runtime.events)
        self.assertEqual(runtime.events.count(("down", "w")), 2)
        self.assertFalse(runtime.held)

    def test_stop_on_tracking_loss_and_cancel(self):
        runtime = FakeRuntime(timeout=0.3)
        self.assertFalse(follow(runtime, lambda: hit(0, 0) if runtime.time == 0 else None, [(0, -30)]))
        self.assertEqual(runtime.events, [("press", "shift"), ("down", "w"), ("up", "w")])
        self.assertFalse(runtime.held)

    def test_stuck_timeout(self):
        runtime = FakeRuntime()
        self.assertFalse(follow(runtime, lambda: hit(0, 0), [(0, -30)]))
        self.assertIn(("press", "space"), runtime.events)
        self.assertLess(runtime.time, 11)
        self.assertFalse(runtime.held)

    def test_exception_releases_held_keys(self):
        runtime = FakeRuntime()
        with self.assertRaises(StopIteration):
            follow(runtime, iter([hit(0, 0)]).__next__, [(0, -30)])
        self.assertFalse(runtime.held)


class TestAugustEntry(unittest.TestCase):
    def test_auto_map_plan_no_input(self):
        runtime = FakeRuntime(frame())
        self.assertTrue(navigate(runtime, request(map_id="")), runtime.logs)
        self.assertIn("MapTrackerGoal map02_lv002", runtime.logs[-1])
        self.assertFalse(runtime.events)

    def test_missing_mesh_requires_explicit_waypoints(self):
        runtime = FakeRuntime(frame("map01_lv001", 444, 306))
        req = request(map_id="map01_lv001", goal=(-313.116, -146.283))
        self.assertFalse(navigate(runtime, req))
        self.assertIn("途经点", runtime.logs[-1])
        req.waypoints = ((-314.0, -146.0),)
        self.assertTrue(navigate(runtime, req), runtime.logs)
        self.assertIn("MapTrackerMove", runtime.logs[-1])
        self.assertFalse(runtime.events)

    def test_manual_route_with_composite_frames(self):
        runtime = FakeRuntime()
        images = [frame(x=x, quarter_turns=1) for x in (424, 424, 430, 430, 436, 436)]
        runtime.frame = iter(images).__next__
        req = request(
            goal=world(436, 840), waypoints=(world(430, 840),), goal_tier="__main__", plan_only=False, stop_distance=1.8
        )
        self.assertTrue(navigate(runtime, req), runtime.logs)
        self.assertIn(("down", "w"), runtime.events)
        self.assertIn(("up", "w"), runtime.events)
        self.assertFalse(runtime.held)

    def test_tier_mismatch_and_strict_stop_distance(self):
        runtime = FakeRuntime(frame())
        self.assertFalse(navigate(runtime, request(goal_tier="map02_lv004_tier_330")))
        self.assertFalse(follow(runtime, lambda: hit(0, 0), [(0.3, 0)], tolerance=0.1))
        self.assertFalse(runtime.events)

    def test_environment_scene_alias_and_2d_goal(self):
        runtime = FakeRuntime(frame("map02_lv004_tier_330", 544, 254))
        req = request(
            map_id="map02_lv004", goal=(-1334.3, -1101.3), goal_y=50.0, goal_tier="scene_map02_lv004_layer_tips_2"
        )
        self.assertTrue(navigate(runtime, req), runtime.logs)
        self.assertIn("未使用高度 Y", runtime.logs[0])
        self.assertIn("map02_lv004_tier_330", runtime.logs[-1])
        self.assertFalse(runtime.events)

    def test_missing_historic_layer_fails_before_measurement(self):
        runtime = FakeRuntime()
        self.assertFalse(navigate(runtime, request(map_id="map02", goal_tier="scene_map02_lv008_layer_tips_1")))
        self.assertIn("楼层资源", runtime.logs[-1])
        self.assertFalse(runtime.events)

    def test_no_inputs_on_invalid_goal_or_blank_frame(self):
        runtime = FakeRuntime(frame())
        self.assertFalse(navigate(runtime, request(goal=(9999, 0), plan_only=False)))
        runtime.image.fill(0)
        self.assertFalse(navigate(runtime, request(plan_only=False)))
        self.assertFalse(runtime.events)
