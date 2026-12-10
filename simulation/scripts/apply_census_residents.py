#!/usr/bin/env python3
"""Re-derive the district_resident archetype from the CBS 2022 Census and the
Decell/PGL Stage-A origin-destination matrix, and attach a census profile of the
district's residents to population_spec.json.

Run this BEFORE apply_gps_origins.py, on the schema-4.0 spec:
  python3 apply_census_residents.py --spec spec_4_0.json --census census.xlsx \
      --stages All-Stages.xlsx --buckets ../data/origin_buckets_cbs.csv \
      --derived derived_origins.json --out spec_census.json
  python3 apply_gps_origins.py --spec spec_census.json --derived derived_origins.json --out population_spec.json
  python3 write_spec_to_gpkg.py --spec population_spec.json   # GeoPackage is the source of truth

Inputs (raw files are not stored in the repo):
  --census   "Selected data, by localities and statistical areas - the 2022 Census.xlsx" (CBS, public)
  --stages   All-Stages.xlsx (Decell/PGL, third-party; sheet Stage-A)
  --derived  output of derive_origins.py

district_resident is rebuilt from three parts:
  district_live_work      (CBS 2022 residents of the CBS areas inside district_bbox
                           - residents already counted as live-work in the other archetypes,
                           from the GPS baseline) x weekday_presence_factor
  adjacent_neighborhood_b Stage-A trips per weekday from 1 km-ring CBS areas into the
                           district's residential CBS areas (upper bound; Decell counts only
                           adults, stops >= 15 min and trips >= 100 m)
  greater_beersheba_commuter  schema-4.0 assumption (2,400 errand/commercial visitors; Stage-A
                           cannot separate them from district residents returning home), optionally
                           topped up with --target-total; by default not topped up, so the total is
                           the data-derived sum (no unmeasured padding)
"""
import argparse
import collections
import csv
import json

import openpyxl

ARCH = ["bgu_student", "bgu_faculty", "gavyam_worker", "soroka_staff", "soroka_visitor", "district_resident"]
GPS_GROUP = {"bgu_student": ("bgu", "Work"), "bgu_faculty": ("bgu", "Work"), "gavyam_worker": ("gavyam", "Work"),
             "soroka_staff": ("soroka", "Work"), "soroka_visitor": ("soroka", "Other")}
ANCHOR_AREAS = {"90000634", "90000642"}  # BGU/Soroka and Gav-Yam areas (destinations of the other archetypes)
PROFILE_COLS = ["pop_approx", "sexRatio", "age0_19_pcnt", "age20_64_pcnt", "age65_pcnt", "age_median",
                "hh_total_approx", "size_avg", "hh18_24_pcnt", "Vehicle0_pcnt", "Vehicle2up_pcnt", "rent_pcnt"]


