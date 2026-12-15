#!/usr/bin/env python3
"""Export compact gzipped V6 data bundle for the Three.js + Takram Atmosphere app.

Reads live 38,000-agent runs from:
  - simulation/data/world_{baseline,open_boulevard,connected_mixed_use}.json
  - simulation/data/context_surroundings.json
  - simulation/data/population_spec.json
  - simulation/data/runs/<scenario>/{summary.json, replay_data.json.gz, calls.jsonl}

Produces:
  - frontend/public/data/bundle.json.gz

V6 upgrades (schema_version: "6.0", backward-compatible superset of V5):
  - Appends "office_tower" (11) and "mixed_use_highrise" (12) to building_categories
  - Packs 12-element BuildingTuple including exact height_m, levels, is_highrise, podium_height_m
  - Packs surrounding Beer Sheva 3D context_buildings (RDP-simplified & 0.5m quantized)
  - Packs Innovation District outer boundary polygon (district_boundary)
  - Computes 48 half-hour MineScope-style timeline bins (timeline_48) per scenario:
      [t_start_s, ext_active, local_active, cum_trips, interactions]
  - Computes Inter-District Movement Summary (corridor_flows) per scenario for right-side graphs:
      {bgu_soroka, bgu_gavyam, station_district, neighb_campus, internal_infill, external_legs_total, total_trips}
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import sqlite3
import struct
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BUILDING_CATEGORIES_V6 = [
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
    "other",
    "office_tower",
    "mixed_use_highrise",
]
BLDG_CAT_INDEX_V6 = {c: i for i, c in enumerate(BUILDING_CATEGORIES_V6)}

EDGE_KINDS = ["road", "footway", "path", "promenade", "bridge", "crossing", "connector", "rail"]
EDGE_KIND_INDEX = {k: i for i, k in enumerate(EDGE_KINDS)}

TEMPLATES_CANON = [
    "pick_route",
    "pick_destination",
    "stop_or_continue",
    "social_encounter",
    "barrier_crossing",
    "evening_stay_or_commute",
]
STAY_KINDS_CANON = [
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
]


ARCHETYPE_DEFS_V7 = [
    {"id": "bgu_student", "label": "BGU Student", "short": "Stu", "color": "#74c2ee"},
    {"id": "bgu_faculty", "label": "BGU Faculty & Staff", "short": "Fac", "color": "#a893e6"},
    {"id": "gavyam_worker", "label": "Gav-Yam Tech", "short": "Gav", "color": "#e9bb63"},
    {"id": "soroka_staff", "label": "Soroka Staff", "short": "Sor", "color": "#64b0d6"},
    {"id": "soroka_visitor", "label": "Soroka Visitor", "short": "Vis", "color": "#e08063"},
    {"id": "district_resident", "label": "Resident", "short": "Res", "color": "#95a4f0"},
]
ORIGIN_DEFS_V7 = [
    {"id": "center_israel_train", "label": "Center of Israel (Rail)", "short": "Rail · Center", "color": "#e08063"},
    {"id": "greater_beersheba_commuter", "label": "Greater Beer Sheva (Car/Bus)", "short": "Car · Metro", "color": "#e9bb63"},
    {"id": "adjacent_neighborhood_b", "label": "Neighborhood B", "short": "Neighb. B", "color": "#95a4f0"},
    {"id": "district_live_work", "label": "Inside District (Live-Work)", "short": "Live-Work", "color": "#74c2ee"},
]

SCENARIO_ORDER = [
    ("baseline", 1, "Today", "#e08063"),
    ("open_boulevard", 2, "Open Ben-Gurion", "#e9bb63"),
    ("connected_mixed_use", 3, "Connected Mixed-Use", "#74c2ee"),
]
ARCH_INDEX = {a["id"]: i for i, a in enumerate(ARCHETYPE_DEFS_V7)}
ORIGIN_INDEX = {o["id"]: i for i, o in enumerate(ORIGIN_DEFS_V7)}

TREE_KINDS = ["acacia", "olive", "ficus", "palm"]
TREE_KIND_INDEX = {k: i for i, k in enumerate(TREE_KINDS)}
SCENARIO_TREE_TABLE = {
    "baseline": "s1_baseline_trees",
    "open_boulevard": "s2_open_boulevard_trees",
    "connected_mixed_use": "s3_connected_mixed_use_trees",
}


def load_planned_trees_from_gpkg(
    gpkg_path: Path | None,
    sc_id: str,
    meta: dict[str, Any],
) -> list[list[Any]] | None:
    """Load planned 3D shade trees directly from QGIS per-scenario `*_trees` table (pure stdlib).

    Reads `s1_baseline_trees`, `s2_open_boulevard_trees`, or `s3_connected_mixed_use_trees`
    (filtering `active != 0`). Returns list of `[x, y, radius_m, height_m, kind_idx]` or `None`
    if table/file is absent.
    """
    if gpkg_path is None or not gpkg_path.exists():
        return None
    tree_table = SCENARIO_TREE_TABLE.get(sc_id)
    if not tree_table:
        return None
    proj = meta.get("projection") or meta
    lon0 = float(proj["lon0"])
    lat0 = float(proj["lat0"])
    m_lon = float(proj["meters_per_deg_lon"])
    m_lat = float(proj["meters_per_deg_lat"])

    conn = sqlite3.connect(str(gpkg_path))
    try:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (tree_table,),
        ).fetchone()
        if not has_tbl:
            return None
        cur = conn.execute(
            f"SELECT geom, tree_kind, canopy_radius_m, height_m, active FROM \"{tree_table}\""
        )
        trees: list[list[Any]] = []
        env_sizes = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}
        for blob, tkind, rad, hm, act in cur.fetchall():
            if not act or not blob:
                continue
            if isinstance(blob, memoryview):
                blob = blob.tobytes()
            offset = 8 + env_sizes.get((blob[3] >> 1) & 0x07, 0) if blob[:2] == b"GP" else 0
            if offset + 21 > len(blob):
                continue
            endian = "<" if blob[offset] == 1 else ">"
            (raw_type,) = struct.unpack_from(f"{endian}I", blob, offset + 1)
            has_srid = bool(raw_type & 0x20000000)
            coord_off = offset + 5 + (4 if has_srid else 0)
            if coord_off + 16 > len(blob):
                continue
            lon, lat = struct.unpack_from(f"{endian}2d", blob, coord_off)
            x = round((lon - lon0) * m_lon, 1)
            y = round((lat - lat0) * m_lat, 1)
            r_m = round(max(1.5, float(rad if rad is not None else 3.5)), 1)
            h_m = round(max(3.0, float(hm if hm is not None else 6.8)), 1)
            k_idx = TREE_KIND_INDEX.get(str(tkind or "acacia").strip().lower(), 0)
            trees.append([x, y, r_m, h_m, k_idx])
        return trees
    finally:
        conn.close()

SEASONS_DEF: dict[str, dict[str, Any]] = {
    "summer": {
        "id": "summer",
        "label": "Summer · Jul 15",
        "short_label": "Summer 37°",
        "date_iso": "2026-07-15",
        "utc_offset_h": 3,
        "temp_offset_c": 0.0,
        "peak_temp_c": 37.5,
    },
    "spring": {
        "id": "spring",
        "label": "Spring · Mar 21",
        "short_label": "Spring 26°",
        "date_iso": "2026-03-21",
        "utc_offset_h": 2,
        "temp_offset_c": -10.8,
        "peak_temp_c": 26.5,
    },
    "winter": {
        "id": "winter",
        "label": "Winter · Dec 21",
        "short_label": "Winter 18°",
        "date_iso": "2026-12-21",
        "utc_offset_h": 2,
        "temp_offset_c": -18.8,
        "peak_temp_c": 18.5,
    },
}


def round_pt(pt: list[float], ndigits: int = 1) -> list[float]:
    return [round(float(pt[0]), ndigits), round(float(pt[1]), ndigits)]


def round_poly(pts: list[list[float]], ndigits: int = 1) -> list[list[float]]:
    return [round_pt(p, ndigits) for p in pts]


def poly_key(pts: list[list[float]]) -> tuple[tuple[float, float], ...]:
    return tuple((p[0], p[1]) for p in pts)


def xy_to_lonlat(meta: dict[str, Any], x: float, y: float) -> list[float]:
    proj = meta.get("projection") or meta
    lon = float(proj["lon0"]) + float(x) / float(proj["meters_per_deg_lon"])
    lat = float(proj["lat0"]) + float(y) / float(proj["meters_per_deg_lat"])
    return [round(lon, 6), round(lat, 6)]


def compute_weather_profile() -> list[dict[str, Any]]:
    profile = []
    for h in range(24):
        temp = round(max(19.5, min(37.8, 28.6 + 8.9 * math.sin((h - 8.2) * math.pi / 12.0))), 1)
        if h < 5 or h >= 22:
            label = "Mild desert night"
        elif h < 8:
            label = "Cool crisp morning"
        elif h < 11:
            label = "Warming morning sun"
        elif h < 16:
            label = "Intense desert sun"
        elif h < 19:
            label = "Hot late afternoon"
        else:
            label = "Warm evening breeze"
        sun = 0.0 if (h < 5.5 or h > 19.8) else round(max(0.0, math.sin(((h - 5.5) / 14.3) * math.pi)), 3)
        profile.append({"h": h, "temp_c": temp, "label": label, "sun_intensity": sun})
    return profile


def load_raw_calls_by_id(calls_path: Path, wanted_ids: set[str], max_raw: int = 200) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    if not calls_path.exists() or not wanted_ids:
        return by_id
    with calls_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if len(by_id) >= max_raw:
                break
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            cid = str(rec.get("call_id") or "")
            if cid in wanted_ids and cid not in by_id:
                compact = {
                    "call_id": cid,
                    "model": rec.get("model"),
                    "engine": rec.get("engine"),
                    "probability_source": rec.get("probability_source"),
                    "latency_ms": rec.get("latency_ms"),
                    "batch_size": rec.get("batch_size"),
                    "status": rec.get("status"),
                    "request": rec.get("request") if rec.get("request") is not None else {"prompt": rec.get("prompt"), "options": rec.get("options")},
                    "response": rec.get("response") if rec.get("response") is not None else {
                        "probabilities": rec.get("probabilities"),
                        "chosen": rec.get("chosen"),
                        "argmax_choice": rec.get("argmax_choice"),
                    },
                }
                by_id[cid] = {k: v for k, v in compact.items() if v is not None}
    return by_id


def normalize_summary(
    summary: dict[str, Any],
    world: dict[str, Any],
    vis_count_fallback: int = 0,
    pop_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    kpis = summary.get("kpis", {})
    hourly_raw = summary.get("hourly", [])
    hourly_map: dict[str, list[float]] = {
        "active_outdoor": [],
        "bgu_soroka_crossings": [],
        "bgu_gavyam_crossings": [],
        "rail_bridge_crossings": [],
        "poi_visits": [],
        "encounters": [],
        "cross_encounters": [],
        "mean_shade": [],
        "mean_delay_s": [],
        "external_arrivals": [],
        "external_departures": [],
    }
    for h in range(24):
        rec = hourly_raw[h] if h < len(hourly_raw) else {}
        hourly_map["active_outdoor"].append(round(float(rec.get("active_outdoor", 0)), 1))
        hourly_map["bgu_soroka_crossings"].append(int(round(float(rec.get("bgu_soroka_crossings", 0)))))
        hourly_map["bgu_gavyam_crossings"].append(int(round(float(rec.get("bgu_gavyam_crossings", 0)))))
        hourly_map["rail_bridge_crossings"].append(int(round(float(rec.get("rail_bridge_crossings", 0)))))
        hourly_map["poi_visits"].append(int(round(float(rec.get("poi_visits", 0)))))
        hourly_map["encounters"].append(int(round(float(rec.get("encounters", 0)))))
        hourly_map["cross_encounters"].append(int(round(float(rec.get("cross_community_encounters", rec.get("cross_encounters", 0))))))
        hourly_map["mean_shade"].append(round(float(rec.get("mean_shade", 0)), 3))
        hourly_map["mean_delay_s"].append(round(float(rec.get("mean_delay_s", 0)), 1))
        hourly_map["external_arrivals"].append(int(round(float(rec.get("external_arrivals", 0)))))
        hourly_map["external_departures"].append(int(round(float(rec.get("external_departures", 0)))))

    # Summaries before v3 stored rail-bridge crossings under "bgu_gavyam_crossings" (mislabeled).
    # For those, move that series to rail_bridge_crossings and rebuild BGU<->Gav-Yam from the zonal
    # trip matrix (zone_flows); its hourly shape is approximated by the rail series.
    legacy_bg = "total_rail_bridge_crossings" not in kpis
    rail_total = int(round(float(kpis.get("total_rail_bridge_crossings", 0))))
    bg_total = int(round(float(kpis.get("total_bgu_gavyam_crossings", sum(hourly_map["bgu_gavyam_crossings"])))))
    if legacy_bg:
        hourly_map["rail_bridge_crossings"] = list(hourly_map["bgu_gavyam_crossings"])
        rail_total = bg_total
        zonal = ((summary.get("zone_flows") or {}).get("undirected_pairs") or {}).get("bgu_gavyam")
        if zonal is not None:
            ratio = float(zonal) / max(1, sum(hourly_map["rail_bridge_crossings"]))
            hourly_map["bgu_gavyam_crossings"] = [int(round(v * ratio)) for v in hourly_map["rail_bridge_crossings"]]
            bg_total = int(zonal)

    eve_slice = hourly_map["active_outdoor"][18:23]
    evening_vitality = round(sum(eve_slice) / max(1, len(eve_slice)), 1)

    enc_mat_raw = summary.get("encounter_matrix", {})
    enc_counts = enc_mat_raw.get("counts", [[0] * 6 for _ in range(6)]) if isinstance(enc_mat_raw, dict) else enc_mat_raw
    pop_by_arch = summary.get("population_by_archetype", {})
    arch_counts = [int(pop_by_arch.get(a["id"], 0)) for a in ARCHETYPE_DEFS_V7]

    h2o = summary.get("h2o_telemetry", {})
    engine = h2o.get("engine")
    if not engine:
        engine = "mock" if "mock" in str(h2o.get("model", "")).lower() else "h2o"

    pop = int(summary.get("population", sum(arch_counts)))
    pop_vis = int(summary.get("population_visualized") or vis_count_fallback or pop)
    scale_factor = round(float(summary.get("visual_scale_factor") or (pop / max(1, pop_vis))), 2)
    pop_sources = summary.get("population_sources")
    if not pop_sources and pop_spec and isinstance(pop_spec.get("sources"), list):
        pop_sources = pop_spec["sources"]

    return {
        "population": pop,
        "population_visualized": pop_vis,
        "visual_scale_factor": scale_factor,
        "population_sources": pop_sources or [],
        "bgu_soroka_crossings": int(round(float(kpis.get("total_bgu_soroka_crossings", sum(hourly_map["bgu_soroka_crossings"]))))),
        "bgu_gavyam_crossings": bg_total,
        "rail_bridge_crossings": rail_total,
        "cross_community_encounters": int(round(float(kpis.get("cross_community_encounters", sum(hourly_map["cross_encounters"]))))),
        "total_encounters": int(round(float(kpis.get("total_encounters", sum(hourly_map["encounters"]))))),
        "evening_vitality": evening_vitality,
        "evening_share": round(float(kpis.get("evening_outdoor_activity_share", 0.0)), 3),
        "mean_shade": round(float(kpis.get("mean_trip_shade", 0.0)), 3),
        "mean_delay_s": round(float(kpis.get("mean_gate_delay_s", 0.0)), 1),
        "poi_visits": int(round(float(kpis.get("total_poi_visits", sum(hourly_map["poi_visits"]))))),
        "infill_poi_visits": int(round(float(kpis.get("infill_poi_visits", 0)))),
        "commute_analysis": summary.get("commute_analysis", {}),
        "featured_agents": summary.get("featured_agents", []),
        "hourly": hourly_map,
        "encounter_matrix": enc_counts,
        "archetype_counts": arch_counts,
        "h2o": {
            "engine": engine,
            "model": h2o.get("model", "h2oai/h2o-lightning-4b"),
            "live_calls": int(h2o.get("live_calls", 0)),
            "batched_requests": int(h2o.get("batched_requests", 0)),
            "cache_hits": int(h2o.get("cache_hits", 0)),
            "cache_hit_rate": round(float(h2o.get("cache_hit_rate", 0.0)), 4),
            "fallback_calls": int(h2o.get("fallback_calls", 0)),
            "latency_median_ms": round(float(h2o.get("latency_median_ms", 0.0)), 1),
            "latency_p95_ms": round(float(h2o.get("latency_p95_ms", 0.0)), 1),
            "total_decisions": int(h2o.get("total_decisions", 0)),
            "decisions_by_template": h2o.get("total_decisions_by_template", {}),
        },
    }


def synthesize_timeline_decisions(
    agent_convs: dict[str, list[list[int]]],
    roles_arr: list[int],
    origins_arr: list[int],
    target_total: int = 1440,
) -> list[list[int]]:
    """Fallback when building against v2 runs without replay_raw['timeline_decisions']."""
    by_hour: list[list[list[int]]] = [[] for _ in range(24)]
    for pid_s, steps in agent_convs.items():
        pid = int(pid_s)
        r_idx = roles_arr[pid] if 0 <= pid < len(roles_arr) else 0
        o_idx = origins_arr[pid] if 0 <= pid < len(origins_arr) else 1
        for s in steps:
            t = int(s[0])
            hr = max(0, min(23, t // 3600))
            by_hour[hr].append([t, pid, r_idx, o_idx, int(s[1]), int(s[2]), int(s[3]), int(s[4]), int(s[5]), int(s[6])])
    per_hr = max(20, target_total // 24)
    out: list[list[int]] = []
    for hr in range(24):
        bucket = by_hour[hr]
        if not bucket:
            continue
        # Prioritize live H2O calls first, then stride evenly across the hour
        live = [x for x in bucket if x[9] == 0]
        cached = [x for x in bucket if x[9] != 0]
        live.sort(key=lambda x: x[0])
        cached.sort(key=lambda x: x[0])
        pick_live = live[::max(1, len(live) // max(1, int(per_hr * 0.6)))] if live else []
        pick_live = pick_live[:int(per_hr * 0.65)]
        rem = max(0, per_hr - len(pick_live))
        pick_cached = cached[::max(1, len(cached) // max(1, rem))][:rem] if (cached and rem > 0) else []
        out.extend(pick_live)
        out.extend(pick_cached)
    out.sort(key=lambda x: (x[0], x[1]))
    return out[:target_total]


def quantize_half_m(v: float) -> float:
    return round(float(v) * 2.0) / 2.0


def _point_seg_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    if dx == 0.0 and dy == 0.0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def rdp_simplify(pts: list[list[float]], tol: float = 0.6) -> list[list[float]]:
    if len(pts) <= 3:
        return pts
    ax, ay = pts[0][0], pts[0][1]
    bx, by = pts[-1][0], pts[-1][1]
    max_d = -1.0
    max_i = 0
    for i in range(1, len(pts) - 1):
        d = _point_seg_dist(pts[i][0], pts[i][1], ax, ay, bx, by)
        if d > max_d:
            max_d = d
            max_i = i
    if max_d > tol:
        left = rdp_simplify(pts[: max_i + 1], tol)
        right = rdp_simplify(pts[max_i:], tol)
        return left[:-1] + right
    return [pts[0], pts[-1]]


def simplify_footprint(raw_fp: list[list[float]], tol: float = 0.6) -> list[list[float]]:
    if not raw_fp or len(raw_fp) < 3:
        return []
    pts = [[float(p[0]), float(p[1])] for p in raw_fp]
    # Remove duplicate closing point before simplifying
    if len(pts) > 3 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 0.25:
        pts = pts[:-1]
    if len(pts) > 4:
        # Close temporarily for ring simplification, then strip duplicate end
        simp = rdp_simplify(pts + [pts[0]], tol)
        if len(simp) >= 4:
            pts = simp[:-1]
    out: list[list[float]] = []
    for p in pts:
        q = [quantize_half_m(p[0]), quantize_half_m(p[1])]
        if not out or out[-1][0] != q[0] or out[-1][1] != q[1]:
            out.append(q)
    if len(out) > 3 and out[0][0] == out[-1][0] and out[0][1] == out[-1][1]:
        out.pop()
    return out if len(out) >= 3 else []


def pack_building_v6(b: dict[str, Any]) -> list[Any]:
    """Pack building with exact height_m, levels, is_highrise (idx 10), podium_height_m (idx 11)."""
    cat_str = str(b.get("category", "other"))
    cat_idx = BLDG_CAT_INDEX_V6.get(cat_str, BLDG_CAT_INDEX_V6["other"])
    fp = round_poly(b.get("footprint") or [], 1)
    c = b.get("centroid") or [0.0, 0.0]
    h_m = round(max(3.5, float(b.get("height_m", 10.5))), 1)
    raw_levels = b.get("levels")
    if raw_levels is None:
        levels = max(1, int(round(h_m / 3.4)))
    else:
        levels = max(1, int(round(float(raw_levels))))
    is_infill = 1 if b.get("is_infill") else 0
    is_highrise = (
        1
        if (
            b.get("is_highrise")
            or levels >= 9
            or h_m >= 28.0
            or cat_str in ("office_tower", "mixed_use_highrise")
        )
        else 0
    )
    raw_podium = b.get("podium_height_m")
    if raw_podium is not None and float(raw_podium) > 0:
        podium_h = round(float(raw_podium), 1)
    elif is_highrise:
        podium_h = round(min(11.0, max(6.5, h_m * 0.24)), 1)
    else:
        podium_h = 0.0
    return [
        b.get("id", ""),
        b.get("name") or "",
        cat_idx,
        b.get("zone") or "",
        fp,
        round(float(c[0]), 1),
        round(float(c[1]), 1),
        h_m,
        is_infill,
        levels,
        is_highrise,
        podium_h,
    ]


def load_context_surroundings(
    data_dir: Path,
    world_s3: dict[str, Any],
) -> tuple[list[list[Any]], list[list[float]]]:
    """Load extended Beer Sheva context_buildings & innovation_district_boundary from context_surroundings.json."""
    ctx_path = data_dir / "context_surroundings.json"
    context_packed: list[list[Any]] = []
    boundary: list[list[float]] = []

    if ctx_path.exists():
        raw = json.loads(ctx_path.read_text(encoding="utf-8"))
        for b in raw.get("context_buildings", []):
            if isinstance(b, dict):
                fp = simplify_footprint(b.get("footprint") or [], tol=0.6)
                if len(fp) < 3:
                    continue
                c = b.get("centroid")
                if c and len(c) >= 2:
                    cx, cy = quantize_half_m(c[0]), quantize_half_m(c[1])
                else:
                    cx = quantize_half_m(sum(p[0] for p in fp) / len(fp))
                    cy = quantize_half_m(sum(p[1] for p in fp) / len(fp))
                h_m = round(max(3.5, float(b.get("height_m", 9.5))), 1)
                raw_lvl = b.get("levels")
                lvl = max(1, int(round(float(raw_lvl)))) if raw_lvl is not None else max(1, int(round(h_m / 3.3)))
                context_packed.append([fp, cx, cy, h_m, lvl])
            elif isinstance(b, list) and len(b) >= 4:
                fp = simplify_footprint(b[0], tol=0.6)
                if len(fp) < 3:
                    continue
                cx, cy = quantize_half_m(b[1]), quantize_half_m(b[2])
                h_m = round(max(3.5, float(b[3])), 1)
                lvl = max(1, int(round(float(b[4])))) if len(b) >= 5 else max(1, int(round(h_m / 3.3)))
                context_packed.append([fp, cx, cy, h_m, lvl])

        raw_bnd = raw.get("innovation_district_boundary") or raw.get("district_boundary") or []
        if isinstance(raw_bnd, list) and len(raw_bnd) >= 3:
            boundary = [[round(float(p[0]), 1), round(float(p[1]), 1)] for p in raw_bnd]
            if boundary[0] != boundary[-1]:
                boundary.append(list(boundary[0]))

    # Clean fallback district boundary enclosing core Innovation District zones if context file hasn't landed yet
    if len(boundary) < 4:
        core_zones = {
            "soroka_hospital",
            "bgu_campus",
            "ben_gurion_blvd",
            "train_station",
            "gavyam_tech",
            "north_innovation_open",
        }
        pts: list[tuple[float, float]] = []
        for b in world_s3.get("buildings", []):
            if b.get("zone") in core_zones or b.get("is_infill"):
                for p in (b.get("footprint") or []):
                    pts.append((float(p[0]), float(p[1])))
        if len(pts) >= 3:
            boundary = _convex_hull_padded(pts, pad_m=28.0)

    return context_packed, boundary


def _convex_hull_padded(points: list[tuple[float, float]], pad_m: float = 28.0) -> list[list[float]]:
    pts = sorted(set(points))
    if len(pts) < 3:
        return []

    def cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    cx = sum(p[0] for p in hull) / len(hull)
    cy = sum(p[1] for p in hull) / len(hull)
    out: list[list[float]] = []
    for x, y in hull:
        dx, dy = x - cx, y - cy
        d = math.hypot(dx, dy) or 1.0
        out.append([quantize_half_m(x + (dx / d) * pad_m), quantize_half_m(y + (dy / d) * pad_m)])
    if out and out[0] != out[-1]:
        out.append(list(out[0]))
    return out


def point_in_poly(x: float, y: float, poly: list[list[float]]) -> bool:
    n = len(poly)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i][0], poly[i][1]
        xj, yj = poly[j][0], poly[j][1]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi):
            inside = not inside
        j = i
    return inside


def build_building_grid(buildings: list[dict[str, Any]], cell_m: float = 40.0) -> dict[tuple[int, int], list[tuple[float, float, float, float, list[list[float]]]]]:
    grid: dict[tuple[int, int], list[tuple[float, float, float, float, list[list[float]]]]] = {}
    pad = 3.0
    for b in buildings:
        fp = b.get("footprint") or []
        if len(fp) < 3:
            continue
        xs = [float(p[0]) for p in fp]
        ys = [float(p[1]) for p in fp]
        minx, maxx = min(xs) - pad, max(xs) + pad
        miny, maxy = min(ys) - pad, max(ys) + pad
        entry = (minx, miny, maxx, maxy, fp)
        cx0, cx1 = int(math.floor(minx / cell_m)), int(math.floor(maxx / cell_m))
        cy0, cy1 = int(math.floor(miny / cell_m)), int(math.floor(maxy / cell_m))
        for cx in range(cx0, cx1 + 1):
            for cy in range(cy0, cy1 + 1):
                grid.setdefault((cx, cy), []).append(entry)
    return grid


def hits_building(
    x: float,
    y: float,
    bgrid: dict[tuple[int, int], list[tuple[float, float, float, float, list[list[float]]]]],
    cell_m: float = 40.0,
) -> bool:
    for minx, miny, maxx, maxy, fp in bgrid.get((int(math.floor(x / cell_m)), int(math.floor(y / cell_m))), ()):
        if minx <= x <= maxx and miny <= y <= maxy:
            if point_in_poly(x, y, fp):
                return True
    return False


def generate_tree_anchors(world: dict[str, Any], sc_id: str) -> list[list[Any]]:
    """Generate realistic, non-overlapping 3D shade-tree anchors [x, y, radius_m, height_m, kind_idx]."""
    meta = world["meta"]
    w_m = float(meta["width_m"])
    h_m = float(meta["height_m"])
    bgrid = build_building_grid(world.get("buildings", []))

    trees: list[list[Any]] = []
    occ_cell = 12.0
    occ: dict[tuple[int, int], list[tuple[float, float]]] = {}

    def can_place(x: float, y: float, min_dist: float) -> bool:
        x, y = round(x, 1), round(y, 1)
        if x < 15.0 or x > w_m - 15.0 or y < 15.0 or y > h_m - 15.0:
            return False
        if hits_building(x, y, bgrid):
            return False
        gx, gy = int(math.floor(x / occ_cell)), int(math.floor(y / occ_cell))
        d2 = min_dist * min_dist
        r_cells = int(math.ceil(min_dist / occ_cell))
        for dx in range(-r_cells, r_cells + 1):
            for dy in range(-r_cells, r_cells + 1):
                for ox, oy in occ.get((gx + dx, gy + dy), ()):
                    if (x - ox) ** 2 + (y - oy) ** 2 < d2:
                        return False
        return True

    def add_tree(x: float, y: float, radius_m: float, height_m: float, kind_idx: int, min_dist: float = 12.0) -> bool:
        if not can_place(x, y, min_dist):
            return False
        trees.append([round(x, 1), round(y, 1), round(radius_m, 1), round(height_m, 1), kind_idx])
        gx, gy = int(math.floor(x / occ_cell)), int(math.floor(y / occ_cell))
        occ.setdefault((gx, gy), []).append((x, y))
        return True

    def det_hash(x: float, y: float) -> float:
        v = math.sin(x * 12.9898 + y * 78.233) * 43758.5453
        return v - math.floor(v)

    for iv in world.get("interventions", []):
        iv_id = str(iv.get("id", ""))
        kind = str(iv.get("kind", ""))
        geom = iv.get("geometry") or []
        if iv_id.startswith("int_park_pocket_") and len(geom) >= 3:
            xs = [float(p[0]) for p in geom]
            ys = [float(p[1]) for p in geom]
            cx = sum(xs) / len(geom)
            cy = sum(ys) / len(geom)
            area = 0.5 * abs(
                sum(xs[i] * ys[(i + 1) % len(geom)] - xs[(i + 1) % len(geom)] * ys[i] for i in range(len(geom)))
            )
            park_cap = min(24, max(16, int(round(area / 280.0))))
            park_placed = 0

            def _pick_park_kind(h_val: float) -> int:
                if h_val < 0.36:
                    return 0
                if h_val < 0.68:
                    return 1
                if h_val < 0.88:
                    return 2
                return 3

            # Perimeter ring inset 3.2m inward toward centroid
            for i in range(len(geom)):
                if park_placed >= park_cap:
                    break
                p0 = geom[i]
                p1 = geom[(i + 1) % len(geom)]
                dx, dy = float(p1[0]) - float(p0[0]), float(p1[1]) - float(p0[1])
                seg_len = math.hypot(dx, dy)
                if seg_len < 10.0:
                    continue
                steps = max(2, int(seg_len // 14.0))
                for s in range(steps + 1):
                    if park_placed >= park_cap:
                        break
                    t = s / max(1, steps)
                    bx = float(p0[0]) + dx * t
                    by = float(p0[1]) + dy * t
                    ix, iy = cx - bx, cy - by
                    idist = math.hypot(ix, iy) or 1.0
                    tx, ty = bx + (ix / idist) * 3.2, by + (iy / idist) * 3.2
                    if not point_in_poly(tx, ty, geom):
                        tx, ty = bx * 0.88 + cx * 0.12, by * 0.88 + cy * 0.12
                    if point_in_poly(tx, ty, geom):
                        h = det_hash(tx, ty)
                        if add_tree(tx, ty, 3.5 + h * 1.4, 6.5 + h * 2.8, _pick_park_kind(h), min_dist=9.5):
                            park_placed += 1

            # Interior jittered grove grid (two passes if compact park needs tighter spacing to hit >= 14 trees)
            minx, maxx = min(xs), max(xs)
            miny, maxy = min(ys), max(ys)
            for grid_step, min_sp in ((11.5, 9.5), (9.0, 7.8)):
                if park_placed >= (14 if grid_step < 10.0 else park_cap):
                    break
                gx_v = minx + 4.5
                while gx_v <= maxx - 4.5 and park_placed < park_cap:
                    gy_v = miny + 4.5
                    while gy_v <= maxy - 4.5 and park_placed < park_cap:
                        h1 = det_hash(gx_v, gy_v)
                        h2 = det_hash(gy_v * 1.37, gx_v * 0.73)
                        tx = gx_v + (h1 - 0.5) * 4.2
                        ty = gy_v + (h2 - 0.5) * 4.2
                        if point_in_poly(tx, ty, geom):
                            if add_tree(tx, ty, 3.6 + h1 * 1.5, 6.8 + h2 * 2.9, _pick_park_kind(h1), min_dist=min_sp):
                                park_placed += 1
                        gy_v += grid_step
                    gx_v += grid_step
        elif kind == "pedestrian_promenade" and len(geom) >= 4:
            for i in range(len(geom)):
                p0 = geom[i]
                p1 = geom[(i + 1) % len(geom)]
                dx, dy = float(p1[0]) - float(p0[0]), float(p1[1]) - float(p0[1])
                seg_len = math.hypot(dx, dy)
                if seg_len < 16.0:
                    continue
                ux, uy = dx / seg_len, dy / seg_len
                nx, ny = -uy, ux
                steps = max(1, int(seg_len // 17.5))
                for s in range(steps + 1):
                    t = s / max(1, steps)
                    bx = float(p0[0]) + dx * t
                    by = float(p0[1]) + dy * t
                    h = det_hash(bx, by)
                    for inset in (3.2, -3.2, 0.0):
                        tx, ty = bx + nx * inset, by + ny * inset
                        if point_in_poly(tx, ty, geom) or inset == 0.0:
                            k = 0 if h < 0.45 else (1 if h < 0.78 else 2)
                            if add_tree(tx, ty, 3.6 + h * 1.4, 6.8 + h * 2.6, k, min_dist=13.5):
                                break
        elif kind == "shaded_plaza" and len(geom) >= 3:
            cx = sum(float(p[0]) for p in geom) / len(geom)
            cy = sum(float(p[1]) for p in geom) / len(geom)
            for p in geom:
                tx = float(p[0]) * 0.78 + cx * 0.22
                ty = float(p[1]) * 0.78 + cy * 0.22
                h = det_hash(tx, ty)
                add_tree(tx, ty, 3.8 + h * 1.3, 7.2 + h * 2.2, 2 if h > 0.5 else 1, min_dist=10.5)

    prom_limit = 230 if sc_id == "open_boulevard" else (560 if sc_id == "connected_mixed_use" else 0)
    if prom_limit > 0:
        for e in world.get("edges", []):
            if len(trees) >= prom_limit:
                break
            if not (e.get("is_promenade") or e.get("kind") == "promenade"):
                continue
            pts = e.get("points") or []
            if len(pts) < 2:
                continue
            p0, p1 = pts[0], pts[-1]
            dx, dy = float(p1[0]) - float(p0[0]), float(p1[1]) - float(p0[1])
            seg_len = math.hypot(dx, dy)
            if seg_len < 12.0:
                continue
            nx, ny = -dy / seg_len, dx / seg_len
            mx, my = (float(p0[0]) + float(p1[0])) * 0.5, (float(p0[1]) + float(p1[1])) * 0.5
            h = det_hash(mx, my)
            side = 4.2 if h >= 0.5 else -4.2
            k = 0 if h < 0.4 else (1 if h < 0.72 else (2 if h < 0.9 else 3))
            add_tree(mx + nx * side, my + ny * side, 3.4 + h * 1.3, 6.4 + h * 2.5, k, min_dist=14.5)

    target_total = 72 if sc_id == "baseline" else (245 if sc_id == "open_boulevard" else 780)
    for e in world.get("edges", []):
        if len(trees) >= target_total:
            break
        zone = str(e.get("zone") or "")
        shade = float(e.get("shade", 0.0))
        kind = str(e.get("kind", ""))
        if kind not in ("footway", "path"):
            continue
        if shade < 0.55 and zone not in ("bgu_campus", "soroka_hospital", "gavyam_tech"):
            continue
        pts = e.get("points") or []
        if len(pts) < 2:
            continue
        p0, p1 = pts[0], pts[-1]
        dx, dy = float(p1[0]) - float(p0[0]), float(p1[1]) - float(p0[1])
        seg_len = math.hypot(dx, dy)
        if seg_len < 14.0:
            continue
        nx, ny = -dy / seg_len, dx / seg_len
        mx, my = (float(p0[0]) + float(p1[0])) * 0.5, (float(p0[1]) + float(p1[1])) * 0.5
        h = det_hash(mx, my)
        side = 4.5 if h < 0.5 else -4.5
        k = 1 if h < 0.45 else (0 if h < 0.75 else (2 if h < 0.9 else 3))
        add_tree(mx + nx * side, my + ny * side, 3.3 + h * 1.4, 6.2 + h * 2.8, k, min_dist=24.0)

    return trees


def compute_timeline_48(
    frames_flat: list[list[int]],
    origins_arr: list[int],
    states_list: list[str],
    sparks: list[list[int]],
    norm_summary: dict[str, Any],
    total_trips: int,
    frame_interval_s: int,
) -> list[list[int]]:
    """Compute 48 half-hour MineScope-style timeline bins:
    [t_start_s, ext_active, local_active, cum_trips, interactions].
    """
    indoor_idx = states_list.index("indoor") if "indoor" in states_list else 5
    scale = float(norm_summary.get("visual_scale_factor") or 9.5)
    n_frames = len(frames_flat)
    n_origins = len(origins_arr)

    ext_sum = [0.0] * 48
    loc_sum = [0.0] * 48
    frame_cnt = [0] * 48

    for f_idx, flat in enumerate(frames_flat):
        t_s = f_idx * frame_interval_s
        b = min(47, max(0, t_s // 1800))
        frame_cnt[b] += 1
        e_c = 0
        l_c = 0
        for i in range(0, len(flat), 4):
            st = flat[i + 3]
            if st == indoor_idx:
                continue
            pid = flat[i]
            o_idx = origins_arr[pid] if 0 <= pid < n_origins else 1
            if o_idx <= 1:
                e_c += 1
            else:
                l_c += 1
        ext_sum[b] += e_c * scale
        loc_sum[b] += l_c * scale

    ext_avg = [int(round(ext_sum[b] / max(1, frame_cnt[b]))) for b in range(48)]
    loc_avg = [int(round(loc_sum[b] / max(1, frame_cnt[b]))) for b in range(48)]

    # Distribute hourly encounters across half-hour bins using real spark timestamps
    spark_bins = [0] * 48
    for sp in sparks:
        b = min(47, max(0, int(sp[0]) // 1800))
        spark_bins[b] += 1

    hourly = norm_summary.get("hourly", {})
    hourly_enc = hourly.get("encounters") or [0] * 24
    interactions_48 = [0] * 48
    for h in range(24):
        h_total = int(hourly_enc[h]) if h < len(hourly_enc) else 0
        b0, b1 = 2 * h, 2 * h + 1
        s0, s1 = spark_bins[b0], spark_bins[b1]
        if s0 + s1 > 0:
            v0 = int(round(h_total * (s0 / (s0 + s1))))
        else:
            w0 = ext_avg[b0] + loc_avg[b0]
            w1 = ext_avg[b1] + loc_avg[b1]
            v0 = int(round(h_total * (w0 / (w0 + w1)))) if (w0 + w1) > 0 else (h_total // 2)
        interactions_48[b0] = v0
        interactions_48[b1] = max(0, h_total - v0)

    # Smooth cumulative daily trips curve normalized to exact total_trips
    hourly_arr = hourly.get("external_arrivals") or [0] * 24
    hourly_dep = hourly.get("external_departures") or [0] * 24
    hourly_poi = hourly.get("poi_visits") or [0] * 24
    hourly_cs = hourly.get("bgu_soroka_crossings") or [0] * 24
    hourly_cg = hourly.get("bgu_gavyam_crossings") or [0] * 24

    raw_weights = [0.0] * 48
    for h in range(24):
        h_events = (
            float(hourly_arr[h])
            + float(hourly_dep[h])
            + float(hourly_poi[h]) * 0.65
            + float(hourly_cs[h])
            + float(hourly_cg[h])
        )
        b0, b1 = 2 * h, 2 * h + 1
        a0 = float(ext_avg[b0] + loc_avg[b0])
        a1 = float(ext_avg[b1] + loc_avg[b1])
        denom = a0 + a1
        if denom > 0:
            raw_weights[b0] = h_events * (a0 / denom) + a0 * 0.15
            raw_weights[b1] = h_events * (a1 / denom) + a1 * 0.15
        else:
            raw_weights[b0] = max(1.0, h_events * 0.5)
            raw_weights[b1] = max(1.0, h_events * 0.5)

    w_total = sum(raw_weights) or 1.0
    cum_trips_48: list[int] = []
    running = 0.0
    for b in range(48):
        running += raw_weights[b]
        val = int(round(total_trips * (running / w_total)))
        if b == 47:
            val = total_trips
        elif cum_trips_48 and val < cum_trips_48[-1]:
            val = cum_trips_48[-1]
        cum_trips_48.append(val)

    return [
        [b * 1800, ext_avg[b], loc_avg[b], cum_trips_48[b], interactions_48[b]]
        for b in range(48)
    ]


def compute_corridor_flows(
    world: dict[str, Any],
    summary_raw: dict[str, Any],
    norm_summary: dict[str, Any],
    edge_flow_windows: dict[str, list[int]],
    edge_count_matches: bool = True,
) -> dict[str, Any]:
    """Compute Inter-District Movement Summary powering the redesigned right-side graphs."""
    ca = norm_summary.get("commute_analysis") or {}
    kpis = summary_raw.get("kpis") or {}

    bgu_soroka = int(norm_summary.get("bgu_soroka_crossings", 0))
    bgu_gavyam = int(norm_summary.get("bgu_gavyam_crossings", 0))
    station_district = int(round(float(ca.get("daily_rail_commute_trips", 0))))
    external_legs_total = int(round(float(ca.get("daily_external_commute_trips", 0))))
    internal_infill = int(norm_summary.get("infill_poi_visits", 0))
    total_trips = int(round(float(kpis.get("total_trips", 0))))

    # Compute Neighborhood B <-> Campus walk legs from actual boundary-crossing edge flows
    # (only when replay edge array length matches world edges; otherwise fall back to origin-calibrated legs)
    nb_boundary_flow = 0
    if edge_count_matches:
        nodes_zone: dict[int, str] = {}
        for nd in world.get("nodes", []):
            nid = nd.get("id")
            if nid is not None:
                nodes_zone[int(nid)] = str(nd.get("zone") or "")

        all_24h = edge_flow_windows.get("all_24h") or []
        core_campus_zones = {"bgu_campus", "soroka_hospital", "ben_gurion_blvd", "north_innovation_open"}
        for idx, e in enumerate(world.get("edges", [])):
            if idx >= len(all_24h):
                break
            zu = nodes_zone.get(int(e.get("u", -1)), "")
            zv = nodes_zone.get(int(e.get("v", -1)), "")
            if (zu == "neighborhood_b" and zv in core_campus_zones) or (zv == "neighborhood_b" and zu in core_campus_zones):
                nb_boundary_flow += int(all_24h[idx])

    nb_pop = int((ca.get("counts_by_origin") or {}).get("adjacent_neighborhood_b", 0))
    if nb_boundary_flow > 1000:
        neighb_campus = nb_boundary_flow
    else:
        neighb_campus = int(round(nb_pop * 2.0))

    # If summary.json explicitly emits zone_flows, pass it through AND prefer explicit neighb_campus if present
    zf = summary_raw.get("zone_flows")
    out: dict[str, Any] = {
        "bgu_soroka": bgu_soroka,
        "bgu_gavyam": bgu_gavyam,
        "station_district": station_district,
        "neighb_campus": neighb_campus,
        "internal_infill": internal_infill,
        "external_legs_total": external_legs_total,
        "total_trips": total_trips,
    }
    if isinstance(zf, dict) and zf:
        out["zone_flows"] = zf
    return out


def compute_camera_presets_v5(world_s3: dict[str, Any]) -> list[dict[str, Any]]:
    meta = world_s3["meta"]
    w = float(meta["width_m"])
    h = float(meta["height_m"])
    zones = world_s3.get("zones", {})
    lm_by_kind: dict[str, list[dict[str, Any]]] = {}
    for lm in world_s3.get("landmarks", []):
        lm_by_kind.setdefault(lm.get("kind", ""), []).append(lm)

    def z_center(zid: str, fallback: tuple[float, float]) -> tuple[float, float]:
        z = zones.get(zid)
        if z and z.get("centroid"):
            return float(z["centroid"][0]), float(z["centroid"][1])
        if z and z.get("bbox"):
            b = z["bbox"]
            return (float(b[0]) + float(b[2])) * 0.5, (float(b[1]) + float(b[3])) * 0.5
        return fallback

    bg_cx, bg_cy = z_center("ben_gurion_blvd", (w * 0.38, h * 0.35))
    if lm_by_kind.get("boulevard"):
        bg_cx = float(lm_by_kind["boulevard"][0]["x"])
        bg_cy = float(lm_by_kind["boulevard"][0]["y"])

    bridges = [b for b in lm_by_kind.get("bridge", []) if "haskala" not in str(b.get("label", "")).lower()]
    gy_cx, gy_cy = z_center("gavyam_tech", (w * 0.74, h * 0.52))
    st_cx, st_cy = z_center("train_station", (w * 0.62, h * 0.42))
    if bridges:
        bx = sum(float(b["x"]) for b in bridges) / len(bridges)
        by = sum(float(b["y"]) for b in bridges) / len(bridges)
        br_cx, br_cy = (bx + gy_cx + st_cx) / 3.0, (by + gy_cy + st_cy) / 3.0
    else:
        br_cx, br_cy = (st_cx + gy_cx) * 0.5, (st_cy + gy_cy) * 0.5

    infill = [b["centroid"] for b in world_s3.get("buildings", []) if b.get("is_infill") and b.get("centroid")]
    if infill:
        xs = [float(c[0]) for c in infill]
        ys = [float(c[1]) for c in infill]
        no_cx, no_cy = (min(xs) + max(xs)) * 0.5, (min(ys) + max(ys)) * 0.5
    else:
        no_cx, no_cy = z_center("north_innovation_open", (w * 0.60, h * 0.58))

    d_cx, d_cy = round(w * 0.50, 1), round(h * 0.48, 1)
    bg_cx, bg_cy = round(bg_cx, 1), round(bg_cy, 1)
    br_cx, br_cy = round(br_cx, 1), round(br_cy, 1)
    no_cx, no_cy = round(no_cx, 1), round(no_cy, 1)

    return [
        {
            "id": "district",
            "label": "District",
            "center_xy": [d_cx, d_cy],
            "center_lonlat": xy_to_lonlat(meta, d_cx, d_cy),
            "distance_m": 1520,
            "pitch_deg": 56,
            "bearing_deg": -14,
            "zoom": 14.35,
            "pitch": 56,
            "bearing": -14,
        },
        {
            "id": "seam",
            "label": "Ben-Gurion",
            "center_xy": [bg_cx, bg_cy],
            "center_lonlat": xy_to_lonlat(meta, bg_cx, bg_cy),
            "distance_m": 520,
            "pitch_deg": 62,
            "bearing_deg": -18,
            "zoom": 16.05,
            "pitch": 62,
            "bearing": -18,
        },
        {
            "id": "bridge",
            "label": "Gav-Yam & Rail",
            "center_xy": [br_cx, br_cy],
            "center_lonlat": xy_to_lonlat(meta, br_cx, br_cy),
            "distance_m": 690,
            "pitch_deg": 58,
            "bearing_deg": -20,
            "zoom": 15.65,
            "pitch": 58,
            "bearing": -20,
        },
        {
            "id": "north",
            "label": "North Campus",
            "center_xy": [no_cx, no_cy],
            "center_lonlat": xy_to_lonlat(meta, no_cx, no_cy),
            "distance_m": 1020,
            "pitch_deg": 69,
            "bearing_deg": -14,
            "zoom": 15.25,
            "pitch": 69,
            "bearing": -14,
        },
    ]


def _sync_qgis_into_dir(out_dir: Path, gpkg_path: Path) -> None:
    """Run sync_from_qgis into `out_dir` (direct import if numpy available, else venv subprocess)."""
    repo_root = Path(__file__).resolve().parents[2]
    sync_script = repo_root / "simulation" / "scripts" / "sync_from_qgis.py"
    sim_scripts_dir = str(sync_script.parent)
    try:
        if sim_scripts_dir not in sys.path:
            sys.path.insert(0, sim_scripts_dir)
        from sync_from_qgis import sync_from_qgis

        sync_from_qgis(
            gpkg_path=gpkg_path,
            out_dir=out_dir,
            ref_dir=None,
            scenarios=[sc_id for sc_id, _, _, _ in SCENARIO_ORDER],
            skip_context=False,
            verify=False,
            verbose=False,
        )
        return
    except ImportError:
        pass

    venv_py = repo_root / ".venv" / "bin" / "python"
    py_exe = str(venv_py) if venv_py.exists() else sys.executable
    subprocess.run(
        [
            py_exe,
            str(sync_script),
            "--gpkg",
            str(gpkg_path),
            "--out-dir",
            str(out_dir),
            "--quiet",
        ],
        check=True,
    )


def build_v6_bundle(
    data_dir: Path,
    runs_dir: Path,
    gpkg_path: Path | None = None,
    frame_stride: int = 1,
    max_raw_calls: int = 24,
    max_sparks: int = 6000,
    max_timeline_decisions: int = 1800,
) -> dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[2]
    if gpkg_path is None or not gpkg_path.exists():
        for cand in (
            data_dir / "qgis" / "street_networks.gpkg",
            repo_root / "simulation" / "data" / "qgis" / "street_networks.gpkg",
        ):
            if cand.exists():
                gpkg_path = cand
                break
        else:
            gpkg_path = None

    required = [data_dir / f"world_{sc_id}.json" for sc_id, _, _, _ in SCENARIO_ORDER]
    required.extend([data_dir / "context_surroundings.json", data_dir / "population_spec.json"])
    missing = [p for p in required if not p.exists()]

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if missing and gpkg_path is not None and gpkg_path.exists():
            tmp_ctx = tempfile.TemporaryDirectory(prefix="incom_qgis_")
            effective_data_dir = Path(tmp_ctx.name)
            print(
                f"[export_app_data] Materializing ephemeral QGIS JSONs into {effective_data_dir} from {gpkg_path}...",
                flush=True,
            )
            _sync_qgis_into_dir(effective_data_dir, gpkg_path)
        else:
            effective_data_dir = data_dir

        worlds: dict[str, dict[str, Any]] = {}
        for sc_id, _, _, _ in SCENARIO_ORDER:
            wpath = effective_data_dir / f"world_{sc_id}.json"
            if not wpath.exists():
                raise FileNotFoundError(f"Missing world file: {wpath}")
            worlds[sc_id] = json.loads(wpath.read_text(encoding="utf-8"))

        pop_spec_path = effective_data_dir / "population_spec.json"
        pop_spec: dict[str, Any] | None = None
        if pop_spec_path.exists():
            try:
                pop_spec = json.loads(pop_spec_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pop_spec = None

        context_buildings, district_boundary = load_context_surroundings(
            effective_data_dir, worlds["connected_mixed_use"]
        )
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

    base_world = worlds["baseline"]
    base_bldg_ids: set[str] = set()
    base_buildings_packed: list[list[Any]] = []
    for b in base_world.get("buildings", []):
        if not b.get("is_infill"):
            bid = str(b.get("id", ""))
            base_bldg_ids.add(bid)
            base_buildings_packed.append(pack_building_v6(b))

    polylines: list[list[list[float]]] = []
    poly_lookup: dict[tuple[tuple[float, float], ...], int] = {}

    def intern_polyline(raw_pts: list[list[float]]) -> int:
        pts = round_poly(raw_pts, 1)
        k = poly_key(pts)
        idx = poly_lookup.get(k)
        if idx is None:
            idx = len(polylines)
            polylines.append(pts)
            poly_lookup[k] = idx
        return idx

    overall_engine = "h2o"
    overall_model = "h2oai/h2o-lightning-4b"
    frame_interval_s = 30
    coord_scale = 10
    states_list = ["walking", "waiting_gate", "dwelling_poi", "transit", "encounter", "indoor"]
    templates_list = list(TEMPLATES_CANON)
    stay_kinds_list = list(STAY_KINDS_CANON)

    scenarios_out: list[dict[str, Any]] = []

    for sc_id, num, short_label, accent in SCENARIO_ORDER:
        world = worlds[sc_id]
        wmeta = world["meta"]
        run_dir = runs_dir / sc_id
        summary_raw = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
        with gzip.open(run_dir / "replay_data.json.gz", "rt", encoding="utf-8") as gz:
            replay_raw = json.load(gz)

        frame_interval_s = int(replay_raw.get("frame_interval_s", 30)) * frame_stride
        coord_scale = int(replay_raw.get("quantization_scale", 10))
        if replay_raw.get("states"):
            states_list = list(replay_raw["states"])
        if replay_raw.get("templates"):
            templates_list = list(replay_raw["templates"])
        if replay_raw.get("stay_kinds"):
            stay_kinds_list = list(replay_raw["stay_kinds"])

        vis_fallback = int(replay_raw.get("population_visualized") or len(replay_raw.get("agent_meta") or []))
        norm_summary = normalize_summary(summary_raw, world, vis_count_fallback=vis_fallback, pop_spec=pop_spec)
        total_trips = int(round(float((summary_raw.get("kpis") or {}).get("total_trips", 0))))
        norm_summary["total_trips"] = total_trips

        # V8: Derive exact full-population hourly occupancy (in_district & indoor_occupancy)
        pop_total = int(norm_summary.get("population", 38000))
        cbo = (norm_summary.get("commute_analysis") or {}).get("counts_by_origin") or {}
        base_local = int(cbo.get("district_live_work", 0)) + int(cbo.get("adjacent_neighborhood_b", 0))
        h_map = norm_summary.get("hourly") or {}
        h_out = h_map.get("active_outdoor") or [0.0] * 24
        h_arr = h_map.get("external_arrivals") or [0] * 24
        h_dep = h_map.get("external_departures") or [0] * 24
        in_district_24: list[int] = []
        indoor_occ_24: list[int] = []
        hourly_src = summary_raw.get("hourly") or []
        if len(hourly_src) >= 24 and all("in_district" in (hourly_src[h] or {}) for h in range(24)):
            # Simulated full-population occupancy (simulate.py, district boundary per agent location)
            for h in range(24):
                rec = hourly_src[h]
                occ = int(rec["in_district"])
                out_in = int(rec.get("in_district_outdoor", min(occ, int(round(float(h_out[h]))))))
                in_district_24.append(occ)
                indoor_occ_24.append(max(0, occ - out_in))
            h_map["in_district_outdoor"] = [int(hourly_src[h].get("in_district_outdoor", 0)) for h in range(24)]
            if isinstance(summary_raw.get("in_district_48"), list) and len(summary_raw["in_district_48"]) == 48:
                norm_summary["in_district_48"] = [int(v) for v in summary_raw["in_district_48"]]
        else:
            # Fallback for summaries written before simulate.py recorded in_district. This estimate
            # counts every adjacent_neighborhood_b resident as present all night (over-count).
            cum_ext = 0
            for h in range(24):
                cum_ext += int(h_arr[h]) - int(h_dep[h])
                net_ext = max(0, cum_ext)
                out_val = float(h_out[h])
                occ = int(round(min(pop_total, max(out_val, base_local + net_ext))))
                in_district_24.append(occ)
                indoor_occ_24.append(max(0, occ - int(round(out_val))))
        h_map["in_district"] = in_district_24
        h_map["indoor_occupancy"] = indoor_occ_24

        if norm_summary["h2o"]["engine"] == "mock":
            overall_engine = "mock"
        if norm_summary["h2o"].get("model"):
            overall_model = norm_summary["h2o"]["model"]

        extra_buildings = [
            pack_building_v6(b)
            for b in world.get("buildings", [])
            if b.get("is_infill") or str(b.get("id", "")) not in base_bldg_ids
        ]

        edges_packed = []
        num_edges = len(world.get("edges", []))
        for idx, e in enumerate(world.get("edges", [])):
            eid = e.get("id", idx)
            pts = e.get("points") or []
            p_idx = intern_polyline(pts) if len(pts) >= 2 else -1
            kind = str(e.get("kind", "footway"))
            k_idx = EDGE_KIND_INDEX.get(kind, EDGE_KIND_INDEX["footway"])
            shade_pct = int(round(max(0.0, min(1.0, float(e.get("shade", 0.3)))) * 100))
            width_dm = int(round(float(e.get("width_m", 3.0)) * 10))
            flags = 0
            if e.get("is_promenade") or kind == "promenade":
                flags |= 1
            if e.get("is_crossing") or kind == "crossing":
                flags |= 2
            if e.get("is_gate_link"):
                flags |= 4
            if e.get("is_bridge") or kind == "bridge":
                flags |= 8
            if e.get("is_new_in_scenario"):
                flags |= 16
            if kind == "rail":
                flags |= 32
            edges_packed.append([eid, p_idx, k_idx, shade_pct, width_dm, flags])

        gates_packed = [
            [round(float(nd["x"]), 1), round(float(nd["y"]), 1), round(float(nd["gate_delay_s"]), 1)]
            for nd in world.get("nodes", [])
            if nd.get("is_gate") and float(nd.get("gate_delay_s", 0.0)) > 0
        ]

        barriers_out = [
            {
                "id": br.get("id", ""),
                "kind": br.get("kind", "campus_fence"),
                "label": br.get("label", ""),
                "points": round_poly(br.get("points") or [], 1),
                "active": bool(br.get("active", True)),
            }
            for br in world.get("barriers", [])
        ]

        interventions_out = []
        for iv in world.get("interventions", []):
            geom = iv.get("geometry") or []
            geom_pts = [round_pt(geom, 1)] if (geom and isinstance(geom[0], (int, float))) else round_poly(geom, 1)
            interventions_out.append({
                "id": iv.get("id", ""),
                "kind": iv.get("kind", ""),
                "label": iv.get("label", ""),
                "zone": iv.get("zone", ""),
                "geometry_type": iv.get("geometry_type", "polygon" if len(geom_pts) >= 3 else "polyline"),
                "geometry": geom_pts,
            })

        qgis_trees = load_planned_trees_from_gpkg(gpkg_path, sc_id, wmeta)
        tree_anchors = qgis_trees if qgis_trees is not None else generate_tree_anchors(world, sc_id)

        landmarks_out = [
            {
                "id": lm.get("id", ""),
                "label": lm.get("label", ""),
                "x": round(float(lm["x"]), 1),
                "y": round(float(lm["y"]), 1),
                "lonlat": lm.get("lonlat") or xy_to_lonlat(wmeta, float(lm["x"]), float(lm["y"])),
                "kind": lm.get("kind", ""),
            }
            for lm in world.get("landmarks", [])
        ]

        portals_out = [
            {
                "id": p.get("id", ""),
                "label": p.get("label", ""),
                "origin_bucket": p.get("origin_bucket", ""),
                "mode": p.get("mode", ""),
                "x": round(float(p["x"]), 1),
                "y": round(float(p["y"]), 1),
                "lonlat": p.get("lonlat") or xy_to_lonlat(wmeta, float(p["x"]), float(p["y"])),
            }
            for p in world.get("portals", [])
        ]

        agent_meta_raw = replay_raw.get("agent_meta", [])
        if isinstance(agent_meta_raw, dict):
            am_iter = [{"pid": int(k), **v} if isinstance(v, dict) else {"pid": int(k)} for k, v in agent_meta_raw.items()]
        else:
            am_iter = list(agent_meta_raw)
        max_pid = max((int(a.get("pid", i)) for i, a in enumerate(am_iter)), default=-1)
        roles_arr = [0] * (max_pid + 1)
        origins_arr = [1] * (max_pid + 1)
        for i, am in enumerate(am_iter):
            pid = int(am.get("pid", i))
            r_idx = am.get("role_idx")
            if r_idx is None:
                r_idx = ARCH_INDEX.get(str(am.get("role", "bgu_student")), 0)
            o_idx = am.get("origin_idx")
            if o_idx is None:
                o_idx = ORIGIN_INDEX.get(str(am.get("origin_bucket", "greater_beersheba_commuter")), 1)
            roles_arr[pid] = int(r_idx)
            origins_arr[pid] = int(o_idx)

        raw_frames = replay_raw.get("frames", [])
        frames_flat: list[list[int]] = []
        for f_idx in range(0, len(raw_frames), frame_stride):
            fr = raw_frames[f_idx]
            flat: list[int] = []
            for row in fr:
                pid = int(row[0])
                x_dm, y_dm = int(row[1]), int(row[2])
                r_idx = int(row[3])
                st_idx = int(row[4]) if len(row) > 4 else 0
                if pid >= len(roles_arr):
                    pad = pid + 1 - len(roles_arr)
                    roles_arr.extend([0] * pad)
                    origins_arr.extend([1] * pad)
                roles_arr[pid] = r_idx
                flat.extend((pid, x_dm, y_dm, st_idx))
            frames_flat.append(flat)

        efw_raw = replay_raw.get("edge_flow_windows")
        edge_count_matches = True
        if efw_raw and isinstance(efw_raw, dict):
            edge_count_matches = len(efw_raw.get("all_24h") or []) == num_edges
            edge_flow_windows = {}
            for wk in ("all_24h", "morning_07_10", "midday_11_15", "evening_18_23"):
                arr = [int(v) for v in (efw_raw.get(wk) or [])]
                if len(arr) < num_edges:
                    arr.extend([0] * (num_edges - len(arr)))
                elif len(arr) > num_edges:
                    arr = arr[:num_edges]
                edge_flow_windows[wk] = arr
        else:
            raw_ehf = replay_raw.get("edge_hourly_flow", {})
            edge_flow_windows = {wk: [0] * num_edges for wk in ("all_24h", "morning_07_10", "midday_11_15", "evening_18_23")}
            for eid_s, hrs in raw_ehf.items():
                ei = int(eid_s)
                if 0 <= ei < num_edges:
                    edge_flow_windows["all_24h"][ei] = sum(int(x) for x in hrs)
                    edge_flow_windows["morning_07_10"][ei] = sum(int(x) for x in hrs[7:11])
                    edge_flow_windows["midday_11_15"][ei] = sum(int(x) for x in hrs[11:16])
                    edge_flow_windows["evening_18_23"][ei] = sum(int(x) for x in hrs[18:24])

        stay_points = []
        for sp in replay_raw.get("stay_points", []):
            stay_points.append([
                int(sp[0]), int(sp[1]),
                round(float(sp[2]), 1), int(sp[3]), int(sp[4]),
                round(float(sp[5]), 1), round(float(sp[6]), 1), round(float(sp[7]), 1),
                int(sp[8]), str(sp[9])[:80],
            ])

        raw_cat = replay_raw.get("decision_catalog", [])
        cat_cids = [str(c.get("raw_call_id")) for c in raw_cat if c.get("raw_call_id")]
        if len(cat_cids) > max_raw_calls:
            step = max(1, len(cat_cids) // max_raw_calls)
            wanted_cids = set(cat_cids[::step][:max_raw_calls])
        else:
            wanted_cids = set(cat_cids)
        feat_pids = {str(f.get("pid")) for f in norm_summary.get("featured_agents", [])}
        raw_convs = replay_raw.get("agent_conversations", {})
        for fpid in feat_pids:
            for stp in raw_convs.get(fpid, []):
                cidx = int(stp[4])
                if 0 <= cidx < len(raw_cat) and raw_cat[cidx].get("raw_call_id"):
                    wanted_cids.add(str(raw_cat[cidx]["raw_call_id"]))

        calls_by_id = load_raw_calls_by_id(run_dir / "calls.jsonl", wanted_cids, max_raw=max_raw_calls + 40)

        decision_catalog_out = []
        for c in raw_cat:
            cid = str(c.get("raw_call_id") or "")
            entry: dict[str, Any] = {
                "template": c.get("template", "pick_route"),
                "scene_summary": str(c.get("scene_summary", ""))[:200],
                "question_text": str(c.get("question_text", ""))[:180],
                "options": list(c.get("options") or []),
                "option_labels": [str(x)[:72] for x in (c.get("option_labels") or [])] if isinstance(c.get("option_labels"), list) else c.get("option_labels"),
                "probabilities": [round(float(p), 4) for p in (c.get("probabilities") or [])],
                "latency_ms": round(float(c.get("latency_ms", 0.0)), 1),
                "model": c.get("model", overall_model),
                "probability_source": c.get("probability_source", "native"),
            }
            if cid and cid in calls_by_id:
                entry["raw"] = calls_by_id[cid]
            decision_catalog_out.append(entry)

        agent_convs_out: dict[str, list[list[int]]] = {}
        for pid_s, steps in raw_convs.items():
            if not steps:
                continue
            agent_convs_out[str(pid_s)] = [
                [int(s[0]), int(s[1]), int(s[2]), int(s[3]), int(s[4]), int(s[5]), int(s[6])]
                for s in steps
            ]

        raw_td = replay_raw.get("timeline_decisions")
        if raw_td and isinstance(raw_td, list):
            stride_td = max(1, len(raw_td) // max(1, max_timeline_decisions)) if len(raw_td) > max_timeline_decisions else 1
            timeline_decisions_out = []
            for row in raw_td[::stride_td][:max_timeline_decisions]:
                if len(row) >= 10:
                    pid_td = int(row[1])
                    r_td, o_td = int(row[2]), int(row[3])
                    if pid_td >= len(roles_arr):
                        pad = pid_td + 1 - len(roles_arr)
                        roles_arr.extend([0] * pad)
                        origins_arr.extend([1] * pad)
                    roles_arr[pid_td] = r_td
                    origins_arr[pid_td] = o_td
                    timeline_decisions_out.append([
                        int(row[0]), pid_td, r_td, o_td,
                        int(row[4]), int(row[5]), int(row[6]), int(row[7]), int(row[8]), int(row[9]),
                    ])
            timeline_decisions_out.sort(key=lambda x: (x[0], x[1]))
        else:
            timeline_decisions_out = synthesize_timeline_decisions(
                agent_convs_out, roles_arr, origins_arr, target_total=min(1560, max_timeline_decisions)
            )

        raw_sparks = replay_raw.get("encounter_sparks", [])
        if len(raw_sparks) > max_sparks:
            cross_sp = [sp for sp in raw_sparks if sp[3] != sp[4]]
            same_sp = [sp for sp in raw_sparks if sp[3] == sp[4]]
            if len(cross_sp) > int(max_sparks * 0.72):
                cross_sp = cross_sp[::max(1, len(cross_sp) // int(max_sparks * 0.72))]
            rem = max(0, max_sparks - len(cross_sp))
            same_sp = same_sp[::max(1, len(same_sp) // max(1, rem))][:rem] if rem else []
            raw_sparks = sorted(cross_sp + same_sp, key=lambda x: x[0])
        sparks_out = [[int(sp[0]), int(sp[1]), int(sp[2]), int(sp[3]), int(sp[4]), 1 if sp[3] != sp[4] else 0] for sp in raw_sparks]

        timeline_48 = compute_timeline_48(
            frames_flat, origins_arr, states_list, sparks_out, norm_summary, total_trips, frame_interval_s
        )
        corridor_flows = compute_corridor_flows(
            world, summary_raw, norm_summary, edge_flow_windows, edge_count_matches=edge_count_matches
        )

        scenarios_out.append({
            "id": sc_id,
            "num": num,
            "short_label": short_label,
            "label": wmeta.get("label", short_label),
            "subtitle": wmeta.get("subtitle", ""),
            "accent": accent,
            "landmarks": landmarks_out,
            "portals": portals_out,
            "extra_buildings": extra_buildings,
            "barriers": barriers_out,
            "interventions": interventions_out,
            "tree_anchors": tree_anchors,
            "gates": gates_packed,
            "edges": edges_packed,
            "summary": norm_summary,
            "corridor_flows": corridor_flows,
            "timeline_48": timeline_48,
            "edge_flow_windows": edge_flow_windows,
            "stay_points": stay_points,
            "agent_meta": {"roles": roles_arr, "origins": origins_arr},
            "frames_flat": frames_flat,
            "sparks": sparks_out,
            "decision_catalog": decision_catalog_out,
            "agent_conversations": agent_convs_out,
            "timeline_decisions": timeline_decisions_out,
        })

    meta_base = base_world["meta"]
    w_m = round(float(meta_base["width_m"]), 1)
    h_m = round(float(meta_base["height_m"]), 1)
    center_lonlat = (meta_base.get("projection") or {}).get("center_lonlat") or xy_to_lonlat(meta_base, w_m * 0.5, h_m * 0.5)
    proj = meta_base.get("projection") or {
        "crs": "local_equirectangular_wgs84",
        "lat0": meta_base["lat0"],
        "lon0": meta_base["lon0"],
        "meters_per_deg_lat": meta_base["meters_per_deg_lat"],
        "meters_per_deg_lon": meta_base["meters_per_deg_lon"],
        "center_lonlat": center_lonlat,
        "bounds_lonlat": [
            [meta_base["bbox"][1], meta_base["bbox"][0]],
            [meta_base["bbox"][3], meta_base["bbox"][2]],
        ],
    }

    return {
        "meta": {
            "schema_version": "6.0",
            "title": "Innovation Communities",
            "width_m": w_m,
            "height_m": h_m,
            "local_bounds_m": [0.0, 0.0, w_m, h_m],
            "center_xy_m": [round(w_m * 0.5, 2), round(h_m * 0.5, 2)],
            "center_lat": round(float(center_lonlat[1]), 6),
            "center_lon": round(float(center_lonlat[0]), 6),
            "altitude_m": 295.0,
            "bbox": meta_base.get("bbox"),
            "projection": proj,
            "engine": overall_engine,
            "model_name": overall_model,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "frame_interval_s": frame_interval_s,
            "coord_scale": coord_scale,
            "context_buildings_count": len(context_buildings),
        },
        "weather": compute_weather_profile(),
        "seasons": SEASONS_DEF,
        "archetypes": ARCHETYPE_DEFS_V7,
        "origin_buckets": ORIGIN_DEFS_V7,
        "states": states_list,
        "templates": templates_list,
        "stay_kinds": stay_kinds_list,
        "camera_presets": compute_camera_presets_v5(worlds["connected_mixed_use"]),
        "base": {
            "building_categories": BUILDING_CATEGORIES_V6,
            "buildings": base_buildings_packed,
            "edge_kinds": EDGE_KINDS,
            "polylines": polylines,
            "tree_kinds": TREE_KINDS,
        },
        "context_buildings": context_buildings,
        "district_boundary": district_boundary,
        "scenarios": scenarios_out,
    }


def main() -> None:
    frontend_dir = Path(__file__).resolve().parent.parent
    repo_root = frontend_dir.parent
    sim_data_dir = repo_root / "simulation" / "data"
    parser = argparse.ArgumentParser(description="Export V6 Three.js + Takram Atmosphere app data bundle")
    parser.add_argument("--data-dir", type=Path, default=sim_data_dir)
    parser.add_argument("--runs-dir", type=Path, default=sim_data_dir / "runs")
    parser.add_argument("--gpkg", type=Path, default=sim_data_dir / "qgis" / "street_networks.gpkg")
    parser.add_argument("--out", type=Path, default=frontend_dir / "public" / "data" / "bundle.json.gz")
    parser.add_argument("--frame-stride", type=int, default=1)
    parser.add_argument("--max-raw-calls", type=int, default=24)
    parser.add_argument("--max-sparks", type=int, default=6000)
    parser.add_argument("--max-timeline-decisions", type=int, default=1800)
    args = parser.parse_args()

    bundle = build_v6_bundle(
        args.data_dir,
        args.runs_dir,
        gpkg_path=args.gpkg,
        frame_stride=args.frame_stride,
        max_raw_calls=args.max_raw_calls,
        max_sparks=args.max_sparks,
        max_timeline_decisions=args.max_timeline_decisions,
    )
    raw_bytes = json.dumps(bundle, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    gz_bytes = gzip.compress(raw_bytes, compresslevel=9)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(gz_bytes)

    m = bundle["meta"]
    print(f"[export_app_data] Wrote {args.out}")
    print(f"  Schema:       v{m['schema_version']} | engine={m['engine']} | model={m['model_name']}")
    print(f"  Bounds/Geo:   {m['width_m']}m x {m['height_m']}m | center=({m['center_lat']}, {m['center_lon']}, {m['altitude_m']}m)")
    print(f"  Size:         raw={len(raw_bytes) / (1024*1024):.2f} MB -> gzip={len(gz_bytes) / (1024*1024):.2f} MB")
    print(f"  Base assets:  {len(bundle['base']['buildings'])} OSM buildings, {len(bundle['base']['polylines'])} polylines")
    print(f"  Surroundings: {len(bundle['context_buildings'])} context buildings | boundary vertices={len(bundle['district_boundary'])}")
    for sc in bundle["scenarios"]:
        s = sc["summary"]
        cf = sc["corridor_flows"]
        hr_cnt = sum(1 for b in sc["extra_buildings"] if b[10] == 1)
        print(
            f"  Scenario {sc['num']} ({sc['id']}): pop={s['population']:,} (vis={s['population_visualized']:,}) | "
            f"extra_bldg={len(sc['extra_buildings'])} (highrises={hr_cnt}) | trees={len(sc['tree_anchors'])} | "
            f"timeline_48={len(sc['timeline_48'])} (end_cum={sc['timeline_48'][-1][3]:,}) | "
            f"corridors: soroka={cf['bgu_soroka']:,}, gavyam={cf['bgu_gavyam']:,}, "
            f"station={cf['station_district']:,}, neighb_b={cf['neighb_campus']:,}, infill={cf['internal_infill']:,}"
        )


if __name__ == "__main__":
    main()
