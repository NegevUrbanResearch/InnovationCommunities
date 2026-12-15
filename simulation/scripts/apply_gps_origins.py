#!/usr/bin/env python3
"""Rebuild origin_matrix_by_scenario, s3_conversion_rates, s3_commute_deltas and
rail_calibration in population_spec.json from GPS-derived origin shares.

Inputs:
  --spec      simulation/data/population_spec.json (schema 4.0; archetype_counts are kept)
  (population_spec.json is ephemeral since the GeoPackage became the source of truth: materialize it with
   `python3 scripts/sync_from_qgis.py --out-dir /tmp/qgis_out`, then write results back with write_spec_to_gpkg.py)
  --derived   output of derive_origins.py (aggregate shares only; no raw data)
  --rail      working target for daily inbound rail commuters (default 1000; Noam, 2026-12-03)
Output:
  --out       revised population_spec.json

Method
  1. Baseline origin shares per archetype come from Decell/PGL StageB1 arrivals:
       bgu_student, bgu_faculty <- BGU, purpose Work (students fall under Work in
                                   Decell's definition; the data cannot split them)
       gavyam_worker            <- Gav-Yam, Work
       soroka_staff             <- Soroka, Work
       soroka_visitor           <- Soroka, Other
       district_resident        <- unchanged (not observed by the GPS study)
     Buckets: district_live_work and adjacent_neighborhood_b map 1:1; Beer-Sheva city,
     Negev periphery, unmapped and the non-rail part of center-of-Israel origins go to
     greater_beersheba_commuter (road arrivals).
  2. center_israel_train (rail arrivals) is set to the --rail target and split across
     archetypes in proportion to each archetype's GPS center-of-Israel arrivals; the
     rest of each archetype's center origins stay in greater_beersheba_commuter.
  3. Connected Mixed-Use (S3): the schema-4.0 per-archetype conversion rates of the
     job-affiliated archetypes are scaled by one factor k so that new live-work people equal
     s3_commute_deltas.new_live_work_residents (the infill-capacity figure, 7,265), keeping
     the original relative pattern; scaled rates are capped at 0.95. Only job-affiliated
     archetypes are scaled by k; district_resident keeps the schema-4.0 rates (no job tie to
     justify a larger relocation rate).
  4. S1 and S2 share the same matrix (paired identity across scenarios).
"""
import argparse
import copy
import json

ARCH = ["bgu_student", "bgu_faculty", "gavyam_worker", "soroka_staff", "soroka_visitor", "district_resident"]
OB = ["center_israel_train", "greater_beersheba_commuter", "adjacent_neighborhood_b", "district_live_work"]
GPS_GROUP = {
    "bgu_student": ("bgu", "Work"),
    "bgu_faculty": ("bgu", "Work"),
    "gavyam_worker": ("gavyam", "Work"),
    "soroka_staff": ("soroka", "Work"),
    "soroka_visitor": ("soroka", "Other"),
}


def allocate(total, weights):
    """Largest-remainder integer allocation (same rule as population._allocate_counts)."""
    tw = sum(weights.values())
    raw = {k: total * w / tw for k, w in weights.items()}
    out = {k: int(v) for k, v in raw.items()}
    rem = total - sum(out.values())
    for k in sorted(raw, key=lambda k: raw[k] - int(raw[k]), reverse=True)[:rem]:
        out[k] += 1
    return out


