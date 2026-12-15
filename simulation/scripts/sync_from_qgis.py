#!/usr/bin/env python3
"""Sync Beer Sheva Innovation District simulation worlds & population density from QGIS.

Makes `simulation/data/qgis/street_networks.gpkg` (OGC GeoPackage 1.3.1, EPSG:4326)
the single source of truth for street networks, buildings, barriers, plazas/promenades,
surrounding 3D context, and building-derived population density across all 3 scenarios:
  - `baseline`            (s1_baseline_*)
  - `open_boulevard`      (s2_open_boulevard_*)
  - `connected_mixed_use` (s3_connected_mixed_use_*)

Generates:
  - `world_baseline.json`
  - `world_open_boulevard.json`
  - `world_connected_mixed_use.json`
  - `context_surroundings.json`
  - `population_from_qgis.json`

Uses Python stdlib + NumPy only (zero GDAL/Fiona/Shapely dependencies — runs
identically in `.venv`, system Python, and TARS).
Preserves exact SCHEMA.md v2.0 compatibility for `simulate.py`, `validate.py`,
`routing.py`, and `frontend/scripts/export_app_data.py`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import struct
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import numpy as np

SIM_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = SIM_DIR / "data"
DEFAULT_GPKG = DATA_DIR / "qgis" / "street_networks.gpkg"

# Canonical local metric projection matching world_*.json (Beer Sheva local equirectangular WGS84)
BBOX_CORE = [31.2555, 34.7935, 31.2715, 34.8190]
BBOX_CONTEXT = [31.2460, 34.7810, 31.2810, 34.8310]
LAT0 = 31.2555
LON0 = 34.7935
METERS_PER_DEG_LAT = 110874.0
METERS_PER_DEG_LON = 95155.18
WIDTH_M = 2426.5
HEIGHT_M = 1774.0
OSM_WAY_INNOVATION_DISTRICT = 789808035

SCENARIO_CONFIGS: dict[str, dict[str, Any]] = {
    "baseline": {
        "prefix": "s1_baseline",
        "infill_table": None,
        "plaza_table": None,
        "poi_table": None,
        "landmark_table": None,
        "intervention_table": None,
        "label": "Today — Fragmented Campuses",
        "subtitle": (
            "Fenced BGU & Soroka perimeters, multi-lane Ben-Gurion Blvd divide, "
            "single railway crossing (Mexico & Double Helix Bridge)"
        ),
    },
    "open_boulevard": {
        "prefix": "s2_open_boulevard",
        "infill_table": "s2_open_boulevard_infill_buildings",
        "plaza_table": "s2_open_boulevard_plazas_promenades",
        "poi_table": "s2_open_boulevard_pois",
        "landmark_table": "s2_open_boulevard_landmarks",
        "intervention_table": "s2_open_boulevard_interventions",
        "label": "Open Ben-Gurion Pedestrian Promenade",
        "subtitle": (
            "Tree-shaded pedestrian promenade uniting Soroka and BGU along real David "
            "Ben-Gurion Blvd; northern railway & Gav-Yam barriers unchanged"
        ),
    },
    "connected_mixed_use": {
        "prefix": "s3_connected_mixed_use",
        "infill_table": "s3_connected_mixed_use_infill_buildings",
        "plaza_table": "s3_connected_mixed_use_plazas_promenades",
        "poi_table": "s3_connected_mixed_use_pois",
        "landmark_table": "s3_connected_mixed_use_landmarks",
        "intervention_table": "s3_connected_mixed_use_interventions",
        "label": "Borderless Mixed-Use Innovation District",
        "subtitle": (
            "All perimeter fences removed, 4 new perpendicular shaded railway crossings, "
            "and street-aligned mixed-use residential/commercial/kindergarten infill"
        ),
    },
}
ALL_SCENARIOS = ("baseline", "open_boulevard", "connected_mixed_use")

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
ZONE_CLASSIFY_ORDER = (
    "ben_gurion_blvd",
    "train_station",
    "bgu_campus",
    "soroka_hospital",
    "gavyam_tech",
    "north_innovation_open",
    "neighborhood_b",
)

ALLOWED_EDGE_KINDS = {"footway", "promenade", "bridge", "crossing", "road", "path", "connector"}
ALLOWED_CORRIDOR_TAGS = {None, "bgu_soroka_crossing", "rail_crossing", "ben_gurion_promenade", "campus_gate"}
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
ALLOWED_LAND_USES = {
    "mixed_use",
    "residential",
    "dormitory",
    "academic",
    "hospital",
    "office_tech",
    "commercial",
    "civic_kindergarten",
    "transit",
    "other",
}
ALLOWED_HEIGHT_SOURCES = {"osm_height", "osm_levels", "zone_default", "infill_plan"}
ALLOWED_BARRIER_KINDS = {"campus_fence", "hospital_fence", "tech_fence", "rail_corridor", "arterial_divider"}
ALLOWED_INTERVENTION_KINDS = {
    "pedestrian_promenade",
    "gate_removal",
    "rail_crossing",
    "mixed_use_infill",
    "shaded_plaza",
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
ARCHETYPES = (
    "bgu_student",
    "bgu_faculty",
    "gavyam_worker",
    "soroka_staff",
    "soroka_visitor",
    "district_resident",
)
EXTERNAL_PORTAL_BUCKETS = (
    "center_israel_train",
    "greater_beersheba_commuter",
    "adjacent_neighborhood_b",
)
ALLOWED_PORTAL_MODES = {"rail", "car_bus", "walk_bike"}
MODE_TO_DEFAULT_BUCKET = {
    "rail": "center_israel_train",
    "car_bus": "greater_beersheba_commuter",
    "walk_bike": "adjacent_neighborhood_b",
}
BUCKET_TO_DEFAULT_MODE = {v: k for k, v in MODE_TO_DEFAULT_BUCKET.items()}
SCENARIO_FLOW_PREFIX = {
    "baseline": "s1",
    "open_boulevard": "s2",
    "connected_mixed_use": "s3",
}

# Defaults when a user draws a brand-new street in QGIS and fills only `element_type`
ELEMENT_TYPE_DEFAULTS: dict[str, dict[str, Any]] = {
    "pedestrian_bridge": {"kind": "bridge", "highway": "footway", "width_m": 4.5, "shade": 0.82, "is_bridge": True, "is_crossing": True, "is_new": True},
    "promenade": {"kind": "promenade", "highway": "pedestrian", "width_m": 10.0, "shade": 0.85, "is_promenade": True, "is_new": True},
    "infill_connector": {"kind": "connector", "highway": "footway", "width_m": 4.0, "shade": 0.65, "is_new": True},
    "crossing": {"kind": "crossing", "highway": "footway", "width_m": 3.5, "shade": 0.45, "is_crossing": True},
    "bikelane_cycleway": {"kind": "footway", "highway": "cycleway", "width_m": 3.5, "shade": 0.45},
    "sidewalk": {"kind": "footway", "highway": "footway", "width_m": 3.0, "shade": 0.45},
    "pedestrian_street": {"kind": "footway", "highway": "pedestrian", "width_m": 5.0, "shade": 0.60},
    "footway": {"kind": "footway", "highway": "footway", "width_m": 3.0, "shade": 0.50},
    "steps": {"kind": "footway", "highway": "steps", "width_m": 2.5, "shade": 0.40},
    "path_track": {"kind": "path", "highway": "path", "width_m": 2.5, "shade": 0.35},
    "arterial_primary": {"kind": "road", "highway": "primary", "width_m": 9.0, "shade": 0.20},
    "arterial_secondary": {"kind": "road", "highway": "secondary", "width_m": 8.0, "shade": 0.22},
    "collector_tertiary": {"kind": "road", "highway": "tertiary", "width_m": 7.0, "shade": 0.25},
    "local_residential": {"kind": "road", "highway": "residential", "width_m": 6.0, "shade": 0.30},
    "living_street": {"kind": "road", "highway": "living_street", "width_m": 5.5, "shade": 0.40},
    "service_road": {"kind": "road", "highway": "service", "width_m": 4.5, "shade": 0.25},
}

# Defaults for building density / occupancy when a user draws a brand-new building in QGIS
# (pop_density_per_1000m2, resident_share, dominant_archetype, default_ground_use, default_upper_use, floor_h_m)
LAND_USE_DEFAULTS: dict[str, tuple[float, float, str, str, str, float]] = {
    "mixed_use": (36.0, 0.72, "district_resident", "retail_cafe", "residential", 3.2),
    "residential": (28.0, 0.92, "district_resident", "residential", "residential", 3.1),
    "dormitory": (40.0, 0.95, "bgu_student", "common_lounge", "dormitory", 3.1),
    "academic": (45.0, 0.0, "bgu_student", "academic_labs", "academic_offices", 3.8),
    "hospital": (55.0, 0.0, "soroka_staff", "clinical_outpatient", "hospital_wards", 4.0),
    "office_tech": (42.0, 0.0, "gavyam_worker", "lobby_cafe", "tech_offices", 4.0),
    "commercial": (48.0, 0.0, "district_resident", "retail_dining", "commercial", 4.0),
    "civic_kindergarten": (32.0, 0.0, "district_resident", "kindergarten", "kindergarten", 3.6),
    "transit": (80.0, 0.0, "gavyam_worker", "transit_concourse", "transit_concourse", 5.0),
    "other": (18.0, 0.20, "district_resident", "general", "general", 3.3),
}

CATEGORY_TO_LAND_USE: dict[str, str] = {
    "mixed_use_infill": "mixed_use",
    "mixed_use_highrise": "mixed_use",
    "office_tower": "office_tech",
    "gavyam_tech": "office_tech",
    "bgu_academic": "academic",
    "bgu_student_center": "academic",
    "soroka_hospital": "hospital",
    "residential": "residential",
    "dormitory": "dormitory",
    "commercial": "commercial",
    "kindergarten": "civic_kindergarten",
    "station": "transit",
    "other": "other",
}

LAND_USE_TO_CATEGORY: dict[str, str] = {
    "mixed_use": "mixed_use_infill",
    "residential": "residential",
    "dormitory": "dormitory",
    "academic": "bgu_academic",
    "hospital": "soroka_hospital",
    "office_tech": "gavyam_tech",
    "commercial": "commercial",
    "civic_kindergarten": "kindergarten",
    "transit": "station",
    "other": "other",
}

# Fallback portals if no reference world_baseline.json is present
PORTAL_SPECS_DEFAULT: list[dict[str, Any]] = [
    {"id": "portal_train_north", "label": "Beer-Sheva North – University Train Station", "origin_bucket": "center_israel_train", "mode": "rail", "x": 1512.6, "y": 709.1, "weight": 1.00},
    {"id": "portal_rager_south", "label": "Yitzhak Rager Blvd South (City Center / Soroka)", "origin_bucket": "greater_beersheba_commuter", "mode": "car_bus", "x": 491.0, "y": 25.0, "weight": 0.28},
    {"id": "portal_rager_north", "label": "Yitzhak Rager Blvd North (Route 40 / Lehavim)", "origin_bucket": "greater_beersheba_commuter", "mode": "car_bus", "x": 429.0, "y": 1730.0, "weight": 0.18},
    {"id": "portal_bengurion_east", "label": "David Ben-Gurion Blvd SE (Shchuna G / Omer / Rte 60)", "origin_bucket": "greater_beersheba_commuter", "mode": "car_bus", "x": 1810.0, "y": 120.0, "weight": 0.18},
    {"id": "portal_carmel_north", "label": "Sderot Ben Tsiyon Carmel North (Ramot)", "origin_bucket": "greater_beersheba_commuter", "mode": "car_bus", "x": 1652.0, "y": 1736.0, "weight": 0.14},
    {"id": "portal_carmel_east", "label": "Sderot Ben Tsiyon Carmel East (Gav-Yam / Omer)", "origin_bucket": "greater_beersheba_commuter", "mode": "car_bus", "x": 2201.0, "y": 950.0, "weight": 0.12},
    {"id": "portal_masada_west", "label": "Masada Blvd West (West Beer Sheva)", "origin_bucket": "greater_beersheba_commuter", "mode": "car_bus", "x": 125.0, "y": 320.0, "weight": 0.10},
    {"id": "portal_ringelblum_north", "label": "Ringelblum St Student Quarter (Shchuna D)", "origin_bucket": "adjacent_neighborhood_b", "mode": "walk_bike", "x": 550.0, "y": 1250.0, "weight": 0.45},
    {"id": "portal_shchuna_d_west", "label": "Shchuna D / Yaakov Avinu – Rager Crossing", "origin_bucket": "adjacent_neighborhood_b", "mode": "walk_bike", "x": 350.0, "y": 725.0, "weight": 0.30},
    {"id": "portal_shchuna_b_south", "label": "Shchuna B / Masada – Yitzchak Lamdan", "origin_bucket": "adjacent_neighborhood_b", "mode": "walk_bike", "x": 345.0, "y": 325.0, "weight": 0.25},
]


# ---------------------------------------------------------------------------
# Coordinate, Geometry & GeoPackage Helpers
# ---------------------------------------------------------------------------

def r1(v: float) -> float:
    return round(float(v), 1)


def r2(v: float) -> float:
    return round(float(v), 2)


def dist2d(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def polyline_length(pts: Sequence[Sequence[float]]) -> float:
    total = 0.0
    for i in range(len(pts) - 1):
        total += math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
    return total


def lonlat_to_xy(lon: float, lat: float) -> tuple[float, float]:
    return (
        (float(lon) - LON0) * METERS_PER_DEG_LON,
        (float(lat) - LAT0) * METERS_PER_DEG_LAT,
    )


def xy_to_lonlat(x: float, y: float) -> list[float]:
    return [
        round(LON0 + float(x) / METERS_PER_DEG_LON, 6),
        round(LAT0 + float(y) / METERS_PER_DEG_LAT, 6),
    ]


def _read_coords(buf: bytes, offset: int, endian: str, n_pts: int, dims: int) -> tuple[list[tuple[float, float]], int]:
    stride = 8 * dims
    fmt = f"{endian}{dims}d"
    pts: list[tuple[float, float]] = []
    for _ in range(n_pts):
        vals = struct.unpack_from(fmt, buf, offset)
        pts.append((float(vals[0]), float(vals[1])))
        offset += stride
    return pts, offset


def _parse_wkb(buf: bytes, offset: int = 0) -> tuple[dict[str, Any] | None, int]:
    """Pure-Python OGC WKB / EWKB parser supporting 2D/Z/M Point, LineString, Polygon & Multi/Collections."""
    if offset + 5 > len(buf):
        return None, len(buf)
    bo = buf[offset]
    offset += 1
    endian = "<" if bo == 1 else ">"
    (raw_type,) = struct.unpack_from(f"{endian}I", buf, offset)
    offset += 4

    has_srid = bool(raw_type & 0x20000000)
    has_z = bool(raw_type & 0x80000000)
    has_m = bool(raw_type & 0x40000000)
    base_type = raw_type & 0x0FFFFFFF
    if base_type >= 3000:
        has_z = True
        has_m = True
        gtype = base_type - 3000
    elif base_type >= 2000:
        has_m = True
        gtype = base_type - 2000
    elif base_type >= 1000:
        has_z = True
        gtype = base_type - 1000
    else:
        gtype = base_type

    if has_srid:
        offset += 4
    dims = 2 + (1 if has_z else 0) + (1 if has_m else 0)

    if gtype == 1:  # Point
        pts, offset = _read_coords(buf, offset, endian, 1, dims)
        x, y = pts[0]
        if not (math.isfinite(x) and math.isfinite(y)):
            return None, offset
        return {"type": "Point", "coords": (x, y)}, offset

    if gtype == 2:  # LineString
        (n_pts,) = struct.unpack_from(f"{endian}I", buf, offset)
        offset += 4
        pts, offset = _read_coords(buf, offset, endian, n_pts, dims)
        return ({"type": "LineString", "coords": pts} if pts else None), offset

    if gtype == 3:  # Polygon
        (n_rings,) = struct.unpack_from(f"{endian}I", buf, offset)
        offset += 4
        rings: list[list[tuple[float, float]]] = []
        for _ in range(n_rings):
            (n_pts,) = struct.unpack_from(f"{endian}I", buf, offset)
            offset += 4
            pts, offset = _read_coords(buf, offset, endian, n_pts, dims)
            if pts:
                rings.append(pts)
        return ({"type": "Polygon", "rings": rings} if rings else None), offset

    if gtype in (4, 5, 6, 7):  # MultiPoint, MultiLineString, MultiPolygon, GeometryCollection
        type_names = {4: "MultiPoint", 5: "MultiLineString", 6: "MultiPolygon", 7: "GeometryCollection"}
        (n_geoms,) = struct.unpack_from(f"{endian}I", buf, offset)
        offset += 4
        geoms: list[dict[str, Any]] = []
        for _ in range(n_geoms):
            sub, offset = _parse_wkb(buf, offset)
            if sub is not None:
                geoms.append(sub)
        return ({"type": type_names[gtype], "geoms": geoms} if geoms else None), offset

    return None, len(buf)


def decode_gpkg_geom(blob: bytes | None) -> dict[str, Any] | None:
    """Decode OGC GeoPackageBinary (or raw WKB) into a lightweight geometry dict (pure stdlib)."""
    if not blob:
        return None
    if isinstance(blob, memoryview):
        blob = blob.tobytes()
    if len(blob) < 8:
        return None
    if blob[:2] == b"GP":
        flags = blob[3]
        if flags & 0x10:  # empty geometry bit
            return None
        env_indicator = (flags >> 1) & 0x07
        env_sizes = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}
        if env_indicator not in env_sizes:
            raise ValueError(f"Unsupported GPKG envelope indicator: {env_indicator}")
        offset = 8 + env_sizes[env_indicator]
        wkb_bytes = blob[offset:]
    else:
        wkb_bytes = blob
    if not wkb_bytes:
        return None
    geom, _ = _parse_wkb(wkb_bytes, 0)
    return geom


def poly_area_centroid(pts: Sequence[tuple[float, float] | list[float]]) -> tuple[float, tuple[float, float]]:
    if len(pts) < 3:
        if not pts:
            return 0.0, (0.0, 0.0)
        return 0.0, (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    area2 = 0.0
    cx = 0.0
    cy = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = float(pts[i][0]), float(pts[i][1])
        x1, y1 = float(pts[(i + 1) % n][0]), float(pts[(i + 1) % n][1])
        cross = x0 * y1 - x1 * y0
        area2 += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    area = abs(area2) * 0.5
    if abs(area2) < 1e-6:
        return area, (sum(float(p[0]) for p in pts) / n, sum(float(p[1]) for p in pts) / n)
    return area, (cx / (3.0 * area2), cy / (3.0 * area2))


def poly_bbox(pts: Sequence[Sequence[float]]) -> list[float]:
    xs = [float(p[0]) for p in pts]
    ys = [float(p[1]) for p in pts]
    return [r1(min(xs)), r1(min(ys)), r1(max(xs)), r1(max(ys))]


def point_in_poly(x: float, y: float, poly: Sequence[Sequence[float]]) -> bool:
    inside = False
    n = len(poly)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = float(poly[i][0]), float(poly[i][1])
        xj, yj = float(poly[j][0]), float(poly[j][1])
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _orient(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_properly_intersect(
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


def segment_cuts_polygon_interior(
    p1: tuple[float, float],
    p2: tuple[float, float],
    poly: Sequence[Sequence[float]],
) -> bool:
    """Matches validate.py segment_cuts_polygon_interior."""
    pa = list(poly)
    if len(pa) >= 2 and math.hypot(pa[0][0] - pa[-1][0], pa[0][1] - pa[-1][1]) < 1e-6:
        pa = pa[:-1]
    if len(pa) < 3:
        return False
    for frac in (0.2, 0.35, 0.5, 0.65, 0.8):
        px = p1[0] + (p2[0] - p1[0]) * frac
        py = p1[1] + (p2[1] - p1[1]) * frac
        if point_in_poly(px, py, pa):
            return True
    t1 = (p1[0] + (p2[0] - p1[0]) * 0.05, p1[1] + (p2[1] - p1[1]) * 0.05)
    t2 = (p1[0] + (p2[0] - p1[0]) * 0.95, p1[1] + (p2[1] - p1[1]) * 0.95)
    crossings = 0
    n = len(pa)
    for i in range(n):
        q1 = (float(pa[i][0]), float(pa[i][1]))
        q2 = (float(pa[(i + 1) % n][0]), float(pa[(i + 1) % n][1]))
        if _segments_properly_intersect(t1, t2, q1, q2):
            crossings += 1
            if crossings >= 2:
                return True
    return False


def _collect_polygons(geom: dict[str, Any]) -> list[list[tuple[float, float]]]:
    gtype = geom.get("type")
    if gtype == "Polygon":
        rings = geom.get("rings") or []
        return [rings[0]] if rings and len(rings[0]) >= 3 else []
    if gtype in ("MultiPolygon", "GeometryCollection"):
        out: list[list[tuple[float, float]]] = []
        for sub in geom.get("geoms") or []:
            out.extend(_collect_polygons(sub))
        return out
    return []


def _collect_linestrings(geom: dict[str, Any]) -> list[list[tuple[float, float]]]:
    gtype = geom.get("type")
    if gtype == "LineString":
        coords = geom.get("coords") or []
        return [coords] if len(coords) >= 2 else []
    if gtype in ("MultiLineString", "GeometryCollection"):
        out: list[list[tuple[float, float]]] = []
        for sub in geom.get("geoms") or []:
            out.extend(_collect_linestrings(sub))
        return out
    return []


def _extract_point_lonlat(geom: dict[str, Any]) -> tuple[float, float] | None:
    gtype = geom.get("type")
    if gtype == "Point":
        return geom["coords"]
    if gtype == "MultiPoint" and geom.get("geoms"):
        return _extract_point_lonlat(geom["geoms"][0])
    if gtype == "LineString" and geom.get("coords"):
        pts = geom["coords"]
        return pts[len(pts) // 2]
    if gtype == "Polygon" and geom.get("rings"):
        _, c = poly_area_centroid(geom["rings"][0])
        return c
    if gtype in ("MultiLineString", "MultiPolygon", "GeometryCollection") and geom.get("geoms"):
        return _extract_point_lonlat(geom["geoms"][0])
    return None


def extract_polygon_ring_xy(geom: dict[str, Any], *, close_ring: bool = False) -> list[list[float]]:
    """Extract largest exterior polygon ring projected to local metric [x, y]."""
    polys = _collect_polygons(geom)
    if not polys:
        return []
    best_ring_xy: list[tuple[float, float]] = []
    best_area = -1.0
    for ext in polys:
        xy = [lonlat_to_xy(c[0], c[1]) for c in ext]
        a, _ = poly_area_centroid(xy)
        if a > best_area:
            best_area = a
            best_ring_xy = xy

    raw_xy = best_ring_xy
    if len(raw_xy) >= 2 and dist2d(raw_xy[0], raw_xy[-1]) < 0.08:
        raw_xy = raw_xy[:-1]

    cleaned: list[list[float]] = []
    for x, y in raw_xy:
        pt = [r1(x), r1(y)]
        if not cleaned or math.hypot(pt[0] - cleaned[-1][0], pt[1] - cleaned[-1][1]) > 0.12:
            cleaned.append(pt)
    if len(cleaned) >= 2 and math.hypot(cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]) < 0.12:
        cleaned.pop()
    if len(cleaned) < 3:
        return []
    if close_ring:
        cleaned.append(list(cleaned[0]))
    return cleaned


def extract_linestrings_xy(geom: dict[str, Any]) -> list[list[tuple[float, float]]]:
    """Extract one or more local-metric polylines from LineString / MultiLineString."""
    out: list[list[tuple[float, float]]] = []
    for ls in _collect_linestrings(geom):
        pts: list[tuple[float, float]] = []
        for c in ls:
            xy = lonlat_to_xy(c[0], c[1])
            if not pts or dist2d(pts[-1], xy) > 0.05:
                pts.append(xy)
        if len(pts) >= 2 and polyline_length(pts) >= 0.25:
            out.append(pts)
    return out


def table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def fetch_table_rows(conn: sqlite3.Connection, table_name: str) -> list[dict[str, Any]]:
    if not table_exists(conn, table_name):
        return []
    cur = conn.execute(f'SELECT * FROM "{table_name}"')
    cols = [desc[0] for desc in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _safe_float(val: Any, default: float | None = None) -> float | None:
    if val is None or val == "":
        return default
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int | None = None) -> int | None:
    if val is None or val == "":
        return default
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return default


def _safe_bool(val: Any, default: bool = False) -> bool:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(int(val))
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "y", "t"):
        return True
    if s in ("0", "false", "no", "n", "f"):
        return False
    return default


def _det_hash_int(key: str) -> int:
    return int.from_bytes(hashlib.md5(key.encode("utf-8")).digest()[:4], "big")


# ---------------------------------------------------------------------------
# Zone Loading & Classification
# ---------------------------------------------------------------------------

def load_zones_and_boundary(
    conn: sqlite3.Connection,
    ref_baseline: dict[str, Any] | None,
) -> tuple[dict[str, dict[str, Any]], list[list[float]]]:
    zones: dict[str, dict[str, Any]] = {}
    district_boundary: list[list[float]] = []

    for row in fetch_table_rows(conn, "district_zones"):
        geom = decode_gpkg_geom(row.get("geom"))
        if geom is None:
            continue
        zid = str(row.get("zone_id") or "").strip()
        ftype = str(row.get("feature_type") or "").strip()
        label = str(row.get("label") or zid)

        if zid == "innovation_district_boundary" or ftype == "district_boundary":
            ring_closed = extract_polygon_ring_xy(geom, close_ring=True)
            if len(ring_closed) >= 4:
                district_boundary = ring_closed
            continue

        ring = extract_polygon_ring_xy(geom, close_ring=False)
        if len(ring) < 3 or not zid:
            continue
        _, (cx, cy) = poly_area_centroid(ring)
        precinct = str(row.get("campus_precinct") or "").strip() or zid
        zones[zid] = {
            "id": zid,
            "label": label,
            "campus_precinct": precinct,
            "bbox": poly_bbox(ring),
            "polygon": ring,
            "centroid": [r1(cx), r1(cy)],
        }

    # Ensure all 7 canonical zones exist (fallback from reference world_baseline.json if needed)
    if ref_baseline and isinstance(ref_baseline.get("zones"), dict):
        for zid in CANONICAL_ZONES:
            if zid not in zones and zid in ref_baseline["zones"]:
                zones[zid] = ref_baseline["zones"][zid]

    return zones, district_boundary


def make_zone_classifier(zones: dict[str, dict[str, Any]]):
    order = [z for z in ZONE_CLASSIFY_ORDER if z in zones]
    polys = {z: zones[z]["polygon"] for z in order}
    bboxes = {z: zones[z]["bbox"] for z in order}

    def classify(x: float, y: float) -> str:
        for zid in order:
            bb = bboxes[zid]
            if bb[0] <= x <= bb[2] and bb[1] <= y <= bb[3]:
                if point_in_poly(x, y, polys[zid]):
                    return zid
        return "district_surround"

    return classify


# ---------------------------------------------------------------------------
# Building Reconstruction (Existing + Scenario Infill + Context)
# ---------------------------------------------------------------------------

def _infer_land_use_and_category(
    raw_land_use: str,
    raw_category: str,
    is_infill: bool,
    is_highrise: bool,
    is_mixed_use_raw: bool | None,
) -> tuple[str, str, bool]:
    lu = raw_land_use.strip().lower()
    cat = raw_category.strip().lower()

    # If land_use was explicitly set/edited in QGIS, trust it first!
    if lu in ALLOWED_LAND_USES:
        if cat not in ALLOWED_BUILDING_CATEGORIES or CATEGORY_TO_LAND_USE.get(cat) != lu:
            if lu == "mixed_use":
                cat = "mixed_use_highrise" if is_highrise else "mixed_use_infill"
            elif lu == "office_tech":
                cat = "office_tower" if (is_infill or is_highrise) else "gavyam_tech"
            else:
                cat = LAND_USE_TO_CATEGORY.get(lu, "other")
    elif cat in ALLOWED_BUILDING_CATEGORIES:
        lu = CATEGORY_TO_LAND_USE.get(cat, "other")
    else:
        lu = "mixed_use" if is_infill else "other"
        cat = ("mixed_use_highrise" if is_highrise else "mixed_use_infill") if is_infill else "other"

    if is_mixed_use_raw is not None:
        is_mu = is_mixed_use_raw
        # If user toggled is_mixed_use=1 on a residential/commercial infill building, reflect mixed_use!
        if is_mu and lu in ("residential", "commercial") and is_infill:
            lu = "mixed_use"
            cat = "mixed_use_highrise" if is_highrise else "mixed_use_infill"
    else:
        is_mu = lu == "mixed_use" or cat in ("mixed_use_infill", "mixed_use_highrise")

    return lu, cat, is_mu


def load_buildings_from_table(
    conn: sqlite3.Connection,
    table_name: str,
    *,
    force_infill: bool,
    classify_zone,
    is_context: bool = False,
) -> list[dict[str, Any]]:
    rows = fetch_table_rows(conn, table_name)
    out: list[dict[str, Any]] = []
    short_tbl = table_name.replace("_infill_buildings", "").replace("_buildings", "")

    for idx, row in enumerate(rows):
        geom = decode_gpkg_geom(row.get("geom"))
        if geom is None:
            continue
        fp = extract_polygon_ring_xy(geom, close_ring=False)
        if len(fp) < 3:
            continue
        area_m2, (cx, cy) = poly_area_centroid(fp)
        if area_m2 < 4.0:
            continue

        fid = _safe_int(row.get("fid"), idx + 1)
        bid = str(row.get("building_id") or "").strip()
        if not bid:
            bid = f"ctx_qgis_{fid}" if is_context else f"b_qgis_{short_tbl}_{fid}"

        osm_id = _safe_int(row.get("osm_id"), None)
        name = str(row.get("name") or "").strip()
        is_infill = True if force_infill else _safe_bool(row.get("is_infill"), False)

        raw_zone = str(row.get("zone") or "").strip()
        if is_context:
            zone = raw_zone or "context_surroundings"
        else:
            zone = raw_zone if raw_zone in ALLOWED_ZONES else classify_zone(cx, cy)

        raw_lvl = _safe_int(row.get("levels"), None)
        raw_hm = _safe_float(row.get("height_m"), None)
        raw_lu = str(row.get("land_use") or "").strip()
        raw_cat = str(row.get("category") or "").strip()
        raw_mu = None if (row.get("is_mixed_use") is None or row.get("is_mixed_use") == "") else _safe_bool(row.get("is_mixed_use"))

        # Preliminary highrise check before finalizing category
        pre_levels = raw_lvl if (raw_lvl is not None and raw_lvl >= 1) else (max(1, int(round(raw_hm / 3.3))) if raw_hm else (6 if is_infill else 3))
        pre_hm = raw_hm if (raw_hm is not None and raw_hm >= 2.5) else round(pre_levels * 3.3 + 0.8, 1)
        is_hr_col = row.get("is_highrise")
        is_highrise = (
            _safe_bool(is_hr_col, False)
            if (is_hr_col is not None and is_hr_col != "")
            else (pre_levels >= 9 or pre_hm >= 28.0)
        )
        if pre_levels >= 9 or pre_hm >= 28.0:
            is_highrise = True

        land_use, category, is_mixed_use = _infer_land_use_and_category(
            raw_lu, raw_cat, is_infill, is_highrise, raw_mu
        )
        lu_dens, lu_res_share, lu_arch, lu_gfu, lu_ufu, lu_fh = LAND_USE_DEFAULTS.get(
            land_use, LAND_USE_DEFAULTS["other"]
        )

        # Reconcile levels & height_m when user edits one in QGIS
        if raw_lvl is not None and raw_lvl >= 1:
            levels = max(1, min(45, raw_lvl))
            if raw_hm is None or raw_hm < 2.5 or raw_hm < levels * 2.3 or raw_hm > levels * 7.5 + 8.0:
                height_m = r1(max(3.5, min(145.0, levels * lu_fh + 0.8)))
            else:
                height_m = r1(max(2.5, min(150.0, raw_hm)))
        elif raw_hm is not None and raw_hm >= 2.5:
            height_m = r1(max(2.5, min(150.0, raw_hm)))
            levels = max(1, min(45, int(round(height_m / lu_fh))))
        else:
            levels = 6 if is_infill else 3
            height_m = r1(max(3.5, levels * lu_fh + 0.8))

        is_highrise = bool(is_highrise or levels >= 9 or height_m >= 28.0 or category in ("office_tower", "mixed_use_highrise"))

        raw_podium = _safe_float(row.get("podium_height_m"), None)
        if raw_podium is not None and raw_podium >= 0.0:
            podium_height_m = r1(raw_podium)
        elif is_highrise:
            podium_height_m = r1(min(11.5, max(6.5, height_m * 0.24)))
        else:
            podium_height_m = 0.0

        raw_hsrc = str(row.get("height_source") or "").strip()
        height_source = raw_hsrc if raw_hsrc in ALLOWED_HEIGHT_SOURCES else ("infill_plan" if is_infill else "zone_default")

        # Always recompute GFA from geometry area * levels so polygon/level edits propagate!
        area_r = r1(area_m2)
        gfa_m2 = r1(area_m2 * levels)

        ground_floor_use = str(row.get("ground_floor_use") or "").strip() or lu_gfu
        upper_floor_use = str(row.get("upper_floor_use") or "").strip() or lu_ufu

        pop_density = _safe_float(row.get("pop_density_per_1000m2"), None)
        if pop_density is None or pop_density < 0.0:
            pop_density = lu_dens

        raw_res = _safe_int(row.get("est_residents"), None)
        raw_jobs = _safe_int(row.get("est_jobs_visitors"), None)
        raw_daily = _safe_int(row.get("est_daily_pop"), None)

        if raw_res is None and raw_jobs is None:
            # Brand-new building added in QGIS without explicit occupancy counts -> derive from GFA & density!
            est_total = max(1, int(round(gfa_m2 * pop_density / 1000.0))) if pop_density > 0 else 0
            est_residents = int(round(est_total * lu_res_share))
            est_jobs_visitors = max(0, est_total - est_residents)
            est_daily_pop = est_residents + est_jobs_visitors
        else:
            est_residents = max(0, raw_res or 0)
            est_jobs_visitors = max(0, raw_jobs or 0)
            est_daily_pop = est_residents + est_jobs_visitors
            if est_daily_pop == 0 and raw_daily and raw_daily > 0:
                est_daily_pop = raw_daily
                est_residents = int(round(raw_daily * lu_res_share))
                est_jobs_visitors = max(0, raw_daily - est_residents)

        raw_arch = str(row.get("dominant_archetype") or "").strip()
        if raw_arch in ARCHETYPES:
            dominant_archetype = raw_arch
        else:
            dominant_archetype = lu_arch

        infill_parcel = str(row.get("infill_parcel") or "").strip()

        if is_context:
            out.append(
                {
                    "id": bid,
                    "osm_id": osm_id,
                    "category": category,
                    "land_use": land_use,
                    "footprint": fp,
                    "centroid": [r1(cx), r1(cy)],
                    "area_m2": area_r,
                    "gfa_m2": gfa_m2,
                    "height_m": height_m,
                    "levels": int(levels),
                    "height_source": height_source,
                }
            )
        else:
            rec: dict[str, Any] = {
                "id": bid,
                "osm_id": osm_id,
                "name": name,
                "category": category,
                "land_use": land_use,
                "is_mixed_use": bool(is_mixed_use),
                "ground_floor_use": ground_floor_use,
                "upper_floor_use": upper_floor_use,
                "zone": zone,
                "footprint": fp,
                "centroid": [r1(cx), r1(cy)],
                "area_m2": area_r,
                "gfa_m2": gfa_m2,
                "height_m": height_m,
                "levels": int(levels),
                "height_source": height_source,
                "is_highrise": bool(is_highrise),
                "podium_height_m": podium_height_m,
                "pop_density_per_1000m2": r2(pop_density),
                "est_residents": int(est_residents),
                "est_jobs_visitors": int(est_jobs_visitors),
                "est_daily_pop": int(est_daily_pop),
                "dominant_archetype": dominant_archetype,
                "infill_parcel": infill_parcel,
                "node_id": -1,
                "is_infill": bool(is_infill),
            }
            out.append(rec)

    return out


# ---------------------------------------------------------------------------
# Street Graph Reconstruction (Single-LCC, Dense IDs, Planarity for New Edges)
# ---------------------------------------------------------------------------

def _subdivide_polyline(pts: list[tuple[float, float]], max_seg_m: float = 70.0) -> list[list[tuple[float, float]]]:
    """Split a multi-vertex polyline into edge-sized pieces each <= max_seg_m."""
    pieces: list[list[tuple[float, float]]] = []
    for a, b in zip(pts, pts[1:]):
        d = dist2d(a, b)
        if d < 0.25:
            continue
        if d <= max_seg_m:
            pieces.append([a, b])
        else:
            n_sub = int(math.ceil(d / max_seg_m))
            for i in range(n_sub):
                t0 = i / n_sub
                t1 = (i + 1) / n_sub
                p0 = (a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0)
                p1 = (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1)
                pieces.append([p0, p1])
    return pieces


def _point_to_polyline_dist_and_along(
    px: float,
    py: float,
    pts: Sequence[tuple[float, float]],
) -> tuple[float, float]:
    """Return `(min_distance_m, distance_along_polyline_m)` from point `(px, py)` to polyline `pts`."""
    best_d = float("inf")
    best_along = 0.0
    cum = 0.0
    for a, b in zip(pts, pts[1:]):
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        l2 = dx * dx + dy * dy
        seg_len = math.sqrt(l2)
        if l2 < 1e-12:
            d = math.hypot(px - a[0], py - a[1])
            t = 0.0
        else:
            t = max(0.0, min(1.0, ((px - a[0]) * dx + (py - a[1]) * dy) / l2))
            d = math.hypot(px - (a[0] + t * dx), py - (a[1] + t * dy))
        if d < best_d:
            best_d = d
            best_along = cum + t * seg_len
        cum += seg_len
    return best_d, best_along


def _seg_intersection_point(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> tuple[float, float] | None:
    if (
        max(a[0], b[0]) < min(c[0], d[0]) - 1e-6
        or max(c[0], d[0]) < min(a[0], b[0]) - 1e-6
        or max(a[1], b[1]) < min(c[1], d[1]) - 1e-6
        or max(c[1], d[1]) < min(a[1], b[1]) - 1e-6
    ):
        return None
    r_x, r_y = b[0] - a[0], b[1] - a[1]
    s_x, s_y = d[0] - c[0], d[1] - c[1]
    denom = r_x * s_y - r_y * s_x
    if abs(denom) < 1e-9:
        return None
    qp_x, qp_y = c[0] - a[0], c[1] - a[1]
    t = (qp_x * s_y - qp_y * s_x) / denom
    u = (qp_x * r_y - qp_y * r_x) / denom
    if -1e-6 <= t <= 1.0 + 1e-6 and -1e-6 <= u <= 1.0 + 1e-6:
        t = max(0.0, min(1.0, t))
        return (a[0] + t * r_x, a[1] + t * r_y)
    return None


def _polyline_bbox(pts: Sequence[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _split_line_at_points(
    pts: list[tuple[float, float]],
    split_pts: list[tuple[float, float]],
    tol: float = 1.2,
) -> list[list[tuple[float, float]]]:
    """Split a polyline at any split_pts that lie within `tol` meters of its interior."""
    if not split_pts:
        return [pts]
    total_len = polyline_length(pts)
    if total_len < 1.0:
        return [pts]

    dists: list[float] = []
    for sp in split_pts:
        d_min, d_along = _point_to_polyline_dist_and_along(sp[0], sp[1], pts)
        if d_min <= tol and 0.6 < d_along < total_len - 0.6:
            dists.append(d_along)
    if not dists:
        return [pts]

    dists.sort()
    dedup_d: list[float] = []
    for d in dists:
        if not dedup_d or d - dedup_d[-1] > 0.6:
            dedup_d.append(d)

    # Walk along original polyline vertices and cut at exact distances
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + dist2d(a, b))

    def _interp_at(target_d: float) -> tuple[float, float]:
        for i in range(len(pts) - 1):
            if cum[i] <= target_d <= cum[i + 1]:
                seg = max(1e-9, cum[i + 1] - cum[i])
                f = (target_d - cum[i]) / seg
                return (
                    pts[i][0] + f * (pts[i + 1][0] - pts[i][0]),
                    pts[i][1] + f * (pts[i + 1][1] - pts[i][1]),
                )
        return pts[-1]

    cuts = [0.0] + dedup_d + [total_len]
    pieces: list[list[tuple[float, float]]] = []
    for c0, c1 in zip(cuts, cuts[1:]):
        if c1 - c0 < 0.35:
            continue
        sub: list[tuple[float, float]] = [_interp_at(c0)]
        for i in range(1, len(pts) - 1):
            if c0 + 0.3 < cum[i] < c1 - 0.3:
                sub.append(pts[i])
        sub.append(_interp_at(c1))
        pieces.append(sub)
    return pieces or [pts]


def _normalize_street_attrs(row: dict[str, Any], mid_xy: tuple[float, float], classify_zone) -> dict[str, Any]:
    el_type = str(row.get("element_type") or "").strip().lower()
    defaults = ELEMENT_TYPE_DEFAULTS.get(el_type, {})

    raw_kind = str(row.get("kind") or "").strip().lower()
    kind = raw_kind if raw_kind in ALLOWED_EDGE_KINDS else str(defaults.get("kind", "footway"))

    raw_hw = str(row.get("highway") or "").strip().lower()
    highway = raw_hw if raw_hw else str(defaults.get("highway", kind))

    raw_zone = str(row.get("zone") or "").strip()
    zone = raw_zone if raw_zone in ALLOWED_ZONES else classify_zone(mid_xy[0], mid_xy[1])

    raw_ctag = str(row.get("corridor_tag") or "").strip()
    corridor_tag: str | None = raw_ctag if raw_ctag in ALLOWED_CORRIDOR_TAGS else None

    is_prom = _safe_bool(row.get("is_promenade"), bool(defaults.get("is_promenade", False))) or kind == "promenade"
    is_bridge = _safe_bool(row.get("is_bridge"), bool(defaults.get("is_bridge", False))) or kind == "bridge"
    is_crossing = _safe_bool(row.get("is_crossing"), bool(defaults.get("is_crossing", False))) or kind == "crossing"
    is_gate_link = _safe_bool(row.get("is_gate_link"), False) or corridor_tag == "campus_gate"

    u_raw = _safe_int(row.get("u_node"), None)
    v_raw = _safe_int(row.get("v_node"), None)
    is_user_or_plan = (u_raw is None or u_raw < 0 or v_raw is None or v_raw < 0)

    is_new = _safe_bool(
        row.get("is_new_in_scenario"),
        bool(defaults.get("is_new", False)) or is_user_or_plan,
    )

    width_m = _safe_float(row.get("width_m"), None)
    if width_m is None or width_m <= 0.0:
        width_m = float(defaults.get("width_m", 3.0))
    width_m = max(1.0, width_m)

    shade = _safe_float(row.get("shade"), None)
    if shade is None:
        shade = float(defaults.get("shade", 0.45))
    shade = min(1.0, max(0.0, shade))

    friction_s = _safe_float(row.get("barrier_friction_s"), 0.0)
    friction_s = max(0.0, friction_s if friction_s is not None else 0.0)

    source = str(row.get("source") or "").strip() or ("qgis_user" if is_user_or_plan else "osm")

    return {
        "highway": highway,
        "kind": kind,
        "zone": zone,
        "shade": r2(shade),
        "width_m": r1(width_m),
        "barrier_friction_s": r1(friction_s),
        "is_promenade": bool(is_prom),
        "is_crossing": bool(is_crossing),
        "is_gate_link": bool(is_gate_link),
        "is_bridge": bool(is_bridge),
        "is_new_in_scenario": bool(is_new),
        "corridor_tag": corridor_tag,
        "source": source,
        "is_user_or_plan": is_user_or_plan,
        "name_en": str(row.get("name_en") or "").strip(),
    }


def rebuild_street_graph(
    conn: sqlite3.Connection,
    scenario_prefix: str,
    scenario_id: str,
    classify_zone,
    buildings: list[dict[str, Any]],
    ref_world: dict[str, Any] | None,
    has_active_fences: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], np.ndarray, list[dict[str, Any]]]:
    """Reconstruct dense-ID single-LCC graph (nodes, edges) from `<sc>_streets` + `<sc>_gates_crossings`.

    Returns: (nodes_json, edges_json, node_xy, bridge_edge_records)
    """
    street_table = f"{scenario_prefix}_streets"
    gate_table = f"{scenario_prefix}_gates_crossings"

    raw_rows = fetch_table_rows(conn, street_table)

    # Separate standard edges from multi-vertex masterplan/user-drawn polylines
    std_edges: list[tuple[list[tuple[float, float]], dict[str, Any]]] = []
    plan_edges: list[tuple[list[tuple[float, float]], dict[str, Any]]] = []

    for row in raw_rows:
        geom = decode_gpkg_geom(row.get("geom"))
        if geom is None:
            continue
        lines_xy = extract_linestrings_xy(geom)
        for pts in lines_xy:
            mid = pts[len(pts) // 2]
            attrs = _normalize_street_attrs(row, mid, classify_zone)
            if attrs["is_user_or_plan"]:
                plan_edges.append((pts, attrs))
            else:
                std_edges.append((pts, attrs))

    # Collect existing endpoints & segments so masterplan / user-drawn streets connect cleanly
    std_endpoints: list[tuple[float, float]] = []
    for pts, _ in std_edges:
        std_endpoints.append(pts[0])
        std_endpoints.append(pts[-1])

    # Pre-index building bboxes for north_campus_plan segment clearance guard
    bldg_bboxes = []
    for b in buildings:
        fp = b["footprint"]
        xs = [p[0] for p in fp]
        ys = [p[1] for p in fp]
        bldg_bboxes.append((min(xs), min(ys), max(xs), max(ys), fp))

    # Planarize & subdivide masterplan / user-drawn polylines (pure Python + NumPy)
    if plan_edges:
        plan_bboxes = [_polyline_bbox(pts) for pts, _ in plan_edges]
        plan_split_pts: list[list[tuple[float, float]]] = [[] for _ in plan_edges]
        for i in range(len(plan_edges)):
            pts_i = plan_edges[i][0]
            bi = plan_bboxes[i]
            for j in range(i + 1, len(plan_edges)):
                bj = plan_bboxes[j]
                if bi[2] < bj[0] - 1.0 or bj[2] < bi[0] - 1.0 or bi[3] < bj[1] - 1.0 or bj[3] < bi[1] - 1.0:
                    continue
                pts_j = plan_edges[j][0]
                for a, b in zip(pts_i, pts_i[1:]):
                    for c, d in zip(pts_j, pts_j[1:]):
                        ip = _seg_intersection_point(a, b, c, d)
                        if ip is not None:
                            plan_split_pts[i].append(ip)
                            plan_split_pts[j].append(ip)

        # Also split plan/user lines where existing street endpoints meet them (T-junctions!)
        # And collect user-drawn endpoints to split standard edges if a user snapped mid-segment
        user_endpoints: list[tuple[float, float]] = []
        for idx, (pts, attrs) in enumerate(plan_edges):
            minx, miny, maxx, maxy = plan_bboxes[idx]
            for ep in std_endpoints:
                if minx - 2.0 <= ep[0] <= maxx + 2.0 and miny - 2.0 <= ep[1] <= maxy + 2.0:
                    d_min, _ = _point_to_polyline_dist_and_along(ep[0], ep[1], pts)
                    if d_min <= 1.2:
                        plan_split_pts[idx].append(ep)
            if attrs["source"] != "north_campus_plan":
                user_endpoints.append(pts[0])
                user_endpoints.append(pts[-1])

        # If a brand-new user-drawn street touches the interior of an existing standard edge, split that edge too!
        if user_endpoints:
            new_std_edges: list[tuple[list[tuple[float, float]], dict[str, Any]]] = []
            for pts, attrs in std_edges:
                minx, miny, maxx, maxy = _polyline_bbox(pts)
                near_u = [
                    up for up in user_endpoints
                    if minx - 2.0 <= up[0] <= maxx + 2.0 and miny - 2.0 <= up[1] <= maxy + 2.0
                    and _point_to_polyline_dist_and_along(up[0], up[1], pts)[0] <= 1.5
                ]
                if near_u:
                    for piece in _split_line_at_points(pts, near_u, tol=1.5):
                        new_std_edges.append((piece, dict(attrs)))
                else:
                    new_std_edges.append((pts, attrs))
            std_edges = new_std_edges

        for idx, (pts, attrs) in enumerate(plan_edges):
            # First split at exact intersection/T-junction points
            split_pieces = _split_line_at_points(pts, plan_split_pts[idx], tol=1.2)
            # Then subdivide non-bridge synthetic pieces > 70m so length_m <= 80m invariant holds
            for sp in split_pieces:
                if not attrs["is_bridge"] and polyline_length(sp) > 70.0:
                    sub_pieces = _subdivide_polyline(sp, max_seg_m=68.0)
                else:
                    sub_pieces = [sp]
                for piece in sub_pieces:
                    if polyline_length(piece) < 0.35:
                        continue
                    # For exported Chyutin north_campus_plan polylines, guard against a single segment
                    # clipping an existing perimeter building corner (preserves 0 building-hit invariant).
                    if attrs["source"] == "north_campus_plan":
                        hits_bldg = False
                        for a_pt, b_pt in zip(piece, piece[1:]):
                            sbb = (min(a_pt[0], b_pt[0]), min(a_pt[1], b_pt[1]), max(a_pt[0], b_pt[0]), max(a_pt[1], b_pt[1]))
                            for bx0, by0, bx1, by1, bfp in bldg_bboxes:
                                if sbb[2] < bx0 or bx1 < sbb[0] or sbb[3] < by0 or by1 < sbb[1]:
                                    continue
                                if segment_cuts_polygon_interior(a_pt, b_pt, bfp):
                                    hits_bldg = True
                                    break
                            if hits_bldg:
                                break
                        if hits_bldg:
                            continue

                    mid = piece[len(piece) // 2]
                    piece_attrs = dict(attrs)
                    piece_attrs["zone"] = classify_zone(mid[0], mid[1])
                    std_edges.append((piece, piece_attrs))

    # Cluster endpoints: 0.18 m for existing exported edges (lossless under 7-dec WGS84 roundtrip,
    # preserves close OSM vertices >= 0.20 m apart), and up to 1.5 m for user-drawn QGIS streets!
    SNAP_TOL = 0.18
    CELL_SIZE = 1.0
    cluster_coords: list[tuple[float, float]] = []
    cluster_counts: list[int] = []
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)

    def get_or_create_cluster(pt: tuple[float, float], tol: float = SNAP_TOL) -> int:
        gx, gy = int(math.floor(pt[0] / CELL_SIZE)), int(math.floor(pt[1] / CELL_SIZE))
        best_cid = -1
        best_d = tol
        r_cells = int(math.ceil(tol / CELL_SIZE))
        for dx in range(-r_cells, r_cells + 1):
            for dy in range(-r_cells, r_cells + 1):
                for cid in grid.get((gx + dx, gy + dy), ()):
                    d = dist2d(pt, cluster_coords[cid])
                    if d < best_d:
                        best_d = d
                        best_cid = cid
        if best_cid >= 0:
            # Keep running average for sub-decimeter accuracy
            n = cluster_counts[best_cid]
            cx, cy = cluster_coords[best_cid]
            cluster_coords[best_cid] = ((cx * n + pt[0]) / (n + 1), (cy * n + pt[1]) / (n + 1))
            cluster_counts[best_cid] = n + 1
            return best_cid
        cid = len(cluster_coords)
        cluster_coords.append(pt)
        cluster_counts.append(1)
        grid[(gx, gy)].append(cid)
        return cid

    # First pass: register all standard (non-user) endpoints, then user endpoints (with slightly looser 1.5m snap!)
    raw_graph_edges: list[tuple[int, int, list[tuple[float, float]], dict[str, Any]]] = []
    std_first = [e for e in std_edges if not e[1]["is_user_or_plan"]]
    plan_second = [e for e in std_edges if e[1]["is_user_or_plan"]]

    for pts, attrs in std_first:
        cu = get_or_create_cluster(pts[0], SNAP_TOL)
        cv = get_or_create_cluster(pts[-1], SNAP_TOL)
        if cu != cv:
            raw_graph_edges.append((cu, cv, pts, attrs))

    for pts, attrs in plan_second:
        # Snap slightly offset QGIS-digitized endpoints up to 1.5m onto existing nodes
        snap_t = 1.5 if attrs["source"] != "north_campus_plan" else 0.75
        cu = get_or_create_cluster(pts[0], snap_t)
        cv = get_or_create_cluster(pts[-1], snap_t)
        if cu != cv:
            raw_graph_edges.append((cu, cv, pts, attrs))

    # Extract Largest Connected Component (LCC)
    adj: dict[int, list[int]] = defaultdict(list)
    for cu, cv, _, _ in raw_graph_edges:
        adj[cu].append(cv)
        adj[cv].append(cu)

    seen: set[int] = set()
    best_comp: set[int] = set()
    for start in adj:
        if start in seen:
            continue
        comp: set[int] = set()
        q = deque([start])
        seen.add(start)
        while q:
            cur = q.popleft()
            comp.add(cur)
            for nb in adj[cur]:
                if nb not in seen:
                    seen.add(nb)
                    q.append(nb)
        if len(comp) > len(best_comp):
            best_comp = comp

    sorted_cids = sorted(
        best_comp,
        key=lambda c: (round(cluster_coords[c][0], 1), round(cluster_coords[c][1], 1), c),
    )
    cid_to_nid = {cid: idx for idx, cid in enumerate(sorted_cids)}
    n_nodes = len(sorted_cids)
    node_xy = np.zeros((n_nodes, 2), dtype=np.float64)

    # Optional reference node osm_id lookup (exact coordinate match within 0.6m)
    ref_osm_grid: dict[tuple[int, int], list[tuple[float, float, int]]] = defaultdict(list)
    if ref_world and isinstance(ref_world.get("nodes"), list):
        for rn in ref_world["nodes"]:
            oid = rn.get("osm_id")
            if oid is not None:
                rx, ry = float(rn["x"]), float(rn["y"])
                ref_osm_grid[(int(rx // 2), int(ry // 2))].append((rx, ry, int(oid)))

    def lookup_ref_osm_id(x: float, y: float) -> int | None:
        gx, gy = int(x // 2), int(y // 2)
        best_d = 0.7
        best_id = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for rx, ry, oid in ref_osm_grid.get((gx + dx, gy + dy), ()):
                    d = math.hypot(rx - x, ry - y)
                    if d < best_d:
                        best_d = d
                        best_id = oid
        return best_id

    nodes_json: list[dict[str, Any]] = []
    for nid, cid in enumerate(sorted_cids):
        x, y = cluster_coords[cid]
        x_r, y_r = r1(x), r1(y)
        node_xy[nid, 0] = x_r
        node_xy[nid, 1] = y_r
        nodes_json.append(
            {
                "id": nid,
                "osm_id": lookup_ref_osm_id(x_r, y_r),
                "x": x_r,
                "y": y_r,
                "zone": classify_zone(x_r, y_r),
                "is_gate": False,
                "is_crossing": False,
                "gate_delay_s": 0.0,
            }
        )

    # Attach gate & crossing flags from `<sc>_gates_crossings`
    if n_nodes > 0 and table_exists(conn, gate_table):
        for grow in fetch_table_rows(conn, gate_table):
            geom = decode_gpkg_geom(grow.get("geom"))
            if geom is None:
                continue
            pt_ll = _extract_point_lonlat(geom)
            if pt_ll is None:
                continue
            gx_m, gy_m = lonlat_to_xy(pt_ll[0], pt_ll[1])
            d2 = (node_xy[:, 0] - gx_m) ** 2 + (node_xy[:, 1] - gy_m) ** 2
            nearest = int(np.argmin(d2))
            if float(d2[nearest]) <= 6.25:  # within 2.5m
                nd = nodes_json[nearest]
                g_osm = _safe_int(grow.get("osm_id"), None)
                if g_osm is not None and nd["osm_id"] is None:
                    nd["osm_id"] = g_osm
                is_g = _safe_bool(grow.get("is_gate"), False)
                is_c = _safe_bool(grow.get("is_crossing"), False)
                g_del = max(0.0, _safe_float(grow.get("gate_delay_s"), 0.0) or 0.0)
                if scenario_id == "connected_mixed_use" and not has_active_fences:
                    is_g = False
                    g_del = 0.0
                nd["is_gate"] = bool(nd["is_gate"] or is_g)
                nd["is_crossing"] = bool(nd["is_crossing"] or is_c)
                nd["gate_delay_s"] = r1(max(float(nd["gate_delay_s"]), g_del))

    # Assemble dense-ID edges_json
    edges_json: list[dict[str, Any]] = []
    bridge_edge_records: list[dict[str, Any]] = []
    for cu, cv, pts, attrs in raw_graph_edges:
        if cu not in cid_to_nid or cv not in cid_to_nid:
            continue
        uid = cid_to_nid[cu]
        vid = cid_to_nid[cv]
        if uid == vid:
            continue
        pts_out = [[r1(p[0]), r1(p[1])] for p in pts]
        pts_out[0] = [nodes_json[uid]["x"], nodes_json[uid]["y"]]
        pts_out[-1] = [nodes_json[vid]["x"], nodes_json[vid]["y"]]
        length_m = max(0.5, polyline_length(pts_out))

        edge_rec = {
            "id": len(edges_json),
            "u": uid,
            "v": vid,
            "points": pts_out,
            "length_m": r1(length_m),
            "highway": attrs["highway"],
            "kind": attrs["kind"],
            "zone": attrs["zone"],
            "shade": attrs["shade"],
            "width_m": attrs["width_m"],
            "barrier_friction_s": attrs["barrier_friction_s"],
            "is_promenade": attrs["is_promenade"],
            "is_crossing": attrs["is_crossing"],
            "is_gate_link": attrs["is_gate_link"],
            "is_bridge": attrs["is_bridge"],
            "is_new_in_scenario": attrs["is_new_in_scenario"],
            "corridor_tag": attrs["corridor_tag"],
        }
        edges_json.append(edge_rec)
        if attrs["is_bridge"] and attrs["corridor_tag"] == "rail_crossing" and attrs["is_new_in_scenario"]:
            bridge_edge_records.append(
                {
                    "points": pts_out,
                    "zone": attrs["zone"],
                    "name": attrs.get("name_en") or f"Rail Crossing Bridge {len(bridge_edge_records) + 1}",
                }
            )

    return nodes_json, edges_json, node_xy, bridge_edge_records


# ---------------------------------------------------------------------------
# Barriers, Interventions, Portals, Landmarks, and Building-Driven POIs
# ---------------------------------------------------------------------------

def load_barriers(conn: sqlite3.Connection, scenario_prefix: str) -> list[dict[str, Any]]:
    barriers: list[dict[str, Any]] = []
    tbl = f"{scenario_prefix}_barriers"
    for row in fetch_table_rows(conn, tbl):
        geom = decode_gpkg_geom(row.get("geom"))
        if geom is None:
            continue
        lines = extract_linestrings_xy(geom)
        if not lines:
            continue
        pts = [[r1(p[0]), r1(p[1])] for p in lines[0]]
        if len(pts) < 2:
            continue
        bid = str(row.get("barrier_id") or f"bar_{row.get('fid')}").strip()
        kind = str(row.get("kind") or "campus_fence").strip()
        if kind not in ALLOWED_BARRIER_KINDS:
            kind = "campus_fence"
        barriers.append(
            {
                "id": bid,
                "kind": kind,
                "label": str(row.get("label") or bid),
                "points": pts,
                "active": _safe_bool(row.get("active"), True),
            }
        )
    return barriers


def load_interventions(
    conn: sqlite3.Connection,
    scenario_id: str,
    plaza_table: str | None,
    intervention_table: str | None,
    ref_world: dict[str, Any] | None,
    classify_zone,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load all scenario interventions directly from per-scenario QGIS layers:
      - `<sc>_plazas_promenades` (polygon promenades, plazas, pocket parks, campus squares)
      - `<sc>_interventions` (linear `rail_crossing` & `gate_removal`)

    Returns: (interventions_json, qgis_plaza_records)
    """
    interventions: list[dict[str, Any]] = []
    qgis_plazas: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    if plaza_table and table_exists(conn, plaza_table):
        for idx, row in enumerate(fetch_table_rows(conn, plaza_table)):
            if not _safe_bool(row.get("active"), True):
                continue
            geom = decode_gpkg_geom(row.get("geom"))
            if geom is None:
                continue
            ring = extract_polygon_ring_xy(geom, close_ring=False)
            if len(ring) < 3:
                continue
            area_m2, (cx, cy) = poly_area_centroid(ring)
            iv_id = str(row.get("intervention_id") or f"int_qgis_plaza_{idx + 1}").strip()
            raw_kind = str(row.get("kind") or "shaded_plaza").strip().lower()
            iv_kind = "pedestrian_promenade" if raw_kind == "pedestrian_promenade" else "shaded_plaza"
            label = str(row.get("label") or iv_id)
            raw_zone = str(row.get("zone") or "").strip()
            zone = raw_zone if raw_zone in ALLOWED_ZONES else classify_zone(cx, cy)
            source = str(row.get("source") or "scenario_intervention")

            interventions.append(
                {
                    "id": iv_id,
                    "kind": iv_kind,
                    "label": label,
                    "geometry_type": "polygon",
                    "geometry": ring,
                    "zone": zone,
                }
            )
            seen_ids.add(iv_id)
            qgis_plazas.append(
                {
                    "id": iv_id,
                    "raw_kind": raw_kind,
                    "kind": iv_kind,
                    "label": label,
                    "zone": zone,
                    "centroid": [r1(cx), r1(cy)],
                    "area_m2": r1(area_m2),
                    "source": source,
                }
            )

    has_linear_tbl = bool(intervention_table and table_exists(conn, intervention_table))

    if has_linear_tbl and intervention_table:
        for idx, row in enumerate(fetch_table_rows(conn, intervention_table)):
            if not _safe_bool(row.get("active"), True):
                continue
            geom = decode_gpkg_geom(row.get("geom"))
            if geom is None:
                continue
            lines = extract_linestrings_xy(geom)
            if not lines:
                continue
            pts = [[r1(p[0]), r1(p[1])] for p in lines[0]]
            if len(pts) < 2:
                continue
            iv_id = str(row.get("intervention_id") or f"int_qgis_line_{idx + 1}").strip()
            if iv_id in seen_ids:
                continue
            raw_kind = str(row.get("kind") or "rail_crossing").strip().lower()
            iv_kind = raw_kind if raw_kind in ALLOWED_INTERVENTION_KINDS else "rail_crossing"
            mid = pts[len(pts) // 2]
            raw_zone = str(row.get("zone") or "").strip()
            zone = raw_zone if raw_zone in ALLOWED_ZONES else classify_zone(mid[0], mid[1])
            interventions.append(
                {
                    "id": iv_id,
                    "kind": iv_kind,
                    "label": str(row.get("label") or iv_id),
                    "geometry_type": "polyline",
                    "geometry": pts,
                    "zone": zone,
                }
            )
            seen_ids.add(iv_id)

    # Legacy fallback ONLY if no per-scenario intervention table exists and ref_world is supplied
    if not has_linear_tbl and ref_world and isinstance(ref_world.get("interventions"), list):
        for iv in ref_world["interventions"]:
            iv_id = str(iv.get("id") or "")
            iv_kind = str(iv.get("kind") or "")
            if iv_id in seen_ids:
                continue
            if iv_kind in ("gate_removal", "rail_crossing"):
                interventions.append(dict(iv))
                seen_ids.add(iv_id)

    return interventions, qgis_plazas


def build_portals_from_gpkg(
    conn: sqlite3.Connection,
    scenario_id: str,
    ref_baseline: dict[str, Any] | None,
    snap_node_id,
    classify_zone,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build scenario `portals[]` & `portals_summary` directly from QGIS `simulation_entry_points`.

    Falls back to reference `world_baseline.json` / `PORTAL_SPECS_DEFAULT` ONLY if
    `simulation_entry_points` does not exist in the GeoPackage.
    """
    flow_pfx = SCENARIO_FLOW_PREFIX.get(scenario_id, "s1")
    has_table = table_exists(conn, "simulation_entry_points")

    if has_table:
        rows = fetch_table_rows(conn, "simulation_entry_points")
        active_raw: list[dict[str, Any]] = []
        inactive_count = 0

        for idx, row in enumerate(rows):
            if not _safe_bool(row.get("active"), True):
                inactive_count += 1
                continue
            geom = decode_gpkg_geom(row.get("geom"))
            if geom is None:
                continue
            pt_ll = _extract_point_lonlat(geom)
            if pt_ll is None:
                continue
            px, py = lonlat_to_xy(pt_ll[0], pt_ll[1])
            fid = _safe_int(row.get("fid"), idx + 1)
            pid = str(row.get("portal_id") or "").strip() or f"portal_qgis_{fid}"
            label = str(row.get("label") or "").strip() or pid

            raw_mode = str(row.get("mode") or "").strip().lower()
            raw_bucket = str(row.get("origin_bucket") or "").strip().lower()
            if raw_bucket in EXTERNAL_PORTAL_BUCKETS:
                origin_bucket = raw_bucket
                mode = raw_mode if raw_mode in ALLOWED_PORTAL_MODES else BUCKET_TO_DEFAULT_MODE[origin_bucket]
            elif raw_mode in ALLOWED_PORTAL_MODES:
                mode = raw_mode
                origin_bucket = MODE_TO_DEFAULT_BUCKET[mode]
            else:
                mode = "car_bus"
                origin_bucket = "greater_beersheba_commuter"

            raw_in = _safe_int(row.get(f"{flow_pfx}_daily_inflow"), None)
            raw_out = _safe_int(row.get(f"{flow_pfx}_daily_outflow"), None)
            raw_tot = _safe_int(row.get(f"{flow_pfx}_daily_total"), None)

            if raw_in is None and raw_out is None:
                if raw_tot is not None and raw_tot > 0:
                    daily_inflow = raw_tot // 2
                    daily_outflow = raw_tot - daily_inflow
                else:
                    daily_inflow = 0
                    daily_outflow = 0
            else:
                daily_inflow = max(0, raw_in if raw_in is not None else (raw_out or 0))
                daily_outflow = max(0, raw_out if raw_out is not None else daily_inflow)
            daily_total = daily_inflow + daily_outflow

            peak_am = _safe_int(row.get("peak_am_inflow_hr"), 8)
            peak_pm = _safe_int(row.get("peak_pm_outflow_hr"), 18)
            raw_weight = _safe_float(row.get("weight"), None)
            notes = str(row.get("notes") or "").strip()

            active_raw.append(
                {
                    "id": pid,
                    "label": label,
                    "origin_bucket": origin_bucket,
                    "mode": mode,
                    "x": r1(px),
                    "y": r1(py),
                    "lonlat": xy_to_lonlat(px, py),
                    "node_id": snap_node_id(px, py),
                    "zone": classify_zone(px, py),
                    "daily_inflow": int(daily_inflow),
                    "daily_outflow": int(daily_outflow),
                    "daily_total": int(daily_total),
                    "peak_am_inflow_hr": int(peak_am if peak_am is not None else 8),
                    "peak_pm_outflow_hr": int(peak_pm if peak_pm is not None else 18),
                    "notes": notes,
                    "_raw_weight": raw_weight,
                }
            )

        # Normalize `weight` per origin_bucket from scenario `daily_inflow` when > 0 else `weight` column
        by_bucket_list: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for p in active_raw:
            by_bucket_list[p["origin_bucket"]].append(p)

        for bucket, plist in by_bucket_list.items():
            bucket_inflow = sum(p["daily_inflow"] for p in plist)
            eff_weights: list[float] = []
            for p in plist:
                rw = p.pop("_raw_weight", None)
                if bucket_inflow > 0:
                    if p["daily_inflow"] > 0:
                        eff_weights.append(float(p["daily_inflow"]))
                    elif rw is not None and rw > 0.0:
                        eff_weights.append(max(1.0, rw * bucket_inflow))
                    else:
                        eff_weights.append(max(1.0, bucket_inflow * 0.01))
                else:
                    eff_weights.append(rw if (rw is not None and rw > 0.0) else 1.0)
            tot_w = sum(eff_weights) or 1.0
            for p, ew in zip(plist, eff_weights):
                p["weight"] = round(max(0.0001, ew / tot_w), 4)

        portals_out = active_raw
        source_tag = "qgis_geopackage"
    else:
        source_portals = (
            ref_baseline["portals"]
            if (ref_baseline and isinstance(ref_baseline.get("portals"), list) and len(ref_baseline["portals"]) >= 3)
            else PORTAL_SPECS_DEFAULT
        )
        portals_out = []
        inactive_count = 0
        for p in source_portals:
            px, py = float(p["x"]), float(p["y"])
            portals_out.append(
                {
                    "id": str(p["id"]),
                    "label": str(p["label"]),
                    "origin_bucket": str(p["origin_bucket"]),
                    "mode": str(p["mode"]),
                    "x": r1(px),
                    "y": r1(py),
                    "lonlat": xy_to_lonlat(px, py),
                    "node_id": snap_node_id(px, py),
                    "zone": classify_zone(px, py),
                    "weight": float(p.get("weight", 1.0)),
                    "daily_inflow": int(p.get("daily_inflow", 0)),
                    "daily_outflow": int(p.get("daily_outflow", 0)),
                    "daily_total": int(p.get("daily_total", 0)),
                    "peak_am_inflow_hr": int(p.get("peak_am_inflow_hr", 8)),
                    "peak_pm_outflow_hr": int(p.get("peak_pm_outflow_hr", 18)),
                }
            )
        source_tag = "reference_fallback"

    # Build structured portal summary for world meta and population_from_qgis.json
    by_bucket_sum: dict[str, dict[str, int]] = {
        ob: {"portals": 0, "daily_inflow": 0, "daily_outflow": 0, "daily_total": 0}
        for ob in EXTERNAL_PORTAL_BUCKETS
    }
    by_mode_sum: dict[str, dict[str, int]] = {
        m: {"portals": 0, "daily_inflow": 0, "daily_outflow": 0, "daily_total": 0}
        for m in ("rail", "car_bus", "walk_bike")
    }
    tot_in = 0
    tot_out = 0
    compact_portals: list[dict[str, Any]] = []
    for p in portals_out:
        din = int(p.get("daily_inflow", 0))
        dout = int(p.get("daily_outflow", 0))
        dtot = int(p.get("daily_total", din + dout))
        tot_in += din
        tot_out += dout
        ob = p["origin_bucket"]
        if ob in by_bucket_sum:
            by_bucket_sum[ob]["portals"] += 1
            by_bucket_sum[ob]["daily_inflow"] += din
            by_bucket_sum[ob]["daily_outflow"] += dout
            by_bucket_sum[ob]["daily_total"] += dtot
        md = p["mode"]
        if md in by_mode_sum:
            by_mode_sum[md]["portals"] += 1
            by_mode_sum[md]["daily_inflow"] += din
            by_mode_sum[md]["daily_outflow"] += dout
            by_mode_sum[md]["daily_total"] += dtot
        compact_portals.append(
            {
                "id": p["id"],
                "label": p["label"],
                "mode": p["mode"],
                "origin_bucket": p["origin_bucket"],
                "zone": p["zone"],
                "x": p["x"],
                "y": p["y"],
                "weight": p["weight"],
                "daily_inflow": din,
                "daily_outflow": dout,
                "daily_total": dtot,
                "peak_am_inflow_hr": p.get("peak_am_inflow_hr", 8),
                "peak_pm_outflow_hr": p.get("peak_pm_outflow_hr", 18),
            }
        )

    portal_summary = {
        "source": source_tag,
        "active_portals": len(portals_out),
        "inactive_portals": inactive_count,
        "total_daily_inflow": int(tot_in),
        "total_daily_outflow": int(tot_out),
        "total_daily_trips": int(tot_in + tot_out),
        "by_origin_bucket": by_bucket_sum,
        "by_mode": by_mode_sum,
        "portals": compact_portals,
    }
    return portals_out, portal_summary


def build_landmarks(
    conn: sqlite3.Connection,
    scenario_id: str,
    landmark_table: str | None,
    classify_zone,
    ref_world: dict[str, Any] | None = None,
    ref_baseline: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build scenario landmarks from `existing_landmarks` + optional per-scenario `<sc>_landmarks`."""
    tables_to_read: list[str] = []
    if table_exists(conn, "existing_landmarks"):
        tables_to_read.append("existing_landmarks")
    if landmark_table and table_exists(conn, landmark_table):
        tables_to_read.append(landmark_table)

    if tables_to_read:
        out: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for tbl in tables_to_read:
            for idx, row in enumerate(fetch_table_rows(conn, tbl)):
                if not _safe_bool(row.get("active"), True):
                    continue
                geom = decode_gpkg_geom(row.get("geom"))
                if geom is None:
                    continue
                pt_ll = _extract_point_lonlat(geom)
                if pt_ll is None:
                    continue
                lx, ly = lonlat_to_xy(pt_ll[0], pt_ll[1])
                fid = _safe_int(row.get("fid"), idx + 1)
                lid = str(row.get("landmark_id") or "").strip() or f"lm_qgis_{fid}"
                if lid in seen_ids:
                    continue
                seen_ids.add(lid)
                label = str(row.get("label") or "").strip() or lid
                raw_kind = str(row.get("kind") or "plaza").strip().lower()
                kind = raw_kind if raw_kind in ALLOWED_LANDMARK_KINDS else "plaza"
                raw_zone = str(row.get("zone") or "").strip()
                zone = raw_zone if raw_zone in ALLOWED_ZONES else classify_zone(lx, ly)
                out.append(
                    {
                        "id": lid,
                        "label": label,
                        "x": r1(lx),
                        "y": r1(ly),
                        "lonlat": xy_to_lonlat(lx, ly),
                        "zone": zone,
                        "kind": kind,
                    }
                )
        return out

    # Legacy fallback ONLY if `existing_landmarks` table is missing
    src = None
    if ref_world and isinstance(ref_world.get("landmarks"), list) and ref_world["landmarks"]:
        src = ref_world["landmarks"]
    elif ref_baseline and isinstance(ref_baseline.get("landmarks"), list) and ref_baseline["landmarks"]:
        src = ref_baseline["landmarks"]
    else:
        src = [
            {"id": "lm_bgu_campus", "label": "BGU Marcus Campus", "x": 840.0, "y": 835.0, "zone": "bgu_campus", "kind": "campus"},
            {"id": "lm_soroka", "label": "Soroka Medical Center", "x": 795.0, "y": 345.0, "zone": "soroka_hospital", "kind": "hospital"},
            {"id": "lm_ben_gurion_blvd", "label": "David Ben-Gurion Blvd" if scenario_id == "baseline" else "Ben-Gurion Pedestrian Promenade", "x": 830.0, "y": 603.8, "zone": "ben_gurion_blvd", "kind": "boulevard"},
            {"id": "lm_train_station", "label": "Beer-Sheva North Station", "x": 1512.6, "y": 709.1, "zone": "train_station", "kind": "station"},
            {"id": "lm_gavyam", "label": "Gav-Yam Tech Park", "x": 1845.0, "y": 920.0, "zone": "gavyam_tech", "kind": "tech_park"},
            {"id": "lm_neighborhood_b", "label": "Neighborhood B & D", "x": 270.0, "y": 540.0, "zone": "neighborhood_b", "kind": "neighborhood"},
        ]

    out = []
    for lm in src:
        lx, ly = float(lm["x"]), float(lm["y"])
        out.append(
            {
                "id": str(lm["id"]),
                "label": str(lm["label"]),
                "x": r1(lx),
                "y": r1(ly),
                "lonlat": xy_to_lonlat(lx, ly),
                "zone": str(lm.get("zone") or "district_surround"),
                "kind": str(lm.get("kind") or "plaza"),
            }
        )
    return out


def _derive_ground_floor_poi_kinds(b: dict[str, Any]) -> list[str]:
    """Derive ground-floor retail/dining POI kinds from QGIS building land_use/ground_floor_use."""
    gfu = str(b.get("ground_floor_use") or "").strip().lower()
    cat = str(b.get("category") or "").strip().lower()
    lu = str(b.get("land_use") or "").strip().lower()
    is_mu = bool(b.get("is_mixed_use"))
    h = _det_hash_int(str(b.get("id") or ""))

    if not is_mu and lu not in ("mixed_use", "commercial"):
        if cat == "office_tower" and ("cafe" in gfu or "retail" in gfu):
            return ["cafe"] if (h % 3 == 0) else []
        return []

    # Generic mixed-use ground-floor labels -> rich deterministic retail/dining/market mix
    generic_mixed_gfu = {"", "retail_cafe", "retail", "retail_dining", "mixed_use", "commercial", "ground_retail"}
    if gfu not in generic_mixed_gfu:
        kinds: list[str] = []
        if "supermarket" in gfu or "market" in gfu or "grocery" in gfu:
            kinds.append("supermarket")
        if "restaurant" in gfu or "dining" in gfu or "bistro" in gfu:
            kinds.append("restaurant")
        if "cafe" in gfu or "coffee" in gfu:
            kinds.append("cafe")
        if "shop" in gfu or "store" in gfu or "bakery" in gfu:
            kinds.append("shop")
        if "kindergarten" in gfu or "preschool" in gfu:
            kinds.append("kindergarten")
        if kinds:
            return kinds

    if lu == "commercial":
        return [["shop", "cafe", "restaurant", "supermarket"][h % 4]]

    if cat == "office_tower" and is_mu:
        return ["cafe"] if (h % 2 == 0) else ["restaurant"]

    # Mixed-use residential/highrise: pair vibrant dining + convenience/market (covers cafe, restaurant, shop, supermarket)
    mod = h % 12
    if mod in (0, 1, 2):
        return ["cafe", "restaurant"]
    if mod in (3, 4, 5):
        return ["restaurant", "shop"]
    if mod in (6, 7):
        return ["cafe", "supermarket"]
    if mod in (8, 9):
        return ["cafe", "shop"]
    if mod == 10:
        return ["restaurant", "supermarket"]
    return ["cafe", "restaurant", "shop"]


def build_pois_for_scenario(
    *,
    conn: sqlite3.Connection,
    scenario_id: str,
    poi_table: str | None,
    buildings: list[dict[str, Any]],
    qgis_plazas: list[dict[str, Any]],
    ref_world: dict[str, Any] | None,
    ref_baseline: dict[str, Any] | None,
    snap_node_id,
    classify_zone,
) -> list[dict[str, Any]]:
    """Build complete POI list from `existing_pois` + per-scenario `<sc>_pois`, auto-synthesizing ONLY newly drawn infill buildings/plazas."""
    pois: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    explicit_plaza_pts: list[tuple[float, float]] = []
    covered_building_ids: set[str] = set()

    def _load_poi_table(tbl_name: str, default_infill: bool = False) -> None:
        for idx, row in enumerate(fetch_table_rows(conn, tbl_name)):
            bid_val = str(row.get("building_id") or "").strip()
            if bid_val:
                # Track even inactive rows so disabling a POI in QGIS doesn't re-synthesize it
                covered_building_ids.add(bid_val)
            if not _safe_bool(row.get("active"), True):
                continue
            geom = decode_gpkg_geom(row.get("geom"))
            if geom is None:
                continue
            pt_ll = _extract_point_lonlat(geom)
            if pt_ll is None:
                continue
            px, py = lonlat_to_xy(pt_ll[0], pt_ll[1])
            if not (-60.0 <= px <= WIDTH_M + 60.0 and -60.0 <= py <= HEIGHT_M + 60.0):
                continue
            fid = _safe_int(row.get("fid"), idx + 1)
            pid = str(row.get("poi_id") or "").strip() or f"poi_qgis_{tbl_name}_{fid}"
            if pid in seen_ids:
                continue
            seen_ids.add(pid)
            raw_kind = str(row.get("kind") or "shop").strip().lower()
            kind = raw_kind if raw_kind in ALLOWED_POI_KINDS else "shop"
            name = str(row.get("name") or "").strip() or kind.replace("_", " ").title()
            raw_zone = str(row.get("zone") or "").strip()
            zone = raw_zone if raw_zone in ALLOWED_ZONES else classify_zone(px, py)
            oh = _safe_float(row.get("open_hour"), 7.0)
            ch = _safe_float(row.get("close_hour"), 22.0)
            oh = max(0.0, min(24.0, oh if oh is not None else 7.0))
            ch = max(oh, min(24.0, ch if ch is not None else 22.0))
            cap = max(1, _safe_int(row.get("capacity"), 50) or 50)
            sh = min(1.0, max(0.0, _safe_float(row.get("shade"), 0.6) or 0.6))
            raw_pt = str(row.get("price_tier") or "mid").strip().lower()
            price_tier = raw_pt if raw_pt in ALLOWED_PRICE_TIERS else "mid"
            is_inf = _safe_bool(row.get("is_infill"), default_infill)

            rec: dict[str, Any] = {
                "id": pid,
                "name": name,
                "kind": kind,
                "x": r1(px),
                "y": r1(py),
                "node_id": snap_node_id(px, py),
                "zone": zone,
                "open_hour": round(oh, 2),
                "close_hour": round(ch, 2),
                "capacity": int(cap),
                "shade": r2(sh),
                "price_tier": price_tier,
                "is_infill": is_inf,
            }
            if bid_val:
                rec["building_id"] = bid_val
            pois.append(rec)
            if kind == "shaded_plaza":
                explicit_plaza_pts.append((px, py))

    # 1. Shared baseline POIs from `existing_pois` + scenario-specific POIs from `<sc>_pois`
    has_existing_pois = table_exists(conn, "existing_pois")
    if has_existing_pois:
        _load_poi_table("existing_pois", default_infill=False)
    if poi_table and table_exists(conn, poi_table):
        _load_poi_table(poi_table, default_infill=(scenario_id == "connected_mixed_use"))

    if not has_existing_pois:
        ref_base_src = ref_world if (ref_world and ref_world.get("pois")) else ref_baseline
        if ref_base_src and isinstance(ref_base_src.get("pois"), list):
            for p in ref_base_src["pois"]:
                if p.get("is_infill"):
                    continue
                px, py = float(p["x"]), float(p["y"])
                if not (-60.0 <= px <= WIDTH_M + 60.0 and -60.0 <= py <= HEIGHT_M + 60.0):
                    continue
                pid = str(p["id"])
                if pid in seen_ids:
                    continue
                seen_ids.add(pid)
                rec = dict(p)
                rec["x"] = r1(px)
                rec["y"] = r1(py)
                rec["node_id"] = snap_node_id(px, py)
                rec["zone"] = str(p.get("zone")) if p.get("zone") in ALLOWED_ZONES else classify_zone(px, py)
                rec["is_infill"] = False
                pois.append(rec)
                if rec.get("kind") == "shaded_plaza":
                    explicit_plaza_pts.append((px, py))

    # 2. Auto-synthesize POIs ONLY for newly drawn QGIS infill buildings/plazas not already in `<sc>_pois`
    infill_bldgs = [b for b in buildings if b.get("is_infill")]
    infill_seq = 1

    def add_infill_poi(
        name: str,
        kind: str,
        x: float,
        y: float,
        zone: str,
        open_hour: float,
        close_hour: float,
        capacity: int,
        shade: float,
        price_tier: str,
        building_id: str | None = None,
    ) -> None:
        nonlocal infill_seq
        if not (-60.0 <= x <= WIDTH_M + 60.0 and -60.0 <= y <= HEIGHT_M + 60.0):
            return
        pid = f"poi_infill_{infill_seq:03d}"
        while pid in seen_ids:
            infill_seq += 1
            pid = f"poi_infill_{infill_seq:03d}"
        infill_seq += 1
        seen_ids.add(pid)
        rec: dict[str, Any] = {
            "id": pid,
            "name": name,
            "kind": kind,
            "x": r1(x),
            "y": r1(y),
            "node_id": snap_node_id(x, y),
            "zone": zone if zone in ALLOWED_ZONES else classify_zone(x, y),
            "open_hour": open_hour,
            "close_hour": close_hour,
            "capacity": max(10, int(capacity)),
            "shade": r2(min(1.0, max(0.0, shade))),
            "price_tier": price_tier,
            "is_infill": True,
        }
        if building_id:
            rec["building_id"] = building_id
        pois.append(rec)

    # Add pocket park / campus square infill POIs ONLY if not already covered by an explicit shaded_plaza POI
    if infill_bldgs or scenario_id == "connected_mixed_use":
        for pl in qgis_plazas:
            raw_k = pl["raw_kind"]
            pl_id = pl["id"]
            if raw_k == "pedestrian_promenade" or pl_id.startswith("int_poi_prom_"):
                continue
            cx, cy = pl["centroid"]
            if any(math.hypot(cx - bx, cy - by) < 18.0 for bx, by in explicit_plaza_pts):
                continue
            cap = max(80, min(260, int(round(pl["area_m2"] / 18.0))))
            add_infill_poi(
                name=pl["label"] or "District Pocket Park & Shaded Plaza",
                kind="shaded_plaza",
                x=cx,
                y=cy,
                zone=pl["zone"],
                open_hour=0.0,
                close_hour=24.0,
                capacity=cap,
                shade=0.90 if raw_k == "pocket_park" else 0.86,
                price_tier="free",
            )

    # Generate primary + ground-floor POIs ONLY for newly drawn QGIS infill buildings not already in `<sc>_pois`
    for b in infill_bldgs:
        bid = str(b["id"])
        if bid in covered_building_ids:
            continue
        cx, cy = float(b["centroid"][0]), float(b["centroid"][1])
        zone = str(b.get("zone") or classify_zone(cx, cy))
        cat = str(b.get("category") or "mixed_use_infill")
        lu = str(b.get("land_use") or CATEGORY_TO_LAND_USE.get(cat, "mixed_use"))
        bname = str(b.get("name") or "").strip()
        est_res = int(b.get("est_residents") or 0)
        est_jobs = int(b.get("est_jobs_visitors") or 0)

        # Primary building anchor POI
        if lu == "academic" or cat == "bgu_academic":
            add_infill_poi(
                name=bname or f"Northern Campus Academic Wing ({bid})",
                kind="campus_building",
                x=cx,
                y=cy,
                zone=zone,
                open_hour=7.0,
                close_hour=22.0,
                capacity=max(120, min(450, est_jobs or 180)),
                shade=0.80,
                price_tier="free",
                building_id=bid,
            )
        elif lu == "dormitory" or cat == "dormitory":
            add_infill_poi(
                name=bname or f"Innovation District Dormitory ({bid})",
                kind="dormitory",
                x=cx,
                y=cy,
                zone=zone,
                open_hour=0.0,
                close_hour=24.0,
                capacity=max(80, min(400, est_res or 140)),
                shade=0.76,
                price_tier="free",
                building_id=bid,
            )
        elif lu == "office_tech" or cat in ("office_tower", "gavyam_tech"):
            add_infill_poi(
                name=bname or f"Innovation Tech Tower ({bid})",
                kind="tech_office",
                x=cx,
                y=cy,
                zone=zone,
                open_hour=7.0,
                close_hour=21.5,
                capacity=max(140, min(600, est_jobs or 240)),
                shade=0.78,
                price_tier="free",
                building_id=bid,
            )
        elif lu == "civic_kindergarten" or cat == "kindergarten":
            add_infill_poi(
                name=bname or f"District Mixed-Use Kindergarten ({bid})",
                kind="kindergarten",
                x=cx,
                y=cy,
                zone=zone,
                open_hour=7.0,
                close_hour=17.0,
                capacity=max(35, min(120, est_jobs or 55)),
                shade=0.84,
                price_tier="free",
                building_id=bid,
            )
        elif lu == "hospital" or cat == "soroka_hospital":
            add_infill_poi(
                name=bname or f"Medical Research Wing ({bid})",
                kind="hospital_entrance",
                x=cx,
                y=cy,
                zone=zone,
                open_hour=0.0,
                close_hour=24.0,
                capacity=max(100, min(400, est_jobs or 180)),
                shade=0.72,
                price_tier="free",
                building_id=bid,
            )
        elif lu in ("mixed_use", "residential") or cat in ("mixed_use_infill", "mixed_use_highrise", "residential"):
            add_infill_poi(
                name=bname or f"District Mixed-Use Residences ({bid})",
                kind="housing",
                x=cx,
                y=cy,
                zone=zone,
                open_hour=0.0,
                close_hour=24.0,
                capacity=max(60, min(500, est_res or 140)),
                shade=0.78,
                price_tier="free",
                building_id=bid,
            )

        # Ground-floor active commercial / dining / retail POIs
        gf_kinds = _derive_ground_floor_poi_kinds(b)
        for gf_k in gf_kinds:
            if gf_k == "cafe":
                add_infill_poi(
                    name=f"{bname} Cafe" if bname else f"District Promenade Cafe ({bid})",
                    kind="cafe",
                    x=cx,
                    y=cy,
                    zone=zone,
                    open_hour=7.0,
                    close_hour=23.0,
                    capacity=max(35, min(120, (est_jobs // 2) if est_jobs > 40 else 55)),
                    shade=0.84,
                    price_tier="mid",
                    building_id=bid,
                )
            elif gf_k == "restaurant":
                add_infill_poi(
                    name=f"{bname} Bistro" if bname else f"District Courtyard Restaurant ({bid})",
                    kind="restaurant",
                    x=cx,
                    y=cy,
                    zone=zone,
                    open_hour=11.0,
                    close_hour=23.5,
                    capacity=max(45, min(140, (est_jobs // 2) if est_jobs > 50 else 70)),
                    shade=0.82,
                    price_tier="mid",
                    building_id=bid,
                )
            elif gf_k == "supermarket":
                add_infill_poi(
                    name=f"{bname} Market" if bname else f"Neighborhood Fresh Market ({bid})",
                    kind="supermarket",
                    x=cx,
                    y=cy,
                    zone=zone,
                    open_hour=7.0,
                    close_hour=22.5,
                    capacity=max(70, min(180, est_jobs or 100)),
                    shade=0.76,
                    price_tier="low",
                    building_id=bid,
                )
            elif gf_k == "shop":
                add_infill_poi(
                    name=f"{bname} Retail" if bname else f"Ground-Floor District Shop ({bid})",
                    kind="shop",
                    x=cx,
                    y=cy,
                    zone=zone,
                    open_hour=8.0,
                    close_hour=22.0,
                    capacity=max(30, min(100, est_jobs or 45)),
                    shade=0.78,
                    price_tier="low",
                    building_id=bid,
                )
            elif gf_k == "kindergarten":
                add_infill_poi(
                    name=f"{bname} Kindergarten" if bname else f"Ground-Floor Kindergarten ({bid})",
                    kind="kindergarten",
                    x=cx,
                    y=cy,
                    zone=zone,
                    open_hour=7.0,
                    close_hour=17.0,
                    capacity=50,
                    shade=0.84,
                    price_tier="free",
                    building_id=bid,
                )

    return pois


# ---------------------------------------------------------------------------
# Population & Density Aggregation from QGIS Building Attributes
# ---------------------------------------------------------------------------

def summarize_scenario_population(
    buildings: list[dict[str, Any]],
    baseline_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    existing_cnt = 0
    infill_cnt = 0
    tot_fp = 0.0
    tot_gfa = 0.0
    inf_gfa = 0.0
    tot_res = 0
    tot_jobs = 0
    tot_daily = 0
    inf_res = 0
    inf_jobs = 0
    inf_daily = 0

    by_land_use: dict[str, dict[str, Any]] = {}
    by_zone: dict[str, dict[str, Any]] = {}
    by_archetype: dict[str, dict[str, Any]] = {
        a: {"buildings": 0, "gfa_m2": 0.0, "est_residents": 0, "est_jobs_visitors": 0, "est_daily_pop": 0}
        for a in ARCHETYPES
    }

    for b in buildings:
        is_inf = bool(b.get("is_infill"))
        area = float(b.get("area_m2") or 0.0)
        gfa = float(b.get("gfa_m2") or (area * float(b.get("levels") or 1)))
        res = int(b.get("est_residents") or 0)
        jobs = int(b.get("est_jobs_visitors") or 0)
        daily = int(b.get("est_daily_pop") or (res + jobs))
        lu = str(b.get("land_use") or "other")
        z = str(b.get("zone") or "district_surround")
        arch = str(b.get("dominant_archetype") or "district_resident")
        if arch not in by_archetype:
            arch = "district_resident"

        tot_fp += area
        tot_gfa += gfa
        tot_res += res
        tot_jobs += jobs
        tot_daily += daily
        if is_inf:
            infill_cnt += 1
            inf_gfa += gfa
            inf_res += res
            inf_jobs += jobs
            inf_daily += daily
        else:
            existing_cnt += 1

        lu_rec = by_land_use.setdefault(
            lu,
            {"buildings": 0, "infill_buildings": 0, "footprint_m2": 0.0, "gfa_m2": 0.0, "est_residents": 0, "est_jobs_visitors": 0, "est_daily_pop": 0},
        )
        lu_rec["buildings"] += 1
        if is_inf:
            lu_rec["infill_buildings"] += 1
        lu_rec["footprint_m2"] += area
        lu_rec["gfa_m2"] += gfa
        lu_rec["est_residents"] += res
        lu_rec["est_jobs_visitors"] += jobs
        lu_rec["est_daily_pop"] += daily

        z_rec = by_zone.setdefault(
            z,
            {"buildings": 0, "infill_buildings": 0, "gfa_m2": 0.0, "est_residents": 0, "est_jobs_visitors": 0, "est_daily_pop": 0},
        )
        z_rec["buildings"] += 1
        if is_inf:
            z_rec["infill_buildings"] += 1
        z_rec["gfa_m2"] += gfa
        z_rec["est_residents"] += res
        z_rec["est_jobs_visitors"] += jobs
        z_rec["est_daily_pop"] += daily

        a_rec = by_archetype[arch]
        a_rec["buildings"] += 1
        a_rec["gfa_m2"] += gfa
        a_rec["est_residents"] += res
        a_rec["est_jobs_visitors"] += jobs
        a_rec["est_daily_pop"] += daily

    for d in list(by_land_use.values()) + list(by_zone.values()) + list(by_archetype.values()):
        if "footprint_m2" in d:
            d["footprint_m2"] = r1(d["footprint_m2"])
        d["gfa_m2"] = r1(d["gfa_m2"])

    if baseline_summary:
        b_gfa = max(1.0, float(baseline_summary["total_gfa_m2"]))
        b_res = max(1.0, float(baseline_summary["total_est_residents"]))
        b_jobs = max(1.0, float(baseline_summary["total_est_jobs_visitors"]))
        b_daily = max(1.0, float(baseline_summary["total_est_daily_pop"]))
        ratios = {
            "gfa_ratio": round(tot_gfa / b_gfa, 4),
            "residents_ratio": round(tot_res / b_res, 4),
            "jobs_visitors_ratio": round(tot_jobs / b_jobs, 4),
            "daily_pop_ratio": round(tot_daily / b_daily, 4),
        }
    else:
        ratios = {
            "gfa_ratio": 1.0,
            "residents_ratio": 1.0,
            "jobs_visitors_ratio": 1.0,
            "daily_pop_ratio": 1.0,
        }

    return {
        "building_count": len(buildings),
        "existing_building_count": existing_cnt,
        "infill_building_count": infill_cnt,
        "total_footprint_m2": r1(tot_fp),
        "total_gfa_m2": r1(tot_gfa),
        "infill_gfa_m2": r1(inf_gfa),
        "total_est_residents": int(tot_res),
        "total_est_jobs_visitors": int(tot_jobs),
        "total_est_daily_pop": int(tot_daily),
        "infill_est_residents": int(inf_res),
        "infill_est_jobs_visitors": int(inf_jobs),
        "infill_est_daily_pop": int(inf_daily),
        "mean_density_per_1000m2_gfa": round((tot_daily * 1000.0) / max(1.0, tot_gfa), 2),
        "by_land_use": dict(sorted(by_land_use.items())),
        "by_zone": dict(sorted(by_zone.items())),
        "by_archetype": by_archetype,
        "density_ratios_vs_baseline": ratios,
    }


# ---------------------------------------------------------------------------
# Non-Spatial Simulation Parameter Tables (sim_config, sim_archetypes, sim_origin_matrix)
# ---------------------------------------------------------------------------

def load_sim_param_tables(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Read non-spatial QGIS attribute tables (`sim_config`, `sim_archetypes`, `sim_origin_matrix`, `sim_citations`)."""
    has_cfg = table_exists(conn, "sim_config")
    has_arch = table_exists(conn, "sim_archetypes")
    has_omat = table_exists(conn, "sim_origin_matrix")
    has_cit = table_exists(conn, "sim_citations")
    if not (has_cfg or has_arch or has_omat or has_cit):
        return None

    sim_config: dict[str, dict[str, Any]] = {}
    if has_cfg:
        for row in fetch_table_rows(conn, "sim_config"):
            sc = str(row.get("scenario") or "").strip()
            if sc not in SCENARIO_CONFIGS:
                continue
            ov = _safe_int(row.get("total_daily_pop_override"), None)
            sim_config[sc] = {
                "scenario": sc,
                "label": str(row.get("label") or SCENARIO_CONFIGS[sc]["label"]),
                "visual_sample_size": max(1, _safe_int(row.get("visual_sample_size"), 4000) or 4000),
                "use_qgis_building_density": _safe_bool(row.get("use_qgis_building_density"), True),
                "use_qgis_portal_inflows": _safe_bool(row.get("use_qgis_portal_inflows"), True),
                "total_daily_pop_override": ov if (ov is not None and ov > 0) else None,
            }

    sim_archetypes: dict[str, dict[str, Any]] = {}
    if has_arch:
        for row in fetch_table_rows(conn, "sim_archetypes"):
            aid = str(row.get("archetype_id") or "").strip()
            if aid not in ARCHETYPES:
                continue
            sim_archetypes[aid] = {
                "archetype_id": aid,
                "label": str(row.get("label") or aid),
                "baseline_daily_pop": max(0, _safe_int(row.get("baseline_daily_pop"), 0) or 0),
                "s3_conv_train": round(max(0.0, min(1.0, _safe_float(row.get("s3_conv_train"), 0.0) or 0.0)), 4),
                "s3_conv_car": round(max(0.0, min(1.0, _safe_float(row.get("s3_conv_car"), 0.0) or 0.0)), 4),
                "s3_conv_neighb": round(max(0.0, min(1.0, _safe_float(row.get("s3_conv_neighb"), 0.0) or 0.0)), 4),
                "density_source": str(row.get("density_source") or "fixed_institutional").strip(),
            }

    origin_buckets = (
        "center_israel_train",
        "greater_beersheba_commuter",
        "adjacent_neighborhood_b",
        "district_live_work",
    )
    sim_origin_matrix: dict[str, dict[str, Any]] = {}
    if has_omat:
        raw_by_sc: dict[str, dict[str, dict[str, int]]] = defaultdict(dict)
        for row in fetch_table_rows(conn, "sim_origin_matrix"):
            sc = str(row.get("scenario") or "").strip()
            aid = str(row.get("archetype_id") or "").strip()
            if sc not in SCENARIO_CONFIGS or aid not in ARCHETYPES:
                continue
            raw_by_sc[sc][aid] = {
                ob: max(0, _safe_int(row.get(ob), 0) or 0)
                for ob in origin_buckets
            }
        for sc, counts_map in raw_by_sc.items():
            probs_map: dict[str, dict[str, float]] = {}
            tots: dict[str, int] = {ob: 0 for ob in origin_buckets}
            for aid, crow in counts_map.items():
                rsum = max(1, sum(crow.values()))
                probs_map[aid] = {ob: round(crow[ob] / rsum, 6) for ob in origin_buckets}
                for ob in origin_buckets:
                    tots[ob] += crow[ob]
            sim_origin_matrix[sc] = {
                "counts": counts_map,
                "probabilities": probs_map,
                "totals_by_origin": tots,
            }

    sim_citations: list[dict[str, Any]] = []
    if has_cit:
        for row in fetch_table_rows(conn, "sim_citations"):
            sid_c = str(row.get("source_id") or row.get("id") or "").strip()
            title_c = str(row.get("title") or "").strip()
            url_c = str(row.get("url") or "").strip()
            if not sid_c or not title_c:
                continue
            yr = _safe_int(row.get("year"), None)
            fig = str(row.get("figure_used") or row.get("metric") or row.get("notes") or "").strip()
            sim_citations.append(
                {
                    "id": sid_c,
                    "title": title_c,
                    "organization": str(row.get("organization") or "").strip(),
                    "url": url_c,
                    **({"year": yr} if yr is not None else {}),
                    "figure_used": fig,
                }
            )

    return {
        "source": "qgis_geopackage",
        "sim_config": sim_config,
        "sim_archetypes": sim_archetypes,
        "sim_origin_matrix": sim_origin_matrix,
        "sim_citations": sim_citations,
    }


def synthesize_population_spec(
    sim_params: dict[str, Any],
    merged_pop_scenarios: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Synthesize a complete, validate.py-compliant population_spec.json from QGIS sim_* tables."""
    sim_cfg = sim_params.get("sim_config") or {}
    sim_arch = sim_params.get("sim_archetypes") or {}
    sim_omat = sim_params.get("sim_origin_matrix") or {}
    sim_cit = sim_params.get("sim_citations") or []
    if not sim_arch or not sim_omat:
        return None

    origin_buckets = [
        "center_israel_train",
        "greater_beersheba_commuter",
        "adjacent_neighborhood_b",
        "district_live_work",
    ]
    arch_counts = {a: int(sim_arch[a]["baseline_daily_pop"]) for a in ARCHETYPES if a in sim_arch}
    total_pop = sum(arch_counts.values())
    if total_pop <= 0:
        return None

    base_cfg = sim_cfg.get("baseline") or {}
    vis_size = int(base_cfg.get("visual_sample_size") or 4000)
    vis_scale = round(total_pop / max(1, vis_size), 2)
    arch_shares = {a: round(cnt / total_pop, 6) for a, cnt in arch_counts.items()}

    origin_matrix_by_scenario: dict[str, dict[str, Any]] = {}
    for sid in ALL_SCENARIOS:
        sc_o = sim_omat.get(sid)
        if not sc_o:
            continue
        tots = dict(sc_o["totals_by_origin"])
        sc_tot = max(1, sum(tots.values()))
        ext_cnt = int(tots.get("center_israel_train", 0)) + int(tots.get("greater_beersheba_commuter", 0))
        self_cnt = int(tots.get("adjacent_neighborhood_b", 0)) + int(tots.get("district_live_work", 0))
        origin_matrix_by_scenario[sid] = {
            "counts": sc_o["counts"],
            "probabilities": sc_o["probabilities"],
            "totals_by_origin": tots,
            "shares_by_origin": {ob: round(int(tots.get(ob, 0)) / sc_tot, 6) for ob in origin_buckets},
            "external_commuters": ext_cnt,
            "external_commute_share": round(ext_cnt / sc_tot, 6),
            "self_containment_count": self_cnt,
            "self_containment_share": round(self_cnt / sc_tot, 6),
        }

    s3_conv = {
        a: {
            "from_center_israel_train": float(sim_arch[a].get("s3_conv_train", 0.0)),
            "from_greater_beersheba_commuter": float(sim_arch[a].get("s3_conv_car", 0.0)),
            "from_adjacent_neighborhood_b": float(sim_arch[a].get("s3_conv_neighb", 0.0)),
        }
        for a in ARCHETYPES
        if a in sim_arch
    }

    t1 = (origin_matrix_by_scenario.get("baseline") or {}).get("totals_by_origin") or {}
    t3 = (origin_matrix_by_scenario.get("connected_mixed_use") or {}).get("totals_by_origin") or {}
    rail1, rail3 = int(t1.get("center_israel_train", 0)), int(t3.get("center_israel_train", 0))
    car1, car3 = int(t1.get("greater_beersheba_commuter", 0)), int(t3.get("greater_beersheba_commuter", 0))
    lw1, lw3 = int(t1.get("district_live_work", 0)), int(t3.get("district_live_work", 0))
    rail_saved = max(0, rail1 - rail3)
    car_saved = max(0, car1 - car3)
    ext1 = rail1 + car1
    ext_saved = rail_saved + car_saved
    s3_commute_deltas = {
        "rail_commuters_saved": rail_saved,
        "rail_commuters_delta_pct": round(-rail_saved * 100.0 / max(1, rail1), 2),
        "daily_rail_legs_saved": rail_saved * 2,
        "greater_beersheba_commuters_saved": car_saved,
        "greater_beersheba_delta_pct": round(-car_saved * 100.0 / max(1, car1), 2),
        "daily_car_bus_legs_saved": car_saved * 2,
        "total_external_commuters_saved": ext_saved,
        "total_external_delta_pct": round(-ext_saved * 100.0 / max(1, ext1), 2),
        "daily_external_commute_legs_saved": ext_saved * 2,
        "new_live_work_residents": max(0, lw3 - lw1),
        "live_work_multiplier": round(lw3 / max(1, lw1), 2),
    }

    rail_calibration = {
        "station_name": "Beer-Sheva North - University (Station Code 7300)",
        "official_annual_boardings_alightings_2019": 2308782,
        "israel_railways_2019_network_total": 69000000,
        "israel_railways_2024_network_total": 65400000,
        "weekday_equivalents_per_year": 280,
        "academic_semester_factor": 1.06,
        "implied_semester_weekday_trips": 8740,
        "modeled_s1_inbound_commuters": rail1,
        "modeled_s1_inbound_trips": rail1 * 2,
        "estimated_outbound_resident_trips": max(0, 8740 - rail1 * 2),
        "modeled_total_station_weekday_trips": max(8740, rail1 * 2),
    }

    s3_pop = merged_pop_scenarios.get("connected_mixed_use") or {}
    s3_by_lu = s3_pop.get("by_land_use") or {}
    s3_infill_capacity = {
        "modeled_infill_buildings": int(s3_pop.get("infill_building_count", 0)),
        "modeled_mixed_use_buildings": int((s3_by_lu.get("mixed_use") or {}).get("infill_buildings", 0)),
        "modeled_residential_buildings": int((s3_by_lu.get("residential") or {}).get("infill_buildings", 0)),
        "modeled_dormitory_buildings": int((s3_by_lu.get("dormitory") or {}).get("infill_buildings", 0)),
        "modeled_kindergarten_buildings": int((s3_by_lu.get("civic_kindergarten") or {}).get("infill_buildings", 0)),
        "modeled_infill_gfa_m2": round(float(s3_pop.get("infill_gfa_m2", 0.0)), 1),
        "modeled_infill_est_residents": int(s3_pop.get("infill_est_residents", 0)),
        "modeled_infill_est_jobs_visitors": int(s3_pop.get("infill_est_jobs_visitors", 0)),
    }

    spec: dict[str, Any] = {
        "schema_version": "4.0",
        "source": "qgis_geopackage",
        "district_name": "Beer Sheva Innovation District (BGU / Soroka / Gav-Yam / Shchuna B-D)",
        "district_bbox": list(BBOX_CORE),
        "district_dimensions_m": {
            "width_m": WIDTH_M,
            "height_m": HEIGHT_M,
            "area_km2": round(WIDTH_M * HEIGHT_M / 1e6, 3),
            "area_dunams": int(round(WIDTH_M * HEIGHT_M / 1000.0)),
            "official_innovation_district_dunams": 2620,
        },
        "total_daily_population": total_pop,
        "visual_sample_size": vis_size,
        "visual_scale_factor": vis_scale,
        "archetypes": list(ARCHETYPES),
        "origin_buckets": origin_buckets,
        "archetype_counts": arch_counts,
        "archetype_shares": arch_shares,
        "origin_matrix_by_scenario": origin_matrix_by_scenario,
        "s3_conversion_rates": s3_conv,
        "s3_commute_deltas": s3_commute_deltas,
        "rail_calibration": rail_calibration,
        "s3_infill_capacity": s3_infill_capacity,
        "sources": sim_cit,
    }
    return merge_population_provenance(spec)


def merge_population_provenance(spec: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """Merge data/population_provenance.json (written by write_spec_to_gpkg.py) into a synthesized spec.

    The GeoPackage stays the source of every number the generator uses; the provenance file only adds
    narrative fields with no table column (archetype_derivation, origin_derivation,
    resident_census_profile, per-source `also_used_for`) and rail-calibration figures that are not
    computed from the tables. Values computed from the GeoPackage are never overwritten, except the
    two rail station totals, which the provenance derives from the GPS study instead of 2019 ridership.
    """
    p = Path(path) if path is not None else DATA_DIR / "population_provenance.json"
    if not p.exists():
        return spec
    prov = json.loads(p.read_text(encoding="utf-8"))
    spec["provenance_file"] = p.name
    for key in ("archetype_derivation", "origin_derivation", "resident_census_profile"):
        if key in prov:
            spec[key] = prov[key]
    rc = spec.setdefault("rail_calibration", {})
    rc_prov = prov.get("rail_calibration") or {}
    if "estimated_outbound_resident_trips" in rc_prov:
        outbound = int(rc_prov["estimated_outbound_resident_trips"])
        rc["estimated_outbound_resident_trips"] = outbound
        rc["modeled_total_station_weekday_trips"] = int(rc.get("modeled_s1_inbound_trips", 0)) + outbound
    for k, v in rc_prov.items():
        rc.setdefault(k, v)
    for section in ("s3_commute_deltas", "s3_infill_capacity"):
        for k, v in (prov.get(section) or {}).items():
            spec.setdefault(section, {}).setdefault(k, v)
    extras = prov.get("source_extras") or {}
    for src in spec.get("sources") or []:
        for k, v in (extras.get(src.get("id")) or {}).items():
            src.setdefault(k, v)
    return spec


# ---------------------------------------------------------------------------
# Verification Suite (Schema, Single-LCC, Snapping, Heights & Gate 1 checks)
# ---------------------------------------------------------------------------

def verify_synced_worlds(
    worlds: dict[str, dict[str, Any]],
    expected_infill_counts: dict[str, int] | None = None,
    context_payload: dict[str, Any] | None = None,
    pop_from_qgis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify schema, dense IDs, single LCC, snapping, heights, and scenario deltas."""
    report: dict[str, Any] = {"scenarios": {}, "warnings": []}

    for sid, w in worlds.items():
        nodes = w["nodes"]
        edges = w["edges"]
        buildings = w["buildings"]
        pois = w["pois"]
        portals = w["portals"]
        barriers = w["barriers"]
        interventions = w["interventions"]
        meta = w["meta"]
        W = float(meta["width_m"])
        H = float(meta["height_m"])

        assert meta["schema_version"] == "2.0", f"{sid}: bad schema_version"
        assert meta["scenario_id"] == sid, f"{sid}: scenario_id mismatch"
        assert "projection" in meta and "bounds_lonlat" in meta["projection"]
        assert len(buildings) > 800, f"{sid}: expected >800 buildings, got {len(buildings)}"
        assert len(edges) > 500, f"{sid}: expected >500 edges, got {len(edges)}"
        assert len(portals) >= 3, f"{sid}: expected >=3 active portals, got {len(portals)}"

        # Canonical zones
        for zid in CANONICAL_ZONES:
            assert zid in w["zones"], f"{sid}: missing canonical zone {zid}"
            assert len(w["zones"][zid]["polygon"]) >= 3

        # Dense node IDs
        n_nodes = len(nodes)
        for i, n in enumerate(nodes):
            assert n["id"] == i, f"{sid}: non-dense node id at {i}"
            assert n["zone"] in ALLOWED_ZONES, f"{sid}: invalid node zone {n['zone']}"

        # Dense edge IDs + endpoint consistency + adjacency
        adj: list[list[int]] = [[] for _ in range(n_nodes)]
        for j, e in enumerate(edges):
            assert e["id"] == j, f"{sid}: non-dense edge id at {j}"
            u, v = e["u"], e["v"]
            assert 0 <= u < n_nodes and 0 <= v < n_nodes and u != v, f"{sid}: invalid endpoints ({u}, {v})"
            assert e["length_m"] > 0, f"{sid}: non-positive edge length"
            assert 0.0 <= float(e["shade"]) <= 1.0, f"{sid}: shade out of range"
            assert e["kind"] in ALLOWED_EDGE_KINDS, f"{sid}: invalid edge kind {e['kind']}"
            assert e["corridor_tag"] in ALLOWED_CORRIDOR_TAGS, f"{sid}: invalid corridor_tag {e['corridor_tag']}"
            pts = e["points"]
            assert len(pts) >= 2
            d0 = math.hypot(pts[0][0] - nodes[u]["x"], pts[0][1] - nodes[u]["y"])
            d1 = math.hypot(pts[-1][0] - nodes[v]["x"], pts[-1][1] - nodes[v]["y"])
            assert max(d0, d1) <= 1.0, f"{sid}: edge {j} endpoint mismatch ({d0:.2f}, {d1:.2f})"
            adj[u].append(v)
            adj[v].append(u)

        # Single connected component BFS
        seen = [False] * n_nodes
        q = deque([0])
        seen[0] = True
        visited = 0
        while q:
            cur = q.popleft()
            visited += 1
            for nb in adj[cur]:
                if not seen[nb]:
                    seen[nb] = True
                    q.append(nb)
        assert visited == n_nodes, f"{sid}: graph disconnected ({visited}/{n_nodes} in LCC)"

        # Buildings snapping, heights, GFA & QGIS attributes
        infill_cnt = 0
        for b in buildings:
            assert 0 <= b["node_id"] < n_nodes, f"{sid}: invalid building node_id on {b['id']}"
            assert b["category"] in ALLOWED_BUILDING_CATEGORIES, f"{sid}: invalid category {b['category']}"
            assert b["zone"] in ALLOWED_ZONES, f"{sid}: invalid building zone {b['zone']}"
            assert len(b["footprint"]) >= 3 and b["area_m2"] > 0
            assert 2.5 <= float(b["height_m"]) <= 150.0, f"{sid}: invalid height_m on {b['id']}: {b['height_m']}"
            assert isinstance(b["levels"], int) and b["levels"] >= 1
            assert b["height_source"] in ALLOWED_HEIGHT_SOURCES, f"{sid}: invalid height_source {b['height_source']}"
            if b.get("is_infill"):
                infill_cnt += 1

        if expected_infill_counts is not None and sid in expected_infill_counts:
            assert infill_cnt == expected_infill_counts[sid], (
                f"{sid}: infill building count {infill_cnt} != expected GPKG count {expected_infill_counts[sid]}"
            )

        # POIs, portals, landmarks, barriers, interventions
        infill_poi_cnt = 0
        for p in pois:
            assert 0 <= p["node_id"] < n_nodes, f"{sid}: invalid poi node_id on {p['id']}"
            assert p["capacity"] > 0 and 0.0 <= p["shade"] <= 1.0
            if p.get("is_infill"):
                infill_poi_cnt += 1

        buckets = set()
        for pt in portals:
            assert 0 <= pt["node_id"] < n_nodes
            assert -60.0 <= pt["x"] <= W + 60.0 and -60.0 <= pt["y"] <= H + 60.0
            assert pt["origin_bucket"] in EXTERNAL_PORTAL_BUCKETS
            assert pt["mode"] in ALLOWED_PORTAL_MODES
            assert float(pt["weight"]) > 0.0
            buckets.add(pt["origin_bucket"])
        assert buckets == set(EXTERNAL_PORTAL_BUCKETS), f"{sid}: missing external portal buckets: {buckets}"
        if isinstance(meta.get("qgis_portal_summary"), dict):
            assert meta["qgis_portal_summary"]["active_portals"] == len(portals)

        for lm in w["landmarks"]:
            assert -5.0 <= lm["x"] <= W + 5.0 and -5.0 <= lm["y"] <= H + 5.0
            assert isinstance(lm.get("lonlat"), list) and len(lm["lonlat"]) == 2

        for bar in barriers:
            assert bar["kind"] in ALLOWED_BARRIER_KINDS and len(bar["points"]) >= 2

        for iv in interventions:
            assert iv["kind"] in ALLOWED_INTERVENTION_KINDS and len(iv.get("geometry", [])) >= 2

        # Meta stats exact consistency
        st = meta["stats"]
        assert st["nodes"] == n_nodes
        assert st["edges"] == len(edges)
        assert st["buildings"] == len(buildings)
        assert st["pois"] == len(pois)
        assert st["portals"] == len(portals)
        assert st["barriers_active"] == sum(1 for b in barriers if b["active"])
        assert st["interventions"] == len(interventions)
        assert st["infill_buildings"] == infill_cnt
        assert st["infill_pois"] == infill_poi_cnt

        report["scenarios"][sid] = dict(st)

    # Cross-scenario sanity checks when all 3 scenarios are present
    if set(ALL_SCENARIOS).issubset(worlds.keys()):
        s1 = worlds["baseline"]["meta"]["stats"]
        s2 = worlds["open_boulevard"]["meta"]["stats"]
        s3 = worlds["connected_mixed_use"]["meta"]["stats"]
        assert s1["bgu_soroka_crossings"] >= 1
        assert s2["bgu_soroka_crossings"] > s1["bgu_soroka_crossings"]
        assert s3["bgu_soroka_crossings"] >= 8
        assert s3["rail_crossings"] > s1["rail_crossings"]
        assert s3["infill_buildings"] >= 10
        assert s3["infill_pois"] >= 10

    if context_payload is not None:
        assert len(context_payload.get("context_buildings", [])) > 0, "context_surroundings has 0 buildings"
        bnd = context_payload.get("innovation_district_boundary", [])
        assert len(bnd) >= 4 and bnd[0] == bnd[-1], "innovation_district_boundary invalid or not closed"

    if pop_from_qgis is not None:
        for sid in worlds:
            assert sid in pop_from_qgis.get("scenarios", {}), f"Missing {sid} in population_from_qgis.json"
            assert pop_from_qgis["scenarios"][sid]["building_count"] == len(worlds[sid]["buildings"])

    return report


# ---------------------------------------------------------------------------
# Main Sync Orchestrator
# ---------------------------------------------------------------------------

def sync_from_qgis(
    *,
    gpkg_path: Path = DEFAULT_GPKG,
    out_dir: Path = DATA_DIR,
    ref_dir: Path | None = None,
    scenarios: Sequence[str] = ALL_SCENARIOS,
    skip_context: bool = False,
    verify: bool = False,
    verbose: bool = True,
) -> dict[str, Any]:
    """Read `street_networks.gpkg` (standalone, zero OSM/JSON dependency) and write synced worlds, context & population summary."""
    gpkg_path = Path(gpkg_path)
    out_dir = Path(out_dir)
    if not gpkg_path.exists():
        raise FileNotFoundError(f"QGIS GeoPackage not found: {gpkg_path}")

    out_dir.mkdir(parents=True, exist_ok=True)
    sync_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Optional legacy reference worlds ONLY when caller explicitly passes --ref-dir
    ref_worlds: dict[str, dict[str, Any] | None] = {sid: None for sid in ALL_SCENARIOS}
    if ref_dir is not None:
        rdir = Path(ref_dir)
        for sid in ALL_SCENARIOS:
            rp = rdir / f"world_{sid}.json"
            if rp.exists():
                ref_worlds[sid] = json.loads(rp.read_text(encoding="utf-8"))
    ref_baseline = ref_worlds.get("baseline")

    conn = sqlite3.connect(str(gpkg_path))
    try:
        zones, district_boundary = load_zones_and_boundary(conn, ref_baseline)
        classify_zone = make_zone_classifier(zones)
        sim_params = load_sim_param_tables(conn)

        # Load shared existing district buildings once from `existing_buildings`
        if not table_exists(conn, "existing_buildings"):
            raise RuntimeError(f"Required table 'existing_buildings' not found in {gpkg_path}")
        existing_buildings = load_buildings_from_table(
            conn,
            "existing_buildings",
            force_infill=False,
            classify_zone=classify_zone,
            is_context=False,
        )

        # Always compute baseline summary first so density ratios vs baseline are exact
        if scenarios is None:
            scenario_list = list(ALL_SCENARIOS)
        else:
            scenario_list = [s for s in ALL_SCENARIOS if s in set(scenarios)]
        if not scenario_list:
            raise ValueError(f"No valid scenarios requested: {scenarios}")

        baseline_pop_summary = summarize_scenario_population(existing_buildings)
        worlds_out: dict[str, dict[str, Any]] = {}
        pop_scenarios: dict[str, dict[str, Any]] = {}
        expected_infill_counts: dict[str, int] = {}

        for sid in scenario_list:
            cfg = SCENARIO_CONFIGS[sid]
            prefix = cfg["prefix"]
            infill_table = cfg["infill_table"]
            plaza_table = cfg["plaza_table"]

            infill_buildings: list[dict[str, Any]] = []
            if infill_table and table_exists(conn, infill_table):
                infill_buildings = load_buildings_from_table(
                    conn,
                    infill_table,
                    force_infill=True,
                    classify_zone=classify_zone,
                    is_context=False,
                )
            expected_infill_counts[sid] = len(infill_buildings)

            # Clone existing_buildings dicts so each scenario snaps its own node_id cleanly
            all_buildings = [dict(b) for b in existing_buildings] + infill_buildings

            # Barriers
            barriers = load_barriers(conn, prefix)
            has_active_fences = any(
                b["active"] and b["kind"] in ("campus_fence", "hospital_fence", "tech_fence")
                for b in barriers
            )

            # Street graph (single LCC, dense IDs)
            nodes_json, edges_json, node_xy, _bridge_recs = rebuild_street_graph(
                conn=conn,
                scenario_prefix=prefix,
                scenario_id=sid,
                classify_zone=classify_zone,
                buildings=all_buildings,
                ref_world=ref_worlds.get(sid),
                has_active_fences=has_active_fences,
            )

            def snap_node_id(x: float, y: float, _nxy: np.ndarray = node_xy) -> int:
                d2 = (_nxy[:, 0] - x) ** 2 + (_nxy[:, 1] - y) ** 2
                return int(np.argmin(d2))

            # Snap every building to the rebuilt LCC
            for b in all_buildings:
                b["node_id"] = snap_node_id(float(b["centroid"][0]), float(b["centroid"][1]))

            # Interventions directly from per-scenario QGIS plazas & linear interventions
            interventions, qgis_plazas = load_interventions(
                conn=conn,
                scenario_id=sid,
                plaza_table=plaza_table,
                intervention_table=cfg.get("intervention_table"),
                ref_world=ref_worlds.get(sid),
                classify_zone=classify_zone,
            )

            # Portals (simulation_entry_points), Landmarks (existing + <sc>_landmarks), and POIs (existing + <sc>_pois)
            portals, portal_summary = build_portals_from_gpkg(
                conn=conn,
                scenario_id=sid,
                ref_baseline=ref_baseline,
                snap_node_id=snap_node_id,
                classify_zone=classify_zone,
            )
            landmarks = build_landmarks(
                conn=conn,
                scenario_id=sid,
                landmark_table=cfg.get("landmark_table"),
                classify_zone=classify_zone,
                ref_world=ref_worlds.get(sid),
                ref_baseline=ref_baseline,
            )
            pois = build_pois_for_scenario(
                conn=conn,
                scenario_id=sid,
                poi_table=cfg.get("poi_table"),
                buildings=all_buildings,
                qgis_plazas=qgis_plazas,
                ref_world=ref_worlds.get(sid),
                ref_baseline=ref_baseline,
                snap_node_id=snap_node_id,
                classify_zone=classify_zone,
            )

            # Scenario population & density summary derived directly from QGIS buildings & portals
            pop_sum = summarize_scenario_population(
                all_buildings,
                baseline_summary=None if sid == "baseline" else baseline_pop_summary,
            )
            pop_sum["portals_summary"] = portal_summary
            pop_scenarios[sid] = pop_sum

            bgu_soroka_crossings = sum(1 for e in edges_json if e["corridor_tag"] == "bgu_soroka_crossing")
            rail_crossings = sum(1 for e in edges_json if e["corridor_tag"] == "rail_crossing")
            barriers_active = sum(1 for b in barriers if b["active"])
            infill_poi_count = sum(1 for p in pois if p.get("is_infill"))

            s_lat, w_lon, n_lat, e_lon = BBOX_CORE
            meta = {
                "schema_version": "2.0",
                "scenario_id": sid,
                "label": cfg["label"],
                "subtitle": cfg["subtitle"],
                "source": "qgis_geopackage",
                "source_gpkg": str(gpkg_path),
                "qgis_sync_utc": sync_ts,
                "bbox": list(BBOX_CORE),
                "lat0": LAT0,
                "lon0": LON0,
                "width_m": WIDTH_M,
                "height_m": HEIGHT_M,
                "meters_per_deg_lat": METERS_PER_DEG_LAT,
                "meters_per_deg_lon": METERS_PER_DEG_LON,
                "projection": {
                    "crs": "local_equirectangular_wgs84",
                    "lat0": LAT0,
                    "lon0": LON0,
                    "meters_per_deg_lat": METERS_PER_DEG_LAT,
                    "meters_per_deg_lon": METERS_PER_DEG_LON,
                    "center_lonlat": [round((w_lon + e_lon) * 0.5, 6), round((s_lat + n_lat) * 0.5, 6)],
                    "bounds_lonlat": [[w_lon, s_lat], [e_lon, n_lat]],
                },
                "stats": {
                    "nodes": len(nodes_json),
                    "edges": len(edges_json),
                    "buildings": len(all_buildings),
                    "pois": len(pois),
                    "portals": len(portals),
                    "barriers_active": barriers_active,
                    "interventions": len(interventions),
                    "bgu_soroka_crossings": bgu_soroka_crossings,
                    "rail_crossings": rail_crossings,
                    "infill_buildings": len(infill_buildings),
                    "infill_pois": infill_poi_count,
                },
                # Official district boundary (district_zones.innovation_district_boundary), used by
                # population.py / simulate.py for in-district metrics and daycare scope.
                **({"innovation_district_boundary": district_boundary} if district_boundary else {}),
                "qgis_population_summary": pop_sum,
                "qgis_portal_summary": portal_summary,
                **({"qgis_sim_params": sim_params} if sim_params is not None else {}),
            }

            world_payload = {
                "meta": meta,
                "zones": zones,
                "landmarks": landmarks,
                "portals": portals,
                "buildings": all_buildings,
                "barriers": barriers,
                "interventions": interventions,
                "nodes": nodes_json,
                "edges": edges_json,
                "pois": pois,
            }
            worlds_out[sid] = world_payload

            out_path = out_dir / f"world_{sid}.json"
            out_path.write_text(json.dumps(world_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            if verbose:
                size_mb = out_path.stat().st_size / (1024 * 1024)
                st = meta["stats"]
                print(
                    f"[sync_from_qgis] {sid:20s} -> {out_path.name} ({size_mb:.2f} MB) "
                    f"nodes={st['nodes']} edges={st['edges']} bldgs={st['buildings']} "
                    f"(infill={st['infill_buildings']}) pois={st['pois']} (infill={st['infill_pois']}) "
                    f"portals={st['portals']} (inflow={portal_summary['total_daily_inflow']:,}) "
                    f"qgis_res={pop_sum['total_est_residents']:,} qgis_jobs={pop_sum['total_est_jobs_visitors']:,} "
                    f"qgis_daily={pop_sum['total_est_daily_pop']:,}",
                    flush=True,
                )

        # Build context_surroundings.json from `context_buildings` + `district_zones` boundary
        context_payload: dict[str, Any] | None = None
        context_summary: dict[str, Any] = {}
        if not skip_context and table_exists(conn, "context_buildings"):
            ctx_bldgs = load_buildings_from_table(
                conn,
                "context_buildings",
                force_infill=False,
                classify_zone=classify_zone,
                is_context=True,
            )
            if not district_boundary and ref_dir is not None:
                ref_ctx = Path(ref_dir) / "context_surroundings.json"
                if ref_ctx.exists():
                    district_boundary = json.loads(ref_ctx.read_text(encoding="utf-8")).get(
                        "innovation_district_boundary", []
                    )

            ctx_fp_total = r1(sum(float(b["area_m2"]) for b in ctx_bldgs))
            ctx_gfa_total = r1(sum(float(b["gfa_m2"]) for b in ctx_bldgs))
            context_summary = {
                "building_count": len(ctx_bldgs),
                "total_footprint_m2": ctx_fp_total,
                "total_gfa_m2": ctx_gfa_total,
            }
            context_payload = {
                "schema_version": "6.0",
                "meta": {
                    "source": "qgis_geopackage",
                    "source_gpkg": str(gpkg_path),
                    "qgis_sync_utc": sync_ts,
                    "bbox_core": list(BBOX_CORE),
                    "bbox_context": list(BBOX_CONTEXT),
                    "lat0": LAT0,
                    "lon0": LON0,
                    "meters_per_deg_lat": METERS_PER_DEG_LAT,
                    "meters_per_deg_lon": METERS_PER_DEG_LON,
                    "width_m": WIDTH_M,
                    "height_m": HEIGHT_M,
                    "context_building_count": len(ctx_bldgs),
                    "innovation_district_osm_way_id": OSM_WAY_INNOVATION_DISTRICT,
                    "innovation_district_vertices": len(district_boundary),
                },
                "innovation_district_boundary": district_boundary,
                "context_buildings": ctx_bldgs,
            }
            ctx_path = out_dir / "context_surroundings.json"
            ctx_path.write_text(json.dumps(context_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            if verbose:
                size_mb = ctx_path.stat().st_size / (1024 * 1024)
                print(
                    f"[sync_from_qgis] context_surroundings -> {ctx_path.name} ({size_mb:.2f} MB) "
                    f"context_buildings={len(ctx_bldgs)}, boundary_pts={len(district_boundary)}",
                    flush=True,
                )

        # Write population_from_qgis.json
        # If syncing only a subset of scenarios, preserve any existing entries in population_from_qgis.json
        pop_out_path = out_dir / "population_from_qgis.json"
        existing_pop_scenarios: dict[str, Any] = {}
        if pop_out_path.exists() and len(scenario_list) < len(ALL_SCENARIOS):
            try:
                existing_pop_scenarios = json.loads(pop_out_path.read_text(encoding="utf-8")).get("scenarios", {})
            except Exception:
                existing_pop_scenarios = {}
        merged_pop_scenarios = dict(existing_pop_scenarios)
        if "baseline" not in merged_pop_scenarios:
            merged_pop_scenarios["baseline"] = baseline_pop_summary
        merged_pop_scenarios.update(pop_scenarios)

        portals_by_scenario = {
            sid_k: sc_v["portals_summary"]
            for sid_k, sc_v in merged_pop_scenarios.items()
            if isinstance(sc_v, dict) and isinstance(sc_v.get("portals_summary"), dict)
        }
        pop_from_qgis = {
            "schema_version": "1.2",
            "source": "qgis_geopackage",
            "source_gpkg": str(gpkg_path),
            "generated_at_utc": sync_ts,
            "scenarios": merged_pop_scenarios,
            "portals_summary": portals_by_scenario,
            **(
                {
                    "sim_params": sim_params,
                    "sim_config": sim_params["sim_config"],
                    "sim_archetypes": sim_params["sim_archetypes"],
                    "sim_origin_matrix": sim_params["sim_origin_matrix"],
                    "sim_citations": sim_params.get("sim_citations", []),
                }
                if sim_params is not None
                else {}
            ),
            "context_summary": context_summary,
        }
        pop_out_path.write_text(json.dumps(pop_from_qgis, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if verbose:
            print(
                f"[sync_from_qgis] population_from_qgis -> {pop_out_path.name} "
                f"(scenarios={list(merged_pop_scenarios.keys())})",
                flush=True,
            )

        # Synthesize population_spec.json directly from QGIS sim_config/sim_archetypes/sim_origin_matrix/sim_citations
        pop_spec_payload = synthesize_population_spec(sim_params, merged_pop_scenarios) if sim_params is not None else None
        if pop_spec_payload is not None:
            spec_out_path = out_dir / "population_spec.json"
            spec_out_path.write_text(
                json.dumps(pop_spec_payload, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            if verbose:
                print(
                    f"[sync_from_qgis] population_spec      -> {spec_out_path.name} "
                    f"(pop={pop_spec_payload['total_daily_population']:,}, sources={len(pop_spec_payload['sources'])})",
                    flush=True,
                )

    finally:
        conn.close()

    verify_report = None
    if verify:
        verify_report = verify_synced_worlds(
            worlds_out,
            expected_infill_counts=expected_infill_counts,
            context_payload=context_payload,
            pop_from_qgis=pop_from_qgis,
        )
        if verbose:
            print(
                "[sync_from_qgis] VERIFY PASSED: schema, dense IDs, single LCC, building/POI/portal snapping, "
                "3D heights, context, and population_from_qgis integrity all green!",
                flush=True,
            )

    return {
        "worlds": worlds_out,
        "context": context_payload,
        "population_from_qgis": pop_from_qgis,
        "verify_report": verify_report,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rebuild simulation world_*.json, context_surroundings.json, and population_from_qgis.json from QGIS GeoPackage."
    )
    parser.add_argument(
        "--gpkg",
        type=Path,
        default=DEFAULT_GPKG,
        help=f"Input QGIS GeoPackage path (default: {DEFAULT_GPKG})",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DATA_DIR,
        help=f"Output directory for synced simulation JSONs (default: {DATA_DIR})",
    )
    parser.add_argument(
        "--ref-dir",
        type=Path,
        default=None,
        help="Optional legacy fallback directory (not needed when GeoPackage contains all 32 tables).",
    )
    parser.add_argument(
        "--scenarios",
        type=str,
        default="all",
        help="Comma-separated scenario IDs ('baseline,open_boulevard,connected_mixed_use') or 'all'.",
    )
    parser.add_argument(
        "--skip-context",
        action="store_true",
        help="Skip regenerating context_surroundings.json.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Run full schema, single-LCC, snapping, and QGIS consistency verification after sync.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress progress logs.",
    )
    args = parser.parse_args(argv)

    if args.scenarios.strip().lower() == "all":
        sc_list = list(ALL_SCENARIOS)
    else:
        sc_list = [s.strip() for s in args.scenarios.split(",") if s.strip()]
        invalid = [s for s in sc_list if s not in SCENARIO_CONFIGS]
        if invalid:
            raise ValueError(f"Unknown scenario(s): {invalid}. Choose from {ALL_SCENARIOS} or 'all'.")

    sync_from_qgis(
        gpkg_path=args.gpkg,
        out_dir=args.out_dir,
        ref_dir=args.ref_dir,
        scenarios=sc_list,
        skip_context=args.skip_context,
        verify=args.verify,
        verbose=not args.quiet,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
