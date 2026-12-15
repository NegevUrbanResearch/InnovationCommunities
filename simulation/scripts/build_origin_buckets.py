#!/usr/bin/env python3
"""Assign every CBS statistical area (and every city-level origin) to an origin bucket.

Inputs (not stored in the repo):
  --zones   zones.geojson from Noam's parametrization-datasets (CBS 2019 statistical
            areas, EPSG:2039). Public CBS geography, delivered by PGL/Decell.
  --spec    simulation/data/population_spec.json (for district_bbox).
  (population_spec.json is ephemeral since the GeoPackage became the source of truth: materialize it with
   `python3 scripts/sync_from_qgis.py --out-dir /tmp/qgis_out`, then write results back with write_spec_to_gpkg.py)

Output:
  simulation/data/origin_buckets_cbs.csv with one row per CBS area:
  zone_code, locality, lat, lon, dist_to_district_m, proposed_bucket, spec_bucket

Bucket rules (centroid of each area; Beer-Sheva locality code 9000):
  district_live_work       centroid inside district_bbox
  adjacent_neighborhood_b  Beer-Sheva area within --ring-m of the bbox (default 1000 m)
  beersheba_city_commuter  any other Beer-Sheva area
  negev_periphery_commuter outside Beer-Sheva, latitude <= --center-lat (default 31.70)
  center_israel            outside Beer-Sheva, latitude > --center-lat
spec_bucket maps the two commuter buckets back to the schema-4.0 names
(greater_beersheba_commuter, center_israel_train) so the current generator keeps working.

Requires pyproj.
"""
import argparse
import csv
import json
import math

from pyproj import Transformer

BEERSHEVA_PREFIX = "9000"
SPEC_BUCKET = {
    "district_live_work": "district_live_work",
    "adjacent_neighborhood_b": "adjacent_neighborhood_b",
    "beersheba_city_commuter": "greater_beersheba_commuter",
    "negev_periphery_commuter": "greater_beersheba_commuter",
    "center_israel": "center_israel_train",
}


def iter_points(coords):
    if isinstance(coords[0], (int, float)):
        yield coords
    else:
        for c in coords:
            yield from iter_points(c)


def dist_to_bbox_m(lat, lon, bbox):
    lat0, lon0, lat1, lon1 = bbox
    dlat = max(lat0 - lat, 0.0, lat - lat1)
    dlon = max(lon0 - lon, 0.0, lon - lon1)
    m_per_deg_lat = 110_574.0
    m_per_deg_lon = 111_320.0 * math.cos(math.radians(lat))
    return math.hypot(dlat * m_per_deg_lat, dlon * m_per_deg_lon)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--zones", required=True)
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ring-m", type=float, default=1000.0)
    ap.add_argument("--center-lat", type=float, default=31.70)
    a = ap.parse_args()

    bbox = json.load(open(a.spec, encoding="utf-8"))["district_bbox"]
    to_wgs = Transformer.from_crs(2039, 4326, always_xy=True)
    gj = json.load(open(a.zones, encoding="utf-8"))

    rows = []
    for ft in gj["features"]:
        p = ft["properties"]
        pts = list(iter_points(ft["geometry"]["coordinates"]))
        x = sum(q[0] for q in pts) / len(pts)
        y = sum(q[1] for q in pts) / len(pts)
        lon, lat = to_wgs.transform(x, y)
        code = p["YISHUV_STAT11"]
        d = dist_to_bbox_m(lat, lon, bbox)
        if d == 0.0:
            b = "district_live_work"
        elif code.startswith(BEERSHEVA_PREFIX):
            b = "adjacent_neighborhood_b" if d <= a.ring_m else "beersheba_city_commuter"
        elif lat <= a.center_lat:
            b = "negev_periphery_commuter"
        else:
            b = "center_israel"
        rows.append({
            "zone_code": code,
            "locality": p["SHEM_YISHUV_ENGLISH"],
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "dist_to_district_m": round(d),
            "proposed_bucket": b,
            "spec_bucket": SPEC_BUCKET[b],
        })

    rows.sort(key=lambda r: r["zone_code"])
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    counts = {}
    for r in rows:
        counts[r["proposed_bucket"]] = counts.get(r["proposed_bucket"], 0) + 1
    print(f"wrote {len(rows)} areas to {a.out}: {counts}")


if __name__ == "__main__":
    main()
