"""Desktop movement from default/move.go and pkg/control, MaaEnd f0839b23.
Copyright (c) 2026 Harry Huang. AGPL-3.0, see LICENSE and README.md.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .infer import Hit
from .maps import Point

TURN_RATE = {"walk": 270.0, "run": 480.0, "sprint": 960.0}
WALK_SPEED = 1.2
ARRIVAL = 2.5
PULSE_OFFSET = 0.325


def delta(current: float, target: float) -> float:
    diff = math.fmod(target - current, 360.0)
    return diff - 360 if diff > 180 else diff + 360 if diff < -180 else diff


def bearing(point: Point, target: Point) -> float:
    return math.degrees(math.atan2(target[0] - point[0], point[1] - target[1])) % 360


def _ramp(angle: float) -> float:
    return min(1.0, max(0.0, (abs(angle) - 15) / 75))


@dataclass
class Turn:
    origin: Hit
    change: float
    started: float
    eta: float


class Steering:
    def __init__(self):
        self.speed = 2.5
        self.turn: Turn | None = None

    def update(self, hit: Hit, now: float) -> bool:
        old = self.turn
        if old is None:
            return True
        if now - old.started <= old.eta:
            return False
        travelled = math.dist(hit.point, old.origin.point)
        actual = delta(old.origin.rot, hit.rot)
        if travelled > WALK_SPEED * old.eta and min(abs(actual), abs(old.change)) > 3:
            ideal = self.speed * old.change / (actual + 1e-6)
            if 1 <= ideal <= 5:
                rate = 0.135 + (0.382 - 0.135) * _ramp(actual)
                self.speed += rate * (ideal - self.speed)
                self.turn = None
        return True

    def command(self, angle: float, distance: float) -> tuple[str, int]:
        if abs(angle) > 60:
            mode = "walk"
        elif abs(angle) <= 3 and distance > 10:
            mode = "sprint"
        else:
            mode = "run"
        slow = math.sqrt(self.speed)
        return mode, int(angle * (slow + (self.speed - slow) * _ramp(angle)))


@dataclass(frozen=True)
class Impulse:
    forward: float
    right: float
    final_on: float
    final_angle: float


def impulse(dx: float, dy: float, yaw: float) -> Impulse:
    """Signed seconds on W/S and D/A. Both axes share one walking speed."""
    angle = math.radians(yaw)
    scale = max(0.0, 1 - PULSE_OFFSET / max(PULSE_OFFSET, math.hypot(dx, dy)))
    f = (dx * math.sin(angle) - dy * math.cos(angle)) * scale
    r = (dx * math.cos(angle) + dy * math.sin(angle)) * scale
    shared = math.sqrt(2.0) * min(abs(f), abs(r)) / WALK_SPEED
    exclusive = abs(abs(f) - abs(r)) / WALK_SPEED
    forward = math.copysign(shared + (exclusive if abs(f) >= abs(r) else 0), f)
    right = math.copysign(shared + (exclusive if abs(f) < abs(r) else 0), r)
    if exclusive > 0:
        if abs(f) >= abs(r):
            r = 0.0
        else:
            f = 0.0
    return Impulse(forward, right, exclusive or shared, math.degrees(math.atan2(r, f)) % 360)


class Desktop:
    def __init__(self, runtime):
        self.rt = runtime
        self.held = set()
        self.mode = "stop"
        self.walk = False

    def down(self, key):
        if key not in self.held:
            self.held.add(key)
            self.rt.key_down(key)

    def up(self, key):
        if key in self.held:
            self.rt.key_up(key)
            self.held.remove(key)

    def stop(self):
        for key in tuple(self.held):
            self.up(key)
        self.mode = "stop"

    def speed(self, mode):
        if self.mode == mode:
            return
        if mode == "sprint":
            self.rt.press("shift", 0.03)
            self.walk = False
        elif (mode == "walk") != self.walk:
            self.rt.press("ctrl", 0.03)
            self.walk = not self.walk
        elif self.mode == "sprint" and mode == "run":
            self.rt.press("ctrl", 0.03)
            self.rt.press("ctrl", 0.03)
        self.mode = mode

    def advance(self, mode, angle):
        if self.mode == "sprint" and abs(angle) > 3:
            self.speed("walk")
        self.speed(mode)
        if not self.rt.stopped():
            self.down("w")

    def pulse(self, action: Impulse):
        self.speed("walk")
        axes = [
            (abs(action.forward), "w" if action.forward > 0 else "s"),
            (abs(action.right), "d" if action.right > 0 else "a"),
        ]
        try:
            for duration, key in axes:
                if duration > 0 and not self.rt.stopped():
                    self.down(key)
            elapsed = 0.0
            for duration, key in sorted(axes):
                if duration > elapsed and not self.rt.stopped():
                    self.rt.sleep(duration - elapsed)
                self.up(key)
                elapsed = duration
        finally:
            self.stop()


def _fine(
    desktop: Desktop, measure, target: Point, seed: int, tolerance: float | None, required_name: str | None
) -> bool:
    rt = desktop.rt
    desktop.stop()
    yaw, previous = seed, None
    for attempt in range(4):
        rt.sleep(0.325)
        if rt.stopped():
            return False
        hit = measure()
        if hit is None or rt.stopped():
            return False
        residual = math.dist(hit.point, target)
        if required_name and hit.name != required_name:
            rt.warn(f"历史定位层与目标不符 {hit.name} / {required_name}")
            return False
        if residual <= (PULSE_OFFSET if tolerance is None else tolerance):
            return True
        if residual >= ARRIVAL or residual <= PULSE_OFFSET:
            return False
        if attempt == 3:
            rt.warn(f"历史导航已完成三次微调，剩余 {residual:.2f} 像素")
            return tolerance is None
        if previous and previous.final_on >= 0.162:
            correction = delta(math.floor(yaw + previous.final_angle + 0.5), hit.rot)
            if abs(correction) <= 32.5:
                yaw = (yaw + correction) % 360
        previous = impulse(target[0] - hit.point[0], target[1] - hit.point[1], yaw)
        desktop.pulse(previous)
    return False


def follow(
    runtime, measure, route: list[Point], tolerance: float | None = None, required_name: str | None = None
) -> bool:
    """MapTrackerMove with FinalTarget fine approach. Times are seconds."""
    desktop = Desktop(runtime)
    steering = Steering()
    try:
        for index, target in enumerate(route):
            final = index == len(route) - 1
            threshold = max(ARRIVAL, tolerance or 0.0) if final else ARRIVAL
            started = next_tick = runtime.now()
            initial, anchor = None, None
            while not runtime.stopped():
                delay = next_tick - runtime.now()
                if delay > 0:
                    runtime.sleep(delay)
                now = runtime.now()
                next_tick = now + 0.1
                if runtime.stopped() or now - started > 60:
                    return False
                hit = measure()
                if runtime.stopped():
                    return False
                if hit is None:
                    desktop.stop()
                    continue
                distance = math.dist(hit.point, target)
                direction = bearing(hit.point, target)
                if initial is None:
                    initial = int(direction)
                wanted = math.floor(direction + 0.5)
                passed = abs(delta(wanted, initial)) > 90
                if distance < threshold or passed:
                    if final:
                        return _fine(desktop, measure, target, hit.rot, tolerance, required_name)
                    break
                if anchor is None or math.dist(anchor, hit.point) >= 2:
                    anchor, since, next_jump = hit.point, now, now + 2
                elif now - since > 10:
                    runtime.warn("历史导航卡住超过 10 秒")
                    return False
                elif now > next_jump:
                    # The other upstream mitigator is a Maa pipeline that moves
                    # or deletes devices. This standalone controller only jumps.
                    runtime.press("space", 0.12)
                    next_jump = now + 2
                if not steering.update(hit, now):
                    continue
                change = delta(hit.rot, wanted)
                mode, shift = steering.command(change, distance)
                desktop.advance(mode, change)
                if shift and not runtime.stopped():
                    runtime.move(shift, 0)
                    steering.turn = Turn(hit, change, runtime.now(), abs(change) / TURN_RATE[mode])
            else:
                return False
        return False
    finally:
        desktop.stop()
        if desktop.walk and not runtime.stopped():
            desktop.speed("run")
