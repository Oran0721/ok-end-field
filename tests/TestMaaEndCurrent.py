"""No framework process, capture, keyboard or mouse. Native checks use cached MaaEnd-AI maps."""
import math
import sys
import unittest
from types import SimpleNamespace

from src.nav.maaend_current import NavigationError, Route, navigate, resolve_tier
from src.nav.maaend_current.engine import DLL, ROOT
from src.nav.maaend_current.locator import project, world_to_pixel

TIER = 'Wuling_L4_330'
SCENE = 'scene_map02_lv004_layer_tips_2'
MAPS = next((ROOT / 'data' / d / 'resource/model/map/navmesh'
             for d in ['maaend_navigation/b7c5f435', 'combat_720p/v3.7.0', 'maaend/v3.7.0']
             if (ROOT / 'data' / d / 'resource/model/map/navmesh/map02.mesh.nav.gz').is_file()), None)


def request(**changes):
    defaults = dict(goal=(-1334.3, -1101.3), map_id='map02', goal_y=None, goal_tier=TIER,
                    stop_distance=1., timeout=40., plan_only=False)
    return SimpleNamespace(**(defaults | changes))


class Simulation:
    navmesh_dir = MAPS

    def __init__(self):
        # Wuling_L4_330, (-1359.5, -1127.5) in world XZ.
        self.x, self.y = 68.375, 205.625
        self.heading = self.time = 0.
        self.walking = self.cancelled = False
        self.events, self.messages = [], []

    def now(self):
        return self.time

    def stopped(self):
        return self.cancelled

    def pose(self, **kwargs):
        return dict(project(TIER, self.x, self.y), heading_deg=self.heading)

    def key_down(self, key):
        self.events.append(('down', key))
        self.walking = True

    def key_up(self, key):
        self.events.append(('up', key))
        self.walking = False

    def press(self, key, duration):
        self.events.append(('press', key))
        self.sleep(duration)

    def move(self, dx, dy):
        self.events.append(('yaw', dx))
        self.heading = (self.heading + dx * 360 / round(2.23006 * 1280)) % 360

    def sleep(self, seconds):
        self.time += seconds
        if self.walking:
            self.x += math.sin(math.radians(self.heading)) * 4 * seconds
            self.y -= math.cos(math.radians(self.heading)) * 4 * seconds

    def log(self, text):
        self.messages.append(text)

    warn = log


class TestCurrentContract(unittest.TestCase):
    def test_tier_and_base_coordinates(self):
        self.assertEqual(resolve_tier('map02base', TIER), TIER)
        self.assertEqual(resolve_tier('map02base', '__main__'), '')
        with self.assertRaises(NavigationError):
            resolve_tier('map01base', TIER)
        pose = Simulation().pose()
        self.assertEqual(pose['map_px'], (612.375, 2189.625))
        self.assertEqual(pose['map_px'], world_to_pixel(pose, (pose['x'], pose['z'])))

    @unittest.skipUnless((ROOT / 'assets/nav-grid-data/navigation/localization/layers/catalog.json').is_file(),
                         'optional host scene aliases not installed')
    def test_host_scene_alias(self):
        self.assertEqual(resolve_tier('map02base', SCENE), TIER)
        with self.assertRaises(NavigationError):
            resolve_tier('map01base', SCENE)

    def test_wrong_map_and_invalid_input_never_drive(self):
        for req in [request(map_id='map01'), request(goal=(math.nan, 9)), request(goal_tier='invalid'),
                    request(goal_y=math.inf), request(timeout=0)]:
            sim = Simulation()
            self.assertFalse(navigate(sim, req))
            self.assertFalse(sim.events)

    def test_global_retry_without_input(self):
        sim = Simulation()
        calls = []
        sim.pose = lambda **kwargs: calls.append(kwargs)
        self.assertFalse(navigate(sim, request(timeout=0.5)))
        self.assertIn({'global_search': True}, calls)
        self.assertFalse(sim.events)

    def test_zone_alias_arrival(self):
        for zone in ['dung01', 'base01']:
            sim = Simulation()
            pose = dict(project(zone, 30, 60), heading_deg=0.)
            sim.pose = lambda **kwargs: pose
            self.assertTrue(navigate(sim, request(map_id=zone, goal_tier=None, goal=(pose['x'], pose['z']))))
            self.assertFalse(sim.events)