def census_areas(path):
    ws = openpyxl.load_workbook(path, read_only=True).worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    hdr = rows[2]
    idx = {k: i for i, k in enumerate(hdr)}
    out = {}
    for r in rows[3:]:
        if r[idx["LocalityCode"]] != 9000 or not r[idx["StatArea"]]:
            continue
        rec = {k: r[idx[k]] for k in PROFILE_COLS}
        for part in str(r[idx["StatAreaCmb"]]).split("+"):  # combined areas, e.g. "633+634"
            out["9000%04d" % int(part)] = (str(r[idx["StatAreaCmb"]]), rec)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for a in ("--spec", "--census", "--stages", "--buckets", "--derived", "--out"):
        ap.add_argument(a, required=True)
    ap.add_argument("--target-total", type=int, default=0,
                    help="optional: top up greater_beersheba_commuter so the total equals this value (0 = no top-up, keep the data-derived total)")
    args = ap.parse_args()

    spec = json.load(open(args.spec, encoding="utf-8"))
    der = json.load(open(args.derived, encoding="utf-8"))["institutions"]
    buckets = {r["zone_code"]: r["proposed_bucket"] for r in csv.DictReader(open(args.buckets, encoding="utf-8"))}
    cen = census_areas(args.census)

    in_bbox = sorted(k for k, b in buckets.items() if b == "district_live_work")
    ring = sorted(k for k, b in buckets.items() if b == "adjacent_neighborhood_b")
    residential_bbox = [k for k in in_bbox if k not in ANCHOR_AREAS]

    def pop(areas):
        seen, total = set(), 0
        for k in areas:
            if k in cen and cen[k][0] not in seen:
                seen.add(cen[k][0])
                total += cen[k][1]["pop_approx"] or 0
        return round(total), sorted(seen)

    bbox_pop, bbox_cmb = pop(in_bbox)
    ring_pop, ring_cmb = pop(ring)

    n = spec["archetype_counts"]
    affiliated_lw = round(sum(n[a] * der[g[0]][g[1]]["proposed_bucket_shares"].get("district_live_work", 0)
                              for a, g in GPS_GROUP.items()))
    presence = spec["archetype_derivation"]["district_resident"]["weekday_presence_factor"]
    lw = round(max(0, bbox_pop - affiliated_lw) * presence)

    # Stage-A: weekday trips from ring areas into the district's residential areas
    ws = openpyxl.load_workbook(args.stages, read_only=True)["Stage-A"]
    it = ws.iter_rows(values_only=True)
    next(it)
    ring_set, dest = set(ring), set(residential_bbox)
    ring_trips, ring_modes = 0.0, collections.Counter()
    for r in it:
        ft, fn, tt, tn, mode, tb, cnt = r[:7]
        if not cnt or ft in (0, None) or tt in (0, None):
            continue
        if str(int(float(ft))) in ring_set and str(int(float(tt))) in dest:
            ring_trips += cnt
            ring_modes[mode] += cnt
    adj = round(ring_trips)
    gbs_assumed = int(spec["origin_matrix_by_scenario"]["baseline"]["counts"]["district_resident"]["greater_beersheba_commuter"])
    others = sum(v for k, v in spec["archetype_counts"].items() if k != "district_resident")
    gbs = args.target_total - others - lw - adj if args.target_total else gbs_assumed
    if gbs < 0:
        raise SystemExit(f"target total {args.target_total} too small for the data-derived parts")

    res_total = lw + adj + gbs
    out = json.loads(json.dumps(spec))
    out["archetype_counts"]["district_resident"] = res_total
    total = sum(out["archetype_counts"].values())
    out["total_daily_population"] = total
    out["visual_scale_factor"] = round(total / out["visual_sample_size"], 4)
    out["archetype_shares"] = {a: round(out["archetype_counts"][a] / total, 6) for a in ARCH}

    d = out["archetype_derivation"]["district_resident"]
    d["total_base_population"] = bbox_pop + ring_pop
    d["daily_active_count"] = res_total
    d["weekday_presence_factor"] = round(res_total / (bbox_pop + ring_pop), 4)
    gbs_text = (
        f"Greater Beer-Sheva errand visitors: {gbs:,} = schema-4.0 assumption of {gbs_assumed:,} plus {gbs - gbs_assumed:,} "
        f"to keep total_daily_population at {args.target_total:,} (not separable in Stage-A)."
        if gbs != gbs_assumed else
        f"Greater Beer-Sheva errand visitors: {gbs:,}, kept from schema 4.0 (not separable in Stage-A; no top-up, "
        f"so the total is the data-derived sum)."
    )
    d["methodology"] = (
        f"CBS 2022 Census: {bbox_pop:,} residents in the CBS areas inside district_bbox ({', '.join(bbox_cmb)}) and "
        f"{ring_pop:,} in the 1 km ring. In-district: ({bbox_pop:,} - {affiliated_lw:,} residents already counted as "
        f"live-work BGU/Soroka/Gav-Yam people in the GPS baseline) x {presence} presence = {lw:,}. Ring: {adj:,} weekday "
        f"trips from ring areas into the district's residential areas (Decell/PGL Stage-A, adults, upper bound). "
        + gbs_text
    )
    d["source_ids"] = ["cbs_census_2022", "decell_pgl_gps", "cbs_neighborhoods"]

    for sid in ("baseline", "open_boulevard"):
        blk = out["origin_matrix_by_scenario"][sid]
        blk["counts"]["district_resident"] = {"center_israel_train": 0, "greater_beersheba_commuter": gbs,
                                             "adjacent_neighborhood_b": adj, "district_live_work": lw}
        blk["probabilities"]["district_resident"] = {k: round(v / res_total, 6) for k, v in blk["counts"]["district_resident"].items()}

    out["resident_census_profile"] = {
        "source_id": "cbs_census_2022",
        "district_areas": {cmb: rec for k, (cmb, rec) in sorted(cen.items()) if cmb in bbox_cmb},
        "district_population": bbox_pop,
        "ring_population": ring_pop,
        "ring_trips_into_district_by_mode": {m: round(v) for m, v in ring_modes.most_common()},
        "note": "Areas 90000634 (combined with 633) and 90000642 are institutional; 642 has no census population.",
    }

    out["sources"] = [s for s in out["sources"] if s.get("id") != "cbs_census_2022"] + [{
        "id": "cbs_census_2022",
        "title": "Selected data, by localities and statistical areas - the 2022 Census",
        "organization": "Israel Central Bureau of Statistics (CBS)",
        "url": "https://www.cbs.gov.il/en/Surveys/Pages/Population-Census.aspx",
        "year": 2025,
        "figure_used": f"Beer-Sheva statistical areas: {bbox_pop:,} residents inside district_bbox, {ring_pop:,} in the 1 km ring; age, household size, car ownership and tenure per area",
    }]

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"bbox_pop={bbox_pop} ring_pop={ring_pop} affiliated_lw={affiliated_lw} lw={lw} adj={adj} gbs={gbs} "
          f"district_resident={res_total} total={total} ring_modes={dict(ring_modes)}")


if __name__ == "__main__":
    main()
