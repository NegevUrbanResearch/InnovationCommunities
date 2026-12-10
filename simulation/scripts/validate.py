#!/usr/bin/env python3
"""Independent verification suite for Beer Sheva Innovation District 24h ABM (v4.0).

Validates:
  --pop-spec : Cited real-world population_spec.json audit (Gate 0)
  --worlds   : Map, WGS84 projection, 3D building heights, portals & scenario delta integrity (Gate 1)
  --runs     : Real-scale population, stratified visual sampling, commute shift, agent conversations,
               timeline_decisions, heatmaps, live H2O-Lightning-4B provenance & causal checks (Gate 2)
  --all      : Run all gates together

Stdlib only (zero third-party dependencies required).
"""
from __future__ import annotations

import argparse
from collections import Counter, deque
import gzip
import json
import math
from pathlib import Path
import statistics
import sys
import tempfile
from typing import Any

SCENARIO_IDS = ("baseline", "open_boulevard", "connected_mixed_use")
ARCHETYPES = (
    "bgu_student",
    "bgu_faculty",
    "gavyam_worker",
    "soroka_staff",
    "soroka_visitor",
    "district_resident",
)
ORIGIN_BUCKETS = (
    "center_israel_train",
    "greater_beersheba_commuter",
    "adjacent_neighborhood_b",
    "district_live_work",
)
EXTERNAL_PORTAL_BUCKETS = (
    "center_israel_train",
    "greater_beersheba_commuter",
    "adjacent_neighborhood_b",
)
ALLOWED_PORTAL_MODES = {"rail", "car_bus", "walk_bike"}
STATES = (
    "walking",
    "waiting_gate",
    "dwelling_poi",
    "transit",
    "encounter",
    "indoor",
)
TEMPLATES = (
    "pick_route",
    "pick_destination",
    "stop_or_continue",
    "social_encounter",
    "barrier_crossing",
    "evening_stay_or_commute",
)
STAY_KINDS = (
    "cafe",
    "restaurant",
    "cafeteria",
    "supermarket",
    "shop",
    "kindergarten",
    "shaded_plaza",
    "promenade",
    "transit",
    "encounter_hub",
)
FLOW_WINDOWS = ("all_24h", "morning_07_10", "midday_11_15", "evening_18_23")
CANONICAL_ZONES = (
    "bgu_campus",
    "soroka_hospital",
    "gavyam_tech",
    "train_station",
    "neighborhood_b",
    "ben_gurion_blvd",
    "north_innovation_open",
)
ALLOWED_ZONES = set(CANONICAL_ZONES) | {"district_surround"}
ALLOWED_LANDMARK_KINDS = {
    "campus",
    "hospital",
    "boulevard",
    "bridge",
    "station",
    "tech_park",
    "neighborhood",
    "infill_hub",
    "plaza",
}
ALLOWED_BUILDING_CATEGORIES = {
    "bgu_academic",
    "bgu_student_center",
    "soroka_hospital",
    "gavyam_tech",
    "station",
    "residential",
    "commercial",
    "dormitory",
    "kindergarten",
    "mixed_use_infill",
    "mixed_use_highrise",
    "office_tower",
    "other",
}
ALLOWED_HEIGHT_SOURCES = {"osm_height", "osm_levels", "zone_default", "infill_plan"}
ALLOWED_BARRIER_KINDS = {
    "campus_fence",
    "hospital_fence",
    "tech_fence",
    "rail_corridor",
    "arterial_divider",
}
FENCE_BARRIER_KINDS = {"campus_fence", "hospital_fence", "tech_fence"}
ALLOWED_INTERVENTION_KINDS = {
    "pedestrian_promenade",
    "gate_removal",
    "rail_crossing",
    "mixed_use_infill",
    "shaded_plaza",
}
ALLOWED_EDGE_KINDS = {
    "footway",
    "promenade",
    "bridge",
    "crossing",
    "road",
    "path",
    "connector",
}
ALLOWED_CORRIDOR_TAGS = {
    None,
    "bgu_soroka_crossing",
    "rail_crossing",
    "ben_gurion_promenade",
    "campus_gate",
}
ALLOWED_POI_KINDS = {
    "cafe",
    "restaurant",
    "cafeteria",
    "supermarket",
    "shop",
    "kindergarten",
    "shaded_plaza",
    "train_station",
    "bus_stop",
    "campus_building",
    "hospital_entrance",
    "tech_office",
    "dormitory",
    "housing",
}
ALLOWED_PRICE_TIERS = {"free", "low", "mid", "high"}
LOCAL_AMENITY_KINDS = {"cafe", "restaurant", "supermarket", "shop", "kindergarten"}
REQUIRED_INFILL_POI_GROUPS = {
    "housing_or_dorm": {"housing", "dormitory"},
    "cafe": {"cafe"},
    "restaurant": {"restaurant"},
    "shop": {"shop"},
    "supermarket": {"supermarket"},
    "kindergarten": {"kindergarten"},
}


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def is_finite_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def read_json(path: Path) -> Any:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    at = (len(ordered) - 1) * pct / 100.0
    lo = math.floor(at)
    hi = math.ceil(at)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (at - lo)


def summarize_latency(values: list[float]) -> dict[str, Any]:
    clean = [float(v) for v in values if is_finite_num(v)]
    if not clean:
        return {"count": 0, "median_ms": None, "p95_ms": None, "p99_ms": None, "min_ms": None, "max_ms": None}
    return {
        "count": len(clean),
        "median_ms": round(statistics.median(clean), 2),
        "p95_ms": round(percentile(clean, 95) or 0.0, 2),
        "p99_ms": round(percentile(clean, 99) or 0.0, 2),
        "min_ms": round(min(clean), 2),
        "max_ms": round(max(clean), 2),
    }


def shannon_entropy(probs: list[float] | dict[str, float]) -> float:
    vals = probs.values() if isinstance(probs, dict) else probs
    h = 0.0
    for p in vals:
        if p > 0:
            h -= p * math.log(p)
    return h


# ---------------------------------------------------------------------------
# 2D Polygon & Segment Geometry Helpers (exact, zero external deps)
# ---------------------------------------------------------------------------

