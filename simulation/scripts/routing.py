"""Fast NumPy/heapq pedestrian graph routing and geometry engine for Beer Sheva ABM.

Pure Python stdlib + NumPy so it runs identically on macOS (.venv) and TARS.
Adheres strictly to SCHEMA.md (v1.0).
"""
from __future__ import annotations

import heapq
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np

# Reference baseline walking speed for static route optimization (m/s).
REF_SPEED_MPS = 1.35

# Footway-like edge kinds favored on promenade/scenic routes.
FOOTWAY_KINDS = frozenset({"footway", "promenade", "path", "connector"})


@dataclass(slots=True)
class Route:
    """A directed pedestrian path over the undirected road/footpath graph."""

    edges: Tuple[int, ...]
    dirs: Tuple[bool, ...]          # True => u -> v, False => v -> u
    nodes: Tuple[int, ...]          # len == len(edges) + 1
    edge_set: frozenset[int]        # fast O(1) congestion intersection check
    length_m: float
    mean_shade: float               # length-weighted shade in [0, 1]
    base_friction_s: float          # total static barrier/gate delay along route
    has_promenade: bool
    has_bridge: bool
    has_crossing: bool
    has_gate: bool
    corridor_tags: Tuple[str, ...]
    route_kind: str                 # "fastest" | "shadiest" | "promenade" | "detour"


