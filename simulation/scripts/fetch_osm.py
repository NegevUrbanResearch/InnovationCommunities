#!/usr/bin/env python3
"""Fetch real OpenStreetMap data for the Beer Sheva Innovation District.

Queries Overpass API (with mirror fallbacks) and writes raw OSM elements to
`simulation/data/osm_raw.json` so `build_world.py` runs 100%
offline and reproducibly. Uses Python stdlib only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_BBOX = (31.2555, 34.7935, 31.2715, 34.8190)  # south, west, north, east

OVERPASS_ENDPOINTS = [
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]

SIM_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUT = SIM_DIR / "data" / "osm_raw.json"


def build_query(bbox: tuple[float, float, float, float]) -> str:
    s, w, n, e = bbox
    b = f"{s},{w},{n},{e}"
    return f"""[out:json][timeout:90];
(
  way["highway"]({b});
  way["building"]({b});
  relation["building"]({b});
  way["railway"]({b});
  node["railway"]({b});
  way["barrier"]({b});
  node["barrier"]({b});
  node["entrance"]({b});
  node["highway"="crossing"]({b});
  node["highway"="bus_stop"]({b});
  node["amenity"]({b});
  way["amenity"]({b});
  relation["amenity"]({b});
  node["shop"]({b});
  way["shop"]({b});
  node["public_transport"]({b});
  way["public_transport"]({b});
  way["landuse"]({b});
  relation["landuse"]({b});
  way["leisure"]({b});
  way["man_made"="bridge"]({b});
  way["bridge"]({b});
  node["place"]({b});
  node["office"]({b});
  way["office"]({b});
);
(._;>;);
out body;
"""


def fetch_overpass(query: str, timeout: int = 90) -> tuple[str, dict]:
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    headers = {
        "User-Agent": "InnovationCommunities/1.0 (urban-abm-research)",
        "Accept": "application/json",
    }
    errors: list[str] = []
    for attempt in range(2):
        for endpoint in OVERPASS_ENDPOINTS:
            try:
                req = urllib.request.Request(endpoint, data=data, headers=headers, method="POST")
                print(f"[fetch_osm] querying {endpoint} (attempt {attempt + 1})...", flush=True)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = resp.read().decode("utf-8")
                payload = json.loads(body)
                elems = payload.get("elements", [])
                if not elems:
                    raise RuntimeError("Empty elements list returned")
                print(f"[fetch_osm] success from {endpoint}: {len(elems)} elements", flush=True)
                return endpoint, payload
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, RuntimeError) as exc:
                msg = f"{endpoint}: {exc}"
                print(f"[fetch_osm] failed: {msg}", file=sys.stderr, flush=True)
                errors.append(msg)
                time.sleep(2 * (attempt + 1))
    raise RuntimeError("All Overpass mirrors failed:\n  " + "\n  ".join(errors))


def summarize(elements: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {
        "total": len(elements),
        "nodes": 0,
        "ways": 0,
        "relations": 0,
        "highways": 0,
        "buildings": 0,
        "railways": 0,
        "barriers": 0,
        "amenities": 0,
        "shops": 0,
    }
    for el in elements:
        t = el.get("type")
        if t == "node":
            counts["nodes"] += 1
        elif t == "way":
            counts["ways"] += 1
        elif t == "relation":
            counts["relations"] += 1
        tags = el.get("tags") or {}
        if "highway" in tags and t == "way":
            counts["highways"] += 1
        if "building" in tags:
            counts["buildings"] += 1
        if "railway" in tags and t == "way":
            counts["railways"] += 1
        if "barrier" in tags:
            counts["barriers"] += 1
        if "amenity" in tags:
            counts["amenities"] += 1
        if "shop" in tags:
            counts["shops"] += 1
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch OSM data for Beer Sheva Innovation District.")
    parser.add_argument(
        "--bbox",
        type=float,
        nargs=4,
        metavar=("SOUTH", "WEST", "NORTH", "EAST"),
        default=list(DEFAULT_BBOX),
        help="WGS84 bounding box [south west north east]",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output JSON path")
    parser.add_argument("--force", action="store_true", help="Re-fetch even if output exists")
    args = parser.parse_args()

    bbox = tuple(float(v) for v in args.bbox)
    out_path: Path = args.out
    if out_path.exists() and not args.force:
        print(f"[fetch_osm] {out_path} already exists (use --force to re-fetch).")
        return 0

    query = build_query(bbox)
    endpoint, payload = fetch_overpass(query)
    elements = payload.get("elements", [])
    counts = summarize(elements)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    result = {
        "fetched_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "endpoint": endpoint,
        "bbox": list(bbox),
        "summary": counts,
        "elements": elements,
    }
    out_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"[fetch_osm] wrote {out_path} ({size_mb:.2f} MB) summary={counts}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