def poly_bbox(poly: list[list[float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def bboxes_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], eps: float = 0.1) -> bool:
    return not (a[2] <= b[0] + eps or b[2] <= a[0] + eps or a[3] <= b[1] + eps or b[3] <= a[1] + eps)


def point_in_polygon(pt: tuple[float, float], poly: list[list[float]]) -> bool:
    x, y = pt
    inside = False
    n = len(poly)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i][0], poly[i][1]
        xj, yj = poly[j][0], poly[j][1]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _orient(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def segments_properly_intersect(
    p1: tuple[float, float],
    p2: tuple[float, float],
    q1: tuple[float, float],
    q2: tuple[float, float],
    eps: float = 1e-6,
) -> bool:
    o1 = _orient(p1, p2, q1)
    o2 = _orient(p1, p2, q2)
    o3 = _orient(q1, q2, p1)
    o4 = _orient(q1, q2, p2)
    return ((o1 > eps and o2 < -eps) or (o1 < -eps and o2 > eps)) and (
        (o3 > eps and o4 < -eps) or (o3 < -eps and o4 > eps)
    )


def _strip_closing_vertex(poly: list[list[float]]) -> list[list[float]]:
    if len(poly) >= 2 and math.hypot(poly[0][0] - poly[-1][0], poly[0][1] - poly[-1][1]) < 1e-6:
        return poly[:-1]
    return poly


def polygons_overlap(poly_a: list[list[float]], poly_b: list[list[float]]) -> bool:
    pa = _strip_closing_vertex(poly_a)
    pb = _strip_closing_vertex(poly_b)
    if len(pa) < 3 or len(pb) < 3:
        return False
    cax = sum(p[0] for p in pa) / len(pa)
    cay = sum(p[1] for p in pa) / len(pa)
    cbx = sum(p[0] for p in pb) / len(pb)
    cby = sum(p[1] for p in pb) / len(pb)
    if point_in_polygon((cax, cay), pb) or point_in_polygon((cbx, cby), pa):
        return True
    for p in pa:
        ix = p[0] + (cax - p[0]) * 0.02
        iy = p[1] + (cay - p[1]) * 0.02
        if point_in_polygon((ix, iy), pb):
            return True
    for p in pb:
        ix = p[0] + (cbx - p[0]) * 0.02
        iy = p[1] + (cby - p[1]) * 0.02
        if point_in_polygon((ix, iy), pa):
            return True
    na, nb = len(pa), len(pb)
    for i in range(na):
        a1 = (pa[i][0], pa[i][1])
        a2 = (pa[(i + 1) % na][0], pa[(i + 1) % na][1])
        for j in range(nb):
            b1 = (pb[j][0], pb[j][1])
            b2 = (pb[(j + 1) % nb][0], pb[(j + 1) % nb][1])
            if segments_properly_intersect(a1, a2, b1, b2):
                return True
    return False


def segment_cuts_polygon_interior(
    p1: tuple[float, float],
    p2: tuple[float, float],
    poly: list[list[float]],
) -> bool:
    """True if interior of segment (p1, p2) enters building interior."""
    pa = _strip_closing_vertex(poly)
    if len(pa) < 3:
        return False
    # Sample interior fractions along segment (avoids false positives at boundary endpoints)
    for frac in (0.2, 0.35, 0.5, 0.65, 0.8):
        pt = (p1[0] + (p2[0] - p1[0]) * frac, p1[1] + (p2[1] - p1[1]) * frac)
        if point_in_polygon(pt, pa):
            return True
    # Also check if trimmed segment crosses >= 2 distinct polygon edges
    t1 = (p1[0] + (p2[0] - p1[0]) * 0.05, p1[1] + (p2[1] - p1[1]) * 0.05)
    t2 = (p1[0] + (p2[0] - p1[0]) * 0.95, p1[1] + (p2[1] - p1[1]) * 0.95)
    crossings = 0
    n = len(pa)
    for i in range(n):
        q1 = (pa[i][0], pa[i][1])
        q2 = (pa[(i + 1) % n][0], pa[(i + 1) % n][1])
        if segments_properly_intersect(t1, t2, q1, q2):
            crossings += 1
            if crossings >= 2:
                return True
    return False


# ---------------------------------------------------------------------------
# Gate 0: Real-World Population Specification & Citations Integrity (v4.0)
# ---------------------------------------------------------------------------

def validate_population_spec(data_dir: Path) -> dict[str, Any]:
    spec_path = data_dir / "population_spec.json"
    issues: list[dict[str, Any]] = []

    if not spec_path.exists():
        return {
            "gate": "pop_spec",
            "all_checks_pass": False,
            "checks": {"population_spec_exists": False},
            "stats": {},
            "issues": [{"kind": "missing_population_spec", "path": str(spec_path)}],
        }

    spec = read_json(spec_path)
    total_pop = spec.get("total_daily_population")
    vis_size = spec.get("visual_sample_size")
    vis_scale = spec.get("visual_scale_factor")
    arch_counts = spec.get("archetype_counts", {})
    origin_mat = spec.get("origin_matrix_by_scenario", {})
    sources = spec.get("sources", [])

    scale_ok = (
        isinstance(total_pop, int)
        and 15_000 <= total_pop <= 100_000
        and isinstance(vis_size, int)
        and 2_000 <= vis_size <= 6_000
        and is_finite_num(vis_scale)
        and abs(float(vis_scale) - (total_pop / vis_size)) <= 0.05
    )
    if not scale_ok:
        issues.append({"kind": "invalid_population_scale", "total_daily_population": total_pop, "visual_sample_size": vis_size, "visual_scale_factor": vis_scale})

    arch_ok = (
        isinstance(arch_counts, dict)
        and set(arch_counts.keys()) == set(ARCHETYPES)
        and all(isinstance(v, int) and v > 0 for v in arch_counts.values())
        and sum(arch_counts.values()) == total_pop
    )
    if not arch_ok:
        issues.append({"kind": "invalid_archetype_counts", "arch_counts": arch_counts})

    matrix_ok = isinstance(origin_mat, dict) and all(sid in origin_mat for sid in SCENARIO_IDS)
    totals_by_sc: dict[str, dict[str, int]] = {}
    if matrix_ok:
        for sid in SCENARIO_IDS:
            sc_m = origin_mat[sid]
            cnts = sc_m.get("counts", {})
            probs = sc_m.get("probabilities", {})
            tots = sc_m.get("totals_by_origin", {})
            col_sums = {o: 0 for o in ORIGIN_BUCKETS}
            for a in ARCHETYPES:
                rc = cnts.get(a, {})
                rp = probs.get(a, {})
                if set(rc.keys()) != set(ORIGIN_BUCKETS) or sum(rc.values()) != arch_counts.get(a, -1):
                    matrix_ok = False
                    issues.append({"kind": "origin_counts_row_mismatch", "scenario": sid, "archetype": a})
                    break
                if set(rp.keys()) != set(ORIGIN_BUCKETS) or abs(sum(float(v) for v in rp.values()) - 1.0) > 1e-3:
                    matrix_ok = False
                    issues.append({"kind": "origin_probs_row_mismatch", "scenario": sid, "archetype": a})
                    break
                for o in ORIGIN_BUCKETS:
                    col_sums[o] += int(rc[o])
                    if arch_counts.get(a, 0) > 0 and abs(rc[o] / arch_counts[a] - float(rp[o])) > 1e-3:
                        matrix_ok = False
                        issues.append({"kind": "origin_prob_count_mismatch", "scenario": sid, "archetype": a, "origin": o})
            if tots and tots != col_sums:
                matrix_ok = False
                issues.append({"kind": "totals_by_origin_mismatch", "scenario": sid, "declared": tots, "computed": col_sums})
            totals_by_sc[sid] = col_sums

    s1_s2_equal = matrix_ok and totals_by_sc.get("baseline") == totals_by_sc.get("open_boulevard")
    s3_shift_valid = False
    if matrix_ok:
        t1 = totals_by_sc["baseline"]
        t3 = totals_by_sc["connected_mixed_use"]
        ext1 = t1["center_israel_train"] + t1["greater_beersheba_commuter"]
        ext3 = t3["center_israel_train"] + t3["greater_beersheba_commuter"]
        s3_shift_valid = (
            t3["center_israel_train"] <= t1["center_israel_train"] * 0.80
            and t3["greater_beersheba_commuter"] <= t1["greater_beersheba_commuter"] * 0.80
            and ext3 < ext1
            and t3["district_live_work"] >= t1["district_live_work"] * 1.5
        )

    sources_ok = (
        isinstance(sources, list)
        and len(sources) >= 8
        and all(
            isinstance(s, dict)
            and bool(s.get("id"))
            and bool(s.get("title"))
            and isinstance(s.get("url"), str)
            and s["url"].startswith(("http://", "https://"))
            and bool(s.get("figure_used"))
            for s in sources
        )
    )
    if not sources_ok:
        issues.append({"kind": "invalid_or_insufficient_sources", "count": len(sources) if isinstance(sources, list) else 0})

    checks = {
        "population_spec_exists": True,
        "realistic_daily_scale_and_visual_factor": scale_ok,
        "archetype_counts_sum_to_total": arch_ok,
        "origin_matrices_valid_all_scenarios": matrix_ok,
        "s1_and_s2_origin_totals_identical": s1_s2_equal,
        "s3_commute_shift_grounded_and_significant": s3_shift_valid,
        "authoritative_cited_sources_present": sources_ok,
    }
    return {
        "gate": "pop_spec",
        "all_checks_pass": all(checks.values()),
        "checks": checks,
        "stats": {
            "total_daily_population": total_pop,
            "visual_sample_size": vis_size,
            "visual_scale_factor": vis_scale,
            "archetype_counts": arch_counts,
            "totals_by_scenario": totals_by_sc,
            "sources_count": len(sources) if isinstance(sources, list) else 0,
        },
        "issues": issues,
    }


# ---------------------------------------------------------------------------
# Gate 1: World & Scenario Integrity (v2.0)
# ---------------------------------------------------------------------------

def validate_single_world(path: Path, expected_scenario: str) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    issue_counts: Counter[str] = Counter()

    def add_issue(kind: str, **details: Any) -> None:
        issue_counts[kind] += 1
        if len(issues) < 40:
            issues.append({"kind": kind, **details})

    if not path.exists():
        return {
            "exists": False,
            "all_checks_pass": False,
            "checks": {"file_exists": False},
            "stats": {},
            "issue_counts": {"missing_file": 1},
            "issue_examples": [{"kind": "missing_file", "path": str(path)}],
        }

    world = read_json(path)
    required_top = {
        "meta",
        "zones",
        "landmarks",
        "portals",
        "buildings",
        "barriers",
        "interventions",
        "nodes",
        "edges",
        "pois",
    }
    missing_top = sorted(required_top - set(world.keys()))
    if missing_top:
        add_issue("missing_top_level_keys", missing=missing_top)

    meta = world.get("meta", {})
    zones = world.get("zones", {})
    landmarks = world.get("landmarks", [])
    portals = world.get("portals", [])
    buildings = world.get("buildings", [])
    barriers = world.get("barriers", [])
    interventions = world.get("interventions", [])
    nodes = world.get("nodes", [])
    edges = world.get("edges", [])
    pois = world.get("pois", [])

    # Meta & exact WGS84 projection checks
    bbox = meta.get("bbox", [])
    width_m = meta.get("width_m", 0)
    height_m = meta.get("height_m", 0)
    lat0 = meta.get("lat0")
    lon0 = meta.get("lon0")
    m_lat = meta.get("meters_per_deg_lat")
    m_lon = meta.get("meters_per_deg_lon")
    proj = meta.get("projection", {})

    meta_valid = (
        str(meta.get("schema_version", "")).startswith("2.")
        and meta.get("scenario_id") == expected_scenario
        and isinstance(bbox, list)
        and len(bbox) == 4
        and all(is_finite_num(v) for v in bbox)
        and bbox[0] < bbox[2]
        and bbox[1] < bbox[3]
        and 31.20 <= bbox[0] <= 31.30
        and 34.75 <= bbox[1] <= 34.85
        and is_finite_num(width_m)
        and float(width_m) > 1000
        and is_finite_num(height_m)
        and float(height_m) > 1000
        and is_finite_num(m_lat)
        and float(m_lat) > 100000
        and is_finite_num(m_lon)
        and float(m_lon) > 80000
    )
    if not meta_valid:
        add_issue("invalid_meta", schema_version=meta.get("schema_version"), scenario_id=meta.get("scenario_id"), bbox=bbox)

    projection_valid = (
        isinstance(proj, dict)
        and is_finite_num(proj.get("lat0"))
        and is_finite_num(proj.get("lon0"))
        and is_finite_num(proj.get("meters_per_deg_lat"))
        and is_finite_num(proj.get("meters_per_deg_lon"))
        and abs(float(proj["lat0"]) - float(lat0 or 0)) < 1e-6
        and abs(float(proj["lon0"]) - float(lon0 or 0)) < 1e-6
        and abs(float(proj["meters_per_deg_lat"]) - float(m_lat or 0)) < 1e-2
        and abs(float(proj["meters_per_deg_lon"]) - float(m_lon or 0)) < 1e-2
        and isinstance(proj.get("center_lonlat"), list)
        and len(proj["center_lonlat"]) == 2
        and isinstance(proj.get("bounds_lonlat"), list)
        and len(proj["bounds_lonlat"]) == 2
    )
    if not projection_valid:
        add_issue("invalid_projection_metadata", projection=proj)

    W = float(width_m) if is_finite_num(width_m) else 0.0
    H = float(height_m) if is_finite_num(height_m) else 0.0
    coord_tol = 60.0

    def xy_to_lonlat(x: float, y: float) -> tuple[float, float]:
        return float(lon0) + x / float(m_lon), float(lat0) + y / float(m_lat)

    # Zones
    missing_zones = [z for z in CANONICAL_ZONES if z not in zones]
    if missing_zones:
        add_issue("missing_zones", missing=missing_zones)
    zones_valid = not missing_zones
    for zid, zobj in zones.items():
        poly = zobj.get("polygon", [])
        zb = zobj.get("bbox", [])
        zc = zobj.get("centroid", [])
        if len(poly) < 3 or len(zb) != 4 or len(zc) != 2 or not all(is_finite_num(v) for v in zb + zc):
            zones_valid = False
            add_issue("invalid_zone_geometry", zone=zid)

    # Landmarks (including lonlat accuracy)
    landmarks_in_bbox = bool(landmarks)
    for lm in landmarks:
        lx, ly = lm.get("x"), lm.get("y")
        if not (is_finite_num(lx) and is_finite_num(ly) and -5.0 <= lx <= W + 5.0 and -5.0 <= ly <= H + 5.0):
            landmarks_in_bbox = False
            add_issue("landmark_outside_bbox", id=lm.get("id"), x=lx, y=ly)
        if lm.get("kind") not in ALLOWED_LANDMARK_KINDS:
            add_issue("unknown_landmark_kind", id=lm.get("id"), kind=lm.get("kind"))
        ll = lm.get("lonlat")
        if meta_valid and (not isinstance(ll, list) or len(ll) != 2 or not all(is_finite_num(v) for v in ll)):
            landmarks_in_bbox = False
            add_issue("landmark_missing_lonlat", id=lm.get("id"))
        elif meta_valid and is_finite_num(lx) and is_finite_num(ly):
            exp_lon, exp_lat = xy_to_lonlat(float(lx), float(ly))
            if abs(float(ll[0]) - exp_lon) > 1e-4 or abs(float(ll[1]) - exp_lat) > 1e-4:
                landmarks_in_bbox = False
                add_issue("landmark_lonlat_mismatch", id=lm.get("id"), got=ll, expected=[round(exp_lon, 6), round(exp_lat, 6)])

    # Nodes
    n_nodes = len(nodes)
    dense_node_ids = True
    node_coords_valid = True
    gate_delays = []
    for i, node in enumerate(nodes):
        if node.get("id") != i:
            dense_node_ids = False
            add_issue("non_dense_node_id", index=i, id=node.get("id"))
        nx, ny = node.get("x"), node.get("y")
        if not (is_finite_num(nx) and is_finite_num(ny) and -coord_tol <= nx <= W + coord_tol and -coord_tol <= ny <= H + coord_tol):
            node_coords_valid = False
            add_issue("node_out_of_bounds", id=node.get("id"), x=nx, y=ny)
        gd = node.get("gate_delay_s", 0.0)
        if not is_finite_num(gd) or gd < 0:
            add_issue("invalid_gate_delay", id=node.get("id"), gate_delay_s=gd)
        else:
            gate_delays.append(float(gd))
        if node.get("zone") not in ALLOWED_ZONES:
            add_issue("unknown_node_zone", id=node.get("id"), zone=node.get("zone"))

    # Portals (new in v2.0)
    portals_valid = isinstance(portals, list) and len(portals) >= 3
    portal_buckets_seen: Counter[str] = Counter()
    portal_snap_valid = True
    for pt in portals:
        ob = pt.get("origin_bucket")
        mode = pt.get("mode")
        px, py = pt.get("x"), pt.get("y")
        ll = pt.get("lonlat")
        nid = pt.get("node_id")
        wt = pt.get("weight")
        if ob not in EXTERNAL_PORTAL_BUCKETS:
            portals_valid = False
            add_issue("invalid_portal_origin_bucket", id=pt.get("id"), origin_bucket=ob)
        else:
            portal_buckets_seen[ob] += 1
        if mode not in ALLOWED_PORTAL_MODES or not is_finite_num(wt) or float(wt) <= 0:
            portals_valid = False
            add_issue("invalid_portal_mode_or_weight", id=pt.get("id"), mode=mode, weight=wt)
        if not (is_finite_num(px) and is_finite_num(py) and -coord_tol <= px <= W + coord_tol and -coord_tol <= py <= H + coord_tol):
            portals_valid = False
            add_issue("portal_out_of_bounds", id=pt.get("id"), x=px, y=py)
        elif meta_valid and isinstance(ll, list) and len(ll) == 2 and all(is_finite_num(v) for v in ll):
            exp_lon, exp_lat = xy_to_lonlat(float(px), float(py))
            if abs(float(ll[0]) - exp_lon) > 1e-4 or abs(float(ll[1]) - exp_lat) > 1e-4:
                portals_valid = False
                add_issue("portal_lonlat_mismatch", id=pt.get("id"), got=ll)
        else:
            portals_valid = False
            add_issue("portal_missing_lonlat", id=pt.get("id"))
        if not (isinstance(nid, int) and 0 <= nid < n_nodes):
            portal_snap_valid = False
            add_issue("invalid_portal_node_id", id=pt.get("id"), node_id=nid)
    all_external_portal_buckets_covered = all(portal_buckets_seen[b] >= 1 for b in EXTERNAL_PORTAL_BUCKETS)
    if not all_external_portal_buckets_covered:
        add_issue("missing_portal_buckets", seen=dict(portal_buckets_seen))

    # Edges + adjacency
    n_edges = len(edges)
    dense_edge_ids = True
    edges_valid = True
    adj: list[list[int]] = [[] for _ in range(n_nodes)]
    corridor_counts: Counter[str | None] = Counter()
    promenade_edges = []
    bgu_soroka_edges = []
    rail_edges = []
    gate_edges = []
    new_scenario_edges = []
    endpoint_mismatch_count = 0

    for j, edge in enumerate(edges):
        if edge.get("id") != j:
            dense_edge_ids = False
            add_issue("non_dense_edge_id", index=j, id=edge.get("id"))
        u, v = edge.get("u"), edge.get("v")
        if not (isinstance(u, int) and isinstance(v, int) and 0 <= u < n_nodes and 0 <= v < n_nodes and u != v):
            edges_valid = False
            add_issue("invalid_edge_endpoints", edge_id=edge.get("id"), u=u, v=v)
            continue
        adj[u].append(v)
        adj[v].append(u)

        length_m = edge.get("length_m")
        shade = edge.get("shade")
        width_e = edge.get("width_m")
        friction = edge.get("barrier_friction_s", 0.0)
        pts = edge.get("points", [])
        if not (
            is_finite_num(length_m)
            and float(length_m) > 0
            and is_finite_num(shade)
            and 0.0 <= float(shade) <= 1.0
            and is_finite_num(width_e)
            and float(width_e) > 0
            and is_finite_num(friction)
            and float(friction) >= 0.0
            and isinstance(pts, list)
            and len(pts) >= 2
        ):
            edges_valid = False
            add_issue("invalid_edge_attributes", edge_id=j, length_m=length_m, shade=shade, width_m=width_e, friction=friction)

        if len(pts) >= 2 and dense_node_ids and u < n_nodes and v < n_nodes:
            nu, nv = nodes[u], nodes[v]
            d_start = math.hypot(pts[0][0] - nu["x"], pts[0][1] - nu["y"])
            d_end = math.hypot(pts[-1][0] - nv["x"], pts[-1][1] - nv["y"])
            if max(d_start, d_end) > 5.0:
                endpoint_mismatch_count += 1
                add_issue("edge_points_endpoint_mismatch", edge_id=j, d_start=round(d_start, 2), d_end=round(d_end, 2))

        if edge.get("kind") not in ALLOWED_EDGE_KINDS:
            edges_valid = False
            add_issue("unknown_edge_kind", edge_id=j, kind=edge.get("kind"))
        ctag = edge.get("corridor_tag")
        if ctag not in ALLOWED_CORRIDOR_TAGS:
            edges_valid = False
            add_issue("unknown_corridor_tag", edge_id=j, corridor_tag=ctag)
        corridor_counts[ctag] += 1
        if edge.get("is_promenade") or ctag == "ben_gurion_promenade":
            promenade_edges.append(edge)
        if ctag == "bgu_soroka_crossing":
            bgu_soroka_edges.append(edge)
        if ctag == "rail_crossing":
            rail_edges.append(edge)
        if edge.get("is_gate_link") or ctag == "campus_gate":
            gate_edges.append(edge)
        if edge.get("is_new_in_scenario"):
            new_scenario_edges.append(edge)

    # Single connected component BFS
    visited = 0
    num_components = 0
    if n_nodes > 0:
        seen = [False] * n_nodes
        for start in range(n_nodes):
            if seen[start]:
                continue
            num_components += 1
            q = deque([start])
            seen[start] = True
            comp_size = 0
            while q:
                cur = q.popleft()
                comp_size += 1
                for nxt in adj[cur]:
                    if not seen[nxt]:
                        seen[nxt] = True
                        q.append(nxt)
            if num_components == 1:
                visited = comp_size
    single_component = (n_nodes > 0 and num_components == 1 and visited == n_nodes)
    if not single_component:
        add_issue("disconnected_pedestrian_graph", num_components=num_components, largest_visited=visited, total_nodes=n_nodes)

    # Buildings (with v2.0 3D height_m, levels, height_source checks)
    buildings_valid = True
    building_heights_valid = True
    building_node_snap_valid = True
    infill_buildings = []
    existing_buildings = []
    building_categories: Counter[str] = Counter()
    height_sources: Counter[str] = Counter()
    heights_all: list[float] = []

    for b in buildings:
        cat = b.get("category")
        building_categories[cat] += 1
        if cat not in ALLOWED_BUILDING_CATEGORIES:
            buildings_valid = False
            add_issue("unknown_building_category", id=b.get("id"), category=cat)
        if b.get("zone") not in ALLOWED_ZONES:
            buildings_valid = False
            add_issue("unknown_building_zone", id=b.get("id"), zone=b.get("zone"))
        fp = b.get("footprint", [])
        area = b.get("area_m2")
        nid = b.get("node_id")
        hm = b.get("height_m")
        lv = b.get("levels")
        hs = b.get("height_source")
        if len(fp) < 3 or not is_finite_num(area) or float(area) <= 0:
            buildings_valid = False
            add_issue("invalid_building_geometry", id=b.get("id"), vertices=len(fp), area_m2=area)
        if not (isinstance(nid, int) and 0 <= nid < n_nodes):
            building_node_snap_valid = False
            add_issue("invalid_building_node_id", id=b.get("id"), node_id=nid)
        if not (
            is_finite_num(hm)
            and 2.5 <= float(hm) <= 150.0
            and isinstance(lv, int)
            and lv >= 1
            and hs in ALLOWED_HEIGHT_SOURCES
        ):
            building_heights_valid = False
            add_issue("invalid_building_3d_height", id=b.get("id"), height_m=hm, levels=lv, height_source=hs)
        else:
            heights_all.append(float(hm))
            height_sources[str(hs)] += 1
        if b.get("is_infill"):
            infill_buildings.append(b)
        else:
            existing_buildings.append(b)

    real_osm_height_count = height_sources["osm_height"] + height_sources["osm_levels"]
    has_real_osm_heights = real_osm_height_count >= 100

    # Infill overlap check (against existing OSM buildings AND against other infill buildings)
    infill_osm_overlaps = 0
    infill_self_overlaps = 0
    all_bldg_bboxes = [(b, poly_bbox(b["footprint"])) for b in buildings if len(b.get("footprint", [])) >= 3]
    if infill_buildings:
        existing_bboxes = [(b, poly_bbox(b["footprint"])) for b in existing_buildings if len(b.get("footprint", [])) >= 3]
        infill_bboxes = [(b, poly_bbox(b["footprint"])) for b in infill_buildings if len(b.get("footprint", [])) >= 3]
        for ib, ibbox in infill_bboxes:
            for eb, ebbox in existing_bboxes:
                if bboxes_overlap(ibbox, ebbox) and polygons_overlap(ib["footprint"], eb["footprint"]):
                    infill_osm_overlaps += 1
                    add_issue("infill_overlaps_osm_building", infill_id=ib.get("id"), osm_building_id=eb.get("id"))
        for idx in range(len(infill_bboxes)):
            ib1, bb1 = infill_bboxes[idx]
            for jdx in range(idx + 1, len(infill_bboxes)):
                ib2, bb2 = infill_bboxes[jdx]
                if bboxes_overlap(bb1, bb2) and polygons_overlap(ib1["footprint"], ib2["footprint"]):
                    infill_self_overlaps += 1
                    add_issue("infill_overlaps_infill_building", infill_a=ib1.get("id"), infill_b=ib2.get("id"))

    # Synthetic edge building-clearance check (0 synthetic edges cutting through buildings)
    synthetic_edge_bldg_hits = 0
    if new_scenario_edges:
        for edge in new_scenario_edges:
            if edge.get("is_bridge"):
                # Bridges span above rail/roads, skip only non-building clearance? Still shouldn't hit buildings!
                pass
            pts = edge.get("points", [])
            for a, b_pt in zip(pts, pts[1:]):
                p1 = (float(a[0]), float(a[1]))
                p2 = (float(b_pt[0]), float(b_pt[1]))
                seg_bb = (min(p1[0], p2[0]), min(p1[1], p2[1]), max(p1[0], p2[0]), max(p1[1], p2[1]))
                for bldg, bbb in all_bldg_bboxes:
                    if bboxes_overlap(seg_bb, bbb, eps=0.0) and segment_cuts_polygon_interior(p1, p2, bldg["footprint"]):
                        synthetic_edge_bldg_hits += 1
                        add_issue("synthetic_edge_cuts_building", edge_id=edge.get("id"), building_id=bldg.get("id"), kind=edge.get("kind"))
                        break

    # POIs
    pois_valid = bool(pois)
    poi_node_snap_valid = True
    poi_kinds: Counter[str] = Counter()
    infill_poi_kinds: Counter[str] = Counter()
    infill_pois = []
    for p in pois:
        kind = p.get("kind")
        poi_kinds[kind] += 1
        if kind not in ALLOWED_POI_KINDS:
            pois_valid = False
            add_issue("unknown_poi_kind", id=p.get("id"), kind=kind)
        if p.get("price_tier") not in ALLOWED_PRICE_TIERS:
            pois_valid = False
            add_issue("unknown_poi_price_tier", id=p.get("id"), price_tier=p.get("price_tier"))
        px, py = p.get("x"), p.get("y")
        oh, ch = p.get("open_hour"), p.get("close_hour")
        sh = p.get("shade")
        cap = p.get("capacity")
        nid = p.get("node_id")
        if not (
            is_finite_num(px)
            and is_finite_num(py)
            and -coord_tol <= px <= W + coord_tol
            and -coord_tol <= py <= H + coord_tol
            and is_finite_num(oh)
            and is_finite_num(ch)
            and 0.0 <= oh <= ch <= 24.0
            and is_finite_num(sh)
            and 0.0 <= sh <= 1.0
            and isinstance(cap, int)
            and cap > 0
        ):
            pois_valid = False
            add_issue("invalid_poi_attributes", id=p.get("id"), open_hour=oh, close_hour=ch, shade=sh, capacity=cap)
        if not (isinstance(nid, int) and 0 <= nid < n_nodes):
            poi_node_snap_valid = False
            add_issue("invalid_poi_node_id", id=p.get("id"), node_id=nid)
        if p.get("is_infill"):
            infill_pois.append(p)
            infill_poi_kinds[kind] += 1

    # Barriers & interventions
    barriers_valid = True
    active_barriers = []
    active_fences = []
    barriers_by_id = {}
    for bar in barriers:
        bid = bar.get("id")
        barriers_by_id[bid] = bar
        if bar.get("kind") not in ALLOWED_BARRIER_KINDS or len(bar.get("points", [])) < 2 or not isinstance(bar.get("active"), bool):
            barriers_valid = False
            add_issue("invalid_barrier", id=bid, kind=bar.get("kind"))
        if bar.get("active"):
            active_barriers.append(bar)
            if bar.get("kind") in FENCE_BARRIER_KINDS:
                active_fences.append(bar)

    interventions_valid = True
    intervention_kinds: Counter[str] = Counter()
    for inv in interventions:
        ikind = inv.get("kind")
        intervention_kinds[ikind] += 1
        if ikind not in ALLOWED_INTERVENTION_KINDS or not inv.get("geometry"):
            interventions_valid = False
            add_issue("invalid_intervention", id=inv.get("id"), kind=ikind)

    # Meta stats consistency
    mstats = meta.get("stats", {})
    stats_consistent = True
    if mstats:
        expected_pairs = [
            ("nodes", n_nodes),
            ("edges", n_edges),
            ("buildings", len(buildings)),
            ("pois", len(pois)),
            ("portals", len(portals)),
            ("barriers_active", len(active_barriers)),
            ("interventions", len(interventions)),
            ("infill_buildings", len(infill_buildings)),
            ("infill_pois", len(infill_pois)),
        ]
        for k, actual in expected_pairs:
            if k in mstats and mstats[k] != actual:
                stats_consistent = False
                add_issue("meta_stats_mismatch", field=k, meta_val=mstats[k], actual=actual)

    bgu_soroka_frictions = [float(e.get("barrier_friction_s", 0.0)) for e in bgu_soroka_edges]
    promenade_shades = [float(e.get("shade", 0.0)) for e in promenade_edges]
    all_edge_shades = [float(e.get("shade", 0.0)) for e in edges if is_finite_num(e.get("shade"))]

    checks = {
        "file_exists": True,
        "schema_top_level_complete": not missing_top,
        "meta_valid_v2": meta_valid,
        "wgs84_projection_valid": projection_valid,
        "all_canonical_zones_present_and_valid": zones_valid,
        "landmarks_present_and_in_bbox": landmarks_in_bbox,
        "portals_valid_and_all_external_buckets_covered": portals_valid and all_external_portal_buckets_covered,
        "all_portals_snapped_to_graph": portal_snap_valid,
        "osm_building_coverage_gt_800": len(existing_buildings) > 800,
        "osm_edge_coverage_gt_500": n_edges > 500,
        "dense_node_ids": dense_node_ids,
        "node_coords_in_bounds": node_coords_valid,
        "dense_edge_ids": dense_edge_ids,
        "edges_valid": edges_valid,
        "edge_polylines_match_endpoints": endpoint_mismatch_count == 0,
        "single_connected_pedestrian_component": single_component,
        "buildings_valid": buildings_valid,
        "all_buildings_have_valid_3d_heights": building_heights_valid and has_real_osm_heights,
        "all_buildings_snapped_to_graph": building_node_snap_valid,
        "pois_valid": pois_valid,
        "all_pois_snapped_to_graph": poi_node_snap_valid,
        "barriers_valid": barriers_valid,
        "interventions_valid": interventions_valid,
        "meta_stats_consistent": stats_consistent,
        "no_infill_osm_building_overlap": infill_osm_overlaps == 0,
        "no_infill_self_overlap": infill_self_overlaps == 0,
        "no_synthetic_edges_cutting_buildings": synthetic_edge_bldg_hits == 0,
    }

    return {
        "exists": True,
        "all_checks_pass": all(checks.values()),
        "checks": checks,
        "stats": {
            "schema_version": meta.get("schema_version"),
            "width_m": round(W, 1),
            "height_m": round(H, 1),
            "nodes": n_nodes,
            "edges": n_edges,
            "buildings_total": len(buildings),
            "buildings_osm": len(existing_buildings),
            "buildings_infill": len(infill_buildings),
            "height_sources": dict(height_sources),
            "mean_building_height_m": round(statistics.mean(heights_all), 2) if heights_all else None,
            "max_building_height_m": round(max(heights_all), 1) if heights_all else None,
            "portals_total": len(portals),
            "portals_by_bucket": dict(portal_buckets_seen),
            "pois_total": len(pois),
            "pois_infill": len(infill_pois),
            "poi_kinds": dict(poi_kinds),
            "infill_poi_kinds": dict(infill_poi_kinds),
            "landmarks": len(landmarks),
            "barriers_total": len(barriers),
            "barriers_active": len(active_barriers),
            "active_fence_ids": sorted(b["id"] for b in active_fences),
            "active_barrier_ids": sorted(b["id"] for b in active_barriers),
            "interventions": len(interventions),
            "intervention_kinds": dict(intervention_kinds),
            "bgu_soroka_crossing_edges": len(bgu_soroka_edges),
            "bgu_soroka_mean_friction_s": round(statistics.mean(bgu_soroka_frictions), 2) if bgu_soroka_frictions else None,
            "promenade_edges": len(promenade_edges),
            "promenade_mean_shade": round(statistics.mean(promenade_shades), 3) if promenade_shades else None,
            "rail_crossing_edges": len(rail_edges),
            "gate_link_edges": len(gate_edges),
            "max_node_gate_delay_s": round(max(gate_delays), 2) if gate_delays else 0.0,
            "mean_edge_shade": round(statistics.mean(all_edge_shades), 3) if all_edge_shades else None,
            "infill_osm_overlaps": infill_osm_overlaps,
            "infill_self_overlaps": infill_self_overlaps,
            "synthetic_edge_bldg_hits": synthetic_edge_bldg_hits,
        },
        "issue_counts": dict(issue_counts),
        "issue_examples": issues,
        "_barriers_by_id": barriers_by_id,
    }


def validate_worlds(data_dir: Path) -> dict[str, Any]:
    per_scenario: dict[str, Any] = {}
    for sid in SCENARIO_IDS:
        per_scenario[sid] = validate_single_world(data_dir / f"world_{sid}.json", sid)

    delta_checks: dict[str, bool] = {}
    delta_details: dict[str, Any] = {}

    if all(per_scenario[sid]["exists"] for sid in SCENARIO_IDS):
        s1 = per_scenario["baseline"]["stats"]
        s2 = per_scenario["open_boulevard"]["stats"]
        s3 = per_scenario["connected_mixed_use"]["stats"]
        b1 = per_scenario["baseline"]["_barriers_by_id"]
        b2 = per_scenario["open_boulevard"]["_barriers_by_id"]

        s1_cross = s1["bgu_soroka_crossing_edges"]
        s2_cross = s2["bgu_soroka_crossing_edges"]
        s1_fric = s1["bgu_soroka_mean_friction_s"] or 0.0
        s2_fric = s2["bgu_soroka_mean_friction_s"] if s2["bgu_soroka_mean_friction_s"] is not None else 999.0

        delta_checks["s2_adds_ben_gurion_crossings"] = (s2_cross >= 8 and s2_cross > s1_cross)
        delta_checks["s2_lowers_ben_gurion_friction"] = (s1_fric > 10.0 and s2_fric <= 1.0 and s2_fric < s1_fric)
        delta_checks["s2_adds_shaded_promenade"] = (
            s2["promenade_edges"] > 0
            and (s2["promenade_mean_shade"] or 0.0) >= 0.70
            and s2["intervention_kinds"].get("pedestrian_promenade", 0) >= 1
        )
        delta_checks["s2_deactivates_ben_gurion_barriers_vs_s1"] = (s2["barriers_active"] < s1["barriers_active"])
        delta_checks["s2_keeps_rail_crossings_equal_to_s1"] = (s2["rail_crossing_edges"] == s1["rail_crossing_edges"])
        delta_checks["s2_keeps_zero_infill"] = (s2["buildings_infill"] == 0 and s2["pois_infill"] == 0)

        north_tech_ids = [
            bid
            for bid, bar in b1.items()
            if bar.get("active")
            and (
                bar.get("kind") in {"tech_fence", "rail_corridor"}
                or "gavyam" in bid.lower()
                or "rail" in bid.lower()
                or "perimeter_other" in bid.lower()
            )
            and "soroka_north" not in bid.lower()
            and "bgu_south" not in bid.lower()
            and "ben_gurion" not in bid.lower()
        ]
        s2_north_preserved = all(b2.get(bid, {}).get("active", False) for bid in north_tech_ids)
        delta_checks["s2_keeps_northern_rail_and_gavyam_fences_intact"] = bool(north_tech_ids) and s2_north_preserved

        delta_checks["s3_removes_all_perimeter_fences"] = (len(s3["active_fence_ids"]) == 0)
        delta_checks["s3_reduces_active_barriers_vs_s2"] = (s3["barriers_active"] < s2["barriers_active"])
        delta_checks["s3_removes_node_gate_delays"] = (s3["max_node_gate_delay_s"] <= 0.01)
        delta_checks["s3_adds_rail_crossings"] = (s3["rail_crossing_edges"] >= 4 and s3["rail_crossing_edges"] > s1["rail_crossing_edges"])
        delta_checks["s3_keeps_ben_gurion_promenade"] = (s3["promenade_edges"] > 0 and s3["bgu_soroka_crossing_edges"] >= 8)
        delta_checks["s3_adds_infill_buildings"] = (s3["buildings_infill"] >= 10)

        infill_kinds_present = set(s3["infill_poi_kinds"].keys())
        missing_infill_groups = [
            g for g, kinds in REQUIRED_INFILL_POI_GROUPS.items() if not (kinds & infill_kinds_present)
        ]
        delta_checks["s3_adds_all_mixed_use_infill_poi_types"] = (len(missing_infill_groups) == 0)

        delta_details = {
            "bgu_soroka_crossing_edges": {"s1": s1_cross, "s2": s2_cross, "s3": s3["bgu_soroka_crossing_edges"]},
            "bgu_soroka_mean_friction_s": {"s1": s1_fric, "s2": s2_fric, "s3": s3["bgu_soroka_mean_friction_s"]},
            "rail_crossing_edges": {"s1": s1["rail_crossing_edges"], "s2": s2["rail_crossing_edges"], "s3": s3["rail_crossing_edges"]},
            "barriers_active": {"s1": s1["barriers_active"], "s2": s2["barriers_active"], "s3": s3["barriers_active"]},
            "north_tech_barriers_checked_in_s2": north_tech_ids,
            "s3_remaining_active_fences": s3["active_fence_ids"],
            "s3_infill_buildings": s3["buildings_infill"],
            "s3_infill_pois": s3["pois_infill"],
            "s3_missing_infill_poi_groups": missing_infill_groups,
        }
    else:
        delta_checks["all_three_worlds_present"] = False

    for sid in SCENARIO_IDS:
        per_scenario[sid].pop("_barriers_by_id", None)

    all_pass = all(per_scenario[sid]["all_checks_pass"] for sid in SCENARIO_IDS) and all(delta_checks.values())
    return {
        "gate": "worlds",
        "all_checks_pass": all_pass,
        "scenarios": per_scenario,
        "delta_checks": delta_checks,
        "delta_details": delta_details,
    }


# ---------------------------------------------------------------------------
# Gate 2: Simulation, Commute Shift, Conversations, Heatmaps & H2O Provenance
# ---------------------------------------------------------------------------

def _extract_probability_source(call: dict[str, Any]) -> str | None:
    if isinstance(call.get("probability_source"), str):
        return call["probability_source"]
    resp = call.get("response")
    if isinstance(resp, dict):
        if isinstance(resp.get("probability_source"), str):
            return resp["probability_source"]
        answers = resp.get("answers")
        if isinstance(answers, dict):
            for ans in answers.values():
                if isinstance(ans, dict) and isinstance(ans.get("probability_source"), str):
                    return ans["probability_source"]
    return None


def _extract_model_name(call: dict[str, Any]) -> str:
    for candidate in (
        call.get("model"),
        (call.get("response") or {}).get("model") if isinstance(call.get("response"), dict) else None,
        (call.get("request") or {}).get("model") if isinstance(call.get("request"), dict) else None,
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


def validate_single_run(
    run_dir: Path,
    world_path: Path,
    scenario_id: str,
    require_live: bool,
    min_pop: int,
) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    issue_counts: Counter[str] = Counter()

    def add_issue(kind: str, **details: Any) -> None:
        issue_counts[kind] += 1
        if len(issues) < 40:
            issues.append({"kind": kind, **details})

    summary_path = run_dir / "summary.json"
    replay_path = run_dir / "replay_data.json.gz"
    calls_path = run_dir / "calls.jsonl"

    missing_files = [p.name for p in (summary_path, replay_path, calls_path) if not p.exists()]
    if missing_files:
        return {
            "exists": False,
            "all_checks_pass": False,
            "checks": {"required_run_files_exist": False},
            "metrics": {},
            "issue_counts": {"missing_run_files": len(missing_files)},
            "issue_examples": [{"kind": "missing_run_files", "missing": missing_files, "dir": str(run_dir)}],
        }

    summary = read_json(summary_path)
    replay = read_json(replay_path)
    world = read_json(world_path) if world_path.exists() else {}
    W = float(world.get("meta", {}).get("width_m", 3000.0))
    H = float(world.get("meta", {}).get("height_m", 2500.0))
    n_world_edges = len(world.get("edges", []))

    # --- summary.json checks ---
    pop = summary.get("population", 0)
    pop_vis = summary.get("population_visualized", pop)
    vis_scale = summary.get("visual_scale_factor", round(pop / pop_vis, 2) if isinstance(pop, int) and isinstance(pop_vis, int) and pop_vis > 0 else 1.0)
    pop_sources = summary.get("population_sources", [])
    pop_by_arch = summary.get("population_by_archetype", {})
    hourly = summary.get("hourly", [])
    enc_mat = summary.get("encounter_matrix", {})
    arch_stats = summary.get("archetype_stats", {})
    kpis = summary.get("kpis", {})
    telemetry = summary.get("h2o_telemetry", {})
    poi_summary = summary.get("poi_summary", {})
    commute = summary.get("commute_analysis", {})
    featured = summary.get("featured_agents", [])

    scale_ok = isinstance(pop, int) and pop >= min_pop
    is_sampled = isinstance(pop, int) and isinstance(pop_vis, int) and 0 < pop_vis < pop
    vis_sampling_ok = (
        isinstance(pop_vis, int)
        and 0 < pop_vis <= pop
        and is_finite_num(vis_scale)
        and abs(float(vis_scale) - (pop / pop_vis)) <= 0.15
        and (not is_sampled or 1000 <= pop_vis <= 8000)
    )
    if not vis_sampling_ok:
        add_issue("invalid_visual_sampling_metadata", pop=pop, pop_vis=pop_vis, vis_scale=vis_scale)

    pop_sources_ok = (
        isinstance(pop_sources, list)
        and (pop < 15_000 or (len(pop_sources) >= 5 and all(isinstance(s, dict) and s.get("url") for s in pop_sources)))
    )
    if not pop_sources_ok:
        add_issue("missing_or_invalid_population_sources", count=len(pop_sources) if isinstance(pop_sources, list) else 0)

    pop_arch_ok = (
        set(pop_by_arch.keys()) == set(ARCHETYPES)
        and all(isinstance(v, int) and v >= 0 for v in pop_by_arch.values())
        and sum(pop_by_arch.values()) == pop
    )

    # Commute analysis v2.0 checks
    counts_by_origin = commute.get("counts_by_origin", {}) if isinstance(commute, dict) else {}
    shares_by_origin = commute.get("shares_by_origin", {}) if isinstance(commute, dict) else {}
    by_orig_arch = commute.get("by_origin_and_archetype", {}) if isinstance(commute, dict) else {}
    commute_ok = (
        isinstance(commute, dict)
        and commute.get("origin_buckets") == list(ORIGIN_BUCKETS)
        and set(counts_by_origin.keys()) == set(ORIGIN_BUCKETS)
        and all(isinstance(v, int) and v >= 0 for v in counts_by_origin.values())
        and sum(counts_by_origin.values()) == pop
        and set(shares_by_origin.keys()) == set(ORIGIN_BUCKETS)
        and all(is_finite_num(v) and 0.0 <= float(v) <= 1.0 for v in shares_by_origin.values())
        and abs(sum(float(v) for v in shares_by_origin.values()) - 1.0) <= 1e-2
        and is_finite_num(commute.get("external_commute_share"))
        and is_finite_num(commute.get("live_work_share"))
        and is_finite_num(commute.get("district_self_containment_share"))
        and is_finite_num(commute.get("daily_rail_commute_trips"))
        and is_finite_num(commute.get("daily_car_bus_commute_trips"))
    )
    if commute_ok and isinstance(by_orig_arch, dict) and by_orig_arch:
        for ob in ORIGIN_BUCKETS:
            row = by_orig_arch.get(ob, {})
            if not isinstance(row, dict) or sum(int(v) for v in row.values()) != counts_by_origin[ob]:
                commute_ok = False
                add_issue("commute_by_origin_and_archetype_mismatch", origin_bucket=ob)
    if not commute_ok:
        add_issue("invalid_commute_analysis", counts=counts_by_origin, shares=shares_by_origin)

    # Featured agents
    featured_ok = isinstance(featured, list) and len(featured) >= 3
    featured_pids: list[int] = []
    featured_by_pid: dict[int, dict[str, Any]] = {}
    if isinstance(featured, list):
        for fa in featured:
            if not (
                isinstance(fa, dict)
                and isinstance(fa.get("pid"), int)
                and 0 <= fa["pid"] < pop
                and fa.get("role") in ARCHETYPES
                and fa.get("origin_bucket") in ORIGIN_BUCKETS
                and bool(fa.get("name"))
            ):
                featured_ok = False
                add_issue("invalid_featured_agent", agent=fa)
            else:
                featured_pids.append(fa["pid"])
                featured_by_pid[fa["pid"]] = fa
    if not featured_ok:
        add_issue("missing_or_invalid_featured_agents", count=len(featured) if isinstance(featured, list) else 0)

    hourly_ok = (
        isinstance(hourly, list)
        and len(hourly) == 24
        and [h.get("hour") for h in hourly] == list(range(24))
        and all(
            all(
                is_finite_num(h.get(k))
                for k in (
                    "active_outdoor",
                    "bgu_soroka_crossings",
                    "bgu_gavyam_crossings",
                    "poi_visits",
                    "encounters",
                    "mean_shade",
                    "mean_delay_s",
                )
            )
            for h in hourly
        )
    )
    if not hourly_ok:
        add_issue("invalid_hourly_series", length=len(hourly))
    hourly_cross_ok = hourly_ok and (
        all(is_finite_num(h.get("cross_community_encounters")) for h in hourly)
        or (not is_sampled and all("cross_community_encounters" not in h for h in hourly))
    )
    if not hourly_cross_ok:
        add_issue("missing_hourly_cross_community_encounters")

    counts = enc_mat.get("counts", [])
    enc_mat_ok = (
        enc_mat.get("archetypes") == list(ARCHETYPES)
        and isinstance(counts, list)
        and len(counts) == 6
        and all(isinstance(row, list) and len(row) == 6 and all(isinstance(v, int) and v >= 0 for v in row) for row in counts)
        and all(counts[i][j] == counts[j][i] for i in range(6) for j in range(6))
    )
    if not enc_mat_ok:
        add_issue("invalid_encounter_matrix")

    arch_stats_ok = set(arch_stats.keys()) == set(ARCHETYPES)
    if not arch_stats_ok:
        add_issue("missing_archetype_stats", keys=sorted(arch_stats.keys()))

    night_active = sum(h.get("active_outdoor", 0) for h in hourly[0:6]) if hourly_ok else 0
    morning_active = sum(h.get("active_outdoor", 0) for h in hourly[7:10]) if hourly_ok else 0
    midday_active = sum(h.get("active_outdoor", 0) for h in hourly[11:15]) if hourly_ok else 0
    evening_active = sum(h.get("active_outdoor", 0) for h in hourly[18:23]) if hourly_ok else 0
    evening_active_full = sum(h.get("active_outdoor", 0) for h in hourly[18:24]) if hourly_ok else 0
    post_rush_evening = sum(h.get("active_outdoor", 0) for h in hourly[19:24]) if hourly_ok else 0
    diurnal_ok = night_active > 0 and morning_active > 0 and midday_active > 0 and evening_active > 0

    # --- replay_data.json.gz checks ---
    frames = replay.get("frames", [])
    qscale = float(replay.get("quantization_scale", 10))
    frames_ok = (
        replay.get("scenario_id") == scenario_id
        and replay.get("frame_interval_s") == 30
        and replay.get("num_frames") == 2880
        and len(frames) == 2880
        and qscale > 0
    )
    if not frames_ok:
        add_issue("invalid_replay_frame_header", num_frames=replay.get("num_frames"), actual_len=len(frames))

    agent_meta = replay.get("agent_meta", [])
    valid_pids = {m.get("pid") for m in agent_meta if isinstance(m, dict)}
    origin_meta_counts: Counter[str] = Counter()
    agent_origin_valid = True
    for m in agent_meta:
        oi = m.get("origin_idx")
        if not (isinstance(oi, int) and 0 <= oi < len(ORIGIN_BUCKETS)):
            agent_origin_valid = False
            add_issue("invalid_agent_meta_origin_idx", pid=m.get("pid"), origin_idx=oi)
        else:
            origin_meta_counts[ORIGIN_BUCKETS[oi]] += 1

    expected_meta_len = pop_vis if isinstance(pop_vis, int) and pop_vis > 0 else pop
    if commute_ok and len(agent_meta) == expected_meta_len:
        if is_sampled:
            # Stratified visual cohort should mirror real-scale origin shares within +/-3 pp
            for b in ORIGIN_BUCKETS:
                vis_share = origin_meta_counts[b] / max(1, len(agent_meta))
                real_share = float(shares_by_origin.get(b, 0.0))
                if abs(vis_share - real_share) > 0.03:
                    agent_origin_valid = False
                    add_issue("stratified_origin_share_drift", bucket=b, vis_share=round(vis_share, 4), real_share=round(real_share, 4))
        elif any(origin_meta_counts[b] != counts_by_origin.get(b, 0) for b in ORIGIN_BUCKETS):
            agent_origin_valid = False
            add_issue("agent_meta_origin_counts_mismatch", meta=dict(origin_meta_counts), summary=counts_by_origin)

    if featured_ok and valid_pids:
        missing_feat_in_vis = [fp for fp in featured_pids if fp not in valid_pids]
        if missing_feat_in_vis:
            featured_ok = False
            add_issue("featured_agents_missing_from_visual_sample", pids=missing_feat_in_vis)

    agent_meta_ok = len(agent_meta) == expected_meta_len and len(valid_pids) == expected_meta_len and agent_origin_valid
    if not agent_meta_ok:
        add_issue("agent_meta_population_mismatch", agent_meta_len=len(agent_meta), expected=expected_meta_len, pop=pop)

    oob_samples = 0
    bad_frame_entries = 0
    total_agent_samples = 0
    min_x, max_x = math.inf, -math.inf
    min_y, max_y = math.inf, -math.inf
    pad = 65.0
    for f_idx, frame in enumerate(frames):
        if not isinstance(frame, list):
            bad_frame_entries += 1
            continue
        for entry in frame:
            total_agent_samples += 1
            if not isinstance(entry, list) or len(entry) != 5:
                bad_frame_entries += 1
                add_issue("malformed_frame_agent", frame=f_idx, entry=entry)
                continue
            pid, x_dm, y_dm, r_idx, s_idx = entry
            if not (
                isinstance(pid, int)
                and is_finite_num(x_dm)
                and is_finite_num(y_dm)
                and isinstance(r_idx, int)
                and 0 <= r_idx < 6
                and isinstance(s_idx, int)
                and 0 <= s_idx < 5
            ):
                bad_frame_entries += 1
                add_issue("invalid_frame_agent_fields", frame=f_idx, entry=entry)
                continue
            xm, ym = x_dm / qscale, y_dm / qscale
            if xm < min_x:
                min_x = xm
            if xm > max_x:
                max_x = xm
            if ym < min_y:
                min_y = ym
            if ym > max_y:
                max_y = ym
            if not (-pad <= xm <= W + pad and -pad <= ym <= H + pad):
                oob_samples += 1
                add_issue("agent_coord_out_of_bounds", frame=f_idx, pid=pid, x=xm, y=ym)

    # Encounter sparks
    sparks = replay.get("encounter_sparks", [])
    sparks_valid = True
    prev_t = -1
    for sp in sparks:
        if not (isinstance(sp, list) and len(sp) == 5):
            sparks_valid = False
            add_issue("malformed_encounter_spark", spark=sp)
            break
        st, sx_dm, sy_dm, r1, r2 = sp
        if not (
            is_finite_num(st)
            and 0 <= st < 86400
            and st >= prev_t
            and is_finite_num(sx_dm)
            and is_finite_num(sy_dm)
            and -pad <= sx_dm / qscale <= W + pad
            and -pad <= sy_dm / qscale <= H + pad
            and isinstance(r1, int)
            and 0 <= r1 < 6
            and isinstance(r2, int)
            and 0 <= r2 < 6
        ):
            sparks_valid = False
            add_issue("invalid_encounter_spark", spark=sp)
            break
        prev_t = st

    # Edge hourly flow
    ehf = replay.get("edge_hourly_flow", {})
    ehf_valid = isinstance(ehf, dict) and len(ehf) > 0
    for ek, arr in ehf.items():
        try:
            eid = int(ek)
        except ValueError:
            ehf_valid = False
            add_issue("non_integer_edge_flow_key", key=ek)
            break
        if (n_world_edges and not (0 <= eid < n_world_edges)) or not (
            isinstance(arr, list) and len(arr) == 24 and all(isinstance(v, int) and v >= 0 for v in arr)
        ):
            ehf_valid = False
            add_issue("invalid_edge_hourly_flow", edge_id=ek)
            break

    # Aggregated edge_flow_windows (v2.0)
    efw = replay.get("edge_flow_windows", {})
    efw_valid = isinstance(efw, dict) and all(w in efw for w in FLOW_WINDOWS)
    efw_totals: dict[str, int] = {}
    if efw_valid:
        for wname in FLOW_WINDOWS:
            arr = efw[wname]
            if not (
                isinstance(arr, list)
                and (n_world_edges == 0 or len(arr) == n_world_edges)
                and all(isinstance(v, int) and v >= 0 for v in arr)
            ):
                efw_valid = False
                add_issue("invalid_edge_flow_window", window=wname, length=len(arr) if isinstance(arr, list) else -1, expected=n_world_edges)
            else:
                efw_totals[wname] = sum(arr)
        if efw_valid and (efw_totals.get("all_24h", 0) <= 0 or efw_totals.get("morning_07_10", 0) <= 0 or efw_totals.get("midday_11_15", 0) <= 0 or efw_totals.get("evening_18_23", 0) <= 0):
            efw_valid = False
            add_issue("empty_edge_flow_window", totals=efw_totals)
    else:
        add_issue("missing_edge_flow_windows", keys=list(efw.keys()) if isinstance(efw, dict) else None)

    # Stay points (v2.0)
    stay_pts = replay.get("stay_points", [])
    stay_points_valid = isinstance(stay_pts, list) and len(stay_pts) >= 10
    total_stay_dwell = 0.0
    if stay_points_valid:
        for idx, sp in enumerate(stay_pts):
            if not (isinstance(sp, list) and len(sp) == 10):
                stay_points_valid = False
                add_issue("malformed_stay_point", index=idx, entry=sp)
                break
            sx_dm, sy_dm, dwell, meets, visits, mdw, middw, evdw, kidx, lbl = sp
            if not (
                is_finite_num(sx_dm)
                and is_finite_num(sy_dm)
                and -pad <= sx_dm / qscale <= W + pad
                and -pad <= sy_dm / qscale <= H + pad
                and is_finite_num(dwell)
                and float(dwell) >= 0
                and isinstance(meets, int)
                and meets >= 0
                and isinstance(visits, int)
                and visits >= 0
                and is_finite_num(mdw)
                and is_finite_num(middw)
                and is_finite_num(evdw)
                and isinstance(kidx, int)
                and 0 <= kidx < len(STAY_KINDS)
                and isinstance(lbl, str)
                and bool(lbl.strip())
            ):
                stay_points_valid = False
                add_issue("invalid_stay_point", index=idx, entry=sp)
                break
            total_stay_dwell += float(dwell)
        if total_stay_dwell <= 0:
            stay_points_valid = False
            add_issue("zero_total_stay_point_dwell")
    else:
        add_issue("missing_stay_points", count=len(stay_pts) if isinstance(stay_pts, list) else 0)

    # Decision catalog & full per-agent chronological conversations (v2.0)
    catalog = replay.get("decision_catalog", [])
    agent_convs = replay.get("agent_conversations", {})
    catalog_valid = isinstance(catalog, list) and len(catalog) > 0
    cat_opt_lens: list[int] = []
    if catalog_valid:
        for i, entry in enumerate(catalog):
            if not isinstance(entry, dict) or entry.get("cat_idx") != i:
                catalog_valid = False
                add_issue("invalid_catalog_index", index=i, cat_idx=entry.get("cat_idx") if isinstance(entry, dict) else None)
                break
            opts = entry.get("options", [])
            olbls = entry.get("option_labels", [])
            probs = entry.get("probabilities", [])
            if not (
                entry.get("template") in TEMPLATES
                and isinstance(entry.get("scene_summary"), str)
                and bool(entry["scene_summary"].strip())
                and isinstance(entry.get("question_text"), str)
                and bool(entry["question_text"].strip())
                and isinstance(opts, list)
                and isinstance(olbls, list)
                and isinstance(probs, list)
                and len(opts) >= 2
                and len(opts) == len(olbls) == len(probs)
                and all(is_finite_num(v) and float(v) >= -1e-6 for v in probs)
                and abs(sum(float(v) for v in probs) - 1.0) <= 1e-2
            ):
                catalog_valid = False
                add_issue("invalid_decision_catalog_entry", cat_idx=i, template=entry.get("template"))
                break
            cat_opt_lens.append(len(opts))
    else:
        add_issue("missing_decision_catalog")

    convs_valid = isinstance(agent_convs, dict) and len(agent_convs) >= max(100, int(expected_meta_len * 0.5))
    total_conv_steps = 0
    conv_live_steps = 0
    if convs_valid and catalog_valid:
        n_cat = len(catalog)
        for pid_str, steps in agent_convs.items():
            try:
                pid_int = int(pid_str)
            except ValueError:
                convs_valid = False
                add_issue("non_int_conversation_pid", pid=pid_str)
                break
            if pid_int not in valid_pids or not isinstance(steps, list) or not steps:
                convs_valid = False
                add_issue("invalid_agent_conversation_list", pid=pid_str)
                break
            prev_ct = -1
            for step in steps:
                if not (isinstance(step, list) and len(step) == 7):
                    convs_valid = False
                    add_issue("malformed_conversation_step", pid=pid_str, step=step)
                    break
                ct, tpl_i, cx_dm, cy_dm, cat_i, chosen_i, cached_f = step
                if not (
                    is_finite_num(ct)
                    and 0 <= ct <= 86400
                    and ct >= prev_ct
                    and isinstance(tpl_i, int)
                    and 0 <= tpl_i < len(TEMPLATES)
                    and is_finite_num(cx_dm)
                    and is_finite_num(cy_dm)
                    and -pad <= cx_dm / qscale <= W + pad
                    and -pad <= cy_dm / qscale <= H + pad
                    and isinstance(cat_i, int)
                    and 0 <= cat_i < n_cat
                    and isinstance(chosen_i, int)
                    and 0 <= chosen_i < cat_opt_lens[cat_i]
                    and cached_f in (0, 1)
                ):
                    convs_valid = False
                    add_issue("invalid_conversation_step_values", pid=pid_str, step=step)
                    break
                prev_ct = ct
                total_conv_steps += 1
                if cached_f == 0:
                    conv_live_steps += 1
            if not convs_valid:
                break
        # Every featured agent must have a conversation history!
        missing_feat_convs = [fp for fp in featured_pids if str(fp) not in agent_convs]
        if missing_feat_convs:
            convs_valid = False
            add_issue("featured_agents_missing_conversations", pids=missing_feat_convs)
    elif not convs_valid:
        add_issue("insufficient_agent_conversations", agents_with_convs=len(agent_convs) if isinstance(agent_convs, dict) else 0, pop_vis=expected_meta_len)

    # Full-day chronological timeline_decisions (new in v4.0)
    td_raw = replay.get("timeline_decisions")
    td_hours_covered: set[int] = set()
    td_live_count = 0
    if td_raw is None and not is_sampled:
        timeline_decisions_valid = True
        td_count = 0
    else:
        td_count = len(td_raw) if isinstance(td_raw, list) else 0
        timeline_decisions_valid = isinstance(td_raw, list) and td_count >= 500 and catalog_valid
        if timeline_decisions_valid:
            n_cat = len(catalog)
            prev_td_t = -1
            for row in td_raw:
                if not (isinstance(row, list) and len(row) == 10):
                    timeline_decisions_valid = False
                    add_issue("malformed_timeline_decision", row=row)
                    break
                tt, tpid, tr, to, ttpl, txdm, tydm, tcat, tcho, tcache = row
                if not (
                    is_finite_num(tt)
                    and 0 <= tt <= 86400
                    and tt >= prev_td_t
                    and isinstance(tpid, int)
                    and 0 <= tpid < pop
                    and isinstance(tr, int)
                    and 0 <= tr < len(ARCHETYPES)
                    and isinstance(to, int)
                    and 0 <= to < len(ORIGIN_BUCKETS)
                    and isinstance(ttpl, int)
                    and 0 <= ttpl < len(TEMPLATES)
                    and is_finite_num(txdm)
                    and is_finite_num(tydm)
                    and -pad <= txdm / qscale <= W + pad
                    and -pad <= tydm / qscale <= H + pad
                    and isinstance(tcat, int)
                    and 0 <= tcat < n_cat
                    and isinstance(tcho, int)
                    and 0 <= tcho < cat_opt_lens[tcat]
                    and tcache in (0, 1)
                ):
                    timeline_decisions_valid = False
                    add_issue("invalid_timeline_decision_values", row=row)
                    break
                prev_td_t = tt
                td_hours_covered.add(min(23, int(tt // 3600)))
                if tcache == 0:
                    td_live_count += 1
            if timeline_decisions_valid and len(td_hours_covered) < 16:
                timeline_decisions_valid = False
                add_issue("timeline_decisions_narrow_hour_coverage", hours_covered=len(td_hours_covered))
        else:
            add_issue("missing_or_short_timeline_decisions", count=td_count)

    # Decision events (still preserved in v2.0)
    dec_events = replay.get("decision_events", [])
    dec_events_valid = isinstance(dec_events, list) and len(dec_events) > 0
    dec_unknown_actions = 0
    dec_non_argmax = 0
    dec_non_trivial_total = 0
    prev_dt = -1
    for ev in dec_events:
        dt = ev.get("t")
        ex, ey = ev.get("x"), ev.get("y")
        role = ev.get("role")
        opts = ev.get("options", [])
        probs = ev.get("probabilities", {})
        chosen = ev.get("chosen")
        if not (
            is_finite_num(dt)
            and 0 <= dt <= 86400
            and dt >= prev_dt
            and is_finite_num(ex)
            and is_finite_num(ey)
            and -pad <= ex <= W + pad
            and -pad <= ey <= H + pad
            and role in ARCHETYPES
            and isinstance(probs, dict)
            and len(probs) >= 2
        ):
            dec_events_valid = False
            add_issue("invalid_decision_event", id=ev.get("id"), t=dt, role=role)
            continue
        prev_dt = dt
        pvals = list(probs.values())
        if not (all(is_finite_num(v) and v >= 0 for v in pvals) and abs(sum(pvals) - 1.0) <= 1e-2):
            dec_events_valid = False
            add_issue("invalid_decision_event_probs", id=ev.get("id"), probs=probs)
            continue
        if chosen not in probs or (opts and chosen not in opts):
            dec_unknown_actions += 1
            add_issue("decision_event_unknown_action", id=ev.get("id"), chosen=chosen, options=opts)
            continue
        best_p = max(pvals)
        if best_p < 0.95:
            dec_non_trivial_total += 1
            if probs[chosen] < best_p - 1e-6:
                dec_non_argmax += 1

    # --- calls.jsonl checks ---
    raw_lines = [ln for ln in calls_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    calls = []
    json_parse_errors = 0
    for idx, ln in enumerate(raw_lines):
        try:
            calls.append(json.loads(ln))
        except json.JSONDecodeError:
            json_parse_errors += 1
            add_issue("calls_jsonl_parse_error", line=idx + 1)

    call_errors = 0
    call_fallbacks = 0
    call_unknown_actions = 0
    call_bad_probs = 0
    call_native_count = 0
    call_h2o_model_count = 0
    call_origin_bucket_count = 0
    call_latencies: list[float] = []
    call_entropies: list[float] = []
    call_non_degenerate = 0
    call_non_argmax = 0
    call_non_trivial_total = 0
    call_templates: Counter[str] = Counter()
    engines_seen: Counter[str] = Counter()

    for idx, c in enumerate(calls):
        status = c.get("status", "ok")
        if status == "error":
            call_errors += 1
            add_issue("call_error_status", line=idx + 1, call_id=c.get("call_id"))
        elif status == "fallback":
            call_fallbacks += 1
        eng = c.get("engine") or telemetry.get("engine") or "unknown"
        engines_seen[str(eng)] += 1
        call_templates[str(c.get("template", "unknown"))] += 1
        if c.get("origin_bucket") in ORIGIN_BUCKETS:
            call_origin_bucket_count += 1

        lat = c.get("latency_ms")
        if is_finite_num(lat) and float(lat) >= 0:
            call_latencies.append(float(lat))

        probs = c.get("probabilities", {})
        chosen = c.get("chosen")
        opt_labels = c.get("option_labels") or c.get("options") or list(probs.keys())
        if isinstance(probs, dict) and len(probs) >= 2:
            pvals = [float(v) for v in probs.values() if is_finite_num(v)]
            if len(pvals) != len(probs) or any(v < -1e-6 for v in pvals) or abs(sum(pvals) - 1.0) > 1e-2:
                call_bad_probs += 1
                add_issue("invalid_call_probabilities", call_id=c.get("call_id"), probs=probs)
            else:
                ent = shannon_entropy({k: max(0.0, float(v)) for k, v in probs.items()})
                call_entropies.append(ent)
                max_p = max(pvals)
                if max_p < 0.999:
                    call_non_degenerate += 1
                if max_p < 0.95 and chosen in probs:
                    call_non_trivial_total += 1
                    if float(probs[chosen]) < max_p - 1e-6:
                        call_non_argmax += 1
        else:
            call_bad_probs += 1
            add_issue("missing_call_probabilities", call_id=c.get("call_id"))

        if chosen is not None and (chosen not in probs or (opt_labels and chosen not in opt_labels)):
            call_unknown_actions += 1
            add_issue("call_unknown_action", call_id=c.get("call_id"), chosen=chosen)

        psrc = _extract_probability_source(c)
        if psrc == "native":
            call_native_count += 1
        mname = _extract_model_name(c) or str(telemetry.get("model", ""))
        if "h2o-lightning-4b" in mname.lower():
            call_h2o_model_count += 1

    total_non_trivial = call_non_trivial_total + dec_non_trivial_total
    total_non_argmax = call_non_argmax + dec_non_argmax
    stochastic_rate = (total_non_argmax / total_non_trivial) if total_non_trivial > 0 else 0.0
    mean_entropy = statistics.mean(call_entropies) if call_entropies else 0.0

    cache_hits = telemetry.get("cache_hits", 0)
    cache_hit_rate = telemetry.get("cache_hit_rate", 0.0)
    live_calls = telemetry.get("live_calls", 0)
    tel_fallbacks = telemetry.get("fallback_calls", 0)
    lat_summary = summarize_latency(call_latencies)

    local_amenity_visits = sum(
        int(poi_summary.get("by_kind", {}).get(k, 0)) for k in LOCAL_AMENITY_KINDS
    )

    checks = {
        "required_run_files_exist": True,
        "scenario_id_matches": summary.get("scenario_id") == scenario_id,
        "simulated_full_24_hours": summary.get("simulated_hours") == 24 and hourly_ok and frames_ok,
        "hourly_cross_community_encounters_valid": hourly_cross_ok,
        "agent_scale_meets_target": scale_ok,
        "visual_sampling_metadata_valid": vis_sampling_ok,
        "population_sources_cited": pop_sources_ok,
        "population_by_archetype_valid": pop_arch_ok,
        "commute_analysis_valid": commute_ok,
        "featured_agents_valid": featured_ok,
        "encounter_matrix_6x6_symmetric": enc_mat_ok,
        "all_archetype_stats_present": arch_stats_ok,
        "diurnal_activity_all_periods": diurnal_ok,
        "agent_meta_matches_visual_sample_and_origins": agent_meta_ok,
        "zero_out_of_bounds_or_nan_coords": oob_samples == 0 and bad_frame_entries == 0 and total_agent_samples > 0,
        "encounter_sparks_valid": sparks_valid,
        "edge_hourly_flow_valid": ehf_valid,
        "edge_flow_windows_valid": efw_valid,
        "stay_points_valid": stay_points_valid,
        "decision_catalog_valid": catalog_valid,
        "agent_conversations_valid": convs_valid,
        "timeline_decisions_valid": timeline_decisions_valid,
        "decision_events_valid": dec_events_valid and dec_unknown_actions == 0,
        "calls_jsonl_valid_json": json_parse_errors == 0 and len(calls) > 0,
        "calls_include_origin_bucket": len(calls) > 0 and call_origin_bucket_count == len(calls),
        "zero_unknown_actions": call_unknown_actions == 0 and dec_unknown_actions == 0,
        "zero_api_errors": call_errors == 0,
        "valid_probability_distributions": call_bad_probs == 0,
        "non_degenerate_probability_distributions": mean_entropy > 0.05 and call_non_degenerate > 0,
        "stochastic_sampling_not_argmax_collapse": total_non_trivial == 0 or total_non_argmax > 0,
        "meaningful_tradeoff_cache_hit_rate": isinstance(cache_hits, int) and cache_hits > 0 and is_finite_num(cache_hit_rate) and 0.15 <= float(cache_hit_rate) <= 0.99995,
    }

    if require_live:
        real_usage_count = sum(
            1
            for c in calls
            if isinstance(c.get("response"), dict)
            and isinstance(c["response"].get("usage"), dict)
            and is_finite_num(c["response"]["usage"].get("input_tokens"))
            and float(c["response"]["usage"]["input_tokens"]) > 0
        )
        checks["live_h2o_calls_present"] = len(calls) >= 50 and isinstance(live_calls, int) and live_calls >= 50
        checks["live_h2o_zero_fallbacks"] = call_fallbacks == 0 and tel_fallbacks == 0
        checks["live_h2o_native_probability_source"] = len(calls) > 0 and call_native_count == len(calls)
        checks["live_h2o_model_verified"] = len(calls) > 0 and call_h2o_model_count == len(calls)
        checks["live_h2o_server_usage_tokens_verified"] = len(calls) > 0 and real_usage_count == len(calls)
        checks["live_h2o_not_mock_engine"] = (
            str(telemetry.get("engine", "")).lower() != "mock" and engines_seen.get("mock", 0) == 0
        )
        checks["live_h2o_real_latencies"] = (
            lat_summary["count"] == len(calls)
            and (lat_summary["median_ms"] or 0.0) >= 1.0
        )

    return {
        "exists": True,
        "all_checks_pass": all(checks.values()),
        "checks": checks,
        "metrics": {
            "population": pop,
            "population_visualized": pop_vis,
            "visual_scale_factor": vis_scale,
            "population_sources_count": len(pop_sources) if isinstance(pop_sources, list) else 0,
            "population_by_archetype": pop_by_arch,
            "commute_analysis": commute,
            "featured_agents_count": len(featured_pids),
            "featured_agent_origins": {str(pid): fa["origin_bucket"] for pid, fa in featured_by_pid.items()},
            "total_agent_frame_samples": total_agent_samples,
            "coord_bounds_observed": {
                "x": [round(min_x, 1), round(max_x, 1)] if math.isfinite(min_x) else None,
                "y": [round(min_y, 1), round(max_y, 1)] if math.isfinite(min_y) else None,
            },
            "kpis": kpis,
            "diurnal_outdoor_sums": {
                "night_00_05": night_active,
                "morning_07_09": morning_active,
                "midday_11_14": midday_active,
                "evening_18_22": evening_active,
                "evening_18_23": evening_active_full,
                "evening_19_23": post_rush_evening,
            },
            "local_amenity_visits": local_amenity_visits,
            "poi_by_kind": poi_summary.get("by_kind", {}),
            "edge_flow_window_totals": efw_totals,
            "stay_points_count": len(stay_pts) if isinstance(stay_pts, list) else 0,
            "stay_points_total_dwell_min": round(total_stay_dwell, 1),
            "decision_catalog_size": len(catalog) if isinstance(catalog, list) else 0,
            "agents_with_conversations": len(agent_convs) if isinstance(agent_convs, dict) else 0,
            "conversation_steps_total": total_conv_steps,
            "conversation_steps_live": conv_live_steps,
            "timeline_decisions_count": td_count,
            "timeline_decisions_hours": len(td_hours_covered),
            "timeline_decisions_live": td_live_count,
            "decision_events_count": len(dec_events),
            "encounter_sparks_count": len(sparks),
            "calls_jsonl_lines": len(calls),
            "calls_native_count": call_native_count,
            "calls_h2o_model_count": call_h2o_model_count,
            "calls_errors": call_errors,
            "calls_fallbacks": call_fallbacks,
            "mean_entropy": round(mean_entropy, 4),
            "non_argmax_sample_rate": round(stochastic_rate, 4),
            "non_argmax_samples": total_non_argmax,
            "non_trivial_samples": total_non_trivial,
            "calls_latency": lat_summary,
            "h2o_telemetry": telemetry,
            "engines_seen": dict(engines_seen),
        },
        "issue_counts": dict(issue_counts),
        "issue_examples": issues,
    }


def validate_runs(
    data_dir: Path,
    runs_dir: Path,
    require_live: bool,
    min_pop: int,
) -> dict[str, Any]:
    per_scenario: dict[str, Any] = {}
    for sid in SCENARIO_IDS:
        per_scenario[sid] = validate_single_run(
            run_dir=runs_dir / sid,
            world_path=data_dir / f"world_{sid}.json",
            scenario_id=sid,
            require_live=require_live,
            min_pop=min_pop,
        )

    causal_checks: dict[str, bool] = {}
    causal_summary: dict[str, Any] = {}

    if all(per_scenario[sid]["exists"] for sid in SCENARIO_IDS):
        m1 = per_scenario["baseline"]["metrics"]
        m2 = per_scenario["open_boulevard"]["metrics"]
        m3 = per_scenario["connected_mixed_use"]["metrics"]
        k1, k2, k3 = m1["kpis"], m2["kpis"], m3["kpis"]
        c1, c2, c3 = m1["commute_analysis"], m2["commute_analysis"], m3["commute_analysis"]

        bs1 = k1.get("total_bgu_soroka_crossings", 0)
        bs2 = k2.get("total_bgu_soroka_crossings", 0)
        bs3 = k3.get("total_bgu_soroka_crossings", 0)

        bg1 = k1.get("total_bgu_gavyam_crossings", 0)
        bg2 = k2.get("total_bgu_gavyam_crossings", 0)
        bg3 = k3.get("total_bgu_gavyam_crossings", 0)

        # Rail-bridge crossings. Summaries before v3 reported them as total_bgu_gavyam_crossings
        # (mislabeled); since v3 that key holds true zonal BGU<->Gav-Yam trips.
        def _rail(k: dict) -> int:
            if "total_rail_bridge_crossings" in k:
                return int(k["total_rail_bridge_crossings"])
            return int(k.get("total_bgu_gavyam_crossings", 0))

        rb1, rb2, rb3 = _rail(k1), _rail(k2), _rail(k3)

        del1 = k1.get("mean_gate_delay_s", 0.0)
        del2 = k2.get("mean_gate_delay_s", 0.0)
        del3 = k3.get("mean_gate_delay_s", 0.0)

        cc1 = k1.get("cross_community_encounters", 0)
        cc2 = k2.get("cross_community_encounters", 0)
        cc3 = k3.get("cross_community_encounters", 0)

        sh1 = k1.get("mean_trip_shade", 0.0)
        sh2 = k2.get("mean_trip_shade", 0.0)
        sh3 = k3.get("mean_trip_shade", 0.0)

        ev1 = m1["diurnal_outdoor_sums"]["evening_18_23"]
        ev2 = m2["diurnal_outdoor_sums"]["evening_18_23"]
        ev3 = m3["diurnal_outdoor_sums"]["evening_18_23"]
        ev19_1 = m1["diurnal_outdoor_sums"]["evening_19_23"]
        ev19_2 = m2["diurnal_outdoor_sums"]["evening_19_23"]
        ev19_3 = m3["diurnal_outdoor_sums"]["evening_19_23"]

        am1 = m1["local_amenity_visits"]
        am2 = m2["local_amenity_visits"]
        am3 = m3["local_amenity_visits"]
        inf3 = k3.get("infill_poi_visits", 0)

        # Commute shift metrics (v2.0)
        o1 = c1.get("counts_by_origin", {})
        o2 = c2.get("counts_by_origin", {})
        o3 = c3.get("counts_by_origin", {})
        rail1, rail2, rail3 = o1.get("center_israel_train", 0), o2.get("center_israel_train", 0), o3.get("center_israel_train", 0)
        car1, car2, car3 = o1.get("greater_beersheba_commuter", 0), o2.get("greater_beersheba_commuter", 0), o3.get("greater_beersheba_commuter", 0)
        lw1, lw2, lw3 = o1.get("district_live_work", 0), o2.get("district_live_work", 0), o3.get("district_live_work", 0)
        lw_sh1 = float(c1.get("live_work_share", 0.0))
        lw_sh3 = float(c3.get("live_work_share", 0.0))
        sc1 = float(c1.get("district_self_containment_share", 0.0))
        sc3 = float(c3.get("district_self_containment_share", 0.0))

        # Featured agents consistency & live-work conversion
        fa1 = m1.get("featured_agent_origins", {})
        fa2 = m2.get("featured_agent_origins", {})
        fa3 = m3.get("featured_agent_origins", {})
        shared_feat = sorted(set(fa1) & set(fa2) & set(fa3))
        converted_feat = [
            pid
            for pid in shared_feat
            if fa1[pid] in ("center_israel_train", "greater_beersheba_commuter") and fa3[pid] == "district_live_work"
        ]

        # Apples-to-apples scale & S2 isolation (allows QGIS building-density growth in S3 up to +35%)
        causal_checks["equal_apples_to_apples_population"] = (
            m1["population"] == m2["population"]
            and m1["population"] <= m3["population"] <= int(m1["population"] * 1.35)
            and m1["population"] >= min_pop
        )
        causal_checks["s2_preserves_external_origins_vs_s1"] = (rail2 == rail1 and car2 == car1 and lw2 == lw1)

        # S2 vs S1 boulevard causality
        causal_checks["s2_vs_s1_bgu_soroka_crossings_increase"] = (bs2 >= max(bs1 + 50, bs1 * 1.25))
        causal_checks["s2_vs_s1_gate_delay_drops"] = (del1 > 0 and del2 < del1 * 0.90)
        causal_checks["s2_vs_s1_shade_improves_or_holds"] = (sh2 >= sh1 - 0.01)

        # S3 commute shift & live-work causality (v4.0 calibrated to real infill capacity)
        causal_checks["s3_cuts_center_israel_rail_commuters"] = (rail1 > 0 and rail3 <= rail1 * 0.80)
        causal_checks["s3_cuts_greater_beersheba_commuters"] = (car1 > 0 and car3 <= car1 * 0.80)
        causal_checks["s3_raises_district_live_work_share"] = (lw_sh3 >= 0.20 and lw3 >= max(lw1 * 1.5, lw1 + 500))
        causal_checks["s3_raises_district_self_containment"] = (sc3 >= sc1 + 0.10)
        causal_checks["s3_featured_agent_commute_to_live_work_arc"] = (len(shared_feat) >= 3 and len(converted_feat) >= 1)

        # S3 urban vitality & permeability causality
        causal_checks["s3_vs_s1_s2_cross_community_encounters_increase"] = (cc3 > cc1 * 1.15 and cc3 > cc2 * 1.05)
        # Rail permeability: S3 adds rail crossings, so crossings of the rail must rise. (Until v3 this
        # check was named bgu_gavyam_flows_increase but always measured rail-bridge crossings.)
        # Zonal BGU<->Gav-Yam trips are reported below for information, without a pass/fail check.
        causal_checks["s3_vs_s1_s2_rail_bridge_crossings_increase"] = (rb3 > rb1 * 1.15 and rb3 > rb2 * 1.15)
        causal_checks["s3_vs_s1_s2_local_amenity_visits_increase"] = (am3 > am1 * 1.20 and am3 > am2 * 1.10 and inf3 > 0)
        causal_checks["s3_vs_s1_s2_evening_vitality_dramatically_higher"] = (
            ev3 >= ev1 * 1.25
            and ev3 >= ev2 * 1.25
            and ev19_3 >= ev19_1 * 1.45
            and ev19_3 >= ev19_2 * 1.45
        )
        causal_checks["s3_gate_delay_lowest"] = (del3 <= del2 + 0.5 and del3 < del1 * 0.50)

        causal_summary = {
            "population": {"s1": m1["population"], "s2": m2["population"], "s3": m3["population"]},
            "population_visualized": {"s1": m1["population_visualized"], "s2": m2["population_visualized"], "s3": m3["population_visualized"]},
            "visual_scale_factor": m1["visual_scale_factor"],
            "center_israel_train_agents": {"s1": rail1, "s2": rail2, "s3": rail3, "s3_vs_s1_pct": round((rail3 - rail1) * 100.0 / rail1, 1) if rail1 else None},
            "greater_beersheba_commuter_agents": {"s1": car1, "s2": car2, "s3": car3, "s3_vs_s1_pct": round((car3 - car1) * 100.0 / car1, 1) if car1 else None},
            "district_live_work_agents": {"s1": lw1, "s2": lw2, "s3": lw3, "s1_share": lw_sh1, "s3_share": lw_sh3},
            "district_self_containment_share": {"s1": sc1, "s2": c2.get("district_self_containment_share"), "s3": sc3},
            "shared_featured_pids": shared_feat,
            "converted_featured_pids": converted_feat,
            "bgu_soroka_crossings": {"s1": bs1, "s2": bs2, "s3": bs3, "s2_over_s1": round(bs2 / bs1, 2) if bs1 else None},
            "bgu_gavyam_crossings": {"s1": bg1, "s2": bg2, "s3": bg3, "s3_over_s1": round(bg3 / bg1, 2) if bg1 else None},
            "rail_bridge_crossings": {"s1": rb1, "s2": rb2, "s3": rb3, "s3_over_s1": round(rb3 / rb1, 2) if rb1 else None},
            "mean_gate_delay_s": {"s1": del1, "s2": del2, "s3": del3},
            "mean_trip_shade": {"s1": sh1, "s2": sh2, "s3": sh3},
            "cross_community_encounters": {"s1": cc1, "s2": cc2, "s3": cc3, "s3_over_s1": round(cc3 / cc1, 2) if cc1 else None},
            "local_amenity_visits": {"s1": am1, "s2": am2, "s3": am3, "s3_infill_poi_visits": inf3},
            "evening_18_23_outdoor": {"s1": ev1, "s2": ev2, "s3": ev3, "s3_over_s1": round(ev3 / ev1, 2) if ev1 else None},
            "evening_19_23_outdoor": {"s1": ev19_1, "s2": ev19_2, "s3": ev19_3, "s3_over_s1": round(ev19_3 / ev19_1, 2) if ev19_1 else None},
        }
    else:
        causal_checks["all_three_runs_present"] = False

    all_pass = all(per_scenario[sid]["all_checks_pass"] for sid in SCENARIO_IDS) and all(causal_checks.values())
    return {
        "gate": "runs",
        "require_live": require_live,
        "all_checks_pass": all_pass,
        "scenarios": per_scenario,
        "causal_checks": causal_checks,
        "causal_summary": causal_summary,
    }


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def _print_gate_summary(report: dict[str, Any]) -> None:
    gate = report["gate"].upper()
    status = "PASS" if report["all_checks_pass"] else "FAIL"
    print(f"\n=== GATE [{gate}]: {status} ===")

    if gate == "POP_SPEC":
        st = report.get("stats", {})
        print(
            f"  total_daily_population={st.get('total_daily_population')} "
            f"visual_sample={st.get('visual_sample_size')} "
            f"(1 dot = {st.get('visual_scale_factor')}) "
            f"sources={st.get('sources_count')}"
        )
        for ck, val in report["checks"].items():
            if not val:
                print(f"  [FAIL] pop_spec check: {ck}")

    elif gate == "WORLDS":
        for sid in SCENARIO_IDS:
            sc = report["scenarios"][sid]
            s_ok = "PASS" if sc["all_checks_pass"] else "FAIL"
            st = sc.get("stats", {})
            print(
                f"  [{s_ok}] {sid}: nodes={st.get('nodes')} edges={st.get('edges')} "
                f"bldg={st.get('buildings_osm')}+{st.get('buildings_infill')}infill "
                f"mean_h={st.get('mean_building_height_m')}m portals={st.get('portals_total')} "
                f"pois={st.get('pois_total')}({st.get('pois_infill')}infill) "
                f"bgu_soroka={st.get('bgu_soroka_crossing_edges')} rail={st.get('rail_crossing_edges')} "
                f"active_barriers={st.get('barriers_active')} edge_bldg_hits={st.get('synthetic_edge_bldg_hits')}"
            )
            for ck, val in sc["checks"].items():
                if not val:
                    print(f"       FAIL check: {ck}")
        for ck, val in report["delta_checks"].items():
            if not val:
                print(f"  [FAIL] delta check: {ck}")
        if all(report["delta_checks"].values()):
            print(f"  [PASS] all {len(report['delta_checks'])} cross-scenario delta checks passed")

    elif gate == "RUNS":
        mode = "LIVE H2O" if report.get("require_live") else "MOCK/ANY"
        print(f"  Mode: {mode}")
        for sid in SCENARIO_IDS:
            sc = report["scenarios"][sid]
            s_ok = "PASS" if sc["all_checks_pass"] else "FAIL"
            m = sc.get("metrics", {})
            k = m.get("kpis", {})
            c = m.get("commute_analysis", {})
            o = c.get("counts_by_origin", {})
            tel = m.get("h2o_telemetry", {})
            print(
                f"  [{s_ok}] {sid}: pop={m.get('population')}(vis={m.get('population_visualized')},x{m.get('visual_scale_factor')}) "
                f"rail={o.get('center_israel_train')} car={o.get('greater_beersheba_commuter')} "
                f"live_work={o.get('district_live_work')}({round(float(c.get('live_work_share',0))*100,1)}%) "
                f"self_cont={round(float(c.get('district_self_containment_share',0))*100,1)}% "
                f"bgu_soroka={k.get('total_bgu_soroka_crossings')} bgu_gavyam={k.get('total_bgu_gavyam_crossings')} "
                f"cc_enc={k.get('cross_community_encounters')} delay={k.get('mean_gate_delay_s')}s "
                f"ev18_23={m.get('diurnal_outdoor_sums', {}).get('evening_18_23')} "
                f"convs={m.get('agents_with_conversations')} td={m.get('timeline_decisions_count')} stay={m.get('stay_points_count')} "
                f"calls={m.get('calls_jsonl_lines')}(native={m.get('calls_native_count')}) "
                f"cache_hit={tel.get('cache_hit_rate')}"
            )
            for ck, val in sc["checks"].items():
                if not val:
                    print(f"       FAIL check: {ck}")
        for ck, val in report["causal_checks"].items():
            if not val:
                print(f"  [FAIL] causal check: {ck}")
        if all(report["causal_checks"].values()):
            print(f"  [PASS] all {len(report['causal_checks'])} causal & commute-shift checks passed")

def main() -> int:
    sim_dir = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Validate Beer Sheva Innovation District ABM v4.0 population specification, worlds, and scenario recordings.")
    parser.add_argument("--pop-spec", action="store_true", help="Run Gate 0: cited population_spec.json checks")
    parser.add_argument("--worlds", action="store_true", help="Run Gate 1: v2 world, 3D height, portal & scenario delta checks")
    parser.add_argument("--runs", action="store_true", help="Run Gate 2: real-scale simulation, stratified sampling, timeline_decisions & H2O provenance checks")
    parser.add_argument("--all", action="store_true", help="Run all gates")
    parser.add_argument("--require-live", action="store_true", help="Require verified live H2O-Lightning-4B provenance on runs & replay")
    parser.add_argument("--min-pop", type=int, default=3500, help="Minimum apples-to-apples agent population per scenario (default: 3500)")
    parser.add_argument("--data-dir", type=Path, default=sim_dir / "data", help="Path to data directory containing world_*.json (or synthesized ephemerally from --gpkg when absent)")
    parser.add_argument("--gpkg", type=Path, default=sim_dir / "data" / "qgis" / "street_networks.gpkg", help="Path to QGIS GeoPackage for ephemeral JSON materialization when world_*.json / population_spec.json are absent")
    parser.add_argument("--runs-dir", type=Path, default=sim_dir / "data" / "runs", help="Path to runs directory")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write full JSON validation report")
    args = parser.parse_args()

    if not (args.pop_spec or args.worlds or args.runs or args.all):
        args.all = True

    need_pop_spec = bool(args.all or args.pop_spec)
    need_worlds = bool(args.all or args.worlds or args.runs)
    missing_needed = (need_pop_spec and not (args.data_dir / "population_spec.json").exists()) or (
        need_worlds and any(not (args.data_dir / f"world_{sid}.json").exists() for sid in SCENARIO_IDS)
    )

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if missing_needed and args.gpkg.exists():
            scripts_dir = str(Path(__file__).resolve().parent)
            if scripts_dir not in sys.path:
                sys.path.insert(0, scripts_dir)
            from sync_from_qgis import sync_from_qgis

            tmp_ctx = tempfile.TemporaryDirectory(prefix="incom_qgis_")
            effective_data_dir = Path(tmp_ctx.name)
            sync_from_qgis(
                gpkg_path=args.gpkg,
                out_dir=effective_data_dir,
                ref_dir=None,
                scenarios=list(SCENARIO_IDS),
                skip_context=True,
                verify=False,
                verbose=False,
            )
        else:
            effective_data_dir = args.data_dir

        reports: dict[str, Any] = {}
        if args.all or args.pop_spec:
            if args.pop_spec or (effective_data_dir / "population_spec.json").exists():
                reports["pop_spec"] = validate_population_spec(effective_data_dir)
                _print_gate_summary(reports["pop_spec"])
        if args.all or args.worlds:
            reports["worlds"] = validate_worlds(effective_data_dir)
            _print_gate_summary(reports["worlds"])
        if args.all or args.runs:
            reports["runs"] = validate_runs(
                data_dir=effective_data_dir,
                runs_dir=args.runs_dir,
                require_live=args.require_live,
                min_pop=args.min_pop,
            )
            _print_gate_summary(reports["runs"])
        overall_pass = all(r["all_checks_pass"] for r in reports.values())
        final_report = {"all_checks_pass": overall_pass, "gates": reports}

        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(final_report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            print(f"\nWrote validation report to {args.output}")

        print(f"\nOVERALL: {'PASS' if overall_pass else 'FAIL'}")
        return 0 if overall_pass else 1
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    sys.exit(main())
