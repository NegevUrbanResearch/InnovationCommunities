#!/usr/bin/env python3
"""Write a revised population_spec.json into the QGIS GeoPackage (single source of truth).

The GeoPackage holds the numbers (`sim_archetypes`, `sim_origin_matrix`, `sim_citations`);
sync_from_qgis.synthesize_population_spec() rebuilds population_spec.json from them on every run.
Narrative provenance that has no column in those tables (archetype_derivation, origin_derivation,
resident_census_profile, rail_calibration notes and GPS figures, s3_infill_capacity notes and
per-source `also_used_for`) goes to data/population_provenance.json, which
synthesize_population_spec() merges back in.

Pipeline (all inputs aggregate; no raw GPS or census microdata):
  build_origin_buckets.py   -> data/origin_buckets_cbs.csv
  derive_origins.py         -> derived_origins.json (aggregate shares)
  apply_census_residents.py -> spec with CBS 2022 resident layer
  apply_gps_origins.py      -> spec with GPS origin matrix and rail target
  write_spec_to_gpkg.py     -> street_networks.gpkg + population_provenance.json   (this script)

Usage:
  python3 scripts/write_spec_to_gpkg.py --spec revised_population_spec.json [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parent.parent
DEFAULT_GPKG = SIM_DIR / "data" / "qgis" / "street_networks.gpkg"
DEFAULT_PROVENANCE = SIM_DIR / "data" / "population_provenance.json"

ARCH = ["bgu_student", "bgu_faculty", "gavyam_worker", "soroka_staff", "soroka_visitor", "district_resident"]
OB = ["center_israel_train", "greater_beersheba_commuter", "adjacent_neighborhood_b", "district_live_work"]
SCENARIOS = ["baseline", "open_boulevard", "connected_mixed_use"]
CONV_COLS = {
    "s3_conv_train": "from_center_israel_train",
    "s3_conv_car": "from_greater_beersheba_commuter",
    "s3_conv_neighb": "from_adjacent_neighborhood_b",
}
CITATION_COLS = ("source_id", "title", "organization", "url", "year", "figure_used")

# Keys of rail_calibration / s3_infill_capacity that synthesize_population_spec() does not compute.
RAIL_PROVENANCE_KEYS = (
    "estimated_outbound_resident_trips",
    "modeled_total_station_weekday_trips",
    "gps_observed_rail_arrivals_2019_2020",
    "gps_center_of_israel_arrivals_any_mode_2019_2020",
    "notes",
)


def check_spec(spec: dict) -> None:
    counts = spec["archetype_counts"]
    total = int(spec["total_daily_population"])
    if sum(counts.values()) != total:
        raise ValueError(f"archetype_counts sum {sum(counts.values())} != total_daily_population {total}")
    for sc in SCENARIOS:
        rows = spec["origin_matrix_by_scenario"][sc]["counts"]
        for a in ARCH:
            if sum(rows[a].values()) != counts[a]:
                raise ValueError(f"{sc}/{a}: origin row sums to {sum(rows[a].values())}, archetype count {counts[a]}")


def write_gpkg(spec: dict, gpkg: Path, dry_run: bool) -> list[str]:
    log: list[str] = []
    conn = sqlite3.connect(str(gpkg))
    try:
        cur = conn.cursor()
        for a in ARCH:
            conv = spec["s3_conversion_rates"][a]
            vals = {"baseline_daily_pop": int(spec["archetype_counts"][a])}
            vals.update({col: float(conv[key]) for col, key in CONV_COLS.items()})
            old = cur.execute(
                f"SELECT {', '.join(vals)} FROM sim_archetypes WHERE archetype_id = ?", (a,)
            ).fetchone()
            if old is None:
                raise KeyError(f"sim_archetypes has no row for {a}")
            if tuple(old) != tuple(vals.values()):
                log.append(f"sim_archetypes[{a}]: {dict(zip(vals, old))} -> {vals}")
            cur.execute(
                f"UPDATE sim_archetypes SET {', '.join(f'{k} = ?' for k in vals)} WHERE archetype_id = ?",
                (*vals.values(), a),
            )
        for sc in SCENARIOS:
            for a in ARCH:
                row = spec["origin_matrix_by_scenario"][sc]["counts"][a]
                vals = [int(row[ob]) for ob in OB]
                old = cur.execute(
                    f"SELECT {', '.join(OB)} FROM sim_origin_matrix WHERE scenario = ? AND archetype_id = ?", (sc, a)
                ).fetchone()
                if old is None:
                    raise KeyError(f"sim_origin_matrix has no row for {sc}/{a}")
                if list(old) != vals:
                    log.append(f"sim_origin_matrix[{sc}/{a}]: {list(old)} -> {vals}")
                cur.execute(
                    f"UPDATE sim_origin_matrix SET {', '.join(f'{ob} = ?' for ob in OB)} "
                    "WHERE scenario = ? AND archetype_id = ?",
                    (*vals, sc, a),
                )
        log.extend(write_portal_inflows(cur, spec))
        have = {r[0] for r in cur.execute("SELECT source_id FROM sim_citations")}
        for src in spec.get("sources", []):
            rec = (src["id"], src["title"], src.get("organization", ""), src.get("url", ""), src.get("year"), src.get("figure_used", ""))
            if src["id"] in have:
                old = cur.execute(
                    f"SELECT {', '.join(CITATION_COLS)} FROM sim_citations WHERE source_id = ?", (src["id"],)
                ).fetchone()
                if tuple(old) != rec:
                    log.append(f"sim_citations[{src['id']}]: updated")
                    cur.execute(
                        f"UPDATE sim_citations SET {', '.join(f'{c} = ?' for c in CITATION_COLS[1:])} WHERE source_id = ?",
                        (*rec[1:], src["id"]),
                    )
            else:
                log.append(f"sim_citations[{src['id']}]: added")
                cur.execute(
                    f"INSERT INTO sim_citations ({', '.join(CITATION_COLS)}) VALUES (?, ?, ?, ?, ?, ?)", rec
                )
        if dry_run:
            conn.rollback()
        else:
            conn.commit()
    finally:
        conn.close()
    return log


def _allocate(total: int, weights: dict[str, float]) -> dict[str, int]:
    """Largest-remainder integer allocation (same rule as population._allocate_counts)."""
    tw = sum(weights.values())
    raw = {k: total * w / tw for k, w in weights.items()}
    out = {k: int(v) for k, v in raw.items()}
    for k in sorted(raw, key=lambda k: raw[k] - int(raw[k]), reverse=True)[: total - sum(out.values())]:
        out[k] += 1
    return out


def write_portal_inflows(cur: sqlite3.Cursor, spec: dict) -> list[str]:
    """Keep `simulation_entry_points` daily inflows equal to the origin-matrix bucket totals.

    population.py rescales the matrix to the portal inflows whenever they differ by more than 1 %,
    so the two must move together. Each bucket total is split across its active portals by `weight`
    (the corridor shares already in the table); flows stay symmetric (outflow = inflow).
    """
    log: list[str] = []
    rows = cur.execute(
        "SELECT portal_id, origin_bucket, weight FROM simulation_entry_points WHERE active = 1"
    ).fetchall()
    for prefix, sc in (("s1", "baseline"), ("s2", "open_boulevard"), ("s3", "connected_mixed_use")):
        totals = spec["origin_matrix_by_scenario"][sc]["counts"]
        for ob in OB[:3]:
            target = sum(int(totals[a][ob]) for a in ARCH)
            portals = {pid: float(w or 0.0) for pid, b, w in rows if b == ob}
            if not portals:
                continue
            for pid, val in _allocate(target, portals).items():
                old = cur.execute(
                    f"SELECT {prefix}_daily_inflow FROM simulation_entry_points WHERE portal_id = ?", (pid,)
                ).fetchone()[0]
                if old != val:
                    log.append(f"simulation_entry_points[{pid}].{prefix}_daily_inflow: {old} -> {val}")
                cur.execute(
                    f"UPDATE simulation_entry_points SET {prefix}_daily_inflow = ?, {prefix}_daily_outflow = ?, "
                    f"{prefix}_daily_total = ? WHERE portal_id = ?",
                    (val, val, 2 * val, pid),
                )
    rail = spec.get("rail_calibration") or {}
    if "notes" in rail:
        s1 = sum(int(spec["origin_matrix_by_scenario"]["baseline"]["counts"][a]["center_israel_train"]) for a in ARCH)
        s3 = sum(int(spec["origin_matrix_by_scenario"]["connected_mixed_use"]["counts"][a]["center_israel_train"]) for a in ARCH)
        note = (
            f"Israel Railways Station 7300. {s1:,} inbound district rail commuters/day in S1/S2 (working target, "
            f"Noam 2026-12-03; Decell/PGL GPS observed 660/day in 2019-20); {s3:,} in S3 after live-work conversion. "
            "See population_provenance.json rail_calibration."
        )
        cur.execute(
            "UPDATE simulation_entry_points SET notes = ? WHERE origin_bucket = 'center_israel_train' AND active = 1",
            (note,),
        )
    return log


def provenance(spec: dict) -> dict:
    out: dict = {
        "schema_version": spec.get("schema_version", "4.0"),
        "about": "Narrative provenance merged into population_spec.json by sync_from_qgis.synthesize_population_spec(). "
        "Numbers live in data/qgis/street_networks.gpkg (sim_archetypes, sim_origin_matrix, sim_citations); "
        "regenerate this file with scripts/write_spec_to_gpkg.py.",
    }
    for key in ("archetype_derivation", "origin_derivation", "resident_census_profile"):
        if key in spec:
            out[key] = spec[key]
    rc = spec.get("rail_calibration") or {}
    out["rail_calibration"] = {k: rc[k] for k in RAIL_PROVENANCE_KEYS if k in rc}
    deltas = spec.get("s3_commute_deltas") or {}
    if "conversion_scale_factor_vs_schema_4_0" in deltas:
        out["s3_commute_deltas"] = {"conversion_scale_factor_vs_schema_4_0": deltas["conversion_scale_factor_vs_schema_4_0"]}
    if spec.get("s3_infill_capacity"):
        out["s3_infill_capacity"] = spec["s3_infill_capacity"]
    extra = {s["id"]: {k: v for k, v in s.items() if k not in ("id", *CITATION_COLS)} for s in spec.get("sources", [])}
    extra = {k: v for k, v in extra.items() if v}
    if extra:
        out["source_extras"] = extra
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spec", type=Path, required=True)
    ap.add_argument("--gpkg", type=Path, default=DEFAULT_GPKG)
    ap.add_argument("--provenance", type=Path, default=DEFAULT_PROVENANCE)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    spec = json.loads(a.spec.read_text(encoding="utf-8"))
    check_spec(spec)
    for line in write_gpkg(spec, a.gpkg, a.dry_run):
        print(line)
    if not a.dry_run:
        a.provenance.write_text(json.dumps(provenance(spec), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {a.gpkg} and {a.provenance}")
    else:
        print("dry run: nothing written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
