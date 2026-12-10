#!/usr/bin/env python3
"""24-hour real-scale Beer Sheva Innovation District ABM simulation engine (v4.0).

Simulates 100% of the real cited daily occupancy (~35,000–45,000 people from
`data/population_spec.json`, or `--population N` override) with fast vectorized
Tier-0 movement + 6 batched Tier-1 H2O-Lightning-4B decision templates, while
emitting a stratified 4,000-agent visual cohort (`pids 0..3999`) for silky 60fps
3D MapLibre playback AND a full-day `timeline_decisions` stream for the Analytics view.

Pure stdlib + NumPy so it runs identically on macOS (.venv) and TARS.
Adheres strictly to SCHEMA.md (v2.0) + V4 extensions.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import random
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

# Support running as `python simulation/scripts/simulate.py` or imported as package module
SCRIPT_DIR = Path(__file__).resolve().parent
SIM_DIR = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from decisions import DEFAULT_ENDPOINT, DecisionEngine, DecisionRequest, DecisionResult
from population import (
    district_boundary_for_world,
    point_in_polygon,
    ARCHETYPES,
    ORIGIN_BUCKETS,
    ROLE_TO_IDX,
    SCENARIO_IDS,
    STATE_DWELLING_POI,
    STATE_ENCOUNTER,
    STATE_INDOOR,
    STATE_TRANSIT,
    STATE_WAITING_GATE,
    STATE_WALKING,
    STATES,
    STAY_KIND_TO_IDX,
    STAY_KINDS,
    TEMPLATES,
    AgentSpec,
    ScheduledActivity,
    build_featured_agents_summary,
    generate_population,
    load_population_spec,
)
from routing import RoadGraph, Route
from templates import (
    build_campus_barrier_checker,
    COMMUNITY_GROUP,
    DEFAULT_COMMUTE_MIN,
    ENCLOSED_CAMPUSES,
    beer_sheva_weather,
    resolve_campus_area,
)

SIM_DURATION_S = 86400
FRAME_INTERVAL_S = 30
NUM_FRAMES = SIM_DURATION_S // FRAME_INTERVAL_S  # 2880
QUANT_SCALE = 10

DISCRETIONARY_ACTIVITIES = frozenset(
    {"lunch", "coffee", "dinner", "errand", "rest", "evening_leisure", "post_work_choice"}
)

CROSS_SEAM_PREFS: Dict[str, Tuple[str, ...]] = {
    "soroka_hospital": ("ben_gurion_blvd", "bgu_campus", "neighborhood_b"),
    "bgu_campus": ("ben_gurion_blvd", "soroka_hospital", "north_innovation_open", "gavyam_tech", "neighborhood_b"),
    "gavyam_tech": ("north_innovation_open", "bgu_campus", "train_station"),
    "north_innovation_open": ("bgu_campus", "gavyam_tech", "ben_gurion_blvd"),
    "neighborhood_b": ("bgu_campus", "ben_gurion_blvd", "soroka_hospital", "north_innovation_open"),
    "ben_gurion_blvd": ("bgu_campus", "soroka_hospital", "north_innovation_open"),
    "train_station": ("bgu_campus", "gavyam_tech", "north_innovation_open"),
    "district_surround": ("bgu_campus", "ben_gurion_blvd", "north_innovation_open", "gavyam_tech"),
}

POI_KIND_TO_STAY_KIND: Dict[str, str] = {
    "cafe": "cafe",
    "restaurant": "restaurant",
    "cafeteria": "cafeteria",
    "supermarket": "supermarket",
    "shop": "shop",
    "kindergarten": "kindergarten",
    "shaded_plaza": "shaded_plaza",
    "train_station": "transit",
    "bus_stop": "transit",
}

ZONE_HUB_LABELS: Dict[str, str] = {
    "ben_gurion_blvd": "Ben-Gurion Promenade Hub",
    "bgu_campus": "BGU Campus Courtyard",
    "soroka_hospital": "Soroka Forecourt & Seam",
    "gavyam_tech": "Gav-Yam Tech Plaza",
    "north_innovation_open": "Northern Mixed-Use Plaza",
    "train_station": "Beer-Sheva North Station Plaza",
    "neighborhood_b": "Ringelblum Neighborhood Corner",
    "district_surround": "District Walkway Hub",
}

FLOW_ZONES: Tuple[str, ...] = (
    "soroka",
    "bgu",
    "gavyam",
    "infill_north",
    "station",
    "neighborhood_b",
    "other_district",
)
_WORLD_TO_FLOW_ZONE: Dict[str, int] = {
    "soroka_hospital": 0,
    "bgu_campus": 1,
    "gavyam_tech": 2,
    "north_innovation_open": 3,
    "train_station": 4,
    "neighborhood_b": 5,
}


def _build_node_macro_zones(world: dict, graph: RoadGraph, has_infill: bool) -> List[int]:
    """Map every graph node to one of the 7 FLOW_ZONES (0..6; 6 = other_district)."""
    infill_nodes: set[int] = set()
    if has_infill:
        for b in world.get("buildings", ()):
            if b.get("is_infill"):
                infill_nodes.add(int(b["node_id"]))
        for p in world.get("pois", ()):
            if p.get("is_infill"):
                infill_nodes.add(int(p["node_id"]))

    # Compute zone centroids for clean nearest-zone mapping of seam/perimeter nodes
    z_sum_x = [0.0] * 6
    z_sum_y = [0.0] * 6
    z_cnt = [0] * 6
    node_zone = graph.node_zone
    nx_l = graph.node_x_l
    ny_l = graph.node_y_l
    for nid in range(graph.n_nodes):
        fi = _WORLD_TO_FLOW_ZONE.get(node_zone[nid])
        if fi is not None:
            z_sum_x[fi] += nx_l[nid]
            z_sum_y[fi] += ny_l[nid]
            z_cnt[fi] += 1
    z_cx = [z_sum_x[i] / max(1, z_cnt[i]) for i in range(6)]
    z_cy = [z_sum_y[i] / max(1, z_cnt[i]) for i in range(6)]

    out = [1] * graph.n_nodes
    for nid in range(graph.n_nodes):
        wz = node_zone[nid]
        fi = _WORLD_TO_FLOW_ZONE.get(wz)
        if fi is not None:
            out[nid] = fi
            continue
        if wz == "district_surround" and nid in infill_nodes:
            out[nid] = 3  # New V6 infill quarters (East Desert, railside strips) -> infill_north
            continue
        x = nx_l[nid]
        y = ny_l[nid]
        if wz == "ben_gurion_blvd":
            d_sor = (x - z_cx[0]) ** 2 + (y - z_cy[0]) ** 2
            d_bgu = (x - z_cx[1]) ** 2 + (y - z_cy[1]) ** 2
            out[nid] = 0 if d_sor < d_bgu else 1
            continue
        # district_surround (outside every zone polygon): explicit membership by precinct, not by
        # nearest zone centroid (v4 fix: the centroid rule put Neighborhood G, the north residential
        # strip and the east IDF area into "bgu"/"gavyam"/"soroka" and inflated zonal KPIs).
        # Neighborhood B/D street nodes -> neighborhood_b, station hub -> station, all other
        # precincts (Neighborhood G, north_res, east_idf, bgu_north strip, plain streets) ->
        # other_district (6), which takes part in no named zonal pair.
        campus = resolve_campus_area(str(wz), x, y)
        if campus == "neighb_bd":
            out[nid] = 5
        elif campus == "train_hub":
            out[nid] = 4
        else:
            out[nid] = 6
    return out


# Zones used only when the official district boundary polygon is unavailable.
DISTRICT_FALLBACK_ZONES = frozenset(
    ("bgu_campus", "soroka_hospital", "gavyam_tech", "train_station", "ben_gurion_blvd", "north_innovation_open")
)


def _build_node_in_district_mask(graph: RoadGraph, world: dict, world_path: Path) -> Tuple[np.ndarray, str]:
    """Boolean mask over graph nodes: True when the node lies inside the Innovation District.

    Uses the official boundary (OSM way 789808035, 'Be'er Sheva Innovation District'), stored in the
    GeoPackage `district_zones` layer and synced to world meta; falls back to the district zones.
    """
    poly = district_boundary_for_world(world, world_path)
    if poly:
        mask = np.array(
            [point_in_polygon(float(x), float(y), poly) for x, y in zip(graph.node_x_l, graph.node_y_l)],
            dtype=bool,
        )
        return mask, "osm_way_789808035"
    mask = np.array([str(z) in DISTRICT_FALLBACK_ZONES for z in graph.node_zone], dtype=bool)
    return mask, "district_zones"


# Moved to templates.build_campus_barrier_checker (shared with population.py break choice).
_build_campus_barrier_checker = build_campus_barrier_checker


class _DestCandidateCache:
    """Per-(node, intent, hour_int) memoized campus-aware POI bucket cache for O(1) 40k lookups."""

    def __init__(
        self,
        graph: RoadGraph,
        node_campus: List[str],
        poi_campus: Dict[str, str],
        is_gated_fn,
    ) -> None:
        self.graph = graph
        self.node_campus = node_campus
        self.poi_campus = poi_campus
        self.is_gated = is_gated_fn
        self._cache: Dict[Tuple[int, str, int], Tuple[List[dict], List[dict], List[dict], List[dict], List[dict]]] = {}
        # Kindergarten ids allowed as destinations (inside the district boundary); None = all.
        self.kindergarten_ids: Optional[set] = None

    def select(
        self,
        curr_node: int,
        curr_zone: str,
        intent: str,
        hour: float,
        rng: random.Random,
        max_candidates: int = 3,
    ) -> List[dict]:
        hr_i = int(hour) % 24
        key = (curr_node, intent, hr_i)
        orig_c = self.node_campus[curr_node]
        buckets = self._cache.get(key)
        if buckets is None:
            open_pois = self.graph.open_pois_for_intent(intent, hr_i + 0.5)
            if intent == "kindergarten" and self.kindergarten_ids is not None:
                # Daycares outside the district boundary are out of model scope (Ariel Noyman,
                # 2026-12-03: no simulation of activities near the boundary, e.g. school drop offs).
                open_pois = [p for p in open_pois if str(p["id"]) in self.kindergarten_ids]
            if not open_pois and intent != "rest":
                open_pois = self.graph.open_pois_for_intent("rest", hr_i + 0.5)
            ax = self.graph.node_x_l[curr_node]
            ay = self.graph.node_y_l[curr_node]

            local_p: List[Tuple[float, dict]] = []
            cross_p: List[Tuple[float, dict]] = []
            infill_p: List[Tuple[float, dict]] = []
            prom_p: List[Tuple[float, dict]] = []
            all_p: List[Tuple[float, dict]] = []

            for p in open_pois:
                d = math.hypot(float(p["x"]) - ax, float(p["y"]) - ay)
                all_p.append((d, p))
                if d > 1350.0:
                    continue
                pc = self.poi_campus.get(str(p["id"]), "surround")
                pkind = str(p.get("kind", ""))
                if pc == orig_c:
                    # For coffee breaks, prefer actual cafes slightly over bare plazas if close by
                    kind_bonus = -120.0 if (intent == "coffee" and pkind == "cafe") else 0.0
                    local_p.append((d + kind_bonus, p))
                else:
                    gated = self.is_gated(orig_c, pc)
                    # Realistic institutional & corridor separation penalties
                    if pc == "soroka":
                        # Internal hospital dining is rarely a destination for non-hospital agents
                        eff_d = d + 620.0
                    elif pc in ENCLOSED_CAMPUSES:
                        eff_d = d + (420.0 if gated else 220.0)
                    elif pc == "promenade" and not gated:
                        eff_d = d - 100.0
                    elif pc in ("north_res", "train_hub") and p.get("is_infill"):
                        eff_d = d - 70.0
                    else:
                        eff_d = d + (90.0 if gated else 0.0)
                    cross_p.append((eff_d, p))

                if p.get("is_infill") and pc != orig_c and pc != "soroka" and d <= 1150.0:
                    infill_p.append((d + (180.0 if self.is_gated(orig_c, pc) else 0.0), p))
                if pc == "promenade" and d <= 950.0 and not self.is_gated(orig_c, "promenade"):
                    prom_p.append((d, p))

            local_p.sort(key=lambda x: x[0])
            cross_p.sort(key=lambda x: x[0])
            infill_p.sort(key=lambda x: x[0])
            prom_p.sort(key=lambda x: x[0])
            all_p.sort(key=lambda x: x[0])

            buckets = (
                [p for _, p in local_p[:8]],
                [p for _, p in prom_p[:3]],
                [p for _, p in infill_p[:4]],
                [p for _, p in cross_p[:6]],
                [p for _, p in all_p[:6]],
            )
            self._cache[key] = buckets

        local_l, prom_l, infill_l, cross_l, all_l = buckets
        if not all_l:
            return []
        if len(all_l) <= max_candidates:
            return list(all_l)

        selected: List[dict] = []
        seen_ids: set[str] = set()

        def _add(p: dict) -> None:
            pid = str(p["id"])
            if pid not in seen_ids and len(selected) < max_candidates:
                seen_ids.add(pid)
                selected.append(p)

        def _add_complementary_local() -> None:
            if len(local_l) < 2 or len(selected) >= max_candidates:
                return
            first = local_l[0]
            first_kind = str(first.get("kind", ""))
            first_price = str(first.get("price_tier", "mid"))
            # 1) Distinct venue kind AND budget/low-price (e.g. BGU Cafeteria vs BGU Restaurant)
            if first_price != "low":
                for cand in local_l[1:]:
                    if str(cand.get("kind", "")) != first_kind and str(cand.get("price_tier", "mid")) == "low":
                        _add(cand)
                        return
            # 2) Distinct venue kind (keeps UI labels distinct and choices meaningful)
            for cand in local_l[1:]:
                if str(cand.get("kind", "")) != first_kind:
                    _add(cand)
                    return
            # 3) Budget/low-price option of same kind
            if first_price != "low":
                for cand in local_l[1:]:
                    if str(cand.get("price_tier", "mid")) == "low":
                        _add(cand)
                        return
            _add(local_l[1])

        is_evening_outing = intent in ("dinner", "evening_leisure", "errand")

        if is_evening_outing:
            # Post-work / evening outings compare local options against shared public promenade & mixed-use hubs
            if local_l:
                _add(local_l[0])
            if prom_l and orig_c in ("soroka", "bgu_main", "neighb_bd", "neighb_g"):
                _add(prom_l[0])
            if infill_l and orig_c in (
                "gavyam",
                "bgu_main",
                "bgu_north",
                "north_res",
                "train_hub",
                "east_idf",
                "neighb_bd",
                "surround",
            ):
                _add(infill_l[0])
            if orig_c in ENCLOSED_CAMPUSES and len(selected) < max_candidates:
                _add_complementary_local()
        else:
            # Daytime breaks (lunch/coffee/rest): offer up to 2 diverse on-campus options + at most 1 outside/shared option
            if local_l:
                _add(local_l[0])
                if orig_c in ENCLOSED_CAMPUSES:
                    _add_complementary_local()
            if prom_l and orig_c in ("soroka", "bgu_main", "neighb_bd", "neighb_g"):
                _add(prom_l[0])
            if infill_l and orig_c in (
                "gavyam",
                "bgu_main",
                "bgu_north",
                "north_res",
                "train_hub",
                "east_idf",
                "surround",
            ):
                _add(infill_l[0])

        for p in cross_l:
            if len(selected) >= max_candidates:
                break
            _add(p)
        for p in local_l:
            if len(selected) >= max_candidates:
                break
            _add(p)
        for p in all_l:
            if len(selected) >= max_candidates:
                break
            _add(p)

        return selected


def _build_route_options(
    graph: RoadGraph,
    routes: List[Route],
    walk_speed_mps: float,
    congested_map: Dict[int, Tuple[float, float]],
    hour: float,
) -> Tuple[List[dict], Dict[str, Route], bool]:
    """Evaluate live candidate routes (O(1) fast path), prune dominated options."""
    raw_opts: List[Tuple[dict, Route]] = []
    used_ids: set[str] = set()
    labels_map = {
        "fastest": "Direct fastest route",
        "shadiest": "Shaded corridor route",
        "promenade": "Shaded promenade / uncrowded route",
    }

    for idx, r in enumerate(routes[:3]):
        rid = r.route_kind if r.route_kind not in used_ids else f"route_{idx + 1}"
        used_ids.add(rid)
        live = graph.evaluate_route_live(r, walk_speed_mps, congested_map=congested_map)
        lbl = labels_map.get(rid, f"Route {idx + 1}")
        if r.has_promenade:
            lbl = "Ben-Gurion Shaded Promenade"
        elif r.has_bridge and rid == "fastest":
            lbl = "Direct bridge crossing"
        raw_opts.append(
            (
                {
                    "id": rid,
                    "label": lbl,
                    "walk_min": live["walk_min"],
                    "shade_pct": live["shade_pct"],
                    "crowd_level": live["crowd_level"],
                    "crossing_delay_min": live["delay_min"],
                    "is_promenade": bool(r.has_promenade),
                },
                r,
            )
        )

    kept: List[Tuple[dict, Route]] = []
    for o, r in raw_opts:
        redundant = False
        for prev_o, _ in kept:
            if (
                o["walk_min"] >= prev_o["walk_min"] + 0.4
                and o["shade_pct"] <= prev_o["shade_pct"] + 2
                and o["crossing_delay_min"] >= prev_o["crossing_delay_min"] - 0.1
                and (not o["is_promenade"] or prev_o["is_promenade"])
            ):
                redundant = True
                break
            if (
                len(kept) >= 2
                and abs(o["shade_pct"] - prev_o["shade_pct"]) < 14
                and abs(o["walk_min"] - prev_o["walk_min"]) < 1.5
                and o["is_promenade"] == prev_o["is_promenade"]
            ):
                redundant = True
                break
        if not redundant:
            kept.append((o, r))

    opts = [o for o, _ in kept]
    by_id = {o["id"]: r for o, r in kept}

    if len(opts) < 2:
        return opts, by_id, False

    shades = [o["shade_pct"] for o in opts]
    walks = [o["walk_min"] for o in opts]
    delays = [o["crossing_delay_min"] for o in opts]
    proms = [o["is_promenade"] for o in opts]
    is_sunny = 8.5 <= hour <= 18.5

    meaningful = (
        (is_sunny and (max(shades) - min(shades) >= 15))
        or (max(walks) - min(walks) >= 1.5)
        or (max(delays) - min(delays) >= 0.45)
        or (any(proms) and not all(proms))
    )
    return opts, by_id, meaningful


def _build_timeline_decisions(
    agent_conversations: Dict[str, List[List[int]]],
    role_idx_arr: np.ndarray,
    origin_idx_arr: np.ndarray,
    target_total: int = 1560,
) -> List[List[int]]:
    """Build a balanced 24-hour chronological decision stream for the V4 Analytics view.

    Every entry belongs to a visualized agent (`pid < N_vis`) so clicking
    `Track on Map ->` in the Analytics view ALWAYS jumps directly to a tracked
    3D agent with their full conversation card!

    Tuple format: [t, pid, role_idx, origin_idx, tpl_idx, x_dm, y_dm, cat_idx, chosen_idx, cached_flag]
    """
    by_hour_live: List[List[List[int]]] = [[] for _ in range(24)]
    by_hour_cached: List[List[List[int]]] = [[] for _ in range(24)]

    for pid_s, steps in agent_conversations.items():
        pid = int(pid_s)
        r_i = int(role_idx_arr[pid])
        o_i = int(origin_idx_arr[pid])
        for st in steps:
            t = int(st[0])
            hr = max(0, min(23, t // 3600))
            row = [t, pid, r_i, o_i, int(st[1]), int(st[2]), int(st[3]), int(st[4]), int(st[5]), int(st[6])]
            if st[6] == 0:
                by_hour_live[hr].append(row)
            else:
                by_hour_cached[hr].append(row)

    # Distribute target budget across 24 hours (guaranteed representation in every active hour)
    out: List[List[int]] = []
    base_per_hr = max(25, target_total // 24)
    leftover_live: List[List[int]] = []
    leftover_cached: List[List[int]] = []

    for hr in range(24):
        live = by_hour_live[hr]
        cached = by_hour_cached[hr]
        # Prioritize featured agents (pid < 8) + diverse templates across the hour
        live.sort(key=lambda x: (0 if x[1] < 8 else 1, x[4], x[0]))
        cached.sort(key=lambda x: (0 if x[1] < 8 else 1, x[4], x[0]))

        live_quota = int(base_per_hr * 0.65)
        if len(live) <= live_quota:
            picked_l = live
            rem_l: List[List[int]] = []
        else:
            stride = max(1, len(live) // live_quota)
            picked_l = live[::stride][:live_quota]
            picked_set = {id(x) for x in picked_l}
            rem_l = [x for x in live if id(x) not in picked_set]

        cached_quota = max(0, base_per_hr - len(picked_l))
        if len(cached) <= cached_quota:
            picked_c = cached
            rem_c: List[List[int]] = []
        else:
            stride = max(1, len(cached) // max(1, cached_quota))
            picked_c = cached[::stride][:cached_quota]
            picked_set = {id(x) for x in picked_c}
            rem_c = [x for x in cached if id(x) not in picked_set]

        out.extend(picked_l)
        out.extend(picked_c)
        leftover_live.extend(rem_l)
        leftover_cached.extend(rem_c)

    # Top up to target_total cleanly from remaining live then cached draws
    if len(out) < target_total and leftover_live:
        need = target_total - len(out)
        leftover_live.sort(key=lambda x: x[0])
        stride = max(1, len(leftover_live) // need)
        out.extend(leftover_live[::stride][:need])
    if len(out) < target_total and leftover_cached:
        need = target_total - len(out)
        leftover_cached.sort(key=lambda x: x[0])
        stride = max(1, len(leftover_cached) // need)
        out.extend(leftover_cached[::stride][:need])

    out.sort(key=lambda x: (x[0], x[1]))
    return out[:target_total]


def run_scenario(
    *,
    scenario_id: str,
    world_path: Path,
    out_dir: Path,
    engine: str = "mock",
    endpoint: str = DEFAULT_ENDPOINT,
    base_population: Optional[int] = None,
    infill_bonus: Optional[int] = None,
    pop_spec: Optional[dict] = None,
    visual_sample_size: Optional[int] = 4000,
    seed: int = 42,
    step_s: int = 10,
    max_replay_events: int = 700,
    allow_fallback: bool = False,
    use_qgis_density: bool = False,
    qgis_pop_path: Optional[Path] = None,
    verbose: bool = True,
) -> dict:
    """Execute one full 24-hour real-scale scenario simulation and save all V4 outputs."""
    t_wall_start = time.perf_counter()

    with world_path.open("r", encoding="utf-8") as fh:
        world = json.load(fh)

    graph = RoadGraph(world)
    agents, n_vis, baseline_origin_counts = generate_population(
        world=world,
        graph=graph,
        base_population=base_population,
        infill_bonus=infill_bonus,
        seed=seed,
        pop_spec=pop_spec,
        visual_sample_size=visual_sample_size,
        use_qgis_density=use_qgis_density,
        qgis_pop_path=qgis_pop_path,
    )
    N = len(agents)
    n_edges = graph.n_edges
    graph.set_population_scale(N)
    visual_scale_factor = round(N / max(1, n_vis), 2)

    # Quantize activity start times onto 30s batch boundaries for dense shared-state H2O batches
    starts_by_tick: Dict[int, List[Tuple[int, int]]] = defaultdict(list)
    for spec in agents:
        pid = spec.pid
        for act_idx, act in enumerate(spec.schedule):
            snapped_t = (act.start_t // FRAME_INTERVAL_S) * FRAME_INTERVAL_S
            act.start_t = min(SIM_DURATION_S - step_s, max(0, snapped_t))
            starts_by_tick[act.start_t // step_s].append((pid, act_idx))

    run_out_dir = out_dir / scenario_id
    run_out_dir.mkdir(parents=True, exist_ok=True)
    calls_path = run_out_dir / "calls.jsonl"

    agent_rngs = [random.Random(seed * 1000003 + spec.pid * 97 + 13) for spec in agents]

    # People-in-district occupancy (full population). An agent counts as in the district when
    # the node it last reached lies inside the official district boundary, whatever its origin,
    # except at its own home anchor: live-work homes are in the district by definition, while
    # the home anchors of every other origin (rail/road portals, Neighborhood B homes) stand
    # for homes outside the district.
    node_in_district, in_district_method = _build_node_in_district_mask(graph, world, world_path)
    home_node_arr = np.array([spec.home_node for spec in agents], dtype=np.int32)
    is_live_work_arr = np.array([spec.is_live_work for spec in agents], dtype=bool)
    in_district_sum_48 = np.zeros(48, dtype=np.int64)
    in_district_out_sum_48 = np.zeros(48, dtype=np.int64)
    in_district_frames_48 = np.zeros(48, dtype=np.int32)

    # Portal x hour flows (aggregates only). Inbound = a trip that starts at an agent's own home
    # anchor when that anchor is a portal node (entering the modeled area there); outbound = a trip
    # that ends at that portal home anchor. Agents whose home is a modeled building (live-work,
    # ~70 % of Neighborhood B) never use a portal and are not counted.
    portal_ids = [str(p["id"]) for p in world.get("portals", ())]
    portal_node_to_idx = {int(p["node_id"]): i for i, p in enumerate(world.get("portals", ()))}
    portal_in = np.zeros((len(portal_ids), 24), dtype=np.int64)
    portal_out = np.zeros((len(portal_ids), 24), dtype=np.int64)

    # Vectorized Tier-0 agent state arrays (ALL N_real agents!)
    state = np.array([spec.initial_state for spec in agents], dtype=np.int8)
    role_idx = np.array([spec.role_idx for spec in agents], dtype=np.int8)
    origin_idx = np.array([spec.origin_idx for spec in agents], dtype=np.int8)
    walk_speed = np.array([spec.walk_speed_mps for spec in agents], dtype=np.float64)
    heat_sens = np.array([spec.heat_sensitivity for spec in agents], dtype=np.float64)
    social_prop = np.array([spec.social_propensity for spec in agents], dtype=np.float64)

    curr_node = np.array([spec.initial_node for spec in agents], dtype=np.int32)
    pos_x = graph.node_x[curr_node].copy()
    pos_y = graph.node_y[curr_node].copy()

    curr_edge = np.full(N, -1, dtype=np.int32)
    curr_dir = np.ones(N, dtype=bool)
    edge_dist = np.zeros(N, dtype=np.float64)
    route_step = np.zeros(N, dtype=np.int32)

    timer_s = np.zeros(N, dtype=np.float64)
    resume_mode = np.zeros(N, dtype=np.int8)
    paused_prev_state = np.full(N, STATE_INDOOR, dtype=np.int8)

    # Cooldowns & debounce trackers
    stop_cooldown_t = np.full(N, -9999, dtype=np.int32)
    enc_cooldown_t = np.full(N, -9999, dtype=np.int32)
    barrier_cooldown_t = np.full(N, -9999, dtype=np.int32)
    last_bs_cross_t = np.full(N, -9999, dtype=np.int32)
    last_rail_cross_t = np.full(N, -9999, dtype=np.int32)
    barrier_checked_edge = np.full(N, -1, dtype=np.int32)
    trip_stopped_once = np.zeros(N, dtype=bool)
    had_encounter_today = np.zeros(N, dtype=bool)

    # Fast scalar lists for hot inner loops
    role_idx_l: List[int] = role_idx.tolist()
    walk_speed_l: List[float] = walk_speed.tolist()
    heat_sens_l: List[float] = heat_sens.tolist()
    social_prop_l: List[float] = social_prop.tolist()

    agent_routes: List[Optional[Route]] = [None] * N
    curr_act: List[Optional[ScheduledActivity]] = [None] * N
    curr_target_node: List[int] = [spec.initial_node for spec in agents]
    curr_target_poi: List[Optional[str]] = [None] * N
    curr_discretionary: List[bool] = [False] * N
    curr_urgency: List[str] = ["med"] * N

    # Analytics accumulators (aggregated over 100% of N_real agents!)
    edge_hourly_flow = np.zeros((n_edges, 24), dtype=np.int32)
    edge_total_delay_s = np.zeros(n_edges, dtype=np.float64)
    edge_traversals = np.zeros(n_edges, dtype=np.int32)

    hourly_outdoor_sum = np.zeros(24, dtype=np.int64)
    hourly_outdoor_max = np.zeros(24, dtype=np.int32)
    hourly_outdoor_frames = np.zeros(24, dtype=np.int32)
    hourly_bs_cross = np.zeros(24, dtype=np.int32)
    # Rail-bridge crossings (any rail_crossing edge: Double Helix / Mexico bridge, plus the new S3
    # crossings). Until v3 these were reported as "bgu_gavyam_crossings", which was mislabeled.
    hourly_rail_cross = np.zeros(24, dtype=np.int32)
    # True BGU <-> Gav-Yam flows: trips whose origin and destination macro zones are BGU and Gav-Yam
    # (either direction), same zoning as summary["zone_flows"].
    hourly_bg_cross = np.zeros(24, dtype=np.int32)
    hourly_poi_visits = np.zeros(24, dtype=np.int32)
    hourly_encounters = np.zeros(24, dtype=np.int32)
    hourly_cc_encounters = np.zeros(24, dtype=np.int32)
    hourly_shade_dist = np.zeros(24, dtype=np.float64)
    hourly_walk_dist = np.zeros(24, dtype=np.float64)
    hourly_delay_sum = np.zeros(24, dtype=np.float64)
    hourly_delay_trips = np.zeros(24, dtype=np.int32)
    hourly_ext_arr = np.zeros(24, dtype=np.int32)
    hourly_ext_dep = np.zeros(24, dtype=np.int32)

    arch_trips = np.zeros(6, dtype=np.int32)
    arch_walk_m = np.zeros(6, dtype=np.float64)
    arch_shade_m = np.zeros(6, dtype=np.float64)
    arch_delay_s = np.zeros(6, dtype=np.float64)
    arch_poi_visits = np.zeros(6, dtype=np.int32)
    arch_bs_cross = np.zeros(6, dtype=np.int32)
    arch_bg_cross = np.zeros(6, dtype=np.int32)
    arch_rail_cross = np.zeros(6, dtype=np.int32)
    arch_cc_enc = np.zeros(6, dtype=np.int32)

    enc_matrix = np.zeros((6, 6), dtype=np.int32)
    zone_flow_matrix = np.zeros((len(FLOW_ZONES), len(FLOW_ZONES)), dtype=np.int32)
    poi_visits_by_id: Counter[str] = Counter()
    poi_visits_by_kind: Counter[str] = Counter()
    infill_poi_visits = 0

    daily_rail_commute_trips = 0
    daily_car_bus_commute_trips = 0
    local_resident_trips = 0
    post_work_ext_total = 0
    post_work_ext_stay = 0
    post_work_lw_total = 0
    post_work_lw_stay = 0

    # Full per-agent chronological conversations ONLY for the stratified visual sample (pids 0..n_vis-1)
    agent_conversations: Dict[str, List[List[int]]] = defaultdict(list)

    # Stay points aggregator (aggregated over 100% of N_real agents!)
    stay_agg: Dict[str, List[Any]] = {}
    stay_poi_grid: Dict[Tuple[int, int], List[dict]] = defaultdict(list)
    for p in graph.pois:
        if str(p["kind"]) in POI_KIND_TO_STAY_KIND:
            stay_poi_grid[(int(float(p["x"]) // 55.0), int(float(p["y"]) // 55.0))].append(p)

    frames: List[List[List[int]]] = []
    encounter_sparks: List[List[int]] = []
    MAX_SPARKS = 5500

    # Pre-fetch graph Python lists & NumPy views for hot loops
    edge_len = graph.edge_len
    edge_shade = graph.edge_shade
    edge_len_l = graph.edge_len_l
    edge_shade_l = graph.edge_shade_l
    edge_friction_l = graph.edge_friction_l
    edge_area_l = graph.edge_area_l
    edge_u_l = graph.edge_u_l
    edge_v_l = graph.edge_v_l
    edge_is_bs_l = graph.edge_is_bs_l
    edge_is_rail_l = graph.edge_is_rail_l
    edge_is_prom_l = graph.edge_is_prom_l
    edge_is_bridge_l = graph.edge_is_bridge_l
    edge_corridor_tag = graph.edge_corridor_tag
    node_x = graph.node_x
    node_y = graph.node_y
    node_x_l = graph.node_x_l
    node_y_l = graph.node_y_l
    node_zone = graph.node_zone
    node_gate_delay_l = graph.node_gate_delay_l
    node_nearby_pois = graph.node_nearby_pois
    pois_list = graph.pois
    poi_by_id = graph.poi_by_id
    has_infill_world = any(p.get("is_infill") for p in pois_list)
    has_kinder_world = bool(graph.pois_by_kind.get("kindergarten"))
    node_macro_zone = _build_node_macro_zones(world, graph, has_infill=has_infill_world)

    mean_bs_friction = float(np.mean(graph.edge_friction[graph.edge_is_bgu_soroka])) if np.any(graph.edge_is_bgu_soroka) else 0.0
    mean_rail_friction = float(np.mean(graph.edge_friction[graph.edge_is_rail])) if np.any(graph.edge_is_rail) else 0.0

    # Precompute O(1) walkable evening dining & errand counts per node (eliminates N*P scan!)
    node_evening_counts: List[Tuple[int, int]] = [(0, 0)] * graph.n_nodes
    eve_pois = [
        (float(p["x"]), float(p["y"]), str(p["kind"]), str(p.get("zone", "")))
        for p in pois_list
        if str(p["kind"]) in ("cafe", "restaurant", "supermarket", "shop")
        and float(p.get("close_hour", 21.0)) >= 20.5
    ]
    r2_eve = 350.0 * 350.0
    open_blvd = mean_bs_friction < 1.0
    for nid in range(graph.n_nodes):
        nx_v = node_x_l[nid]
        ny_v = node_y_l[nid]
        nz_v = node_zone[nid]
        dc = 0
        ec = 0
        for px_v, py_v, pk_v, pz_v in eve_pois:
            if (px_v - nx_v) ** 2 + (py_v - ny_v) ** 2 > r2_eve:
                continue
            if not has_infill_world and pz_v != nz_v and not (open_blvd and pz_v == "ben_gurion_blvd"):
                continue
            if pk_v in ("cafe", "restaurant"):
                dc += 1
            else:
                ec += 1
        node_evening_counts[nid] = (dc, ec)

    is_campus_gated = _build_campus_barrier_checker(world)
    world_zones = world.get("zones") or None
    node_campus: List[str] = [
        resolve_campus_area(node_zone[nid], node_x_l[nid], node_y_l[nid], zones=world_zones)
        for nid in range(graph.n_nodes)
    ]
    poi_campus: Dict[str, str] = {
        str(p["id"]): resolve_campus_area(
            str(p.get("zone", "district_surround")),
            float(p["x"]),
            float(p["y"]),
            is_infill=bool(p.get("is_infill", False)),
            zones=world_zones,
        )
        for p in pois_list
    }
    dest_cache = _DestCandidateCache(graph, node_campus, poi_campus, is_campus_gated)
    _boundary = district_boundary_for_world(world, world_path)
    if _boundary:
        dest_cache.kindergarten_ids = {
            str(p["id"])
            for p in graph.pois_by_kind.get("kindergarten", ())
            if point_in_polygon(float(p["x"]), float(p["y"]), _boundary)
        }
    width_m = graph.width_m
    height_m = graph.height_m
    crowd_mod_d = graph.crowd_mod_density
    crowd_high_d = graph.crowd_high_density
    bridge_trig_d = graph.bridge_crowd_trigger

    def _crowd_lvl(dens: float) -> str:
        if dens >= crowd_high_d:
            return "high"
        if dens >= crowd_mod_d:
            return "med"
        return "low"

    def _log_conv(req: DecisionRequest, res: DecisionResult) -> None:
        if req.pid >= n_vis:
            return
        cx = width_m if req.x > width_m else (0.0 if req.x < 0.0 else req.x)
        cy = height_m if req.y > height_m else (0.0 if req.y < 0.0 else req.y)
        agent_conversations[str(req.pid)].append(
            [
                int(round(req.sim_t)),
                int(res.tpl_idx),
                int(round(cx * QUANT_SCALE)),
                int(round(cy * QUANT_SCALE)),
                int(res.cat_idx),
                int(res.chosen_idx),
                1 if res.cached else 0,
            ]
        )

    def _add_stay_entry(
        key: str,
        xm: float,
        ym: float,
        kind_str: str,
        label: str,
        hour_i: int,
        dwell_min: float = 0.0,
        meetings: int = 0,
        visits: int = 0,
    ) -> None:
        entry = stay_agg.get(key)
        if entry is None:
            cx = width_m if xm > width_m else (0.0 if xm < 0.0 else xm)
            cy = height_m if ym > height_m else (0.0 if ym < 0.0 else ym)
            kidx = STAY_KIND_TO_IDX.get(kind_str, STAY_KIND_TO_IDX["encounter_hub"])
            entry = [cx, cy, 0.0, 0, 0, 0.0, 0.0, 0.0, kidx, label]
            stay_agg[key] = entry
        if dwell_min > 0.0:
            entry[2] += dwell_min
            if 7 <= hour_i <= 10:
                entry[5] += dwell_min
            elif 11 <= hour_i <= 15:
                entry[6] += dwell_min
            elif 18 <= hour_i <= 23:
                entry[7] += dwell_min
        if meetings > 0:
            entry[3] += meetings
        if visits > 0:
            entry[4] += visits

    def _record_stay_meeting(mx: float, my: float, zone: str, is_prom: bool, hour_i: int, chat_min: float) -> None:
        gx = int(mx // 55.0)
        gy = int(my // 55.0)
        best_p: Optional[dict] = None
        best_d2 = 3025.0
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for p in stay_poi_grid.get((gx + dx, gy + dy), ()):
                    d2 = (float(p["x"]) - mx) ** 2 + (float(p["y"]) - my) ** 2
                    if d2 < best_d2:
                        best_d2 = d2
                        best_p = p
        if best_p is not None:
            sk = POI_KIND_TO_STAY_KIND.get(str(best_p["kind"]), "shaded_plaza")
            _add_stay_entry(
                f"poi:{best_p['id']}",
                float(best_p["x"]),
                float(best_p["y"]),
                sk,
                str(best_p.get("name", sk)),
                hour_i,
                dwell_min=chat_min,
                meetings=1,
            )
            return

        hx = int(mx // 50.0)
        hy = int(my // 50.0)
        kind_s = "promenade" if is_prom else "encounter_hub"
        lbl = "Ben-Gurion Shaded Promenade" if is_prom else ZONE_HUB_LABELS.get(zone, "District Meeting Hub")
        _add_stay_entry(
            f"hub:{kind_s}:{hx}:{hy}",
            hx * 50.0 + 25.0,
            hy * 50.0 + 25.0,
            kind_s,
            lbl,
            hour_i,
            dwell_min=chat_min,
            meetings=1,
        )

    def _record_poi_visit(pid: int, poi_id: Optional[str], hour_i: int, dwell_s: float = 0.0) -> None:
        nonlocal infill_poi_visits
        if not poi_id:
            return
        poi = poi_by_id.get(poi_id)
        if poi is None:
            return
        r = role_idx_l[pid]
        pkind = str(poi["kind"])
        hourly_poi_visits[hour_i] += 1
        arch_poi_visits[r] += 1
        poi_visits_by_id[poi_id] += 1
        poi_visits_by_kind[pkind] += 1
        if poi.get("is_infill"):
            infill_poi_visits += 1

        sk = POI_KIND_TO_STAY_KIND.get(pkind)
        if sk is not None:
            _add_stay_entry(
                f"poi:{poi_id}",
                float(poi["x"]),
                float(poi["y"]),
                sk,
                str(poi.get("name", pkind)),
                hour_i,
                dwell_min=max(2.0, dwell_s / 60.0),
                visits=1,
            )

    def _record_edge_entry(pid: int, eid: int, hour_i: int, sim_t: int) -> None:
        edge_hourly_flow[eid, hour_i] += 1
        edge_traversals[eid] += 1
        if edge_is_bs_l[eid] and sim_t - int(last_bs_cross_t[pid]) >= 120:
            last_bs_cross_t[pid] = sim_t
            hourly_bs_cross[hour_i] += 1
            arch_bs_cross[role_idx_l[pid]] += 1
        if edge_is_rail_l[eid] and sim_t - int(last_rail_cross_t[pid]) >= 120:
            last_rail_cross_t[pid] = sim_t
            hourly_rail_cross[hour_i] += 1
            arch_rail_cross[role_idx_l[pid]] += 1

    def _finish_trip_arrival(pid: int, hour_i: int) -> None:
        act = curr_act[pid]
        poi_id = curr_target_poi[pid]
        agent_routes[pid] = None
        curr_edge[pid] = -1
        edge_dist[pid] = 0.0
        cn = int(curr_node[pid])
        pos_x[pid] = node_x_l[cn]
        pos_y[pid] = node_y_l[cn]
        if cn == int(home_node_arr[pid]) and act is not None and act.target_node == cn:
            pi = portal_node_to_idx.get(cn)
            if pi is not None:
                portal_out[pi, hour_i] += 1

        poi = poi_by_id.get(poi_id) if poi_id else None
        pkind = str(poi["kind"]) if poi else ""

        dwell_vis_s = 0.0
        if act is None:
            state[pid] = STATE_INDOOR
            timer_s[pid] = 0.0
        elif pkind in ("train_station", "bus_stop") and act.activity_kind in ("commute_out", "commute_in"):
            state[pid] = STATE_TRANSIT
            dwell_vis_s = min(300.0, float(act.dwell_s))
            timer_s[pid] = dwell_vis_s
            resume_mode[pid] = 0
        elif act.is_outdoor_dwell or pkind in ("shaded_plaza", "cafe", "restaurant", "kindergarten"):
            state[pid] = STATE_DWELLING_POI
            if hour_i >= 18 and pkind in ("shaded_plaza", "restaurant", "cafe"):
                max_out_s = 2520.0 if (poi and (poi.get("is_infill") or poi.get("zone") == "ben_gurion_blvd")) else 1680.0
            elif pkind in ("shaded_plaza", "restaurant", "cafe"):
                max_out_s = 780.0
            else:
                max_out_s = 480.0
            dwell_vis_s = min(max_out_s, float(act.dwell_s))
            timer_s[pid] = dwell_vis_s
            resume_mode[pid] = 0
        else:
            state[pid] = STATE_INDOOR
            timer_s[pid] = 0.0

        if poi_id:
            _record_poi_visit(pid, poi_id, hour_i, dwell_s=max(dwell_vis_s, float(act.dwell_s) * 0.4 if act else 300.0))
            if poi is not None:
                pos_x[pid] = 0.5 * (pos_x[pid] + float(poi["x"]))
                pos_y[pid] = 0.5 * (pos_y[pid] + float(poi["y"]))

    def _begin_walking_route(pid: int, route: Optional[Route], hour_i: int, sim_t: int) -> None:
        nonlocal daily_rail_commute_trips, daily_car_bus_commute_trips, local_resident_trips
        spec = agents[pid]
        r = role_idx_l[pid]
        arch_trips[r] += 1
        hourly_delay_trips[hour_i] += 1
        trip_stopped_once[pid] = False
        barrier_checked_edge[pid] = -1

        ob = spec.origin_bucket
        if ob == "district_live_work" or ob == "adjacent_neighborhood_b":
            local_resident_trips += 1

        src_n = int(curr_node[pid])
        dst_n = curr_target_node[pid]
        if src_n != dst_n and src_n == spec.home_node:
            pi = portal_node_to_idx.get(src_n)
            if pi is not None:
                portal_in[pi, hour_i] += 1
        if src_n != dst_n:
            mz_src = node_macro_zone[src_n]
            mz_dst = node_macro_zone[dst_n]
            zone_flow_matrix[mz_src, mz_dst] += 1
            if (mz_src == 1 and mz_dst == 2) or (mz_src == 2 and mz_dst == 1):
                hourly_bg_cross[hour_i] += 1
                arch_bg_cross[r] += 1
            if ob == "center_israel_train" or ob == "greater_beersheba_commuter":
                if src_n == spec.home_node:
                    hourly_ext_arr[hour_i] += 1
                    if ob == "center_israel_train":
                        daily_rail_commute_trips += 1
                    else:
                        daily_car_bus_commute_trips += 1
                elif dst_n == spec.home_node:
                    hourly_ext_dep[hour_i] += 1
                    if ob == "center_israel_train":
                        daily_rail_commute_trips += 1
                    else:
                        daily_car_bus_commute_trips += 1

        if route is None or not route.edges:
            _finish_trip_arrival(pid, hour_i)
            return

        agent_routes[pid] = route
        route_step[pid] = 0
        e0 = route.edges[0]
        curr_edge[pid] = e0
        curr_dir[pid] = route.dirs[0]
        edge_dist[pid] = 0.0
        state[pid] = STATE_WALKING
        pos_x[pid] = node_x_l[src_n]
        pos_y[pid] = node_y_l[src_n]
        _record_edge_entry(pid, e0, hour_i, sim_t)

    def _schedule_delayed_return(pid: int, return_t: int) -> None:
        spec = agents[pid]
        snapped = (return_t // FRAME_INTERVAL_S) * FRAME_INTERVAL_S
        if snapped >= SIM_DURATION_S - 120:
            return
        ret_act = ScheduledActivity(
            start_t=snapped,
            activity_kind="commute_out",
            intent=None,
            target_node=spec.home_node,
            target_poi_id=None,
            dwell_s=600,
            is_outdoor_dwell=(spec.origin_bucket == "center_israel_train"),
            urgency="low",
        )
        new_idx = len(spec.schedule)
        spec.schedule.append(ret_act)
        starts_by_tick[snapped // step_s].append((pid, new_idx))

    edge_counts = np.zeros(n_edges, dtype=np.int32)
    congested_map: Dict[int, Tuple[float, float]] = {}
    total_ticks = SIM_DURATION_S // step_s  # 8640

    with DecisionEngine(
        engine=engine,
        endpoint=endpoint,
        scenario_id=scenario_id,
        calls_log_path=calls_path,
        seed=seed,
        allow_fallback=allow_fallback,
        max_replay_events=max_replay_events,
    ) as de:
        for tick in range(total_ticks):
            sim_t = tick * step_s
            hour = sim_t / 3600.0
            hour_i = sim_t // 3600
            is_frame_tick = (sim_t % FRAME_INTERVAL_S) == 0

            # ----------------------------------------------------------
            # 1. Countdown timers
            # ----------------------------------------------------------
            timed_mask = (state >= STATE_WAITING_GATE) & (state <= STATE_ENCOUNTER)
            if np.any(timed_mask):
                timer_s[timed_mask] -= step_s
                expired_pids = np.flatnonzero(timed_mask & (timer_s <= 0.0))
                for pid in expired_pids.tolist():
                    mode = int(resume_mode[pid])
                    if mode == 0:
                        state[pid] = STATE_INDOOR
                        timer_s[pid] = 0.0
                    elif mode == 1:
                        prev = int(paused_prev_state[pid])
                        if prev == STATE_WALKING and agent_routes[pid] is not None:
                            state[pid] = STATE_WALKING
                        elif prev in (STATE_DWELLING_POI, STATE_TRANSIT):
                            state[pid] = prev
                            timer_s[pid] = 300.0
                            resume_mode[pid] = 0
                        else:
                            state[pid] = STATE_INDOOR
                    elif mode == 2:
                        rt = agent_routes[pid]
                        ridx = int(route_step[pid])
                        if rt is not None and ridx < len(rt.edges):
                            eid = rt.edges[ridx]
                            curr_edge[pid] = eid
                            curr_dir[pid] = rt.dirs[ridx]
                            edge_dist[pid] = 0.0
                            state[pid] = STATE_WALKING
                            _record_edge_entry(pid, eid, hour_i, sim_t)
                        else:
                            _finish_trip_arrival(pid, hour_i)

            # ----------------------------------------------------------
            # 2. Vectorized Tier-0 walking movement + live HCM crowding
            # ----------------------------------------------------------
            walking_pids = np.flatnonzero(state == STATE_WALKING)
            edge_counts.fill(0)
            barrier_reqs: List[DecisionRequest] = []
            barrier_meta: List[Tuple[int, int, Optional[Route], float]] = []
            stop_reqs: List[DecisionRequest] = []
            stop_meta: List[Tuple[int, dict]] = []

            if len(walking_pids) > 0:
                w_edges = curr_edge[walking_pids]
                np.add.at(edge_counts, w_edges, 1)
                speed_factors = graph.edge_speed_factor(edge_counts)
                congested_map = graph.build_congested_edge_map(edge_counts)
                w_factors = speed_factors[w_edges]
                step_m = walk_speed[walking_pids] * w_factors * step_s

                w_shades = edge_shade[w_edges]
                hourly_walk_dist[hour_i] += float(np.sum(step_m))
                hourly_shade_dist[hour_i] += float(np.sum(step_m * w_shades))
                w_roles = role_idx[walking_pids]
                np.add.at(arch_walk_m, w_roles, step_m)
                np.add.at(arch_shade_m, w_roles, step_m * w_shades)

                cong_mask = w_factors < 0.995
                if np.any(cong_mask):
                    c_pids = walking_pids[cong_mask]
                    c_edges = w_edges[cong_mask]
                    c_delay = step_s * (1.0 - w_factors[cong_mask])
                    hourly_delay_sum[hour_i] += float(np.sum(c_delay))
                    np.add.at(arch_delay_s, role_idx[c_pids], c_delay)
                    np.add.at(edge_total_delay_s, c_edges, c_delay)

                edge_dist[walking_pids] += step_m
                w_lens = edge_len[w_edges]
                finished_pids = walking_pids[edge_dist[walking_pids] >= w_lens]

                if len(finished_pids) > 0:
                    weather_now = beer_sheva_weather(hour)
                    temp_hot = weather_now["temp_c"] >= 32.0
                    edge_counts_l = edge_counts.tolist()
                    for pid in finished_pids.tolist():
                        rt = agent_routes[pid]
                        if rt is None:
                            _finish_trip_arrival(pid, hour_i)
                            continue

                        rt_edges = rt.edges
                        rt_dirs = rt.dirs
                        n_rt = len(rt_edges)
                        overflow = float(edge_dist[pid]) - edge_len_l[int(curr_edge[pid])]
                        step_idx = int(route_step[pid])
                        while True:
                            prev_e = rt_edges[step_idx]
                            reached_n = edge_v_l[prev_e] if rt_dirs[step_idx] else edge_u_l[prev_e]
                            curr_node[pid] = reached_n
                            rx = node_x_l[reached_n]
                            ry = node_y_l[reached_n]
                            pos_x[pid] = rx
                            pos_y[pid] = ry

                            step_idx += 1
                            route_step[pid] = step_idx
                            if step_idx >= n_rt:
                                _finish_trip_arrival(pid, hour_i)
                                break

                            next_e = rt_edges[step_idx]
                            next_n = edge_v_l[next_e] if rt_dirs[step_idx] else edge_u_l[next_e]
                            efric = edge_friction_l[next_e]
                            ngate = node_gate_delay_l[next_n] if efric <= 0.0 else 0.0
                            total_fric = efric + ngate
                            dens_next = edge_counts_l[next_e] / edge_area_l[next_e]

                            # Trigger A: barrier_crossing
                            if (
                                int(barrier_checked_edge[pid]) != next_e
                                and sim_t >= int(barrier_cooldown_t[pid])
                                and (total_fric >= 15.0 or (edge_is_bridge_l[next_e] and dens_next >= bridge_trig_d))
                            ):
                                barrier_checked_edge[pid] = next_e
                                barrier_cooldown_t[pid] = sim_t + 120
                                detour = graph.find_detour(reached_n, curr_target_node[pid], avoid_edge=next_e)
                                wait_s = max(15.0, total_fric + (25.0 if dens_next >= bridge_trig_d else 0.0))
                                if detour is not None:
                                    rem_len = sum(edge_len_l[ee] for ee in rt_edges[step_idx:])
                                    det_extra_min = max(0.5, (detour.length_m - rem_len) / max(0.6, walk_speed_l[pid]) / 60.0)
                                    det_shade = int(round(detour.mean_shade * 100))
                                else:
                                    det_extra_min = 12.0
                                    det_shade = 25

                                ctag = edge_corridor_tag[next_e]
                                if ctag == "bgu_soroka_crossing":
                                    bkind, blabel = "boulevard_crosswalk", "Ben-Gurion Blvd gated crosswalk"
                                elif ctag == "rail_crossing" or edge_is_bridge_l[next_e]:
                                    bkind, blabel = "rail_bridge", "Mexico / Double Helix railway bridge"
                                else:
                                    bkind, blabel = "campus_gate", "Fenced campus security gate"

                                curr_edge[pid] = next_e
                                curr_dir[pid] = rt_dirs[step_idx]
                                edge_dist[pid] = 0.0
                                barrier_reqs.append(
                                    DecisionRequest(
                                        template="barrier_crossing",
                                        pid=pid,
                                        role=agents[pid].role,
                                        origin_bucket=agents[pid].origin_bucket,
                                        sim_t=float(sim_t),
                                        zone=node_zone[reached_n],
                                        x=rx,
                                        y=ry,
                                        urgency=curr_urgency[pid],
                                        heat_sensitivity=heat_sens_l[pid],
                                        context={
                                            "barrier_kind": bkind,
                                            "barrier_label": blabel,
                                            "wait_min": round(wait_s / 60.0, 2),
                                            "detour_extra_min": round(det_extra_min, 1),
                                            "crossing_shade_pct": int(round(edge_shade_l[next_e] * 100)),
                                            "detour_shade_pct": det_shade,
                                            "crowd_level": _crowd_lvl(dens_next),
                                            "trip_discretionary": curr_discretionary[pid],
                                        },
                                    )
                                )
                                barrier_meta.append((pid, next_e, detour, wait_s))
                                break

                            if total_fric >= 5.0:
                                state[pid] = STATE_WAITING_GATE
                                timer_s[pid] = total_fric
                                resume_mode[pid] = 2
                                curr_edge[pid] = next_e
                                curr_dir[pid] = rt_dirs[step_idx]
                                edge_dist[pid] = 0.0
                                hourly_delay_sum[hour_i] += total_fric
                                arch_delay_s[role_idx_l[pid]] += total_fric
                                edge_total_delay_s[next_e] += total_fric
                                break

                            # Trigger B: stop_or_continue
                            if (
                                not trip_stopped_once[pid]
                                and curr_urgency[pid] != "high"
                                and sim_t >= int(stop_cooldown_t[pid])
                                and reached_n in node_nearby_pois
                                and agent_rngs[pid].random() < 0.13
                            ):
                                cand_poi = None
                                target_p_cur = curr_target_poi[pid]
                                cur_c_stop = node_campus[reached_n]
                                for pidx in node_nearby_pois[reached_n]:
                                    p = pois_list[pidx]
                                    if p["id"] == target_p_cur:
                                        continue
                                    pc_stop = poi_campus.get(str(p["id"]), "surround")
                                    # Don't divert passersby off the street into a separate enclosed hospital/campus
                                    if pc_stop != cur_c_stop and (
                                        pc_stop == "soroka"
                                        or (pc_stop in ENCLOSED_CAMPUSES and is_campus_gated(cur_c_stop, pc_stop))
                                    ):
                                        continue
                                    if float(p.get("open_hour", 0.0)) <= hour <= float(p.get("close_hour", 24.0)):
                                        cand_poi = p
                                        break
                                if cand_poi is not None:
                                    stop_cooldown_t[pid] = sim_t + 300
                                    trip_stopped_once[pid] = True
                                    pkind = str(cand_poi["kind"])
                                    if temp_hot and float(cand_poi.get("shade", 0.5)) >= 0.65:
                                        need = "hot"
                                    elif pkind in ("supermarket", "shop"):
                                        need = "errand"
                                    elif pkind == "restaurant" or (
                                        pkind == "cafe" and (11.5 <= hour <= 14.0 or 18.5 <= hour <= 21.0)
                                    ):
                                        need = "hungry"
                                    elif pkind == "cafe":
                                        need = "coffee"
                                    else:
                                        need = "free_time"

                                    curr_edge[pid] = next_e
                                    curr_dir[pid] = rt_dirs[step_idx]
                                    edge_dist[pid] = 0.0
                                    stop_reqs.append(
                                        DecisionRequest(
                                            template="stop_or_continue",
                                            pid=pid,
                                            role=agents[pid].role,
                                            origin_bucket=agents[pid].origin_bucket,
                                            sim_t=float(sim_t),
                                            zone=node_zone[reached_n],
                                            x=rx,
                                            y=ry,
                                            urgency=curr_urgency[pid],
                                            heat_sensitivity=heat_sens_l[pid],
                                            context={
                                                "need": need,
                                                "poi_name": str(cand_poi.get("name", pkind)),
                                                "poi_kind": pkind,
                                                "poi_shade_pct": int(round(float(cand_poi.get("shade", 0.5)) * 100)),
                                                "crowd_level": _crowd_lvl(dens_next),
                                                "price_tier": str(cand_poi.get("price_tier", "mid")),
                                                "is_infill": bool(cand_poi.get("is_infill", False)),
                                            },
                                        )
                                    )
                                    stop_meta.append((pid, cand_poi))
                                    _record_edge_entry(pid, next_e, hour_i, sim_t)
                                    break

                            curr_edge[pid] = next_e
                            curr_dir[pid] = rt_dirs[step_idx]
                            _record_edge_entry(pid, next_e, hour_i, sim_t)
                            next_len = edge_len_l[next_e]
                            if overflow < next_len:
                                edge_dist[pid] = overflow
                                break
                            overflow -= next_len
            else:
                congested_map = {}

            # ----------------------------------------------------------
            # 3. Resolve barrier_crossing & stop_or_continue batch
            # ----------------------------------------------------------
            if barrier_reqs or stop_reqs:
                all_mid_reqs = barrier_reqs + stop_reqs
                mid_results = de.resolve_batch(all_mid_reqs)
                for req_m, res_m in zip(all_mid_reqs, mid_results):
                    _log_conv(req_m, res_m)

                nb = len(barrier_reqs)
                for res, (pid, next_e, detour, wait_s) in zip(mid_results[:nb], barrier_meta):
                    choice = res.chosen
                    if choice == "detour_other_crossing" and detour is not None and detour.edges:
                        agent_routes[pid] = detour
                        route_step[pid] = 0
                        e0 = detour.edges[0]
                        curr_edge[pid] = e0
                        curr_dir[pid] = detour.dirs[0]
                        edge_dist[pid] = 0.0
                        state[pid] = STATE_WALKING
                        _record_edge_entry(pid, e0, hour_i, sim_t)
                    elif choice == "stay_on_this_side" and curr_discretionary[pid]:
                        act = curr_act[pid]
                        cur_z = node_zone[int(curr_node[pid])]
                        alt_pois = [
                            p
                            for p in graph.open_pois_for_intent(act.intent if act and act.intent else "rest", hour)
                            if p.get("zone") == cur_z
                        ]
                        if alt_pois:
                            ax, ay = float(pos_x[pid]), float(pos_y[pid])
                            alt_p = min(alt_pois, key=lambda p: math.hypot(float(p["x"]) - ax, float(p["y"]) - ay))
                            alt_node = int(alt_p["node_id"])
                            curr_target_node[pid] = alt_node
                            curr_target_poi[pid] = str(alt_p["id"])
                            alt_rt = graph.get_fastest_route(int(curr_node[pid]), alt_node)
                            if alt_rt is not None and alt_rt.edges:
                                agent_routes[pid] = alt_rt
                                route_step[pid] = 0
                                e0 = alt_rt.edges[0]
                                curr_edge[pid] = e0
                                curr_dir[pid] = alt_rt.dirs[0]
                                edge_dist[pid] = 0.0
                                state[pid] = STATE_WALKING
                                _record_edge_entry(pid, e0, hour_i, sim_t)
                            else:
                                _finish_trip_arrival(pid, hour_i)
                        else:
                            state[pid] = STATE_INDOOR
                            agent_routes[pid] = None
                            curr_edge[pid] = -1
                    else:
                        state[pid] = STATE_WAITING_GATE
                        timer_s[pid] = wait_s
                        resume_mode[pid] = 2
                        hourly_delay_sum[hour_i] += wait_s
                        arch_delay_s[role_idx_l[pid]] += wait_s
                        edge_total_delay_s[next_e] += wait_s

                for res, (pid, cand_poi) in zip(mid_results[nb:], stop_meta):
                    choice = res.chosen
                    if choice == "brief_pause_here":
                        paused_prev_state[pid] = STATE_WALKING
                        state[pid] = STATE_DWELLING_POI
                        pause_s = float(agent_rngs[pid].randint(120, 240))
                        timer_s[pid] = pause_s
                        resume_mode[pid] = 1
                        if cand_poi["kind"] in ("shaded_plaza", "cafe"):
                            _record_poi_visit(pid, str(cand_poi["id"]), hour_i, dwell_s=pause_s)
                    elif choice == "enter_venue":
                        paused_prev_state[pid] = STATE_WALKING
                        state[pid] = STATE_DWELLING_POI
                        visit_s = float(agent_rngs[pid].randint(420, 840))
                        timer_s[pid] = visit_s
                        resume_mode[pid] = 1
                        _record_poi_visit(pid, str(cand_poi["id"]), hour_i, dwell_s=visit_s)

            # ----------------------------------------------------------
            # 4. Scheduled trip starts -> post_work_choice, pick_destination, pick_route
            # ----------------------------------------------------------
            starting = starts_by_tick.get(tick)
            if starting:
                post_reqs: List[DecisionRequest] = []
                post_meta: List[Tuple[int, ScheduledActivity]] = []
                normal_starts: List[Tuple[int, ScheduledActivity]] = []

                for pid, act_idx in starting:
                    spec = agents[pid]
                    act = spec.schedule[act_idx]
                    src_n = int(curr_node[pid])
                    pos_x[pid] = node_x_l[src_n]
                    pos_y[pid] = node_y_l[src_n]

                    if act.activity_kind == "post_work_choice":
                        cur_z = node_zone[src_n]
                        d_cnt, e_cnt = node_evening_counts[src_n]
                        bar_delay_s = 0.0
                        if cur_z == "soroka_hospital":
                            bar_delay_s = mean_bs_friction
                        elif cur_z == "gavyam_tech" and not has_infill_world:
                            bar_delay_s = mean_rail_friction
                        elif cur_z == "bgu_campus" and mean_bs_friction >= 15.0:
                            bar_delay_s = mean_bs_friction

                        has_k_pick = bool(spec.has_child and has_kinder_world and hour < 17.75)
                        soc_inv = bool(had_encounter_today[pid]) if (has_infill_world or spec.is_live_work) else (
                            agent_rngs[pid].random() < 0.10
                        )
                        post_reqs.append(
                            DecisionRequest(
                                template="evening_stay_or_commute",
                                pid=pid,
                                role=spec.role,
                                origin_bucket=spec.origin_bucket,
                                sim_t=float(sim_t),
                                zone=cur_z,
                                x=node_x_l[src_n],
                                y=node_y_l[src_n],
                                urgency=act.urgency,
                                heat_sensitivity=heat_sens_l[pid],
                                context={
                                    "commute_min_home": DEFAULT_COMMUTE_MIN.get(spec.origin_bucket, 20.0),
                                    "has_kindergarten_pickup": has_k_pick,
                                    "local_dining_count": d_cnt,
                                    "local_errand_count": e_cnt,
                                    "has_infill_hub": has_infill_world,
                                    "crossing_delay_min": round(bar_delay_s / 60.0, 2),
                                    "social_invite": soc_inv,
                                },
                            )
                        )
                        post_meta.append((pid, act))
                    else:
                        normal_starts.append((pid, act))

                if post_reqs:
                    post_results = de.resolve_batch(post_reqs)
                    for req_p, res_p, (pid, act) in zip(post_reqs, post_results, post_meta):
                        _log_conv(req_p, res_p)
                        spec = agents[pid]
                        is_ext = spec.origin_bucket in ("center_israel_train", "greater_beersheba_commuter")
                        stayed = res_p.chosen != "commute_home_now"
                        if is_ext:
                            post_work_ext_total += 1
                            if stayed:
                                post_work_ext_stay += 1
                        elif spec.is_live_work:
                            post_work_lw_total += 1
                            if stayed:
                                post_work_lw_stay += 1

                        if res_p.chosen == "stay_for_dinner_or_cafe":
                            stay_intent = act.intent if act.intent in ("dinner", "evening_leisure", "coffee") else "dinner"
                            dwell_stay = int(agent_rngs[pid].uniform(2400, 4500))
                            normal_starts.append(
                                (
                                    pid,
                                    ScheduledActivity(
                                        start_t=sim_t,
                                        activity_kind=stay_intent,
                                        intent=stay_intent,
                                        target_node=spec.home_node,
                                        target_poi_id=None,
                                        dwell_s=dwell_stay,
                                        is_outdoor_dwell=True,
                                        urgency="low",
                                    ),
                                )
                            )
                            _schedule_delayed_return(pid, sim_t + dwell_stay + int(agent_rngs[pid].uniform(900, 1800)))
                        elif res_p.chosen == "local_errand_or_pickup":
                            err_intent = "kindergarten" if (spec.has_child and has_kinder_world and hour < 17.75) else "errand"
                            dwell_err = int(agent_rngs[pid].uniform(900, 1650))
                            normal_starts.append(
                                (
                                    pid,
                                    ScheduledActivity(
                                        start_t=sim_t,
                                        activity_kind=err_intent,
                                        intent=err_intent,
                                        target_node=spec.home_node,
                                        target_poi_id=None,
                                        dwell_s=dwell_err,
                                        is_outdoor_dwell=True,
                                        urgency="low",
                                    ),
                                )
                            )
                            _schedule_delayed_return(pid, sim_t + dwell_err + int(agent_rngs[pid].uniform(600, 1200)))
                        else:
                            normal_starts.append(
                                (
                                    pid,
                                    ScheduledActivity(
                                        start_t=sim_t,
                                        activity_kind="commute_out",
                                        intent=None,
                                        target_node=spec.home_node,
                                        target_poi_id=act.target_poi_id,
                                        dwell_s=600,
                                        is_outdoor_dwell=(spec.origin_bucket == "center_israel_train"),
                                        urgency=act.urgency,
                                    ),
                                )
                            )

                # 4b. Batched pick_destination
                dest_reqs: List[DecisionRequest] = []
                dest_meta: List[Tuple[int, ScheduledActivity, Dict[str, dict]]] = []
                ready_for_route: List[Tuple[int, ScheduledActivity, int, Optional[str]]] = []

                for pid, act in normal_starts:
                    spec = agents[pid]
                    curr_act[pid] = act
                    curr_discretionary[pid] = act.activity_kind in DISCRETIONARY_ACTIVITIES
                    curr_urgency[pid] = act.urgency
                    src_n = int(curr_node[pid])
                    sx = node_x_l[src_n]
                    sy = node_y_l[src_n]
                    pos_x[pid] = sx
                    pos_y[pid] = sy

                    if act.intent is not None:
                        cands = dest_cache.select(
                            curr_node=src_n,
                            curr_zone=node_zone[src_n],
                            intent=act.intent,
                            hour=hour,
                            rng=agent_rngs[pid],
                            max_candidates=3,
                        )
                        if len(cands) >= 2:
                            cand_payloads = []
                            cand_map: Dict[str, dict] = {}
                            wspd = walk_speed_l[pid]
                            orig_c = node_campus[src_n]
                            orig_g = is_campus_gated(orig_c, "surround")
                            for p in cands:
                                p_id = str(p["id"])
                                p_node = int(p["node_id"])
                                rt = graph.get_fastest_route(src_n, p_node)
                                if rt is None:
                                    continue
                                live = graph.evaluate_route_live(rt, wspd, congested_map=congested_map)
                                pc = poi_campus.get(p_id, "surround")
                                cand_payloads.append(
                                    {
                                        "id": p_id,
                                        "name": str(p.get("name", p["kind"])),
                                        "kind": str(p["kind"]),
                                        "zone": str(p.get("zone", "district_surround")),
                                        "campus": pc,
                                        "walk_min": live["walk_min"],
                                        "shade_pct": live["shade_pct"],
                                        "crowd_level": live["crowd_level"],
                                        "price_tier": str(p.get("price_tier", "mid")),
                                        "crossing_delay_min": live["delay_min"],
                                        "is_infill": bool(p.get("is_infill", False)),
                                        "crosses_rail": bool(rt.has_bridge or ("rail_crossing" in rt.corridor_tags)),
                                        "crosses_blvd": bool("bgu_soroka_crossing" in rt.corridor_tags),
                                        "crosses_gate": bool(rt.has_gate or live["has_barrier"]),
                                        "target_gated": is_campus_gated(orig_c, pc),
                                    }
                                )
                                cand_map[p_id] = p
                            if len(cand_payloads) >= 2:
                                dest_reqs.append(
                                    DecisionRequest(
                                        template="pick_destination",
                                        pid=pid,
                                        role=spec.role,
                                        origin_bucket=spec.origin_bucket,
                                        sim_t=float(sim_t),
                                        zone=node_zone[src_n],
                                        x=sx,
                                        y=sy,
                                        urgency=act.urgency,
                                        heat_sensitivity=heat_sens_l[pid],
                                        context={
                                            "intent": act.intent,
                                            "origin_campus": orig_c,
                                            "origin_gated": orig_g,
                                            "candidates": cand_payloads,
                                        },
                                    )
                                )
                                dest_meta.append((pid, act, cand_map))
                                continue
                            elif len(cand_payloads) == 1:
                                only_p = cand_map[cand_payloads[0]["id"]]
                                ready_for_route.append((pid, act, int(only_p["node_id"]), str(only_p["id"])))
                                continue
                        elif len(cands) == 1:
                            only_p = cands[0]
                            ready_for_route.append((pid, act, int(only_p["node_id"]), str(only_p["id"])))
                            continue

                    ready_for_route.append((pid, act, act.target_node, act.target_poi_id))

                if dest_reqs:
                    dest_results = de.resolve_batch(dest_reqs)
                    for req_d, res_d, (pid, act, cand_map) in zip(dest_reqs, dest_results, dest_meta):
                        _log_conv(req_d, res_d)
                        chosen_p = cand_map.get(res_d.chosen)
                        if chosen_p is not None:
                            ready_for_route.append((pid, act, int(chosen_p["node_id"]), str(chosen_p["id"])))
                        else:
                            ready_for_route.append((pid, act, act.target_node, act.target_poi_id))

                # 4c. Batched pick_route
                route_reqs: List[DecisionRequest] = []
                route_meta: List[Tuple[int, Dict[str, Route]]] = []

                for pid, act, dst_node, dst_poi in ready_for_route:
                    curr_target_node[pid] = dst_node
                    curr_target_poi[pid] = dst_poi
                    src_n = int(curr_node[pid])
                    if src_n == dst_node:
                        _begin_walking_route(pid, None, hour_i, sim_t)
                        continue
                    cands = graph.get_candidate_routes(src_n, dst_node)
                    if not cands:
                        _begin_walking_route(pid, None, hour_i, sim_t)
                        continue
                    route_opts, by_id, meaningful = _build_route_options(
                        graph, cands, walk_speed_l[pid], congested_map, hour
                    )
                    if meaningful:
                        route_reqs.append(
                            DecisionRequest(
                                template="pick_route",
                                pid=pid,
                                role=agents[pid].role,
                                origin_bucket=agents[pid].origin_bucket,
                                sim_t=float(sim_t),
                                zone=node_zone[src_n],
                                x=node_x_l[src_n],
                                y=node_y_l[src_n],
                                urgency=act.urgency,
                                heat_sensitivity=heat_sens_l[pid],
                                context={"purpose": act.activity_kind, "routes": route_opts},
                            )
                        )
                        route_meta.append((pid, by_id))
                    else:
                        _begin_walking_route(pid, cands[0], hour_i, sim_t)

                if route_reqs:
                    route_results = de.resolve_batch(route_reqs)
                    for req_r, res_r, (pid, by_id) in zip(route_reqs, route_results, route_meta):
                        _log_conv(req_r, res_r)
                        chosen_rt = by_id.get(res_r.chosen) or next(iter(by_id.values()))
                        _begin_walking_route(pid, chosen_rt, hour_i, sim_t)

            # ----------------------------------------------------------
            # 5. Every 30s: positions, O(N) 15m social encounters, & stratified visual frame
            # ----------------------------------------------------------
            if is_frame_tick:
                w_now = np.flatnonzero(state == STATE_WALKING)
                if len(w_now) > 0:
                    w_e = curr_edge[w_now]
                    w_f = edge_dist[w_now] / edge_len[w_e]
                    # Fast vectorized positions for all walking agents (15m cell hashing)
                    wx, wy = graph.fast_approx_positions(w_e, curr_dir[w_now], w_f)
                    pos_x[w_now] = wx
                    pos_y[w_now] = wy
                    # Exact curved polyline interpolation for visualized cohort (0..n_vis-1)
                    vis_w_mask = w_now < n_vis
                    if np.any(vis_w_mask):
                        w_vis = w_now[vis_w_mask]
                        vx, vy = graph.batch_positions(curr_edge[w_vis], curr_dir[w_vis], w_f[vis_w_mask])
                        pos_x[w_vis] = vx
                        pos_y[w_vis] = vy

                # O(N) vectorized 15m spatial cell hashing for social_encounter across ALL N_real agents
                eligible_pids = np.flatnonzero(
                    ((state == STATE_WALKING) | (state == STATE_DWELLING_POI) | (state == STATE_TRANSIT))
                    & (enc_cooldown_t <= sim_t)
                )
                if len(eligible_pids) >= 2:
                    cx_arr = np.floor(pos_x[eligible_pids] / 15.0).astype(np.int64)
                    cy_arr = np.floor(pos_y[eligible_pids] / 15.0).astype(np.int64)
                    cell_keys = (cx_arr << 20) + (cy_arr & 0xFFFFF)
                    cells: Dict[int, List[int]] = defaultdict(list)
                    for ck, pid in zip(cell_keys.tolist(), eligible_pids.tolist()):
                        cells[ck].append(pid)

                    enc_reqs: List[DecisionRequest] = []
                    enc_pairs: List[Tuple[int, int, float, float, str, bool]] = []
                    paired_this_tick: set[int] = set()
                    is_eve_h = 18.0 <= hour <= 23.0

                    for cell_pids in cells.values():
                        n_cell = len(cell_pids)
                        if n_cell < 2:
                            continue
                        # Scale max pairs gently with density (1..3 pairs/cell) -> O(N), never O(N^2)!
                        max_pairs = 1 if n_cell < 6 else (2 if n_cell < 14 else 3)
                        sample_pids = cell_pids[:12]
                        pairs_found = 0

                        for i in range(len(sample_pids)):
                            if pairs_found >= max_pairs:
                                break
                            pa = sample_pids[i]
                            if pa in paired_this_tick:
                                continue
                            ra = agents[pa].role
                            ga = COMMUNITY_GROUP[ra]
                            pxa = float(pos_x[pa])
                            pya = float(pos_y[pa])
                            chosen_pb = -1
                            for j in range(i + 1, len(sample_pids)):
                                pb = sample_pids[j]
                                if pb in paired_this_tick:
                                    continue
                                if (pxa - float(pos_x[pb])) ** 2 + (pya - float(pos_y[pb])) ** 2 > 225.0:
                                    continue
                                if COMMUNITY_GROUP[agents[pb].role] != ga:
                                    chosen_pb = pb
                                    break
                                if chosen_pb < 0:
                                    chosen_pb = pb

                            if chosen_pb < 0:
                                continue
                            pb = chosen_pb
                            eid_a = int(curr_edge[pa])
                            is_prom_space = eid_a >= 0 and edge_is_prom_l[eid_a]
                            is_dwell_space = int(state[pa]) == STATE_DWELLING_POI or int(state[pb]) == STATE_DWELLING_POI
                            zone_a = node_zone[int(curr_node[pa])]
                            base_prob = 0.24 if (is_prom_space or is_dwell_space) else 0.10
                            if zone_a == "north_innovation_open" and has_infill_world:
                                base_prob += 0.08
                            if is_eve_h:
                                base_prob += 0.07
                            eff_prob = base_prob * 0.5 * (social_prop_l[pa] + social_prop_l[pb])
                            if agent_rngs[pa].random() > eff_prob:
                                continue

                            paired_this_tick.add(pa)
                            paired_this_tick.add(pb)
                            enc_cooldown_t[pa] = sim_t + 420
                            enc_cooldown_t[pb] = sim_t + 420
                            pairs_found += 1

                            if is_prom_space:
                                skind = "promenade"
                                sshade = edge_shade_l[eid_a] * 100.0
                            elif is_dwell_space:
                                skind = "infill_plaza" if (zone_a == "north_innovation_open" and has_infill_world) else "shaded_plaza"
                                sshade = 75.0
                            elif zone_a == "bgu_campus":
                                skind = "courtyard"
                                sshade = edge_shade_l[eid_a] * 100.0 if eid_a >= 0 else 62.0
                            else:
                                skind = "street"
                                sshade = edge_shade_l[eid_a] * 100.0 if eid_a >= 0 else 30.0

                            c_lvl = "low" if n_cell <= 4 else ("med" if n_cell <= 10 else "high")
                            mx = 0.5 * (pxa + float(pos_x[pb]))
                            my = 0.5 * (pya + float(pos_y[pb]))
                            rb = agents[pb].role
                            enc_reqs.append(
                                DecisionRequest(
                                    template="social_encounter",
                                    pid=pa,
                                    role=ra,
                                    origin_bucket=agents[pa].origin_bucket,
                                    sim_t=float(sim_t),
                                    zone=zone_a,
                                    x=mx,
                                    y=my,
                                    urgency=curr_urgency[pa],
                                    heat_sensitivity=heat_sens_l[pa],
                                    context={
                                        "other_role": rb,
                                        "same_community": COMMUNITY_GROUP[ra] == COMMUNITY_GROUP[rb],
                                        "space_kind": skind,
                                        "space_shade_pct": int(round(sshade)),
                                        "crowd_level": c_lvl,
                                    },
                                )
                            )
                            enc_pairs.append((pa, pb, mx, my, zone_a, is_prom_space))

                    if enc_reqs:
                        enc_results = de.resolve_batch(enc_reqs)
                        for req_e, res_e, (pa, pb, mx, my, zone_a, is_prom_space) in zip(enc_reqs, enc_results, enc_pairs):
                            _log_conv(req_e, res_e)
                            if res_e.chosen == "ignore":
                                continue
                            had_encounter_today[pa] = True
                            had_encounter_today[pb] = True
                            r1 = role_idx_l[pa]
                            r2 = role_idx_l[pb]
                            is_cc = COMMUNITY_GROUP[ARCHETYPES[r1]] != COMMUNITY_GROUP[ARCHETYPES[r2]]
                            hourly_encounters[hour_i] += 1
                            if r1 == r2:
                                enc_matrix[r1, r1] += 1
                            else:
                                enc_matrix[r1, r2] += 1
                                enc_matrix[r2, r1] += 1
                            if is_cc:
                                hourly_cc_encounters[hour_i] += 1
                                arch_cc_enc[r1] += 1
                                arch_cc_enc[r2] += 1

                            if res_e.chosen == "stop_and_chat":
                                chat_s = float(agent_rngs[pa].randint(180, 300))
                                _record_stay_meeting(mx, my, zone_a, is_prom_space, hour_i, chat_min=chat_s / 60.0)
                                for p_ch in (pa, pb):
                                    paused_prev_state[p_ch] = int(state[p_ch])
                                    state[p_ch] = STATE_ENCOUNTER
                                    timer_s[p_ch] = chat_s
                                    resume_mode[p_ch] = 1
                                    pos_x[p_ch] = mx
                                    pos_y[p_ch] = my
                                if (pa < n_vis or pb < n_vis) or len(encounter_sparks) < MAX_SPARKS:
                                    cm_x = width_m if mx > width_m else (0.0 if mx < 0.0 else mx)
                                    cm_y = height_m if my > height_m else (0.0 if my < 0.0 else my)
                                    encounter_sparks.append(
                                        [
                                            int(sim_t),
                                            int(round(cm_x * QUANT_SCALE)),
                                            int(round(cm_y * QUANT_SCALE)),
                                            r1,
                                            r2,
                                        ]
                                    )
                            else:
                                _record_stay_meeting(mx, my, zone_a, is_prom_space, hour_i, chat_min=0.5)

                # Hourly outdoor count across 100% of ALL N_real simulated people!
                n_out_all = int(np.count_nonzero(state < STATE_INDOOR))

                at_home = curr_node == home_node_arr
                in_dist = np.where(at_home, is_live_work_arr, node_in_district[curr_node])
                b48 = min(47, sim_t // 1800)
                in_district_sum_48[b48] += int(np.count_nonzero(in_dist))
                in_district_out_sum_48[b48] += int(np.count_nonzero(in_dist & (state < STATE_INDOOR)))
                in_district_frames_48[b48] += 1
                hourly_outdoor_sum[hour_i] += n_out_all
                hourly_outdoor_frames[hour_i] += 1
                if n_out_all > int(hourly_outdoor_max[hour_i]):
                    hourly_outdoor_max[hour_i] = n_out_all

                # Replay frame emitted ONLY for stratified visual cohort (pids 0..n_vis-1)
                outdoor_vis = np.flatnonzero(state[:n_vis] < STATE_INDOOR)
                if len(outdoor_vis) > 0:
                    x_dm = np.rint(np.clip(pos_x[outdoor_vis], 0.0, width_m) * QUANT_SCALE).astype(np.int32).tolist()
                    y_dm = np.rint(np.clip(pos_y[outdoor_vis], 0.0, height_m) * QUANT_SCALE).astype(np.int32).tolist()
                    r_arr = role_idx[outdoor_vis].tolist()
                    s_arr = state[outdoor_vis].tolist()
                    p_arr = outdoor_vis.tolist()
                    frames.append(
                        [[p_arr[i], x_dm[i], y_dm[i], r_arr[i], s_arr[i]] for i in range(len(p_arr))]
                    )
                else:
                    frames.append([])

        telemetry = de.get_telemetry()
        decision_events = de.get_replay_decision_events(max_events=max_replay_events)
        decision_catalog = de.get_decision_catalog()

    # Sort conversations chronologically & build full-day Analytics timeline_decisions
    for steps in agent_conversations.values():
        steps.sort(key=lambda s: s[0])

    timeline_decisions = _build_timeline_decisions(
        agent_conversations=agent_conversations,
        role_idx_arr=role_idx,
        origin_idx_arr=origin_idx,
        target_total=1560,
    )

    if len(encounter_sparks) > MAX_SPARKS:
        # Prioritize cross-community sparks evenly across the 24h day
        cc_sp = [sp for sp in encounter_sparks if COMMUNITY_GROUP[ARCHETYPES[sp[3]]] != COMMUNITY_GROUP[ARCHETYPES[sp[4]]]]
        same_sp = [sp for sp in encounter_sparks if COMMUNITY_GROUP[ARCHETYPES[sp[3]]] == COMMUNITY_GROUP[ARCHETYPES[sp[4]]]]
        cc_cap = min(len(cc_sp), int(MAX_SPARKS * 0.78))
        same_cap = MAX_SPARKS - cc_cap
        sel_cc = [cc_sp[int(i * len(cc_sp) / cc_cap)] for i in range(cc_cap)] if cc_cap > 0 else []
        sel_same = [same_sp[int(i * len(same_sp) / same_cap)] for i in range(same_cap)] if (same_cap > 0 and same_sp) else []
        encounter_sparks = sel_cc + sel_same
    encounter_sparks.sort(key=lambda sp: sp[0])

    # ------------------------------------------------------------------
    # Assemble SCHEMA.md v2.0 + V4 summary.json (100% of N_real people!)
    # ------------------------------------------------------------------
    pop_by_arch = {role: 0 for role in ARCHETYPES}
    counts_by_origin = {ob: 0 for ob in ORIGIN_BUCKETS}
    by_orig_arch: Dict[str, Dict[str, int]] = {
        ob: {role: 0 for role in ARCHETYPES} for ob in ORIGIN_BUCKETS
    }
    for spec in agents:
        pop_by_arch[spec.role] += 1
        counts_by_origin[spec.origin_bucket] += 1
        by_orig_arch[spec.origin_bucket][spec.role] += 1

    shares_by_origin: Dict[str, float] = {}
    running_sh = 0.0
    for idx_o, ob in enumerate(ORIGIN_BUCKETS):
        if idx_o < len(ORIGIN_BUCKETS) - 1:
            sh = round(counts_by_origin[ob] / max(1, N), 4)
            shares_by_origin[ob] = sh
            running_sh += sh
        else:
            shares_by_origin[ob] = round(max(0.0, 1.0 - running_sh), 4)

    base_rail_agents = baseline_origin_counts["center_israel_train"]
    base_ext_agents = base_rail_agents + baseline_origin_counts["greater_beersheba_commuter"]

    rail_agents = counts_by_origin["center_israel_train"]
    gbs_agents = counts_by_origin["greater_beersheba_commuter"]
    ext_agents = rail_agents + gbs_agents
    lw_agents = counts_by_origin["district_live_work"]

    daily_ext_trips = daily_rail_commute_trips + daily_car_bus_commute_trips
    total_trips = int(np.sum(arch_trips))
    self_containment = round(local_resident_trips / max(1, total_trips), 4)

    rail_vs_base_pct = (
        round((rail_agents - base_rail_agents) * 100.0 / base_rail_agents, 2)
        if base_rail_agents > 0
        else 0.0
    )
    ext_commutes_saved = max(0, (base_ext_agents - ext_agents) * 2)

    commute_analysis = {
        "origin_buckets": list(ORIGIN_BUCKETS),
        "counts_by_origin": counts_by_origin,
        "shares_by_origin": shares_by_origin,
        "by_origin_and_archetype": by_orig_arch,
        "external_commute_share": round(ext_agents / max(1, N), 4),
        "live_work_share": round(lw_agents / max(1, N), 4),
        "daily_rail_commute_trips": int(daily_rail_commute_trips),
        "daily_car_bus_commute_trips": int(daily_car_bus_commute_trips),
        "daily_external_commute_trips": int(daily_ext_trips),
        "rail_commuters_vs_baseline_pct": rail_vs_base_pct,
        "external_commutes_saved_vs_baseline": int(ext_commutes_saved),
        "district_self_containment_share": self_containment,
        "post_work_stay_rate_external": round(post_work_ext_stay / max(1, post_work_ext_total), 4),
        "post_work_stay_rate_live_work": round(post_work_lw_stay / max(1, post_work_lw_total), 4),
    }

    in_district_48 = [
        int(round(float(in_district_sum_48[b]) / max(1, int(in_district_frames_48[b])))) for b in range(48)
    ]
    in_district_outdoor_48 = [
        int(round(float(in_district_out_sum_48[b]) / max(1, int(in_district_frames_48[b])))) for b in range(48)
    ]

    def _hour_mean(arr: np.ndarray, h: int) -> int:
        fr = int(in_district_frames_48[2 * h]) + int(in_district_frames_48[2 * h + 1])
        return int(round(float(arr[2 * h] + arr[2 * h + 1]) / max(1, fr)))

    hourly_series: List[dict] = []
    for h in range(24):
        n_fr = max(1, int(hourly_outdoor_frames[h]))
        mean_out = int(round(float(hourly_outdoor_sum[h]) / n_fr))
        if mean_out == 0 and int(hourly_outdoor_max[h]) > 0:
            mean_out = 1
        w_dist = float(hourly_walk_dist[h])
        m_shade = round(float(hourly_shade_dist[h]) / w_dist, 4) if w_dist > 0.0 else 0.45
        d_trips = max(1, int(hourly_delay_trips[h]))
        m_delay = round(float(hourly_delay_sum[h]) / d_trips, 2)
        hourly_series.append(
            {
                "hour": h,
                "active_outdoor": mean_out,
                "bgu_soroka_crossings": int(hourly_bs_cross[h]),
                "bgu_gavyam_crossings": int(hourly_bg_cross[h]),
                "rail_bridge_crossings": int(hourly_rail_cross[h]),
                "poi_visits": int(hourly_poi_visits[h]),
                "encounters": int(hourly_encounters[h]),
                "cross_community_encounters": int(hourly_cc_encounters[h]),
                "mean_shade": m_shade,
                "mean_delay_s": m_delay,
                "external_arrivals": int(hourly_ext_arr[h]),
                "external_departures": int(hourly_ext_dep[h]),
                "in_district": _hour_mean(in_district_sum_48, h),
                "in_district_outdoor": _hour_mean(in_district_out_sum_48, h),
            }
        )

    total_walk_m = float(np.sum(arch_walk_m))
    total_shade_m = float(np.sum(arch_shade_m))
    total_delay_s = float(np.sum(arch_delay_s))
    total_poi_visits = int(np.sum(arch_poi_visits))
    total_bs_cross = int(np.sum(arch_bs_cross))
    total_bg_cross = int(np.sum(arch_bg_cross))
    total_rail_cross = int(np.sum(arch_rail_cross))
    total_enc = int(np.sum(hourly_encounters))
    total_cc_enc = int(np.sum(hourly_cc_encounters))

    all_day_out = sum(h["active_outdoor"] for h in hourly_series)
    eve_out = sum(h["active_outdoor"] for h in hourly_series[18:24])
    eve_share = round(eve_out / max(1, all_day_out), 4)

    archetype_stats: Dict[str, dict] = {}
    for idx, role in enumerate(ARCHETYPES):
        tr = max(1, int(arch_trips[idx]))
        wm = float(arch_walk_m[idx])
        archetype_stats[role] = {
            "count": int(pop_by_arch[role]),
            "trips": int(arch_trips[idx]),
            "mean_walk_m": round(wm / tr, 1),
            "mean_shade": round(float(arch_shade_m[idx]) / wm, 4) if wm > 0.0 else 0.45,
            "mean_delay_s": round(float(arch_delay_s[idx]) / tr, 2),
            "poi_visits": int(arch_poi_visits[idx]),
            "bgu_soroka_crossings": int(arch_bs_cross[idx]),
            "bgu_gavyam_crossings": int(arch_bg_cross[idx]),
            "rail_bridge_crossings": int(arch_rail_cross[idx]),
            "cross_community_encounters": int(arch_cc_enc[idx]),
        }

    bottleneck_eids = np.argsort(-edge_total_delay_s)
    top_bottlenecks: List[dict] = []
    for eid in bottleneck_eids[:15].tolist():
        trav = int(edge_traversals[eid])
        tdel = float(edge_total_delay_s[eid])
        if trav <= 0 and tdel <= 0.0:
            break
        top_bottlenecks.append(
            {
                "edge_id": eid,
                "u": edge_u_l[eid],
                "v": edge_v_l[eid],
                "zone": graph.edge_zone[eid],
                "kind": graph.edge_kind[eid],
                "corridor_tag": edge_corridor_tag[eid],
                "traversals": trav,
                "mean_delay_s": round(tdel / max(1, trav), 2),
                "total_delay_s": round(tdel, 1),
                "shade": round(edge_shade_l[eid], 3),
                "centroid": [round(float(graph.edge_centroid_x[eid]), 1), round(float(graph.edge_centroid_y[eid]), 1)],
            }
        )

    top_pois: List[dict] = []
    for pid_str, cnt in poi_visits_by_id.most_common(20):
        p = poi_by_id.get(pid_str)
        if p is None:
            continue
        top_pois.append(
            {
                "poi_id": pid_str,
                "name": str(p.get("name", p["kind"])),
                "kind": str(p["kind"]),
                "zone": str(p.get("zone", "district_surround")),
                "visits": int(cnt),
                "is_infill": bool(p.get("is_infill", False)),
            }
        )

    featured_agents = build_featured_agents_summary(agents[:n_vis])
    pop_sources = list((pop_spec or {}).get("sources") or [])
    wall_s = round(time.perf_counter() - t_wall_start, 2)
    meta = world["meta"]
    summary = {
        "schema_version": "2.0",
        "scenario_id": scenario_id,
        "label": meta.get("label", scenario_id),
        "subtitle": meta.get("subtitle", ""),
        "seed": seed,
        "population": N,
        "population_visualized": n_vis,
        "visual_scale_factor": visual_scale_factor,
        "population_sources": pop_sources,
        "population_by_archetype": pop_by_arch,
        "simulated_hours": 24,
        "step_seconds": step_s,
        "frame_interval_s": FRAME_INTERVAL_S,
        "wall_seconds": wall_s,
        "kpis": {
            "total_trips": total_trips,
            "total_poi_visits": total_poi_visits,
            "total_bgu_soroka_crossings": total_bs_cross,
            "total_bgu_gavyam_crossings": total_bg_cross,
            "total_rail_bridge_crossings": total_rail_cross,
            "bgu_gavyam_definition": "zonal_trips_v3",
            "total_encounters": total_enc,
            "cross_community_encounters": total_cc_enc,
            "cross_community_share": round(total_cc_enc / max(1, total_enc), 4),
            "mean_trip_shade": round(total_shade_m / max(1.0, total_walk_m), 4),
            "mean_gate_delay_s": round(total_delay_s / max(1, total_trips), 2),
            "mean_walk_distance_m": round(total_walk_m / max(1, total_trips), 1),
            "evening_outdoor_activity_share": eve_share,
            "infill_poi_visits": int(infill_poi_visits),
        },
        "commute_analysis": commute_analysis,
        "featured_agents": featured_agents,
        "hourly": hourly_series,
        "in_district_48": in_district_48,
        "in_district_outdoor_48": in_district_outdoor_48,
        "in_district_method": {
            "boundary": in_district_method,
            "rule": "frame-averaged count of agents whose last reached node is inside the district "
                    "boundary; at their own home anchor only live-work agents count as in the district",
        },
        "portal_hourly": {
            "portals": portal_ids,
            "inbound": portal_in.tolist(),
            "outbound": portal_out.tolist(),
            "definition": "inbound = trips starting at a portal home anchor (hour of departure into "
                          "the modeled area); outbound = trips ending at a portal home anchor (hour of "
                          "arrival at the portal); full population",
        },
        "encounter_matrix": {
            "archetypes": list(ARCHETYPES),
            "counts": enc_matrix.tolist(),
        },
        "zone_flows": {
            "zones": list(FLOW_ZONES),
            "counts": zone_flow_matrix.tolist(),
            "undirected_pairs": {
                "bgu_soroka": int(zone_flow_matrix[1, 0] + zone_flow_matrix[0, 1]),
                "bgu_gavyam": int(zone_flow_matrix[1, 2] + zone_flow_matrix[2, 1]),
                "bgu_infill_north": int(zone_flow_matrix[1, 3] + zone_flow_matrix[3, 1]),
                "gavyam_infill_north": int(zone_flow_matrix[2, 3] + zone_flow_matrix[3, 2]),
                "station_district": int(
                    int(zone_flow_matrix[4, :].sum())
                    + int(zone_flow_matrix[:, 4].sum())
                    - 2 * int(zone_flow_matrix[4, 4])
                ),
                "neighborhood_b_campus": int(
                    zone_flow_matrix[5, 0]
                    + zone_flow_matrix[0, 5]
                    + zone_flow_matrix[5, 1]
                    + zone_flow_matrix[1, 5]
                    + zone_flow_matrix[5, 3]
                    + zone_flow_matrix[3, 5]
                ),
                "internal_infill": int(zone_flow_matrix[3, 3]),
            },
        },
        "archetype_stats": archetype_stats,
        "top_bottleneck_edges": top_bottlenecks,
        "poi_summary": {
            "by_kind": {k: int(v) for k, v in sorted(poi_visits_by_kind.items())},
            "top_pois": top_pois,
        },
        "h2o_telemetry": telemetry,
    }

    # Sparse edge_hourly_flow + dense edge_flow_windows (100% of N_real people!)
    ehf_dict: Dict[str, List[int]] = {}
    for eid in np.flatnonzero(edge_traversals > 0).tolist():
        ehf_dict[str(eid)] = [int(v) for v in edge_hourly_flow[eid]]

    edge_flow_windows = {
        "all_24h": [int(v) for v in edge_hourly_flow.sum(axis=1)],
        "morning_07_10": [int(v) for v in edge_hourly_flow[:, 7:11].sum(axis=1)],
        "midday_11_15": [int(v) for v in edge_hourly_flow[:, 11:16].sum(axis=1)],
        "evening_18_23": [int(v) for v in edge_hourly_flow[:, 18:24].sum(axis=1)],
    }

    raw_stays = sorted(
        stay_agg.values(),
        key=lambda e: (e[2] + e[3] * 5.0 + e[4] * 3.0),
        reverse=True,
    )
    stay_points: List[List[Any]] = []
    for e in raw_stays[:260]:
        if e[2] < 2.0 and e[3] < 2 and e[4] < 2:
            continue
        stay_points.append(
            [
                int(round(e[0] * QUANT_SCALE)),
                int(round(e[1] * QUANT_SCALE)),
                round(float(e[2]), 1),
                int(e[3]),
                int(e[4]),
                round(float(e[5]), 1),
                round(float(e[6]), 1),
                round(float(e[7]), 1),
                int(e[8]),
                str(e[9]),
            ]
        )

    # Stratified visual cohort agent_meta (dense pids 0..n_vis-1!)
    agent_meta = [
        {
            "pid": spec.pid,
            "role_idx": spec.role_idx,
            "origin_idx": spec.origin_idx,
            "home_zone": spec.home_zone,
            "work_zone": spec.work_zone,
            "portal_id": spec.portal_id,
            "heat_sensitivity": round(spec.heat_sensitivity, 2),
        }
        for spec in agents[:n_vis]
    ]

    replay_payload = {
        "schema_version": "2.0",
        "scenario_id": scenario_id,
        "population": N,
        "population_visualized": n_vis,
        "visual_scale_factor": visual_scale_factor,
        "population_sources": pop_sources,
        "frame_interval_s": FRAME_INTERVAL_S,
        "num_frames": len(frames),
        "quantization_scale": QUANT_SCALE,
        "archetypes": list(ARCHETYPES),
        "origin_buckets": list(ORIGIN_BUCKETS),
        "states": list(STATES),
        "templates": list(TEMPLATES),
        "stay_kinds": list(STAY_KINDS),
        "agent_meta": agent_meta,
        "frames": frames,
        "encounter_sparks": encounter_sparks,
        "edge_hourly_flow": ehf_dict,
        "edge_flow_windows": edge_flow_windows,
        "stay_points": stay_points,
        "decision_catalog": decision_catalog,
        "agent_conversations": dict(agent_conversations),
        "timeline_decisions": timeline_decisions,
        "decision_events": decision_events,
    }

    summary_path = run_out_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    replay_path = run_out_dir / "replay_data.json.gz"
    with gzip.open(replay_path, "wt", encoding="utf-8", compresslevel=7) as gz:
        json.dump(replay_payload, gz, ensure_ascii=False, separators=(",", ":"))

    gz_mb = replay_path.stat().st_size / (1024 * 1024)
    if verbose:
        k = summary["kpis"]
        c = summary["commute_analysis"]
        print(
            f"[{scenario_id}] done in {wall_s:.1f}s | pop={N:,} (vis={n_vis:,}, 1:{visual_scale_factor}) "
            f"(train={rail_agents:,} gbs={gbs_agents:,} lw={lw_agents:,} self_cont={c['district_self_containment_share']:.2f}) | "
            f"bgu<->soroka={k['total_bgu_soroka_crossings']:,} bgu<->gavyam={k['total_bgu_gavyam_crossings']:,} rail_bridge={k['total_rail_bridge_crossings']:,} "
            f"cc_enc={k['cross_community_encounters']:,} delay={k['mean_gate_delay_s']}s "
            f"shade={k['mean_trip_shade']:.3f} ev18_23={eve_out:,} infill_poi={k['infill_poi_visits']:,} | "
            f"dec={telemetry['total_decisions']:,} live={telemetry['live_calls']:,} cat={len(decision_catalog):,} "
            f"convs={len(agent_conversations):,} tline={len(timeline_decisions):,} stays={len(stay_points)} "
            f"cache_hit={telemetry['cache_hit_rate']:.4f} | replay={gz_mb:.2f} MB",
            flush=True,
        )

    return summary


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run 24-hour real-scale Beer Sheva Innovation District ABM simulation (v4.0)."
    )
    parser.add_argument(
        "--scenario",
        default="all",
        choices=(*SCENARIO_IDS, "all"),
        help="Scenario ID to simulate, or 'all' (default: all).",
    )
    parser.add_argument(
        "--engine",
        default="mock",
        choices=("mock", "h2o"),
        help="Decision engine backend: 'mock' or 'h2o' (default: mock).",
    )
    parser.add_argument(
        "--population-spec",
        type=Path,
        default=None,
        help="Optional explicit path to population_spec.json (defaults to ephemeral/data-dir population_spec.json synthesized from QGIS).",
    )
    parser.add_argument(
        "--population",
        type=int,
        default=None,
        help="Optional explicit total population override (overrides population_spec.json total).",
    )
    parser.add_argument(
        "--visual-sample",
        type=int,
        default=4000,
        help="Stratified visual cohort size emitted to browser replay frames (default: 4000).",
    )
    parser.add_argument(
        "--infill-bonus",
        type=int,
        default=0,
        help="Optional extra agents in connected_mixed_use (default: 0 for apples-to-apples).",
    )
    parser.add_argument("--seed", type=int, default=42, help="CRN base random seed (default: 42).")
    parser.add_argument(
        "--endpoint",
        default=DEFAULT_ENDPOINT,
        help=f"H2O-Lightning-4B shim endpoint (default: {DEFAULT_ENDPOINT}).",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=SIM_DIR / "data",
        help="Directory containing world_<scenario>.json files.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=SIM_DIR / "data" / "runs",
        help="Output runs directory (default: simulation/data/runs).",
    )
    parser.add_argument("--step-s", type=int, default=10, help="Tier-0 time step in seconds (default: 10).")
    parser.add_argument(
        "--max-replay-events",
        type=int,
        default=700,
        help="Max decision events embedded into replay_data.json.gz (default: 700).",
    )
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help="Allow fallback heuristic if H2O endpoint errors (default: False).",
    )
    parser.add_argument(
        "--sync-qgis",
        action="store_true",
        help="Sync world_*.json, context_surroundings.json, population_spec.json, and population_from_qgis.json from QGIS GeoPackage into an ephemeral temp directory before simulating (auto-cleaned on exit).",
    )
    parser.add_argument(
        "--gpkg",
        type=Path,
        default=SIM_DIR / "data" / "qgis" / "street_networks.gpkg",
        help="Path to QGIS GeoPackage when --sync-qgis is enabled.",
    )
    parser.add_argument(
        "--use-qgis-density",
        action="store_true",
        help="Scale population totals and live-work shares from QGIS building occupancy (`population_from_qgis.json` / world meta).",
    )
    args = parser.parse_args(argv)

    if FRAME_INTERVAL_S % args.step_s != 0:
        raise ValueError(f"--step-s ({args.step_s}) must evenly divide {FRAME_INTERVAL_S}")

    scenarios = list(SCENARIO_IDS) if args.scenario == "all" else [args.scenario]

    missing_world = any(not (args.data_dir / f"world_{sid}.json").exists() for sid in scenarios)
    use_ephemeral_qgis = args.sync_qgis or (missing_world and args.gpkg.exists())

    tmp_ctx: Optional[tempfile.TemporaryDirectory[str]] = None
    try:
        if use_ephemeral_qgis:
            from sync_from_qgis import sync_from_qgis

            tmp_ctx = tempfile.TemporaryDirectory(prefix="incom_qgis_")
            effective_data_dir = Path(tmp_ctx.name)
            reason = "--sync-qgis enabled" if args.sync_qgis else "world JSON(s) absent in --data-dir"
            print(
                f"[simulate] {reason}: syncing {scenarios} from {args.gpkg} -> ephemeral {effective_data_dir}",
                flush=True,
            )
            sync_from_qgis(
                gpkg_path=args.gpkg,
                out_dir=effective_data_dir,
                ref_dir=None,
                scenarios=scenarios,
                skip_context=True,
                verify=True,
                verbose=True,
            )
        else:
            effective_data_dir = args.data_dir

        pop_spec_path = args.population_spec
        if pop_spec_path is None:
            cand_spec = effective_data_dir / "population_spec.json"
            if cand_spec.exists():
                pop_spec_path = cand_spec
            elif (args.data_dir / "population_spec.json").exists():
                pop_spec_path = args.data_dir / "population_spec.json"
        pop_spec = load_population_spec(pop_spec_path)
        qgis_pop_path = effective_data_dir / "population_from_qgis.json"
        for sid in scenarios:
            world_path = effective_data_dir / f"world_{sid}.json"
            if not world_path.exists():
                raise FileNotFoundError(f"World file not found: {world_path}")
            run_scenario(
                scenario_id=sid,
                world_path=world_path,
                out_dir=args.out_dir,
                engine=args.engine,
                endpoint=args.endpoint,
                base_population=args.population,
                infill_bonus=args.infill_bonus,
                pop_spec=pop_spec,
                visual_sample_size=args.visual_sample,
                seed=args.seed,
                step_s=args.step_s,
                max_replay_events=args.max_replay_events,
                allow_fallback=args.allow_fallback,
                use_qgis_density=args.use_qgis_density,
                qgis_pop_path=qgis_pop_path if qgis_pop_path.exists() else None,
            )
        return 0
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
