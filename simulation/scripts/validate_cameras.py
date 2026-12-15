#!/usr/bin/env python3
"""Compare model hourly person crossings with pedestrian camera counts (validation, not calibration).

Camera aggregates: --camera-counts PATH, default data/camera_counts_2026.json (Noam,
parametrization-datasets; hourly person crossings, header "from 16/06/2026-17/06/2026", method
undocumented, treated as one average day). The file is not tracked in git (source data owned by
Noam); ask the project owner for it.

Model side, from a run directory (<runs-dir>/<scenario>/replay_data.json.gz, field
edge_hourly_flow = edge entries per hour for the full population):
  - edge camera (High-Tech Bridge): entries into the camera edge, either direction. The edge is
    found by geometry (same end points as edge `edge_id` of the baseline world), so ids that differ
    between worlds still match.
  - junction camera (Junction 52): person passages through the graph nodes within `radius_m` of
    the camera point = (entries into edges with exactly one end in that node set) / 2.

Reported per camera: model vs camera per hour bin, model/camera ratio per bin and in total, and the
Pearson correlation of the hourly shapes (shares of the daily total).

Usage: python3 scripts/validate_cameras.py --runs-dir data/runs-live [--scenario baseline]
       [--camera-counts data/camera_counts_2026.json] [--json out.json]
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
DEFAULT_CAMERA_COUNTS = DATA / "camera_counts_2026.json"


def _bin_hours(label: str) -> range:
    a, b = label.split("-")
    return range(int(a), int(b))


def _pearson(a, b) -> float:
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    va = math.sqrt(sum((x - ma) ** 2 for x in a))
    vb = math.sqrt(sum((y - mb) ** 2 for y in b))
    return cov / (va * vb) if va and vb else float("nan")


def _lonlat_to_xy(meta: dict, lon: float, lat: float):
    return (lon - meta["lon0"]) * meta["meters_per_deg_lon"], (lat - meta["lat0"]) * meta["meters_per_deg_lat"]


def _edge_by_geometry(world: dict, ref_edge: dict):
    ends = {tuple(ref_edge["points"][0]), tuple(ref_edge["points"][-1])}
    for e in world["edges"]:
        if {tuple(e["points"][0]), tuple(e["points"][-1])} == ends:
            return e
    return None


def model_hourly(world: dict, base_world: dict, flows: dict, cam: dict) -> list:
    m = cam["model_match"]
    if m["type"] == "edge":
        ref = next(e for e in base_world["edges"] if e["id"] == m["edge_id"])
        e = _edge_by_geometry(world, ref)
        if e is None:
            raise SystemExit(f"camera edge {m['edge_id']} not found by geometry in {world['meta']['scenario_id']}")
        return [float(v) for v in flows.get(str(e["id"]), [0] * 24)]
    x, y = _lonlat_to_xy(world["meta"], *cam["lonlat"])
    r = float(m["radius_m"])
    cluster = {n["id"] for n in world["nodes"] if math.hypot(n["x"] - x, n["y"] - y) <= r}
    if not cluster:
        nearest = min(world["nodes"], key=lambda n: math.hypot(n["x"] - x, n["y"] - y))
        cluster = {nearest["id"]}
    out = [0.0] * 24
    for e in world["edges"]:
        if (e["u"] in cluster) != (e["v"] in cluster):
            for h, v in enumerate(flows.get(str(e["id"]), ())):
                out[h] += v / 2.0
    return out


def load_camera_counts(path: Path) -> dict:
    if not Path(path).is_file():
        raise SystemExit(
            f"validate_cameras: camera counts file not found: {path}\n"
            "It holds Noam's hourly pedestrian camera aggregates and is not tracked in git; "
            "obtain it from the project owner or pass --camera-counts PATH."
        )
    return json.load(open(path, encoding="utf-8"))


def load_worlds(scenario: str) -> tuple[dict, dict]:
    """World JSONs for `scenario` and baseline: from data/ when present, else materialized from the
    QGIS GeoPackage into a temporary directory (the repository keeps no persistent world JSONs)."""
    names = {scenario, "baseline"}
    if all((DATA / f"world_{sid}.json").exists() for sid in names):
        src = {sid: json.load(open(DATA / f"world_{sid}.json", encoding="utf-8")) for sid in names}
        return src[scenario], src["baseline"]
    import sys
    import tempfile

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from sync_from_qgis import sync_from_qgis

    with tempfile.TemporaryDirectory(prefix="incom_cam_") as tmp:
        sync_from_qgis(out_dir=Path(tmp), scenarios=sorted(names), skip_context=True, verbose=False)
        src = {sid: json.load(open(Path(tmp) / f"world_{sid}.json", encoding="utf-8")) for sid in names}
    return src[scenario], src["baseline"]


def compare(runs_dir: Path, scenario: str, camera_counts: Path = DEFAULT_CAMERA_COUNTS) -> dict:
    cams = load_camera_counts(camera_counts)
    world, base_world = load_worlds(scenario)
    replay = json.load(gzip.open(runs_dir / scenario / "replay_data.json.gz"))
    flows = replay["edge_hourly_flow"]
    bins = cams["hour_bins"]
    res = {"runs_dir": str(runs_dir), "scenario": scenario, "cameras": {}}
    for cid, cam in cams["cameras"].items():
        hourly = model_hourly(world, base_world, flows, cam)
        mod = [sum(hourly[h] for h in _bin_hours(b)) for b in bins]
        obs = [float(v) for v in cam["counts"]]
        tm, to = sum(mod), sum(obs)
        res["cameras"][cid] = {
            "label": cam["label"],
            "bins": bins,
            "model": [round(v) for v in mod],
            "camera": [int(v) for v in obs],
            "ratio_model_camera": [round(a / b, 2) if b else None for a, b in zip(mod, obs)],
            "total_model": round(tm),
            "total_camera": int(to),
            "total_ratio": round(tm / to, 2) if to else None,
            "shape_correlation": round(_pearson([v / tm for v in mod], [v / to for v in obs]), 3) if tm and to else None,
        }
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs-dir", default=str(DATA / "runs-live"))
    ap.add_argument("--scenario", default="baseline")
    ap.add_argument("--camera-counts", default=str(DEFAULT_CAMERA_COUNTS),
                    help="camera aggregates JSON (default: data/camera_counts_2026.json)")
    ap.add_argument("--json", help="write the comparison to this file")
    a = ap.parse_args()
    res = compare(Path(a.runs_dir), a.scenario, Path(a.camera_counts))
    print(f"== cameras vs model: {res['runs_dir']} / {res['scenario']}")
    for cid, c in res["cameras"].items():
        print(f"-- {c['label']}: model {c['total_model']:,} vs camera {c['total_camera']:,} "
              f"(ratio {c['total_ratio']}), hourly shape r = {c['shape_correlation']}")
        print("   bin    " + " ".join(f"{b:>6}" for b in c["bins"]))
        print("   model  " + " ".join(f"{v:>6}" for v in c["model"]))
        print("   camera " + " ".join(f"{v:>6}" for v in c["camera"]))
        print("   ratio  " + " ".join(f"{(v if v is not None else '-'):>6}" for v in c["ratio_model_camera"]))
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