def block(counts, arch_counts):
    probs = {a: {o: round(counts[a][o] / arch_counts[a], 6) for o in OB} for a in ARCH}
    for a in ARCH:  # make each row sum to exactly 1 after rounding
        drift = round(1.0 - sum(probs[a].values()), 6)
        top = max(OB, key=lambda o: probs[a][o])
        probs[a][top] = round(probs[a][top] + drift, 6)
    tot = {o: sum(counts[a][o] for a in ARCH) for o in OB}
    n = sum(arch_counts.values())
    ext = tot["center_israel_train"] + tot["greater_beersheba_commuter"]
    return {
        "counts": counts,
        "probabilities": probs,
        "totals_by_origin": tot,
        "shares_by_origin": {o: round(tot[o] / n, 6) for o in OB},
        "external_commuters": ext,
        "external_commute_share": round(ext / n, 6),
        "self_containment_count": n - ext,
        "self_containment_share": round((n - ext) / n, 6),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spec", required=True)
    ap.add_argument("--derived", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--rail", type=int, default=1000)
    a = ap.parse_args()

    spec = json.load(open(a.spec, encoding="utf-8"))
    der = json.load(open(a.derived, encoding="utf-8"))["institutions"]
    n_arch = spec["archetype_counts"]
    old_base = spec["origin_matrix_by_scenario"]["baseline"]["probabilities"]

    # 1. GPS shares per archetype (5-way proposed buckets)
    gps = {}
    for arch, (inst, purpose) in GPS_GROUP.items():
        gps[arch] = der[inst][purpose]["proposed_bucket_shares"]

    # 2. rail split
    center_people = {arch: n_arch[arch] * gps[arch].get("center_israel", 0.0) for arch in GPS_GROUP}
    rail = allocate(a.rail, center_people)

    base = {}
    for arch in ARCH:
        if arch not in GPS_GROUP:
            base[arch] = allocate(n_arch[arch], {o: old_base[arch][o] for o in OB})
            continue
        s = gps[arch]
        local = allocate(n_arch[arch] - rail[arch], {
            "district_live_work": s.get("district_live_work", 0.0),
            "adjacent_neighborhood_b": s.get("adjacent_neighborhood_b", 0.0),
            "road": 1.0 - s.get("district_live_work", 0.0) - s.get("adjacent_neighborhood_b", 0.0),
        })
        base[arch] = {
            "center_israel_train": rail[arch],
            "greater_beersheba_commuter": local["road"],
            "adjacent_neighborhood_b": local["adjacent_neighborhood_b"],
            "district_live_work": local["district_live_work"],
        }

    # 3. S3 conversion scaled to the infill-capacity target
    target = int(spec["s3_commute_deltas"]["new_live_work_residents"])
    old_rates = spec["s3_conversion_rates"]
    src = ["center_israel_train", "greater_beersheba_commuter", "adjacent_neighborhood_b"]

    def rate(x, o, k):
        # district_resident has no job tie in the district: keep its schema-4.0 rate unscaled.
        old = old_rates[x]["from_" + o]
        return old if x == "district_resident" else min(0.95, old * k)

    def converted(k):
        return sum(base[x][o] * rate(x, o, k) for x in ARCH for o in src)

    lo, hi = 0.0, 10.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if converted(mid) < target else (lo, mid)
    k = (lo + hi) / 2
    rates = {x: {"from_" + o: round(rate(x, o, k), 4) for o in src} for x in ARCH}

    s3 = {}
    for x in ARCH:
        row = {}
        moved = 0
        for o in src:
            stay = round(base[x][o] * (1 - rates[x]["from_" + o]))
            row[o] = stay
            moved += base[x][o] - stay
        row["district_live_work"] = base[x]["district_live_work"] + moved
        s3[x] = {o: row[o] for o in OB}

    out = copy.deepcopy(spec)
    b1 = block(base, n_arch)
    out["origin_matrix_by_scenario"] = {
        "baseline": b1,
        "open_boulevard": copy.deepcopy(b1),
        "connected_mixed_use": block(s3, n_arch),
    }
    out["s3_conversion_rates"] = rates

    t1 = b1["totals_by_origin"]
    t3 = out["origin_matrix_by_scenario"]["connected_mixed_use"]["totals_by_origin"]
    rail_saved = t1["center_israel_train"] - t3["center_israel_train"]
    gbs_saved = t1["greater_beersheba_commuter"] - t3["greater_beersheba_commuter"]
    out["s3_commute_deltas"] = {
        "rail_commuters_saved": rail_saved,
        "rail_commuters_delta_pct": round(-100 * rail_saved / t1["center_israel_train"], 2),
        "daily_rail_legs_saved": 2 * rail_saved,
        "greater_beersheba_commuters_saved": gbs_saved,
        "greater_beersheba_delta_pct": round(-100 * gbs_saved / t1["greater_beersheba_commuter"], 2),
        "daily_car_bus_legs_saved": 2 * gbs_saved,
        "total_external_commuters_saved": rail_saved + gbs_saved,
        "total_external_delta_pct": round(-100 * (rail_saved + gbs_saved) / (t1["center_israel_train"] + t1["greater_beersheba_commuter"]), 2),
        "daily_external_commute_legs_saved": 2 * (rail_saved + gbs_saved),
        "new_live_work_residents": t3["district_live_work"] - t1["district_live_work"],
        "live_work_multiplier": round(t3["district_live_work"] / t1["district_live_work"], 2),
        "conversion_scale_factor_vs_schema_4_0": round(k, 4),
    }

    rc = out["rail_calibration"]
    rc["modeled_s1_inbound_commuters"] = t1["center_israel_train"]
    rc["modeled_s1_inbound_trips"] = 2 * t1["center_israel_train"]
    rc["modeled_total_station_weekday_trips"] = 2 * t1["center_israel_train"] + rc.get("estimated_outbound_resident_trips", 0)
    rc["gps_observed_rail_arrivals_2019_2020"] = 660
    rc["gps_center_of_israel_arrivals_any_mode_2019_2020"] = round(sum(
        der[i]["All"]["total_arrivals"] * der[i]["All"]["proposed_bucket_shares"].get("center_israel", 0) for i in ("bgu", "soroka", "gavyam")))
    rc["notes"] = (
        "Inbound rail commuters set to a 1,000/day working target (expert estimate by Noam, 2026-12-03), above the "
        "660 rail arrivals/day observed at BGU, Soroka and Gav-Yam in Decell/PGL GPS data (Nov 2019 - Feb 2020), to "
        "reflect district growth since. The station's 2019 ridership (implied_semester_weekday_trips) also serves "
        "non-district trips and is kept for reference only."
    )

    out["origin_derivation"] = {
        "method": "Baseline origin shares per archetype from Decell/PGL StageB1 inbound arrivals (see apply_gps_origins.py); "
                  "buckets defined by CBS statistical area in origin_buckets_cbs.csv (build_origin_buckets.py).",
        "gps_groups": {k: f"{v[0]}:{v[1]}" for k, v in GPS_GROUP.items()},
        "district_resident": "unchanged from schema 4.0 (not observed by the GPS study)",
        "rail_target": a.rail,
        "s3_conversion": "schema-4.0 rates scaled by one factor k to reach new_live_work_residents from infill capacity. "
                         "Only job-affiliated archetypes are scaled by k; district_resident keeps the schema-4.0 rates "
                         "(no job tie to justify a larger relocation rate).",
        "source_ids": ["decell_pgl_gps", "noam_rail_estimate"],
    }

    srcs = [s for s in out["sources"] if s.get("id") not in ("decell_pgl_gps", "noam_rail_estimate")]
    srcs += [
        {
            "id": "decell_pgl_gps",
            "title": "Beer Sheva big-data traffic analysis (smartphone GPS origin-destination study, StageB1)",
            "organization": "PGL Transportation Engineering and Planning / Decell Technologies (AirSage), for the National Public Transport Authority",
            "url": "https://decell.com/",
            "year": 2022,
            "figure_used": "Average-weekday arrivals Nov 2019 - Feb 2020 by CBS origin area, mode and purpose: BGU 10,583 (Work 7,477), Soroka 10,414 (Work 4,112; Other 6,302), Gav-Yam 2,166 (Work 887); 660 rail arrivals/day to the three anchors",
            "also_used_for": "Arrival-hour and stay-per-visit profiles (BGU Work, Gav-Yam Work, Soroka Work/Other), "
                             "avg weekday Nov 2019 - Feb 2020 excl. Sun/Thu, adults 18+, arrivals into POI polygon and stay per visit; "
                             "stored as aggregates in data/gps_schedule_profiles.json and used by population.py for visit windows",
        },
        {
            "id": "noam_rail_estimate",
            "title": "Rail working target and data review notes (Noam's datasets vs. population_spec)",
            "organization": "BGU / MIT City Science project team (Noam, personal communication 2026-12-03)",
            "url": "https://github.com/pifparfait/id-synthetic-population/blob/main/docs/noam-data-vs-population-spec.md",
            "year": 2026,
            "figure_used": "~1,000 inbound rail commuters/day, above the 2019-20 GPS figure to reflect district growth",
        },
    ]
    out["sources"] = srcs

    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print("baseline totals", t1)
    print("s3 totals", t3)
    print("scale k", round(k, 4), "deltas", out["s3_commute_deltas"])


if __name__ == "__main__":
    main()
