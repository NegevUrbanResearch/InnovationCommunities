#!/usr/bin/env python3
"""Derive origin, mode and arrival-time distributions per district institution
from the Decell/PGL smartphone-GPS commuting study (StageB1).

Source: "Beer Sheva big-data traffic analysis", PGL Transportation Engineering and
Decell/AirSage for the National Public Transport Authority (methodology report, March 2022).
StageB1 = trips to/from 13 points of interest, average weekday, Nov 2019 - Feb 2020.
Counts are people per average weekday. Raw data are third-party and are NOT stored in
the repo; pass their paths as arguments.

Inputs:
  --stages   All-Stages.xlsx (sheet StageB1)
  --buckets  simulation/data/origin_buckets_cbs.csv (from build_origin_buckets.py)
Output:
  --out      JSON with, per institution (BGU, Soroka, Gav-Yam) and purpose (Work, Other):
             total arrivals, shares by origin bucket, mode shares (overall and by bucket),
             visit frequency, stay duration and hourly arrival profile.

Origin handling: sub-area codes such as 90000624.02 are truncated to their CBS area;
rows with from_tract == 0 are city-level origins and are matched by locality name.
Only inbound rows (destination POI 2 = BGU, 3 = Soroka, 11 = Gav-Yam) are used.
"""
import argparse
import collections
import csv
import json
import re

import openpyxl

POIS = {2: "bgu", 3: "soroka", 11: "gavyam"}
STAY_LABELS = {  # per the workbook metadata; the file's "00:00-03:00" means up to 30 min
    "00:00-03:00": "0-30min", "00:00-00:30": "0-30min", "00:31-04:00": "30min-4h",
    "04:01-10:00": "4-10h", "10:00+": "10h+", "10:01+": "10h+",
}


def norm(name):
    return re.sub(r"[^A-Z]", "", str(name).upper())


def load_buckets(path):
    by_code, by_city = {}, collections.defaultdict(collections.Counter)
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            by_code[r["zone_code"]] = r
            by_city[norm(r["locality"])][(r["proposed_bucket"], r["spec_bucket"])] += 1
    city = {k: v.most_common(1)[0][0] for k, v in by_city.items()}
    return by_code, city


def resolve(from_tract, from_name, by_code, city):
    if from_tract in (0, None, "0"):
        hit = city.get(norm(from_name))
        return hit if hit else ("unmapped", "unmapped")
    code = str(int(float(from_tract))) if not isinstance(from_tract, str) else from_tract
    for k in (code, code.zfill(8)):
        if k in by_code:
            return by_code[k]["proposed_bucket"], by_code[k]["spec_bucket"]
    hit = city.get(norm(from_name))
    return hit if hit else ("unmapped", "unmapped")


def shares(counter):
    tot = sum(counter.values())
    return {k: round(v / tot, 4) for k, v in sorted(counter.items())} if tot else {}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stages", required=True)
    ap.add_argument("--buckets", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    by_code, city = load_buckets(a.buckets)
    ws = openpyxl.load_workbook(a.stages, read_only=True)["StageB1"]
    rows = ws.iter_rows(values_only=True)
    next(rows)

    acc = collections.defaultdict(lambda: collections.defaultdict(collections.Counter))
    unmapped = collections.Counter()
    for r in rows:
        ft, fn, tt, tn, pur, freq, mode, tb, stay, cnt = r[:10]
        if tt not in POIS or not cnt:
            continue
        pb, sb = resolve(ft, fn, by_code, city)
        if pb == "unmapped":
            unmapped[str(fn)] += cnt
        for purpose in (str(pur).strip(), "All"):
            g = acc[(POIS[tt], purpose)]
            g["total"]["n"] += cnt
            g["proposed_bucket"][pb] += cnt
            g["spec_bucket"][sb] += cnt
            g["mode"][mode] += cnt
            g["mode_by_bucket:" + pb][mode] += cnt
            g["frequency"][str(freq).strip()] += cnt
            g["stay"][STAY_LABELS.get(stay, str(stay))] += cnt
            g["arrival_hour"][tb.hour if tb is not None else -1] += cnt

    out = {
        "source": "Decell/PGL smartphone GPS, StageB1, average weekday Nov 2019 - Feb 2020",
        "unit": "people arriving per average weekday",
        "unmapped_origins": {k: round(v, 1) for k, v in unmapped.most_common()},
        "institutions": {},
    }
    for (inst, purpose), g in sorted(acc.items()):
        d = out["institutions"].setdefault(inst, {})
        d[purpose] = {
            "total_arrivals": round(g["total"]["n"], 1),
            "proposed_bucket_shares": shares(g["proposed_bucket"]),
            "spec_bucket_shares": shares(g["spec_bucket"]),
            "mode_shares": shares(g["mode"]),
            "mode_shares_by_bucket": {k.split(":", 1)[1]: shares(v) for k, v in sorted(g.items()) if k.startswith("mode_by_bucket:")},
            "frequency_shares": shares(g["frequency"]),
            "stay_shares": shares(g["stay"]),
            "arrival_hour_shares": {str(h): s for h, s in sorted(shares(g["arrival_hour"]).items())},
        }
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
    print(f"wrote {a.out}; unmapped origins: {round(sum(unmapped.values()), 1)} people/day")


if __name__ == "__main__":
    main()
