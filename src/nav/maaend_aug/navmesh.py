"""MapTrackerGoal (ordinary mode), internal/nav_mesh.go and algo.go, f0839b23.
Copyright (c) 2026 Harry Huang. AGPL-3.0, see LICENSE and README.md.
"""

from __future__ import annotations

import heapq
import math
import re
from dataclasses import dataclass
from functools import lru_cache

from .maps import ASSETS, Point, catalog

_VERTEX = re.compile(r"V(\d+)=X([^,]+),Y([^,]+),T(-?\d+),E-?\d+,F\(([THSRCD]*)\)")
_EDGE = re.compile(r"E(\d+)=S(\d+),D(\d+),B([01]),C([^,]+),F\(\)")


@dataclass
class Mesh:
    points: dict[int, Point]
    tiers: dict[int, int]
    edges: dict[int, list[tuple[int, float]]]

    def _dijkstra(self, start: int, target: int) -> list[int] | None:
        scores = {start: 0.0}
        parent = {}
        queue = [(0.0, start)]
        while queue:
            cost, node = heapq.heappop(queue)
            if cost > scores[node]:
                continue
            if node == target:
                path = [target]
                while path[-1] != start:
                    path.append(parent[path[-1]])
                return path[::-1]
            for dest, weight in self.edges.get(node, ()):
                if cost + weight < scores.get(dest, math.inf):
                    scores[dest] = cost + weight
                    parent[dest] = node
                    heapq.heappush(queue, (cost + weight, dest))
        return None

    def path(self, start: Point, target: Point, goal_tier: int | None = None) -> list[Point]:
        def candidates(point, tier):
            return [
                (distance * 1.05, i)
                for i, pos in self.points.items()
                if (tier is None or self.tiers[i] == tier) and (distance := math.dist(point, pos)) < 20
            ]

        # The two temporary endpoints each attach to ONE vertex. The first
        # connected pair in attachment-cost order wins, even if another pair
        # has a cheaper complete path. Do not collapse this to multi-source A*.
        starts, ends = candidates(start, None), candidates(target, goal_tier)
        plans = sorted((a + b, i, j) for a, i in starts for b, j in ends)
        for _, source, dest in plans:
            ids = self._dijkstra(source, dest)
            if ids is not None:
                route = [start]
                for point in [*(self.points[i] for i in ids), target]:
                    if math.dist(point, route[-1]) >= 1e-6:
                        route.append(point)
                return route
        raise ValueError("历史网格未找到通路，请检查起终点与网格顶点距离是否小于 20 像素及目标层是否匹配")


def parse_mesh(text: str, name: str) -> Mesh:
    meta, points, tiers, edges = {}, {}, {}, {}
    section = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line in ("[MapTrackerNavMesh.Meta]", "[MapTrackerNavMesh.Vertices]", "[MapTrackerNavMesh.Edges]"):
            section = line
        elif section.endswith(".Meta]"):
            key, value = line.split("=", 1)
            meta[key.strip()] = value.strip()
        elif section.endswith(".Vertices]") and (m := _VERTEX.fullmatch("".join(line.split()))):
            i, x, y, tier, flags = m.groups()
            if "H" not in flags:
                points[int(i)] = float(x), float(y)
                tiers[int(i)] = int(tier)
        elif section.endswith(".Edges]") and (m := _EDGE.fullmatch("".join(line.split()))):
            _, src, dst, both, weight = m.groups()
            a, b, cost = int(src), int(dst), float(weight)
            if cost < 0 or not math.isfinite(cost):
                raise ValueError(f"无效网格边权重 {weight}")
            if a in points and b in points:
                edges.setdefault(a, []).append((b, cost))
                if both == "1":
                    edges.setdefault(b, []).append((a, cost))
        else:
            raise ValueError(f"历史网格 {name} 格式错误 {line[:80]}")
    if meta.get("Version") != "1" or meta.get("Encoding") != "UTF-8" or meta.get("Name") != name or not points:
        raise ValueError(f"历史网格元数据错误 {name}")
    return Mesh(points, tiers, edges)


@lru_cache(maxsize=5)
def load_mesh(name: str) -> Mesh:
    path = ASSETS / "navmesh" / f"{name}.mtnm"
    if name not in catalog() or not path.is_file():
        raise ValueError(f"历史版本未附 {name} 寻路网格，请填写手动途经点")
    return parse_mesh(path.read_text(encoding="utf-8-sig"), name)
