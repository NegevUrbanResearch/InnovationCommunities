#!/usr/bin/env python3
"""Build the 3 Beer Sheva Innovation District v2.0 scenario worlds from real OSM data.

Strictly implements `SCHEMA.md` (v2.0) and
`GEO_RESEARCH.md`:
  - Exact WGS84 <-> local metric projection (`meta.projection`) for MapLibre GL JS 3D
  - Real OSM David Ben-Gurion Blvd dual-carriageway alignment & perpendicular crossings
  - Clean separation of Mexico Bridge, Double Helix Bridge, HaHaskala Bridge & BG East Footbridge
  - 10 real commuter arrival portals (`world.portals[]`) for Center-of-Israel rail,
    Greater Beer Sheva car/bus arterials, and adjacent Neighborhood B/D walkers
  - 3D building heights (`height_m`, `levels`, `height_source`) from real OSM tags +
    zone-specific architectural defaults + S3 mixed-use infill massing
  - 5 verified vacant-land S3 infill parcels (0 overlaps with buildings, bridges, roads,
    parks, or IDF campus), 4 perpendicular 90 m railway crossings, upgraded real Gav-Yam
    shaded promenades, and <= 70 m building-free synthetic connectors.

Uses Python stdlib + NumPy only so it runs identically on macOS and TARS.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

import numpy as np

SIM_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = SIM_DIR / "data"
RAW_OSM_PATH = DATA_DIR / "osm_raw.json"
RAW_CONTEXT_OSM_PATH = DATA_DIR / "osm_context.json"
CONTEXT_OUT_PATH = DATA_DIR / "context_surroundings.json"

SCENARIO_META = {
    "baseline": {
        "label": "Today — Fragmented Campuses",
        "subtitle": (
            "Fenced BGU & Soroka perimeters, multi-lane Ben-Gurion Blvd divide, "
            "single railway crossing (Mexico & Double Helix Bridge)"
        ),
    },
    "open_boulevard": {
        "label": "Open Ben-Gurion Pedestrian Promenade",
        "subtitle": (
            "Tree-shaded pedestrian promenade uniting Soroka and BGU along real David "
            "Ben-Gurion Blvd; northern railway & Gav-Yam barriers unchanged"
        ),
    },
    "connected_mixed_use": {
        "label": "Borderless Mixed-Use Innovation District",
        "subtitle": (
            "All perimeter fences removed, 4 new perpendicular shaded railway crossings, "
            "and street-aligned mixed-use residential/commercial/kindergarten infill"
        ),
    },
}

WALKABLE_HIGHWAYS = {
    "footway",
    "path",
    "pedestrian",
    "steps",
    "living_street",
    "residential",
    "service",
    "tertiary",
    "secondary",
    "primary",
    "unclassified",
    "cycleway",
    "track",
    "secondary_link",
    "tertiary_link",
    "primary_link",
}

# Verified OSM way IDs from GEO_RESEARCH.md + V7 exact official boundaries
OSM_WAY_INNOVATION_DISTRICT = 789808035  # Official Be'er Sheva Innovation District (96 vertices, 2,596.2 dunams)
OSM_WAY_BGU_NORTH_CAMPUS = 355320610     # Official BGU Northern Campus (158.2 dunams, Chyutin masterplan)
OSM_WAY_BGU_CAMPUS = 135310095
OSM_WAY_SOROKA_HOSPITAL = 135312395
OSM_WAY_GAVYAM_TECH = 451774118
OSM_WAY_MEXICO_BRIDGE = 448560729
OSM_WAYS_MEXICO_GROUP = {448560729, 135898299}
OSM_WAY_DOUBLE_HELIX = 362318715
OSM_WAYS_DOUBLE_HELIX_GROUP = {362318715, 1250058367, 1250058369, 1408725342, 1408725343}
OSM_WAYS_HAHASKALA_GROUP = {389877435, 154240987, 389877434}
OSM_WAY_BG_EAST_FOOTBRIDGE = 363584990
# All 4 protected real OSM parks (Mamelade + Gav-Yam North / Central / East parks)
OSM_WAYS_PROTECTED_PARKS = {362320086, 256680186, 363222312, 1105978764}
# All 3 excluded real OSM schools (Makif Zain, Ben Gurion elementary, Afikim B'Negev)
OSM_WAYS_EXCLUDED_SCHOOLS = {135466054, 541145131, 541150830}
OSM_WAYS_MILITARY_EXCLUDED = {817795287}  # IDF Cyber School building (individual IDF_1..7 buildings cleared via OSM footprints)

# Exact OSM ways for real David Ben-Gurion Blvd dual carriageway (Rager -> Station Roundabout)
OSM_WAYS_BG_BLVD_CORE = {
    167620118, 785887083, 969855456, 969855455, 785888732, 996240513, 996240512,
    996240519, 785888742, 785888741, 969855457, 969855453, 969855451, 969855445,
    996240510,
}

# Exact OSM ways for real Gav-Yam & Railside streets upgraded to S3 shaded promenades (GEO_RESEARCH.md §4.3)
OSM_WAYS_S3_PROMENADE_UPGRADE = {
    # Professor Nathan Rozen St (Railside Promenade)
    700083565, 700083567, 700083561, 700083568, 700083563, 700083571,
    # HaTvuna St
    972043744, 451774121, 342062722, 424380506, 196769076,
    # Torat HaYahasut
    196769077, 196769087, 196769073, 196769083,
    # Ha'Energya, Helkike Ha'Or, Hit'hadshut, Tsir HaZman
    966203287, 196769088, 585603417, 966203290, 966203291, 1026483149,
    196769080, 196769089, 196769075, 196769084,
}

# Exact OSM David Ben-Gurion Blvd real median centerline (GEO_RESEARCH.md §2.2 & §3.1)
BG_MEDIAN_PTS: list[tuple[float, float]] = [
    (462.5, 614.1),
    (528.5, 613.1),
    (696.7, 608.5),
    (724.3, 607.6),
    (872.9, 602.3),
    (992.8, 598.2),
    (1150.8, 594.5),
    (1181.0, 594.0),
    (1282.0, 593.0),
    (1350.0, 588.0),
    (1414.7, 576.2),
]

# Exact commuter arrival/departure portals (GEO_RESEARCH.md §2.3)
PORTAL_SPECS: list[dict[str, Any]] = [
    {
        "id": "portal_train_north",
        "label": "Beer-Sheva North – University Train Station",
        "origin_bucket": "center_israel_train",
        "mode": "rail",
        "x": 1512.6,
        "y": 709.1,
        "weight": 1.00,
    },
    {
        "id": "portal_rager_south",
        "label": "Yitzhak Rager Blvd South (City Center / Soroka)",
        "origin_bucket": "greater_beersheba_commuter",
        "mode": "car_bus",
        "x": 491.0,
        "y": 25.0,
        "weight": 0.28,
    },
    {
        "id": "portal_rager_north",
        "label": "Yitzhak Rager Blvd North (Route 40 / Lehavim)",
        "origin_bucket": "greater_beersheba_commuter",
        "mode": "car_bus",
        "x": 429.0,
        "y": 1730.0,
        "weight": 0.18,
    },
    {
        "id": "portal_bengurion_east",
        "label": "David Ben-Gurion Blvd SE (Shchuna G / Omer / Rte 60)",
        "origin_bucket": "greater_beersheba_commuter",
        "mode": "car_bus",
        "x": 1810.0,
        "y": 120.0,
        "weight": 0.18,
    },
    {
        "id": "portal_carmel_north",
        "label": "Sderot Ben Tsiyon Carmel North (Ramot)",
        "origin_bucket": "greater_beersheba_commuter",
        "mode": "car_bus",
        "x": 1652.0,
        "y": 1736.0,
        "weight": 0.14,
    },
    {
        "id": "portal_carmel_east",
        "label": "Sderot Ben Tsiyon Carmel East (Gav-Yam / Omer)",
        "origin_bucket": "greater_beersheba_commuter",
        "mode": "car_bus",
        "x": 2201.0,
        "y": 950.0,
        "weight": 0.12,
    },
    {
        "id": "portal_masada_west",
        "label": "Masada Blvd West (West Beer Sheva)",
        "origin_bucket": "greater_beersheba_commuter",
        "mode": "car_bus",
        "x": 125.0,
        "y": 320.0,
        "weight": 0.10,
    },
    {
        "id": "portal_ringelblum_north",
        "label": "Ringelblum St Student Quarter (Shchuna D)",
        "origin_bucket": "adjacent_neighborhood_b",
        "mode": "walk_bike",
        "x": 550.0,
        "y": 1250.0,
        "weight": 0.45,
    },
    {
        "id": "portal_shchuna_d_west",
        "label": "Shchuna D / Yaakov Avinu – Rager Crossing",
        "origin_bucket": "adjacent_neighborhood_b",
        "mode": "walk_bike",
        "x": 350.0,
        "y": 725.0,
        "weight": 0.30,
    },
    {
        "id": "portal_shchuna_b_south",
        "label": "Shchuna B / Masada – Yitzchak Lamdan",
        "origin_bucket": "adjacent_neighborhood_b",
        "mode": "walk_bike",
        "x": 345.0,
        "y": 325.0,
        "weight": 0.25,
    },
]


# ---------------------------------------------------------------------------
# Geometry Helpers (pure Python + NumPy)
# ---------------------------------------------------------------------------

def r1(v: float) -> float:
    return round(float(v), 1)


def r2(v: float) -> float:
    return round(float(v), 2)


def dist2d(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def polyline_length(pts: list[tuple[float, float]]) -> float:
    total = 0.0
    for i in range(len(pts) - 1):
        total += dist2d(pts[i], pts[i + 1])
    return total


def interp_bg_median_y(x: float) -> float:
    """Piecewise-linear interpolation of the exact OSM David Ben-Gurion Blvd median."""
    if x <= BG_MEDIAN_PTS[0][0]:
        return BG_MEDIAN_PTS[0][1]
    if x >= BG_MEDIAN_PTS[-1][0]:
        return BG_MEDIAN_PTS[-1][1]
    for (x0, y0), (x1, y1) in zip(BG_MEDIAN_PTS, BG_MEDIAN_PTS[1:]):
        if x0 <= x <= x1:
            t = (x - x0) / max(1e-6, x1 - x0)
            return y0 + t * (y1 - y0)
    return BG_MEDIAN_PTS[-1][1]


def poly_area_centroid(pts: list[tuple[float, float]]) -> tuple[float, tuple[float, float]]:
    if len(pts) < 3:
        if not pts:
            return 0.0, (0.0, 0.0)
        return 0.0, (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    area2 = 0.0
    cx = 0.0
    cy = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        cross = x0 * y1 - x1 * y0
        area2 += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    area = abs(area2) * 0.5
    if abs(area2) < 1e-6:
        return area, (sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n)
    return area, (cx / (3.0 * area2), cy / (3.0 * area2))


def poly_bbox(pts: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def point_in_poly(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(poly)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _orient(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> bool:
    return (
        min(a[0], c[0]) - 1e-9 <= b[0] <= max(a[0], c[0]) + 1e-9
        and min(a[1], c[1]) - 1e-9 <= b[1] <= max(a[1], c[1]) + 1e-9
    )


def seg_intersects(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> bool:
    if (
        max(a[0], b[0]) < min(c[0], d[0])
        or max(c[0], d[0]) < min(a[0], b[0])
        or max(a[1], b[1]) < min(c[1], d[1])
        or max(c[1], d[1]) < min(a[1], b[1])
    ):
        return False
    o1 = _orient(a, b, c)
    o2 = _orient(a, b, d)
    o3 = _orient(c, d, a)
    o4 = _orient(c, d, b)
    if (o1 > 0) != (o2 > 0) and (o3 > 0) != (o4 > 0):
        return True
    if abs(o1) < 1e-9 and _on_segment(a, c, b):
        return True
    if abs(o2) < 1e-9 and _on_segment(a, d, b):
        return True
    if abs(o3) < 1e-9 and _on_segment(c, a, d):
        return True
    if abs(o4) < 1e-9 and _on_segment(c, b, d):
        return True
    return False


def seg_crosses_polyline(
    a: tuple[float, float], b: tuple[float, float], polyline: list[tuple[float, float]]
) -> tuple[bool, tuple[float, float] | None]:
    for i in range(len(polyline) - 1):
        c, d = polyline[i], polyline[i + 1]
        if seg_intersects(a, b, c, d):
            return True, ((a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5)
    return False, None


def point_to_seg_dist(px: float, py: float, a: tuple[float, float], b: tuple[float, float]) -> float:
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    l2 = dx * dx + dy * dy
    if l2 < 1e-12:
        return math.hypot(px - a[0], py - a[1])
    t = max(0.0, min(1.0, ((px - a[0]) * dx + (py - a[1]) * dy) / l2))
    return math.hypot(px - (a[0] + t * dx), py - (a[1] + t * dy))


def seg_to_seg_dist(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> float:
    if seg_intersects(a, b, c, d):
        return 0.0
    return min(
        point_to_seg_dist(a[0], a[1], c, d),
        point_to_seg_dist(b[0], b[1], c, d),
        point_to_seg_dist(c[0], c[1], a, b),
        point_to_seg_dist(d[0], d[1], a, b),
    )


def poly_min_dist(p1: list[tuple[float, float]], p2: list[tuple[float, float]]) -> float:
    if point_in_poly(p1[0][0], p1[0][1], p2) or point_in_poly(p2[0][0], p2[0][1], p1):
        return 0.0
    best = float("inf")
    n1 = len(p1)
    n2 = len(p2)
    for i in range(n1):
        a, b = p1[i], p1[(i + 1) % n1]
        for j in range(n2):
            c, d = p2[j], p2[(j + 1) % n2]
            dval = seg_to_seg_dist(a, b, c, d)
            if dval == 0.0:
                return 0.0
            if dval < best:
                best = dval
    return best


def rect_footprint(cx: float, cy: float, w: float, h: float, angle_deg: float) -> list[tuple[float, float]]:
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    hw, hh = w * 0.5, h * 0.5
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    return [(r1(cx + dx * ca - dy * sa), r1(cy + dx * sa + dy * ca)) for dx, dy in corners]


def clip_pts_to_bbox(
    pts: list[tuple[float, float]], width_m: float, height_m: float
) -> list[tuple[float, float]]:
    return [(max(0.0, min(width_m, x)), max(0.0, min(height_m, y))) for x, y in pts]


def clean_ring(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if len(pts) >= 2 and dist2d(pts[0], pts[-1]) < 0.1:
        pts = pts[:-1]
    out: list[tuple[float, float]] = []
    for p in pts:
        if not out or dist2d(out[-1], p) > 0.2:
            out.append((r1(p[0]), r1(p[1])))
    return out


def det_unit(seed_int: int) -> float:
    """Deterministic float in [0.0, 1.0) from an integer ID."""
    h = hashlib.md5(str(seed_int).encode("ascii")).digest()
    return int.from_bytes(h[:4], "big") / float(1 << 32)


# ---------------------------------------------------------------------------
# OSM Loading & Base Feature Extraction
# ---------------------------------------------------------------------------

class OsmData:
    def __init__(self, raw: dict[str, Any]):
        self.bbox = [float(v) for v in raw["bbox"]]
        s, w, n, e = self.bbox
        self.lat0 = s
        self.lon0 = w
        lat_mid = (s + n) * 0.5
        self.m_lat = 110874.0
        self.m_lon = round(111320.0 * math.cos(math.radians(lat_mid)), 2)
        self.width_m = round((e - w) * self.m_lon, 1)
        self.height_m = round((n - s) * self.m_lat, 1)

        self.nodes: dict[int, dict[str, Any]] = {}
        self.ways: dict[int, dict[str, Any]] = {}
        self.relations: list[dict[str, Any]] = []
        for el in raw["elements"]:
            t = el["type"]
            if t == "node":
                self.nodes[el["id"]] = el
            elif t == "way":
                self.ways[el["id"]] = el
            elif t == "relation":
                self.relations.append(el)

    def proj(self, lat: float, lon: float) -> tuple[float, float]:
        return ((lon - self.lon0) * self.m_lon, (lat - self.lat0) * self.m_lat)

    def xy_to_lonlat(self, x: float, y: float) -> list[float]:
        return [round(self.lon0 + x / self.m_lon, 6), round(self.lat0 + y / self.m_lat, 6)]

    def in_bounds(self, x: float, y: float, margin: float = 0.0) -> bool:
        return -margin <= x <= self.width_m + margin and -margin <= y <= self.height_m + margin

    def way_pts(self, way_id: int) -> list[tuple[float, float]]:
        way = self.ways.get(way_id)
        if not way:
            return []
        pts: list[tuple[float, float]] = []
        for nid in way.get("nodes", []):
            nd = self.nodes.get(nid)
            if nd is not None:
                pts.append(self.proj(nd["lat"], nd["lon"]))
        return pts


def build_zones(osm: OsmData) -> dict[str, dict[str, Any]]:
    bgu_poly = clean_ring(clip_pts_to_bbox(osm.way_pts(OSM_WAY_BGU_CAMPUS), osm.width_m, osm.height_m))
    soroka_poly = clean_ring(clip_pts_to_bbox(osm.way_pts(OSM_WAY_SOROKA_HOSPITAL), osm.width_m, osm.height_m))
    gavyam_poly = clean_ring(clip_pts_to_bbox(osm.way_pts(OSM_WAY_GAVYAM_TECH), osm.width_m, osm.height_m))

    # Road-aligned David Ben-Gurion Blvd ribbon (GEO_RESEARCH.md §3.1)
    bg_blvd_poly = [
        (462.4, 602.0),
        (528.5, 601.5),
        (696.4, 595.5),
        (872.9, 589.5),
        (992.6, 585.5),
        (1154.6, 581.5),
        (1187.0, 581.0),
        (1286.0, 580.0),
        (1350.0, 575.0),
        (1414.0, 558.0),
        (1422.0, 595.0),
        (1351.0, 601.0),
        (1278.0, 607.0),
        (1187.3, 608.5),
        (1147.1, 609.0),
        (993.0, 612.5),
        (724.5, 622.0),
        (697.0, 623.0),
        (462.5, 627.5),
    ]

    # Tightened open/developable Northern Innovation District wedge (excludes Ramot D houses)
    north_open_poly = [
        (915.0, 1345.0),
        (955.0, 1085.0),
        (1140.0, 950.0),
        (1285.0, 880.0),
        (1445.0, 825.0),
        (1555.0, 855.0),
        (1665.0, 938.0),
        (1615.0, 1012.0),
        (1430.0, 990.0),
        (1310.0, 985.0),
        (1305.0, 1185.0),
        (1185.0, 1315.0),
        (1025.0, 1375.0),
    ]

    zone_defs = {
        "bgu_campus": ("BGU Marcus Campus", bgu_poly),
        "soroka_hospital": ("Soroka Medical Center", soroka_poly),
        "gavyam_tech": ("Gav-Yam Tech Park", gavyam_poly),
        "train_station": (
            "Beer-Sheva North – University Station",
            [(1415.0, 610.0), (1665.0, 610.0), (1665.0, 825.0), (1415.0, 825.0)],
        ),
        "ben_gurion_blvd": ("David Ben-Gurion Blvd Corridor", bg_blvd_poly),
        "neighborhood_b": (
            "Neighborhood B & D / Ringelblum",
            [
                (0.0, 0.0),
                (466.0, 0.0),
                (466.0, 1070.0),
                (745.0, 1070.0),
                (670.0, 1580.0),
                (0.0, 1580.0),
            ],
        ),
        "north_innovation_open": ("Northern Innovation District (Open Lands)", north_open_poly),
    }

    zones: dict[str, dict[str, Any]] = {}
    for zid, (label, poly) in zone_defs.items():
        _, (cx, cy) = poly_area_centroid(poly)
        bb = poly_bbox(poly)
        zones[zid] = {
            "id": zid,
            "label": label,
            "bbox": [r1(bb[0]), r1(bb[1]), r1(bb[2]), r1(bb[3])],
            "polygon": [[r1(x), r1(y)] for x, y in poly],
            "centroid": [r1(cx), r1(cy)],
        }
    return zones


def make_zone_classifier(zones: dict[str, dict[str, Any]]):
    order = [
        "ben_gurion_blvd",
        "train_station",
        "bgu_campus",
        "soroka_hospital",
        "gavyam_tech",
        "north_innovation_open",
        "neighborhood_b",
    ]
    polys = {zid: [(p[0], p[1]) for p in zones[zid]["polygon"]] for zid in order}
    bboxes = {zid: zones[zid]["bbox"] for zid in order}

    def classify(x: float, y: float) -> str:
        for zid in order:
            b = bboxes[zid]
            if b[0] <= x <= b[2] and b[1] <= y <= b[3]:
                if point_in_poly(x, y, polys[zid]):
                    return zid
        return "district_surround"

    return classify


def build_barriers(osm: OsmData, scenario_id: str) -> tuple[list[dict[str, Any]], dict[str, list[tuple[float, float]]]]:
    """Build exact barrier polylines from OSM and set active flags per scenario."""
    bgu_ring = clean_ring(clip_pts_to_bbox(osm.way_pts(OSM_WAY_BGU_CAMPUS), osm.width_m, osm.height_m))
    soroka_ring = clean_ring(clip_pts_to_bbox(osm.way_pts(OSM_WAY_SOROKA_HOSPITAL), osm.width_m, osm.height_m))
    gavyam_ring = clean_ring(clip_pts_to_bbox(osm.way_pts(OSM_WAY_GAVYAM_TECH), osm.width_m, osm.height_m))

    def split_edge(ring: list[tuple[float, float]], y_thresh: float, keep_below: bool) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        n = len(ring)
        in_sel = [((p[1] <= y_thresh) if keep_below else (p[1] >= y_thresh)) for p in ring]
        start = 0
        for i in range(n):
            if in_sel[i] and not in_sel[(i - 1) % n]:
                start = i
                break
        sel_pts: list[tuple[float, float]] = []
        other_pts: list[tuple[float, float]] = []
        idx = start
        while in_sel[idx]:
            sel_pts.append(ring[idx])
            idx = (idx + 1) % n
            if len(sel_pts) >= n:
                break
        if sel_pts:
            other_pts.append(sel_pts[-1])
        while idx != start:
            other_pts.append(ring[idx])
            idx = (idx + 1) % n
        if sel_pts:
            other_pts.append(sel_pts[0])
        return sel_pts, other_pts

    bgu_south, bgu_other = split_edge(bgu_ring, y_thresh=650.0, keep_below=True)
    soroka_north, soroka_other = split_edge(soroka_ring, y_thresh=565.0, keep_below=False)

    # Exact real OSM Ben-Gurion Blvd median polyline (GEO_RESEARCH.md §2.2)
    bg_divider = list(BG_MEDIAN_PTS)

    # Exact railway corridor centerline from real OSM rail ways
    rail_pts: list[tuple[float, float]] = []
    w1 = osm.way_pts(147291955)
    w2 = list(reversed(osm.way_pts(147291882)))
    w3 = list(reversed(osm.way_pts(147291841)))
    w4 = osm.way_pts(293521597)
    for seq in (w1, w2, w3, w4):
        for p in seq:
            if osm.in_bounds(p[0], p[1], margin=10.0):
                cp = (r1(max(0.0, min(osm.width_m, p[0]))), r1(max(0.0, min(osm.height_m, p[1]))))
                if not rail_pts or dist2d(rail_pts[-1], cp) > 4.0:
                    rail_pts.append(cp)
    rail_pts.sort(key=lambda p: p[0])
    if rail_pts and rail_pts[-1][0] < osm.width_m - 20:
        rail_pts.append((r1(osm.width_m), r1(max(0.0, rail_pts[-1][1] - 75.0))))

    gavyam_closed = gavyam_ring + ([gavyam_ring[0]] if gavyam_ring else [])

    is_s1 = scenario_id == "baseline"
    is_s3 = scenario_id == "connected_mixed_use"

    raw_barriers = [
        ("bar_bgu_south_fence", "campus_fence", "BGU South Perimeter Fence", bgu_south, is_s1),
        ("bar_soroka_north_fence", "hospital_fence", "Soroka North Perimeter Fence", soroka_north, is_s1),
        ("bar_ben_gurion_divider", "arterial_divider", "David Ben-Gurion Blvd Multi-Lane Arterial", bg_divider, is_s1),
        ("bar_bgu_perimeter_other", "campus_fence", "BGU West / North / East Perimeter Fence", bgu_other, not is_s3),
        ("bar_soroka_perimeter_other", "hospital_fence", "Soroka West / South / East Perimeter Fence", soroka_other, not is_s3),
        ("bar_gavyam_fence", "tech_fence", "Gav-Yam Tech Park Perimeter Fence", gavyam_closed, not is_s3),
        ("bar_rail_corridor", "rail_corridor", "Israel Railways Mainline Corridor", rail_pts, True),
    ]

    barriers_json: list[dict[str, Any]] = []
    barrier_polys: dict[str, list[tuple[float, float]]] = {}
    for bid, kind, label, pts, active in raw_barriers:
        barrier_polys[bid] = pts
        barriers_json.append(
            {
                "id": bid,
                "kind": kind,
                "label": label,
                "points": [[r1(p[0]), r1(p[1])] for p in pts],
                "active": bool(active),
            }
        )
    return barriers_json, barrier_polys


# ---------------------------------------------------------------------------
# 3D Building Height Derivation (GEO_RESEARCH.md §5.2)
# ---------------------------------------------------------------------------

FLOOR_HEIGHT_BY_CAT = {
    "gavyam_tech": 4.1,
    "office_tower": 4.0,
    "commercial": 4.1,
    "station": 5.0,
    "soroka_hospital": 4.0,
    "bgu_academic": 3.8,
    "bgu_student_center": 3.9,
    "dormitory": 3.1,
    "residential": 3.1,
    "mixed_use_infill": 3.2,
    "mixed_use_highrise": 3.3,
    "kindergarten": 3.6,
    "other": 3.3,
}


def _parse_first_float(raw_val: str | None) -> float | None:
    if not raw_val:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)", str(raw_val))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def derive_osm_building_height(
    osm_id: int, tags: dict[str, str], cat: str, zone: str, area_m2: float
) -> tuple[float, int, str]:
    """Deterministic 3D extrusion height per GEO_RESEARCH.md §5.2."""
    floor_h = FLOOR_HEIGHT_BY_CAT.get(cat, 3.3)

    # Priority 1: Explicit OSM height
    h_raw = _parse_first_float(tags.get("height"))
    if h_raw is not None and h_raw > 0:
        hm = max(3.2, min(110.0, h_raw))
        lvl = max(1, int(round(hm / floor_h)))
        return r1(hm), lvl, "osm_height"

    # Priority 2: Explicit OSM building:levels
    lvl_raw = _parse_first_float(tags.get("building:levels"))
    if lvl_raw is not None and lvl_raw > 0:
        lvl = max(1, min(35, int(round(lvl_raw))))
        hm = max(3.5, lvl * floor_h + 1.0)
        return r1(hm), lvl, "osm_levels"

    # Priority 3: Realistic area- and ID-modulated zone defaults
    u = det_unit(osm_id)
    btag = (tags.get("building") or "").lower()
    if cat == "soroka_hospital":
        if area_m2 > 2500:
            lvl = 6 + int(u * 3)  # 6–8F
        elif area_m2 >= 1200:
            lvl = 4 + int(u * 3)  # 4–6F
        else:
            lvl = 3 + int(u * 2)  # 3–4F
        hm = max(12.5, min(32.0, lvl * 4.0 + 0.5 + u * 1.2))
    elif cat == "bgu_academic":
        lvl = 5 if area_m2 > 1800 else (3 + int(u * 2))
        hm = max(12.0, min(20.0, lvl * 3.8 + 0.6 + u * 0.8))
    elif cat == "bgu_student_center":
        lvl = 4 + int(u * 2)
        hm = max(16.0, min(20.5, lvl * 3.9 + 0.6))
    elif cat == "gavyam_tech":
        lvl = 5 + int(u * 2)  # 5–6F high-ceiling R&D slabs
        hm = max(21.0, min(26.0, lvl * 4.1 + 0.5 + u * 0.8))
    elif cat == "station":
        lvl = 2
        hm = 10.5 + u * 1.5
    elif cat == "dormitory":
        lvl = 5
        hm = 15.5 + u * 1.5
    elif cat == "kindergarten":
        lvl = 1 if u < 0.7 else 2
        hm = max(4.5, min(6.8, lvl * 3.6 + 0.9))
    elif cat == "commercial":
        lvl = 2 + int(u * 3)
        hm = max(8.5, min(16.5, lvl * 4.0 + 0.5))
    elif cat == "residential":
        if btag in ("detached", "house", "semidetached_house") or area_m2 < 200:
            lvl = 1 if u < 0.45 else 2
            hm = max(4.5, min(8.0, lvl * 3.1 + 1.2))
        elif zone == "neighborhood_b":
            lvl = 3 if u < 0.5 else 4
            hm = max(9.5, min(13.5, lvl * 3.1 + 0.5 + u * 0.8))
        else:
            if area_m2 < 360:
                lvl = 1 if u < 0.4 else 2
                hm = max(4.5, min(8.0, lvl * 3.1 + 1.2))
            elif area_m2 >= 450:
                lvl = 4 + int(u * 4)  # 4–7F
                hm = max(13.0, min(22.0, lvl * 3.1 + 0.8))
            else:
                lvl = 3 + int(u * 2)
                hm = max(9.5, min(13.5, lvl * 3.1 + 0.8))
    else:
        lvl = 2 if area_m2 < 500 else (3 + int(u * 2))
        hm = max(6.0, lvl * 3.3 + 0.8)

    return r1(hm), int(lvl), "zone_default"


def derive_infill_height(
    b_cat: str, idx: int, tier: str = "mid"
) -> tuple[float, int, str, bool, float]:
    """Scenario 3 V6 architectural infill heights (including 9–15 story high-rises with stepped podiums).

    Returns: (height_m, levels, height_source, is_highrise, podium_height_m)
    """
    u = det_unit(idx * 7919 + 13)
    if b_cat == "kindergarten":
        lvl = 1 if u < 0.55 else 2
        hm = 4.8 + u * 1.6
        return r1(hm), int(lvl), "infill_plan", False, 0.0
    if b_cat == "office_tower":
        # 9–15 story innovation & transit R&D office towers (34–52 m) with 2–3F retail/lobby podium
        lvl = 10 + int(u * 6) if tier == "high" else (9 + int(u * 5))
        lvl = max(9, min(15, lvl))
        podium = r1(8.5 + (u * 3.0))  # 8.5–11.5 m podium
        hm = max(34.0, min(52.0, podium + (lvl - 2) * 3.3 + 0.8))
        return r1(hm), int(lvl), "infill_plan", True, podium
    if b_cat == "mixed_use_highrise":
        # 9–15 story mixed-use residential/retail towers (32–51 m) with 2–3F active ground podium
        lvl = 10 + int(u * 6) if tier == "high" else (9 + int(u * 4))
        lvl = max(9, min(15, lvl))
        podium = r1(7.8 + (u * 2.8))  # 7.8–10.6 m podium
        hm = max(32.0, min(51.0, podium + (lvl - 2) * 3.15 + 0.8))
        return r1(hm), int(lvl), "infill_plan", True, podium
    if b_cat == "bgu_academic":
        # Chyutin-inspired BGU North Campus academic & research wings (6–12F / 23–45 m)
        if tier == "high" and u > 0.48:
            lvl = 9 + int(((u - 0.48) / 0.52) * 4)  # 9–12F research tower
            lvl = max(9, min(12, lvl))
            podium = r1(8.2 + u * 2.2)  # 2-story shaded arcade podium
            hm = max(32.5, min(45.5, podium + (lvl - 2) * 3.55 + 0.8))
            return r1(hm), int(lvl), "infill_plan", True, podium
        lvl = 6 + int(u * 3)  # 6–8F Chyutin courtyard faculty block
        hm = max(22.5, min(31.5, 4.8 + (lvl - 1) * 3.6 + 0.6))
        return r1(hm), int(lvl), "infill_plan", False, 0.0
    if b_cat == "dormitory":
        if tier == "high" and u > 0.45:
            lvl = 9 + int(((u - 0.45) / 0.55) * 4)  # 9–12F student tower
            podium = r1(7.0 + u * 1.5)
            hm = max(29.0, min(40.0, podium + (lvl - 2) * 3.1 + 0.6))
            return r1(hm), int(lvl), "infill_plan", True, podium
        lvl = 6 + int(u * 3)  # 6–8F
        hm = max(19.0, min(26.5, lvl * 3.1 + 1.0))
        return r1(hm), int(lvl), "infill_plan", False, 0.0
    if b_cat == "residential":
        if tier == "high" and u > 0.35:
            lvl = 9 + int(((u - 0.35) / 0.65) * 6)  # 9–14F residential tower
            lvl = min(14, lvl)
            podium = r1(6.8 + u * 2.2)
            hm = max(30.0, min(47.0, podium + (lvl - 2) * 3.1 + 0.6))
            return r1(hm), int(lvl), "infill_plan", True, podium
        lvl = 6 + int(u * 3)  # 6–8F perimeter block
        hm = max(19.5, min(27.5, lvl * 3.1 + 1.0))
        return r1(hm), int(lvl), "infill_plan", False, 0.0
    # mixed_use_infill (5–8F urban perimeter block with active 4.5m ground floor)
    lvl = 5 + int(u * 4)  # 5–8F
    hm = max(18.0, min(27.5, 4.5 + (lvl - 1) * 3.1 + 0.6))
    return r1(hm), int(lvl), "infill_plan", False, 0.0


def extract_osm_buildings(osm: OsmData, classify_zone) -> list[dict[str, Any]]:
    """Extract all real OSM buildings inside bbox from ways and multipolygon relations."""
    buildings: list[dict[str, Any]] = []
    seen_way_ids: set[int] = set()

    def categorize(tags: dict[str, str], zone: str, area: float) -> str:
        btag = (tags.get("building") or "").lower()
        name = ((tags.get("name") or "") + " " + (tags.get("name:en") or "")).lower()
        amenity = (tags.get("amenity") or "").lower()
        if btag == "train_station" or zone == "train_station":
            return "station"
        if btag == "kindergarten" or amenity == "kindergarten" or "גן ילדים" in name:
            return "kindergarten"
        if btag == "dormitory" or "מעונות" in name or "dorm" in name or "כפר הסטודנטים" in name:
            return "dormitory"
        if zone == "bgu_campus" or btag == "university":
            if any(k in name for k in ("סטודנט", "student", "ספרייה", "library", "ספורט", "sport", "food", "קפיטריה")):
                return "bgu_student_center"
            return "bgu_academic"
        if zone == "soroka_hospital" or btag == "hospital":
            return "soroka_hospital"
        if zone == "gavyam_tech" and btag not in ("residential", "apartments", "detached", "semidetached_house"):
            return "gavyam_tech"
        if btag in ("apartments", "residential", "detached", "house", "semidetached_house", "terrace"):
            return "residential"
        if btag in ("commercial", "retail", "supermarket", "office"):
            return "commercial"
        if zone == "neighborhood_b" and area < 2200:
            return "residential"
        if zone == "district_surround" and area < 1500 and btag == "yes":
            return "residential"
        return "other"

    def add_building(osm_id: int, tags: dict[str, str], pts: list[tuple[float, float]]):
        ring = clean_ring(pts)
        if len(ring) < 3:
            return
        area, (cx, cy) = poly_area_centroid(ring)
        if area < 12.0 or not osm.in_bounds(cx, cy):
            return
        zone = classify_zone(cx, cy)
        cat = categorize(tags, zone, area)
        name = tags.get("name:en") or tags.get("name") or ""
        hm, lvl, hsrc = derive_osm_building_height(osm_id, tags, cat, zone, area)
        buildings.append(
            {
                "id": f"b_{osm_id}",
                "osm_id": osm_id,
                "name": name,
                "category": cat,
                "zone": zone,
                "footprint": [[r1(p[0]), r1(p[1])] for p in ring],
                "centroid": [r1(cx), r1(cy)],
                "area_m2": r1(area),
                "height_m": hm,
                "levels": lvl,
                "height_source": hsrc,
                "node_id": -1,
                "is_infill": False,
            }
        )

    for rel in osm.relations:
        tags = rel.get("tags") or {}
        if "building" not in tags:
            continue
        for mem in rel.get("members", []):
            if mem.get("type") == "way" and mem.get("role", "outer") == "outer":
                wid = mem["ref"]
                seen_way_ids.add(wid)
                pts = osm.way_pts(wid)
                if len(pts) >= 3:
                    add_building(rel["id"], tags, pts)

    for wid, way in osm.ways.items():
        if wid in seen_way_ids:
            continue
        tags = way.get("tags") or {}
        if "building" not in tags:
            continue
        pts = osm.way_pts(wid)
        if len(pts) >= 3:
            add_building(wid, tags, pts)

    return buildings


# ---------------------------------------------------------------------------
# Shade & Street Classification
# ---------------------------------------------------------------------------

def edge_kind_from_highway(hw: str, is_bridge: bool, is_crossing: bool) -> str:
    if is_bridge:
        return "bridge"
    if is_crossing:
        return "crossing"
    if hw in ("footway", "pedestrian", "steps"):
        return "footway"
    if hw in ("path", "track", "cycleway"):
        return "path"
    return "road"


def base_shade_for_edge(hw: str, zone: str, is_bridge: bool) -> float:
    if is_bridge:
        return 0.82
    if zone == "bgu_campus":
        return 0.64 if hw in ("footway", "pedestrian", "path", "steps") else 0.44
    if zone == "soroka_hospital":
        return 0.56 if hw in ("footway", "pedestrian", "path", "steps") else 0.36
    if zone == "gavyam_tech":
        return 0.50 if hw in ("footway", "pedestrian", "path") else 0.28
    if zone == "train_station":
        return 0.58 if hw in ("footway", "pedestrian", "steps") else 0.26
    if zone == "ben_gurion_blvd":
        return 0.20
    if zone == "neighborhood_b":
        return 0.46 if hw in ("footway", "pedestrian", "living_street", "residential") else 0.26
    if hw in ("primary", "secondary", "primary_link", "secondary_link", "tertiary", "tertiary_link"):
        return 0.20
    if hw in ("footway", "pedestrian", "path"):
        return 0.44
    return 0.30


def base_width_for_edge(hw: str, is_bridge: bool) -> float:
    if is_bridge:
        return 4.2
    if hw in ("pedestrian", "living_street"):
        return 6.0
    if hw in ("primary", "secondary"):
        return 4.5
    if hw in ("tertiary", "residential"):
        return 3.5
    if hw in ("footway", "cycleway"):
        return 3.0
    return 2.4


# ---------------------------------------------------------------------------
# Scenario 3 Mixed-Use Infill Masterplan (GEO_RESEARCH.md §4.1 — 5 Verified Parcels)
# ---------------------------------------------------------------------------

def generate_s3_infill(
    osm: OsmData,
    osm_buildings: list[dict[str, Any]],
    all_rail_segs: list[tuple[tuple[float, float], tuple[float, float]]],
    mainline_rail_segs: list[tuple[tuple[float, float], tuple[float, float]]],
    major_bridge_segs: list[tuple[tuple[float, float], tuple[float, float]]],
    path_bridge_segs: list[tuple[tuple[float, float], tuple[float, float]]],
    new_bridge_segs: list[tuple[tuple[float, float], tuple[float, float]]],
    road_clearance_segs: list[tuple[tuple[float, float], tuple[float, float]]],
    excluded_polys: list[tuple[tuple[float, float, float, float], list[tuple[float, float]]]],
    classify_zone,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[tuple[tuple[float, float], tuple[float, float], float, str]]]:
    """Generate V6 dense street-aligned, zero-collision mixed-use & high-rise infill
    across ALL 12 red-outlined user zones + verified vacant/parking/rail parcels.
    """
    existing_polys: list[tuple[tuple[float, float, float, float], list[tuple[float, float]]]] = []
    for b in osm_buildings:
        pts = [(p[0], p[1]) for p in b["footprint"]]
        existing_polys.append((poly_bbox(pts), pts))

    # Protect all 4 OSM parks, 3 schools, and IDF Cyber School; individual IDF_1..7 & rail repair shop
    # footprints are cleared automatically via existing_polys with min_osm_m >= 8.0m!
    all_excluded = list(excluded_polys)

    placed_polys: list[tuple[tuple[float, float, float, float], list[tuple[float, float]]]] = []

    def _segs_clearance_ok(
        poly: list[tuple[float, float]],
        bb: tuple[float, float, float, float],
        segs: list[tuple[tuple[float, float], tuple[float, float]]],
        min_d: float,
    ) -> bool:
        n = len(poly)
        for a, b in segs:
            sbb = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
            if (
                bb[2] + min_d < sbb[0]
                or sbb[2] + min_d < bb[0]
                or bb[3] + min_d < sbb[1]
                or sbb[3] + min_d < bb[1]
            ):
                continue
            for k in range(n):
                if seg_to_seg_dist(poly[k], poly[(k + 1) % n], a, b) < min_d:
                    return False
        return True

    def is_clear(
        poly: list[tuple[float, float]],
        parcel_poly: list[tuple[float, float]],
        min_osm_m: float = 8.0,
        min_rail_m: float = 16.0,
        use_mainline_only: bool = False,
        min_major_bridge_m: float = 21.0,
        min_path_bridge_m: float = 9.0,
        min_road_m: float = 6.0,
        min_infill_m: float = 6.5,
    ) -> bool:
        bb = poly_bbox(poly)
        if bb[0] < 20.0 or bb[1] < 20.0 or bb[2] > osm.width_m - 15.0 or bb[3] > osm.height_m - 20.0:
            return False
        # 0. Strictly inside verified vacant parcel boundary
        if not all(point_in_poly(px, py, parcel_poly) for px, py in poly):
            return False
        # 1. Clearance from protected parks & active IDF compound
        for ebb, epoly in all_excluded:
            if bb[2] + 3.0 < ebb[0] or ebb[2] + 3.0 < bb[0] or bb[3] + 3.0 < ebb[1] or ebb[3] + 3.0 < bb[1]:
                continue
            if poly_min_dist(poly, epoly) < 3.0:
                return False
        # 2. Clearance from every existing OSM building
        for ebb, epoly in existing_polys:
            if (
                bb[2] + min_osm_m < ebb[0]
                or ebb[2] + min_osm_m < bb[0]
                or bb[3] + min_osm_m < ebb[1]
                or ebb[3] + min_osm_m < bb[1]
            ):
                continue
            if poly_min_dist(poly, epoly) < min_osm_m:
                return False
        # 3. Clearance from railway tracks (mainline corridor for railside TOD strips; all tracks elsewhere)
        r_segs = mainline_rail_segs if use_mainline_only else all_rail_segs
        if not _segs_clearance_ok(poly, bb, r_segs, min_rail_m):
            return False
        # 4. Clearance from ALL pedestrian bridges (Double Helix/Mexico span/HaHaskala >= 21m; Mexico path >= 8m; new bridges >= 10m)
        if not _segs_clearance_ok(poly, bb, major_bridge_segs, min_major_bridge_m):
            return False
        if not _segs_clearance_ok(poly, bb, path_bridge_segs, min_path_bridge_m):
            return False
        if not _segs_clearance_ok(poly, bb, new_bridge_segs, 10.0):
            return False
        # 5. Clearance from ALL arterials, collectors, and Gav-Yam streets
        if not _segs_clearance_ok(poly, bb, road_clearance_segs, min_road_m):
            return False
        # 6. Clearance from previously placed infill blocks
        for pbb, ppoly in placed_polys:
            if (
                bb[2] + min_infill_m < pbb[0]
                or pbb[2] + min_infill_m < bb[0]
                or bb[3] + min_infill_m < pbb[1]
                or pbb[3] + min_infill_m < bb[1]
            ):
                continue
            if poly_min_dist(poly, ppoly) < min_infill_m:
                return False
        return True

    def seg_hits_any_poly(a: tuple[float, float], b: tuple[float, float], polys_list) -> bool:
        sbb = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
        for pbb, poly in polys_list:
            if sbb[2] < pbb[0] or pbb[2] < sbb[0] or sbb[3] < pbb[1] or pbb[3] < sbb[1]:
                continue
            if point_in_poly(a[0], a[1], poly) or point_in_poly(b[0], b[1], poly):
                return True
            n = len(poly)
            for k in range(n):
                if seg_intersects(a, b, poly[k], poly[(k + 1) % n]):
                    return True
        return False

    # Exact OSM polygon for BGU Northern Campus (Way 355320610, 158.2 dunams)
    bgu_north_poly = clean_ring(osm.way_pts(OSM_WAY_BGU_NORTH_CAMPUS))

    # V7 Complete Masterplan Parcels: 100% of BGU North Campus + ALL remaining Gav-Yam,
    # Northern Meadows (362319872, 804182406, 700083548), and Eastern Innovation Tracts!
    parcels = [
        # ZONE 1 (V7): 100% of BGU Northern Campus (Way 355320610, 158.2 dunams — Chyutin Masterplan)
        {
            "id": "Z1_bgu_north_quarter",
            "label": "BGU Northern Campus (Chyutin Research & Mixed-Use Quarter)",
            "zone": "north_innovation_open",
            "tier": "high",
            "boundary": bgu_north_poly,
            "origin": (1110.0, 1230.0),
            "angle": -25.0,
            "u_offsets": [-280, -240, -200, -160, -120, -80, -40, 0, 40, 80, 120, 160, 200, 240, 280],
            "v_offsets": [-266, -228, -190, -152, -114, -76, -38, 0, 38, 76, 114, 152, 190, 228, 266],
            "bsize": (28.5, 17.5),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "North Campus Innovation Square",
            "extra_plazas": [(-80.0, 114.0, "Chyutin North Campus Commons")],
            "reserve_plaza": True,
            "central_cross_promenade": True,
            "max_blocks": 140,
            "program_cycle": [
                ("bgu_academic", "BGU North Research & Faculty Complex", "campus_building"),
                ("mixed_use_highrise", "North Campus Tower & Cafe", "cafe"),
                ("dormitory", "BGU North Student Tower", "dormitory"),
                ("bgu_academic", "Desert Sustainability & Robotics Wing", "campus_building"),
                ("office_tower", "BGU Venture & Deep-Tech Tower", "tech_office"),
                ("mixed_use_highrise", "Chyutin Boulevard Bistro Tower", "restaurant"),
                ("residential", "Innovation Heights Faculty & Residences", "housing"),
                ("mixed_use_infill", "North Campus Market & Lofts", "supermarket"),
                ("kindergarten", "North Campus Kindergarten", "kindergarten"),
                ("bgu_academic", "Interdisciplinary Sciences Pavilion", "campus_building"),
                ("mixed_use_highrise", "Skyline Mixed-Use Residences", "shop"),
                ("dormitory", "Graduate Fellows Residence", "dormitory"),
            ],
        },
        # ZONE 2a: Railside Commons (central open meadow + Way 804182406)
        {
            "id": "Z2a_railside_commons",
            "label": "Railside Commons & Gav-Yam West Village",
            "zone": "north_innovation_open",
            "tier": "high",
            "boundary": [(1305.0, 912.0), (1440.0, 838.0), (1555.0, 860.0), (1665.0, 938.0), (1620.0, 1018.0), (1430.0, 992.0), (1320.0, 968.0)],
            "origin": (1480.0, 935.0),
            "angle": -28.5,
            "u_offsets": [-160, -120, -80, -40, 0, 40, 80, 120, 160],
            "v_offsets": [-72, -36, 0, 36, 72],
            "bsize": (27.5, 16.5),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Railside Commons Shaded Plaza",
            "reserve_plaza": True,
            "max_blocks": 22,
            "program_cycle": [
                ("mixed_use_highrise", "Railside Espresso Tower", "cafe"),
                ("kindergarten", "Gav-Yam Family Kindergarten", "kindergarten"),
                ("mixed_use_highrise", "Commons Kitchen & Residences", "restaurant"),
                ("residential", "Railside Live-Work Tower", "housing"),
                ("mixed_use_infill", "Railside Fresh Market & Flats", "supermarket"),
                ("mixed_use_infill", "Artisan Bakery & Apartments", "shop"),
                ("kindergarten", "Negev Early Learning Center", "kindergarten"),
                ("dormitory", "Innovation Fellows Dorm", "dormitory"),
            ],
        },
        # ZONE 2b: Central Triangle Lot & Open Meadow Way 362319872 (West of Gav-Yam / North of Railside Commons)
        {
            "id": "Z2b_north_triangle",
            "label": "Railside North Triangle & Meadow 362319872",
            "zone": "north_innovation_open",
            "tier": "high",
            "boundary": [(1432.0, 942.0), (1513.0, 894.0), (1695.0, 930.0), (1704.0, 1078.0), (1695.0, 1094.0), (1592.0, 1082.0), (1540.0, 1038.0)],
            "origin": (1615.0, 1004.0),
            "angle": -28.5,
            "u_offsets": [-108, -72, -36, 0, 36, 72, 108],
            "v_offsets": [-64, -32, 0, 32, 64, 96],
            "bsize": (25.0, 16.0),
            "plaza_uv": (0.0, -32.0),
            "plaza_name": "West Gav-Yam Pocket Plaza",
            "reserve_plaza": False,
            "max_blocks": 16,
            "program_cycle": [
                ("mixed_use_highrise", "HaTvuna Triangle Tower & Cafe", "cafe"),
                ("residential", "West Gav-Yam Residences", "housing"),
                ("mixed_use_highrise", "Triangle Terrace Bistro & Lofts", "restaurant"),
                ("mixed_use_infill", "Corner Grocer & Flats", "shop"),
                ("office_tower", "Meadow Innovation Studio Tower", "tech_office"),
            ],
        },
        # ZONE 14 (V7): Gav-Yam West Plaza Pocket (NW of Bldg 1 / Double Helix approach, strictly >= 21m from bridge)
        {
            "id": "Z14_gavyam_west_plaza",
            "label": "Gav-Yam West Gateway Towers",
            "zone": "gavyam_tech",
            "tier": "high",
            "boundary": [(1550.0, 832.0), (1685.0, 828.0), (1695.0, 935.0), (1560.0, 935.0)],
            "origin": (1618.0, 882.0),
            "angle": -28.5,
            "u_offsets": [-54, -18, 18, 54],
            "v_offsets": [-34, 0, 34],
            "bsize": (23.0, 14.5),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Gav-Yam West Gateway Court",
            "reserve_plaza": False,
            "max_blocks": 6,
            "program_cycle": [
                ("office_tower", "Gav-Yam West Gateway Tower", "tech_office"),
                ("mixed_use_highrise", "Helix Landing Cafe & Lofts", "cafe"),
                ("mixed_use_infill", "West Tech Arcade & Suites", "shop"),
            ],
        },
        # ZONE 14b (V7): Gav-Yam SW Terrace (South of Bldg 1 / North of Prof. Nathan Rozen, W of Helkike Ha'Or)
        {
            "id": "Z14b_gavyam_sw_terrace",
            "label": "Gav-Yam Southwest Terrace Towers",
            "zone": "gavyam_tech",
            "tier": "high",
            "boundary": [(1605.0, 770.0), (1735.0, 715.0), (1765.0, 765.0), (1742.0, 862.0), (1625.0, 855.0)],
            "origin": (1688.0, 795.0),
            "angle": -28.5,
            "u_offsets": [-60, -30, 0, 30, 60],
            "v_offsets": [-44, -22, 0, 22, 44],
            "bsize": (22.5, 14.0),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Gav-Yam SW Terrace Plaza",
            "reserve_plaza": False,
            "max_blocks": 10,
            "program_cycle": [
                ("office_tower", "Gav-Yam Terrace R&D Tower", "tech_office"),
                ("mixed_use_highrise", "Rozen West Cafe & Suites", "cafe"),
                ("office_tower", "Negev Photonics Tower", "tech_office"),
                ("mixed_use_highrise", "Bldg 1 South Bistro & Offices", "restaurant"),
            ],
        },
        # ZONE 13a (V7): Gav-Yam North-Central Parking Tract (Way 363222313, between Bldg 2, Torat HaYahasut & Hit'hadshut)
        {
            "id": "Z13a_gavyam_central_parking",
            "label": "Gav-Yam North-Central Tower Quarter",
            "zone": "gavyam_tech",
            "tier": "high",
            "boundary": [(1780.0, 926.0), (1904.0, 926.0), (1904.0, 1072.0), (1815.0, 1052.0), (1780.0, 1005.0)],
            "origin": (1846.0, 994.0),
            "angle": 8.0,
            "u_offsets": [-60, -30, 0, 30, 60],
            "v_offsets": [-54, -27, 0, 27, 54],
            "bsize": (21.5, 14.5),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Gav-Yam Central Promenade Court",
            "reserve_plaza": False,
            "max_blocks": 14,
            "program_cycle": [
                ("office_tower", "Gav-Yam North-Central R&D Tower", "tech_office"),
                ("mixed_use_highrise", "Hit'hadshut Cafe & Tech Lofts", "cafe"),
                ("office_tower", "Cyber & Photonics Tower", "tech_office"),
                ("mixed_use_highrise", "Central Parkside Bistro & Flats", "restaurant"),
            ],
        },
        # ZONE 13b (V7): Gav-Yam North Parking Tract (Way 1105978763, E of Hit'hadshut, W of Tsir HaZman, wrapping Park 1105978764)
        {
            "id": "Z13b_gavyam_north_parking",
            "label": "Gav-Yam North Innovation Quarter",
            "zone": "gavyam_tech",
            "tier": "high",
            "boundary": [(1885.0, 928.0), (2044.0, 932.0), (2044.0, 1162.0), (1985.0, 1156.0), (1882.0, 1075.0)],
            "origin": (1966.0, 1046.0),
            "angle": 8.0,
            "u_offsets": [-75, -45, -15, 15, 45, 75],
            "v_offsets": [-90, -60, -30, 0, 30, 60, 90],
            "bsize": (21.5, 14.5),
            "plaza_uv": (0.0, 60.0),
            "plaza_name": "HaTvuna North Plaza",
            "reserve_plaza": False,
            "max_blocks": 18,
            "program_cycle": [
                ("office_tower", "Gav-Yam North AI Tower", "tech_office"),
                ("mixed_use_highrise", "HaTvuna Parkside Tower & Cafe", "cafe"),
                ("residential", "North Tech Park Residences", "housing"),
                ("mixed_use_highrise", "Tsir HaZman Bistro & Suites", "restaurant"),
                ("kindergarten", "Gav-Yam North Kindergarten", "kindergarten"),
                ("mixed_use_infill", "Parkside Market & Lofts", "supermarket"),
            ],
        },
        # ZONE 3: Gav-Yam Internal Wedge South of Bldg 5
        {
            "id": "Z3_gavyam_wedge",
            "label": "Gav-Yam Central Innovation Tower",
            "zone": "gavyam_tech",
            "tier": "high",
            "boundary": [(1750.0, 868.0), (1884.0, 868.0), (1856.0, 804.0)],
            "origin": (1828.0, 848.0),
            "angle": -28.0,
            "u_offsets": [-32, 0, 32],
            "v_offsets": [-22, 0, 22],
            "bsize": (24.0, 15.0),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Gav-Yam Atrium Plaza",
            "reserve_plaza": False,
            "max_blocks": 3,
            "program_cycle": [
                ("office_tower", "Gav-Yam Innovation Tower 6", "tech_office"),
                ("mixed_use_highrise", "Energy St. Retail & Office Tower", "cafe"),
            ],
        },
        # ZONE 4: Gav-Yam West Surface Parking Lot (way 342062720) -> 8-15F Office & Mixed-Use Towers
        {
            "id": "Z4_gavyam_parking_west",
            "label": "Gav-Yam West Tower Quarter",
            "zone": "gavyam_tech",
            "tier": "high",
            "boundary": [(1710.0, 768.0), (1754.0, 864.0), (1856.0, 814.0), (1818.0, 718.0)],
            "origin": (1784.0, 790.0),
            "angle": -28.5,
            "u_offsets": [-54, -18, 18, 54],
            "v_offsets": [-51, -17, 17, 51],
            "bsize": (26.0, 17.0),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Gav-Yam Tech Plaza West",
            "reserve_plaza": False,
            "max_blocks": 8,
            "program_cycle": [
                ("office_tower", "Negev AI & Cyber Office Tower", "tech_office"),
                ("mixed_use_highrise", "Gav-Yam South Retail & Lofts", "cafe"),
                ("office_tower", "Deep-Tech Labs Tower", "tech_office"),
                ("mixed_use_highrise", "Innovation Dining & Offices", "restaurant"),
            ],
        },
        # ZONE 5: Gav-Yam NE Surface Parking Lot (way 817795286, south of Bldg 3)
        {
            "id": "Z5_gavyam_parking_ne",
            "label": "Gav-Yam Central-East Office Towers",
            "zone": "gavyam_tech",
            "tier": "high",
            "boundary": [(1862.0, 808.0), (1910.0, 882.0), (2018.0, 878.0), (1972.0, 750.0)],
            "origin": (1936.0, 822.0),
            "angle": -28.5,
            "u_offsets": [-54, -18, 18, 54],
            "v_offsets": [-51, -17, 17, 51],
            "bsize": (26.0, 17.0),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Gav-Yam East Courtyard",
            "reserve_plaza": False,
            "max_blocks": 7,
            "program_cycle": [
                ("office_tower", "Gav-Yam Building 7 Tower", "tech_office"),
                ("mixed_use_highrise", "Tech Park Cafe & Suites Tower", "cafe"),
                ("office_tower", "Gav-Yam Building 8 R&D Tower", "tech_office"),
                ("mixed_use_highrise", "Energy Blvd Bistro & Offices", "restaurant"),
            ],
        },
        # ZONE 6: Gav-Yam SE Open Plot (south of Ha'Energya, north of Prof. Nathan Rozen)
        {
            "id": "Z6_gavyam_parking_se",
            "label": "Gav-Yam South Gateway Towers",
            "zone": "gavyam_tech",
            "tier": "high",
            "boundary": [(1818.0, 705.0), (1868.0, 806.0), (1975.0, 748.0), (1945.0, 642.0)],
            "origin": (1898.0, 732.0),
            "angle": -28.5,
            "u_offsets": [-64, -32, 0, 32, 64],
            "v_offsets": [-54, -27, 0, 27, 54],
            "bsize": (24.0, 15.5),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Rozen Gateway Plaza",
            "reserve_plaza": False,
            "max_blocks": 12,
            "program_cycle": [
                ("office_tower", "Rozen Gateway R&D Tower", "tech_office"),
                ("mixed_use_highrise", "South Tech Commons & Market", "supermarket"),
                ("office_tower", "Quantum & Robotics Tower", "tech_office"),
                ("mixed_use_highrise", "South Park Bistro & Lofts", "restaurant"),
            ],
        },
        # ZONE 7a (V7): Expanded Western Eastern-Innovation Leg (east of Tsir HaZman, clearing IDF footprints & rail)
        {
            "id": "Z7a_gavyam_west_idf",
            "label": "Gav-Yam Southeast Tower Strip",
            "zone": "gavyam_tech",
            "tier": "high",
            "boundary": [(1958.0, 628.0), (2142.0, 628.0), (2142.0, 918.0), (2010.0, 918.0), (1958.0, 825.0)],
            "origin": (2054.0, 785.0),
            "angle": 4.0,
            "u_offsets": [-72, -36, 0, 36, 72],
            "v_offsets": [-128, -96, -64, -32, 0, 32, 64, 96],
            "bsize": (25.5, 16.5),
            "plaza_uv": (0.0, 32.0),
            "plaza_name": "Tsir HaZman Pocket Square",
            "reserve_plaza": False,
            "max_blocks": 22,
            "program_cycle": [
                ("office_tower", "Tsir HaZman R&D Tower", "tech_office"),
                ("mixed_use_highrise", "East Tech Mixed-Use Tower", "cafe"),
                ("residential", "Gav-Yam Park Tower", "housing"),
                ("mixed_use_highrise", "IDF Corridor Bistro & Offices", "restaurant"),
                ("office_tower", "Negev Systems Campus Tower", "tech_office"),
            ],
        },
        # ZONE 7b (V7): Complete Eastern Innovation Expanse & Meadow 700083548 (x=[2080..2410], y=[545..925])
        {
            "id": "Z7b_east_desert_quarter",
            "label": "Eastern Innovation High-Rise District",
            "zone": "gavyam_tech",
            "tier": "high",
            "boundary": [(2082.0, 560.0), (2410.0, 545.0), (2410.0, 924.0), (2112.0, 924.0)],
            "origin": (2255.0, 745.0),
            "angle": 4.0,
            "u_offsets": [-160, -120, -80, -40, 0, 40, 80, 120, 160],
            "v_offsets": [-162, -126, -90, -54, -18, 18, 54, 90, 126, 162],
            "bsize": (28.0, 17.0),
            "plaza_uv": (0.0, 54.0),
            "plaza_name": "East Desert Innovation Square",
            "reserve_plaza": True,
            "max_blocks": 65,
            "program_cycle": [
                ("mixed_use_highrise", "East Desert Residential Tower & Cafe", "cafe"),
                ("office_tower", "Negev Innovation Center Tower", "tech_office"),
                ("mixed_use_highrise", "East District Bistro Tower", "restaurant"),
                ("residential", "Desert Horizon Apartments", "housing"),
                ("kindergarten", "East District Kindergarten", "kindergarten"),
                ("mixed_use_infill", "East Quarter Supermarket & Flats", "supermarket"),
                ("dormitory", "East Innovation Fellows Dorms", "dormitory"),
                ("mixed_use_highrise", "East Promenade Shops & Towers", "shop"),
            ],
        },
        # ZONE 15 (V7): Eastern Innovation Tract South & Mid (x=[1955..2410], y=[300..665] inside Way 789808035, clearing ALL rail & repair shop & IDF)
        {
            "id": "Z15_east_innovation_south",
            "label": "Eastern Innovation South Campus Quarter",
            "zone": "district_surround",
            "tier": "high",
            "boundary": [(1955.0, 305.0), (2410.0, 290.0), (2410.0, 652.0), (1955.0, 668.0)],
            "origin": (2185.0, 480.0),
            "angle": -28.0,
            "u_offsets": [-238, -204, -170, -136, -102, -68, -34, 0, 34, 68, 102, 136, 170, 204, 238],
            "v_offsets": [-180, -150, -120, -90, -60, -30, 0, 30, 60, 90, 120, 150, 180],
            "bsize": (24.0, 15.0),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "East Innovation South Plaza",
            "reserve_plaza": False,
            "max_blocks": 60,
            "program_cycle": [
                ("office_tower", "East Innovation Campus Tower", "tech_office"),
                ("mixed_use_highrise", "South Innovation Hub & Cafe", "cafe"),
                ("office_tower", "Applied R&D Logistics Tower", "tech_office"),
                ("mixed_use_highrise", "East District Kitchen & Residences", "restaurant"),
                ("residential", "Innovation East Park Residences", "housing"),
                ("mixed_use_infill", "Neighborhood Market & Studios", "supermarket"),
                ("kindergarten", "East Innovation South Kindergarten", "kindergarten"),
            ],
        },
        # Existing P4 upgraded (V7): Gav-Yam NE Village expanded north to y=1192 inside Way 451774118
        {
            "id": "P4_gavyam_ne_village",
            "label": "Gav-Yam NE Innovation Village",
            "zone": "gavyam_tech",
            "tier": "high",
            "boundary": [(2018.0, 948.0), (2148.0, 954.0), (2146.0, 1110.0), (2045.0, 1192.0), (1998.0, 1148.0)],
            "origin": (2075.0, 1055.0),
            "angle": 4.0,
            "u_offsets": [-54, -24, 6, 36, 66],
            "v_offsets": [-90, -60, -30, 0, 30, 60, 90, 120],
            "bsize": (22.5, 15.0),
            "plaza_uv": (6.0, -60.0),
            "plaza_name": "Gav-Yam NE Courtyard",
            "reserve_plaza": False,
            "max_blocks": 20,
            "program_cycle": [
                ("mixed_use_highrise", "Torat HaYahasut Tower & Cafe", "cafe"),
                ("kindergarten", "Gav-Yam NE Kindergarten", "kindergarten"),
                ("mixed_use_highrise", "Tech Park Dining Tower", "restaurant"),
                ("residential", "Gav-Yam Live-Work Tower", "housing"),
                ("mixed_use_infill", "Innovation Corner Shops & Flats", "shop"),
                ("office_tower", "Gav-Yam NE Venture Tower", "tech_office"),
            ],
        },
        # Existing P5 upgraded (V7): Gav-Yam East Meadow North
        {
            "id": "P5_gavyam_east_meadow",
            "label": "Gav-Yam East North Quarter",
            "zone": "gavyam_tech",
            "tier": "high",
            "boundary": [(2168.0, 916.0), (2408.0, 916.0), (2408.0, 1126.0), (2168.0, 1126.0)],
            "origin": (2288.0, 1020.0),
            "angle": 4.0,
            "u_offsets": [-95, -57, -19, 19, 57, 95],
            "v_offsets": [-72, -36, 0, 36, 72],
            "bsize": (28.0, 17.0),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "East Innovation Courtyard Plaza",
            "reserve_plaza": True,
            "max_blocks": 22,
            "program_cycle": [
                ("mixed_use_highrise", "East Village Cafe Tower", "cafe"),
                ("residential", "East Innovation Residences", "housing"),
                ("kindergarten", "East Quarter Kindergarten", "kindergarten"),
                ("mixed_use_highrise", "Negev Kitchen & Lofts Tower", "restaurant"),
                ("mixed_use_infill", "East Grocer & Flats", "supermarket"),
                ("dormitory", "Research Park Dormitory", "dormitory"),
            ],
        },
        # ZONE 8: Linear Rail Strip North-West (N of active mainline, S of Nathan Rozen, W of Mexico Skywalk)
        {
            "id": "Z8_rail_north_west",
            "label": "Railside Linear Strip NW",
            "zone": "north_innovation_open",
            "tier": "mid",
            "railside_tod": True,
            "boundary": [(1252.0, 888.0), (1380.0, 824.0), (1402.0, 912.0), (1280.0, 976.0)],
            "origin": (1325.0, 902.0),
            "angle": -28.0,
            "u_offsets": [-64, -32, 0, 32, 64],
            "v_offsets": [-14, 14],
            "bsize": (24.0, 13.5),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Railside Strip NW Pocket",
            "reserve_plaza": False,
            "max_blocks": 5,
            "program_cycle": [
                ("mixed_use_infill", "Railside Cafe & Lofts NW", "cafe"),
                ("mixed_use_highrise", "Transit Linear Tower NW", "restaurant"),
                ("mixed_use_infill", "Rail Promenade Shops & Flats", "shop"),
            ],
        },
        # ZONE 9: Linear Rail Strip North-Mid (N of active mainline, S of Nathan Rozen, between Mexico Skywalk & Double Helix)
        {
            "id": "Z9_rail_north_mid",
            "label": "Railside Linear Strip Central",
            "zone": "north_innovation_open",
            "tier": "mid",
            "railside_tod": True,
            "boundary": [(1398.0, 818.0), (1532.0, 748.0), (1558.0, 845.0), (1425.0, 908.0)],
            "origin": (1468.0, 838.0),
            "angle": -28.5,
            "u_offsets": [-64, -32, 0, 32, 64],
            "v_offsets": [-14, 14],
            "bsize": (24.0, 13.5),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Helix West Pocket",
            "reserve_plaza": False,
            "max_blocks": 5,
            "program_cycle": [
                ("mixed_use_highrise", "Helix Gateway Mixed-Use", "cafe"),
                ("mixed_use_infill", "Trackside Bistro & Studios", "restaurant"),
                ("mixed_use_infill", "Commuter Market & Flats", "shop"),
            ],
        },
        # ZONE 10: Linear Rail Strip North-East (N of active mainline, S of Nathan Rozen, E of Double Helix)
        {
            "id": "Z10_rail_north_east",
            "label": "Railside Linear Strip East",
            "zone": "gavyam_tech",
            "tier": "mid",
            "railside_tod": True,
            "boundary": [(1572.0, 718.0), (1718.0, 642.0), (1745.0, 738.0), (1605.0, 812.0)],
            "origin": (1662.0, 728.0),
            "angle": -30.0,
            "u_offsets": [-64, -32, 0, 32, 64],
            "v_offsets": [-14, 14],
            "bsize": (24.0, 13.5),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Helix East Pocket",
            "reserve_plaza": False,
            "max_blocks": 5,
            "program_cycle": [
                ("office_tower", "Helix East Tech Loft", "tech_office"),
                ("mixed_use_infill", "Rozen Railside Cafe & Flats", "cafe"),
                ("mixed_use_highrise", "Station East Mixed-Use", "restaurant"),
            ],
        },
        # ZONE 11a: Linear Rail Strip South-West (S of mainline, N of Mexico Bridge path, W of Mexico Skywalk)
        {
            "id": "Z11a_rail_south_west",
            "label": "Mexico Railside Strip West",
            "zone": "north_innovation_open",
            "tier": "mid",
            "railside_tod": True,
            "boundary": [(1220.0, 782.0), (1348.0, 778.0), (1348.0, 858.0), (1220.0, 872.0)],
            "origin": (1285.0, 822.0),
            "angle": -24.0,
            "u_offsets": [-48, -16, 16, 48],
            "v_offsets": [-16, 8, 30],
            "bsize": (22.0, 12.5),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Mexico Railside Pocket",
            "reserve_plaza": False,
            "max_blocks": 5,
            "program_cycle": [
                ("mixed_use_infill", "Mexico Gate Espresso & Flats", "cafe"),
                ("dormitory", "Mexico Bridge Student Suites", "dormitory"),
                ("mixed_use_infill", "Railside Bookshop & Lofts", "shop"),
            ],
        },
        # ZONE 11b: Linear Rail Strip South-Mid (S of mainline, N of Mexico Bridge path, E of Mexico Skywalk)
        {
            "id": "Z11b_rail_south_mid",
            "label": "Mexico Railside Strip East",
            "zone": "train_station",
            "tier": "mid",
            "railside_tod": True,
            "boundary": [(1358.0, 738.0), (1462.0, 708.0), (1470.0, 775.0), (1368.0, 812.0)],
            "origin": (1412.0, 766.0),
            "angle": -26.0,
            "u_offsets": [-30, 0, 30],
            "v_offsets": [-10, 10],
            "bsize": (20.0, 11.5),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Station Approach Pocket",
            "reserve_plaza": False,
            "max_blocks": 3,
            "program_cycle": [
                ("mixed_use_infill", "Station Approach Cafe & Flats", "cafe"),
                ("mixed_use_infill", "Transit Corner Bistro & Studios", "restaurant"),
            ],
        },
        # Existing P3: Station West Forecourt (S of Mexico Bridge path, W of Station Hub)
        {
            "id": "P3_station_south_forecourt",
            "label": "Station West Mixed-Use Forecourt",
            "zone": "north_innovation_open",
            "tier": "mid",
            "boundary": [(1292.0, 648.0), (1422.0, 646.0), (1435.0, 718.0), (1315.0, 742.0)],
            "origin": (1365.0, 690.0),
            "angle": -20.0,
            "u_offsets": [-54, -18, 18, 54],
            "v_offsets": [-30, 0, 30],
            "bsize": (25.0, 15.5),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Station West Transit Plaza",
            "reserve_plaza": False,
            "max_blocks": 6,
            "program_cycle": [
                ("mixed_use_infill", "Station Forecourt Cafe & Flats", "cafe"),
                ("dormitory", "Mexico Bridge Student Dorm", "dormitory"),
                ("mixed_use_infill", "Transit Bistro & Studios", "restaurant"),
                ("mixed_use_infill", "Station Grocer & Apartments", "supermarket"),
                ("mixed_use_infill", "Commuter Bookshop & Flats", "shop"),
            ],
        },
        # ZONE 12: HUGE Beer-Sheva North Train Station South Surface Parking Lot -> Signature 10-15F TOD Hub!
        {
            "id": "Z12_station_south_hub",
            "label": "Beer-Sheva North Station High-Rise TOD Hub",
            "zone": "train_station",
            "tier": "high",
            "boundary": [(1454.0, 562.0), (1565.0, 456.0), (1670.0, 515.0), (1670.0, 622.0), (1565.0, 678.0), (1488.0, 672.0), (1454.0, 612.0)],
            "origin": (1562.0, 574.0),
            "angle": -30.0,
            "u_offsets": [-95, -57, -19, 19, 57, 95],
            "v_offsets": [-68, -34, 0, 34, 68],
            "bsize": (28.0, 17.0),
            "plaza_uv": (0.0, 0.0),
            "plaza_name": "Station Grand Transit Square",
            "reserve_plaza": True,
            "max_blocks": 16,
            "program_cycle": [
                ("office_tower", "Beer-Sheva Central Station Office Tower", "tech_office"),
                ("mixed_use_highrise", "Station Plaza Tower & Cafe", "cafe"),
                ("mixed_use_highrise", "Negev Gateway Residences & Bistro", "restaurant"),
                ("dormitory", "Station Transit Student Tower", "dormitory"),
                ("mixed_use_highrise", "Station Concourse Market & Lofts", "supermarket"),
                ("office_tower", "Innovation Transit Exchange Tower", "tech_office"),
                ("residential", "Station South Residences", "housing"),
                ("mixed_use_infill", "Transit Arcade Shops & Flats", "shop"),
            ],
        },
    ]

    infill_buildings: list[dict[str, Any]] = []
    infill_pois: list[dict[str, Any]] = []
    infill_interventions: list[dict[str, Any]] = []
    infill_walk_links: list[tuple[tuple[float, float], tuple[float, float], float, str]] = []
    parcel_grids: list[tuple[dict[str, Any], set[tuple[int, int]], float, float, float, float, float, float]] = []

    b_counter = 1
    p_counter = 1

    poi_defaults = {
        "housing": (0.0, 24.0, 220, 0.72, "free"),
        "dormitory": (0.0, 24.0, 200, 0.74, "free"),
        "campus_building": (7.0, 22.0, 240, 0.78, "free"),
        "tech_office": (7.0, 21.0, 280, 0.74, "free"),
        "cafe": (6.5, 23.0, 60, 0.84, "mid"),
        "restaurant": (11.0, 23.5, 85, 0.82, "mid"),
        "supermarket": (7.0, 22.5, 110, 0.78, "low"),
        "shop": (8.0, 21.5, 50, 0.80, "mid"),
        "kindergarten": (7.0, 17.5, 55, 0.84, "free"),
        "shaded_plaza": (0.0, 24.0, 150, 0.88, "free"),
    }

    for cl in parcels:
        ox, oy = cl["origin"]
        ang = cl["angle"]
        rad = math.radians(ang)
        ux, uy = math.cos(rad), math.sin(rad)
        vx, vy = -math.sin(rad), math.cos(rad)
        bw, bh = cl["bsize"]
        prog = cl["program_cycle"]
        parcel_poly = cl["boundary"]
        tier = cl.get("tier", "mid")
        reserve_plaza = bool(cl.get("reserve_plaza", False))
        p_idx = 0

        infill_interventions.append(
            {
                "id": f"int_infill_{cl['id']}",
                "kind": "mixed_use_infill",
                "label": cl["label"],
                "geometry_type": "polygon",
                "geometry": [[r1(x), r1(y)] for x, y in parcel_poly],
                "zone": cl["zone"],
            }
        )

        # Shaded plazas inside major parcels (primary + any extra Chyutin campus plazas)
        pu, pv = cl["plaza_uv"]
        reserved_plaza_uvs: list[tuple[float, float]] = []
        if reserve_plaza:
            plaza_specs = [(pu, pv, cl["plaza_name"], f"int_plaza_{cl['id']}")]
            for e_idx, (epu, epv, epname) in enumerate(cl.get("extra_plazas", []), start=2):
                plaza_specs.append((epu, epv, epname, f"int_plaza_{cl['id']}_{e_idx}"))
            for spu, spv, spname, spid in plaza_specs:
                plaza_x = r1(ox + spu * ux + spv * vx)
                plaza_y = r1(oy + spu * uy + spv * vy)
                plaza_poly = rect_footprint(plaza_x, plaza_y, 26.0, 18.0, ang)
                if is_clear(plaza_poly, parcel_poly, min_osm_m=5.0, min_rail_m=15.0, min_major_bridge_m=18.0, min_path_bridge_m=6.0, min_road_m=4.0, min_infill_m=4.0):
                    reserved_plaza_uvs.append((spu, spv))
                    infill_interventions.append(
                        {
                            "id": spid,
                            "kind": "shaded_plaza",
                            "label": spname,
                            "geometry_type": "polygon",
                            "geometry": [[x, y] for x, y in plaza_poly],
                            "zone": classify_zone(plaza_x, plaza_y),
                        }
                    )
                    oh, ch, cap, sh, pt = poi_defaults["shaded_plaza"]
                    infill_pois.append(
                        {
                            "id": f"poi_infill_{p_counter:03d}",
                            "name": spname,
                            "kind": "shaded_plaza",
                            "x": plaza_x,
                            "y": plaza_y,
                            "node_id": -1,
                            "zone": classify_zone(plaza_x, plaza_y),
                            "open_hour": oh,
                            "close_hour": ch,
                            "capacity": cap,
                            "shade": sh,
                            "price_tier": pt,
                            "is_infill": True,
                        }
                    )
                    p_counter += 1

        placed_cells: set[tuple[int, int]] = set()
        placed_in_cluster = 0

        for vi, v_off in enumerate(cl["v_offsets"]):
            for ui, u_off in enumerate(cl["u_offsets"]):
                if placed_in_cluster >= cl["max_blocks"]:
                    break
                if reserved_plaza_uvs and any(math.hypot(u_off - spu, v_off - spv) < 26.0 for spu, spv in reserved_plaza_uvs):
                    continue
                cx = ox + u_off * ux + v_off * vx
                cy = oy + u_off * uy + v_off * vy
                w_var = bw * (0.90 if (p_idx % 3 == 0) else 0.98 if (p_idx % 3 == 1) else 0.94)
                h_var = bh * (0.92 if (p_idx % 2 == 0) else 0.98)
                is_railside = bool(cl.get("railside_tod", False))
                fp = rect_footprint(cx, cy, w_var, h_var, ang)
                if not is_clear(
                    fp,
                    parcel_poly,
                    min_rail_m=12.0 if is_railside else 16.0,
                    use_mainline_only=is_railside,
                    min_path_bridge_m=8.0 if is_railside else 9.0,
                    min_road_m=5.0 if is_railside else 6.0,
                ):
                    continue
                placed_polys.append((poly_bbox(fp), fp))
                placed_cells.add((ui, vi))
                b_cat, b_label, poi_kind = prog[p_idx % len(prog)]
                p_idx += 1
                placed_in_cluster += 1

                area, (bcx, bcy) = poly_area_centroid(fp)
                zone = classify_zone(bcx, bcy)
                hm, lvl, hsrc, is_hr, podium_h = derive_infill_height(b_cat, b_counter, tier=tier)
                bid = f"b_infill_{b_counter:03d}"
                infill_buildings.append(
                    {
                        "id": bid,
                        "osm_id": None,
                        "name": f"{b_label} #{b_counter}",
                        "category": b_cat,
                        "zone": zone,
                        "footprint": [[x, y] for x, y in fp],
                        "centroid": [r1(bcx), r1(bcy)],
                        "area_m2": r1(area),
                        "height_m": hm,
                        "levels": lvl,
                        "height_source": hsrc,
                        "is_highrise": is_hr,
                        "podium_height_m": podium_h,
                        "node_id": -1,
                        "is_infill": True,
                    }
                )
                b_counter += 1

                fx = r1(bcx - (h_var * 0.5 + 4.0) * vx)
                fy = r1(bcy - (h_var * 0.5 + 4.0) * vy)

                oh, ch, cap, sh, pt = poi_defaults[poi_kind]
                infill_pois.append(
                    {
                        "id": f"poi_infill_{p_counter:03d}",
                        "name": f"{b_label} #{b_counter - 1}",
                        "kind": poi_kind,
                        "x": fx,
                        "y": fy,
                        "node_id": -1,
                        "zone": zone,
                        "open_hour": oh,
                        "close_hour": ch,
                        "capacity": cap,
                        "shade": sh,
                        "price_tier": pt,
                        "is_infill": True,
                    }
                )
                p_counter += 1

                # Mixed-use blocks & towers carry upper-floor live-work residences above retail/cafes!
                if b_cat in ("mixed_use_infill", "mixed_use_highrise") and poi_kind in ("cafe", "restaurant", "shop", "supermarket"):
                    oh_h, ch_h, cap_h, sh_h, pt_h = poi_defaults["housing"]
                    infill_pois.append(
                        {
                            "id": f"poi_infill_{p_counter:03d}",
                            "name": f"Upper Residences #{b_counter - 1}",
                            "kind": "housing",
                            "x": r1(bcx + (h_var * 0.5 + 4.0) * vx),
                            "y": r1(bcy + (h_var * 0.5 + 4.0) * vy),
                            "node_id": -1,
                            "zone": zone,
                            "open_hour": oh_h,
                            "close_hour": ch_h,
                            "capacity": cap_h if b_cat == "mixed_use_infill" else 280,
                            "shade": sh_h,
                            "price_tier": pt_h,
                            "is_infill": True,
                        }
                    )
                    p_counter += 1
                # Office towers & Chyutin academic wings ALSO host active ground-floor podium cafes/bistros!
                elif b_cat in ("office_tower", "bgu_academic"):
                    g_kind = "cafe" if (b_counter % 2 == 0) else "restaurant"
                    oh_g, ch_g, cap_g, sh_g, pt_g = poi_defaults[g_kind]
                    infill_pois.append(
                        {
                            "id": f"poi_infill_{p_counter:03d}",
                            "name": f"{'Campus Arcade' if b_cat == 'bgu_academic' else 'Tower Podium'} {g_kind.title()} #{b_counter - 1}",
                            "kind": g_kind,
                            "x": r1(bcx + (h_var * 0.5 + 4.0) * vx),
                            "y": r1(bcy + (h_var * 0.5 + 4.0) * vy),
                            "node_id": -1,
                            "zone": zone,
                            "open_hour": oh_g,
                            "close_hour": ch_g,
                            "capacity": cap_g,
                            "shade": sh_g,
                            "price_tier": pt_g,
                            "is_infill": True,
                        }
                    )
                    p_counter += 1

        parcel_grids.append((cl, placed_cells, ox, oy, ux, uy, vx, vy))

    # Pass 2: Build true street-aligned orthogonal alley/promenade grids strictly BETWEEN ALL placed blocks
    # (runs AFTER all parcels have placed buildings so cross-parcel alleys NEVER clip a neighboring parcel's building!)
    all_bpolys = existing_polys + placed_polys
    for cl, placed_cells, ox, oy, ux, uy, vx, vy in parcel_grids:
        u_offs = cl["u_offsets"]
        v_offs = cl["v_offsets"]
        du = (u_offs[1] - u_offs[0]) if len(u_offs) > 1 else 36.0
        dv = (v_offs[1] - v_offs[0]) if len(v_offs) > 1 else 32.0
        u_lines = [u_offs[0] - du * 0.5] + [(u_offs[i] + u_offs[i + 1]) * 0.5 for i in range(len(u_offs) - 1)] + [u_offs[-1] + du * 0.5]
        v_lines = [v_offs[0] - dv * 0.5] + [(v_offs[j] + v_offs[j + 1]) * 0.5 for j in range(len(v_offs) - 1)] + [v_offs[-1] + dv * 0.5]

        active_grid: set[tuple[int, int]] = set()
        for ui, vi in placed_cells:
            active_grid.update([(ui, vi), (ui + 1, vi), (ui, vi + 1), (ui + 1, vi + 1)])

        def uv_pt(iu: int, iv: int) -> tuple[float, float]:
            u_val = u_lines[iu]
            v_val = v_lines[iv]
            return (r1(ox + u_val * ux + v_val * vx), r1(oy + u_val * uy + v_val * vy))

        for iu, iv in sorted(active_grid):
            pa = uv_pt(iu, iv)
            if not (15.0 <= pa[0] <= osm.width_m - 15.0 and 15.0 <= pa[1] <= osm.height_m - 15.0):
                continue
            for niu, niv in ((iu + 1, iv), (iu, iv + 1)):
                if (niu, niv) not in active_grid:
                    continue
                pb = uv_pt(niu, niv)
                if not (15.0 <= pb[0] <= osm.width_m - 15.0 and 15.0 <= pb[1] <= osm.height_m - 15.0):
                    continue
                r_check = mainline_rail_segs if cl.get("railside_tod") else all_rail_segs
                if any(seg_intersects(pa, pb, r0, r1p) for r0, r1p in r_check):
                    continue
                if seg_hits_any_poly(pa, pb, all_bpolys):
                    continue
                is_v_prom = niv == iv and iv in (len(v_lines) // 2, len(v_lines) // 2 - 1)
                is_u_prom = bool(cl.get("central_cross_promenade")) and niu == iu and iu in (len(u_lines) // 2, len(u_lines) // 2 - 1)
                kind = "promenade" if (is_v_prom or is_u_prom) else "footway"
                infill_walk_links.append((pa, pb, 0.86 if kind == "promenade" else 0.79, kind))

    return infill_buildings, infill_pois, infill_interventions, infill_walk_links


# ---------------------------------------------------------------------------
# Graph Construction per Scenario
# ---------------------------------------------------------------------------

def build_scenario_world(osm: OsmData, scenario_id: str) -> dict[str, Any]:
    zones = build_zones(osm)
    classify_zone = make_zone_classifier(zones)
    barriers_json, barrier_polys = build_barriers(osm, scenario_id)
    osm_buildings = extract_osm_buildings(osm, classify_zone)

    is_s1 = scenario_id == "baseline"
    is_s2 = scenario_id == "open_boulevard"
    is_s3 = scenario_id == "connected_mixed_use"

    # Real gate coordinates from GEO_RESEARCH.md §2.2
    bgu_south_gates = [(700.0, 608.3), (729.0, 642.3), (1025.0, 597.4), (1035.5, 601.0)]
    bgu_other_gates = [
        (471.8, 727.6),   # West Rager Gate
        (550.1, 942.8),   # NW Gate
        (790.9, 1067.0),  # Gate 90 (North)
        (886.1, 1070.0),  # North Entrance
        (1154.7, 777.3),  # East Mexico Bridge Gate
        (1175.2, 782.0),  # East Vehicle Gate
    ]
    soroka_other_gates = [
        (471.0, 338.0),   # West Rager Main Gate
        (487.0, 150.0),   # West ER / Saban Entrance
        (690.0, 32.0),    # South Wingate Gate
        (1160.0, 495.0),  # East Arlosoroff Gate
    ]
    gavyam_gates = [
        (1605.6, 844.6),  # Double Helix Bridge Landing
        (1768.8, 998.2),  # North / HaTvuna Access
        (1978.0, 1134.9), # NE HaTvuna Access
        (2146.3, 949.1),  # East / Torat HaYahasut Entrance
        (1704.0, 789.7),  # South / Nathan Rozen Access
        (1933.5, 678.9),  # SE Nathan Rozen Access
    ]

    def near_any(pt: tuple[float, float], centers: list[tuple[float, float]], radius: float) -> bool:
        return any(dist2d(pt, c) <= radius for c in centers)

    # Precompute ALL rail segments, pedestrian bridge segments, collector/Gav-Yam road segments,
    # and protected parks / military polygons for strict S3 clearance checks!
    all_rail_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    major_bridge_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    path_bridge_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    road_clearance_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for wid, way in osm.ways.items():
        t = way.get("tags") or {}
        pts = osm.way_pts(wid)
        if len(pts) < 2:
            continue
        if t.get("railway") == "rail":
            for a, b in zip(pts, pts[1:]):
                all_rail_segs.append((a, b))
        if wid in OSM_WAYS_DOUBLE_HELIX_GROUP or wid == OSM_WAY_MEXICO_BRIDGE or wid in OSM_WAYS_HAHASKALA_GROUP:
            for a, b in zip(pts, pts[1:]):
                major_bridge_segs.append((a, b))
        elif wid == 135898299:
            for a, b in zip(pts, pts[1:]):
                path_bridge_segs.append((a, b))
        hw = t.get("highway")
        if hw in ("primary", "secondary", "tertiary", "primary_link", "secondary_link", "tertiary_link") or wid in OSM_WAYS_S3_PROMENADE_UPGRADE:
            for a, b in zip(pts, pts[1:]):
                road_clearance_segs.append((a, b))

    excluded_polys: list[tuple[tuple[float, float, float, float], list[tuple[float, float]]]] = []
    for wid in OSM_WAYS_PROTECTED_PARKS | OSM_WAYS_EXCLUDED_SCHOOLS | OSM_WAYS_MILITARY_EXCLUDED:
        pts = clean_ring(osm.way_pts(wid))
        if len(pts) >= 3:
            excluded_polys.append((poly_bbox(pts), pts))

    # Step 1: Build raw graph from real OSM ways with exact scenario barrier enforcement
    node_coords: dict[Any, tuple[float, float]] = {}
    node_osm_id: dict[Any, int | None] = {}
    node_gate: dict[Any, bool] = defaultdict(bool)
    node_crossing: dict[Any, bool] = defaultdict(bool)
    node_delay: dict[Any, float] = defaultdict(float)

    for nid, nd in osm.nodes.items():
        t = nd.get("tags") or {}
        if t.get("barrier") in ("gate", "lift_gate", "swing_gate", "turnstile", "entrance"):
            node_gate[("osm", nid)] = True
        if t.get("highway") == "crossing":
            node_crossing[("osm", nid)] = True

    raw_edges: list[dict[str, Any]] = []
    rail_poly = barrier_polys["bar_rail_corridor"]
    bg_div = barrier_polys["bar_ben_gurion_divider"]
    bgu_south_poly = barrier_polys["bar_bgu_south_fence"]
    soroka_north_poly = barrier_polys["bar_soroka_north_fence"]
    bgu_other_poly = barrier_polys["bar_bgu_perimeter_other"]
    soroka_other_poly = barrier_polys["bar_soroka_perimeter_other"]
    gavyam_poly = barrier_polys["bar_gavyam_fence"]

    double_helix_tagged = False
    bg_east_bridge_tagged = False

    def crosses_bg_seam(pa: tuple[float, float], pb: tuple[float, float]) -> bool:
        mx = (pa[0] + pb[0]) * 0.5
        if not (466.0 <= mx <= 1180.0):
            return False
        da = pa[1] - interp_bg_median_y(pa[0])
        db = pb[1] - interp_bg_median_y(pb[0])
        return (da <= 0.0 < db) or (db <= 0.0 < da)

    for wid, way in osm.ways.items():
        tags = way.get("tags") or {}
        hw = tags.get("highway")
        if hw not in WALKABLE_HIGHWAYS:
            continue
        name = (tags.get("name") or "") + " " + (tags.get("name:en") or "")
        is_bg_blvd_way = wid in OSM_WAYS_BG_BLVD_CORE or ("גוריון" in name or "Gurion" in name)
        is_dh_way = wid in OSM_WAYS_DOUBLE_HELIX_GROUP
        is_mexico_way = wid in OSM_WAYS_MEXICO_GROUP
        is_hahaskala_way = wid in OSM_WAYS_HAHASKALA_GROUP
        is_bg_east_fb = wid == OSM_WAY_BG_EAST_FOOTBRIDGE
        is_bridge_way = bool(tags.get("bridge")) or is_dh_way or (wid == OSM_WAY_MEXICO_BRIDGE) or is_hahaskala_way or is_bg_east_fb

        nids = way.get("nodes", [])
        for a_id, b_id in zip(nids, nids[1:]):
            if a_id == b_id or a_id not in osm.nodes or b_id not in osm.nodes:
                continue
            pa = osm.proj(osm.nodes[a_id]["lat"], osm.nodes[a_id]["lon"])
            pb = osm.proj(osm.nodes[b_id]["lat"], osm.nodes[b_id]["lon"])
            if not (osm.in_bounds(pa[0], pa[1]) and osm.in_bounds(pb[0], pb[1])):
                continue
            seg_len = dist2d(pa, pb)
            if seg_len < 0.3:
                continue

            mid = ((pa[0] + pb[0]) * 0.5, (pa[1] + pb[1]) * 0.5)
            zone = classify_zone(mid[0], mid[1])

            # Check Railway Corridor crossing
            crosses_rail, _ = seg_crosses_polyline(pa, pb, rail_poly)
            if crosses_rail:
                if is_dh_way:
                    pass  # Keep Double Helix Bridge in ALL scenarios
                elif is_hahaskala_way:
                    pass  # Keep HaHaskala Bridge (970 m NW, Ramot <-> Shchuna D) open untagged (GEO_RESEARCH.md §2.2)
                else:
                    # Sever vehicle arterial underpass & service tracks so pedestrians cross on bridges
                    continue

            # Check Ben-Gurion Blvd Median & BGU-south / Soroka-north fences
            crosses_bg, _ = seg_crosses_polyline(pa, pb, bg_div)
            crosses_seam = crosses_bg or crosses_bg_seam(pa, pb)
            crosses_bgu_s, _ = seg_crosses_polyline(pa, pb, bgu_south_poly)
            crosses_sor_n, _ = seg_crosses_polyline(pa, pb, soroka_north_poly)
            corridor_tag: str | None = None
            is_gate_link = False
            is_crossing = False
            barrier_friction = 0.0
            is_promenade = False

            if is_s1:
                if is_bg_east_fb and crosses_seam:
                    # Real OSM Ben-Gurion East Footbridge (way 363584990) = S1's 2nd BGU<->Soroka crossing!
                    is_crossing = True
                    is_gate_link = True
                    is_bridge_way = True
                    corridor_tag = "bgu_soroka_crossing"
                    barrier_friction = 55.0
                    bg_east_bridge_tagged = True
                elif crosses_seam:
                    # Sever all other raw segments crossing real Ben-Gurion median; inject exact Aliya Gate crossing below
                    continue
                if crosses_bgu_s and not is_bg_east_fb:
                    if near_any(mid, bgu_south_gates, 45.0):
                        is_gate_link = True
                        corridor_tag = corridor_tag or "campus_gate"
                        barrier_friction = max(barrier_friction, 35.0)
                    else:
                        continue
                if crosses_sor_n and not is_bg_east_fb:
                    if near_any(mid, bgu_south_gates, 45.0):
                        is_gate_link = True
                        corridor_tag = corridor_tag or "campus_gate"
                        barrier_friction = max(barrier_friction, 35.0)
                    else:
                        continue

            # Check BGU / Soroka / Gav-Yam other perimeter fences (active in S1 & S2, removed in S3!)
            if is_s1 or is_s2:
                crosses_bgu_o, _ = seg_crosses_polyline(pa, pb, bgu_other_poly)
                if crosses_bgu_o:
                    if near_any(mid, bgu_other_gates, 55.0) or is_mexico_way:
                        is_gate_link = True
                        corridor_tag = corridor_tag or "campus_gate"
                        barrier_friction = max(barrier_friction, 35.0)
                    else:
                        continue
                crosses_sor_o, _ = seg_crosses_polyline(pa, pb, soroka_other_poly)
                if crosses_sor_o:
                    if near_any(mid, soroka_other_gates, 60.0):
                        is_gate_link = True
                        barrier_friction = max(barrier_friction, 30.0)
                    else:
                        continue
                crosses_gy, _ = seg_crosses_polyline(pa, pb, gavyam_poly)
                if crosses_gy:
                    if near_any(mid, gavyam_gates, 75.0) or is_dh_way:
                        if not is_dh_way:
                            is_gate_link = True
                            barrier_friction = max(barrier_friction, 25.0)
                    else:
                        continue

            # Bridge-specific tagging & friction
            if is_dh_way and crosses_rail:
                corridor_tag = "rail_crossing"
                is_crossing = True
                is_bridge_way = True
                double_helix_tagged = True
                barrier_friction = 25.0 if (is_s1 or is_s2) else 0.0
            elif is_hahaskala_way and crosses_rail:
                corridor_tag = None  # Distinct neighborhood footbridge 970m NW; does not inflate Innovation District count
                is_bridge_way = True
                barrier_friction = 20.0 if (is_s1 or is_s2) else 0.0

            shade = base_shade_for_edge(hw, zone, is_bridge_way)
            width = base_width_for_edge(hw, is_bridge_way)
            kind = edge_kind_from_highway(hw, is_bridge_way, is_crossing)

            # Transform real David Ben-Gurion Blvd into shaded pedestrian promenade in S2 & S3
            if (is_s2 or is_s3) and (
                (is_bg_blvd_way and 458.0 <= mid[0] <= 1220.0 and 578.0 <= mid[1] <= 632.0)
                or (zone == "ben_gurion_blvd" and 462.0 <= mid[0] <= 1195.0 and abs(mid[1] - interp_bg_median_y(mid[0])) <= 16.0)
            ):
                is_promenade = True
                kind = "bridge" if is_bg_east_fb else "promenade"
                shade = 0.86
                width = 14.0 if not is_bg_east_fb else 5.0
                barrier_friction = 0.0
                is_gate_link = False
                corridor_tag = "ben_gurion_promenade"

            # In S3, upgrade real Gav-Yam & Railside streets into shaded promenades (GEO_RESEARCH.md §4.3)
            if is_s3:
                barrier_friction = 0.0
                is_gate_link = False
                if is_dh_way:
                    shade = 0.88
                    width = 6.0
                elif wid in OSM_WAYS_S3_PROMENADE_UPGRADE:
                    is_promenade = True
                    kind = "promenade"
                    shade = 0.85
                    width = 8.0

            ka = ("osm", a_id)
            kb = ("osm", b_id)
            node_coords[ka] = pa
            node_coords[kb] = pb
            node_osm_id[ka] = a_id
            node_osm_id[kb] = b_id
            if is_gate_link and barrier_friction > 0:
                node_gate[ka] = True
                node_gate[kb] = True
                node_delay[ka] = max(node_delay[ka], barrier_friction * 0.5)
                node_delay[kb] = max(node_delay[kb], barrier_friction * 0.5)
            if is_crossing:
                node_crossing[ka] = True
                node_crossing[kb] = True

            raw_edges.append(
                {
                    "u": ka,
                    "v": kb,
                    "points": [pa, pb],
                    "length_m": seg_len,
                    "highway": hw,
                    "kind": kind,
                    "zone": zone,
                    "shade": shade,
                    "width_m": width,
                    "barrier_friction_s": barrier_friction,
                    "is_promenade": is_promenade,
                    "is_crossing": is_crossing,
                    "is_gate_link": is_gate_link,
                    "is_bridge": is_bridge_way,
                    "is_new_in_scenario": False,
                    "corridor_tag": corridor_tag,
                }
            )

    # Synthetic node/edge helpers with strict building-free & length-capped stitching
    syn_counter = 0

    def add_syn_node(pt: tuple[float, float], is_gate: bool = False, is_crossing: bool = False, delay: float = 0.0) -> Any:
        nonlocal syn_counter
        syn_counter += 1
        key = ("syn", syn_counter)
        node_coords[key] = (r1(pt[0]), r1(pt[1]))
        node_osm_id[key] = None
        if is_gate:
            node_gate[key] = True
        if is_crossing:
            node_crossing[key] = True
        if delay > 0:
            node_delay[key] = delay
        return key

    osm_bpolys = [
        (poly_bbox([(p[0], p[1]) for p in b["footprint"]]), [(p[0], p[1]) for p in b["footprint"]])
        for b in osm_buildings
    ]

    def seg_hits_bpolys(a: tuple[float, float], b: tuple[float, float], bpolys) -> bool:
        sbb = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
        for pbb, poly in bpolys:
            if sbb[2] < pbb[0] or pbb[2] < sbb[0] or sbb[3] < pbb[1] or pbb[3] < sbb[1]:
                continue
            n = len(poly)
            for k in range(n):
                if seg_intersects(a, b, poly[k], poly[(k + 1) % n]):
                    return True
        return False

    def nearest_clear_node(
        origin_pt: tuple[float, float],
        search_pt: tuple[float, float],
        max_dist: float,
        bpolys,
        predicate=None,
        allow_fallback: bool = False,
    ) -> Any | None:
        best_clear = None
        best_clear_d = max_dist
        best_any = None
        best_any_d = max_dist
        for k, c in node_coords.items():
            if predicate is not None and not predicate(k, c):
                continue
            d = dist2d(search_pt, c)
            if d > max_dist:
                continue
            if dist2d(origin_pt, c) > max_dist + 25.0:
                continue
            if d < best_any_d:
                best_any_d = d
                best_any = k
            if d < best_clear_d and not seg_hits_bpolys(origin_pt, c, bpolys):
                best_clear_d = d
                best_clear = k
        if best_clear is not None:
            return best_clear
        return best_any if allow_fallback else None

    def add_syn_edge(
        ku: Any,
        kv: Any,
        *,
        highway: str,
        kind: str,
        shade: float,
        width_m: float,
        barrier_friction_s: float = 0.0,
        is_promenade: bool = False,
        is_crossing: bool = False,
        is_gate_link: bool = False,
        is_bridge: bool = False,
        is_new_in_scenario: bool = True,
        corridor_tag: str | None = None,
    ):
        if ku is None or kv is None or ku == kv:
            return
        pa, pb = node_coords[ku], node_coords[kv]
        d = dist2d(pa, pb)
        if d < 0.5:
            return
        mid = ((pa[0] + pb[0]) * 0.5, (pa[1] + pb[1]) * 0.5)
        raw_edges.append(
            {
                "u": ku,
                "v": kv,
                "points": [pa, pb],
                "length_m": d,
                "highway": highway,
                "kind": kind,
                "zone": classify_zone(mid[0], mid[1]),
                "shade": shade,
                "width_m": width_m,
                "barrier_friction_s": barrier_friction_s,
                "is_promenade": is_promenade,
                "is_crossing": is_crossing,
                "is_gate_link": is_gate_link,
                "is_bridge": is_bridge,
                "is_new_in_scenario": is_new_in_scenario,
                "corridor_tag": corridor_tag,
            }
        )

    # Ensure Double Helix Bridge has a clean rail_crossing span tag
    if not double_helix_tagged:
        ku = nearest_clear_node((1475.0, 750.0), (1475.0, 750.0), 65.0, osm_bpolys, allow_fallback=True)
        kv = nearest_clear_node((1585.0, 835.0), (1585.0, 835.0), 65.0, osm_bpolys, allow_fallback=True)
        add_syn_edge(
            ku,
            kv,
            highway="footway",
            kind="bridge",
            shade=0.85 if not is_s3 else 0.88,
            width_m=4.2 if not is_s3 else 6.0,
            barrier_friction_s=25.0 if not is_s3 else 0.0,
            is_crossing=True,
            is_bridge=True,
            is_new_in_scenario=False,
            corridor_tag="rail_crossing",
        )

    # S1: Ensure EXACTLY 2 real constrained BGU <-> Soroka crossings (Aliya Gate + East Footbridge way 363584990)
    if is_s1:
        # 1. Aliya Gate / Soroka North Main Gate signalized crossing (x~700)
        sy = interp_bg_median_y(700.0)
        ks = nearest_clear_node((701.0, sy), (701.0, 592.4), 55.0, osm_bpolys, predicate=lambda k, c: c[1] < sy - 4.0)
        kn = nearest_clear_node((700.0, sy), (699.8, 638.8), 55.0, osm_bpolys, predicate=lambda k, c: c[1] > sy + 4.0)
        if ks is not None and kn is not None:
            node_gate[ks] = True
            node_gate[kn] = True
            node_crossing[ks] = True
            node_crossing[kn] = True
            node_delay[ks] = max(node_delay[ks], 32.5)
            node_delay[kn] = max(node_delay[kn], 32.5)
            add_syn_edge(
                ks,
                kn,
                highway="footway",
                kind="crossing",
                shade=0.20,
                width_m=3.2,
                barrier_friction_s=65.0,
                is_crossing=True,
                is_gate_link=True,
                is_new_in_scenario=False,
                corridor_tag="bgu_soroka_crossing",
            )
        # 2. Fallback if East Footbridge way 363584990 wasn't caught
        if not bg_east_bridge_tagged:
            sy2 = interp_bg_median_y(1025.0)
            ks2 = nearest_clear_node((1024.6, sy2), (1024.6, 585.3), 55.0, osm_bpolys, predicate=lambda k, c: c[1] < sy2 - 4.0)
            kn2 = nearest_clear_node((1026.0, sy2), (1026.0, 617.5), 55.0, osm_bpolys, predicate=lambda k, c: c[1] > sy2 + 4.0)
            if ks2 is not None and kn2 is not None:
                add_syn_edge(
                    ks2,
                    kn2,
                    highway="footway",
                    kind="bridge",
                    shade=0.40,
                    width_m=3.2,
                    barrier_friction_s=55.0,
                    is_crossing=True,
                    is_gate_link=True,
                    is_bridge=True,
                    is_new_in_scenario=False,
                    corridor_tag="bgu_soroka_crossing",
                )

    interventions: list[dict[str, Any]] = []
    promenade_pois: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # SCENARIO 2 & 3: Road-Aligned Open Ben-Gurion Pedestrian Promenade
    # (GEO_RESEARCH.md §3.1 & §3.2 — Zero 103-126m Diagonals, Zero Building Clips!)
    # ------------------------------------------------------------------
    if is_s2 or is_s3:
        interventions.append(
            {
                "id": "int_ben_gurion_promenade",
                "kind": "pedestrian_promenade",
                "label": "David Ben-Gurion Shaded Pedestrian Promenade",
                "geometry_type": "polygon",
                "geometry": [
                    [462.4, 602.0],
                    [528.5, 601.5],
                    [696.4, 595.5],
                    [872.9, 589.5],
                    [992.6, 585.5],
                    [1154.6, 581.5],
                    [1187.0, 581.0],
                    [1187.3, 608.5],
                    [1147.1, 609.0],
                    [993.0, 612.5],
                    [724.5, 622.0],
                    [697.0, 623.0],
                    [462.5, 627.5],
                ],
                "zone": "ben_gurion_blvd",
            }
        )
        interventions.append(
            {
                "id": "int_remove_bg_fences",
                "kind": "gate_removal",
                "label": "Removed BGU South & Soroka North Perimeter Fences",
                "geometry_type": "polyline",
                "geometry": [[r1(p[0]), r1(p[1])] for p in BG_MEDIAN_PTS[:8]],
                "zone": "ben_gurion_blvd",
            }
        )

        # 10 exact perpendicular building-free BGU <-> Soroka crossing stations (GEO_RESEARCH.md §3.2)
        # Format: (x, bgu_waypoints_list, soroka_waypoints_list)
        # Waypoints go strictly perpendicular into real OSM nodes / verified building-free courtyard gaps!
        crossing_stations = [
            (510.0, [(498.5, 633.6)], [(515.6, 589.0)]),
            (635.0, [(622.2, 632.7)], [(638.2, 586.8)]),
            (700.0, [(699.8, 638.8)], [(701.0, 571.2)]),
            (732.0, [(729.0, 642.3)], [(734.7, 562.1)]),
            (788.0, [(792.1, 649.4)], [(788.0, 578.0), (788.0, 540.0), (788.0, 506.0)]),
            (843.0, [(846.0, 638.0), (846.0, 675.0)], [(843.0, 578.0), (843.0, 540.0), (843.0, 506.0)]),
            (942.0, [(954.0, 623.2)], [(940.0, 575.0), (940.0, 534.0), (940.0, 493.0)]),
            (1025.0, [(1026.0, 617.5)], [(1024.6, 585.3)]),
            (1095.0, [(1095.4, 619.9)], [(1078.0, 572.0), (1084.0, 535.0), (1089.6, 499.6)]),
            (1145.0, [(1143.2, 619.3)], [(1140.8, 566.4)]),
        ]

        spine_nodes: list[Any] = []
        k_west_end = add_syn_node((462.5, interp_bg_median_y(462.5)))
        spine_nodes.append(k_west_end)

        for cx, bgu_wps, sor_wps in crossing_stations:
            cy = r1(interp_bg_median_y(cx))
            k_mid = add_syn_node((cx, cy), is_gate=False, is_crossing=True, delay=0.0)
            spine_nodes.append(k_mid)

            # North (BGU) perpendicular link
            prev_n = k_mid
            for idx_w, wp in enumerate(bgu_wps):
                is_last = idx_w == len(bgu_wps) - 1
                if is_last:
                    kn = nearest_clear_node(node_coords[prev_n], wp, 45.0, osm_bpolys, predicate=lambda k, c: k[0] == "osm" and c[1] > cy + 6.0)
                    if kn is None:
                        kn = add_syn_node(wp)
                        kn2 = nearest_clear_node(wp, wp, 55.0, osm_bpolys, predicate=lambda k, c: k[0] == "osm" and c[1] > cy + 10.0)
                        if kn2 is not None:
                            add_syn_edge(kn, kn2, highway="pedestrian", kind="promenade", shade=0.84, width_m=6.0, is_promenade=True, corridor_tag="ben_gurion_promenade")
                    add_syn_edge(
                        prev_n,
                        kn,
                        highway="pedestrian",
                        kind="promenade",
                        shade=0.86,
                        width_m=7.5,
                        is_promenade=True,
                        is_crossing=False,
                        is_new_in_scenario=True,
                        corridor_tag="ben_gurion_promenade",
                    )
                else:
                    kwp = add_syn_node(wp)
                    add_syn_edge(prev_n, kwp, highway="pedestrian", kind="promenade", shade=0.86, width_m=7.5, is_promenade=True, corridor_tag="ben_gurion_promenade")
                    prev_n = kwp

            # South (Soroka) perpendicular crossing link (tagged bgu_soroka_crossing!)
            prev_s = k_mid
            for idx_w, wp in enumerate(sor_wps):
                is_first = idx_w == 0
                is_last = idx_w == len(sor_wps) - 1
                if is_last:
                    ks = nearest_clear_node(node_coords[prev_s], wp, 45.0, osm_bpolys, predicate=lambda k, c: k[0] == "osm" and c[1] < cy - 6.0)
                    if ks is None:
                        ks = add_syn_node(wp)
                        ks2 = nearest_clear_node(wp, wp, 55.0, osm_bpolys, predicate=lambda k, c: k[0] == "osm" and c[1] < cy - 10.0)
                        if ks2 is not None:
                            add_syn_edge(ks, ks2, highway="pedestrian", kind="promenade", shade=0.84, width_m=6.0, is_promenade=True, corridor_tag="ben_gurion_promenade")
                    add_syn_edge(
                        prev_s,
                        ks,
                        highway="pedestrian",
                        kind="promenade",
                        shade=0.86,
                        width_m=7.5,
                        is_promenade=True,
                        is_crossing=is_first,
                        is_new_in_scenario=True,
                        corridor_tag="bgu_soroka_crossing" if is_first else "ben_gurion_promenade",
                    )
                else:
                    kwp = add_syn_node(wp)
                    add_syn_edge(
                        prev_s,
                        kwp,
                        highway="pedestrian",
                        kind="promenade",
                        shade=0.86,
                        width_m=7.5,
                        is_promenade=True,
                        is_crossing=is_first,
                        is_new_in_scenario=True,
                        corridor_tag="bgu_soroka_crossing" if is_first else "ben_gurion_promenade",
                    )
                    prev_s = kwp

        k_east_end = add_syn_node((1181.0, interp_bg_median_y(1181.0)))
        spine_nodes.append(k_east_end)

        # Link consecutive spine nodes strictly along the real OSM David Ben-Gurion median (subdividing >65m spans!)
        for a, b in zip(spine_nodes, spine_nodes[1:]):
            pa, pb = node_coords[a], node_coords[b]
            d_span = dist2d(pa, pb)
            if d_span > 65.0:
                n_sub = int(math.ceil(d_span / 62.0))
                prev_k = a
                for s_i in range(1, n_sub):
                    mx = pa[0] + (pb[0] - pa[0]) * (s_i / n_sub)
                    my = interp_bg_median_y(mx)
                    mid_k = add_syn_node((mx, my))
                    add_syn_edge(
                        prev_k,
                        mid_k,
                        highway="pedestrian",
                        kind="promenade",
                        shade=0.88,
                        width_m=14.0,
                        is_promenade=True,
                        is_new_in_scenario=True,
                        corridor_tag="ben_gurion_promenade",
                    )
                    prev_k = mid_k
                add_syn_edge(
                    prev_k,
                    b,
                    highway="pedestrian",
                    kind="promenade",
                    shade=0.88,
                    width_m=14.0,
                    is_promenade=True,
                    is_new_in_scenario=True,
                    corridor_tag="ben_gurion_promenade",
                )
            else:
                add_syn_edge(
                    a,
                    b,
                    highway="pedestrian",
                    kind="promenade",
                    shade=0.88,
                    width_m=14.0,
                    is_promenade=True,
                    is_new_in_scenario=True,
                    corridor_tag="ben_gurion_promenade",
                )

        # Stitch Rager (west) and Uri Zvi Greenberg (east) endpoints into real OSM intersections
        kw = nearest_clear_node(node_coords[k_west_end], (462.5, 614.1), 40.0, osm_bpolys, predicate=lambda k, c: k[0] == "osm")
        ke = nearest_clear_node(node_coords[k_east_end], (1181.0, 594.0), 40.0, osm_bpolys, predicate=lambda k, c: k[0] == "osm")
        if kw:
            add_syn_edge(kw, k_west_end, highway="pedestrian", kind="promenade", shade=0.86, width_m=12.0, is_promenade=True, corridor_tag="ben_gurion_promenade")
        if ke:
            add_syn_edge(k_east_end, ke, highway="pedestrian", kind="promenade", shade=0.86, width_m=12.0, is_promenade=True, corridor_tag="ben_gurion_promenade")

        # 4 Shaded Promenade Plazas & Cafes strictly on the real Ben-Gurion median (GEO_RESEARCH.md §3.2)
        prom_spots = [
            ("poi_prom_01", "Ben-Gurion West Shaded Plaza", "shaded_plaza", 575.0, 611.8, 0.0, 24.0, 120, 0.88, "free"),
            ("poi_prom_02", "Aliya–Soroka Promenade Cafe", "cafe", 715.0, 607.8, 6.5, 22.5, 65, 0.86, "mid"),
            ("poi_prom_03", "Medical–Campus Pergola Plaza", "shaded_plaza", 830.0, 603.8, 0.0, 24.0, 140, 0.89, "free"),
            ("poi_prom_04", "Health Sciences Coffee Pavilion", "cafe", 1055.0, 596.7, 6.5, 22.5, 60, 0.86, "mid"),
        ]
        for pid, nm, pk, px, py, oh, ch, cap, sh, pt in prom_spots:
            promenade_pois.append(
                {
                    "id": pid,
                    "name": nm,
                    "kind": pk,
                    "x": px,
                    "y": py,
                    "node_id": -1,
                    "zone": "ben_gurion_blvd",
                    "open_hour": oh,
                    "close_hour": ch,
                    "capacity": cap,
                    "shade": sh,
                    "price_tier": pt,
                    "is_infill": False,
                }
            )
            if pk == "shaded_plaza":
                interventions.append(
                    {
                        "id": f"int_{pid}",
                        "kind": "shaded_plaza",
                        "label": nm,
                        "geometry_type": "polygon",
                        "geometry": [[x, y] for x, y in rect_footprint(px, py, 28.0, 14.0, -1.8)],
                        "zone": "ben_gurion_blvd",
                    }
                )

    # ------------------------------------------------------------------
    # SCENARIO 3: Borderless District, 4 Perpendicular Rail Bridges, 5 Verified Infill Parcels
    # (GEO_RESEARCH.md §4.1–4.3 — Zero Diagonal Slashes, <= 70m Connectors!)
    # ------------------------------------------------------------------
    infill_buildings: list[dict[str, Any]] = []
    infill_pois: list[dict[str, Any]] = []
    if is_s3:
        for k in list(node_delay.keys()):
            node_delay[k] = 0.0
            node_gate[k] = False

        interventions.append(
            {
                "id": "int_remove_all_perimeters",
                "kind": "gate_removal",
                "label": "Removed BGU, Soroka & Gav-Yam Perimeter Fences",
                "geometry_type": "polyline",
                "geometry": [[471.8, 727.6], [790.9, 1067.0], [1154.7, 777.3], [1605.6, 844.6], [2001.8, 1201.7]],
                "zone": "bgu_campus",
            }
        )

        # 4 Exact Perpendicular (90m) Shaded Railway Crossings (GEO_RESEARCH.md §4.2) — declared first so infill clears them!
        new_rail_bridges = [
            (
                "int_rail_bridge_ringelblum",
                "Ringelblum – BGU North Shaded Bridge",
                (916.8, 1081.2),
                (993.2, 1128.8),
            ),
            (
                "int_rail_bridge_hanani",
                "BGU East (Hanani) – Innovation North Deck",
                (1127.5, 893.0),
                (1172.5, 971.0),
            ),
            (
                "int_rail_bridge_mexico_commons",
                "Mexico – Railside Commons Pedestrian Skywalk",
                (1352.5, 776.0),
                (1390.5, 858.0),
            ),
            (
                "int_rail_bridge_gavyam_south",
                "Station East – Gav-Yam South Shaded Underpass",
                (1661.2, 626.8),
                (1708.8, 703.2),
            ),
        ]
        new_bridge_segs = [(pt_sw, pt_ne) for _, _, pt_sw, pt_ne in new_rail_bridges]

        mainline_rail_segs = list(zip(rail_poly, rail_poly[1:]))
        infill_buildings, infill_pois, infill_interventions, infill_walk_links = generate_s3_infill(
            osm=osm,
            osm_buildings=osm_buildings,
            all_rail_segs=all_rail_segs,
            mainline_rail_segs=mainline_rail_segs,
            major_bridge_segs=major_bridge_segs,
            path_bridge_segs=path_bridge_segs,
            new_bridge_segs=new_bridge_segs,
            road_clearance_segs=road_clearance_segs,
            excluded_polys=excluded_polys,
            classify_zone=classify_zone,
        )
        interventions.extend(infill_interventions)

        all_s3_bpolys = osm_bpolys + [
            (poly_bbox([(p[0], p[1]) for p in b["footprint"]]), [(p[0], p[1]) for p in b["footprint"]])
            for b in infill_buildings
        ]

        # Add street-aligned infill grid edges (strict building-free guard across all parcels!)
        pt_to_key: dict[tuple[float, float], Any] = {}
        for pa, pb, sh, kind in infill_walk_links:
            if seg_hits_bpolys(pa, pb, all_s3_bpolys):
                continue
            if pa not in pt_to_key:
                pt_to_key[pa] = add_syn_node(pa)
            if pb not in pt_to_key:
                pt_to_key[pb] = add_syn_node(pb)
            add_syn_edge(
                pt_to_key[pa],
                pt_to_key[pb],
                highway="footway",
                kind=kind,
                shade=sh,
                width_m=5.5 if kind == "promenade" else 4.0,
                is_promenade=(kind == "promenade"),
                is_new_in_scenario=True,
            )

        def interp_rail_y(x: float) -> float:
            if not rail_poly:
                return 871.0
            if x <= rail_poly[0][0]:
                return rail_poly[0][1]
            if x >= rail_poly[-1][0]:
                return rail_poly[-1][1]
            for (x0, y0), (x1, y1) in zip(rail_poly, rail_poly[1:]):
                if x0 <= x <= x1:
                    t = (x - x0) / max(1e-6, x1 - x0)
                    return y0 + t * (y1 - y0)
            return rail_poly[-1][1]

        def side_of_rail(pt: tuple[float, float]) -> float:
            # Exact signed offset north (+, NE of rail) vs south (-, SW of rail) along real OSM rail_poly!
            return pt[1] - interp_rail_y(pt[0])

        # Stitch infill perimeter nodes cleanly into adjacent real OSM streets (strictly <= 72m, building-free!)
        for pt, k_inf in list(pt_to_key.items()):
            s_inf = side_of_rail(pt)
            k_osm = nearest_clear_node(
                pt,
                pt,
                72.0,
                all_s3_bpolys,
                predicate=lambda k, c, si=s_inf: k[0] == "osm" and (side_of_rail(c) * si > 0),
            )
            if k_osm is not None and dist2d(pt, node_coords[k_osm]) <= 72.0:
                if not seg_crosses_polyline(pt, node_coords[k_osm], rail_poly)[0] and not seg_hits_bpolys(pt, node_coords[k_osm], all_s3_bpolys):
                    add_syn_edge(
                        k_inf,
                        k_osm,
                        highway="footway",
                        kind="connector",
                        shade=0.82,
                        width_m=4.5,
                        is_promenade=True,
                        is_new_in_scenario=True,
                    )

        # Also stitch neighboring S3 infill clusters cleanly within <= 58m (same side of rail, building-free)!
        inf_items = list(pt_to_key.items())
        for i, (pa, ka) in enumerate(inf_items):
            sa = side_of_rail(pa)
            best_kb = None
            best_d = 58.0
            for j in range(i + 1, len(inf_items)):
                pb, kb = inf_items[j]
                if abs(pa[0] - pb[0]) > 58.0 or abs(pa[1] - pb[1]) > 58.0:
                    continue
                d = dist2d(pa, pb)
                if 12.0 < d < best_d and side_of_rail(pb) * sa > 0:
                    if not seg_crosses_polyline(pa, pb, rail_poly)[0] and not seg_hits_bpolys(pa, pb, all_s3_bpolys):
                        best_d = d
                        best_kb = kb
            if best_kb is not None:
                add_syn_edge(
                    ka,
                    best_kb,
                    highway="footway",
                    kind="connector",
                    shade=0.82,
                    width_m=4.5,
                    is_promenade=True,
                    is_new_in_scenario=True,
                )

        # Construct the 4 Exact Perpendicular (90m) Shaded Railway Crossings (GEO_RESEARCH.md §4.2)
        for bid, blabel, pt_sw, pt_ne in new_rail_bridges:
            k_a = add_syn_node(pt_sw, is_crossing=True)
            k_b = add_syn_node(pt_ne, is_crossing=True)
            add_syn_edge(
                k_a,
                k_b,
                highway="footway",
                kind="bridge",
                shade=0.86,
                width_m=6.5,
                barrier_friction_s=0.0,
                is_promenade=True,
                is_crossing=True,
                is_bridge=True,
                is_new_in_scenario=True,
                corridor_tag="rail_crossing",
            )
            # Tight <= 65m tie-ins on BOTH bridgeheads (OSM or infill street nodes on the same side!)
            k_sw_net = nearest_clear_node(
                pt_sw,
                pt_sw,
                65.0,
                all_s3_bpolys,
                predicate=lambda k, c, ka=k_a, kb=k_b: k not in (ka, kb) and side_of_rail(c) < 0,
            )
            k_ne_net = nearest_clear_node(
                pt_ne,
                pt_ne,
                68.0,
                all_s3_bpolys,
                predicate=lambda k, c, ka=k_a, kb=k_b: k not in (ka, kb) and side_of_rail(c) > 0,
            )
            if k_sw_net is not None and not seg_crosses_polyline(pt_sw, node_coords[k_sw_net], rail_poly)[0]:
                add_syn_edge(k_a, k_sw_net, highway="footway", kind="connector", shade=0.84, width_m=5.5, is_promenade=True, is_new_in_scenario=True)
            if k_ne_net is not None and not seg_crosses_polyline(pt_ne, node_coords[k_ne_net], rail_poly)[0]:
                add_syn_edge(k_b, k_ne_net, highway="footway", kind="connector", shade=0.84, width_m=5.5, is_promenade=True, is_new_in_scenario=True)
            # Also tie NE head to nearest infill grid node if within 68m (seamless bridge-to-plaza link)
            k_ne_inf = nearest_clear_node(
                pt_ne,
                pt_ne,
                68.0,
                all_s3_bpolys,
                predicate=lambda k, c, ka=k_a, kb=k_b, kn=k_ne_net: k not in (ka, kb, kn) and k[0] == "syn" and side_of_rail(c) > 0,
            )
            if k_ne_inf is not None and not seg_crosses_polyline(pt_ne, node_coords[k_ne_inf], rail_poly)[0]:
                add_syn_edge(k_b, k_ne_inf, highway="footway", kind="connector", shade=0.84, width_m=5.5, is_promenade=True, is_new_in_scenario=True)

            interventions.append(
                {
                    "id": bid,
                    "kind": "rail_crossing",
                    "label": blabel,
                    "geometry_type": "polyline",
                    "geometry": [[r1(pt_sw[0]), r1(pt_sw[1])], [r1(pt_ne[0]), r1(pt_ne[1])]],
                    "zone": "north_innovation_open",
                }
            )

        # Short (<= 65m) building-free borderless perimeter connectors across former campus/park fences
        borderless_pairs = [
            ((455.0, 725.0), (495.0, 725.0)),   # Shchuna D <-> BGU West
            ((455.0, 815.0), (495.0, 815.0)),   # Shchuna D <-> BGU West
            ((570.0, 965.0), (590.0, 920.0)),   # Ringelblum <-> BGU NW
            ((695.0, 1020.0), (705.0, 965.0)),  # Ringelblum <-> BGU North
            ((1150.0, 705.0), (1205.0, 705.0)), # BGU East <-> Sports/Station
            ((1615.0, 925.0), (1665.0, 915.0)), # P2 Railside Commons <-> Gav-Yam Bldg 1
            ((2145.0, 950.0), (2195.0, 950.0)), # P4 Gav-Yam NE <-> Carmel Rbt / P5 East Quarter
        ]
        for pa, pb in borderless_pairs:
            ka = nearest_clear_node(pa, pa, 45.0, all_s3_bpolys)
            kb = nearest_clear_node(pb, pb, 45.0, all_s3_bpolys)
            if ka and kb and ka != kb and dist2d(node_coords[ka], node_coords[kb]) <= 68.0:
                if not seg_crosses_polyline(node_coords[ka], node_coords[kb], rail_poly)[0] and not seg_hits_bpolys(node_coords[ka], node_coords[kb], all_s3_bpolys):
                    add_syn_edge(
                        ka,
                        kb,
                        highway="footway",
                        kind="connector",
                        shade=0.82,
                        width_m=5.0,
                        is_promenade=True,
                        is_new_in_scenario=True,
                    )

    # ------------------------------------------------------------------
    # Step 2: Deduplicate parallel raw edges & Simplify Degree-2 Chains
    # ------------------------------------------------------------------
    best_pair: dict[tuple[Any, Any], dict[str, Any]] = {}
    for e in raw_edges:
        u, v = e["u"], e["v"]
        if u == v:
            continue
        pair = (u, v) if str(u) < str(v) else (v, u)
        prev = best_pair.get(pair)
        if prev is None:
            best_pair[pair] = e
        else:
            score_new = (
                (10 if e["corridor_tag"] else 0)
                + (5 if e["is_promenade"] else 0)
                + (3 if e["is_bridge"] else 0)
                + e["shade"]
                - e["barrier_friction_s"] * 0.01
            )
            score_old = (
                (10 if prev["corridor_tag"] else 0)
                + (5 if prev["is_promenade"] else 0)
                + (3 if prev["is_bridge"] else 0)
                + prev["shade"]
                - prev["barrier_friction_s"] * 0.01
            )
            if score_new > score_old:
                best_pair[pair] = e

    edges_work = list(best_pair.values())

    adj_e: dict[Any, list[int]] = defaultdict(list)
    for idx, e in enumerate(edges_work):
        adj_e[e["u"]].append(idx)
        adj_e[e["v"]].append(idx)

    protected = {
        k
        for k in adj_e
        if len(adj_e[k]) != 2
        or node_gate.get(k)
        or node_crossing.get(k)
        or node_delay.get(k, 0.0) > 0
        or k[0] == "syn"
    }
    for e in edges_work:
        if e["corridor_tag"] or e["is_bridge"] or e["is_crossing"] or e["is_gate_link"] or e["is_new_in_scenario"]:
            protected.add(e["u"])
            protected.add(e["v"])

    visited_e = [False] * len(edges_work)
    simplified_edges: list[dict[str, Any]] = []

    def edge_sig(e: dict[str, Any]) -> tuple:
        return (
            e["highway"],
            e["kind"],
            e["zone"],
            round(e["shade"], 2),
            round(e["barrier_friction_s"], 1),
            e["is_promenade"],
            e["is_bridge"],
            e["is_crossing"],
            e["is_gate_link"],
            e["corridor_tag"],
        )

    def emit_chain(start_k: Any, first_eidx: int):
        chain_pts: list[tuple[float, float]] = [node_coords[start_k]]
        cur_k = start_k
        cur_eidx = first_eidx
        base_e = edges_work[cur_eidx]
        sig = edge_sig(base_e)
        acc_len = 0.0

        while True:
            visited_e[cur_eidx] = True
            e = edges_work[cur_eidx]
            nxt_k = e["v"] if e["u"] == cur_k else e["u"]
            seg_pts = e["points"] if e["u"] == cur_k else list(reversed(e["points"]))
            chain_pts.extend(seg_pts[1:])
            acc_len += e["length_m"]
            cur_k = nxt_k

            if cur_k in protected or acc_len >= 65.0:
                break
            inc = [ei for ei in adj_e[cur_k] if not visited_e[ei]]
            if len(inc) != 1:
                break
            nxt_eidx = inc[0]
            if edge_sig(edges_work[nxt_eidx]) != sig:
                break
            if acc_len + edges_work[nxt_eidx]["length_m"] > 78.0:
                break
            cur_eidx = nxt_eidx

        if start_k != cur_k and acc_len > 0.3:
            ne = dict(base_e)
            ne["u"] = start_k
            ne["v"] = cur_k
            ne["points"] = chain_pts
            ne["length_m"] = acc_len
            simplified_edges.append(ne)

    for k in list(protected):
        for ei in adj_e.get(k, []):
            if not visited_e[ei]:
                emit_chain(k, ei)
    for ei in range(len(edges_work)):
        if not visited_e[ei]:
            emit_chain(edges_work[ei]["u"], ei)

    final_pair: dict[tuple[Any, Any], dict[str, Any]] = {}
    for e in simplified_edges:
        u, v = e["u"], e["v"]
        if u == v:
            continue
        pair = (u, v) if str(u) < str(v) else (v, u)
        prev = final_pair.get(pair)
        if prev is None or e["length_m"] < prev["length_m"] or (e["corridor_tag"] and not prev["corridor_tag"]):
            final_pair[pair] = e
    simplified_edges = list(final_pair.values())

    # ------------------------------------------------------------------
    # Step 3: Prune to Single Largest Connected Component (LCC)
    # ------------------------------------------------------------------
    adj_lcc: dict[Any, list[Any]] = defaultdict(list)
    for e in simplified_edges:
        adj_lcc[e["u"]].append(e["v"])
        adj_lcc[e["v"]].append(e["u"])

    seen: set[Any] = set()
    best_comp: set[Any] = set()
    for start in adj_lcc:
        if start in seen:
            continue
        comp: set[Any] = set()
        q = deque([start])
        seen.add(start)
        while q:
            cur = q.popleft()
            comp.add(cur)
            for nb in adj_lcc[cur]:
                if nb not in seen:
                    seen.add(nb)
                    q.append(nb)
        if len(comp) > len(best_comp):
            best_comp = comp

    sorted_keys = sorted(best_comp, key=lambda k: (round(node_coords[k][0], 1), round(node_coords[k][1], 1), str(k)))
    key_to_idx = {k: i for i, k in enumerate(sorted_keys)}

    nodes_json: list[dict[str, Any]] = []
    node_xy = np.zeros((len(sorted_keys), 2), dtype=np.float64)
    for i, k in enumerate(sorted_keys):
        x, y = node_coords[k]
        node_xy[i, 0] = x
        node_xy[i, 1] = y
        nodes_json.append(
            {
                "id": i,
                "osm_id": node_osm_id.get(k),
                "x": r1(x),
                "y": r1(y),
                "zone": classify_zone(x, y),
                "is_gate": bool(node_gate.get(k, False) and not is_s3),
                "is_crossing": bool(node_crossing.get(k, False)),
                "gate_delay_s": r1(0.0 if is_s3 else node_delay.get(k, 0.0)),
            }
        )

    edges_json: list[dict[str, Any]] = []
    for e in simplified_edges:
        if e["u"] not in key_to_idx or e["v"] not in key_to_idx:
            continue
        uid = key_to_idx[e["u"]]
        vid = key_to_idx[e["v"]]
        if uid == vid:
            continue
        pts = [[r1(p[0]), r1(p[1])] for p in e["points"]]
        pts[0] = [nodes_json[uid]["x"], nodes_json[uid]["y"]]
        pts[-1] = [nodes_json[vid]["x"], nodes_json[vid]["y"]]
        length_m = max(0.5, polyline_length([(p[0], p[1]) for p in pts]))
        edges_json.append(
            {
                "id": len(edges_json),
                "u": uid,
                "v": vid,
                "points": pts,
                "length_m": r1(length_m),
                "highway": e["highway"],
                "kind": e["kind"],
                "zone": e["zone"],
                "shade": r2(e["shade"]),
                "width_m": r1(e["width_m"]),
                "barrier_friction_s": r1(e["barrier_friction_s"]),
                "is_promenade": bool(e["is_promenade"]),
                "is_crossing": bool(e["is_crossing"]),
                "is_gate_link": bool(e["is_gate_link"]),
                "is_bridge": bool(e["is_bridge"]),
                "is_new_in_scenario": bool(e["is_new_in_scenario"]),
                "corridor_tag": e["corridor_tag"],
            }
        )

    def snap_node_id(x: float, y: float) -> int:
        d2 = (node_xy[:, 0] - x) ** 2 + (node_xy[:, 1] - y) ** 2
        return int(np.argmin(d2))

    # ------------------------------------------------------------------
    # Step 4: Snap Buildings & Portals to Final LCC
    # ------------------------------------------------------------------
    all_buildings = [dict(b) for b in osm_buildings] + infill_buildings
    for b in all_buildings:
        b["node_id"] = snap_node_id(b["centroid"][0], b["centroid"][1])

    portals_json: list[dict[str, Any]] = []
    for ps in PORTAL_SPECS:
        px, py = ps["x"], ps["y"]
        portals_json.append(
            {
                "id": ps["id"],
                "label": ps["label"],
                "origin_bucket": ps["origin_bucket"],
                "mode": ps["mode"],
                "x": r1(px),
                "y": r1(py),
                "lonlat": osm.xy_to_lonlat(px, py),
                "node_id": snap_node_id(px, py),
                "zone": classify_zone(px, py),
                "weight": ps["weight"],
            }
        )

    # ------------------------------------------------------------------
    # Step 5: Extract Real OSM POIs + Institutional Anchors + Scenario POIs
    # ------------------------------------------------------------------
    pois: list[dict[str, Any]] = []
    poi_seq = 1

    def add_poi(
        name: str,
        kind: str,
        x: float,
        y: float,
        open_hour: float,
        close_hour: float,
        capacity: int,
        shade: float,
        price_tier: str,
        is_infill: bool = False,
        custom_id: str | None = None,
    ):
        nonlocal poi_seq
        if not osm.in_bounds(x, y):
            return
        pid = custom_id or f"poi_{poi_seq:04d}"
        poi_seq += 1
        pois.append(
            {
                "id": pid,
                "name": name or kind.replace("_", " ").title(),
                "kind": kind,
                "x": r1(x),
                "y": r1(y),
                "node_id": snap_node_id(x, y),
                "zone": classify_zone(x, y),
                "open_hour": open_hour,
                "close_hour": close_hour,
                "capacity": capacity,
                "shade": r2(shade),
                "price_tier": price_tier,
                "is_infill": is_infill,
            }
        )

    bus_stop_pts: list[tuple[float, float]] = []
    seen_named_poi: set[tuple[str, int, int]] = set()

    for el in list(osm.nodes.values()) + list(osm.ways.values()):
        t = el.get("tags") or {}
        if el["type"] == "node":
            x, y = osm.proj(el["lat"], el["lon"])
        else:
            pts = osm.way_pts(el["id"])
            if not pts:
                continue
            _, (x, y) = poly_area_centroid(pts)
        if not osm.in_bounds(x, y):
            continue

        nm = t.get("name:en") or t.get("name") or ""
        am = (t.get("amenity") or "").lower()
        sh = (t.get("shop") or "").lower()
        hw = (t.get("highway") or "").lower()
        rl = (t.get("railway") or "").lower()
        ls = (t.get("leisure") or "").lower()

        dedup_key = (am or sh or rl or ls, int(x // 18), int(y // 18))
        if rl == "station":
            add_poi(nm or "Beer-Sheva North – University Station", "train_station", x, y, 5.0, 24.0, 600, 0.72, "free")
        elif am == "cafe":
            if dedup_key not in seen_named_poi:
                seen_named_poi.add(dedup_key)
                add_poi(nm or "District Cafe", "cafe", x, y, 7.0, 22.0, 45, 0.72, "mid")
        elif am in ("restaurant", "fast_food", "bar", "pub"):
            if dedup_key not in seen_named_poi:
                seen_named_poi.add(dedup_key)
                oh = 11.0 if am != "bar" else 17.0
                ch = 23.5 if am in ("bar", "pub") else 22.5
                ptier = "low" if am == "fast_food" else "mid"
                add_poi(nm or "Local Restaurant", "restaurant", x, y, oh, ch, 60, 0.65, ptier)
        elif sh == "supermarket":
            if dedup_key not in seen_named_poi:
                seen_named_poi.add(dedup_key)
                add_poi(nm or "Supermarket", "supermarket", x, y, 7.0, 22.0, 90, 0.60, "low")
        elif sh in ("convenience", "bakery", "greengrocer", "kiosk", "stationery", "pastry", "florist", "wine"):
            if dedup_key not in seen_named_poi:
                seen_named_poi.add(dedup_key)
                add_poi(nm or f"{sh.title()} Shop", "shop", x, y, 7.5, 21.5, 35, 0.55, "low")
        elif am == "kindergarten":
            if dedup_key not in seen_named_poi:
                seen_named_poi.add(dedup_key)
                add_poi(nm or "Neighborhood Kindergarten", "kindergarten", x, y, 7.0, 17.0, 45, 0.74, "free")
        elif ls == "park" and nm:
            if dedup_key not in seen_named_poi:
                seen_named_poi.add(dedup_key)
                add_poi(nm, "shaded_plaza", x, y, 0.0, 24.0, 110, 0.78, "free")
        elif hw == "bus_stop":
            if not any(dist2d((x, y), bp) < 55.0 for bp in bus_stop_pts):
                bus_stop_pts.append((x, y))
                add_poi(nm or "Bus Stop", "bus_stop", x, y, 5.0, 24.0, 50, 0.45, "free")

    def add_building_anchors(cat: str, poi_kind: str, limit: int, oh: float, ch: float, cap: int, shade: float, ptier: str, min_sep: float):
        cands = [b for b in osm_buildings if b["category"] == cat]
        cands.sort(key=lambda b: b["area_m2"], reverse=True)
        chosen_pts: list[tuple[float, float]] = []
        for b in cands:
            if len(chosen_pts) >= limit:
                break
            cx, cy = b["centroid"]
            if any(dist2d((cx, cy), p) < min_sep for p in chosen_pts):
                continue
            chosen_pts.append((cx, cy))
            add_poi(b["name"] or f"{poi_kind.replace('_', ' ').title()} ({b['zone']})", poi_kind, cx, cy, oh, ch, cap, shade, ptier)

    add_building_anchors("bgu_academic", "campus_building", 18, 7.0, 22.0, 180, 0.68, "free", 55.0)
    add_building_anchors("bgu_student_center", "cafeteria", 3, 7.5, 20.5, 130, 0.78, "low", 40.0)
    add_building_anchors("soroka_hospital", "hospital_entrance", 12, 0.0, 24.0, 160, 0.62, "free", 65.0)
    add_building_anchors("gavyam_tech", "tech_office", 10, 7.0, 21.0, 220, 0.64, "free", 55.0)
    add_building_anchors("dormitory", "dormitory", 12, 0.0, 24.0, 120, 0.65, "free", 35.0)

    add_poi("BGU Student Center Cafeteria", "cafeteria", 785.0, 748.0, 7.5, 20.0, 160, 0.78, "low")
    add_poi("Soroka Central Hospital Cafeteria", "cafeteria", 790.0, 410.0, 6.0, 22.0, 140, 0.72, "low")
    add_poi("Soroka Outpatient Coffee & Bistro", "cafe", 725.0, 520.0, 6.5, 20.0, 55, 0.65, "mid")
    add_poi("Gav-Yam Building 1 Food Court", "cafeteria", 1682.0, 866.0, 7.5, 19.0, 140, 0.74, "mid")
    add_poi("Gav-Yam Building 3 Cafe", "cafe", 1956.0, 900.0, 7.5, 18.5, 50, 0.70, "mid")

    nbhd_res = [b for b in osm_buildings if b["category"] == "residential" and b["zone"] == "neighborhood_b"]
    other_res = [b for b in osm_buildings if b["category"] == "residential" and b["zone"] != "neighborhood_b"]
    for group, lim, sep in ((nbhd_res, 24, 65.0), (other_res, 16, 120.0)):
        group.sort(key=lambda b: b["area_m2"], reverse=True)
        picked: list[tuple[float, float]] = []
        for b in group:
            if len(picked) >= lim:
                break
            cx, cy = b["centroid"]
            if any(dist2d((cx, cy), p) < sep for p in picked):
                continue
            picked.append((cx, cy))
            add_poi(b["name"] or f"Residential Block ({b['zone']})", "housing", cx, cy, 0.0, 24.0, 100, 0.55, "free")

    for p in promenade_pois:
        p["node_id"] = snap_node_id(p["x"], p["y"])
        pois.append(p)
    for p in infill_pois:
        p["node_id"] = snap_node_id(p["x"], p["y"])
        pois.append(p)

    # ------------------------------------------------------------------
    # Step 6: Landmarks (with exact [lon, lat] for MapLibre GL JS)
    # ------------------------------------------------------------------
    raw_landmarks = [
        ("lm_bgu_campus", "BGU Marcus Campus", 840.0, 835.0, "bgu_campus", "campus"),
        ("lm_soroka", "Soroka Medical Center", 795.0, 345.0, "soroka_hospital", "hospital"),
        (
            "lm_ben_gurion_blvd",
            "David Ben-Gurion Blvd" if is_s1 else "Ben-Gurion Pedestrian Promenade",
            830.0,
            603.8,
            "ben_gurion_blvd",
            "boulevard",
        ),
        ("lm_mexico_bridge", "Mexico Bridge", 1228.0, 777.8, "bgu_campus", "bridge"),
        ("lm_double_helix", "Double Helix Bridge", 1529.6, 791.3, "train_station", "bridge"),
        ("lm_hahaskala_bridge", "HaHaskala Bridge", 795.4, 1428.1, "district_surround", "bridge"),
        ("lm_train_station", "Beer-Sheva North Station", 1512.6, 709.1, "train_station", "station"),
        ("lm_gavyam", "Gav-Yam Tech Park", 1845.0, 920.0, "gavyam_tech", "tech_park"),
        ("lm_neighborhood_b", "Neighborhood B & D", 270.0, 540.0, "neighborhood_b", "neighborhood"),
        ("lm_ringelblum", "Ringelblum Student St.", 555.0, 1275.0, "neighborhood_b", "neighborhood"),
        (
            "lm_north_open",
            "Northern Innovation Open Lands" if not is_s3 else "Railside Commons Mixed-Use",
            1480.0,
            935.0,
            "north_innovation_open",
            "infill_hub" if is_s3 else "plaza",
        ),
    ]
    if is_s3:
        raw_landmarks.extend(
            [
                ("lm_s3_north_hub", "BGU Northern Campus (Chyutin)", 1110.0, 1230.0, "north_innovation_open", "infill_hub"),
                ("lm_s3_station_hub", "Station South TOD Hub", 1562.0, 574.0, "train_station", "infill_hub"),
                ("lm_s3_gavyam_towers", "Gav-Yam Innovation Towers", 1845.0, 795.0, "gavyam_tech", "infill_hub"),
                ("lm_s3_east_district", "Eastern Innovation District", 2255.0, 745.0, "gavyam_tech", "infill_hub"),
            ]
        )

    landmarks = [
        {
            "id": lid,
            "label": lbl,
            "x": r1(lx),
            "y": r1(ly),
            "lonlat": osm.xy_to_lonlat(lx, ly),
            "zone": lz,
            "kind": lk,
        }
        for lid, lbl, lx, ly, lz, lk in raw_landmarks
    ]

    # ------------------------------------------------------------------
    # Step 7: Summary Stats & World Assembly (SCHEMA.md v2.0)
    # ------------------------------------------------------------------
    bgu_soroka_crossings = sum(1 for e in edges_json if e["corridor_tag"] == "bgu_soroka_crossing")
    rail_crossings = sum(1 for e in edges_json if e["corridor_tag"] == "rail_crossing")
    barriers_active = sum(1 for b in barriers_json if b["active"])

    s_lat, w_lon, n_lat, e_lon = osm.bbox
    meta = {
        "schema_version": "2.0",
        "scenario_id": scenario_id,
        "label": SCENARIO_META[scenario_id]["label"],
        "subtitle": SCENARIO_META[scenario_id]["subtitle"],
        "bbox": osm.bbox,
        "lat0": osm.lat0,
        "lon0": osm.lon0,
        "width_m": osm.width_m,
        "height_m": osm.height_m,
        "meters_per_deg_lat": round(osm.m_lat, 2),
        "meters_per_deg_lon": round(osm.m_lon, 2),
        "projection": {
            "crs": "local_equirectangular_wgs84",
            "lat0": osm.lat0,
            "lon0": osm.lon0,
            "meters_per_deg_lat": round(osm.m_lat, 2),
            "meters_per_deg_lon": round(osm.m_lon, 2),
            "center_lonlat": [round((w_lon + e_lon) * 0.5, 6), round((s_lat + n_lat) * 0.5, 6)],
            "bounds_lonlat": [[w_lon, s_lat], [e_lon, n_lat]],
        },
        "stats": {
            "nodes": len(nodes_json),
            "edges": len(edges_json),
            "buildings": len(all_buildings),
            "pois": len(pois),
            "portals": len(portals_json),
            "barriers_active": barriers_active,
            "interventions": len(interventions),
            "bgu_soroka_crossings": bgu_soroka_crossings,
            "rail_crossings": rail_crossings,
            "infill_buildings": len(infill_buildings),
            "infill_pois": len(infill_pois),
        },
    }

    return {
        "meta": meta,
        "zones": zones,
        "landmarks": landmarks,
        "portals": portals_json,
        "buildings": all_buildings,
        "barriers": barriers_json,
        "interventions": interventions,
        "nodes": nodes_json,
        "edges": edges_json,
        "pois": pois,
    }


# ---------------------------------------------------------------------------
# Extended Surrounding Beer Sheva 3D Context & Official Innovation District Boundary (V7)
# ---------------------------------------------------------------------------


def extract_official_innovation_district_boundary(osm_core: OsmData) -> list[list[float]]:
    """Project ALL 96 exact vertices of official OSM Way 789808035 ('Be'er Sheva Innovation District',
    2,596.2 dunams) verbatim into local metric (x, y) coordinates — unclipped, preserving full extent
    (x=[346.2, 2880.0], y=[-85.5, 1797.9]).
    """
    raw_pts = osm_core.way_pts(OSM_WAY_INNOVATION_DISTRICT)
    boundary = [[r1(p[0]), r1(p[1])] for p in raw_pts]
    assert len(boundary) == 96, f"Expected 96 exact vertices for Way {OSM_WAY_INNOVATION_DISTRICT}, got {len(boundary)}"
    assert boundary[0] == boundary[-1], "Expected Way 789808035 to be a closed ring"
    return boundary


def build_context_surroundings(
    osm_core: OsmData,
    baseline_world: dict[str, Any],
    context_osm_path: Path = RAW_CONTEXT_OSM_PATH,
    out_path: Path = CONTEXT_OUT_PATH,
) -> dict[str, Any]:
    """Extract all surrounding Beer Sheva OSM buildings outside core `world_baseline.json`
    into `data/context_surroundings.json` using our exact local metric projection, plus
    the closed `innovation_district_boundary` polygon.
    """
    ctx_raw = json.loads(context_osm_path.read_text(encoding="utf-8"))
    ctx_nodes: dict[int, dict[str, Any]] = {}
    ctx_ways: dict[int, dict[str, Any]] = {}
    ctx_rels: list[dict[str, Any]] = []
    for el in ctx_raw.get("elements", []):
        t = el.get("type")
        if t == "node":
            ctx_nodes[el["id"]] = el
        elif t == "way":
            ctx_ways[el["id"]] = el
        elif t == "relation":
            ctx_rels.append(el)

    core_osm_ids = {b["osm_id"] for b in baseline_world["buildings"] if b.get("osm_id") is not None}
    # Spatial hash of core centroids so multipolygon/way duplicates at the core edge are also skipped
    core_grid: dict[tuple[int, int], list[tuple[float, float]]] = defaultdict(list)
    for b in baseline_world["buildings"]:
        cx, cy = float(b["centroid"][0]), float(b["centroid"][1])
        core_grid[(int(cx // 12), int(cy // 12))].append((cx, cy))

    def near_core_building(cx: float, cy: float) -> bool:
        if not (-10.0 <= cx <= osm_core.width_m + 10.0 and -10.0 <= cy <= osm_core.height_m + 10.0):
            return False
        gx, gy = int(cx // 12), int(cy // 12)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for bx, by in core_grid.get((gx + dx, gy + dy), ()):
                    if (cx - bx) ** 2 + (cy - by) ** 2 < 49.0:
                        return True
        return False

    def ctx_way_pts(wid: int) -> list[tuple[float, float]]:
        way = ctx_ways.get(wid)
        if not way:
            return []
        pts: list[tuple[float, float]] = []
        for nid in way.get("nodes", []):
            nd = ctx_nodes.get(nid)
            if nd is not None:
                pts.append(osm_core.proj(nd["lat"], nd["lon"]))
        return pts

    def ctx_category(tags: dict[str, str], area: float) -> str:
        btag = (tags.get("building") or "").lower()
        if btag in ("apartments", "residential", "detached", "house", "semidetached_house", "terrace"):
            return "residential"
        if btag in ("commercial", "retail", "supermarket", "office", "industrial", "warehouse"):
            return "commercial"
        if btag in ("school", "university", "college", "public", "civic"):
            return "other"
        if btag == "kindergarten":
            return "kindergarten"
        return "residential" if area < 1800.0 else "commercial"

    context_buildings: list[dict[str, Any]] = []
    seen_way_ids: set[int] = set()

    def add_ctx_building(osm_id: int, tags: dict[str, str], pts: list[tuple[float, float]]):
        if osm_id in core_osm_ids:
            return
        ring = clean_ring(pts)
        if len(ring) < 3:
            return
        area, (cx, cy) = poly_area_centroid(ring)
        if area < 16.0 or near_core_building(cx, cy):
            return
        cat = ctx_category(tags, area)
        hm, lvl, hsrc = derive_osm_building_height(osm_id, tags, cat, "district_surround", area)
        context_buildings.append(
            {
                "id": f"ctx_{osm_id}",
                "osm_id": osm_id,
                "category": cat,
                "footprint": [[r1(p[0]), r1(p[1])] for p in ring],
                "centroid": [r1(cx), r1(cy)],
                "area_m2": r1(area),
                "height_m": hm,
                "levels": lvl,
                "height_source": hsrc,
            }
        )

    for rel in ctx_rels:
        tags = rel.get("tags") or {}
        if "building" not in tags:
            continue
        for mem in rel.get("members", []):
            if mem.get("type") == "way" and mem.get("role", "outer") == "outer":
                wid = mem["ref"]
                seen_way_ids.add(wid)
                if wid in core_osm_ids:
                    continue
                pts = ctx_way_pts(wid)
                if len(pts) >= 3:
                    add_ctx_building(rel["id"], tags, pts)

    for wid, way in ctx_ways.items():
        if wid in seen_way_ids or wid in core_osm_ids:
            continue
        tags = way.get("tags") or {}
        if "building" not in tags:
            continue
        pts = ctx_way_pts(wid)
        if len(pts) >= 3:
            add_ctx_building(wid, tags, pts)

    district_boundary = extract_official_innovation_district_boundary(osm_core)
    payload = {
        "schema_version": "6.0",
        "meta": {
            "bbox_core": osm_core.bbox,
            "bbox_context": [31.2460, 34.7810, 31.2810, 34.8310],
            "lat0": osm_core.lat0,
            "lon0": osm_core.lon0,
            "meters_per_deg_lat": round(osm_core.m_lat, 2),
            "meters_per_deg_lon": round(osm_core.m_lon, 2),
            "width_m": osm_core.width_m,
            "height_m": osm_core.height_m,
            "context_building_count": len(context_buildings),
            "innovation_district_osm_way_id": OSM_WAY_INNOVATION_DISTRICT,
            "innovation_district_vertices": len(district_boundary),
        },
        "innovation_district_boundary": district_boundary,
        "context_buildings": context_buildings,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(
        f"[build_world v7] context_surroundings -> {out_path.name} ({size_mb:.2f} MB) "
        f"context_buildings={len(context_buildings)}, boundary_pts={len(district_boundary)} (Way {OSM_WAY_INNOVATION_DISTRICT})",
        flush=True,
    )
    return payload


# ---------------------------------------------------------------------------
# Self-Verification Suite (SCHEMA.md v2.0 Section 6 + GEO_RESEARCH.md + V6)
# ---------------------------------------------------------------------------

def verify_worlds(worlds: dict[str, dict[str, Any]], osm: OsmData) -> None:
    valid_hsrc = {"osm_height", "osm_levels", "zone_default", "infill_plan"}

    # Precompute pedestrian bridge segments for strict S3 bridge-clearance check
    major_bridge_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    path_bridge_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for wid in OSM_WAYS_DOUBLE_HELIX_GROUP | {OSM_WAY_MEXICO_BRIDGE} | OSM_WAYS_HAHASKALA_GROUP:
        pts = osm.way_pts(wid)
        for a, b in zip(pts, pts[1:]):
            major_bridge_segs.append((a, b))
    for a, b in zip(osm.way_pts(135898299), osm.way_pts(135898299)[1:]):
        path_bridge_segs.append((a, b))

    for sid, w in worlds.items():
        nodes = w["nodes"]
        edges = w["edges"]
        buildings = w["buildings"]
        pois = w["pois"]
        portals = w["portals"]
        W = w["meta"]["width_m"]
        H = w["meta"]["height_m"]

        assert w["meta"]["schema_version"] == "2.0"
        assert "projection" in w["meta"]
        assert len(buildings) > 800, f"{sid}: expected >800 buildings, got {len(buildings)}"
        assert len(edges) > 500, f"{sid}: expected >500 edges, got {len(edges)}"
        assert len(portals) >= 8, f"{sid}: expected >=8 portals, got {len(portals)}"

        # Dense IDs & single connected component
        for i, n in enumerate(nodes):
            assert n["id"] == i, f"{sid}: node id mismatch at {i}"
        adj: list[list[int]] = [[] for _ in range(len(nodes))]
        for j, e in enumerate(edges):
            assert e["id"] == j, f"{sid}: edge id mismatch at {j}"
            u, v = e["u"], e["v"]
            assert 0 <= u < len(nodes) and 0 <= v < len(nodes) and u != v
            assert e["length_m"] > 0
            if e["is_new_in_scenario"] and not e["is_bridge"]:
                assert e["length_m"] <= 80.0, f"{sid}: synthetic non-bridge edge {j} too long ({e['length_m']}m)"
            adj[u].append(v)
            adj[v].append(u)

        seen = [False] * len(nodes)
        q = deque([0])
        seen[0] = True
        cnt = 0
        while q:
            cur = q.popleft()
            cnt += 1
            for nb in adj[cur]:
                if not seen[nb]:
                    seen[nb] = True
                    q.append(nb)
        assert cnt == len(nodes), f"{sid}: graph disconnected ({cnt}/{len(nodes)} in LCC)"

        # Building snapping & 3D extrusion heights
        for b in buildings:
            assert 0 <= b["node_id"] < len(nodes), f"{sid}: invalid building node_id"
            assert b["height_m"] > 0, f"{sid}: invalid height_m on {b['id']}"
            assert b["levels"] >= 1, f"{sid}: invalid levels on {b['id']}"
            assert b["height_source"] in valid_hsrc, f"{sid}: invalid height_source on {b['id']}"

        # POI & portal snapping
        for p in pois:
            assert 0 <= p["node_id"] < len(nodes), f"{sid}: invalid poi node_id"
        origin_buckets_seen = set()
        for pt in portals:
            assert 0 <= pt["node_id"] < len(nodes), f"{sid}: invalid portal node_id"
            assert 0 <= pt["x"] <= W and 0 <= pt["y"] <= H
            origin_buckets_seen.add(pt["origin_bucket"])
        assert origin_buckets_seen == {"center_israel_train", "greater_beersheba_commuter", "adjacent_neighborhood_b"}

        for lm in w["landmarks"]:
            assert 0 <= lm["x"] <= W and 0 <= lm["y"] <= H, f"{sid}: landmark out of bbox: {lm}"
            assert "lonlat" in lm and len(lm["lonlat"]) == 2

        for zid in (
            "bgu_campus",
            "soroka_hospital",
            "gavyam_tech",
            "train_station",
            "neighborhood_b",
            "ben_gurion_blvd",
            "north_innovation_open",
        ):
            assert zid in w["zones"], f"{sid}: missing zone {zid}"

        # Verify ZERO synthetic edges intersect ANY building polygon!
        bpolys = [(poly_bbox([(p[0], p[1]) for p in b["footprint"]]), [(p[0], p[1]) for p in b["footprint"]], b["id"]) for b in buildings]
        for e in edges:
            if not e["is_new_in_scenario"]:
                continue
            for a_pt, b_pt in zip(e["points"], e["points"][1:]):
                a = (a_pt[0], a_pt[1])
                b = (b_pt[0], b_pt[1])
                sbb = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
                for pbb, poly, bid in bpolys:
                    if sbb[2] < pbb[0] or pbb[2] < sbb[0] or sbb[3] < pbb[1] or pbb[3] < sbb[1]:
                        continue
                    for k in range(len(poly)):
                        assert not seg_intersects(a, b, poly[k], poly[(k + 1) % len(poly)]), (
                            f"{sid}: new edge {e['id']} ({e['kind']}) intersects building {bid}"
                        )

    # Scenario monotonicity checks
    s1 = worlds["baseline"]["meta"]["stats"]
    s2 = worlds["open_boulevard"]["meta"]["stats"]
    s3 = worlds["connected_mixed_use"]["meta"]["stats"]

    assert s1["bgu_soroka_crossings"] == 2, f"baseline bgu_soroka_crossings={s1['bgu_soroka_crossings']}"
    assert s2["bgu_soroka_crossings"] >= 10, f"open_boulevard bgu_soroka_crossings={s2['bgu_soroka_crossings']}"
    assert s3["bgu_soroka_crossings"] >= 10, f"connected_mixed_use bgu_soroka_crossings={s3['bgu_soroka_crossings']}"
    assert s1["rail_crossings"] == 1 and s2["rail_crossings"] == 1
    assert s3["rail_crossings"] >= 5, f"S3 rail_crossings={s3['rail_crossings']}"
    assert s1["infill_buildings"] == 0 and s2["infill_buildings"] == 0
    assert s3["infill_buildings"] >= 100, f"V6 S3 infill_buildings={s3['infill_buildings']} (expected >= 100)"
    assert s3["infill_pois"] >= 140, f"V6 S3 infill_pois={s3['infill_pois']} (expected >= 140)"

    # Strict non-overlap verification for S3 infill vs OSM buildings, self, protected parks/schools, AND pedestrian bridges!
    s3_osm = [b for b in worlds["connected_mixed_use"]["buildings"] if not b["is_infill"]]
    s3_inf = [b for b in worlds["connected_mixed_use"]["buildings"] if b["is_infill"]]
    osm_polys = [(poly_bbox([(p[0], p[1]) for p in b["footprint"]]), [(p[0], p[1]) for p in b["footprint"]]) for b in s3_osm]
    inf_polys = [(poly_bbox([(p[0], p[1]) for p in b["footprint"]]), [(p[0], p[1]) for p in b["footprint"]], b["id"]) for b in s3_inf]
    protected_polys = []
    for wid in OSM_WAYS_PROTECTED_PARKS | OSM_WAYS_EXCLUDED_SCHOOLS | OSM_WAYS_MILITARY_EXCLUDED:
        ppts = clean_ring(osm.way_pts(wid))
        if len(ppts) >= 3:
            protected_polys.append((poly_bbox(ppts), ppts, wid))

    for idx_i, (ibb, ip, iid) in enumerate(inf_polys):
        for obb, op in osm_polys:
            if ibb[2] < obb[0] or obb[2] < ibb[0] or ibb[3] < obb[1] or obb[3] < ibb[1]:
                continue
            assert poly_min_dist(ip, op) > 0.0, f"Infill {iid} overlaps an existing OSM building!"
        for pbb, pp, pwid in protected_polys:
            if ibb[2] < pbb[0] or pbb[2] < ibb[0] or ibb[3] < pbb[1] or pbb[3] < ibb[1]:
                continue
            assert poly_min_dist(ip, pp) > 0.0, f"Infill {iid} overlaps protected park/school/military Way {pwid}!"
        for idx_j in range(idx_i + 1, len(inf_polys)):
            jbb, jp, jid = inf_polys[idx_j]
            if ibb[2] < jbb[0] or jbb[2] < ibb[0] or ibb[3] < jbb[1] or jbb[3] < ibb[1]:
                continue
            assert poly_min_dist(ip, jp) > 0.0, f"Infill {iid} overlaps infill {jid}!"
        for a, b in major_bridge_segs:
            for k in range(len(ip)):
                assert seg_to_seg_dist(ip[k], ip[(k + 1) % len(ip)], a, b) >= 18.0, (
                    f"Infill {iid} too close to major pedestrian bridge!"
                )
        for a, b in path_bridge_segs:
            for k in range(len(ip)):
                assert seg_to_seg_dist(ip[k], ip[(k + 1) % len(ip)], a, b) >= 7.5, (
                    f"Infill {iid} too close to Mexico Bridge walkway!"
                )

    def mean_bg_friction(w):
        vals = [e["barrier_friction_s"] for e in w["edges"] if e["corridor_tag"] == "bgu_soroka_crossing"]
        return sum(vals) / max(1, len(vals))

    assert mean_bg_friction(worlds["baseline"]) >= 45.0
    assert mean_bg_friction(worlds["open_boulevard"]) == 0.0
    assert mean_bg_friction(worlds["connected_mixed_use"]) == 0.0


def main() -> int:
    parser = argparse.ArgumentParser(description="Build Beer Sheva Innovation District worlds & extended context from OSM.")
    parser.add_argument("--raw", type=Path, default=RAW_OSM_PATH, help="Input osm_raw.json")
    parser.add_argument("--context-raw", type=Path, default=RAW_CONTEXT_OSM_PATH, help="Input extended osm_context.json")
    parser.add_argument("--out-dir", type=Path, default=DATA_DIR, help="Output directory")
    parser.add_argument(
        "--scenarios",
        type=str,
        default="all",
        help="Comma-separated scenario IDs to rebuild (e.g. 'connected_mixed_use') or 'all'",
    )
    parser.add_argument("--skip-context", action="store_true", help="Skip generating context_surroundings.json")
    args = parser.parse_args()

    raw = json.loads(args.raw.read_text(encoding="utf-8"))
    osm = OsmData(raw)

    all_sids = ("baseline", "open_boulevard", "connected_mixed_use")
    if args.scenarios.strip().lower() == "all":
        to_build = set(all_sids)
    else:
        to_build = {s.strip() for s in args.scenarios.split(",") if s.strip()}

    worlds: dict[str, dict[str, Any]] = {}
    args.out_dir.mkdir(parents=True, exist_ok=True)

    for sid in all_sids:
        out_path = args.out_dir / f"world_{sid}.json"
        if sid in to_build:
            world = build_scenario_world(osm, sid)
            worlds[sid] = world
            out_path.write_text(json.dumps(world, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            size_mb = out_path.stat().st_size / (1024 * 1024)
            st = world["meta"]["stats"]
            print(f"[build_world v6] {sid:20s} -> {out_path.name} ({size_mb:.2f} MB) stats={st}", flush=True)
        else:
            worlds[sid] = json.loads(out_path.read_text(encoding="utf-8"))
            print(f"[build_world v6] {sid:20s} -> preserved untouched ({out_path.name})", flush=True)

    verify_worlds(worlds, osm)
    print("[build_world v6] ALL SCHEMA, 3D HEIGHT, HIGH-RISE, BRIDGE CLEARANCE & GEOMETRY INVARIANTS PASSED!", flush=True)

    if not args.skip_context and args.context_raw.exists():
        build_context_surroundings(
            osm_core=osm,
            baseline_world=worlds["baseline"],
            context_osm_path=args.context_raw,
            out_path=args.out_dir / "context_surroundings.json",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
