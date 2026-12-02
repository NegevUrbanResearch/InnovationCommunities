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
OSM_WAYS_HANANI = {85649343, 150146893, 165048828, 165048829, 165053328, 362089701, 362089705, 362090328, 362090329}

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
    arterial_road_segs: list[tuple[tuple[float, float], tuple[float, float]]] | None = None,
    minor_road_segs: list[tuple[tuple[float, float], tuple[float, float]]] | None = None,
    prom_poly: list[tuple[float, float]] | None = None,
    prom_walk_segs: list[tuple[tuple[float, float], tuple[float, float]]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[tuple[tuple[float, float], tuple[float, float], float, str]]]:
    """Generate V8 Rev 2 Desert Courtyard ('Kasbah / Rug') zero-lot infill,
    preserved Chyutin Z1 North Campus, N1-N9 redeveloped quarters, Ben-Gurion Blvd
    double-sided permeable edge housing, 55 m railway acoustic buffer, and 8 pocket parks.
    """
    existing_polys: list[tuple[tuple[float, float, float, float], list[tuple[float, float]]]] = []
    for b in osm_buildings:
        pts = [(p[0], p[1]) for p in b["footprint"]]
        existing_polys.append((poly_bbox(pts), pts))

    if arterial_road_segs is None:
        arterial_road_segs = []
    if minor_road_segs is None:
        minor_road_segs = list(road_clearance_segs)
    if prom_poly is None:
        prom_poly = [
            (462.4, 602.0), (528.5, 601.5), (696.4, 595.5), (872.9, 589.5),
            (992.6, 585.5), (1154.6, 581.5), (1187.0, 581.0), (1187.3, 608.5),
            (1147.1, 609.0), (993.0, 612.5), (724.5, 622.0), (697.0, 623.0), (462.5, 627.5),
        ]
    prom_bb = poly_bbox(prom_poly)

    def _bbox_ov(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 0.0) -> bool:
        return not (a[2] + pad < b[0] or b[2] + pad < a[0] or a[3] + pad < b[1] or b[3] + pad < a[1])

    def _validate_polygons_overlap(pa: list[tuple[float, float]], pb: list[tuple[float, float]]) -> bool:
        """Exact replica of validate.py:polygons_overlap (including vertex-average centroid check!)."""
        na, nb = len(pa), len(pb)
        if na < 3 or nb < 3:
            return False
        cax = sum(p[0] for p in pa) / na
        cay = sum(p[1] for p in pa) / na
        cbx = sum(p[0] for p in pb) / nb
        cby = sum(p[1] for p in pb) / nb
        if point_in_poly(cax, cay, pb) or point_in_poly(cbx, cby, pa):
            return True
        for p in pa:
            if point_in_poly(p[0] + (cax - p[0]) * 0.02, p[1] + (cay - p[1]) * 0.02, pb):
                return True
        for p in pb:
            if point_in_poly(p[0] + (cbx - p[0]) * 0.02, p[1] + (cby - p[1]) * 0.02, pa):
                return True
        for i in range(na):
            a0, a1 = pa[i], pa[(i + 1) % na]
            for j in range(nb):
                if seg_intersects(a0, a1, pb[j], pb[(j + 1) % nb]):
                    return True
        return False

    def _poly_is_simple(poly: list[tuple[float, float]]) -> bool:
        n = len(poly)
        if n < 3:
            return False
        area, _ = poly_area_centroid(poly)
        if area < 15.0:
            return False
        for i in range(n):
            a0, a1 = poly[i], poly[(i + 1) % n]
            for j in range(i + 2, n):
                if i == 0 and j == n - 1:
                    continue
                if seg_intersects(a0, a1, poly[j], poly[(j + 1) % n]):
                    return False
        return True

    def _poly_inside(poly: list[tuple[float, float]], boundary: list[tuple[float, float]]) -> bool:
        n = len(poly)
        for i in range(n):
            p, q = poly[i], poly[(i + 1) % n]
            if not point_in_poly(p[0], p[1], boundary):
                return False
            if not point_in_poly((p[0] + q[0]) * 0.5, (p[1] + q[1]) * 0.5, boundary):
                return False
        return True

    def _poly_min_dist_exact(pa: list[tuple[float, float]], pb: list[tuple[float, float]]) -> float:
        na, nb = len(pa), len(pb)
        for i in range(na):
            p, q = pa[i], pa[(i + 1) % na]
            if point_in_poly(p[0], p[1], pb) or point_in_poly((p[0] + q[0]) * 0.5, (p[1] + q[1]) * 0.5, pb):
                return 0.0
        for j in range(nb):
            p, q = pb[j], pb[(j + 1) % nb]
            if point_in_poly(p[0], p[1], pa) or point_in_poly((p[0] + q[0]) * 0.5, (p[1] + q[1]) * 0.5, pa):
                return 0.0
        best = float("inf")
        for i in range(na):
            a0, a1 = pa[i], pa[(i + 1) % na]
            for j in range(nb):
                d = seg_to_seg_dist(a0, a1, pb[j], pb[(j + 1) % nb])
                if d == 0.0:
                    return 0.0
                if d < best:
                    best = d
        return best

    def _segs_clearance_ok(
        poly: list[tuple[float, float]],
        bb: tuple[float, float, float, float],
        segs: list[tuple[tuple[float, float], tuple[float, float]]],
        min_d: float,
    ) -> bool:
        n = len(poly)
        for a, b in segs:
            sbb = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
            if not _bbox_ov(bb, sbb, min_d):
                continue
            if point_in_poly(a[0], a[1], poly) or point_in_poly(b[0], b[1], poly):
                return False
            for k in range(n):
                if seg_to_seg_dist(poly[k], poly[(k + 1) % n], a, b) < min_d:
                    return False
        return True

    def _poly_min_dist_to_segs(
        poly: list[tuple[float, float]],
        bb: tuple[float, float, float, float],
        segs: list[tuple[tuple[float, float], tuple[float, float]]],
        max_pad: float = 130.0,
    ) -> float:
        n = len(poly)
        best = float("inf")
        for a, b in segs:
            sbb = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
            if not _bbox_ov(bb, sbb, min(best, max_pad)):
                continue
            if point_in_poly(a[0], a[1], poly) or point_in_poly(b[0], b[1], poly):
                return 0.0
            for k in range(n):
                d = seg_to_seg_dist(poly[k], poly[(k + 1) % n], a, b)
                if d == 0.0:
                    return 0.0
                if d < best:
                    best = d
        return best

    # 8 New Green Pocket Parks (user redlined green zones) -> registered before buildings so infill clears them by >= 3.0 m!
    pocket_park_specs = [
        ("int_park_pocket_01", "North Campus Green Spine Park", 1263.0, 1237.0, 195.0, 32.0, -25.0),
        ("int_park_pocket_02", "East Village Central Park", 2303.0, 1048.0, 82.0, 76.0, -28.5),
        ("int_park_pocket_03", "Railside Commons Pocket Park", 1585.0, 982.0, 74.0, 56.0, -28.5),
        ("int_park_pocket_04", "Gav-Yam Core Green Plaza", 1903.0, 783.0, 80.0, 62.0, -28.5),
        ("int_park_pocket_05", "East Innovation Desert Park", 2225.0, 762.0, 105.0, 88.0, -28.5),
        ("int_park_pocket_06", "Soroka East North Pocket Plaza", 1007.0, 421.0, 56.0, 42.0, 0.0),
        ("int_park_pocket_07", "Soroka West Rager Pocket Park", 516.0, 347.0, 84.0, 38.0, 0.0),
        ("int_park_pocket_08", "Soroka SE Diagonal Pocket Park", 1026.0, 312.0, 104.0, 46.0, -34.0),
    ]
    pocket_park_polys: list[tuple[tuple[float, float, float, float], list[tuple[float, float]]]] = []
    for _, _, pcx, pcy, pw_m, ph_m, pang in pocket_park_specs:
        pp = rect_footprint(pcx, pcy, pw_m, ph_m, pang)
        pocket_park_polys.append((poly_bbox(pp), pp))

    all_excluded = list(excluded_polys) + pocket_park_polys
    placed_polys: list[tuple[tuple[float, float, float, float], list[tuple[float, float]]]] = []

    def is_clear(
        poly: list[tuple[float, float]],
        parcel_poly: list[tuple[float, float]] | None = None,
        min_osm_m: float = 2.5,
        min_park_m: float = 3.0,
        min_rail_m: float = 5.5,
        min_major_bridge_m: float = 18.5,
        min_path_bridge_m: float = 8.0,
        min_new_bridge_m: float = 6.5,
        min_road_m: float = 2.2,
        min_arterial_m: float = 3.5,
        min_infill_m: float = 2.8,
        check_promenade: bool = True,
        check_roads: bool = True,
    ) -> bool:
        if not _poly_is_simple(poly):
            return False
        bb = poly_bbox(poly)
        if bb[0] < 12.0 or bb[1] < 12.0 or bb[2] > osm.width_m - 10.0 or bb[3] > osm.height_m - 12.0:
            return False
        if parcel_poly is not None and not _poly_inside(poly, parcel_poly):
            return False
        for ebb, epoly in all_excluded:
            if _bbox_ov(bb, ebb, min_park_m) and _poly_min_dist_exact(poly, epoly) < min_park_m:
                return False
        for ebb, epoly in existing_polys:
            if _bbox_ov(bb, ebb, min_osm_m) and (
                _poly_min_dist_exact(poly, epoly) < min_osm_m or _validate_polygons_overlap(poly, epoly)
            ):
                return False
        if not _segs_clearance_ok(poly, bb, all_rail_segs, min_rail_m):
            return False
        if check_promenade and _bbox_ov(bb, prom_bb, 1.5) and _poly_min_dist_exact(poly, prom_poly) < 1.5:
            return False
        if check_promenade and prom_walk_segs and not _segs_clearance_ok(poly, bb, prom_walk_segs, 1.8):
            return False
        if not _segs_clearance_ok(poly, bb, major_bridge_segs, min_major_bridge_m):
            return False
        if not _segs_clearance_ok(poly, bb, path_bridge_segs, min_path_bridge_m):
            return False
        if not _segs_clearance_ok(poly, bb, new_bridge_segs, min_new_bridge_m):
            return False
        if check_roads:
            if not _segs_clearance_ok(poly, bb, arterial_road_segs, min_arterial_m):
                return False
            if not _segs_clearance_ok(poly, bb, minor_road_segs, min_road_m):
                return False
        for pbb, ppoly in placed_polys:
            if _bbox_ov(bb, pbb, min_infill_m) and (
                _poly_min_dist_exact(poly, ppoly) < min_infill_m or _validate_polygons_overlap(poly, ppoly)
            ):
                return False
        return True

    def seg_hits_any_poly(a: tuple[float, float], b: tuple[float, float], polys_list, pad_m: float = 0.45) -> bool:
        sbb = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
        ra, rb = (r1(a[0]), r1(a[1])), (r1(b[0]), r1(b[1]))
        for pbb, poly in polys_list:
            if not _bbox_ov(sbb, pbb, pad_m):
                continue
            if point_in_poly(a[0], a[1], poly) or point_in_poly(b[0], b[1], poly):
                return True
            if point_in_poly(ra[0], ra[1], poly) or point_in_poly(rb[0], rb[1], poly):
                return True
            n = len(poly)
            for k in range(n):
                p0, p1 = poly[k], poly[(k + 1) % n]
                if seg_to_seg_dist(a, b, p0, p1) < pad_m or seg_intersects(ra, rb, p0, p1):
                    return True
        return False

    def to_world(cx: float, cy: float, angle_deg: float, local_pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
        rad = math.radians(angle_deg)
        ca, sa = math.cos(rad), math.sin(rad)
        return [(r1(cx + u * ca - v * sa), r1(cy + u * sa + v * ca)) for u, v in local_pts]

    def wing_c_left(w: float, d: float, t: float, gap: float) -> list[tuple[float, float]]:
        u0, u1 = -w * 0.5, -gap * 0.5
        v0, v1 = -d * 0.5, d * 0.5
        return [(u0, v0), (u1, v0), (u1, v0 + t), (u0 + t, v0 + t), (u0 + t, v1 - t), (u1, v1 - t), (u1, v1), (u0, v1)]

    def wing_c_right(w: float, d: float, t: float, gap: float) -> list[tuple[float, float]]:
        u0, u1 = gap * 0.5, w * 0.5
        v0, v1 = -d * 0.5, d * 0.5
        return [(u0, v0), (u1, v0), (u1, v1), (u0, v1), (u0, v1 - t), (u1 - t, v1 - t), (u1 - t, v0 + t), (u0, v0 + t)]

    def wing_u_south(w: float, d: float, t: float, gap: float) -> list[tuple[float, float]]:
        u0, u1 = -w * 0.5, w * 0.5
        v0, v1 = -d * 0.5, d * 0.5 - t - gap
        return [(u0, v0), (u1, v0), (u1, v1), (u1 - t, v1), (u1 - t, v0 + t), (u0 + t, v0 + t), (u0 + t, v1), (u0, v1)]

    def wing_u_north(w: float, d: float, t: float, gap: float) -> list[tuple[float, float]]:
        u0, u1 = -w * 0.5, w * 0.5
        v0, v1 = -d * 0.5 + t + gap, d * 0.5
        return [(u0, v0), (u0 + t, v0), (u0 + t, v1 - t), (u1 - t, v1 - t), (u1 - t, v0), (u1, v0), (u1, v1), (u0, v1)]

    def wing_bar_top(w: float, d: float, t: float) -> list[tuple[float, float]]:
        return [(-w * 0.5, d * 0.5 - t), (w * 0.5, d * 0.5 - t), (w * 0.5, d * 0.5), (-w * 0.5, d * 0.5)]

    def wing_bar_bot(w: float, d: float, t: float) -> list[tuple[float, float]]:
        return [(-w * 0.5, -d * 0.5), (w * 0.5, -d * 0.5), (w * 0.5, -d * 0.5 + t), (-w * 0.5, -d * 0.5 + t)]

    def wing_bar_left(w: float, d: float, t: float) -> list[tuple[float, float]]:
        return [(-w * 0.5, -d * 0.5), (-w * 0.5 + t, -d * 0.5), (-w * 0.5 + t, d * 0.5), (-w * 0.5, d * 0.5)]

    def wing_bar_right(w: float, d: float, t: float) -> list[tuple[float, float]]:
        return [(w * 0.5 - t, -d * 0.5), (w * 0.5, -d * 0.5), (w * 0.5, d * 0.5), (w * 0.5 - t, d * 0.5)]

    def wing_l_sw(w: float, d: float, t: float, gap: float) -> list[tuple[float, float]]:
        u0, u1 = -w * 0.5, w * 0.5 - t - gap
        v0, v1 = -d * 0.5, d * 0.5 - t - gap
        return [(u0, v0), (u1, v0), (u1, v0 + t), (u0 + t, v0 + t), (u0 + t, v1), (u0, v1)]

    def wing_l_ne(w: float, d: float, t: float, gap: float) -> list[tuple[float, float]]:
        u0, u1 = -w * 0.5 + t + gap, w * 0.5
        v0, v1 = -d * 0.5 + t + gap, d * 0.5
        return [(u0, v1 - t), (u1 - t, v1 - t), (u1 - t, v0), (u1, v0), (u1, v1), (u0, v1)]

    def wing_l_nw(w: float, d: float, t: float, gap: float) -> list[tuple[float, float]]:
        u0, u1 = -w * 0.5, w * 0.5 - gap * 0.5
        v0, v1 = -d * 0.5 + t + gap, d * 0.5
        return [(u0, v0), (u0 + t, v0), (u0 + t, v1 - t), (u1, v1 - t), (u1, v1), (u0, v1)]

    def wing_l_se(w: float, d: float, t: float, gap: float) -> list[tuple[float, float]]:
        u0, u1 = -w * 0.5 + gap * 0.5, w * 0.5
        v0, v1 = -d * 0.5, d * 0.5 - t - gap
        return [(u0, v0), (u1, v0), (u1, v1), (u1 - t, v1), (u1 - t, v0 + t), (u0, v0 + t)]

    def make_courtyard_wings(cx: float, cy: float, angle: float, w: float, d: float, t: float, gap: float, pattern: str) -> list[list[tuple[float, float]]]:
        if pattern == "double_c":
            l_wings = [wing_c_left(w, d, t, gap), wing_c_right(w, d, t, gap)]
        elif pattern == "u_south_bar":
            l_wings = [wing_u_south(w, d, t, gap), wing_bar_top(w, d, t)]
        elif pattern == "u_north_bar":
            l_wings = [wing_u_north(w, d, t, gap), wing_bar_bot(w, d, t)]
        elif pattern == "pinwheel_2l":
            l_wings = [wing_l_sw(w, d, t, gap), wing_l_ne(w, d, t, gap)]
        elif pattern == "split_l_c":
            l_wings = [wing_l_nw(w, d, t, gap), wing_l_se(w, d, t, gap)]
        elif pattern == "u_south_open":
            l_wings = [wing_u_south(w, d, t, 0.0)]
        elif pattern == "u_north_open":
            l_wings = [wing_u_north(w, d, t, 0.0)]
        elif pattern == "l_sw":
            l_wings = [wing_l_sw(w, d, t, 0.0)]
        elif pattern == "l_ne":
            l_wings = [wing_l_ne(w, d, t, 0.0)]
        elif pattern == "l_nw":
            l_wings = [wing_l_nw(w, d, t, 0.0)]
        elif pattern == "l_se":
            l_wings = [wing_l_se(w, d, t, 0.0)]
        else:
            l_wings = [wing_c_left(w, d, t, gap), wing_c_right(w, d, t, gap)]
        return [to_world(cx, cy, angle, lw) for lw in l_wings]

    infill_buildings: list[dict[str, Any]] = []
    infill_pois: list[dict[str, Any]] = []
    infill_interventions: list[dict[str, Any]] = []
    raw_walk_links: list[tuple[tuple[float, float], tuple[float, float], float, str]] = []

    b_counter = 1
    p_counter = 1

    poi_defaults = {
        "housing": (0.0, 24.0, 220, 0.78, "free"),
        "dormitory": (0.0, 24.0, 200, 0.80, "free"),
        "campus_building": (7.0, 22.0, 240, 0.82, "free"),
        "tech_office": (7.0, 21.0, 280, 0.78, "free"),
        "cafe": (6.5, 23.0, 60, 0.86, "mid"),
        "restaurant": (11.0, 23.5, 85, 0.84, "mid"),
        "supermarket": (7.0, 22.5, 110, 0.82, "low"),
        "shop": (8.0, 21.5, 50, 0.84, "mid"),
        "kindergarten": (7.0, 17.5, 55, 0.86, "free"),
        "shaded_plaza": (0.0, 24.0, 180, 0.91, "free"),
    }

    BGU_SIDE_ZONES = {
        "Z1_bgu_north_quarter", "Z8_rail_north_west", "Z9_rail_north_mid",
        "Z11a_rail_south_west", "Z11b_rail_south_mid", "N1_bgu_north_parking",
        "N3_bgu_east_parking", "N8_north_campus_ne", "N9_hanani_north_strip",
    }
    HOUSING_CATS = {"residential", "dormitory", "mixed_use_infill", "mixed_use_highrise"}

    def enforce_rail_buffer(zone_id: str, category: str, poly: list[tuple[float, float]]) -> str:
        bb = poly_bbox(poly)
        d_rail = _poly_min_dist_to_segs(poly, bb, all_rail_segs, max_pad=130.0)
        if d_rail < 55.0:
            return "bgu_academic" if zone_id in BGU_SIDE_ZONES else "office_tower"
        if d_rail < 85.0 and category == "kindergarten":
            return "mixed_use_infill"
        if category == "kindergarten":
            d_art = _poly_min_dist_to_segs(poly, bb, arterial_road_segs, max_pad=30.0)
            if d_art < 18.0:
                return "mixed_use_infill"
        return category

    def add_subdivided_link(pa: tuple[float, float], pb: tuple[float, float], shade: float, kind: str, max_seg_m: float = 55.0):
        d = dist2d(pa, pb)
        if d < 1.0:
            return
        steps = max(1, int(math.ceil(d / max_seg_m)))
        pts = [
            (r1(pa[0] + (pb[0] - pa[0]) * (i / steps)), r1(pa[1] + (pb[1] - pa[1]) * (i / steps)))
            for i in range(steps + 1)
        ]
        for q0, q1 in zip(pts, pts[1:]):
            if dist2d(q0, q1) >= 1.0:
                raw_walk_links.append((q0, q1, shade, kind))

    def emit_wing_and_pois(
        zone_id: str,
        b_cat: str,
        levels: int,
        poly: list[tuple[float, float]],
        b_label: str,
        enforce_buf: bool = True,
        floor_h: float = 3.5,
        is_highrise_override: bool | None = None,
    ):
        nonlocal b_counter, p_counter
        if enforce_buf:
            b_cat = enforce_rail_buffer(zone_id, b_cat, poly)
        if b_cat == "kindergarten":
            levels = min(levels, 2)
            hm = r1(4.8 + (b_counter % 3) * 0.8)
            is_hr = False
            podium_h = 0.0
        else:
            hm = r1(levels * floor_h)
            is_hr = bool(is_highrise_override) if is_highrise_override is not None else (levels >= 8)
            podium_h = r1(7.5) if is_hr else 0.0

        placed_polys.append((poly_bbox(poly), poly))
        area, (bcx, bcy) = poly_area_centroid(poly)
        zone = classify_zone(bcx, bcy)
        bid = f"b_infill_{b_counter:03d}"
        infill_buildings.append(
            {
                "id": bid,
                "osm_id": None,
                "name": f"{b_label} #{b_counter}",
                "category": b_cat,
                "zone": zone,
                "footprint": [[r1(x), r1(y)] for x, y in poly],
                "centroid": [r1(bcx), r1(bcy)],
                "area_m2": r1(area),
                "height_m": hm,
                "levels": int(levels),
                "height_source": "infill_plan",
                "is_highrise": is_hr,
                "podium_height_m": podium_h,
                "node_id": -1,
                "is_infill": True,
            }
        )
        cur_num = b_counter
        b_counter += 1

        # Pick POI coordinate on perimeter vertex/edge outside wing so POI stays clear and valid
        vx0, vy0 = poly[0]
        vx1, vy1 = poly[1]
        px_front = r1(max(12.0, min(osm.width_m - 12.0, (vx0 + vx1) * 0.5)))
        py_front = r1(max(12.0, min(osm.height_m - 12.0, (vy0 + vy1) * 0.5)))
        vx2, vy2 = poly[len(poly) // 2]
        px_back = r1(max(12.0, min(osm.width_m - 12.0, vx2)))
        py_back = r1(max(12.0, min(osm.height_m - 12.0, vy2)))

        def add_infill_poi(pname: str, pkind: str, px: float, py: float, cap_override: int | None = None):
            nonlocal p_counter
            oh, ch, cap, sh, pt = poi_defaults[pkind]
            infill_pois.append(
                {
                    "id": f"poi_infill_{p_counter:03d}",
                    "name": pname,
                    "kind": pkind,
                    "x": px,
                    "y": py,
                    "node_id": -1,
                    "zone": classify_zone(px, py),
                    "open_hour": oh,
                    "close_hour": ch,
                    "capacity": cap_override or cap,
                    "shade": sh,
                    "price_tier": pt,
                    "is_infill": True,
                }
            )
            p_counter += 1

        if b_cat == "kindergarten":
            add_infill_poi(f"{b_label} #{cur_num}", "kindergarten", px_front, py_front)
        elif b_cat == "dormitory":
            add_infill_poi(f"{b_label} #{cur_num}", "dormitory", px_front, py_front)
            if cur_num % 3 == 0:
                add_infill_poi(f"Dorm Courtyard Cafe #{cur_num}", "cafe", px_back, py_back)
        elif b_cat == "residential":
            add_infill_poi(f"{b_label} #{cur_num}", "housing", px_front, py_front)
            if cur_num % 4 == 0:
                add_infill_poi(f"Courtyard Corner Shop #{cur_num}", "shop", px_back, py_back)
        elif b_cat in ("mixed_use_infill", "mixed_use_highrise"):
            ground_cycle = ("cafe", "restaurant", "shop", "supermarket")
            gk = ground_cycle[cur_num % len(ground_cycle)]
            add_infill_poi(f"{b_label} {gk.title()} #{cur_num}", gk, px_front, py_front)
            add_infill_poi(f"Upper Residences #{cur_num}", "housing", px_back, py_back, cap_override=(280 if b_cat == "mixed_use_highrise" else 220))
        elif b_cat == "office_tower":
            add_infill_poi(f"{b_label} #{cur_num}", "tech_office", px_front, py_front)
            gk = "cafe" if cur_num % 2 == 0 else "restaurant"
            add_infill_poi(f"Podium {gk.title()} #{cur_num}", gk, px_back, py_back)
        elif b_cat == "bgu_academic":
            add_infill_poi(f"{b_label} #{cur_num}", "campus_building", px_front, py_front)
            gk = "cafe" if cur_num % 2 == 0 else "restaurant"
            add_infill_poi(f"Campus Arcade {gk.title()} #{cur_num}", gk, px_back, py_back)

    # -------------------------------------------------------------------------
    # 1. Emit the 8 Green Pocket Parks (interventions + shaded_plaza POIs + walks)
    # -------------------------------------------------------------------------
    for pid, plabel, pcx, pcy, pw_m, ph_m, pang in pocket_park_specs:
        pp = rect_footprint(pcx, pcy, pw_m, ph_m, pang)
        z_pk = classify_zone(pcx, pcy)
        infill_interventions.append(
            {
                "id": pid,
                "kind": "shaded_plaza",
                "label": plabel,
                "geometry_type": "polygon",
                "geometry": [[x, y] for x, y in pp],
                "zone": z_pk,
            }
        )
        oh, ch, cap, sh, pt = poi_defaults["shaded_plaza"]
        infill_pois.append(
            {
                "id": f"poi_infill_{p_counter:03d}",
                "name": plabel,
                "kind": "shaded_plaza",
                "x": r1(pcx),
                "y": r1(pcy),
                "node_id": -1,
                "zone": z_pk,
                "open_hour": oh,
                "close_hour": ch,
                "capacity": cap,
                "shade": sh,
                "price_tier": pt,
                "is_infill": True,
            }
        )
        p_counter += 1

        # Add shaded park paths (cross + perimeter) subdivided <= 55m
        rad = math.radians(pang)
        ca, sa = math.cos(rad), math.sin(rad)
        def pk_pt(u: float, v: float) -> tuple[float, float]:
            return (r1(pcx + u * ca - v * sa), r1(pcy + u * sa + v * ca))
        hw, hh = pw_m * 0.5, ph_m * 0.5
        c_sw, c_se, c_ne, c_nw = pk_pt(-hw, -hh), pk_pt(hw, -hh), pk_pt(hw, hh), pk_pt(-hw, hh)
        for q0, q1 in ((c_sw, c_se), (c_se, c_ne), (c_ne, c_nw), (c_nw, c_sw), (pk_pt(-hw, 0.0), pk_pt(hw, 0.0)), (pk_pt(0.0, -hh), pk_pt(0.0, hh))):
            add_subdivided_link(q0, q1, 0.90, "footway", max_seg_m=55.0)

    # -------------------------------------------------------------------------
    # 2. Z1 North Campus (Synced to Chyutin Architects' 11 exact wings & walks!)
    # -------------------------------------------------------------------------
    bgu_north_poly = clean_ring(osm.way_pts(OSM_WAY_BGU_NORTH_CAMPUS))
    infill_interventions.append(
        {
            "id": "int_infill_Z1_bgu_north_quarter",
            "kind": "mixed_use_infill",
            "label": "BGU Northern Campus (Chyutin Research & Mixed-Use Quarter)",
            "geometry_type": "polygon",
            "geometry": [[r1(x), r1(y)] for x, y in bgu_north_poly],
            "zone": "north_innovation_open",
        }
    )

    ang_nc = math.radians(25.0)
    cnc, snc = math.cos(ang_nc), math.sin(ang_nc)
    def nc_xy(uv):
        u, v = uv
        return (r1(1045.0 + u * cnc + v * snc), r1(1070.0 - u * snc + v * cnc))

    nc_wings = [
        ("Southern research court", "bgu_academic", 5, [[26,7],[101,7],[101,62],[86,62],[86,23],[42,23],[42,52],[26,52]]),
        ("Conference centre", "bgu_academic", 3, [[128,3],[190,3],[202,23],[180,42],[128,30]]),
        ("Applied sciences", "bgu_academic", 6, [[25,78],[106,78],[106,139],[91,139],[91,95],[42,95],[42,123],[25,123]]),
        ("Engineering laboratories", "bgu_academic", 5, [[127,66],[213,66],[213,118],[196,118],[196,83],[143,83],[143,111],[127,111]]),
        ("Northern research court", "bgu_academic", 5, [[26,164],[108,164],[108,224],[90,224],[90,181],[42,181],[42,212],[26,212]]),
        ("Teaching laboratories", "bgu_academic", 6, [[134,151],[220,151],[220,214],[203,214],[203,168],[150,168],[150,196],[134,196]]),
        ("South teaching wing", "bgu_academic", 5, [[-68,55],[-13,55],[-13,79],[-27,79],[-27,71],[-68,71]]),
        ("Central teaching wing", "bgu_academic", 5, [[-114,125],[-13,125],[-13,152],[-30,152],[-30,141],[-114,141]]),
        ("Forum classrooms", "bgu_academic", 5, [[-147,204],[-13,204],[-13,230],[-33,230],[-33,220],[-147,220]]),
        ("Ramot faculty residences", "dormitory", 4, [[-166,321],[-70,321],[-70,339],[-149,339],[-149,349],[-166,349]]),
        ("Entrance square residences", "dormitory", 4, [[-81,277],[-21,277],[-21,308],[-38,308],[-38,293],[-81,293]]),
    ]
    for wname, wcat, wlv, wshape in nc_wings:
        wpoly = [nc_xy(p) for p in wshape]
        emit_wing_and_pois("Z1_bgu_north_quarter", wcat, wlv, wpoly, wname, enforce_buf=False, floor_h=3.7, is_highrise_override=False)

    nc_squares = [
        ("int_plaza_Z1_bgu_north_quarter", "North Campus Innovation Square", [nc_xy(p) for p in [[-18,15],[15,2],[27,2],[27,46],[-18,46]]]),
        ("int_plaza_Z1_bgu_north_quarter_2", "Chyutin North Campus Commons", [nc_xy(p) for p in [[-24,316],[24,316],[24,350],[-24,350]]]),
    ]
    for spid, spname, sqpoly in nc_squares:
        _, (scx, scy) = poly_area_centroid(sqpoly)
        infill_interventions.append(
            {
                "id": spid,
                "kind": "shaded_plaza",
                "label": spname,
                "geometry_type": "polygon",
                "geometry": [[x, y] for x, y in sqpoly],
                "zone": classify_zone(scx, scy),
            }
        )
        oh, ch, cap, sh, pt = poi_defaults["shaded_plaza"]
        infill_pois.append(
            {
                "id": f"poi_infill_{p_counter:03d}",
                "name": spname,
                "kind": "shaded_plaza",
                "x": r1(scx),
                "y": r1(scy),
                "node_id": -1,
                "zone": classify_zone(scx, scy),
                "open_hour": oh,
                "close_hour": ch,
                "capacity": cap,
                "shade": sh,
                "price_tier": pt,
                "is_infill": True,
            }
        )
        p_counter += 1

    nc_walks = [
        [[0,358],[0,28],[-10,5]],
        [[-10,5],[-40,26],[-72,31]],
        [[-10,5],[52,-10],[111,-20],[157,-36]],
        [[-105,96],[0,96],[13,96],[13,66],[119,66],[119,40]],
        [[-148,173],[0,173],[14,173],[14,150],[120,150],[120,127],[219,127]],
        [[-193,289],[-99,256],[0,256],[120,250],[222,250]],
        [[-72,31],[-87,70],[-123,111],[-157,153],[-185,183]],
        [[-185,183],[-230,189],[-268,216],[-239,277],[-193,289]],
        [[120,40],[120,250]],
    ]
    for wpts in nc_walks:
        w_world = [nc_xy(p) for p in wpts]
        for a_pt, b_pt in zip(w_world, w_world[1:]):
            add_subdivided_link(a_pt, b_pt, 0.88, "promenade", max_seg_m=55.0)

    # -------------------------------------------------------------------------
    # 3. Unified -28.5 deg Desert Courtyard Grid Across ALL S3 Parcels Outside Z1
    # -------------------------------------------------------------------------
    s3_parcels = [
        ("Z2a_railside_commons", "Railside Commons & Gav-Yam West Village", "north_innovation_open",
         [(1305.0, 912.0), (1440.0, 838.0), (1555.0, 860.0), (1665.0, 938.0), (1620.0, 1018.0), (1430.0, 992.0), (1320.0, 968.0)],
         (1485.0, 935.0), -28.5, 56.0, 46.0, 48.0, 38.0, 11.0, 3.8,
         [5, 6, 5, 6], ["mixed_use_infill", "residential", "dormitory", "kindergarten", "mixed_use_infill"],
         ["double_c", "u_south_bar", "pinwheel_2l", "u_north_bar"], 2.2, 3.5, 6.0),
        ("Z2b_north_triangle", "Railside North Triangle & Meadow 362319872", "north_innovation_open",
         [(1432.0, 942.0), (1513.0, 894.0), (1695.0, 930.0), (1704.0, 1078.0), (1695.0, 1094.0), (1592.0, 1082.0), (1540.0, 1038.0)],
         (1605.0, 1002.0), -28.5, 50.0, 42.0, 44.0, 34.0, 10.5, 3.8,
         [5, 6, 5, 6], ["mixed_use_infill", "residential", "office_tower", "dormitory"],
         ["double_c", "pinwheel_2l", "u_north_bar", "u_south_bar"], 2.2, 3.5, 6.0),
        ("Z14_gavyam_west_plaza", "Gav-Yam West Gateway Towers", "gavyam_tech",
         [(1550.0, 832.0), (1685.0, 828.0), (1695.0, 935.0), (1560.0, 935.0)],
         (1618.0, 886.0), -28.5, 40.0, 34.0, 34.0, 26.0, 9.5, 3.5,
         [6, 6, 5], ["office_tower", "office_tower", "mixed_use_infill"],
         ["double_c", "u_south_bar", "u_north_open"], 2.0, 3.2, 5.5),
        ("Z14b_gavyam_sw_terrace", "Gav-Yam Southwest Terrace Towers", "gavyam_tech",
         [(1605.0, 770.0), (1735.0, 715.0), (1765.0, 765.0), (1742.0, 862.0), (1625.0, 855.0)],
         (1688.0, 795.0), -28.5, 46.0, 38.0, 38.0, 30.0, 10.0, 3.6,
         [6, 5, 6], ["office_tower", "mixed_use_infill", "office_tower"],
         ["double_c", "pinwheel_2l"], 2.0, 3.2, 5.5),
        ("Z13a_gavyam_central_parking", "Gav-Yam North-Central Quarter", "gavyam_tech",
         [(1780.0, 926.0), (1904.0, 926.0), (1904.0, 1074.0), (1815.0, 1054.0), (1780.0, 1005.0)],
         (1856.0, 992.0), -28.5, 42.0, 38.0, 36.0, 30.0, 9.5, 3.5,
         [6, 5, 6], ["office_tower", "mixed_use_infill", "residential"],
         ["double_c", "u_south_bar", "pinwheel_2l"], 2.0, 3.2, 6.0),
        ("Z13b_gavyam_north_parking", "Gav-Yam North Innovation Quarter", "gavyam_tech",
         [(1885.0, 928.0), (2044.0, 932.0), (2042.0, 1164.0), (1985.0, 1156.0), (1882.0, 1075.0)],
         (1985.0, 1060.0), -28.5, 44.0, 38.0, 36.0, 30.0, 9.5, 3.5,
         [6, 5, 5, 6], ["office_tower", "mixed_use_infill", "residential", "kindergarten"],
         ["double_c", "pinwheel_2l", "u_north_bar"], 2.0, 3.2, 6.0),
        ("Z3_gavyam_wedge", "Gav-Yam Central Innovation Anchor", "gavyam_tech",
         [(1750.0, 868.0), (1884.0, 868.0), (1856.0, 804.0)],
         (1825.0, 848.0), -28.5, 34.0, 28.0, 30.0, 22.0, 9.0, 3.5,
         [8, 6], ["office_tower", "mixed_use_highrise"],
         ["u_south_open", "l_sw"], 2.0, 3.2, 6.0),
        ("Z4_gavyam_parking_west", "Gav-Yam West Quarter", "gavyam_tech",
         [(1710.0, 768.0), (1754.0, 864.0), (1856.0, 814.0), (1818.0, 718.0)],
         (1784.0, 790.0), -28.5, 44.0, 38.0, 38.0, 30.0, 10.0, 3.6,
         [8, 6, 9, 5], ["office_tower", "mixed_use_highrise", "office_tower", "mixed_use_infill"],
         ["double_c", "pinwheel_2l"], 2.0, 3.2, 6.0),
        ("Z5_gavyam_parking_ne", "Gav-Yam Central-East Quarter", "gavyam_tech",
         [(1862.0, 808.0), (1910.0, 882.0), (2018.0, 878.0), (1972.0, 750.0)],
         (1936.0, 822.0), -28.5, 48.0, 42.0, 40.0, 34.0, 10.5, 3.8,
         [8, 6, 8, 5], ["office_tower", "mixed_use_highrise", "office_tower", "mixed_use_infill"],
         ["u_south_bar", "double_c"], 2.0, 3.2, 6.0),
        ("Z6_gavyam_parking_se", "Gav-Yam South Gateway Quarter", "gavyam_tech",
         [(1818.0, 705.0), (1868.0, 806.0), (1975.0, 748.0), (1945.0, 642.0)],
         (1898.0, 732.0), -28.5, 46.0, 40.0, 40.0, 32.0, 10.0, 3.8,
         [9, 6, 8, 5], ["office_tower", "mixed_use_highrise", "mixed_use_infill", "office_tower"],
         ["double_c", "pinwheel_2l"], 2.0, 3.2, 6.0),
        ("Z7a_gavyam_west_idf", "Gav-Yam Southeast Courtyard Strip", "gavyam_tech",
         [(1958.0, 628.0), (2142.0, 628.0), (2142.0, 918.0), (2010.0, 918.0), (1958.0, 825.0)],
         (2052.0, 782.0), -28.5, 50.0, 42.0, 42.0, 34.0, 10.5, 3.8,
         [6, 5, 6, 5], ["office_tower", "mixed_use_infill", "residential", "office_tower"],
         ["double_c", "u_south_bar", "pinwheel_2l"], 2.2, 3.5, 6.0),
        ("Z7b_east_desert_quarter", "Eastern Innovation Desert Courtyard Quarter", "gavyam_tech",
         [(2082.0, 560.0), (2410.0, 545.0), (2410.0, 924.0), (2112.0, 924.0)],
         (2255.0, 742.0), -28.5, 54.0, 46.0, 46.0, 38.0, 11.0, 3.8,
         [5, 6, 5, 6, 5], ["mixed_use_infill", "residential", "office_tower", "dormitory", "kindergarten"],
         ["double_c", "pinwheel_2l", "u_south_bar", "u_north_bar"], 2.2, 3.5, 6.0),
        ("Z15_east_innovation_south", "Eastern Innovation South Courtyard Quarter", "district_surround",
         [(1955.0, 305.0), (2410.0, 290.0), (2410.0, 652.0), (1955.0, 668.0)],
         (2185.0, 480.0), -28.5, 54.0, 46.0, 46.0, 38.0, 11.0, 3.8,
         [5, 6, 5, 6], ["office_tower", "mixed_use_infill", "residential", "kindergarten"],
         ["double_c", "u_north_bar", "pinwheel_2l", "u_south_bar"], 2.2, 3.5, 6.0),
        ("P4_gavyam_ne_village", "Gav-Yam NE Innovation Village", "gavyam_tech",
         [(2016.0, 946.0), (2152.0, 952.0), (2148.0, 1114.0), (2045.0, 1196.0), (1998.0, 1148.0)],
         (2075.0, 1055.0), -28.5, 44.0, 38.0, 38.0, 30.0, 10.0, 3.6,
         [5, 6, 5, 5], ["mixed_use_infill", "residential", "kindergarten", "office_tower"],
         ["double_c", "u_south_bar", "pinwheel_2l"], 2.2, 3.5, 6.0),
        ("P5_gavyam_east_meadow", "Gav-Yam East Village Courtyards", "gavyam_tech",
         [(2168.0, 916.0), (2408.0, 916.0), (2408.0, 1126.0), (2168.0, 1126.0)],
         (2288.0, 1020.0), -28.5, 54.0, 46.0, 46.0, 38.0, 11.0, 3.8,
         [5, 6, 5, 5], ["mixed_use_infill", "residential", "dormitory", "kindergarten"],
         ["double_c", "u_north_bar", "pinwheel_2l", "u_south_bar"], 2.2, 3.5, 6.0),
        ("Z8_rail_north_west", "Railside Linear Strip NW (Acoustic Buffer)", "north_innovation_open",
         [(1252.0, 888.0), (1380.0, 824.0), (1402.0, 912.0), (1280.0, 976.0)],
         (1325.0, 902.0), -28.5, 42.0, 26.0, 36.0, 22.0, 9.0, 3.5,
         [5, 6, 5], ["bgu_academic"], ["u_north_open", "u_south_open"], 2.0, 3.0, 5.0),
        ("Z9_rail_north_mid", "Railside Linear Strip Central (Acoustic Buffer)", "north_innovation_open",
         [(1398.0, 818.0), (1532.0, 748.0), (1558.0, 845.0), (1425.0, 908.0)],
         (1468.0, 838.0), -28.5, 40.0, 24.0, 34.0, 20.0, 8.5, 3.4,
         [5, 6, 5], ["bgu_academic"], ["u_north_open", "u_south_open"], 2.0, 3.0, 5.0),
        ("Z10_rail_north_east", "Railside Linear Strip East (Acoustic Buffer)", "gavyam_tech",
         [(1572.0, 718.0), (1718.0, 642.0), (1745.0, 738.0), (1605.0, 812.0)],
         (1662.0, 728.0), -28.5, 38.0, 24.0, 32.0, 20.0, 8.5, 3.4,
         [6, 5, 6], ["office_tower"], ["u_north_open", "u_south_open"], 2.0, 3.0, 5.0),
        ("Z11a_rail_south_west", "Mexico Railside Strip West (Acoustic Buffer)", "north_innovation_open",
         [(1220.0, 782.0), (1348.0, 778.0), (1348.0, 858.0), (1220.0, 872.0)],
         (1285.0, 822.0), -28.5, 40.0, 24.0, 34.0, 20.0, 8.5, 3.4,
         [5, 5, 6], ["bgu_academic"], ["u_south_open", "u_north_open"], 2.0, 3.0, 5.0),
        ("Z11b_rail_south_mid", "Mexico Railside Strip East (Acoustic Buffer)", "train_station",
         [(1358.0, 738.0), (1462.0, 708.0), (1470.0, 775.0), (1368.0, 812.0)],
         (1412.0, 766.0), -28.5, 38.0, 24.0, 32.0, 20.0, 8.5, 3.4,
         [5, 6], ["bgu_academic"], ["u_south_open", "l_sw"], 2.0, 3.0, 5.0),
        ("P3_station_south_forecourt", "Station West Mixed-Use Forecourt", "north_innovation_open",
         [(1292.0, 648.0), (1422.0, 646.0), (1435.0, 718.0), (1315.0, 742.0)],
         (1365.0, 690.0), -28.5, 46.0, 38.0, 40.0, 30.0, 10.0, 3.6,
         [6, 5, 6], ["mixed_use_infill", "dormitory", "residential"],
         ["double_c", "u_south_bar", "pinwheel_2l"], 2.0, 3.2, 5.5),
        ("Z12_station_south_hub", "Beer-Sheva North Station TOD Courtyard Hub", "train_station",
         [(1450.0, 560.0), (1565.0, 452.0), (1675.0, 512.0), (1672.0, 622.0), (1565.0, 680.0), (1488.0, 672.0), (1450.0, 612.0)],
         (1562.0, 574.0), -28.5, 52.0, 44.0, 44.0, 36.0, 11.0, 3.8,
         [9, 10, 8, 6], ["office_tower", "mixed_use_highrise", "mixed_use_highrise", "dormitory"],
         ["double_c", "pinwheel_2l", "u_south_bar"], 2.0, 3.2, 5.5),
    ]

    def emit_courtyard_perimeter_walks(cx: float, cy: float, ang: float, bw: float, bd: float):
        hw, hh = bw * 0.5 + 3.0, bd * 0.5 + 3.0
        pts = to_world(cx, cy, ang, [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)])
        for a_pt, b_pt in zip(pts, pts[1:] + [pts[0]]):
            add_subdivided_link(a_pt, b_pt, 0.86, "footway", max_seg_m=55.0)
        # Breezeway links through court center
        for a_pt, b_pt in (
            (to_world(cx, cy, ang, [(0.0, -hh)])[0], to_world(cx, cy, ang, [(0.0, hh)])[0]),
            (to_world(cx, cy, ang, [(-hw, 0.0)])[0], to_world(cx, cy, ang, [(hw, 0.0)])[0]),
        ):
            add_subdivided_link(a_pt, b_pt, 0.88, "footway", max_seg_m=55.0)

    for (zid, zlabel, zname, parcel_poly, origin, ang, su, sv, bw, bd, wt, gap, lvs, cats, pats, r_min, art_min, rail_min) in s3_parcels:
        infill_interventions.append(
            {
                "id": f"int_infill_{zid}",
                "kind": "mixed_use_infill",
                "label": zlabel,
                "geometry_type": "polygon",
                "geometry": [[r1(x), r1(y)] for x, y in parcel_poly],
                "zone": zname,
            }
        )
        ox, oy = origin
        rad = math.radians(ang)
        ux, uy = math.cos(rad), math.sin(rad)
        vx, vy = -math.sin(rad), math.cos(rad)
        lu = [(p[0] - ox) * ux + (p[1] - oy) * uy for p in parcel_poly]
        lv = [(p[0] - ox) * vx + (p[1] - oy) * vy for p in parcel_poly]
        nu_lo, nu_hi = int(math.floor(min(lu) / su)) - 1, int(math.ceil(max(lu) / su)) + 1
        nv_lo, nv_hi = int(math.floor(min(lv) / sv)) - 1, int(math.ceil(max(lv) / sv)) + 1

        cell_idx = 0
        for iu in range(nu_lo, nu_hi + 1):
            for iv in range(nv_lo, nv_hi + 1):
                u, v = iu * su, iv * sv
                cx, cy = ox + u * ux + v * vx, oy + u * uy + v * vy
                pat = pats[(abs(iu) + abs(iv)) % len(pats)]
                wings = make_courtyard_wings(cx, cy, ang, bw, bd, wt, gap, pat)
                placed_here = 0
                for wi, wp in enumerate(wings):
                    cat = cats[(cell_idx + wi) % len(cats)]
                    lv_val = lvs[(cell_idx + wi) % len(lvs)]
                    if is_clear(
                        wp, parcel_poly=parcel_poly, min_osm_m=2.5,
                        min_rail_m=rail_min, min_road_m=r_min, min_arterial_m=art_min,
                    ):
                        emit_wing_and_pois(zid, cat, lv_val, wp, zlabel)
                        placed_here += 1
                    else:
                        sub_cands = [
                            to_world(cx, cy, ang, wing_l_sw(bw * 0.92, bd * 0.92, wt, gap)),
                            to_world(cx, cy, ang, wing_l_ne(bw * 0.92, bd * 0.92, wt, gap)),
                            to_world(cx, cy, ang, wing_l_nw(bw * 0.92, bd * 0.92, wt, gap)),
                            to_world(cx, cy, ang, wing_l_se(bw * 0.92, bd * 0.92, wt, gap)),
                            to_world(cx, cy, ang, wing_bar_top(bw * 0.88, bd, wt)),
                            to_world(cx, cy, ang, wing_bar_bot(bw * 0.88, bd, wt)),
                            to_world(cx, cy, ang, wing_bar_left(bw, bd * 0.88, wt)),
                            to_world(cx, cy, ang, wing_bar_right(bw, bd * 0.88, wt)),
                        ]
                        for sc in sub_cands:
                            if is_clear(
                                sc, parcel_poly=parcel_poly, min_osm_m=2.5,
                                min_rail_m=rail_min, min_road_m=r_min, min_arterial_m=art_min,
                            ):
                                emit_wing_and_pois(zid, cat, lv_val, sc, zlabel)
                                placed_here += 1
                                break
                if placed_here > 0:
                    emit_courtyard_perimeter_walks(cx, cy, ang, bw, bd)
                cell_idx += 1

    # -------------------------------------------------------------------------
    # 4. 9 Redeveloped Campus, Hospital & Railside Quarters (N1..N9)
    # -------------------------------------------------------------------------
    def populate_explicit_cells(
        zid: str,
        zlabel: str,
        zname: str,
        parcel_poly: list[tuple[float, float]] | None,
        cells: list[tuple[float, float, float, float, float, float, float, str, list[str], list[int]]],
        min_road_m: float = 2.0,
        min_arterial_m: float = 3.5,
        min_osm_m: float = 2.5,
    ):
        if parcel_poly is not None:
            infill_interventions.append(
                {
                    "id": f"int_infill_{zid}",
                    "kind": "mixed_use_infill",
                    "label": zlabel,
                    "geometry_type": "polygon",
                    "geometry": [[r1(x), r1(y)] for x, y in parcel_poly],
                    "zone": zname,
                }
            )
        for cx, cy, ang, bw, bd, wt, gap, pat, cats, lvs in cells:
            wings = make_courtyard_wings(cx, cy, ang, bw, bd, wt, gap, pat)
            placed = 0
            for wi, wp in enumerate(wings):
                cat = cats[wi % len(cats)]
                lv = lvs[wi % len(lvs)]
                if is_clear(
                    wp, parcel_poly=parcel_poly, min_osm_m=min_osm_m,
                    min_road_m=min_road_m, min_arterial_m=min_arterial_m, min_rail_m=5.5,
                ):
                    emit_wing_and_pois(zid, cat, lv, wp, zlabel)
                    placed += 1
                else:
                    for cand_fn in [wing_l_sw, wing_l_ne, wing_l_nw, wing_l_se, wing_bar_top, wing_bar_bot, wing_bar_left, wing_bar_right]:
                        if cand_fn in (wing_bar_top, wing_bar_bot, wing_bar_left, wing_bar_right):
                            sc = to_world(cx, cy, ang, cand_fn(bw * 0.92, bd * 0.92, wt))
                        else:
                            sc = to_world(cx, cy, ang, cand_fn(bw * 0.92, bd * 0.92, wt, gap))
                        if is_clear(
                            sc, parcel_poly=parcel_poly, min_osm_m=min_osm_m,
                            min_road_m=min_road_m, min_arterial_m=min_arterial_m, min_rail_m=5.5,
                        ):
                            emit_wing_and_pois(zid, cat, lv, sc, zlabel)
                            placed += 1
                            break
            if placed > 0:
                emit_courtyard_perimeter_walks(cx, cy, ang, bw, bd)

    # N1 + N1_west
    n1_ext_poly = [(466.0, 812.0), (516.0, 812.0), (693.0, 825.0), (692.0, 870.0), (707.0, 871.0), (706.0, 894.0), (844.0, 895.0), (844.0, 936.0), (466.0, 938.0)]
    populate_explicit_cells("N1_bgu_north_parking", "BGU North & Rager Corner Courtyard Quarter", "bgu_campus", n1_ext_poly, [
        (492.0, 910.0, 0.0, 44.0, 46.0, 10.5, 3.8, "double_c", ["mixed_use_infill", "residential"], [5, 6]),
        (492.0, 858.0, 0.0, 44.0, 46.0, 10.5, 3.8, "pinwheel_2l", ["residential", "mixed_use_infill"], [5, 5]),
        (492.0, 822.0, 0.0, 44.0, 18.0, 9.5, 3.5, "u_north_open", ["mixed_use_infill"], [5]),
        (544.0, 908.0, 1.0, 46.0, 44.0, 10.5, 3.8, "double_c", ["mixed_use_infill", "dormitory"], [5, 6]),
        (600.0, 909.0, 1.0, 46.0, 44.0, 10.5, 3.8, "pinwheel_2l", ["dormitory", "mixed_use_infill"], [6, 5]),
        (658.0, 910.0, 1.0, 46.0, 44.0, 10.5, 3.8, "u_north_bar", ["mixed_use_infill", "residential"], [5, 5]),
        (544.0, 856.0, 1.0, 46.0, 44.0, 10.5, 3.8, "u_south_bar", ["mixed_use_infill", "dormitory"], [5, 6]),
        (600.0, 857.0, 1.0, 46.0, 44.0, 10.5, 3.8, "double_c", ["kindergarten", "mixed_use_infill"], [2, 5]),
        (658.0, 858.0, 1.0, 46.0, 44.0, 10.5, 3.8, "pinwheel_2l", ["dormitory", "mixed_use_infill"], [5, 6]),
        (736.0, 914.0, 1.0, 46.0, 30.0, 9.5, 3.6, "u_north_open", ["bgu_academic"], [5]),
        (788.0, 914.5, 1.0, 46.0, 30.0, 9.5, 3.6, "u_north_open", ["bgu_academic"], [5]),
        (827.0, 915.0, 1.0, 26.0, 30.0, 9.0, 3.5, "l_ne", ["bgu_academic"], [5]),
    ], min_road_m=2.2, min_arterial_m=3.5)

    # N2
    n2_poly = [(466.0, 632.0), (526.0, 632.0), (526.0, 810.0), (466.0, 810.0)]
    populate_explicit_cells("N2_bgu_west_rager", "BGU West / Rager Permeable Edge", "bgu_campus", n2_poly, [
        (494.0, 660.0, 0.0, 46.0, 42.0, 10.5, 3.8, "double_c", ["mixed_use_infill", "residential"], [5, 5]),
        (494.0, 720.0, 0.0, 46.0, 44.0, 10.5, 3.8, "u_south_bar", ["mixed_use_infill", "dormitory"], [5, 5]),
        (494.0, 780.0, 0.0, 46.0, 42.0, 10.5, 3.8, "pinwheel_2l", ["mixed_use_infill", "residential"], [5, 4]),
    ], min_road_m=1.8, min_arterial_m=3.5)

    # N3
    n3_poly = clean_ring(osm.way_pts(135312393))
    populate_explicit_cells("N3_bgu_east_parking", "BGU East / Sports Center Courtyard Quarter", "bgu_campus", n3_poly, [
        (1214.5, 658.0, 0.0, 21.0, 38.0, 8.5, 3.4, "u_south_open", ["mixed_use_infill"], [5]),
        (1214.5, 706.0, 0.0, 21.0, 38.0, 8.5, 3.4, "u_north_open", ["dormitory"], [5]),
        (1214.5, 748.0, 0.0, 21.0, 24.0, 8.5, 3.2, "l_nw", ["bgu_academic"], [5]),
        (1246.0, 631.5, 0.0, 32.0, 30.0, 9.0, 3.5, "double_c", ["office_tower", "mixed_use_infill"], [6, 5]),
        (1235.0, 782.0, 35.0, 30.0, 22.0, 8.5, 3.2, "u_south_open", ["bgu_academic"], [5]),
    ], min_road_m=1.8, min_osm_m=2.5)

    # N4
    n4_poly = [(466.0, 356.0), (605.0, 356.0), (605.0, 476.0), (528.0, 476.0), (528.0, 594.0), (466.0, 594.0)]
    populate_explicit_cells("N4_soroka_west_parking", "Soroka West Medical & Housing Quarter", "soroka_hospital", n4_poly, [
        (498.0, 388.0, 0.0, 48.0, 46.0, 10.5, 3.8, "double_c", ["mixed_use_infill", "residential"], [5, 6]),
        (566.0, 405.0, 0.0, 48.0, 40.0, 10.5, 3.8, "pinwheel_2l", ["office_tower", "bgu_academic"], [6, 5]),
        (496.0, 444.0, 0.0, 46.0, 44.0, 10.5, 3.8, "u_north_bar", ["bgu_academic", "kindergarten"], [5, 2]),
        (566.0, 448.0, 0.0, 48.0, 38.0, 10.5, 3.8, "u_south_bar", ["office_tower", "mixed_use_infill"], [6, 5]),
        (494.0, 502.0, 0.0, 44.0, 44.0, 10.0, 3.6, "double_c", ["mixed_use_infill", "residential"], [5, 5]),
        (494.0, 554.0, 0.0, 42.0, 42.0, 10.0, 3.6, "pinwheel_2l", ["mixed_use_infill", "residential"], [5, 4]),
    ], min_road_m=2.0, min_arterial_m=3.5)

    # N5 + N5_east
    n5_poly = [(472.0, 22.0), (658.0, 22.0), (658.0, 104.0), (546.0, 104.0), (546.0, 195.0), (484.0, 195.0)]
    populate_explicit_cells("N5_soroka_sw_parking", "Soroka Southwest Courtyard Quarter", "soroka_hospital", n5_poly, [
        (518.0, 58.0, 2.0, 48.0, 52.0, 11.0, 3.8, "double_c", ["mixed_use_infill", "residential"], [5, 6]),
        (574.0, 60.0, 2.0, 48.0, 52.0, 11.0, 3.8, "pinwheel_2l", ["residential", "kindergarten"], [6, 2]),
        (628.0, 62.0, 2.0, 44.0, 52.0, 10.5, 3.8, "u_south_bar", ["mixed_use_infill", "residential"], [5, 5]),
        (516.0, 146.0, -5.0, 44.0, 58.0, 10.5, 3.8, "double_c", ["mixed_use_infill", "residential"], [5, 5]),
    ], min_road_m=2.0, min_arterial_m=3.5)

    n5e_poly = [(544.0, 102.0), (828.0, 102.0), (828.0, 158.0), (544.0, 158.0)]
    populate_explicit_cells("N5_east_soroka_south", "Soroka South Wingate Strip", "soroka_hospital", n5e_poly, [
        (575.0, 130.0, 0.0, 48.0, 46.0, 10.5, 3.8, "double_c", ["mixed_use_infill", "residential"], [5, 4]),
        (630.0, 130.0, 0.0, 48.0, 46.0, 10.5, 3.8, "pinwheel_2l", ["kindergarten", "mixed_use_infill"], [2, 5]),
        (685.0, 130.0, 0.0, 48.0, 46.0, 10.5, 3.8, "u_south_bar", ["office_tower", "mixed_use_infill"], [5, 5]),
        (740.0, 130.0, 0.0, 48.0, 46.0, 10.5, 3.8, "double_c", ["residential", "office_tower"], [5, 6]),
        (795.0, 130.0, 0.0, 48.0, 46.0, 10.5, 3.8, "u_north_bar", ["mixed_use_infill", "office_tower"], [5, 5]),
    ], min_road_m=2.0, min_arterial_m=3.5, min_osm_m=2.2)

    # N6_expanded + N6_north
    n6_north_strip = [(916.0, 444.0), (1158.0, 444.0), (1158.0, 488.0), (916.0, 488.0)]
    populate_explicit_cells("N6_soroka_se_curved_parking", "Soroka East & SE Courtyard Precinct", "soroka_hospital", n6_north_strip, [
        (945.0, 466.0, 0.0, 48.0, 34.0, 9.5, 3.6, "double_c", ["bgu_academic", "mixed_use_infill"], [5, 5]),
        (1000.0, 466.0, 0.0, 48.0, 34.0, 9.5, 3.6, "u_north_bar", ["bgu_academic", "office_tower"], [5, 6]),
        (1055.0, 466.0, 0.0, 48.0, 34.0, 9.5, 3.6, "pinwheel_2l", ["mixed_use_infill", "bgu_academic"], [5, 5]),
        (1118.0, 466.0, 0.0, 56.0, 34.0, 9.5, 3.6, "double_c", ["office_tower", "mixed_use_infill"], [6, 5]),
    ], min_road_m=2.0, min_osm_m=2.5)

    n6_main_poly = [(916.0, 200.0), (1138.0, 200.0), (1156.0, 444.0), (916.0, 444.0)]
    populate_explicit_cells("N6_soroka_se_curved_parking", "Soroka East & SE Courtyard Precinct", "soroka_hospital", n6_main_poly, [
        (946.0, 412.0, 0.0, 48.0, 48.0, 10.5, 3.8, "double_c", ["office_tower", "mixed_use_infill"], [6, 5]),
        (946.0, 355.0, 0.0, 48.0, 48.0, 10.5, 3.8, "pinwheel_2l", ["residential", "office_tower"], [5, 6]),
        (948.0, 298.0, 0.0, 48.0, 48.0, 10.5, 3.8, "u_south_bar", ["mixed_use_infill", "residential"], [5, 5]),
        (962.0, 240.0, 57.3, 48.0, 42.0, 10.0, 3.6, "double_c", ["mixed_use_infill", "residential"], [5, 5]),
        (1005.0, 268.0, 57.3, 44.0, 36.0, 9.5, 3.5, "u_north_bar", ["office_tower", "mixed_use_infill"], [5, 5]),
        (1014.0, 368.0, 43.0, 52.0, 44.0, 10.5, 3.8, "double_c", ["bgu_academic", "office_tower"], [5, 6]),
        (1072.0, 342.0, 2.0, 48.0, 54.0, 10.5, 3.8, "pinwheel_2l", ["office_tower", "residential"], [6, 5]),
        (1074.0, 414.0, 0.0, 54.0, 42.0, 10.0, 3.6, "u_north_bar", ["mixed_use_infill", "bgu_academic"], [5, 5]),
        (1130.0, 414.0, -5.0, 40.0, 44.0, 10.0, 3.6, "double_c", ["mixed_use_infill", "office_tower"], [5, 6]),
    ], min_road_m=2.0, min_osm_m=2.5)

    n6n_poly = [(1072.0, 496.0), (1166.0, 496.0), (1166.0, 580.0), (1072.0, 580.0)]
    populate_explicit_cells("N6_north_arlosoroff_lot", "Soroka NE Arlosoroff Bridge Quarter", "soroka_hospital", n6n_poly, [
        (1100.0, 524.0, -4.0, 44.0, 42.0, 10.0, 3.6, "double_c", ["bgu_academic", "residential"], [5, 5]),
        (1144.0, 524.0, -4.0, 34.0, 42.0, 9.5, 3.5, "u_south_bar", ["mixed_use_infill", "bgu_academic"], [5, 5]),
        (1122.0, 560.0, -4.0, 54.0, 24.0, 9.0, 3.4, "u_north_open", ["mixed_use_infill"], [5]),
    ], min_road_m=2.0, min_osm_m=2.5)

    # N7
    n7_poly = clean_ring(osm.way_pts(904700791))
    n7_ang = -28.6
    n7_rad = math.radians(n7_ang)
    n7_ux, n7_uy = math.cos(n7_rad), math.sin(n7_rad)
    n7_cx0, n7_cy0 = 1776.0, 442.0
    populate_explicit_cells("N7_south_of_rail_strip", "South-of-Railway Tech & Railside Strip", "district_surround", n7_poly, [
        (n7_cx0 - 62.0 * n7_ux, n7_cy0 - 62.0 * n7_uy, n7_ang, 54.0, 38.0, 10.0, 3.8, "double_c", ["office_tower", "office_tower"], [6, 6]),
        (n7_cx0,                n7_cy0,                n7_ang, 54.0, 38.0, 10.0, 3.8, "pinwheel_2l", ["office_tower", "office_tower"], [6, 5]),
        (n7_cx0 + 62.0 * n7_ux, n7_cy0 + 62.0 * n7_uy, n7_ang, 54.0, 38.0, 10.0, 3.8, "u_south_bar", ["office_tower", "office_tower"], [5, 6]),
    ], min_road_m=2.2)

    # N8
    n8_poly = clean_ring(osm.way_pts(995544555))
    populate_explicit_cells("N8_north_campus_ne", "North Campus NE Academic Labs Quarter", "north_innovation_open", n8_poly, [
        (1361.0, 1252.0, -21.0, 48.0, 44.0, 10.0, 3.6, "double_c", ["bgu_academic"], [5]),
        (1382.0, 1303.0, -21.0, 48.0, 44.0, 10.0, 3.6, "pinwheel_2l", ["bgu_academic"], [5]),
    ], min_road_m=2.0, min_arterial_m=3.2, min_osm_m=2.5)

    # N9: Hanani North Strip
    hanani_pts = [(449.5, 947.0), (592.2, 947.0), (794.7, 941.0), (826.6, 941.4), (1023.6, 941.4), (1090.0, 920.3), (1111.0, 903.4)]
    def interp_poly_y(pts: list[tuple[float, float]], x: float) -> float:
        if x <= pts[0][0]: return pts[0][1]
        if x >= pts[-1][0]: return pts[-1][1]
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            if x0 <= x <= x1 and abs(x1 - x0) > 1e-6:
                return y0 + (x - x0) / (x1 - x0) * (y1 - y0)
        return pts[-1][1]

    n9_gate_xs = [882.0, 932.0, 984.0, 1034.0, 1078.0]
    n9_xs_ok = [x for x in range(846, 1108, 2) if not any(abs(x - gx) <= 5.5 for gx in n9_gate_xs)]
    n9_runs = []
    for x in n9_xs_ok:
        if not n9_runs or x > n9_runs[-1][1] + 2:
            n9_runs.append([x, x + 2])
        else:
            n9_runs[-1][1] = x + 2
    for ri, (rx0, rx1) in enumerate(n9_runs):
        sw = rx1 - rx0
        if sw < 12.0:
            continue
        xm = (rx0 + rx1) * 0.5
        y_top = interp_poly_y(hanani_pts, xm)
        y0_h, y1_h = interp_poly_y(hanani_pts, rx0), interp_poly_y(hanani_pts, rx1)
        ang_h = math.degrees(math.atan2(y1_h - y0_h, rx1 - rx0))
        for depth in (15.0, 12.5, 10.0):
            cy_h = y_top - depth * 0.5 - 3.2
            lpoly = [(-sw*0.5, -depth*0.5), (sw*0.5, -depth*0.5), (sw*0.5, depth*0.5), (-sw*0.5, depth*0.5)]
            wpoly = to_world(xm, cy_h, ang_h, lpoly)
            if is_clear(wpoly, min_osm_m=2.0, min_road_m=2.0, min_rail_m=5.5, min_infill_m=2.5):
                cat = "bgu_academic" if xm >= 985.0 else ("mixed_use_infill" if ri % 2 == 0 else "dormitory")
                lv = 5 if ri % 2 == 0 else 4
                emit_wing_and_pois("N9_hanani_north_strip", cat, lv, wpoly, "Hanani St Permeable Edge")
                break

    # -------------------------------------------------------------------------
    # 5. Ben-Gurion Blvd Double-Sided Permeable Edge Housing (10 Crossing Gateways)
    # -------------------------------------------------------------------------
    BG_CROSSING_XS = [510.0, 635.0, 700.0, 732.0, 788.0, 843.0, 942.0, 1025.0, 1095.0, 1145.0]
    BG_PROM_SOUTH_PTS = [(462.4, 602.0), (528.5, 601.5), (696.4, 595.5), (872.9, 589.5), (992.6, 585.5), (1154.6, 581.5), (1187.0, 581.0)]
    BG_PROM_NORTH_PTS = [(462.5, 627.5), (697.0, 623.0), (724.5, 622.0), (993.0, 612.5), (1147.1, 609.0), (1187.3, 608.5)]
    GATE_HALF_W = 6.5

    for side in ("north", "south"):
        zid = "BG_North_edge" if side == "north" else "BG_South_edge"
        zlabel = "Ben-Gurion North Permeable Arcade" if side == "north" else "Ben-Gurion South Hospital Arcade"
        pts_ref = BG_PROM_NORTH_PTS if side == "north" else BG_PROM_SOUTH_PTS
        xs_ok = [x for x in range(476, 1176, 2) if not any(abs(x - cx) <= GATE_HALF_W for cx in BG_CROSSING_XS)]
        runs = []
        for x in xs_ok:
            if not runs or x > runs[-1][1] + 2:
                runs.append([x, x + 2])
            else:
                runs[-1][1] = x + 2
        for idx_r, (x0, x1) in enumerate(runs):
            if x1 - x0 < 12.0:
                continue
            sub_spans = []
            cur = x0
            while cur < x1 - 10.0:
                nxt = min(x1, cur + 42.0)
                if x1 - nxt < 14.0:
                    nxt = x1
                sub_spans.append((cur, nxt))
                cur = nxt + 4.0
            for si, (sx0, sx1) in enumerate(sub_spans):
                xm = (sx0 + sx1) * 0.5
                py0, py1, pym = interp_poly_y(pts_ref, sx0), interp_poly_y(pts_ref, sx1), interp_poly_y(pts_ref, xm)
                slope_ang = math.degrees(math.atan2(py1 - py0, sx1 - sx0))
                sw = sx1 - sx0
                if side == "north":
                    cands = [(pym + 10.5, 13.0, "c_bar"), (pym + 9.0, 11.0, "bar"), (pym + 7.5, 9.5, "bar")]
                else:
                    cands = [(pym - 10.5, 13.0, "c_bar"), (pym - 9.0, 11.0, "bar"), (pym - 7.5, 9.5, "bar")]
                placed_seg = False
                for cy_test, depth, kind in cands:
                    if kind == "c_bar" and sw >= 26.0:
                        local_poly = wing_u_south(sw, depth + 5.0, 8.0, 0.0) if side == "north" else wing_u_north(sw, depth + 5.0, 8.0, 0.0)
                        wpoly = to_world(xm, cy_test + (2.0 if side == "north" else -2.0), slope_ang, local_poly)
                    else:
                        local_poly = [(-sw*0.5, -depth*0.5), (sw*0.5, -depth*0.5), (sw*0.5, depth*0.5), (-sw*0.5, depth*0.5)]
                        wpoly = to_world(xm, cy_test, slope_ang, local_poly)
                    if is_clear(wpoly, min_osm_m=2.0, min_road_m=1.0, min_arterial_m=1.0, check_roads=False, check_promenade=True, min_infill_m=2.5):
                        cat = "mixed_use_infill" if (idx_r + si) % 3 != 1 else "residential"
                        if (idx_r + si) % 7 == 5:
                            cat, lv = "kindergarten", 2
                        else:
                            lv = 5 if (idx_r + si) % 2 == 0 else (4 if side == "south" else 6)
                        emit_wing_and_pois(zid, cat, lv, wpoly, zlabel)
                        placed_seg = True
                        break
                if not placed_seg and sw >= 20.0:
                    for h_x0, h_x1 in [(sx0, xm - 2.0), (xm + 2.0, sx1)]:
                        hw = h_x1 - h_x0
                        if hw < 10.0:
                            continue
                        hxm = (h_x0 + h_x1) * 0.5
                        hpym = interp_poly_y(pts_ref, hxm)
                        for dy_off in ([7.8, 6.8] if side == "north" else [-7.8, -6.8]):
                            lpoly = [(-hw*0.5, -4.8), (hw*0.5, -4.8), (hw*0.5, 4.8), (-hw*0.5, 4.8)]
                            wpoly = to_world(hxm, hpym + dy_off, slope_ang, lpoly)
                            if is_clear(wpoly, min_osm_m=2.0, check_roads=False, check_promenade=True, min_infill_m=2.5):
                                emit_wing_and_pois(zid, "mixed_use_infill", 5, wpoly, zlabel)
                                break

    # -------------------------------------------------------------------------
    # 6. Filter raw_walk_links against ALL buildings & rail tracks
    # -------------------------------------------------------------------------
    all_bpolys = existing_polys + placed_polys
    infill_walk_links: list[tuple[tuple[float, float], tuple[float, float], float, str]] = []
    for pa, pb, sh, kind in raw_walk_links:
        if not (12.0 <= pa[0] <= osm.width_m - 12.0 and 12.0 <= pa[1] <= osm.height_m - 12.0):
            continue
        if not (12.0 <= pb[0] <= osm.width_m - 12.0 and 12.0 <= pb[1] <= osm.height_m - 12.0):
            continue
        if dist2d(pa, pb) > 65.0:
            continue
        if any(seg_intersects(pa, pb, r0, r1p) for r0, r1p in all_rail_segs):
            continue
        if seg_hits_any_poly(pa, pb, all_bpolys):
            continue
        infill_walk_links.append((pa, pb, sh, kind))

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
    arterial_road_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    minor_road_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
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
        if hw in ("primary", "secondary", "primary_link", "secondary_link"):
            for a, b in zip(pts, pts[1:]):
                road_clearance_segs.append((a, b))
                arterial_road_segs.append((a, b))
        elif hw in ("tertiary", "tertiary_link") or wid in OSM_WAYS_S3_PROMENADE_UPGRADE or wid in OSM_WAYS_HANANI:
            for a, b in zip(pts, pts[1:]):
                road_clearance_segs.append((a, b))
                minor_road_segs.append((a, b))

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

    def seg_hits_bpolys(
        a: tuple[float, float], b: tuple[float, float], bpolys, pad_m: float = 0.0
    ) -> bool:
        sbb = (min(a[0], b[0]) - pad_m, min(a[1], b[1]) - pad_m, max(a[0], b[0]) + pad_m, max(a[1], b[1]) + pad_m)
        ra, rb = (r1(a[0]), r1(a[1])), (r1(b[0]), r1(b[1]))
        for pbb, poly in bpolys:
            if sbb[2] < pbb[0] or pbb[2] < sbb[0] or sbb[3] < pbb[1] or pbb[3] < sbb[1]:
                continue
            n = len(poly)
            if pad_m > 0.0:
                if point_in_poly(a[0], a[1], poly) or point_in_poly(b[0], b[1], poly):
                    return True
                if point_in_poly(ra[0], ra[1], poly) or point_in_poly(rb[0], rb[1], poly):
                    return True
                for k in range(n):
                    p0, p1 = poly[k], poly[(k + 1) % n]
                    if seg_to_seg_dist(a, b, p0, p1) < pad_m or seg_intersects(ra, rb, p0, p1):
                        return True
            else:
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
        pad_m: float = 0.0,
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
            if d < best_clear_d and not seg_hits_bpolys(origin_pt, c, bpolys, pad_m=pad_m):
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
        prom_walk_segs = [
            (e["points"][0], e["points"][-1])
            for e in raw_edges
            if e["is_new_in_scenario"]
        ]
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
            arterial_road_segs=arterial_road_segs,
            minor_road_segs=minor_road_segs,
            prom_walk_segs=prom_walk_segs,
        )
        interventions.extend(infill_interventions)

        infill_bpolys = [
            (poly_bbox([(p[0], p[1]) for p in b["footprint"]]), [(p[0], p[1]) for p in b["footprint"]])
            for b in infill_buildings
        ]
        all_s3_bpolys = osm_bpolys + infill_bpolys

        def _seg_cuts_bpoly_interior(p1: tuple[float, float], p2: tuple[float, float], poly: list[tuple[float, float]]) -> bool:
            for frac in (0.2, 0.35, 0.5, 0.65, 0.8):
                pt = (p1[0] + (p2[0] - p1[0]) * frac, p1[1] + (p2[1] - p1[1]) * frac)
                if point_in_poly(pt[0], pt[1], poly):
                    return True
            t1 = (p1[0] + (p2[0] - p1[0]) * 0.05, p1[1] + (p2[1] - p1[1]) * 0.05)
            t2 = (p1[0] + (p2[0] - p1[0]) * 0.95, p1[1] + (p2[1] - p1[1]) * 0.95)
            crossings = 0
            n = len(poly)
            for k in range(n):
                if seg_intersects(t1, t2, poly[k], poly[(k + 1) % n]):
                    crossings += 1
                    if crossings >= 2:
                        return True
            return False

        # Drop raw OSM non-bridge service/footway/path/unclassified segments cutting through newly placed infill wings
        pruned_raw_edges: list[dict[str, Any]] = []
        for re_item in raw_edges:
            if (
                not re_item["is_new_in_scenario"]
                and not re_item["is_bridge"]
                and re_item["highway"] in ("service", "footway", "path", "unclassified", "cycleway", "track")
            ):
                pa, pb = re_item["points"][0], re_item["points"][-1]
                sbb = (min(pa[0], pb[0]), min(pa[1], pb[1]), max(pa[0], pb[0]), max(pa[1], pb[1]))
                hits_infill = False
                for pbb, ppoly in infill_bpolys:
                    if not (sbb[2] < pbb[0] or pbb[2] < sbb[0] or sbb[3] < pbb[1] or pbb[3] < sbb[1]):
                        if _seg_cuts_bpoly_interior(pa, pb, ppoly):
                            hits_infill = True
                            break
                if hits_infill:
                    continue
            pruned_raw_edges.append(re_item)
        raw_edges = pruned_raw_edges

        # Add street-aligned infill grid edges (strict building-free guard across all parcels!)
        pt_to_key: dict[tuple[float, float], Any] = {}
        for pa, pb, sh, kind in infill_walk_links:
            if dist2d(pa, pb) > 65.0 or seg_hits_bpolys(pa, pb, all_s3_bpolys, pad_m=0.45):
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

        # Stitch infill perimeter nodes cleanly into adjacent real OSM streets (strictly <= 65m, building-free!)
        for pt, k_inf in list(pt_to_key.items()):
            s_inf = side_of_rail(pt)
            k_osm = nearest_clear_node(
                pt,
                pt,
                65.0,
                all_s3_bpolys,
                predicate=lambda k, c, si=s_inf: k[0] == "osm" and (side_of_rail(c) * si > 0),
                pad_m=0.45,
            )
            if k_osm is not None and dist2d(pt, node_coords[k_osm]) <= 65.0:
                if not seg_crosses_polyline(pt, node_coords[k_osm], rail_poly)[0] and not seg_hits_bpolys(pt, node_coords[k_osm], all_s3_bpolys, pad_m=0.45):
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
                    if not seg_crosses_polyline(pa, pb, rail_poly)[0] and not seg_hits_bpolys(pa, pb, all_s3_bpolys, pad_m=0.45):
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
                pad_m=0.45,
            )
            k_ne_net = nearest_clear_node(
                pt_ne,
                pt_ne,
                68.0,
                all_s3_bpolys,
                predicate=lambda k, c, ka=k_a, kb=k_b: k not in (ka, kb) and side_of_rail(c) > 0,
                pad_m=0.45,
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
                pad_m=0.45,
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
            ka = nearest_clear_node(pa, pa, 45.0, all_s3_bpolys, pad_m=0.45)
            kb = nearest_clear_node(pb, pb, 45.0, all_s3_bpolys, pad_m=0.45)
            if ka and kb and ka != kb and dist2d(node_coords[ka], node_coords[kb]) <= 68.0:
                if not seg_crosses_polyline(node_coords[ka], node_coords[kb], rail_poly)[0] and not seg_hits_bpolys(node_coords[ka], node_coords[kb], all_s3_bpolys, pad_m=0.45):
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

        # Drop any non-corridor synthetic connector whose r1()-rounded endpoints clip a building
        raw_edges = [
            e
            for e in raw_edges
            if not (
                e["is_new_in_scenario"]
                and not e["is_bridge"]
                and not e["corridor_tag"]
                and seg_hits_bpolys(
                    (r1(e["points"][0][0]), r1(e["points"][0][1])),
                    (r1(e["points"][-1][0]), r1(e["points"][-1][1])),
                    all_s3_bpolys,
                    pad_m=0.1,
                )
            )
        ]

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
