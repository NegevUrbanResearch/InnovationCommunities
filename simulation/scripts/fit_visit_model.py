#!/usr/bin/env python3
"""Fit the multi-visit Work-day model (population._sample_work_visits) to the GPS profiles.

Data: data/gps_schedule_profiles.json, Decell/PGL StageB1 (Noam, parametrization-datasets),
avg weekday Nov 2019-Feb 2020 excl. Sun/Thu, adults 18+; arrivals into POI polygon (every
entry) and stay per visit (stop >= 15 min).

For each Work profile (BGU|Work, Gev Yam|Work) the script searches the parameters
  visits_pmf = P(1), P(2), P(3) visits per day, part_time_share, first_arrival_hours,
  span_mean_h, span_sd_h
minimizing D_hour + D_stay, where D is the dissimilarity index (half the L1 distance between
share vectors) of (i) simulated hourly entries (all visits) vs arrival_hour_pct and (ii) per-visit
stay bins vs stay_pct, subject to (iii) at most 10 % of agents below 3.6 h of presence within
09:00-15:00 (Decell Work = >= 60 % of that window; the <= 10 % allowance covers part-time and
infrequent people). Search: random search over the parameter box, then local refinement, with
common random numbers (fixed per-agent seeds) so candidates are compared on the same draws.

The data cannot separate students from faculty (both are BGU|Work), so one BGU model is fitted
for both archetypes.

Usage: python3 scripts/fit_visit_model.py [--write]
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

import population as pop

BINS = ["00:00-03:00", "00:31-04:00", "04:01-10:00", "10:00+"]
WORK_KEYS = ("BGU|Work", "Gev Yam|Work")
WIN_LO, WIN_HI, MIN_PRESENCE = 9 * 3600, 15 * 3600, 0.6 * 6 * 3600
MAX_BELOW_SHARE = 0.10


def stay_bin(s: float) -> int:
    m = s / 60.0
    return 0 if m <= 30 else 1 if m <= 240 else 2 if m <= 600 else 3


def dissim(a, b) -> float:
    sa, sb = sum(a) or 1.0, sum(b) or 1.0
    return 0.5 * sum(abs(x / sa - y / sb) for x, y in zip(a, b))


def evaluate(key: str, model: dict, n: int, seed: int = 7) -> dict:
    prof = pop._gps_profiles()[key]
    hours = [0.0] * 24
    stays = [0.0] * 4
    below = 0
    kcount = [0, 0, 0]
    for i in range(n):
        rng = random.Random(seed * 1000003 + i)
        visits = pop._sample_work_visits(rng, key, model)
        kcount[len(visits) - 1] += 1
        pres = 0.0
        for a, d in visits:
            hours[min(23, a // 3600)] += 1
            stays[stay_bin(d - a)] += 1
            pres += max(0, min(d, WIN_HI) - max(a, WIN_LO))
        if pres < MIN_PRESENCE:
            below += 1
    gps_stay = [prof_stay for prof_stay in _gps_stay(key)]
    d_h = dissim(hours, prof["hour_pct"])
    d_s = dissim(stays, gps_stay)
    below_share = below / n
    penalty = 10.0 * max(0.0, below_share - MAX_BELOW_SHARE)
    return {
        "objective": d_h + d_s + penalty,
        "d_hour": d_h,
        "d_stay": d_s,
        "below_3_6h_share": below_share,
        "realized_k_share": [c / n for c in kcount],
        "sim_stay_pct": [100 * s / max(1, sum(stays)) for s in stays],
        "entries_per_agent": sum(hours) / n,
    }


def _gps_stay(key: str):
    raw = json.load(open(pop.GPS_PROFILES_PATH, encoding="utf-8"))
    return [float(raw["profiles"][key]["stay_pct"][b]) for b in BINS]


def random_model(r: random.Random) -> dict:
    a, b = sorted([r.random(), r.random()])
    return {
        "visits_pmf": [a, b - a, 1 - b],
        "part_time_share": r.choice([0.0, 0.025, 0.05, 0.075, 0.10]),
        "first_arrival_hours": [5, r.choice([9, 10, 11])],
        "span_mean_h": r.uniform(5.0, 10.0),
        "span_sd_h": r.uniform(0.5, 2.5),
        "span_min_h": 1.0,
        "span_max_h": 12.0,
    }


def perturb(m: dict, r: random.Random, scale: float) -> dict:
    out = json.loads(json.dumps(m))
    pmf = [max(0.0, p + r.gauss(0, 0.08 * scale)) for p in out["visits_pmf"]]
    s = sum(pmf) or 1.0
    out["visits_pmf"] = [p / s for p in pmf]
    out["part_time_share"] = min(0.10, max(0.0, out["part_time_share"] + r.gauss(0, 0.02 * scale)))
    if r.random() < 0.15:
        out["first_arrival_hours"] = [5, r.choice([9, 10, 11])]
    out["span_mean_h"] = min(11.0, max(3.0, out["span_mean_h"] + r.gauss(0, 0.5 * scale)))
    out["span_sd_h"] = min(3.0, max(0.25, out["span_sd_h"] + r.gauss(0, 0.25 * scale)))
    return out


def fit(key: str, n_search: int = 3000, n_final: int = 30000, iters_random: int = 250, iters_local: int = 300) -> tuple:
    r = random.Random(20261203)
    best_m, best = None, None
    for _ in range(iters_random):
        m = random_model(r)
        e = evaluate(key, m, n_search)
        if best is None or e["objective"] < best["objective"]:
            best_m, best = m, e
    for i in range(iters_local):
        scale = 1.0 - 0.8 * i / iters_local
        m = perturb(best_m, r, scale)
        e = evaluate(key, m, n_search)
        if e["objective"] < best["objective"]:
            best_m, best = m, e
    best_m["visits_pmf"] = [round(p, 3) for p in best_m["visits_pmf"]]
    best_m["visits_pmf"][0] = round(1.0 - best_m["visits_pmf"][1] - best_m["visits_pmf"][2], 3)
    best_m["part_time_share"] = round(best_m["part_time_share"], 3)
    best_m["span_mean_h"] = round(best_m["span_mean_h"], 2)
    best_m["span_sd_h"] = round(best_m["span_sd_h"], 2)
    return best_m, evaluate(key, best_m, n_final, seed=11)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true", help="store the fitted models in the profiles JSON")
    a = ap.parse_args()
    raw = json.load(open(pop.GPS_PROFILES_PATH, encoding="utf-8"))
    for key in WORK_KEYS:
        m, e = fit(key)
        print(key, json.dumps(m), json.dumps({k: (round(v, 4) if isinstance(v, float) else v) for k, v in e.items()}))
        m["derived"] = {
            "method": "fit_visit_model.py: random search + local refinement minimizing D_hour + D_stay "
                      "(dissimilarity index of hourly entries and per-visit stay bins vs the GPS profile) "
                      "subject to <= 10 % of agents below 3.6 h presence within 09:00-15:00 "
                      "(Decell Work definition); common random numbers, 30,000-agent final evaluation",
            "fit_d_hour": round(e["d_hour"], 4),
            "fit_d_stay": round(e["d_stay"], 4),
            "fit_below_3_6h_share": round(e["below_3_6h_share"], 4),
            "fit_entries_per_agent": round(e["entries_per_agent"], 3),
            "note": "BGU|Work covers students and faculty together; the GPS data cannot separate them",
        }
        raw["profiles"][key]["visit_model"] = m
    if a.write:
        with open(pop.GPS_PROFILES_PATH, "w", encoding="utf-8") as f:
            json.dump(raw, f, indent=2)
            f.write("\n")
        print("written", pop.GPS_PROFILES_PATH)


if __name__ == "__main__":
    main()