class RoadGraph:
    """Compact pedestrian graph with vectorized geometry and cached multi-criteria A*."""

    def __init__(self, world: dict) -> None:
        self.world = world
        self.meta: dict = world["meta"]
        self.scenario_id: str = self.meta["scenario_id"]
        self.width_m: float = float(self.meta["width_m"])
        self.height_m: float = float(self.meta["height_m"])
        self.projection: dict = dict(self.meta.get("projection") or {})

        # v2.0 commute arrival/departure portals
        self.portals: List[dict] = list(world.get("portals") or [])
        self.portal_by_id: Dict[str, dict] = {str(p["id"]): p for p in self.portals}
        self.portals_by_origin: Dict[str, List[dict]] = defaultdict(list)
        for p in self.portals:
            self.portals_by_origin[str(p.get("origin_bucket", ""))].append(p)

        nodes = world["nodes"]
        edges = world["edges"]
        pois = world["pois"]

        self.n_nodes: int = len(nodes)
        self.n_edges: int = len(edges)

        # Validate dense IDs (SCHEMA.md section 6)
        self.node_x = np.empty(self.n_nodes, dtype=np.float64)
        self.node_y = np.empty(self.n_nodes, dtype=np.float64)
        self.node_zone: List[str] = [""] * self.n_nodes
        self.node_is_gate = np.zeros(self.n_nodes, dtype=bool)
        self.node_is_crossing = np.zeros(self.n_nodes, dtype=bool)
        self.node_gate_delay = np.zeros(self.n_nodes, dtype=np.float64)

        for i, nd in enumerate(nodes):
            if nd["id"] != i:
                raise ValueError(f"Non-dense node id at index {i}: {nd['id']}")
            self.node_x[i] = float(nd["x"])
            self.node_y[i] = float(nd["y"])
            self.node_zone[i] = str(nd.get("zone", "district_surround"))
            self.node_is_gate[i] = bool(nd.get("is_gate", False))
            self.node_is_crossing[i] = bool(nd.get("is_crossing", False))
            self.node_gate_delay[i] = max(0.0, float(nd.get("gate_delay_s", 0.0)))

        # Edge dense arrays
        self.edge_u = np.empty(self.n_edges, dtype=np.int32)
        self.edge_v = np.empty(self.n_edges, dtype=np.int32)
        self.edge_len = np.empty(self.n_edges, dtype=np.float64)
        self.edge_shade = np.empty(self.n_edges, dtype=np.float64)
        self.edge_width = np.empty(self.n_edges, dtype=np.float64)
        self.edge_area = np.empty(self.n_edges, dtype=np.float64)
        self.edge_friction = np.empty(self.n_edges, dtype=np.float64)
        self.edge_is_promenade = np.zeros(self.n_edges, dtype=bool)
        self.edge_is_crossing = np.zeros(self.n_edges, dtype=bool)
        self.edge_is_gate_link = np.zeros(self.n_edges, dtype=bool)
        self.edge_is_bridge = np.zeros(self.n_edges, dtype=bool)
        self.edge_is_new = np.zeros(self.n_edges, dtype=bool)
        self.edge_is_bgu_soroka = np.zeros(self.n_edges, dtype=bool)
        self.edge_is_rail = np.zeros(self.n_edges, dtype=bool)
        self.edge_is_barrier_trigger = np.zeros(self.n_edges, dtype=bool)

        self.edge_corridor_tag: List[Optional[str]] = [None] * self.n_edges
        self.edge_zone: List[str] = [""] * self.n_edges
        self.edge_kind: List[str] = [""] * self.n_edges
        self.edge_highway: List[str] = [""] * self.n_edges

        # Geometry arrays for fast polyline position lookup
        self.edge_x0 = np.empty(self.n_edges, dtype=np.float64)
        self.edge_y0 = np.empty(self.n_edges, dtype=np.float64)
        self.edge_x1 = np.empty(self.n_edges, dtype=np.float64)
        self.edge_y1 = np.empty(self.n_edges, dtype=np.float64)
        self.edge_centroid_x = np.empty(self.n_edges, dtype=np.float64)
        self.edge_centroid_y = np.empty(self.n_edges, dtype=np.float64)
        self.edge_is_straight = np.ones(self.n_edges, dtype=bool)
        self._curved_polys: Dict[int, Tuple[np.ndarray, np.ndarray, np.ndarray, float]] = {}

        # Adjacency list: adj[u] -> list of tuples:
        # (v, eid, length_m, shade, friction_s, is_promenade, is_footway_like, node_delay_v)
        self.adj: List[List[Tuple[int, int, float, float, float, bool, bool, float]]] = [
            [] for _ in range(self.n_nodes)
        ]

        for j, ed in enumerate(edges):
            if ed["id"] != j:
                raise ValueError(f"Non-dense edge id at index {j}: {ed['id']}")
            u = int(ed["u"])
            v = int(ed["v"])
            length_m = max(0.5, float(ed["length_m"]))
            shade = min(1.0, max(0.0, float(ed.get("shade", 0.3))))
            width_m = max(1.0, float(ed.get("width_m", 2.5)))
            friction_s = max(0.0, float(ed.get("barrier_friction_s", 0.0)))
            is_prom = bool(ed.get("is_promenade", False))
            is_cross = bool(ed.get("is_crossing", False))
            is_gate_link = bool(ed.get("is_gate_link", False))
            is_bridge = bool(ed.get("is_bridge", False))
            is_new = bool(ed.get("is_new_in_scenario", False))
            kind = str(ed.get("kind", "footway"))
            zone = str(ed.get("zone", "district_surround"))
            ctag = ed.get("corridor_tag")

            self.edge_u[j] = u
            self.edge_v[j] = v
            self.edge_len[j] = length_m
            self.edge_shade[j] = shade
            self.edge_width[j] = width_m
            self.edge_area[j] = max(2.0, length_m * width_m)
            self.edge_friction[j] = friction_s
            self.edge_is_promenade[j] = is_prom
            self.edge_is_crossing[j] = is_cross
            self.edge_is_gate_link[j] = is_gate_link
            self.edge_is_bridge[j] = is_bridge
            self.edge_is_new[j] = is_new
            self.edge_corridor_tag[j] = ctag
            self.edge_zone[j] = zone
            self.edge_kind[j] = kind
            self.edge_highway[j] = str(ed.get("highway", kind))

            is_bgu_soroka = ctag == "bgu_soroka_crossing"
            is_rail = ctag == "rail_crossing"
            self.edge_is_bgu_soroka[j] = is_bgu_soroka
            self.edge_is_rail[j] = is_rail
            self.edge_is_barrier_trigger[j] = (
                friction_s >= 10.0
                or is_gate_link
                or is_bridge
                or (is_cross and (friction_s > 0.0 or not is_prom))
                or (ctag in ("bgu_soroka_crossing", "rail_crossing", "campus_gate") and friction_s > 0.0)
            )

            # Polyline normalization (u -> v orientation)
            pts = ed.get("points") or [[self.node_x[u], self.node_y[u]], [self.node_x[v], self.node_y[v]]]
            if len(pts) < 2:
                pts = [[self.node_x[u], self.node_y[u]], [self.node_x[v], self.node_y[v]]]
            # Ensure points[0] corresponds to u and points[-1] to v
            d_start_u = (pts[0][0] - self.node_x[u]) ** 2 + (pts[0][1] - self.node_y[u]) ** 2
            d_end_u = (pts[-1][0] - self.node_x[u]) ** 2 + (pts[-1][1] - self.node_y[u]) ** 2
            if d_end_u < d_start_u:
                pts = list(reversed(pts))

            self.edge_x0[j] = float(pts[0][0])
            self.edge_y0[j] = float(pts[0][1])
            self.edge_x1[j] = float(pts[-1][0])
            self.edge_y1[j] = float(pts[-1][1])

            if len(pts) == 2:
                self.edge_is_straight[j] = True
                self.edge_centroid_x[j] = 0.5 * (self.edge_x0[j] + self.edge_x1[j])
                self.edge_centroid_y[j] = 0.5 * (self.edge_y0[j] + self.edge_y1[j])
            else:
                self.edge_is_straight[j] = False
                xs = np.array([float(p[0]) for p in pts], dtype=np.float64)
                ys = np.array([float(p[1]) for p in pts], dtype=np.float64)
                seg_d = np.hypot(np.diff(xs), np.diff(ys))
                cum_d = np.empty(len(pts), dtype=np.float64)
                cum_d[0] = 0.0
                np.cumsum(seg_d, out=cum_d[1:])
                tot = float(cum_d[-1])
                if tot < 1e-6:
                    self.edge_is_straight[j] = True
                    self.edge_centroid_x[j] = xs[0]
                    self.edge_centroid_y[j] = ys[0]
                else:
                    self._curved_polys[j] = (xs, ys, cum_d, tot)
                    mid_idx = int(np.searchsorted(cum_d, 0.5 * tot))
                    mid_idx = max(1, min(mid_idx, len(pts) - 1))
                    seg_len = max(1e-6, cum_d[mid_idx] - cum_d[mid_idx - 1])
                    frac = (0.5 * tot - cum_d[mid_idx - 1]) / seg_len
                    self.edge_centroid_x[j] = xs[mid_idx - 1] + frac * (xs[mid_idx] - xs[mid_idx - 1])
                    self.edge_centroid_y[j] = ys[mid_idx - 1] + frac * (ys[mid_idx] - ys[mid_idx - 1])

            is_foot = kind in FOOTWAY_KINDS or is_prom
            nd_v = float(self.node_gate_delay[v]) if friction_s <= 0.0 else 0.0
            nd_u = float(self.node_gate_delay[u]) if friction_s <= 0.0 else 0.0
            self.adj[u].append((v, j, length_m, shade, friction_s, is_prom, is_foot, nd_v))
            self.adj[v].append((u, j, length_m, shade, friction_s, is_prom, is_foot, nd_u))

        # Index POIs and build spatial lookup for stop_or_continue
        self.pois: List[dict] = pois
        self.poi_by_id: Dict[str, dict] = {p["id"]: p for p in pois}
        self.pois_by_kind: Dict[str, List[dict]] = defaultdict(list)
        self.pois_by_zone: Dict[str, List[dict]] = defaultdict(list)
        self.poi_x = np.array([float(p["x"]) for p in pois], dtype=np.float64) if pois else np.zeros(0)
        self.poi_y = np.array([float(p["y"]) for p in pois], dtype=np.float64) if pois else np.zeros(0)

        # Spatial hash (35m grid) for stoppable POIs (cafes, restaurants, shops, plazas, supermarkets)
        stoppable_kinds = {"cafe", "restaurant", "cafeteria", "shop", "supermarket", "shaded_plaza"}
        self._poi_cell_size = 35.0
        self._stoppable_poi_grid: Dict[Tuple[int, int], List[int]] = defaultdict(list)

        for idx, p in enumerate(pois):
            kind = str(p["kind"])
            zone = str(p.get("zone", "district_surround"))
            self.pois_by_kind[kind].append(p)
            self.pois_by_zone[zone].append(p)
            if kind in stoppable_kinds:
                cx = int(float(p["x"]) // self._poi_cell_size)
                cy = int(float(p["y"]) // self._poi_cell_size)
                self._stoppable_poi_grid[(cx, cy)].append(idx)

        # Pre-map each node to nearby stoppable POIs (within ~42m) for O(1) stop_or_continue trigger
        self.node_nearby_pois: Dict[int, List[int]] = {}
        r2_max = 42.0 * 42.0
        for nid in range(self.n_nodes):
            nx = self.node_x[nid]
            ny = self.node_y[nid]
            cx = int(nx // self._poi_cell_size)
            cy = int(ny // self._poi_cell_size)
            found: List[Tuple[float, int]] = []
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    bucket = self._stoppable_poi_grid.get((cx + dx, cy + dy))
                    if not bucket:
                        continue
                    for pidx in bucket:
                        d2 = (self.poi_x[pidx] - nx) ** 2 + (self.poi_y[pidx] - ny) ** 2
                        if d2 <= r2_max:
                            found.append((d2, pidx))
            if found:
                found.sort()
                self.node_nearby_pois[nid] = [pidx for _, pidx in found[:3]]

        # Route caches
        self._fast_cache: Dict[Tuple[int, int], Route] = {}
        self._cand_cache: Dict[Tuple[int, int], List[Route]] = {}
        self._detour_cache: Dict[Tuple[int, int, int], Optional[Route]] = {}

        # Plain Python lists for zero-overhead scalar indexing in 40k-agent hot loops
        self.edge_u_l: List[int] = self.edge_u.tolist()
        self.edge_v_l: List[int] = self.edge_v.tolist()
        self.edge_len_l: List[float] = self.edge_len.tolist()
        self.edge_shade_l: List[float] = self.edge_shade.tolist()
        self.edge_area_l: List[float] = self.edge_area.tolist()
        self.edge_friction_l: List[float] = self.edge_friction.tolist()
        self.edge_is_bs_l: List[bool] = self.edge_is_bgu_soroka.tolist()
        self.edge_is_rail_l: List[bool] = self.edge_is_rail.tolist()
        self.edge_is_bridge_l: List[bool] = self.edge_is_bridge.tolist()
        self.edge_is_prom_l: List[bool] = self.edge_is_promenade.tolist()
        self.node_x_l: List[float] = self.node_x.tolist()
        self.node_y_l: List[float] = self.node_y.tolist()
        self.node_gate_delay_l: List[float] = self.node_gate_delay.tolist()

        # Scale-aware Highway Capacity Manual (HCM) pedestrian crowding thresholds
        self.crowd_free_density: float = 0.14
        self.crowd_mod_density: float = 0.18
        self.crowd_high_density: float = 0.38
        self.crowd_slope: float = 3.2
        self.crowd_min_factor: float = 0.38
        self.bridge_crowd_trigger: float = 0.16

    def set_population_scale(self, n_agents: int) -> None:
        """Calibrate pedestrian crowding thresholds smoothly from 4k test scale to 35k-45k real HCM scale."""
        t = min(1.0, max(0.0, (float(n_agents) - 4000.0) / 26000.0))
        # At 4k: free<=0.14, mod>=0.18, high>=0.38 (v2 behavior).
        # At >=30k real daily occupancy: HCM LOS B/C free<=0.45 peds/m^2, LOS D mod>=0.50, LOS E high>=0.95!
        self.crowd_free_density = 0.14 + 0.31 * t
        self.crowd_mod_density = 0.18 + 0.32 * t
        self.crowd_high_density = 0.38 + 0.57 * t
        self.crowd_slope = 3.2 - 2.05 * t
        self.crowd_min_factor = 0.38 + 0.04 * t
        self.bridge_crowd_trigger = 0.16 + 0.34 * t

    @classmethod
    def from_file(cls, path: Path | str) -> "RoadGraph":
        with open(path, "r", encoding="utf-8") as f:
            world = json.load(f)
        return cls(world)

    # ------------------------------------------------------------------
    # Geometry helpers
    # ------------------------------------------------------------------
    def edge_position(self, edge_id: int, forward: bool, frac: float) -> Tuple[float, float]:
        """Exact (x, y) in meters at progress fraction frac in [0, 1] along edge."""
        f = 0.0 if frac < 0.0 else (1.0 if frac > 1.0 else frac)
        if not forward:
            f = 1.0 - f
        if self.edge_is_straight[edge_id]:
            x0 = self.edge_x0[edge_id]
            y0 = self.edge_y0[edge_id]
            return (
                x0 + f * (self.edge_x1[edge_id] - x0),
                y0 + f * (self.edge_y1[edge_id] - y0),
            )
        xs, ys, cum_d, tot = self._curved_polys[edge_id]
        target = f * tot
        idx = int(np.searchsorted(cum_d, target))
        if idx <= 0:
            return float(xs[0]), float(ys[0])
        if idx >= len(xs):
            return float(xs[-1]), float(ys[-1])
        seg = cum_d[idx] - cum_d[idx - 1]
        t = (target - cum_d[idx - 1]) / seg if seg > 1e-9 else 0.0
        return (
            float(xs[idx - 1] + t * (xs[idx] - xs[idx - 1])),
            float(ys[idx - 1] + t * (ys[idx] - ys[idx - 1])),
        )

    def batch_positions(
        self,
        edge_ids: np.ndarray,
        dir_fwd: np.ndarray,
        fracs: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray]:
        """Vectorized (x, y) lookup for arrays of walking agents."""
        n = len(edge_ids)
        if n == 0:
            return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

        f = np.clip(fracs, 0.0, 1.0)
        f = np.where(dir_fwd, f, 1.0 - f)

        x = self.edge_x0[edge_ids] + f * (self.edge_x1[edge_ids] - self.edge_x0[edge_ids])
        y = self.edge_y0[edge_ids] + f * (self.edge_y1[edge_ids] - self.edge_y0[edge_ids])

        curved_mask = ~self.edge_is_straight[edge_ids]
        if np.any(curved_mask):
            curved_indices = np.flatnonzero(curved_mask)
            for idx in curved_indices:
                eid = int(edge_ids[idx])
                xs, ys, cum_d, tot = self._curved_polys[eid]
                target = float(f[idx]) * tot
                pos = int(np.searchsorted(cum_d, target))
                if pos <= 0:
                    x[idx] = xs[0]
                    y[idx] = ys[0]
                elif pos >= len(xs):
                    x[idx] = xs[-1]
                    y[idx] = ys[-1]
                else:
                    seg = cum_d[pos] - cum_d[pos - 1]
                    t = (target - cum_d[pos - 1]) / seg if seg > 1e-9 else 0.0
                    x[idx] = xs[pos - 1] + t * (xs[pos] - xs[pos - 1])
                    y[idx] = ys[pos - 1] + t * (ys[pos] - ys[pos - 1])
        return x, y

    def fast_approx_positions(
        self,
        edge_ids: np.ndarray,
        dir_fwd: np.ndarray,
        fracs: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray]:
        """Pure vectorized straight-segment (x, y) lookup for 15m encounter cell hashing at 40k scale."""
        if len(edge_ids) == 0:
            return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
        f = np.clip(fracs, 0.0, 1.0)
        f = np.where(dir_fwd, f, 1.0 - f)
        x = self.edge_x0[edge_ids] + f * (self.edge_x1[edge_ids] - self.edge_x0[edge_ids])
        y = self.edge_y0[edge_ids] + f * (self.edge_y1[edge_ids] - self.edge_y0[edge_ids])
        return x, y

    # ------------------------------------------------------------------
    # Multi-criteria A* routing
    # ------------------------------------------------------------------
    def _build_route(
        self,
        src: int,
        dst: int,
        prev_node: Dict[int, int],
        prev_edge: Dict[int, int],
        route_kind: str,
    ) -> Route:
        if src == dst:
            return Route(
                edges=(),
                dirs=(),
                nodes=(src,),
                edge_set=frozenset(),
                length_m=0.0,
                mean_shade=0.5,
                base_friction_s=0.0,
                has_promenade=False,
                has_bridge=False,
                has_crossing=False,
                has_gate=False,
                corridor_tags=(),
                route_kind=route_kind,
            )

        rev_edges: List[int] = []
        rev_dirs: List[bool] = []
        rev_nodes: List[int] = [dst]
        cur = dst
        while cur != src:
            eid = prev_edge[cur]
            p = prev_node[cur]
            rev_edges.append(eid)
            rev_dirs.append(int(self.edge_u[eid]) == p)
            rev_nodes.append(p)
            cur = p

        rev_edges.reverse()
        rev_dirs.reverse()
        rev_nodes.reverse()

        tot_len = 0.0
        shade_len = 0.0
        tot_fric = 0.0
        has_prom = False
        has_bridge = False
        has_cross = False
        has_gate = False
        ctags: List[str] = []
        seen_tags: Set[str] = set()

        edge_len = self.edge_len
        edge_shade = self.edge_shade
        edge_friction = self.edge_friction
        edge_is_prom = self.edge_is_promenade
        edge_is_bridge = self.edge_is_bridge
        edge_is_cross = self.edge_is_crossing
        edge_is_gate = self.edge_is_gate_link
        node_gate_delay = self.node_gate_delay

        for k, eid in enumerate(rev_edges):
            el = float(edge_len[eid])
            tot_len += el
            shade_len += el * float(edge_shade[eid])
            ef = float(edge_friction[eid])
            if ef > 0.0:
                tot_fric += ef
            else:
                tot_fric += float(node_gate_delay[rev_nodes[k + 1]])
            if edge_is_prom[eid]:
                has_prom = True
            if edge_is_bridge[eid]:
                has_bridge = True
            if edge_is_cross[eid]:
                has_cross = True
            if edge_is_gate[eid]:
                has_gate = True
            tag = self.edge_corridor_tag[eid]
            if tag and tag not in seen_tags:
                seen_tags.add(tag)
                ctags.append(tag)

        return Route(
            edges=tuple(rev_edges),
            dirs=tuple(rev_dirs),
            nodes=tuple(rev_nodes),
            edge_set=frozenset(rev_edges),
            length_m=tot_len,
            mean_shade=(shade_len / tot_len) if tot_len > 0.0 else 0.5,
            base_friction_s=tot_fric,
            has_promenade=has_prom,
            has_bridge=has_bridge,
            has_crossing=has_cross,
            has_gate=has_gate,
            corridor_tags=tuple(ctags),
            route_kind=route_kind,
        )

    def astar(
        self,
        src: int,
        dst: int,
        mode: str = "fastest",
        penalize_edges: Optional[Set[int]] = None,
        penalty_mult: float = 2.2,
        avoid_edge: int = -1,
    ) -> Optional[Route]:
        """Run admissible A* between node IDs under the specified preference mode."""
        if src == dst:
            return self._build_route(src, dst, {}, {}, mode)

        gx = float(self.node_x[dst])
        gy = float(self.node_y[dst])
        nx = self.node_x
        ny = self.node_y
        adj = self.adj
        hypot = math.hypot

        if mode == "fastest" or mode == "detour":
            h_scale = 1.0 / REF_SPEED_MPS
        elif mode == "shadiest":
            h_scale = 0.75 / REF_SPEED_MPS
        else:  # promenade
            h_scale = 0.65 / REF_SPEED_MPS

        inv_v = 1.0 / REF_SPEED_MPS
        g_score: Dict[int, float] = {src: 0.0}
        prev_node: Dict[int, int] = {}
        prev_edge: Dict[int, int] = {}
        closed: Set[int] = set()

        h0 = hypot(float(nx[src]) - gx, float(ny[src]) - gy) * h_scale
        heap: List[Tuple[float, float, int]] = [(h0, 0.0, src)]
        heappop = heapq.heappop
        heappush = heapq.heappush

        while heap:
            _, cur_g, u = heappop(heap)
            if u == dst:
                return self._build_route(src, dst, prev_node, prev_edge, mode)
            if u in closed:
                continue
            closed.add(u)

            for v, eid, length_m, shade, friction_s, is_prom, is_foot, nd_v in adj[u]:
                if v in closed:
                    continue
                if mode == "fastest":
                    step = length_m * inv_v + friction_s + nd_v
                elif mode == "detour":
                    step = length_m * inv_v + friction_s + nd_v
                    if eid == avoid_edge:
                        step += 900.0
                elif mode == "shadiest":
                    # Strongly prefer shaded corridors during Beer Sheva heat
                    step = length_m * inv_v * (0.75 + 2.85 * (1.0 - shade)) + friction_s + nd_v
                else:  # promenade / uncrowded alternate
                    mult = 0.65 if is_prom else (0.92 if is_foot else 1.28)
                    step = length_m * inv_v * mult + 1.35 * (friction_s + nd_v)
                    if penalize_edges and eid in penalize_edges:
                        step *= penalty_mult

                ng = cur_g + step
                old_g = g_score.get(v)
                if old_g is None or ng < old_g:
                    g_score[v] = ng
                    prev_node[v] = u
                    prev_edge[v] = eid
                    h = hypot(float(nx[v]) - gx, float(ny[v]) - gy) * h_scale
                    heappush(heap, (ng + h, ng, v))

        return None

    def get_fastest_route(self, src: int, dst: int) -> Optional[Route]:
        """Cached fastest route between src and dst."""
        key = (src, dst)
        cached = self._fast_cache.get(key)
        if cached is not None:
            return cached
        cands = self._cand_cache.get(key)
        if cands:
            self._fast_cache[key] = cands[0]
            return cands[0]
        route = self.astar(src, dst, mode="fastest")
        if route is not None:
            if len(self._fast_cache) < 120000:
                self._fast_cache[key] = route
        return route

    def _route_overlap(self, r1: Route, r2: Route) -> float:
        """Length-weighted edge overlap fraction in [0, 1]."""
        if not r1.edges or not r2.edges:
            return 1.0
        s2 = set(r2.edges)
        shared = sum(float(self.edge_len[e]) for e in r1.edges if e in s2)
        denom = max(1.0, min(r1.length_m, r2.length_m))
        return shared / denom

    def get_candidate_routes(self, src: int, dst: int) -> List[Route]:
        """Compute 1..3 genuinely distinct candidate routes (fastest, shadiest, promenade/alt)."""
        key = (src, dst)
        cached = self._cand_cache.get(key)
        if cached is not None:
            return cached

        r_fast = self._fast_cache.get(key) or self.astar(src, dst, mode="fastest")
        if r_fast is None:
            return []
        if len(self._fast_cache) < 120000:
            self._fast_cache[key] = r_fast

        if src == dst or r_fast.length_m < 90.0:
            res = [r_fast]
            if len(self._cand_cache) < 80000:
                self._cand_cache[key] = res
            return res

        candidates: List[Route] = [r_fast]
        max_allowed_len = max(r_fast.length_m * 2.1, r_fast.length_m + 650.0)

        # 2. Shadiest route
        r_shade = self.astar(src, dst, mode="shadiest")
        if r_shade is not None and r_shade.length_m <= max_allowed_len:
            overlap = self._route_overlap(r_fast, r_shade)
            shade_gain = r_shade.mean_shade - r_fast.mean_shade
            if overlap < 0.82 and (shade_gain >= 0.04 or abs(r_shade.base_friction_s - r_fast.base_friction_s) >= 10.0):
                candidates.append(r_shade)

        # 3. Promenade / uncrowded alternative (penalizing non-promenade edges of fastest)
        pen = {e for e in r_fast.edges if not self.edge_is_promenade[e]}
        if len(candidates) > 1:
            pen.update(e for e in candidates[1].edges if not self.edge_is_promenade[e])
        r_prom = self.astar(src, dst, mode="promenade", penalize_edges=pen, penalty_mult=2.25)
        if r_prom is not None and r_prom.length_m <= max_allowed_len:
            if all(self._route_overlap(prev, r_prom) < 0.78 for prev in candidates):
                candidates.append(r_prom)

        if len(self._cand_cache) < 80000:
            self._cand_cache[key] = candidates
        return candidates

    def find_detour(self, curr_node: int, dst_node: int, avoid_edge: int) -> Optional[Route]:
        """Find a route from curr_node to dst_node strongly penalizing avoid_edge."""
        key = (curr_node, dst_node, avoid_edge)
        if key in self._detour_cache:
            return self._detour_cache[key]
        route = self.astar(curr_node, dst_node, mode="detour", avoid_edge=avoid_edge)
        # Only count as a real detour if it actually avoids avoid_edge
        if route is not None and avoid_edge in route.edges:
            route = None
        if len(self._detour_cache) < 30000:
            self._detour_cache[key] = route
        return route

    # ------------------------------------------------------------------
    # Live congestion & route attribute evaluation
    # ------------------------------------------------------------------
    def edge_speed_factor(self, edge_counts: np.ndarray) -> np.ndarray:
        """Vectorized crowd slowdown factor in [crowd_min_factor, 1.0] for every edge."""
        density = edge_counts / self.edge_area
        excess = np.maximum(0.0, density - self.crowd_free_density)
        factor = 1.0 / (1.0 + self.crowd_slope * excess)
        return np.clip(factor, self.crowd_min_factor, 1.0)

    def build_congested_edge_map(self, edge_counts: np.ndarray) -> Dict[int, Tuple[float, float]]:
        """Return sparse dict {eid: (density, speed_factor)} ONLY for edges with density >= free threshold."""
        nz = np.flatnonzero(edge_counts > 0)
        if len(nz) == 0:
            return {}
        dens = edge_counts[nz] / self.edge_area[nz]
        free = self.crowd_free_density
        hot_mask = dens > free
        if not np.any(hot_mask):
            return {}
        hot_eids = nz[hot_mask]
        hot_dens = dens[hot_mask]
        slope = self.crowd_slope
        min_f = self.crowd_min_factor
        hot_facs = np.clip(1.0 / (1.0 + slope * (hot_dens - free)), min_f, 1.0)
        return {
            int(hot_eids[i]): (float(hot_dens[i]), float(hot_facs[i]))
            for i in range(len(hot_eids))
        }

    def evaluate_route_live(
        self,
        route: Route,
        walk_speed_mps: float,
        edge_counts: Optional[np.ndarray] = None,
        congested_map: Optional[Dict[int, Tuple[float, float]]] = None,
    ) -> dict:
        """Compute live route metrics (O(1) fast path when route avoids congested edges!)."""
        if not route.edges:
            return {
                "route_kind": route.route_kind,
                "walk_min": 0.0,
                "length_m": 0.0,
                "shade_pct": int(round(route.mean_shade * 100)),
                "delay_min": 0.0,
                "crowd_level": "low",
                "has_promenade": False,
                "has_bridge": False,
                "has_barrier": False,
            }

        inv_v = 1.0 / max(0.5, walk_speed_mps)
        walk_s = route.length_m * inv_v
        congestion_delay_s = 0.0
        max_density = 0.0
        edge_len_l = self.edge_len_l

        if congested_map is not None:
            if congested_map and not route.edge_set.isdisjoint(congested_map):
                for eid in route.edge_set.intersection(congested_map):
                    dens, factor = congested_map[eid]
                    if dens > max_density:
                        max_density = dens
                    if factor < 0.999:
                        base_t = edge_len_l[eid] * inv_v
                        congestion_delay_s += base_t * (1.0 / factor - 1.0)
                walk_s += congestion_delay_s
        elif edge_counts is not None:
            edge_area_l = self.edge_area_l
            free = self.crowd_free_density
            slope = self.crowd_slope
            min_f = self.crowd_min_factor
            for eid in route.edges:
                cnt = int(edge_counts[eid])
                if cnt > 0:
                    dens = cnt / edge_area_l[eid]
                    if dens > max_density:
                        max_density = dens
                    if dens > free:
                        factor = max(min_f, 1.0 / (1.0 + slope * (dens - free)))
                        base_t = edge_len_l[eid] * inv_v
                        congestion_delay_s += base_t * (1.0 / factor - 1.0)
            walk_s += congestion_delay_s

        total_delay_s = route.base_friction_s + congestion_delay_s
        total_min = (walk_s + route.base_friction_s) / 60.0

        if max_density >= self.crowd_high_density:
            crowd = "high"
        elif max_density >= self.crowd_mod_density:
            crowd = "med"
        else:
            crowd = "low"

        return {
            "route_kind": route.route_kind,
            "walk_min": round(total_min, 1),
            "length_m": round(route.length_m, 1),
            "shade_pct": int(round(route.mean_shade * 100)),
            "delay_min": round(total_delay_s / 60.0, 1),
            "crowd_level": crowd,
            "has_promenade": route.has_promenade,
            "has_bridge": route.has_bridge,
            "has_barrier": route.base_friction_s >= 15.0 or route.has_gate,
        }

    def open_pois_for_intent(self, intent: str, hour: float) -> List[dict]:
        """Return currently open POIs matching a trip intent."""
        intent_kinds: Dict[str, Tuple[str, ...]] = {
            "lunch": ("cafeteria", "cafe", "restaurant"),
            "coffee": ("cafe", "shaded_plaza"),
            "dinner": ("restaurant", "cafe"),
            "errand": ("supermarket", "shop"),
            "rest": ("shaded_plaza", "cafe"),
            "evening_leisure": ("shaded_plaza", "restaurant", "cafe"),
            "kindergarten": ("kindergarten",),
        }
        kinds = intent_kinds.get(intent, ("cafe", "restaurant", "shaded_plaza"))
        result: List[dict] = []
        for k in kinds:
            for p in self.pois_by_kind.get(k, ()):
                oh = float(p.get("open_hour", 0.0))
                ch = float(p.get("close_hour", 24.0))
                if oh <= ch:
                    is_open = oh <= hour <= ch
                else:
                    # Wraps past midnight
                    is_open = hour >= oh or hour <= ch
                if is_open:
                    result.append(p)
        return result