@unittest.skipUnless(sys.platform == 'win32' and MAPS, 'requires Windows x64 and offline MaaEnd-AI map pack')
class TestCurrentNative(unittest.TestCase):
    def test_native_wuling_route_and_turn(self):
        self.assertTrue(DLL.is_file())
        pose = Simulation().pose()
        target = world_to_pixel(pose, request().goal)
        route = Route(MAPS, pose, target, goal_tier=TIER)
        try:
            self.assertGreaterEqual(route.count, 3)
            self.assertAlmostEqual(math.dist(route.point(route.count - 1), target), 0.)
            status, cmd = route.tick(pose, 0.)
            self.assertEqual(status, 0)
            self.assertTrue(cmd.forward)
            self.assertGreater(cmd.remaining, math.dist(pose['map_px'], target))
            self.assertEqual(cmd.yaw[0], round(min(cmd.target, 30.) * 2854 / 360))
            self.assertGreater(cmd.yaw[0], 0)
        finally:
            route.close()

    def test_desktop_uses_character_with_missing_or_lagging_camera(self):
        pose = Simulation().pose()
        target = world_to_pixel(pose, request().goal)
        for camera in [None, 190.]:
            route = Route(MAPS, pose, target, goal_tier=TIER)
            try:
                status, cmd = route.tick(dict(pose, camera_deg=camera), 0.)
                self.assertEqual(status, 0)
                self.assertEqual(cmd.yaw[0], 214)
            finally:
                route.close()

    def test_map01_native_projection(self):
        pose = dict(project('map01base', 499.8403125, 732.855234375), heading_deg=60.)
        route = Route(MAPS, pose, world_to_pixel(pose, (-300., -150.)))
        try:
            self.assertGreater(route.count, 1)
            self.assertEqual(route.point(route.count - 1), (509.0625, 735.46875))
        finally:
            route.close()

    def test_plan_only_and_unreachable(self):
        sim = Simulation()
        self.assertTrue(navigate(sim, request(plan_only=True)), sim.messages)
        self.assertFalse(navigate(sim, request(plan_only=True, goal=(10000, 10000))))
        self.assertFalse(sim.events)

    def test_closed_loop(self):
        sim = Simulation()
        self.assertTrue(navigate(sim, request()), sim.messages)
        self.assertIn(('down', 'w'), sim.events)
        self.assertEqual(sim.events[-1], ('up', 'w'))
        self.assertLessEqual(math.dist((sim.pose()['x'], sim.pose()['z']), request().goal), 1.)

    def test_cancel_and_exception_release(self):
        for raises in [True, False]:
            sim = Simulation()

            def interrupt(dx, dy):
                if raises:
                    raise RuntimeError('interrupted')
                sim.cancelled = True

            sim.move = interrupt
            if raises:
                with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                    navigate(sim, request())
            else:
                self.assertFalse(navigate(sim, request()))
            self.assertEqual(sim.events, [('down', 'w'), ('up', 'w')])

    def test_stall_jumps_then_detours(self):
        sim = Simulation()
        sim.sleep = lambda seconds: setattr(sim, 'time', sim.time + seconds)
        self.assertFalse(navigate(sim, request(timeout=10)))
        self.assertGreaterEqual(sim.events.count(('press', 'space')), 2)
        self.assertTrue(any('绕开' in message for message in sim.messages), sim.messages)
        self.assertFalse(sim.walking)

    def test_courtyard_on_its_own_approach(self):
        sim = Simulation()
        sim.x, sim.y = 80., 135.
        self.assertTrue(navigate(sim, request(plan_only=True, goal=(-1322.59, -1001.68))), sim.messages)
        self.assertFalse(sim.events)

    def test_single_deck_at_same_position_without_height_reading(self):
        sim = Simulation()
        pose = dict(sim.pose(), y=None, tier_id=None)
        sim.pose = lambda **kwargs: pose
        req = request(goal=(-1359.5, -1127.5), goal_y=281., goal_tier=None)
        self.assertTrue(navigate(sim, req), sim.messages)
        self.assertFalse(sim.events)

    def test_wrong_height_cannot_pass_on_xy_alone(self):
        sim = Simulation()
        self.assertFalse(navigate(sim, request(goal=(-1359.5, -1127.5), goal_y=700.)))
        self.assertFalse(sim.events)


if __name__ == '__main__':
    unittest.main()
