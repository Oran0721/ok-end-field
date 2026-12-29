"""Compare both MaaEnd locators on the fixed Win32 assert-location corpus, offline.

Supply the Win32/Official_CN/MapLocateAssertLocation folder from MaaEndTestset
9020b2db9c7f93c23834723a20c590a01686e471. No screenshot or input backend.
Targets are the first hit of each positive case from MaaEnd b7c5f435.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]


def check(images):
    sys.path.insert(0, str(ROOT))
    from src.nav.maaend_aug.infer import Tracker
    from src.nav.maaend_aug.maps import PIXELS_PER_METER, levels, root
    from src.nav.maaend_current.locator import MapLocator, project, world_to_pixel

    cases = json.loads((ROOT / "tests/fixtures/maaend_navigation.json").read_bytes())
    historical = set()
    current = set()
    initial = 0
    for case in cases:
        name = case["image"]
        data = (images / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != case["sha256"]:
            raise ValueError(f"测试图版本不匹配，{name}")
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        zone = case["zone"]
        x, y, width, height = case["target"]
        anchor = project(zone, x, y)
        left, top = anchor["map_px"]
        right, bottom = project(zone, x + width, y + height)["map_px"]
        # MapTracker starts with a region, never a sub-area or a true position.
        candidates = {item.name: item for item in levels(anchor["map_id"])}
        hit = Tracker(candidates).infer(frame, 0.0)
        if hit:
            ox, oy = candidates[root(hit.name)].origin
            world = (hit.point[0] - ox) / PIXELS_PER_METER, (oy - hit.point[1]) / PIXELS_PER_METER
            a, b = world_to_pixel(anchor, world)
            if left <= a <= right and top <= b <= bottom:
                historical.add(name)
        locator = MapLocator()
        try:
            # Some cold starts require repeated confirmation. Always start afresh per image.
            for attempt in range(1, 6):
                pose = locator.read(frame)
                if pose:
                    a, b = pose["map_px"]
                    if pose["zone_name"] == anchor["zone_name"] and left <= a <= right and top <= b <= bottom:
                        current.add(name)
                        initial += attempt == 1
                    break
        finally:
            locator.close()
        print(
            f"{name}  MapTracker={name in historical} ({hit.name if hit else '-'})  MapNavigator={name in current} ({attempt})"
        )
    print(
        f"底图坐标命中  MapTracker {len(historical)}/{len(cases)}  MapNavigator {len(current)}/{len(cases)}（首帧 {initial}）"
    )
    # Missing historical layer 382 is reported as a miss, without adding it from the newer snapshot.
    missing = {case["image"] for case in cases} - historical
    return not missing - {case["image"] for case in cases if case["zone"] == "Wuling_L8_382"} and len(current) == len(
        cases
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path)
    sys.exit(0 if check(parser.parse_args().images) else 1)
