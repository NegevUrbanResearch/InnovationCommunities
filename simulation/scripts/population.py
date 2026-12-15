"""Real-scale cited 24-hour population & commute-origin generator (v4.0).

Supports loading authoritative cited daily occupancy from
`data/population_spec.json` (e.g. ~35,000–45,000 real
daily people across BGU, Soroka, Gav-Yam, and adjacent neighborhoods) while
also supporting `--population N` overrides for fast unit/smoke tests.

Key v4.0 architecture:
- Simulates 100% of `N_real` daily people with exact CRN paired identity across
  `baseline`, `open_boulevard`, and `connected_mixed_use`.
- Places a deterministic, stratified visual sample (`pids 0 .. N_vis - 1`,
  default `4,000`, ALWAYS including all 8 curated featured story arcs `pids 0..7`)
  at dense low PIDs so the 3D browser replay animates at 60 fps while 100% of
  metrics, hourly series, heatmaps, and matrices aggregate all `N_real` people.

Adheres strictly to SCHEMA.md (v2.0) + V4 extensions.
"""
from __future__ import annotations

import bisect
import json
import math
import os
import random
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import templates as tpl
from decisions import PICK_DESTINATION_TEMPERATURE, destination_score

try:
    from .routing import RoadGraph
except ImportError:
    from routing import RoadGraph

# Canonical ordered enums from SCHEMA.md v2.0
SCENARIO_IDS: Tuple[str, ...] = ("baseline", "open_boulevard", "connected_mixed_use")

ARCHETYPES: Tuple[str, ...] = (
    "bgu_student",
    "bgu_faculty",
    "gavyam_worker",
    "soroka_staff",
    "soroka_visitor",
    "district_resident",
)
ROLE_TO_IDX: Dict[str, int] = {r: i for i, r in enumerate(ARCHETYPES)}

ORIGIN_BUCKETS: Tuple[str, ...] = (
    "center_israel_train",
    "greater_beersheba_commuter",
    "adjacent_neighborhood_b",
    "district_live_work",
)
ORIGIN_TO_IDX: Dict[str, int] = {o: i for i, o in enumerate(ORIGIN_BUCKETS)}

STATES: Tuple[str, ...] = (
    "walking",
    "waiting_gate",
    "dwelling_poi",
    "transit",
    "encounter",
    "indoor",
)
STATE_WALKING = 0
STATE_WAITING_GATE = 1
STATE_DWELLING_POI = 2
STATE_TRANSIT = 3
STATE_ENCOUNTER = 4
STATE_INDOOR = 5

TEMPLATES: Tuple[str, ...] = (
    "pick_route",
    "pick_destination",
    "stop_or_continue",
    "social_encounter",
    "barrier_crossing",
    "evening_stay_or_commute",
)
TEMPLATE_TO_IDX: Dict[str, int] = {t: i for i, t in enumerate(TEMPLATES)}

STAY_KINDS: Tuple[str, ...] = (
    "cafe",
    "restaurant",
    "cafeteria",
    "supermarket",
    "shop",
    "kindergarten",
    "shaded_plaza",
    "promenade",
    "transit",
    "encounter_hub",
)
STAY_KIND_TO_IDX: Dict[str, int] = {k: i for i, k in enumerate(STAY_KINDS)}

# Fallback archetype weights & origin matrices when no population_spec.json is provided
ARCHETYPE_WEIGHTS: Tuple[Tuple[str, float], ...] = (
    ("bgu_student", 0.30),
    ("bgu_faculty", 0.10),
    ("gavyam_worker", 0.20),
    ("soroka_staff", 0.17),
    ("soroka_visitor", 0.10),
    ("district_resident", 0.13),
)

BASELINE_ORIGIN_PROBS: Dict[str, Tuple[float, float, float, float]] = {
    "bgu_student":       (0.2167, 0.3667, 0.3166, 0.1000),
    "bgu_faculty":       (0.3000, 0.5000, 0.1700, 0.0300),
    "gavyam_worker":     (0.5500, 0.3500, 0.0800, 0.0200),
    "soroka_staff":      (0.1176, 0.7059, 0.1588, 0.0177),
    "soroka_visitor":    (0.1500, 0.7250, 0.1250, 0.0000),
    "district_resident": (0.0000, 0.5962, 0.4038, 0.0000),
}

S3_LIVE_WORK_CONVERSION: Dict[str, Tuple[float, float, float]] = {
    "bgu_student":       (0.50, 0.48, 0.22),
    "bgu_faculty":       (0.42, 0.38, 0.15),
    "gavyam_worker":     (0.50, 0.46, 0.20),
    "soroka_staff":      (0.35, 0.35, 0.15),
    "soroka_visitor":    (0.00, 0.00, 0.00),
    "district_resident": (0.00, 0.82, 0.32),
}

# 8 curated featured story arcs pinned to pids 0..7 across all 3 scenarios
FEATURED_SPECS: Tuple[dict, ...] = (
    {
        "pid": 0,
        "name": "Maya · Gav-Yam Engineer",
        "role": "gavyam_worker",
        "base_origin": "center_israel_train",
        "s3_origin": "district_live_work",
        "has_child": True,
        "shift": None,
        "story_tag": "rail_commuter_to_live_work_parent",
        "blurb": "Commutes daily via Tel Aviv rail in S1/S2; moves into S3 mixed-use housing with on-site kindergarten & walkable evening dining.",
    },
    {
        "pid": 1,
        "name": "Noam · BGU CS Student",
        "role": "bgu_student",
        "base_origin": "greater_beersheba_commuter",
        "s3_origin": "district_live_work",
        "has_child": False,
        "shift": None,
        "story_tag": "bus_commuter_to_district_dorm",
        "blurb": "Commutes in via Rager Blvd in S1/S2; lives in S3 Innovation District dorms walking across shaded rail bridges and staying out past sunset.",
    },
    {
        "pid": 2,
        "name": "Tamar · Soroka Nurse",
        "role": "soroka_staff",
        "base_origin": "greater_beersheba_commuter",
        "s3_origin": "district_live_work",
        "has_child": False,
        "shift": "morning",
        "story_tag": "boulevard_barrier_to_promenade_regular",
        "blurb": "Blocked by the Ben-Gurion Blvd fence on lunch breaks in S1; crosses the shaded promenade freely in S2 and lives steps from Soroka in S3.",
    },
    {
        "pid": 3,
        "name": "Prof. Avi · BGU Med Researcher",
        "role": "bgu_faculty",
        "base_origin": "center_israel_train",
        "s3_origin": "district_live_work",
        "has_child": False,
        "shift": None,
        "story_tag": "cross_campus_clinical_collaborator",
        "blurb": "Splits his day between BGU labs and Soroka clinical meetings; shifts from regional train commuting to inside-district live-work in S3.",
    },
    {
        "pid": 4,
        "name": "Yael · District Parent",
        "role": "district_resident",
        "base_origin": "greater_beersheba_commuter",
        "s3_origin": "district_live_work",
        "has_child": True,
        "shift": None,
        "story_tag": "suburban_visitor_to_mixed_use_resident",
        "blurb": "Drives in from Greater Beer Sheva for errands in S1/S2; lives inside the S3 district with walkable kindergarten, market, and evening promenade.",
    },
    {
        "pid": 5,
        "name": "Eli · Soroka Clinic Visitor",
        "role": "soroka_visitor",
        "base_origin": "greater_beersheba_commuter",
        "s3_origin": "greater_beersheba_commuter",
        "has_child": False,
        "shift": None,
        "story_tag": "heat_sensitive_promenade_visitor",
        "blurb": "Heat-sensitive patient visitor arriving via arterial bus; trapped in sun-exposed hospital forecourt in S1 vs. resting on shaded Ben-Gurion Promenade in S2/S3.",
    },
    {
        "pid": 6,
        "name": "Omer · Ringelblum Student",
        "role": "bgu_student",
        "base_origin": "adjacent_neighborhood_b",
        "s3_origin": "adjacent_neighborhood_b",
        "has_child": False,
        "shift": None,
        "story_tag": "neighborhood_b_borderless_walker",
        "blurb": "Walks from adjacent Neighborhood B through gated west perimeter in S1/S2; enjoys borderless campus streets and northern infill cafes in S3.",
    },
    {
        "pid": 7,
        "name": "Roni · Tel Aviv Tech Commuter",
        "role": "gavyam_worker",
        "base_origin": "center_israel_train",
        "s3_origin": "center_israel_train",
        "has_child": False,
        "shift": None,
        "story_tag": "regional_rail_commuter_comparison",
        "blurb": "Remains a Center-of-Israel train commuter in all 3 scenarios — showcasing faster shaded rail bridges and vibrant post-work cafes before catching the evening train.",
    },
)


@dataclass(slots=True)
class ScheduledActivity:
    """Single planned trip/activity in an agent's 24-hour Beer Sheva day."""

    start_t: int
    activity_kind: str
    intent: Optional[str]
    target_node: int
    target_poi_id: Optional[str]
    dwell_s: int
    is_outdoor_dwell: bool
    urgency: str


@dataclass(slots=True)
class AgentSpec:
    """Immutable agent profile, commute origin, and 24-hour activity plan."""

    pid: int
    role: str
    role_idx: int
    origin_bucket: str
    origin_idx: int
    portal_id: Optional[str]
    home_zone: str
    work_zone: str
    home_node: int
    work_node: int
    walk_speed_mps: float
    heat_sensitivity: float
    price_sensitivity: float
    social_propensity: float
    is_live_work: bool
    has_child: bool
    shift: Optional[str]
    initial_node: int
    initial_state: int
    schedule: List[ScheduledActivity]
    featured_name: Optional[str] = None
    story_tag: Optional[str] = None
    blurb: Optional[str] = None


def load_population_spec(path: Optional[Path | str]) -> Optional[dict]:
    """Load data/population_spec.json if present."""
    if path is None:
        return None
    p = Path(path)
    if not p.exists():
        return None
    with p.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_qgis_population_summary(
    world: dict,
    scenario_id: str,
    qgis_pop_path: Optional[Path | str] = None,
) -> Tuple[Optional[dict], Optional[dict]]:
    """Return `(scenario_qgis_summary, baseline_qgis_summary)` from world meta or population_from_qgis.json."""
    meta = world.get("meta") or {}
    sc_sum = meta.get("qgis_population_summary") if isinstance(meta.get("qgis_population_summary"), dict) else None
    base_sum: Optional[dict] = sc_sum if scenario_id == "baseline" else None

    if qgis_pop_path is not None:
        qp = Path(qgis_pop_path)
        if qp.exists():
            try:
                raw = json.loads(qp.read_text(encoding="utf-8"))
                sc_map = raw.get("scenarios") or {}
                if sc_sum is None and isinstance(sc_map.get(scenario_id), dict):
                    sc_sum = sc_map[scenario_id]
                if base_sum is None and isinstance(sc_map.get("baseline"), dict):
                    base_sum = sc_map["baseline"]
            except Exception:
                pass
    return sc_sum, base_sum


def load_qgis_portal_summary(
    world: dict,
    scenario_id: str,
    qgis_pop_path: Optional[Path | str] = None,
) -> Optional[dict]:
    """Return QGIS `portals_summary` for `scenario_id` from world meta or population_from_qgis.json."""
    meta = world.get("meta") or {}
    ps = meta.get("qgis_portal_summary")
    if isinstance(ps, dict) and ps.get("by_origin_bucket"):
        return ps
    qpop = meta.get("qgis_population_summary")
    if isinstance(qpop, dict) and isinstance(qpop.get("portals_summary"), dict):
        return qpop["portals_summary"]
    if qgis_pop_path is not None:
        qp = Path(qgis_pop_path)
        if qp.exists():
            try:
                raw = json.loads(qp.read_text(encoding="utf-8"))
                top_ps = (raw.get("portals_summary") or {}).get(scenario_id)
                if isinstance(top_ps, dict) and top_ps.get("by_origin_bucket"):
                    return top_ps
                sc_ps = ((raw.get("scenarios") or {}).get(scenario_id) or {}).get("portals_summary")
                if isinstance(sc_ps, dict) and sc_ps.get("by_origin_bucket"):
                    return sc_ps
            except Exception:
                pass
    return None


def load_qgis_sim_params(
    world: dict,
    qgis_pop_path: Optional[Path | str] = None,
) -> Optional[dict]:
    """Return QGIS non-spatial parameter tables (`sim_config`, `sim_archetypes`, `sim_origin_matrix`)."""
    meta = world.get("meta") or {}
    sp = meta.get("qgis_sim_params")
    if isinstance(sp, dict) and (sp.get("sim_config") or sp.get("sim_archetypes") or sp.get("sim_origin_matrix")):
        return sp
    if qgis_pop_path is not None:
        qp = Path(qgis_pop_path)
        if qp.exists():
            try:
                raw = json.loads(qp.read_text(encoding="utf-8"))
                sp2 = raw.get("sim_params")
                if isinstance(sp2, dict):
                    return sp2
                if raw.get("sim_config") or raw.get("sim_archetypes") or raw.get("sim_origin_matrix"):
                    return {
                        "sim_config": raw.get("sim_config") or {},
                        "sim_archetypes": raw.get("sim_archetypes") or {},
                        "sim_origin_matrix": raw.get("sim_origin_matrix") or {},
                    }
            except Exception:
                pass
    return None


def merge_qgis_sim_params_into_pop_spec(
    pop_spec: Optional[dict],
    world: dict,
    scenario_id: str,
    qgis_pop_path: Optional[Path | str] = None,
) -> Tuple[Optional[dict], Optional[dict]]:
    """Merge QGIS `sim_config`, `sim_archetypes`, and `sim_origin_matrix` as leading numeric source of truth.

    Preserves `sources[]` and bibliographic metadata from `population_spec.json` while honoring edits made
    in QGIS to `sim_config.total_daily_pop_override`, `sim_archetypes.baseline_daily_pop`, `sim_archetypes.s3_conv_*`,
    or individual cells in `sim_origin_matrix`.
    Returns `(merged_spec, qgis_sim_params)`. Never mutates input `pop_spec`.
    """
    sim_params = load_qgis_sim_params(world, qgis_pop_path)
    if sim_params is None:
        return pop_spec, None

    adj = json.loads(json.dumps(pop_spec)) if pop_spec is not None else {}
    cfg_map = sim_params.get("sim_config") or {}
    arch_map = sim_params.get("sim_archetypes") or {}
    omat_q = sim_params.get("sim_origin_matrix") or {}

    sc_cfg = cfg_map.get(scenario_id) or {}
    if sc_cfg.get("visual_sample_size"):
        adj["visual_sample_size"] = int(sc_cfg["visual_sample_size"])

    # 1. Seed origin_matrix_by_scenario from QGIS `sim_origin_matrix` when present
    omat: Dict[str, dict] = adj.setdefault("origin_matrix_by_scenario", {})
    for sc in SCENARIO_IDS:
        q_sc = omat_q.get(sc)
        if isinstance(q_sc, dict) and isinstance(q_sc.get("counts"), dict):
            counts_sc: Dict[str, Dict[str, int]] = {}
            for r in ARCHETYPES:
                row = q_sc["counts"].get(r)
                if isinstance(row, dict):
                    counts_sc[r] = {ob: max(0, int(row.get(ob, 0))) for ob in ORIGIN_BUCKETS}
                elif isinstance((omat.get(sc) or {}).get("counts", {}).get(r), dict):
                    counts_sc[r] = {ob: max(0, int(omat[sc]["counts"][r].get(ob, 0))) for ob in ORIGIN_BUCKETS}
                else:
                    counts_sc[r] = {ob: 0 for ob in ORIGIN_BUCKETS}
            omat[sc] = {"counts": counts_sc}

    # 2. Reconcile `sim_archetypes.baseline_daily_pop` and `s3_conv_*` edits
    orig_s3_conv = (pop_spec or {}).get("s3_conversion_rates") or {}
    for r in ARCHETYPES:
        a_rec = arch_map.get(r)
        if not isinstance(a_rec, dict):
            continue
        target_base = int(a_rec.get("baseline_daily_pop", 0))
        base_counts = (omat.get("baseline") or {}).get("counts", {}).get(r)
        if base_counts is not None:
            base_sum = sum(base_counts.values())
            if target_base > 0 and target_base != base_sum:
                # User edited `baseline_daily_pop` in `sim_archetypes` -> scale rows across scenarios proportionally!
                for sc in SCENARIO_IDS:
                    sc_row = (omat.get(sc) or {}).get("counts", {}).get(r)
                    if sc_row is not None and sum(sc_row.values()) > 0:
                        omat[sc]["counts"][r] = _allocate_counts(
                            target_base, [(ob, float(sc_row[ob])) for ob in ORIGIN_BUCKETS]
                        )

        # If user edited `s3_conv_*` in `sim_archetypes`, recompute S3 row from baseline row!
        c_tr = float(a_rec.get("s3_conv_train", 0.0))
        c_car = float(a_rec.get("s3_conv_car", 0.0))
        c_nb = float(a_rec.get("s3_conv_neighb", 0.0))
        ref_c = orig_s3_conv.get(r) or {}
        conv_edited = bool(ref_c) and (
            abs(c_tr - float(ref_c.get("from_center_israel_train", c_tr))) > 0.005
            or abs(c_car - float(ref_c.get("from_greater_beersheba_commuter", c_car))) > 0.005
            or abs(c_nb - float(ref_c.get("from_adjacent_neighborhood_b", c_nb))) > 0.005
        )
        if conv_edited and base_counts is not None and "connected_mixed_use" in omat:
            b_row = omat["baseline"]["counts"][r]
            b_tot = sum(b_row.values())
            if b_tot > 0:
                rem_tr = b_row["center_israel_train"] * (1.0 - c_tr)
                rem_car = b_row["greater_beersheba_commuter"] * (1.0 - c_car)
                rem_nb = b_row["adjacent_neighborhood_b"] * (1.0 - c_nb)
                new_lw = (
                    b_row["district_live_work"]
                    + b_row["center_israel_train"] * c_tr
                    + b_row["greater_beersheba_commuter"] * c_car
                    + b_row["adjacent_neighborhood_b"] * c_nb
                )
                omat["connected_mixed_use"]["counts"][r] = _allocate_counts(
                    b_tot,
                    [
                        ("center_israel_train", rem_tr),
                        ("greater_beersheba_commuter", rem_car),
                        ("adjacent_neighborhood_b", rem_nb),
                        ("district_live_work", new_lw),
                    ],
                )

    # 3. Recompute probabilities & totals_by_origin for every scenario, and active scenario archetype_counts
    for sc in SCENARIO_IDS:
        sc_block = omat.get(sc)
        if not isinstance(sc_block, dict) or not isinstance(sc_block.get("counts"), dict):
            continue
        sc_counts = sc_block["counts"]
        sc_probs: Dict[str, Dict[str, float]] = {}
        sc_totals: Dict[str, int] = {ob: 0 for ob in ORIGIN_BUCKETS}
        for r in ARCHETYPES:
            crow = sc_counts.get(r) or {ob: 0 for ob in ORIGIN_BUCKETS}
            rtot = max(1, sum(crow.values()))
            sc_probs[r] = {ob: round(crow[ob] / rtot, 6) for ob in ORIGIN_BUCKETS}
            for ob in ORIGIN_BUCKETS:
                sc_totals[ob] += crow[ob]
        omat[sc] = {
            "counts": sc_counts,
            "probabilities": sc_probs,
            "totals_by_origin": sc_totals,
        }

    # Resolve scenario-specific archetype_counts from active scenario's origin matrix (or sim_archetypes)
    sc_omat = omat.get(scenario_id)
    if isinstance(sc_omat, dict) and isinstance(sc_omat.get("counts"), dict):
        arch_counts = {r: sum(sc_omat["counts"][r].values()) for r in ARCHETYPES}
    elif arch_map:
        arch_counts = {r: int((arch_map.get(r) or {}).get("baseline_daily_pop", 0)) for r in ARCHETYPES}
    else:
        arch_counts = {r: int((adj.get("archetype_counts") or {}).get(r, 0)) for r in ARCHETYPES}

    # 4. Honor `sim_config.total_daily_pop_override` if set in QGIS!
    pop_ov = sc_cfg.get("total_daily_pop_override")
    if pop_ov is not None and int(pop_ov) > 0:
        target_tot = int(pop_ov)
        arch_counts = _allocate_counts(target_tot, [(r, float(arch_counts[r])) for r in ARCHETYPES])
        if isinstance(sc_omat, dict) and isinstance(sc_omat.get("counts"), dict):
            new_c: Dict[str, Dict[str, int]] = {}
            new_p: Dict[str, Dict[str, float]] = {}
            new_t: Dict[str, int] = {ob: 0 for ob in ORIGIN_BUCKETS}
            for r in ARCHETYPES:
                crow = sc_omat["counts"][r]
                alloc = _allocate_counts(arch_counts[r], [(ob, float(crow[ob])) for ob in ORIGIN_BUCKETS])
                new_c[r] = alloc
                new_p[r] = {ob: round(alloc[ob] / max(1, arch_counts[r]), 6) for ob in ORIGIN_BUCKETS}
                for ob in ORIGIN_BUCKETS:
                    new_t[ob] += alloc[ob]
            omat[scenario_id] = {"counts": new_c, "probabilities": new_p, "totals_by_origin": new_t}

    adj["archetype_counts"] = arch_counts
    adj["total_daily_population"] = sum(arch_counts.values())
    return adj, sim_params


def _apply_portal_inflow_scaling_to_matrix(
    adj: dict,
    scenario_id: str,
    portal_sum: Optional[dict],
    *,
    only_if_changed: bool = False,
    reference_totals: Optional[Dict[str, int]] = None,
) -> bool:
    """Scale external commuter buckets in `adj['origin_matrix_by_scenario'][scenario_id]` to match QGIS portal inflows.

    Returns True if any external commuter bucket was adjusted.
    """
    if not isinstance(portal_sum, dict):
        return False
    by_ob = portal_sum.get("by_origin_bucket")
    if not isinstance(by_ob, dict):
        return False

    ext_buckets = ("center_israel_train", "greater_beersheba_commuter", "adjacent_neighborhood_b")
    qgis_inflows: Dict[str, int] = {}
    for ob in ext_buckets:
        val = int((by_ob.get(ob) or {}).get("daily_inflow", 0))
        if val > 0:
            qgis_inflows[ob] = val
    if not qgis_inflows:
        return False

    omat = adj.get("origin_matrix_by_scenario")
    if not isinstance(omat, dict):
        return False
    sc_block = omat.get(scenario_id) or omat.get("baseline")
    if not isinstance(sc_block, dict) or not isinstance(sc_block.get("counts"), dict):
        return False

    sc_counts: Dict[str, Dict[str, int]] = {
        r: {ob: max(0, int((sc_block["counts"].get(r) or {}).get(ob, 0))) for ob in ORIGIN_BUCKETS}
        for r in ARCHETYPES
    }
    cur_totals = {ob: sum(sc_counts[r][ob] for r in ARCHETYPES) for ob in ORIGIN_BUCKETS}
    cmp_totals = reference_totals if reference_totals is not None else cur_totals

    if only_if_changed:
        changed = any(
            abs(qgis_inflows[ob] - cmp_totals.get(ob, cur_totals[ob])) / max(1.0, float(cmp_totals.get(ob, cur_totals[ob]))) > 0.01
            for ob in qgis_inflows
        )
        if not changed:
            return False

    for ob, target_inflow in qgis_inflows.items():
        if cur_totals[ob] <= 0:
            continue
        role_weights = [(r, float(sc_counts[r][ob])) for r in ARCHETYPES]
        alloc_roles = _allocate_counts(target_inflow, role_weights)
        for r in ARCHETYPES:
            sc_counts[r][ob] = alloc_roles[r]

    new_arch: Dict[str, int] = {}
    sc_probs: Dict[str, Dict[str, float]] = {}
    sc_totals: Dict[str, int] = {ob: 0 for ob in ORIGIN_BUCKETS}
    for r in ARCHETYPES:
        r_tot = sum(sc_counts[r].values())
        new_arch[r] = r_tot
        sc_probs[r] = {ob: round(sc_counts[r][ob] / max(1, r_tot), 6) for ob in ORIGIN_BUCKETS}
        for ob in ORIGIN_BUCKETS:
            sc_totals[ob] += sc_counts[r][ob]

    adj["archetype_counts"] = new_arch
    adj["total_daily_population"] = sum(new_arch.values())
    omat[scenario_id] = {
        "counts": sc_counts,
        "probabilities": sc_probs,
        "totals_by_origin": sc_totals,
    }
    return True


def apply_qgis_density_to_pop_spec(
    pop_spec: Optional[dict],
    world: dict,
    scenario_id: str,
    qgis_pop_path: Optional[Path | str] = None,
) -> Tuple[Optional[dict], Optional[dict]]:
    """Scale population_spec archetype totals, live-work share & external portal commuters from QGIS.

    Honors QGIS non-spatial `sim_config`, `sim_archetypes`, and `sim_origin_matrix` tables first,
    then applies building density & portal inflow scaling per `sim_config` toggles.
    Returns `(adjusted_pop_spec, qgis_scaling_info)`. Never mutates input `pop_spec`.
    """
    orig_ref_totals = (
        ((pop_spec or {}).get("origin_matrix_by_scenario") or {}).get(scenario_id, {}).get("totals_by_origin")
    )
    merged_spec, sim_params = merge_qgis_sim_params_into_pop_spec(pop_spec, world, scenario_id, qgis_pop_path)
    sc_sum, base_sum = load_qgis_population_summary(world, scenario_id, qgis_pop_path)
    portal_sum = load_qgis_portal_summary(world, scenario_id, qgis_pop_path)
    if sc_sum is None and portal_sum is None and sim_params is None:
        return pop_spec, None

    sc_cfg = ((sim_params or {}).get("sim_config") or {}).get(scenario_id) or {}
    arch_cfg = (sim_params or {}).get("sim_archetypes") or {}
    use_bldg_density = bool(sc_cfg.get("use_qgis_building_density", True))
    use_portal_inflows = bool(sc_cfg.get("use_qgis_portal_inflows", True))

    ratios = (sc_sum or {}).get("density_ratios_vs_baseline") or {}
    gfa_ratio = float(ratios.get("gfa_ratio", 1.0))
    res_ratio = float(ratios.get("residents_ratio", 1.0))
    jobs_ratio = float(ratios.get("jobs_visitors_ratio", 1.0))
    daily_ratio = float(ratios.get("daily_pop_ratio", 1.0))
    infill_res = int((sc_sum or {}).get("infill_est_residents", 0))
    infill_jobs = int((sc_sum or {}).get("infill_est_jobs_visitors", 0))
    infill_daily = int((sc_sum or {}).get("infill_est_daily_pop", 0))

    if merged_spec is None:
        # Derive a complete population_spec directly from QGIS archetype occupancy
        by_arch = (sc_sum or {}).get("by_archetype") or {}
        arch_counts = {
            r: max(50, int((by_arch.get(r) or {}).get("est_daily_pop", 0)))
            for r in ARCHETYPES
        }
        tot = sum(arch_counts.values())
        info = {
            "mode": "qgis_direct",
            "scenario_id": scenario_id,
            "total_daily_population": tot,
            "infill_est_residents": infill_res,
            "infill_est_jobs_visitors": infill_jobs,
            "density_ratios_vs_baseline": ratios,
            "portal_inflow_total": int((portal_sum or {}).get("total_daily_inflow", 0)),
        }
        return {"total_daily_population": tot, "archetype_counts": arch_counts}, info

    adj = json.loads(json.dumps(merged_spec))
    orig_arch = {r: max(0, int(adj.get("archetype_counts", {}).get(r, 0))) for r in ARCHETYPES}

    # Scale archetypes with QGIS building occupancy when enabled and not overridden by total_daily_pop_override
    new_arch = dict(orig_arch)
    has_pop_override = sc_cfg.get("total_daily_pop_override") is not None
    if use_bldg_density and not has_pop_override and scenario_id != "baseline" and sc_sum is not None:
        res_scale = max(0.5, min(2.5, 1.0 + 0.35 * (res_ratio - 1.0)))
        job_scale = max(0.5, min(2.0, 1.0 + 0.20 * (jobs_ratio - 1.0)))
        for r in ARCHETYPES:
            dsrc = str((arch_cfg.get(r) or {}).get("density_source") or "")
            if dsrc == "scale_with_buildings" or (not dsrc and r == "district_resident"):
                new_arch[r] = max(1, int(round(orig_arch[r] * res_scale)))
            elif not dsrc and r == "gavyam_worker":
                new_arch[r] = max(1, int(round(orig_arch[r] * job_scale)))

    new_total = sum(new_arch.values())
    adj["archetype_counts"] = new_arch
    adj["total_daily_population"] = new_total

    # Scale live-work conversion smoothly according to QGIS infill residential capacity!
    omat = adj.get("origin_matrix_by_scenario")
    if use_bldg_density and isinstance(omat, dict) and "baseline" in omat and "connected_mixed_use" in omat and sc_sum is not None:
        base_mat = omat["baseline"].get("counts") or {}
        s3_mat = omat["connected_mixed_use"].get("counts") or {}
        ref_new_lw = max(
            1000.0,
            float((adj.get("s3_commute_deltas") or {}).get("new_live_work_residents", 7265.0)),
        )
        if infill_res > 0:
            lw_factor = max(0.05, min(1.85, infill_res / ref_new_lw))
        else:
            lw_factor = 0.0

        sc_counts: Dict[str, Dict[str, int]] = {}
        sc_probs: Dict[str, Dict[str, float]] = {}
        sc_totals: Dict[str, int] = {ob: 0 for ob in ORIGIN_BUCKETS}

        for role in ARCHETYPES:
            r_tot = new_arch[role]
            b_row = base_mat.get(role) or {}
            s_row = s3_mat.get(role) or b_row
            b_sum = max(1.0, float(sum(b_row.values())))
            s_sum = max(1.0, float(sum(s_row.values())))

            b_p = {ob: float(b_row.get(ob, 0.0)) / b_sum for ob in ORIGIN_BUCKETS}
            s_p = {ob: float(s_row.get(ob, 0.0)) / s_sum for ob in ORIGIN_BUCKETS}

            if lw_factor <= 0.0:
                w = [(ob, b_p[ob]) for ob in ORIGIN_BUCKETS]
            else:
                raw_p: Dict[str, float] = {}
                for ob in ORIGIN_BUCKETS:
                    raw_p[ob] = max(0.0, b_p[ob] + lw_factor * (s_p[ob] - b_p[ob]))
                psum = sum(raw_p.values()) or 1.0
                w = [(ob, raw_p[ob] / psum) for ob in ORIGIN_BUCKETS]

            alloc = _allocate_counts(r_tot, w)
            sc_counts[role] = alloc
            sc_probs[role] = {ob: round(alloc[ob] / max(1, r_tot), 6) for ob in ORIGIN_BUCKETS}
            for ob in ORIGIN_BUCKETS:
                sc_totals[ob] += alloc[ob]

        omat[scenario_id] = {
            "counts": sc_counts,
            "probabilities": sc_probs,
            "totals_by_origin": sc_totals,
        }

    # Apply active QGIS portal daily_inflow scaling when enabled (without clobbering direct sim_origin_matrix edits!)
    portals_scaled = False
    if use_portal_inflows and not has_pop_override:
        portals_scaled = _apply_portal_inflow_scaling_to_matrix(
            adj,
            scenario_id,
            portal_sum,
            only_if_changed=(sim_params is not None),
            reference_totals=orig_ref_totals,
        )

    info = {
        "mode": "qgis_density_scaled",
        "scenario_id": scenario_id,
        "total_daily_population": int(adj.get("total_daily_population", new_total)),
        "infill_est_residents": infill_res,
        "infill_est_jobs_visitors": infill_jobs,
        "infill_est_daily_pop": infill_daily,
        "gfa_ratio": gfa_ratio,
        "residents_ratio": res_ratio,
        "jobs_visitors_ratio": jobs_ratio,
        "daily_pop_ratio": daily_ratio,
        "portals_scaled": portals_scaled,
        "sim_params_loaded": sim_params is not None,
        "portal_inflow_total": int((portal_sum or {}).get("total_daily_inflow", 0)),
    }
    return adj, info


def _allocate_counts(total: int, weights: Sequence[Tuple[str, float]]) -> Dict[str, int]:
    total_w = sum(max(0.0, float(w)) for _, w in weights)
    if total_w <= 0.0:
        n = max(1, len(weights))
        raw = [(k, total / n) for k, _ in weights]
    else:
        raw = [(k, total * max(0.0, float(w)) / total_w) for k, w in weights]
    counts = {k: int(v) for k, v in raw}
    rem = total - sum(counts.values())
    order = sorted(raw, key=lambda x: x[1] - int(x[1]), reverse=True)
    for i in range(rem):
        counts[order[i % len(order)][0]] += 1
    return counts


def _extract_archetype_counts(
    pop_spec: Optional[dict], population_override: Optional[int]
) -> Tuple[int, Dict[str, int]]:
    """Resolve exact N_real and per-archetype counts from population_spec or fallback."""
    if pop_spec is not None and isinstance(pop_spec.get("archetype_counts"), dict):
        spec_arch = {r: max(0, int(pop_spec["archetype_counts"].get(r, 0))) for r in ARCHETYPES}
        spec_total = int(pop_spec.get("total_daily_population") or sum(spec_arch.values()))
        if population_override is None or population_override == spec_total:
            # Ensure exact sum
            if sum(spec_arch.values()) != spec_total and sum(spec_arch.values()) > 0:
                spec_arch = _allocate_counts(spec_total, [(r, float(spec_arch[r])) for r in ARCHETYPES])
            return sum(spec_arch.values()), spec_arch
        # Proportional scaling when user explicitly overrides --population
        scaled = _allocate_counts(int(population_override), [(r, float(spec_arch[r])) for r in ARCHETYPES])
        return int(population_override), scaled

    total = int(population_override) if population_override is not None else 4000
    return total, _allocate_counts(total, ARCHETYPE_WEIGHTS)


def _extract_origin_counts_for_role(
    role: str,
    role_total: int,
    scenario_id: str,
    pop_spec: Optional[dict],
) -> Dict[str, int]:
    """Return exact integer origin-bucket counts summing to `role_total` for `(scenario, role)`."""
    if pop_spec is not None and isinstance(pop_spec.get("origin_matrix_by_scenario"), dict):
        mat = pop_spec["origin_matrix_by_scenario"]
        sc_block = mat.get(scenario_id) or mat.get("baseline")
        if isinstance(sc_block, dict):
            role_map = sc_block.get("counts") or sc_block.get("probabilities") or sc_block
            if isinstance(role_map, dict) and isinstance(role_map.get(role), dict):
                row = role_map[role]
                weights = [(ob, max(0.0, float(row.get(ob, 0.0)))) for ob in ORIGIN_BUCKETS]
                return _allocate_counts(role_total, weights)

    # Fallback deterministic baseline / S3 origin distribution
    p_train, p_gbs, p_nb, p_lw = BASELINE_ORIGIN_PROBS[role]
    if scenario_id == "connected_mixed_use":
        c_train, c_gbs, c_nb = S3_LIVE_WORK_CONVERSION[role]
        p_t3 = p_train * (1.0 - c_train)
        p_g3 = p_gbs * (1.0 - c_gbs)
        p_n3 = p_nb * (1.0 - c_nb)
        p_l3 = p_lw + p_train * c_train + p_gbs * c_gbs + p_nb * c_nb
        weights = [
            ("center_israel_train", p_t3),
            ("greater_beersheba_commuter", p_g3),
            ("adjacent_neighborhood_b", p_n3),
            ("district_live_work", p_l3),
        ]
    else:
        weights = [
            ("center_israel_train", p_train),
            ("greater_beersheba_commuter", p_gbs),
            ("adjacent_neighborhood_b", p_nb),
            ("district_live_work", p_lw),
        ]
    return _allocate_counts(role_total, weights)


def build_paired_assignments(
    *,
    pop_spec: Optional[dict],
    population_override: Optional[int],
    visual_sample_size: Optional[int],
    seed: int,
) -> Tuple[List[Tuple[str, str, str, Optional[dict]]], int]:
    """Build exact CRN-paired `(role, base_origin, s3_origin, featured)` for all N_real agents.

    Crucially places the exact stratified visual sample (`pids 0 .. N_vis - 1`,
    always starting with the 8 curated featured story arcs at `pids 0..7`) at
    dense low PIDs so S1, S2, and S3 all visualize the EXACT SAME stratified
    4,000 people while simulating 100% of `N_real` real-world daily occupants!
    """
    n_real, arch_counts = _extract_archetype_counts(pop_spec, population_override)
    if visual_sample_size is None:
        spec_vis = int((pop_spec or {}).get("visual_sample_size", 4000))
        n_vis = min(n_real, max(1, spec_vis))
    else:
        n_vis = min(n_real, max(1, int(visual_sample_size)))

    # 1. Pin featured agents (pids 0..7 when n_real >= 8 and roles have room)
    featured_items: List[Tuple[str, str, str, Optional[dict]]] = []
    feat_role_base: Dict[Tuple[str, str], int] = defaultdict(int)
    feat_role_s3: Dict[Tuple[str, str], int] = defaultdict(int)
    if n_real >= len(FEATURED_SPECS):
        for fs in FEATURED_SPECS:
            r = fs["role"]
            if arch_counts.get(r, 0) > 0:
                featured_items.append((r, fs["base_origin"], fs["s3_origin"], fs))
                feat_role_base[(r, fs["base_origin"])] += 1
                feat_role_s3[(r, fs["s3_origin"])] += 1

    # 2. For every archetype, pair exact baseline counts with exact S3 counts cleanly!
    #    Preserves exact marginals in S1/S2 AND S3 with minimal origin transitions
    #    (mostly external commuters converting into district_live_work in S3).
    strata: Dict[Tuple[str, str, str], int] = defaultdict(int)

    for role in ARCHETYPES:
        tot_r = arch_counts[role]
        if tot_r <= 0:
            continue
        c1 = _extract_origin_counts_for_role(role, tot_r, "baseline", pop_spec)
        c3 = _extract_origin_counts_for_role(role, tot_r, "connected_mixed_use", pop_spec)

        # Subtract already-placed featured agents of this role cleanly
        for ob in ORIGIN_BUCKETS:
            fb = feat_role_base.get((role, ob), 0)
            if fb > 0:
                c1[ob] = max(0, c1[ob] - fb)
            f3 = feat_role_s3.get((role, ob), 0)
            if f3 > 0:
                c3[ob] = max(0, c3[ob] - f3)

        # Ensure c1 and c3 still sum to remaining role count
        rem_r = tot_r - sum(1 for item in featured_items if item[0] == role)
        for c_map in (c1, c3):
            diff = rem_r - sum(c_map.values())
            if diff != 0:
                best_ob = max(ORIGIN_BUCKETS, key=lambda o: c_map[o])
                c_map[best_ob] = max(0, c_map[best_ob] + diff)

        # Keep identical origins where overlap exists
        surplus_from: List[str] = []
        deficit_to: List[str] = []
        for ob in ORIGIN_BUCKETS:
            keep = min(c1[ob], c3[ob])
            if keep > 0:
                strata[(role, ob, ob)] += keep
            if c1[ob] > keep:
                surplus_from.extend([ob] * (c1[ob] - keep))
            if c3[ob] > keep:
                deficit_to.extend([ob] * (c3[ob] - keep))

        # Pair surplus -> deficit deterministically
        pair_rng = random.Random(seed * 911 + ROLE_TO_IDX[role] * 37)
        pair_rng.shuffle(surplus_from)
        pair_rng.shuffle(deficit_to)
        for b_from, b_to in zip(surplus_from, deficit_to):
            strata[(role, b_from, b_to)] += 1

    # 3. Allocate exact proportional stratified visual sample across all (role, s1_orig, s3_orig) strata!
    vis_rem = max(0, n_vis - len(featured_items))
    sorted_keys = sorted(strata.keys())
    vis_counts = _allocate_counts(vis_rem, [(k, float(strata[k])) for k in sorted_keys]) if vis_rem > 0 else {}

    vis_pool: List[Tuple[str, str, str, Optional[dict]]] = []
    bg_pool: List[Tuple[str, str, str, Optional[dict]]] = []

    for k in sorted_keys:
        cnt = strata[k]
        v_cnt = min(cnt, vis_counts.get(k, 0))
        role, b1, b3 = k
        if v_cnt > 0:
            vis_pool.extend([(role, b1, b3, None)] * v_cnt)
        if cnt > v_cnt:
            bg_pool.extend([(role, b1, b3, None)] * (cnt - v_cnt))

    # Shuffle visual pool (pids 8..N_vis-1) and background pool (pids N_vis..N_real-1) deterministically
    shuf_rng = random.Random(seed * 7919 + 17)
    shuf_rng.shuffle(vis_pool)
    shuf_rng.shuffle(bg_pool)

    all_paired = featured_items + vis_pool + bg_pool
    actual_n_vis = len(featured_items) + len(vis_pool)
    return all_paired, actual_n_vis


DISTRICT_BOUNDARY_PATH = Path(__file__).resolve().parent.parent / "data" / "context_surroundings.json"
_BOUNDARY_CACHE: Dict[str, Optional[List[List[float]]]] = {}


def point_in_polygon(x: float, y: float, poly: Sequence[Sequence[float]]) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def district_boundary_for_world(world: dict, world_path: Optional[Path] = None) -> Optional[List[List[float]]]:
    """District boundary for a world: QGIS-synced `meta.innovation_district_boundary` first, then
    `context_surroundings.json` next to the world file (legacy layout); None when unavailable."""
    poly = (world.get("meta") or {}).get("innovation_district_boundary")
    if poly and len(poly) >= 3:
        return [list(map(float, pt[:2])) for pt in poly]
    if world_path is not None:
        return load_district_boundary(Path(world_path).parent / "context_surroundings.json")
    return load_district_boundary()


def load_district_boundary(path: Optional[Path] = None) -> Optional[List[List[float]]]:
    """Official Innovation District boundary (OSM way 789808035) in local metres, as stored by
    build_world.py in data/context_surroundings.json; None when unavailable."""
    p = Path(path) if path is not None else DISTRICT_BOUNDARY_PATH
    key = str(p)
    if key not in _BOUNDARY_CACHE:
        poly = None
        if p.exists():
            try:
                with p.open("r", encoding="utf-8") as fh:
                    poly = json.load(fh).get("innovation_district_boundary")
            except (OSError, ValueError):
                poly = None
        _BOUNDARY_CACHE[key] = poly if poly and len(poly) >= 3 else None
    return _BOUNDARY_CACHE[key]


class _AnchorPool:
    """Deterministic lookup of portals, zone buildings, and POIs across scenarios."""

    def __init__(self, world: dict, graph: RoadGraph) -> None:
        self.graph = graph
        self.nodes = world["nodes"]
        self.pois = world["pois"]
        self.buildings = world["buildings"]
        self.portals = list(world.get("portals") or [])

        self.portals_by_origin: Dict[str, List[dict]] = defaultdict(list)
        for p in sorted(self.portals, key=lambda x: str(x["id"])):
            self.portals_by_origin[str(p.get("origin_bucket", ""))].append(p)

        # Railway mainline polyline (barrier "bar_rail_corridor", from OSM via build_world.py), used
        # to put road-commuter portals on the same side of the railway as the destination.
        self.rail_line: List[Tuple[float, float]] = []
        for b in world.get("barriers", ()):
            if str(b.get("id")) == "bar_rail_corridor":
                self.rail_line = [(float(x), float(y)) for x, y in (b.get("points") or ())]
        self._rail_side_cache: Dict[int, int] = {}
        # Set per agent by generate_population: True when the agent is already live-work in the baseline.
        self.keep_baseline_home: bool = False

        self.nodes_by_zone: Dict[str, List[int]] = defaultdict(list)
        for nd in self.nodes:
            self.nodes_by_zone[str(nd.get("zone", "district_surround"))].append(int(nd["id"]))

        self.pois_by_kind: Dict[str, List[dict]] = defaultdict(list)
        self.infill_pois_by_kind: Dict[str, List[dict]] = defaultdict(list)
        self.base_pois_by_kind: Dict[str, List[dict]] = defaultdict(list)
        for p in sorted(self.pois, key=lambda x: (bool(x.get("is_infill", False)), str(x["id"]))):
            k = str(p["kind"])
            self.pois_by_kind[k].append(p)
            if p.get("is_infill"):
                self.infill_pois_by_kind[k].append(p)
            else:
                self.base_pois_by_kind[k].append(p)

        self.bldgs_by_zone: Dict[str, List[dict]] = defaultdict(list)
        self.bldgs_by_cat: Dict[str, List[dict]] = defaultdict(list)
        self.infill_bldgs_by_cat: Dict[str, List[dict]] = defaultdict(list)
        self.base_bldgs_by_zone: Dict[str, List[dict]] = defaultdict(list)
        for b in sorted(self.buildings, key=lambda x: (bool(x.get("is_infill", False)), str(x["id"]))):
            z = str(b.get("zone", "district_surround"))
            c = str(b.get("category", "other"))
            self.bldgs_by_zone[z].append(b)
            self.bldgs_by_cat[c].append(b)
            if b.get("is_infill"):
                self.infill_bldgs_by_cat[c].append(b)
            else:
                self.base_bldgs_by_zone[z].append(b)

        self.has_infill_housing: bool = bool(
            self.infill_pois_by_kind.get("housing")
            or self.infill_pois_by_kind.get("dormitory")
            or self.infill_bldgs_by_cat.get("dormitory")
            or self.infill_bldgs_by_cat.get("mixed_use_highrise")
            or self.infill_bldgs_by_cat.get("mixed_use_infill")
            or self.infill_bldgs_by_cat.get("residential")
            or any(
                b.get("is_infill")
                and (
                    b.get("land_use") in ("mixed_use", "residential", "dormitory")
                    or b.get("is_mixed_use")
                    or int(b.get("est_residents") or 0) > 0
                )
                for b in self.buildings
            )
        )
        self.has_infill_offices: bool = bool(
            self.infill_pois_by_kind.get("tech_office")
            or self.infill_bldgs_by_cat.get("office_tower")
            or any(b.get("is_infill") and b.get("land_use") == "office_tech" for b in self.buildings)
        )
        self.has_infill_campus: bool = bool(
            self.infill_pois_by_kind.get("campus_building")
            or self.infill_bldgs_by_cat.get("bgu_academic")
            or any(b.get("is_infill") and b.get("land_use") == "academic" for b in self.buildings)
        )
        self.has_kindergarten: bool = bool(self.pois_by_kind.get("kindergarten"))

        # Official district boundary (OSM way 789808035) and zone polygons, used to keep
        # daycare trips and off-site breaks inside the modeled area.
        self.district_boundary: Optional[List[List[float]]] = district_boundary_for_world(world)
        self.zone_polygons: Dict[str, List[List[float]]] = {
            str(z): list(v.get("polygon") or []) for z, v in (world.get("zones") or {}).items()
        }
        # Scope (Ariel Noyman, 2026-12-03): "we do not simulate activities near the district
        # boundary (i.e. school drop offs)". Only kindergartens inside the boundary are modeled.
        self.kindergarten_ids_in_district: set[str] = {
            str(p["id"])
            for p in self.pois_by_kind.get("kindergarten", ())
            if self.in_district(float(p["x"]), float(p["y"]))
        }
        self._offsite_cache: Dict[Tuple[int, str], List[dict]] = {}
        # Break destination choice (pick_break_venue): campus gating of this world, as in simulate.py.
        self.is_campus_gated = tpl.build_campus_barrier_checker(world)
        self._break_cand_cache: Dict[Tuple[int, str, str, int], Tuple[str, bool, List[tuple]]] = {}
        self._onsite_cache: Dict[str, List[dict]] = {}

        # Capacity-weighted anchor pools: prefer QGIS building occupancy (`est_residents`,
        # `est_jobs_visitors`, `est_daily_pop`) when present, with graceful fallback to `levels`!
        infill_node_levels: Dict[int, float] = {}
        infill_node_res: Dict[int, float] = defaultdict(float)
        infill_node_jobs: Dict[int, float] = defaultdict(float)
        self._node_res_weight: Dict[int, float] = defaultdict(float)
        self._node_jobs_weight: Dict[int, float] = defaultdict(float)
        self._bldg_by_id: Dict[str, dict] = {}
        self.has_qgis_occupancy: bool = False

        for b in self.buildings:
            bid = str(b.get("id") or "")
            if bid:
                self._bldg_by_id[bid] = b
            nid = int(b["node_id"])
            b_res = float(b.get("est_residents") or 0.0)
            b_jobs = float(b.get("est_jobs_visitors") or 0.0)
            if b_res > 0.0 or b_jobs > 0.0 or b.get("est_daily_pop") is not None:
                self.has_qgis_occupancy = True
            if b_res > 0.0:
                self._node_res_weight[nid] += b_res
            if b_jobs > 0.0:
                self._node_jobs_weight[nid] += b_jobs
            if b.get("is_infill"):
                lvl = float(b.get("levels") or max(1.0, float(b.get("height_m", 15.0)) / 3.4))
                if lvl > infill_node_levels.get(nid, 0.0):
                    infill_node_levels[nid] = lvl
                if b_res > 0.0:
                    infill_node_res[nid] += b_res
                if b_jobs > 0.0:
                    infill_node_jobs[nid] += b_jobs

        def _poi_res_weight(p: dict, default_lvl: float) -> float:
            b = self._bldg_by_id.get(str(p.get("building_id") or ""))
            if b is not None and float(b.get("est_residents") or 0.0) > 0.0:
                return float(b["est_residents"])
            nid = int(p["node_id"])
            if infill_node_res.get(nid, 0.0) > 0.0:
                return infill_node_res[nid]
            return infill_node_levels.get(nid, default_lvl)

        def _poi_jobs_weight(p: dict, default_lvl: float) -> float:
            b = self._bldg_by_id.get(str(p.get("building_id") or ""))
            if b is not None and float(b.get("est_jobs_visitors") or 0.0) > 0.0:
                return float(b["est_jobs_visitors"])
            nid = int(p["node_id"])
            if infill_node_jobs.get(nid, 0.0) > 0.0:
                return infill_node_jobs[nid]
            return infill_node_levels.get(nid, default_lvl)

        def _build_weighted(items: List[Tuple[int, Optional[str], float]]) -> Tuple[List[Tuple[int, Optional[str]]], List[float]]:
            anchors: List[Tuple[int, Optional[str]]] = []
            cum_w: List[float] = []
            acc = 0.0
            for nid, pid_s, w in items:
                ww = max(0.25, float(w))
                acc += ww
                anchors.append((nid, pid_s))
                cum_w.append(acc)
            return anchors, cum_w

        # Housing pools: weight proportionally to QGIS `est_residents` (fallback: building levels)
        stud_items: List[Tuple[int, Optional[str], float]] = []
        gen_items: List[Tuple[int, Optional[str], float]] = []
        seen_housing_nids: set[int] = set()
        for p in self.infill_pois_by_kind.get("dormitory", ()):
            nid = int(p["node_id"])
            cap_w = _poi_res_weight(p, 8.0)
            stud_items.append((nid, str(p["id"]), cap_w * 2.6))
            gen_items.append((nid, str(p["id"]), cap_w * 0.35))
            seen_housing_nids.add(nid)
        for p in self.infill_pois_by_kind.get("housing", ()):
            nid = int(p["node_id"])
            cap_w = _poi_res_weight(p, 8.0)
            pz = str(p.get("zone", ""))
            stud_mult = 1.05 if pz in ("north_innovation_open", "train_station") else 0.70
            stud_items.append((nid, str(p["id"]), cap_w * stud_mult))
            gen_items.append((nid, str(p["id"]), cap_w * 1.45))
            seen_housing_nids.add(nid)
        for b in self.buildings:
            if not b.get("is_infill"):
                continue
            cat = str(b.get("category", "other"))
            lu = str(b.get("land_use", ""))
            if cat not in ("mixed_use_highrise", "mixed_use_infill", "residential", "dormitory") and lu not in ("mixed_use", "residential", "dormitory") and int(b.get("est_residents") or 0) <= 0:
                continue
            nid = int(b["node_id"])
            if nid in seen_housing_nids:
                continue
            b_res = float(b.get("est_residents") or 0.0)
            cap_w = b_res if b_res > 0.0 else float(b.get("levels") or max(1.0, float(b.get("height_m", 15.0)) / 3.4))
            is_dorm = (cat == "dormitory" or lu == "dormitory")
            stud_items.append((nid, None, cap_w * (2.2 if is_dorm else 0.75)))
            gen_items.append((nid, None, cap_w * (0.35 if is_dorm else 1.25)))
            seen_housing_nids.add(nid)

        self._infill_student_anchors, self._infill_student_cumw = _build_weighted(stud_items)
        self._infill_housing_anchors, self._infill_housing_cumw = _build_weighted(gen_items)

        # Infill innovation office tower pool (weighted by QGIS `est_jobs_visitors` or levels)
        off_items: List[Tuple[int, Optional[str], float]] = []
        seen_off_nids: set[int] = set()
        for p in self.infill_pois_by_kind.get("tech_office", ()):
            nid = int(p["node_id"])
            cap_w = _poi_jobs_weight(p, 10.0)
            off_items.append((nid, str(p["id"]), cap_w))
            seen_off_nids.add(nid)
        for b in self.buildings:
            if not b.get("is_infill"):
                continue
            if b.get("category") != "office_tower" and b.get("land_use") != "office_tech":
                continue
            nid = int(b["node_id"])
            if nid not in seen_off_nids:
                b_jobs = float(b.get("est_jobs_visitors") or 0.0)
                cap_w = b_jobs if b_jobs > 0.0 else float(b.get("levels") or max(1.0, float(b.get("height_m", 32.0)) / 3.4))
                off_items.append((nid, None, cap_w))
                seen_off_nids.add(nid)
        self._infill_office_anchors, self._infill_office_cumw = _build_weighted(off_items)

        # Infill BGU Northern Campus academic/research wings pool (weighted by QGIS `est_jobs_visitors` or levels)
        camp_items: List[Tuple[int, Optional[str], float]] = []
        seen_camp_nids: set[int] = set()
        for p in self.infill_pois_by_kind.get("campus_building", ()):
            nid = int(p["node_id"])
            cap_w = _poi_jobs_weight(p, 7.0)
            camp_items.append((nid, str(p["id"]), cap_w))
            seen_camp_nids.add(nid)
        for b in self.buildings:
            if not b.get("is_infill"):
                continue
            if b.get("category") != "bgu_academic" and b.get("land_use") != "academic":
                continue
            nid = int(b["node_id"])
            if nid not in seen_camp_nids:
                b_jobs = float(b.get("est_jobs_visitors") or 0.0)
                cap_w = b_jobs if b_jobs > 0.0 else float(b.get("levels") or max(1.0, float(b.get("height_m", 24.0)) / 3.4))
                camp_items.append((nid, None, cap_w))
                seen_camp_nids.add(nid)
        self._infill_campus_anchors, self._infill_campus_cumw = _build_weighted(camp_items)

        # Infill retail/amenity pool across all dense S3 zones
        amen_items: List[Tuple[int, Optional[str], float]] = []
        for k in ("supermarket", "shop", "cafe", "restaurant", "shaded_plaza"):
            for p in self.infill_pois_by_kind.get(k, ()):
                amen_items.append((int(p["node_id"]), str(p["id"]), max(1.0, float(p.get("capacity", 50)) / 50.0)))
        self._infill_amenity_anchors, self._infill_amenity_cumw = _build_weighted(amen_items)

        # Pre-cache fast node lookup pools for 40k agent generation speed
        self._poi_pool_cache: Dict[Tuple[Tuple[str, ...], Optional[str], bool, bool], List[dict]] = {}
        self._zone_node_pool_cache: Dict[Tuple[str, Tuple[str, ...], bool, bool, Optional[str]], Tuple[List[Tuple[int, Optional[str]]], Optional[List[float]]]] = {}

    @staticmethod
    def _sample_weighted(
        rng: random.Random,
        anchors: List[Tuple[int, Optional[str]]],
        cumw: List[float],
    ) -> Optional[Tuple[int, Optional[str]]]:
        if not anchors:
            return None
        r = rng.random() * cumw[-1]
        idx = bisect.bisect_left(cumw, r)
        if idx >= len(anchors):
            idx = len(anchors) - 1
        return anchors[idx]

    def in_district(self, x: float, y: float) -> bool:
        if not self.district_boundary:
            return True
        return point_in_polygon(x, y, self.district_boundary)

    def in_zone(self, zone: str, x: float, y: float) -> bool:
        poly = self.zone_polygons.get(zone)
        return bool(poly) and point_in_polygon(x, y, poly)

    def pick_kindergarten_in_district(self, rng: random.Random) -> Optional[dict]:
        """Draw a kindergarten as before, then keep it only if it lies inside the district.

        Parents whose daycare falls outside simply skip the detour (out of model scope, see
        kindergarten_ids_in_district). The draw itself is unchanged, so pairing is kept."""
        # Drawn from the base (non-infill) kindergartens, identical in every world, so whether a
        # parent's daycare trip is in scope never depends on the scenario (paired identity).
        kg = self.pick_poi(rng, ("kindergarten",), prefer_base=True)
        if kg is None or str(kg["id"]) not in self.kindergarten_ids_in_district:
            return None
        return kg

    _BREAK_KINDS: Tuple[str, ...] = ("cafe", "restaurant", "cafeteria", "shop", "supermarket", "shaded_plaza")

    def pick_offsite_venue(self, rng: random.Random, work_node: int, zone: str) -> Optional[dict]:
        """Break venue outside the work zone polygon but inside the district: one of the 8
        nearest food/retail/plaza POIs to the work node."""
        key = (work_node, zone)
        pool = self._offsite_cache.get(key)
        if pool is None:
            wx, wy = self.graph.node_x_l[work_node], self.graph.node_y_l[work_node]
            cands = []
            for k in self._BREAK_KINDS:
                for p in self.pois_by_kind.get(k, ()):
                    x, y = float(p["x"]), float(p["y"])
                    if self.in_zone(zone, x, y) or not self.in_district(x, y):
                        continue
                    cands.append((math.hypot(x - wx, y - wy), str(p["id"]), p))
            cands.sort(key=lambda c: (c[0], c[1]))
            pool = [p for _, _, p in cands[:8]]
            self._offsite_cache[key] = pool
        if not pool:
            return None
        return pool[rng.randrange(len(pool))]

    # Upper bound on a one-way break walk (m); a 90-min break at 1.5 m/s allows ~3.6 km, so this
    # only trims the route search, never the reachability test below.
    _BREAK_MAX_RADIUS_M = 3000.0
    _BREAK_MIN_STAY_S = 600.0

    def pick_break_venue(
        self,
        u: float,
        *,
        origin_node: int,
        zone: str,
        intent: str,
        t_start: int,
        dur_s: float,
        role: str,
        origin_bucket: str,
        walk_speed: float,
        heat_sens: float,
    ) -> Optional[dict]:
        """Off-site break venue chosen with the model's destination-choice utility.

        Candidates: POIs open at the break hour for the break intent (RoadGraph.open_pois_for_intent,
        the same categories and opening hours as discretionary trips), outside the work-zone polygon
        and inside the district boundary, and reachable within the break: round-trip walk at the
        agent's speed (fastest route, static, no congestion) plus a stay of at least 10 min must fit
        in `dur_s`. Choice: softmax over decisions.destination_score (the pick_destination utility of
        the decision engine: campus relation incl. gates and rail crossings, walk time, delay, shade,
        price, kind), temperature PICK_DESTINATION_TEMPERATURE, sampled by inverse CDF with the single
        uniform `u` (one draw per break, so the per-PID stream advances identically in every world).
        Returns None when no candidate is reachable."""
        hr = int(t_start // 3600) % 24
        ox, oy = self.graph.node_x_l[origin_node], self.graph.node_y_l[origin_node]
        key = (origin_node, zone, intent, hr)
        cached = self._break_cand_cache.get(key)
        if cached is None:
            orig_c = tpl.resolve_campus_area(str(self.graph.node_zone[origin_node]), ox, oy)
            orig_g = self.is_campus_gated(orig_c, "surround")
            base: List[tuple] = []
            for p in sorted(self.graph.open_pois_for_intent(intent, hr + 0.5), key=lambda q: str(q["id"])):
                x, y = float(p["x"]), float(p["y"])
                if self.in_zone(zone, x, y) or not self.in_district(x, y):
                    continue
                if math.hypot(x - ox, y - oy) > self._BREAK_MAX_RADIUS_M:
                    continue
                rt = self.graph.get_fastest_route(origin_node, int(p["node_id"]))
                if rt is None:
                    continue
                pc = tpl.resolve_campus_area(str(p.get("zone", "district_surround")), x, y,
                                             is_infill=bool(p.get("is_infill", False)))
                base.append((p, rt, pc))
            cached = (orig_c, orig_g, base)
            self._break_cand_cache[key] = cached
        orig_c, orig_g, base = cached
        shade_val = float(tpl.weather_for_sim_t(t_start)["shade_value"])
        scores: List[float] = []
        cands: List[dict] = []
        for p, rt, pc in base:
            live = self.graph.evaluate_route_live(rt, walk_speed)
            if 2.0 * live["walk_min"] * 60.0 + self._BREAK_MIN_STAY_S > dur_s:
                continue
            cand = {
                "kind": str(p["kind"]),
                "zone": str(p.get("zone", "district_surround")),
                "campus": pc,
                "walk_min": live["walk_min"],
                "shade_pct": live["shade_pct"],
                "crowd_level": live["crowd_level"],
                "price_tier": str(p.get("price_tier", "mid")),
                "crossing_delay_min": live["delay_min"],
                "is_infill": bool(p.get("is_infill", False)),
                "crosses_rail": bool(rt.has_bridge or ("rail_crossing" in rt.corridor_tags)),
                "crosses_gate": bool(rt.has_gate or live["has_barrier"]),
                "target_gated": self.is_campus_gated(orig_c, pc),
            }
            scores.append(destination_score(
                role=role, origin_bucket=origin_bucket, intent=intent, orig_campus=orig_c,
                origin_gated=orig_g, cand=cand, urgency="low", heat_sensitivity=heat_sens,
                shade_val=shade_val,
            ))
            cands.append(p)
        if not cands:
            return None
        inv_t = 1.0 / PICK_DESTINATION_TEMPERATURE
        m = max(scores)
        w = [math.exp(max(-40.0, (sc - m) * inv_t)) for sc in scores]
        r = u * sum(w)
        acc = 0.0
        for p, wi in zip(cands, w):
            acc += wi
            if r <= acc:
                return p
        return cands[-1]

    def pick_onsite_food(self, rng: random.Random, zone: str) -> Optional[dict]:
        """Lunch venue inside the work zone polygon (cafeteria / cafe / restaurant)."""
        pool = self._onsite_cache.get(zone)
        if pool is None:
            pool = [
                p
                for k in ("cafeteria", "cafe", "restaurant")
                for p in self.pois_by_kind.get(k, ())
                if self.in_zone(zone, float(p["x"]), float(p["y"]))
            ]
            self._onsite_cache[zone] = pool
        if not pool:
            return None
        return pool[rng.randrange(len(pool))]

    def pick_infill_housing(self, rng: random.Random, role: str) -> Optional[Tuple[int, Optional[str]]]:
        if role == "bgu_student" and self._infill_student_anchors:
            return self._sample_weighted(rng, self._infill_student_anchors, self._infill_student_cumw)
        if self._infill_housing_anchors:
            return self._sample_weighted(rng, self._infill_housing_anchors, self._infill_housing_cumw)
        return None

    def pick_infill_office(self, rng: random.Random) -> Optional[Tuple[int, Optional[str]]]:
        return self._sample_weighted(rng, self._infill_office_anchors, self._infill_office_cumw)

    def pick_infill_campus(self, rng: random.Random) -> Optional[Tuple[int, Optional[str]]]:
        return self._sample_weighted(rng, self._infill_campus_anchors, self._infill_campus_cumw)

    def pick_infill_amenity(self, rng: random.Random) -> Optional[Tuple[int, Optional[str]]]:
        return self._sample_weighted(rng, self._infill_amenity_anchors, self._infill_amenity_cumw)

    def pick_poi(
        self,
        rng: random.Random,
        kinds: Sequence[str],
        zone: Optional[str] = None,
        prefer_base: bool = False,
        only_infill: bool = False,
    ) -> Optional[dict]:
        key = (tuple(kinds), zone, prefer_base, only_infill)
        pool = self._poi_pool_cache.get(key)
        if pool is None:
            pool = []
            for k in kinds:
                if only_infill:
                    items = self.infill_pois_by_kind.get(k, [])
                elif prefer_base:
                    items = self.base_pois_by_kind.get(k, []) or self.pois_by_kind.get(k, [])
                else:
                    items = self.pois_by_kind.get(k, [])
                if zone is not None:
                    pool.extend([p for p in items if p.get("zone") == zone])
                else:
                    pool.extend(items)
            if not pool and zone is not None:
                # Fallback without zone filter
                for k in kinds:
                    if only_infill:
                        items = self.infill_pois_by_kind.get(k, [])
                    elif prefer_base:
                        items = self.base_pois_by_kind.get(k, []) or self.pois_by_kind.get(k, [])
                    else:
                        items = self.pois_by_kind.get(k, [])
                    pool.extend(items)
            self._poi_pool_cache[key] = pool
        if not pool:
            return None
        return pool[rng.randrange(len(pool))]

    def pick_node_in_zone(
        self,
        rng: random.Random,
        zone: str,
        categories: Sequence[str] = (),
        prefer_base: bool = True,
        only_infill: bool = False,
        weight_field: Optional[str] = None,
    ) -> Tuple[int, Optional[str]]:
        eff_wf = weight_field if self.has_qgis_occupancy else None
        key = (zone, tuple(categories), prefer_base, only_infill, eff_wf)
        cached = self._zone_node_pool_cache.get(key)
        if cached is None:
            pool: List[Tuple[int, Optional[str]]] = []
            weights: List[float] = []

            def _node_w(nid: int, b: Optional[dict] = None) -> float:
                if eff_wf is None:
                    return 1.0
                if b is not None and float(b.get(eff_wf) or 0.0) > 0.0:
                    return float(b[eff_wf])
                if eff_wf == "est_residents":
                    return max(1.0, self._node_res_weight.get(nid, 1.0))
                if eff_wf == "est_jobs_visitors":
                    return max(1.0, self._node_jobs_weight.get(nid, 1.0))
                return 1.0

            if only_infill:
                for cat in categories:
                    for p in self.infill_pois_by_kind.get(cat, ()):
                        nid = int(p["node_id"])
                        pool.append((nid, str(p["id"])))
                        weights.append(_node_w(nid, self._bldg_by_id.get(str(p.get("building_id") or ""))))
                if not pool:
                    for cat in categories:
                        for b in self.infill_bldgs_by_cat.get(cat, ()):
                            nid = int(b["node_id"])
                            pool.append((nid, None))
                            weights.append(_node_w(nid, b))
                if not pool:
                    for b in self.buildings:
                        if b.get("is_infill"):
                            nid = int(b["node_id"])
                            pool.append((nid, None))
                            weights.append(_node_w(nid, b))
            else:
                if categories:
                    for k in categories:
                        items = (self.base_pois_by_kind.get(k, []) or self.pois_by_kind.get(k, [])) if prefer_base else self.pois_by_kind.get(k, [])
                        for p in items:
                            if p.get("zone") == zone:
                                nid = int(p["node_id"])
                                pool.append((nid, str(p["id"])))
                                weights.append(_node_w(nid, self._bldg_by_id.get(str(p.get("building_id") or ""))))
                if not pool:
                    blist = (self.base_bldgs_by_zone.get(zone) if prefer_base else self.bldgs_by_zone.get(zone)) or self.bldgs_by_zone.get(zone, [])
                    if categories and blist:
                        cat_set = set(categories)
                        matched = [b for b in blist if b.get("category") in cat_set]
                        pool = [(int(b["node_id"]), None) for b in matched]
                        weights = [_node_w(int(b["node_id"]), b) for b in matched]
                    if not pool and blist:
                        pool = [(int(b["node_id"]), None) for b in blist]
                        weights = [_node_w(int(b["node_id"]), b) for b in blist]
                if not pool:
                    nlist = self.nodes_by_zone.get(zone, [])
                    pool = [(nid, None) for nid in nlist]
                    weights = [1.0] * len(pool)

            cum_w: Optional[List[float]] = None
            if eff_wf is not None and len(pool) > 1 and any(w != weights[0] for w in weights):
                cum_w = []
                acc = 0.0
                for w in weights:
                    acc += max(0.25, w)
                    cum_w.append(acc)
            cached = (pool, cum_w)
            self._zone_node_pool_cache[key] = cached

        pool, cum_w = cached
        if pool:
            if cum_w is not None:
                picked = self._sample_weighted(rng, pool, cum_w)
                if picked is not None:
                    return picked
            return pool[rng.randrange(len(pool))]
        return rng.randrange(len(self.nodes)), None

    def rail_side(self, x: float, y: float) -> int:
        """+1 / -1 side of the railway mainline (sign of the cross product with the nearest rail
        segment); 0 when the world has no rail line."""
        best_d, side = float("inf"), 0
        for (ax, ay), (bx, by) in zip(self.rail_line, self.rail_line[1:]):
            vx, vy = bx - ax, by - ay
            t = max(0.0, min(1.0, ((x - ax) * vx + (y - ay) * vy) / (vx * vx + vy * vy or 1.0)))
            d = (x - ax - t * vx) ** 2 + (y - ay - t * vy) ** 2
            if d < best_d:
                best_d = d
                side = 1 if vx * (y - ay) - vy * (x - ax) > 0 else -1
        return side

    def node_rail_side(self, node: int) -> int:
        s = self._rail_side_cache.get(node)
        if s is None:
            s = self.rail_side(self.graph.node_x_l[node], self.graph.node_y_l[node])
            self._rail_side_cache[node] = s
        return s

    def pick_portal_for_origin(
        self,
        rng: random.Random,
        origin_bucket: str,
        work_node: int,
    ) -> Optional[dict]:
        portals = self.portals_by_origin.get(origin_bucket)
        if not portals:
            return None
        if origin_bucket == "greater_beersheba_commuter" and self.rail_line:
            # Assumed, to be checked with Ariel: road commuters (car/bus) park or alight on the same
            # side of the railway as their destination (Gav-Yam parking and bus stops are on the
            # Gav-Yam side; BGU/Soroka ones on the city side), so they do not walk across the rail
            # footbridges from a far-side road portal. Rail riders (train portal) keep crossing.
            # If no road portal lies on the destination's side, all portals stay candidates.
            dest_side = self.node_rail_side(work_node)
            same_side = [p for p in portals if self.rail_side(float(p["x"]), float(p["y"])) == dest_side]
            if same_side:
                portals = same_side
        if len(portals) == 1:
            return portals[0]

        wx = self.graph.node_x_l[work_node]
        wy = self.graph.node_y_l[work_node]
        has_inflow = any(float(p.get("daily_inflow") or 0.0) > 0.0 for p in portals)
        weights: List[float] = []
        tot = 0.0
        for p in portals:
            if has_inflow:
                raw_in = float(p.get("daily_inflow") or 0.0)
                base_w = raw_in if raw_in > 0.0 else max(1.0, float(p.get("weight", 0.01)) * 100.0)
            else:
                base_w = max(0.05, float(p.get("weight", 1.0)))
            d = math.hypot(float(p["x"]) - wx, float(p["y"]) - wy)
            w = base_w / (0.65 + d / PORTAL_DECAY_M)
            weights.append(w)
            tot += w

        r = rng.random() * tot
        acc = 0.0
        for p, w in zip(portals, weights):
            acc += w
            if r <= acc:
                return p
        return portals[-1]


def _clamp_t(seconds: float, lo: int = 30, hi: int = 85800) -> int:
    return max(lo, min(hi, int(round(seconds))))


def _hm(hour: float, minute: float = 0.0) -> float:
    return hour * 3600.0 + minute * 60.0


def _resolve_origin_anchor(
    rng: random.Random,
    pools: _AnchorPool,
    origin_bucket: str,
    role: str,
    work_node: int,
) -> Tuple[str, int, Optional[str], Optional[str]]:
    if origin_bucket == "center_israel_train":
        portal = pools.pick_portal_for_origin(rng, "center_israel_train", work_node)
        p_poi = pools.pick_poi(rng, ("train_station",), prefer_base=True)
        if portal is not None:
            return (
                str(portal.get("zone", "train_station")),
                int(portal["node_id"]),
                str(p_poi["id"]) if p_poi else None,
                str(portal["id"]),
            )
        if p_poi is not None:
            return "train_station", int(p_poi["node_id"]), str(p_poi["id"]), None
        nid, pid = pools.pick_node_in_zone(rng, "train_station", prefer_base=True)
        return "train_station", nid, pid, None

    if origin_bucket == "greater_beersheba_commuter":
        portal = pools.pick_portal_for_origin(rng, "greater_beersheba_commuter", work_node)
        if portal is not None:
            return (
                str(portal.get("zone", "district_surround")),
                int(portal["node_id"]),
                None,
                str(portal["id"]),
            )
        p_bus = pools.pick_poi(rng, ("bus_stop",), prefer_base=True)
        if p_bus is not None:
            return str(p_bus.get("zone", "ben_gurion_blvd")), int(p_bus["node_id"]), str(p_bus["id"]), None
        nid, pid = pools.pick_node_in_zone(rng, "district_surround", prefer_base=True)
        return "district_surround", nid, pid, None

    if origin_bucket == "adjacent_neighborhood_b":
        portal = pools.pick_portal_for_origin(rng, "adjacent_neighborhood_b", work_node)
        portal_id = str(portal["id"]) if portal is not None else None
        if rng.random() < NB_BUILDING_SHARE:
            nid, pid = pools.pick_node_in_zone(
                rng, "neighborhood_b", ("housing", "residential"), prefer_base=True, weight_field="est_residents"
            )
            return "neighborhood_b", nid, pid, portal_id
        if portal is not None:
            return "neighborhood_b", int(portal["node_id"]), None, portal_id
        nid, pid = pools.pick_node_in_zone(rng, "neighborhood_b", prefer_base=True, weight_field="est_residents")
        return "neighborhood_b", nid, pid, None

    # district_live_work. Only agents who convert to live-work in Connected Mixed-Use move into infill
    # housing; agents who already live in the district in the baseline keep their baseline home, so
    # identity stays paired across scenarios (pools.keep_baseline_home is set per agent by
    # generate_population).
    if pools.has_infill_housing and not pools.keep_baseline_home:
        picked = pools.pick_infill_housing(rng, role)
        if picked is not None:
            nid, pid = picked
            return str(pools.graph.node_zone[nid]), nid, pid, None
        cats = ("dormitory", "mixed_use_highrise", "mixed_use_infill", "housing") if role == "bgu_student" else ("housing", "mixed_use_highrise", "mixed_use_infill", "residential", "dormitory")
        nid, pid = pools.pick_node_in_zone(rng, "north_innovation_open", cats, only_infill=True, weight_field="est_residents")
        return str(pools.graph.node_zone[nid]), nid, pid, None

    nid, pid = pools.pick_node_in_zone(
        rng, "bgu_campus", ("dormitory", "bgu_student_center", "campus_building"), prefer_base=True, weight_field="est_residents"
    )
    return "bgu_campus", nid, pid, None


# ---------------------------------------------------------------------------
# Empirical visit windows from GPS (v3)
#
# Source for every parameter in this block: Decell/PGL StageB1 (Noam, parametrization-datasets),
# avg weekday Nov 2019-Feb 2020 excl. Sun/Thu, adults 18+; arrivals into POI polygon and stay
# per visit (a stop is >= 15 min in place). Aggregate profiles live in
# data/gps_schedule_profiles.json (source id "decell_pgl_gps" in population_spec.json).
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Opt-in sensitivity overrides (environment variables). Unset = the documented defaults, so normal
# runs are unchanged. Used for mock sensitivity studies only (runs-mock/sensitivity/).
#   IC_MEETING_RATE_SCALE   multiplier on all collaboration meeting rates (default 1.0)
#   IC_SOROKA_SHIFT_SPLIT   morning,afternoon,night shares of Soroka staff (default "46,34,20")
#   IC_NB_BUILDING_SHARE    share of Neighborhood B agents housed in a modeled building rather
#                           than starting at a walk/bike portal (default 0.70)
#   IC_PORTAL_DECAY_M       distance scale of the portal choice decay, m (default 1200)
# ---------------------------------------------------------------------------
def _env_float(name: str, default: float) -> float:
    v = os.environ.get(name)
    return default if v in (None, "") else float(v)


MEETING_RATE_SCALE = _env_float("IC_MEETING_RATE_SCALE", 1.0)
_shift = [float(x) for x in os.environ.get("IC_SOROKA_SHIFT_SPLIT", "46,34,20").split(",")]
SOROKA_SHIFT_CUM = (_shift[0] / sum(_shift), (_shift[0] + _shift[1]) / sum(_shift))
NB_BUILDING_SHARE = _env_float("IC_NB_BUILDING_SHARE", 0.70)
PORTAL_DECAY_M = _env_float("IC_PORTAL_DECAY_M", 1200.0)


GPS_PROFILES_PATH = Path(__file__).resolve().parent.parent / "data" / "gps_schedule_profiles.json"
DAY_LAST_START_S = 85800  # latest schedulable activity start (23:50), as in _sort_and_space_schedule
MIN_STOP_S = 900  # GPS stop definition (>= 15 min); also the schedule's minimum activity spacing
_GPS_PROFILE_CACHE: Optional[Dict[str, dict]] = None


def _gps_profiles() -> Dict[str, dict]:
    """Load the GPS arrival/stay profiles once and precompute cumulative weights."""
    global _GPS_PROFILE_CACHE
    if _GPS_PROFILE_CACHE is None:
        with GPS_PROFILES_PATH.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        bins = raw["stay_bins"]
        out: Dict[str, dict] = {}
        for key, prof in raw["profiles"].items():
            hours = [float(v) for v in prof["arrival_hour_pct"]]
            stay_keys = list(bins.keys())
            out[key] = {
                "hour_pct": hours,
                "stay": [
                    (float(prof["stay_pct"][k]), 60.0 * float(bins[k]["sample_min"]), 60.0 * float(bins[k]["sample_max"]))
                    for k in stay_keys
                ],
                "visit_model": prof.get("visit_model"),
            }
        _GPS_PROFILE_CACHE = out
    return _GPS_PROFILE_CACHE


def _weighted_index(u: float, weights: Sequence[float]) -> int:
    total = sum(weights)
    r = u * total
    acc = 0.0
    for i, w in enumerate(weights):
        acc += w
        if r < acc:
            return i
    return max(i for i, w in enumerate(weights) if w > 0)


def _draw_gps_arrival_s(
    rng: random.Random, key: str, hours: Optional[Tuple[int, int]] = None
) -> int:
    """Arrival time: hour drawn from the profile's arrival_hour_pct (optionally restricted to the
    inclusive hour range `hours` and renormalized), minute uniform within the hour. Two draws."""
    pct = _gps_profiles()[key]["hour_pct"]
    if hours is not None:
        lo, hi = hours
        pct = [p if lo <= h <= hi else 0.0 for h, p in enumerate(pct)]
    h = _weighted_index(rng.random(), pct)
    t = h * 3600.0 + rng.random() * 3600.0
    return max(0, min(DAY_LAST_START_S - MIN_STOP_S, int(t)))


def _draw_gps_stay_s(rng: random.Random, key: str) -> int:
    """Visit duration from the profile's stay bins: <=30 min -> U(15, 30) min (Decell stops are
    >= 15 min), 30 min-4 h -> U(30, 240), 4-10 h -> U(240, 600), >10 h -> U(600, 720). Two draws."""
    stay = _gps_profiles()[key]["stay"]
    i = _weighted_index(rng.random(), [w for w, _, _ in stay])
    _, lo, hi = stay[i]
    return int(lo + rng.random() * (hi - lo))


def _gps_visit_window(rng: random.Random, key: str) -> Tuple[int, int]:
    """(arrival, departure) for one visit; departure = arrival + duration, clipped to the day."""
    t_arr = _draw_gps_arrival_s(rng, key)
    t_dep = min(DAY_LAST_START_S, t_arr + _draw_gps_stay_s(rng, key))
    return t_arr, t_dep


def _work_visit_model(key: str) -> Optional[dict]:
    """Fitted multi-visit parameters for a Work profile (derived block of the profiles JSON)."""
    return _gps_profiles()[key].get("visit_model")


def _sample_work_visits(rng: random.Random, key: str, model: dict) -> List[Tuple[int, int]]:
    """One weekday of POI visits for a Work-group agent: 1..3 visits separated by off-site breaks.

    Why several visits: Decell's Work class needs >= 60% of 09:00-15:00 at the POI (>= 3.6 h),
    yet most Work visits last 30 min-4 h, so Work people must leave the polygon (lunch, errands,
    other sites) and come back. Model (parameters fitted by fit_visit_model.py, stored in
    data/gps_schedule_profiles.json -> profiles[key].visit_model):
      - with probability part_time_share: a single visit drawn as in _gps_visit_window
        (part-time / infrequent people; arrival and stay straight from the GPS profile);
      - otherwise K visits with P(K) = visits_pmf; first arrival hour from the GPS arrival
        profile restricted to first_arrival_hours (renormalized); day span (first arrival to
        last departure) ~ N(span_mean_h, span_sd_h) clipped to [span_min_h, span_max_h];
        K-1 breaks of U(20, 90) min; on-site time split across the K visits at uniform cut
        points (each visit >= 15 min, the Decell stop threshold).
    A fixed number of draws is used whatever the outcome, so every scenario consumes the same
    schedule stream for the same PID.
    """
    u_part = rng.random()
    a_pt, d_pt = _gps_visit_window(rng, key)
    u_k = rng.random()
    t1 = _draw_gps_arrival_s(rng, key, hours=tuple(model["first_arrival_hours"]))
    span = rng.gauss(float(model["span_mean_h"]) * 3600.0, float(model["span_sd_h"]) * 3600.0)
    breaks = [rng.uniform(1200.0, 5400.0), rng.uniform(1200.0, 5400.0)]
    cuts = sorted([rng.random(), rng.random()])

    if u_part < float(model["part_time_share"]):
        return [(a_pt, d_pt)]
    pmf = [float(x) for x in model["visits_pmf"]]
    k = 1 if u_k < pmf[0] else (2 if u_k < pmf[0] + pmf[1] else 3)
    span = max(float(model["span_min_h"]) * 3600.0, min(float(model["span_max_h"]) * 3600.0, span))
    end = min(float(DAY_LAST_START_S), t1 + span)
    span = end - t1
    while k > 1 and span - sum(breaks[: k - 1]) < k * (MIN_STOP_S + 300):
        k -= 1
    on_site = span - sum(breaks[: k - 1])
    if k == 1:
        return [(t1, int(end))]
    free = on_site - k * MIN_STOP_S
    fr = cuts[:1] if k == 2 else cuts
    bounds = [0.0] + list(fr) + [1.0]
    out: List[Tuple[int, int]] = []
    t = float(t1)
    for i in range(k):
        length = MIN_STOP_S + free * (bounds[i + 1] - bounds[i])
        out.append((int(t), int(t + length)))
        t += length + (breaks[i] if i < k - 1 else 0.0)
    return out


def _fits_window(start_t: int, t_arr: int, t_dep: int) -> bool:
    """Within-visit activity kept only if it fits inside the drawn window (15-min margins)."""
    return t_arr + MIN_STOP_S <= start_t <= t_dep - MIN_STOP_S


def _act(
    start_t: int,
    kind: str,
    intent: Optional[str],
    node: int,
    poi: Optional[str],
    dwell_s: int,
    outdoor: bool,
    urgency: str,
) -> ScheduledActivity:
    return ScheduledActivity(
        start_t=int(start_t),
        activity_kind=kind,
        intent=intent,
        target_node=node,
        target_poi_id=poi,
        dwell_s=int(dwell_s),
        is_outdoor_dwell=outdoor,
        urgency=urgency,
    )


def _work_day_activities(
    rng: random.Random,
    wrng: random.Random,
    pools: "_AnchorPool",
    visits: List[Tuple[int, int]],
    work_zone: str,
    work_node: int,
    work_poi: Optional[str],
    alt_node: int,
    alt_poi: Optional[str],
    first_break_meeting: Optional[Tuple[int, Optional[str]]],
    commute_dwell_s: float,
    first_urgency: str,
    *,
    role: str,
    origin_bucket: str,
    walk_speed: float,
    heat_sens: float,
) -> List[ScheduledActivity]:
    """Activities for a multi-visit Work day (visits from _sample_work_visits).

    Entry at the first visit, an off-site break between consecutive visits (a meeting at another
    site if `first_break_meeting` is given, otherwise a venue outside the work zone polygon chosen
    by _AnchorPool.pick_break_venue with the destination-choice utility), a return to work after each break, and an
    on-site lunch when no break covers lunch time. Breaks use intent=None so the agent goes to the
    drawn venue: leaving the POI polygon is the calibrated behaviour (Decell visits)."""
    acts: List[ScheduledActivity] = []
    t_arr = visits[0][0]
    acts.append(_act(t_arr, "commute_in", None, work_node, work_poi, commute_dwell_s, False, first_urgency))
    lunch_break = False
    cur_node = work_node
    for i in range(len(visits) - 1):
        b_start, b_end = visits[i][1], visits[i + 1][0]
        h = b_start / 3600.0
        if i == 0 and first_break_meeting is not None:
            node, poi = first_break_meeting
            acts.append(_act(b_start, "meeting", None, node, poi, b_end - b_start, False, "med"))
        else:
            kind = "lunch" if 11.5 <= h <= 14.5 else ("coffee" if h < 17.0 else "errand")
            u_break = wrng.random()
            venue = pools.pick_break_venue(
                u_break, origin_node=cur_node, zone=work_zone, intent=kind, t_start=b_start,
                dur_s=b_end - b_start, role=role, origin_bucket=origin_bucket,
                walk_speed=walk_speed, heat_sens=heat_sens,
            )
            lunch_break = lunch_break or kind == "lunch"
            if venue is not None:
                acts.append(_act(b_start, kind, None, int(venue["node_id"]), str(venue["id"]), b_end - b_start, True, "low"))
            else:
                # No venue reachable within the break: the agent stays where it is (intent None, so
                # the outcome does not depend on the world through the runtime destination choice).
                acts.append(_act(b_start, kind, None, cur_node, None, b_end - b_start, True, "low"))
        back_node, back_poi = (alt_node, alt_poi) if i % 2 == 0 else (work_node, work_poi)
        acts.append(_act(b_end, "work_study", None, back_node, back_poi, rng.uniform(3600, 7200), False, "med"))
        cur_node = back_node
    # On-site lunch (inside the polygon) when the day spans lunch and no break was a lunch exit.
    t_lunch = _clamp_t(rng.gauss(_hm(12, 45), 30 * 60), int(_hm(11, 45)), int(_hm(14, 15)))
    lunch_dwell = rng.uniform(1500, 2700)
    if not lunch_break:
        for a, d in visits:
            if _fits_window(t_lunch, a, d):
                food = pools.pick_onsite_food(wrng, work_zone)
                if food is not None:
                    acts.append(_act(t_lunch, "lunch", None, int(food["node_id"]), str(food["id"]), lunch_dwell, True, "low"))
                    acts.append(_act(_clamp_t(t_lunch + lunch_dwell), "work_study", None, work_node, work_poi, 3600, False, "med"))
                break
    return acts


def _sort_and_space_schedule(activities: List[ScheduledActivity]) -> List[ScheduledActivity]:
    activities.sort(key=lambda a: a.start_t)
    cleaned: List[ScheduledActivity] = []
    last_t = -9999
    for act in activities:
        if act.start_t < last_t + 900:
            act.start_t = last_t + 900
        if act.start_t <= 85800:
            cleaned.append(act)
            last_t = act.start_t
    return cleaned


def _build_bgu_student(
    pid: int,
    rng: random.Random,
    pools: _AnchorPool,
    origin_bucket: str,
    featured: Optional[dict] = None,
    *,
    trng: random.Random,
    wrng: random.Random,
    hrng: random.Random,
    srng: random.Random,
    krng: random.Random,
) -> AgentSpec:
    # Paired streams (see _agent_streams): rng = schedule, trng = traits,
    # wrng = work/destination anchors (world-dependent), hrng = home anchor,
    # srng = scenario-only activities.
    if pools.has_infill_campus and wrng.random() < 0.30:
        picked_c = pools.pick_infill_campus(wrng)
        work_node, work_poi = picked_c if picked_c is not None else pools.pick_node_in_zone(
            wrng, "bgu_campus", ("campus_building", "bgu_academic", "bgu_student_center"), prefer_base=True, weight_field="est_jobs_visitors"
        )
    else:
        work_node, work_poi = pools.pick_node_in_zone(
            wrng, "bgu_campus", ("campus_building", "bgu_academic", "bgu_student_center"), prefer_base=True, weight_field="est_jobs_visitors"
        )
    if pools.has_infill_campus and wrng.random() < 0.34:
        picked_c2 = pools.pick_infill_campus(wrng)
        work_node2, work_poi2 = picked_c2 if picked_c2 is not None else pools.pick_node_in_zone(
            wrng, "bgu_campus", ("campus_building", "bgu_academic", "bgu_student_center"), prefer_base=True, weight_field="est_jobs_visitors"
        )
    else:
        work_node2, work_poi2 = pools.pick_node_in_zone(
            wrng, "bgu_campus", ("campus_building", "bgu_academic", "bgu_student_center"), prefer_base=True, weight_field="est_jobs_visitors"
        )
    home_zone, home_node, home_poi, portal_id = _resolve_origin_anchor(
        hrng, pools, origin_bucket, "bgu_student", work_node
    )

    walk_speed = trng.uniform(1.28, 1.54)
    heat_sens = trng.uniform(0.35, 0.78)
    price_sens = trng.uniform(0.65, 0.95)
    social = trng.uniform(0.45, 0.92)
    is_lw = origin_bucket == "district_live_work"
    is_ext = origin_bucket in ("center_israel_train", "greater_beersheba_commuter")

    acts: List[ScheduledActivity] = []

    # Campus day: 1..3 visits fitted to the GPS BGU|Work profile (see _sample_work_visits).
    visits = _sample_work_visits(rng, "BGU|Work", _work_visit_model("BGU|Work"))
    t_arr, t_dep = visits[0][0], visits[-1][1]
    # Old afternoon Gav-Yam meeting rate (0.35 x 0.32) now applies to the first break, if any.
    # Meeting rates: assumed, no source (schema 4.0); the bridge camera (edge 1442) suggests they are
    # high, see validate_cameras.py; to confirm with Ariel.
    meeting = None
    if rng.random() < 0.112 * MEETING_RATE_SCALE:
        if pools.has_infill_offices and wrng.random() < 0.45:
            picked_off = pools.pick_infill_office(wrng)
            meeting = picked_off if picked_off is not None else pools.pick_node_in_zone(wrng, "gavyam_tech", ("tech_office", "gavyam_tech"))
        else:
            meeting = pools.pick_node_in_zone(wrng, "gavyam_tech", ("tech_office", "gavyam_tech"))
    acts.extend(
        _work_day_activities(rng, wrng, pools, visits, "bgu_campus", work_node, work_poi, work_node2, work_poi2,
                             meeting, rng.uniform(4500, 8400), "high" if t_arr < _hm(9, 0) else "med",
                             role="bgu_student", origin_bucket=origin_bucket, walk_speed=walk_speed, heat_sens=heat_sens)
    )

    if is_lw:
        acts.append(_act(t_dep, "commute_out", None, home_node, home_poi, 1800, False, "low"))
        t_eve = _clamp_t(rng.gauss(_hm(19, 25), 42 * 60), int(_hm(18, 20)), int(_hm(21, 15)))
        eve_intent = "dinner" if rng.random() < 0.58 else "evening_leisure"
        eve_dwell = rng.uniform(2700, 4800)
        if t_eve >= t_dep + MIN_STOP_S:
            acts.append(_act(t_eve, "post_work_choice", eve_intent, home_node, home_poi, eve_dwell, True, "low"))
        # Scenario effect, not an identity break: late leisure near home exists only where the world
        # has S3 infill housing / mixed use. All its draws come from the scenario stream (srng), so
        # this branch never shifts any other draw of the agent.
        u_late = srng.random()
        t_late = _clamp_t(srng.uniform(_hm(20, 45), _hm(22, 15)))
        late_dwell = srng.uniform(1800, 3000)
        t_late_home = _clamp_t(srng.uniform(_hm(22, 0), _hm(23, 30)))
        if pools.has_infill_housing and u_late < 0.48 and t_late >= t_dep + MIN_STOP_S:
            acts.append(_act(t_late, "evening_leisure", "evening_leisure", home_node, None, late_dwell, True, "low"))
            acts.append(_act(t_late_home, "commute_out", None, home_node, home_poi, 900, False, "low"))
    else:
        acts.append(
            _act(t_dep, "post_work_choice", "dinner" if rng.random() < 0.5 else "evening_leisure", home_node, home_poi, 900,
                 (is_ext and origin_bucket == "center_israel_train"),
                 "high" if origin_bucket == "center_israel_train" else ("med" if is_ext else "low"))
        )

    return AgentSpec(
        pid=pid,
        role="bgu_student",
        role_idx=ROLE_TO_IDX["bgu_student"],
        origin_bucket=origin_bucket,
        origin_idx=ORIGIN_TO_IDX[origin_bucket],
        portal_id=portal_id,
        home_zone=home_zone,
        work_zone="bgu_campus",
        home_node=home_node,
        work_node=work_node,
        walk_speed_mps=walk_speed,
        heat_sensitivity=heat_sens,
        price_sensitivity=price_sens,
        social_propensity=social,
        is_live_work=is_lw,
        has_child=False,
        shift=None,
        initial_node=home_node,
        initial_state=STATE_INDOOR,
        schedule=_sort_and_space_schedule(acts),
        featured_name=featured["name"] if featured else None,
        story_tag=featured["story_tag"] if featured else None,
        blurb=featured["blurb"] if featured else None,
    )


def _build_bgu_faculty(
    pid: int,
    rng: random.Random,
    pools: _AnchorPool,
    origin_bucket: str,
    featured: Optional[dict] = None,
    *,
    trng: random.Random,
    wrng: random.Random,
    hrng: random.Random,
    srng: random.Random,
    krng: random.Random,
) -> AgentSpec:
    # Paired streams (see _agent_streams): rng = schedule, trng = traits,
    # wrng = work/destination anchors (world-dependent), hrng = home anchor,
    # srng = scenario-only activities.
    if pools.has_infill_campus and wrng.random() < 0.34:
        picked_c = pools.pick_infill_campus(wrng)
        work_node, work_poi = picked_c if picked_c is not None else pools.pick_node_in_zone(
            wrng, "bgu_campus", ("campus_building", "bgu_academic"), prefer_base=True, weight_field="est_jobs_visitors"
        )
    else:
        work_node, work_poi = pools.pick_node_in_zone(
            wrng, "bgu_campus", ("campus_building", "bgu_academic"), prefer_base=True, weight_field="est_jobs_visitors"
        )
    home_zone, home_node, home_poi, portal_id = _resolve_origin_anchor(
        hrng, pools, origin_bucket, "bgu_faculty", work_node
    )

    walk_speed = trng.uniform(1.18, 1.42)
    heat_sens = trng.uniform(0.50, 0.85)
    price_sens = trng.uniform(0.20, 0.50)
    social = trng.uniform(0.45, 0.82)
    is_lw = origin_bucket == "district_live_work"
    is_ext = origin_bucket in ("center_israel_train", "greater_beersheba_commuter")
    u_child = trng.random()
    has_child = bool(featured["has_child"]) if featured else (is_lw and u_child < 0.25)

    acts: List[ScheduledActivity] = []
    # Campus day: 1..3 visits fitted to the GPS BGU|Work profile (see _sample_work_visits).
    visits = _sample_work_visits(rng, "BGU|Work", _work_visit_model("BGU|Work"))
    t_arr, t_dep = visits[0][0], visits[-1][1]
    if has_child and pools.has_kindergarten:
        kg = pools.pick_kindergarten_in_district(krng)
        # Drop-off only before morning arrivals (kindergartens open ~07:00-08:30).
        if kg is not None and t_arr <= _hm(10, 0):
            t_kg = _clamp_t(max(_hm(6, 45), t_arr - 1200))
            acts.append(_act(t_kg, "kindergarten", "kindergarten", int(kg["node_id"]), str(kg["id"]), 600, True, "high"))

    # Collaboration meetings (old rates: 40 % Soroka, 34 % Gav-Yam) take the first break, if any.
    # Meeting rates: assumed, no source (schema 4.0); the bridge camera (edge 1442) suggests they are
    # high, see validate_cameras.py; to confirm with Ariel.
    collab_roll = 0.10 if (featured and featured["pid"] == 3) else rng.random()
    meeting = None
    if collab_roll < 0.40 * MEETING_RATE_SCALE:
        meeting = pools.pick_node_in_zone(
            wrng, "soroka_hospital", ("hospital_entrance", "soroka_hospital"), prefer_base=True
        )
    elif collab_roll < 0.74 * MEETING_RATE_SCALE:
        if pools.has_infill_offices and wrng.random() < 0.45:
            picked_off = pools.pick_infill_office(wrng)
            meeting = picked_off if picked_off is not None else pools.pick_node_in_zone(wrng, "gavyam_tech", ("tech_office", "gavyam_tech"), prefer_base=True)
        else:
            meeting = pools.pick_node_in_zone(
                wrng, "gavyam_tech", ("tech_office", "gavyam_tech"), prefer_base=True
            )
    acts.extend(
        _work_day_activities(rng, wrng, pools, visits, "bgu_campus", work_node, work_poi, work_node, work_poi,
                             meeting, rng.uniform(5400, 8400), "med",
                             role="bgu_faculty", origin_bucket=origin_bucket, walk_speed=walk_speed, heat_sens=heat_sens)
    )

    if is_lw:
        acts.append(_act(t_dep, "commute_out", None, home_node, home_poi, 2400, False, "low"))
        t_eve = _clamp_t(rng.gauss(_hm(19, 35), 40 * 60), int(_hm(18, 30)), int(_hm(21, 15)))
        eve_dwell = rng.uniform(2400, 4200)
        if t_eve >= t_dep + MIN_STOP_S:
            acts.append(_act(t_eve, "post_work_choice", "dinner", home_node, home_poi, eve_dwell, True, "low"))
    else:
        acts.append(
            _act(t_dep, "post_work_choice", "dinner", home_node, home_poi, 900, (origin_bucket == "center_israel_train"),
                 "high" if origin_bucket == "center_israel_train" else ("med" if is_ext else "low"))
        )

    return AgentSpec(
        pid=pid,
        role="bgu_faculty",
        role_idx=ROLE_TO_IDX["bgu_faculty"],
        origin_bucket=origin_bucket,
        origin_idx=ORIGIN_TO_IDX[origin_bucket],
        portal_id=portal_id,
        home_zone=home_zone,
        work_zone="bgu_campus",
        home_node=home_node,
        work_node=work_node,
        walk_speed_mps=walk_speed,
        heat_sensitivity=heat_sens,
        price_sensitivity=price_sens,
        social_propensity=social,
        is_live_work=is_lw,
        has_child=has_child,
        shift=None,
        initial_node=home_node,
        initial_state=STATE_INDOOR,
        schedule=_sort_and_space_schedule(acts),
        featured_name=featured["name"] if featured else None,
        story_tag=featured["story_tag"] if featured else None,
        blurb=featured["blurb"] if featured else None,
    )


def _build_gavyam_worker(
    pid: int,
    rng: random.Random,
    pools: _AnchorPool,
    origin_bucket: str,
    featured: Optional[dict] = None,
    *,
    trng: random.Random,
    wrng: random.Random,
    hrng: random.Random,
    srng: random.Random,
    krng: random.Random,
) -> AgentSpec:
    # Paired streams (see _agent_streams): rng = schedule, trng = traits,
    # wrng = work/destination anchors (world-dependent), hrng = home anchor,
    # srng = scenario-only activities.
    if pools.has_infill_offices and wrng.random() < 0.55:
        picked_off = pools.pick_infill_office(wrng)
        if picked_off is not None:
            work_node, work_poi = picked_off
        else:
            work_node, work_poi = pools.pick_node_in_zone(
                wrng, "gavyam_tech", ("tech_office", "gavyam_tech"), prefer_base=True, weight_field="est_jobs_visitors"
            )
    else:
        work_node, work_poi = pools.pick_node_in_zone(
            wrng, "gavyam_tech", ("tech_office", "gavyam_tech"), prefer_base=True, weight_field="est_jobs_visitors"
        )
    home_zone, home_node, home_poi, portal_id = _resolve_origin_anchor(
        hrng, pools, origin_bucket, "gavyam_worker", work_node
    )

    walk_speed = trng.uniform(1.26, 1.50)
    heat_sens = trng.uniform(0.42, 0.80)
    price_sens = trng.uniform(0.18, 0.48)
    social = trng.uniform(0.38, 0.82)
    is_lw = origin_bucket == "district_live_work"
    is_ext = origin_bucket in ("center_israel_train", "greater_beersheba_commuter")
    u_child = trng.random()
    has_child = (
        bool(featured["has_child"])
        if featured is not None
        else (u_child < (0.40 if is_lw else 0.14))
    )

    acts: List[ScheduledActivity] = []
    # Tech-park day: 1..3 visits fitted to the GPS Gev Yam|Work profile (see _sample_work_visits).
    visits = _sample_work_visits(rng, "Gev Yam|Work", _work_visit_model("Gev Yam|Work"))
    t_arr, t_dep = visits[0][0], visits[-1][1]
    kg_parent = has_child and pools.has_kindergarten and (is_lw or origin_bucket == "adjacent_neighborhood_b")
    if kg_parent:
        t_kg_drop = _clamp_t(max(_hm(6, 45), t_arr - rng.uniform(900, 1500)))
        kg = pools.pick_kindergarten_in_district(krng)
        # Drop-off only before morning arrivals (kindergartens open ~07:00-08:30).
        if kg is not None and t_arr <= _hm(10, 0):
            acts.append(_act(t_kg_drop, "kindergarten", "kindergarten", int(kg["node_id"]), str(kg["id"]), 600, True, "high"))

    # Old BGU meeting rate (0.38 x 0.45) now applies to the first break, if any.
    # Meeting rates: assumed, no source (schema 4.0); the bridge camera (edge 1442) suggests they are
    # high, see validate_cameras.py; to confirm with Ariel.
    meeting = None
    if rng.random() < 0.171 * MEETING_RATE_SCALE:
        if pools.has_infill_campus and wrng.random() < 0.35:
            picked_c = pools.pick_infill_campus(wrng)
            meeting = picked_c if picked_c is not None else pools.pick_node_in_zone(
                wrng, "bgu_campus", ("campus_building", "bgu_academic"), prefer_base=True
            )
        else:
            meeting = pools.pick_node_in_zone(
                wrng, "bgu_campus", ("campus_building", "bgu_academic"), prefer_base=True
            )
    acts.extend(
        _work_day_activities(rng, wrng, pools, visits, "gavyam_tech", work_node, work_poi, work_node, work_poi,
                             meeting, rng.uniform(7200, 11400), "high" if t_arr < _hm(9, 15) else "med",
                             role="gavyam_worker", origin_bucket=origin_bucket, walk_speed=walk_speed, heat_sens=heat_sens)
    )

    # Kindergarten pick-up on the way out when the parent leaves work between 15:00 and 18:00;
    # otherwise another carer is assumed. The trip home then starts 30 min later.
    t_home = t_dep
    if kg_parent and pools.has_kindergarten and _hm(15, 0) <= t_dep <= _hm(18, 0):
        kg = pools.pick_kindergarten_in_district(krng)
        if kg is not None:
            acts.append(_act(t_dep, "kindergarten", "kindergarten", int(kg["node_id"]), str(kg["id"]), 900, True, "high"))
            t_home = _clamp_t(t_dep + 1800)

    if is_lw:
        acts.append(_act(t_home, "commute_out", None, home_node, home_poi, 2400, False, "low"))
        t_eve = _clamp_t(rng.gauss(_hm(19, 30), 42 * 60), int(_hm(18, 25)), int(_hm(21, 15)))
        eve_intent = "dinner" if rng.random() < 0.65 else "evening_leisure"
        eve_dwell = rng.uniform(2700, 4800)
        if t_eve >= t_home + MIN_STOP_S:
            acts.append(_act(t_eve, "post_work_choice", eve_intent, home_node, home_poi, eve_dwell, True, "low"))
    else:
        acts.append(
            _act(t_home, "post_work_choice", "dinner", home_node, home_poi, 900, (origin_bucket == "center_israel_train"),
                 "high" if origin_bucket == "center_israel_train" else ("med" if is_ext else "low"))
        )

    return AgentSpec(
        pid=pid,
        role="gavyam_worker",
        role_idx=ROLE_TO_IDX["gavyam_worker"],
        origin_bucket=origin_bucket,
        origin_idx=ORIGIN_TO_IDX[origin_bucket],
        portal_id=portal_id,
        home_zone=home_zone,
        work_zone="gavyam_tech",
        home_node=home_node,
        work_node=work_node,
        walk_speed_mps=walk_speed,
        heat_sensitivity=heat_sens,
        price_sensitivity=price_sens,
        social_propensity=social,
        is_live_work=is_lw,
        has_child=has_child,
        shift=None,
        initial_node=home_node,
        initial_state=STATE_INDOOR,
        schedule=_sort_and_space_schedule(acts),
        featured_name=featured["name"] if featured else None,
        story_tag=featured["story_tag"] if featured else None,
        blurb=featured["blurb"] if featured else None,
    )


def _build_soroka_staff(
    pid: int,
    rng: random.Random,
    pools: _AnchorPool,
    origin_bucket: str,
    featured: Optional[dict] = None,
    *,
    trng: random.Random,
    wrng: random.Random,
    hrng: random.Random,
    srng: random.Random,
    krng: random.Random,
) -> AgentSpec:
    # Paired streams (see _agent_streams): rng = schedule, trng = traits,
    # wrng = work/destination anchors (world-dependent), hrng = home anchor,
    # srng = scenario-only activities.
    work_node, work_poi = pools.pick_node_in_zone(
        wrng, "soroka_hospital", ("hospital_entrance", "soroka_hospital"), prefer_base=True, weight_field="est_jobs_visitors"
    )
    home_zone, home_node, home_poi, portal_id = _resolve_origin_anchor(
        hrng, pools, origin_bucket, "soroka_staff", work_node
    )

    walk_speed = trng.uniform(1.22, 1.45)
    heat_sens = trng.uniform(0.45, 0.80)
    price_sens = trng.uniform(0.40, 0.72)
    social = trng.uniform(0.40, 0.82)
    is_lw = origin_bucket == "district_live_work"
    is_ext = origin_bucket in ("center_israel_train", "greater_beersheba_commuter")

    # Shift split 46/34/20 (morning/afternoon/night): assumed, no source. The Decell/PGL GPS
    # "Work" purpose (>=60% of 09:00-15:00 on weekdays) cannot observe evening/night shifts,
    # so the GPS study can neither confirm nor reject this split.
    shift_r = trng.random()
    if featured and featured.get("shift"):
        shift = str(featured["shift"])
    else:
        shift = "morning" if shift_r < SOROKA_SHIFT_CUM[0] else ("afternoon" if shift_r < SOROKA_SHIFT_CUM[1] else "night")

    acts: List[ScheduledActivity] = []
    initial_node = home_node

    if shift == "morning":
        # Morning-shift arrival hour from the GPS Soroka Hospital|Work profile restricted to 05-11 h
        # and renormalized (puts in the observed 07 h peak and 08-09 h arrivals). Shift length kept
        # institutional: departure = arrival + N(8 h 25 min, 18 min), the old 07:00 -> 15:25 means.
        # GPS stays are not used for staff: the GPS Work definition cannot observe evening/night
        # shifts and splits a shift into visits on short exits.
        t_arr = _draw_gps_arrival_s(rng, "Soroka Hospital|Work", hours=(5, 11))
        acts.append(_act(t_arr, "commute_in", None, work_node, work_poi, 10800, False, "high"))
        t_brk = _clamp_t(t_arr + rng.gauss(_hm(5, 15), 32 * 60), int(t_arr + _hm(3, 0)), int(t_arr + _hm(7, 0)))
        acts.append(_act(t_brk, "lunch", "lunch", work_node, None, rng.uniform(1500, 2700), True, "med"))
        acts.append(_act(_clamp_t(t_brk + rng.uniform(2100, 3300)), "work_study", None, work_node, work_poi, 3600, False, "high"))
        t_dep = _clamp_t(t_arr + rng.gauss(_hm(8, 25), 18 * 60), int(t_arr + _hm(7, 45)), int(t_arr + _hm(9, 15)))
        if is_lw:
            acts.append(_act(t_dep, "commute_out", None, home_node, home_poi, 5400, False, "low"))
            t_eve = _clamp_t(rng.gauss(_hm(19, 30), 40 * 60), int(_hm(18, 20)), int(_hm(21, 15)))
            eve_dwell = rng.uniform(2100, 3600)
            if t_eve >= t_dep + MIN_STOP_S:
                acts.append(_act(t_eve, "post_work_choice", "dinner", home_node, home_poi, eve_dwell, True, "low"))
        else:
            acts.append(_act(t_dep, "post_work_choice", "coffee", home_node, home_poi, 900,
                             (origin_bucket == "center_israel_train"), "med" if is_ext else "low"))

    elif shift == "afternoon":
        acts.append(
            ScheduledActivity(
                start_t=_clamp_t(rng.gauss(_hm(14, 55), 16 * 60), int(_hm(14, 20)), int(_hm(15, 35))),
                activity_kind="commute_in",
                intent=None,
                target_node=work_node,
                target_poi_id=work_poi,
                dwell_s=10800,
                is_outdoor_dwell=False,
                urgency="high",
            )
        )
        t_brk = _clamp_t(rng.gauss(_hm(19, 15), 32 * 60), int(_hm(18, 10)), int(_hm(20, 35)))
        intent_b = "dinner" if rng.random() < 0.55 else "coffee"
        acts.append(
            ScheduledActivity(
                start_t=t_brk,
                activity_kind=intent_b,
                intent=intent_b,
                target_node=work_node,
                target_poi_id=None,
                dwell_s=int(rng.uniform(1500, 2400)),
                is_outdoor_dwell=True,
                urgency="med",
            )
        )
        acts.append(
            ScheduledActivity(
                start_t=_clamp_t(t_brk + rng.uniform(2100, 3000), int(_hm(19, 0)), int(_hm(21, 25))),
                activity_kind="work_study",
                intent=None,
                target_node=work_node,
                target_poi_id=work_poi,
                dwell_s=5400,
                is_outdoor_dwell=False,
                urgency="high",
            )
        )
        acts.append(
            ScheduledActivity(
                start_t=_clamp_t(rng.gauss(_hm(23, 12), 14 * 60), int(_hm(22, 45)), int(_hm(23, 45))),
                activity_kind="commute_out",
                intent=None,
                target_node=home_node,
                target_poi_id=home_poi,
                dwell_s=600,
                is_outdoor_dwell=(origin_bucket == "center_israel_train"),
                urgency="med",
            )
        )

    else:
        initial_node = work_node
        if rng.random() < 0.72:
            t_night_brk = _clamp_t(rng.uniform(_hm(1, 0), _hm(4, 30)))
            acts.append(
                ScheduledActivity(
                    start_t=t_night_brk,
                    activity_kind="rest",
                    intent="rest",
                    target_node=work_node,
                    target_poi_id=None,
                    dwell_s=int(rng.uniform(900, 1800)),
                    is_outdoor_dwell=True,
                    urgency="low",
                )
            )
            acts.append(
                ScheduledActivity(
                    start_t=_clamp_t(t_night_brk + rng.uniform(1500, 2400)),
                    activity_kind="work_study",
                    intent=None,
                    target_node=work_node,
                    target_poi_id=work_poi,
                    dwell_s=5400,
                    is_outdoor_dwell=False,
                    urgency="med",
                )
            )
        acts.append(
            ScheduledActivity(
                start_t=_clamp_t(rng.gauss(_hm(7, 15), 14 * 60), int(_hm(6, 45)), int(_hm(7, 50))),
                activity_kind="commute_out",
                intent=None,
                target_node=home_node,
                target_poi_id=home_poi,
                dwell_s=1800,
                is_outdoor_dwell=False,
                urgency="low",
            )
        )
        acts.append(
            ScheduledActivity(
                start_t=_clamp_t(rng.gauss(_hm(22, 55), 16 * 60), int(_hm(22, 20)), int(_hm(23, 35))),
                activity_kind="commute_in",
                intent=None,
                target_node=work_node,
                target_poi_id=work_poi,
                dwell_s=3600,
                is_outdoor_dwell=False,
                urgency="high",
            )
        )

    return AgentSpec(
        pid=pid,
        role="soroka_staff",
        role_idx=ROLE_TO_IDX["soroka_staff"],
        origin_bucket=origin_bucket,
        origin_idx=ORIGIN_TO_IDX[origin_bucket],
        portal_id=portal_id,
        home_zone=home_zone,
        work_zone="soroka_hospital",
        home_node=home_node,
        work_node=work_node,
        walk_speed_mps=walk_speed,
        heat_sensitivity=heat_sens,
        price_sensitivity=price_sens,
        social_propensity=social,
        is_live_work=is_lw,
        has_child=False,
        shift=shift,
        initial_node=initial_node,
        initial_state=STATE_INDOOR,
        schedule=_sort_and_space_schedule(acts),
        featured_name=featured["name"] if featured else None,
        story_tag=featured["story_tag"] if featured else None,
        blurb=featured["blurb"] if featured else None,
    )


def _build_soroka_visitor(
    pid: int,
    rng: random.Random,
    pools: _AnchorPool,
    origin_bucket: str,
    featured: Optional[dict] = None,
    *,
    trng: random.Random,
    wrng: random.Random,
    hrng: random.Random,
    srng: random.Random,
    krng: random.Random,
) -> AgentSpec:
    # Paired streams (see _agent_streams): rng = schedule, trng = traits,
    # wrng = work/destination anchors (world-dependent), hrng = home anchor,
    # srng = scenario-only activities.
    hosp_node, hosp_poi = pools.pick_node_in_zone(
        wrng, "soroka_hospital", ("hospital_entrance", "soroka_hospital"), prefer_base=True, weight_field="est_jobs_visitors"
    )
    home_zone, home_node, home_poi, portal_id = _resolve_origin_anchor(
        hrng, pools, origin_bucket, "soroka_visitor", hosp_node
    )

    walk_speed = trng.uniform(0.88, 1.15)
    heat_sens = 0.92 if (featured and featured["pid"] == 5) else trng.uniform(0.70, 0.96)
    price_sens = trng.uniform(0.45, 0.80)
    social = trng.uniform(0.28, 0.65)

    acts: List[ScheduledActivity] = []
    is_featured_5 = bool(featured and featured["pid"] == 5)
    if is_featured_5:
        # Curated story arc (pid 5): fixed 10:15 arrival and 12:30 promenade break.
        t_arr = int(_hm(10, 15))
        t_dep = _clamp_t(t_arr + rng.uniform(12600, 15600))
    else:
        # Hospital visit window from the GPS Soroka Hospital|Other profile (see _gps_visit_window);
        # adds the observed short (<=30 min) visits and the arrivals after 19:00.
        t_arr, t_dep = _gps_visit_window(rng, "Soroka Hospital|Other")
    acts.append(_act(t_arr, "commute_in", None, hosp_node, hosp_poi, rng.uniform(2700, 5400), False, "med"))

    inside: List[ScheduledActivity] = []
    if is_featured_5 or rng.random() < 0.78:
        t_brk = int(_hm(12, 30)) if is_featured_5 else _clamp_t(t_arr + rng.uniform(3300, 6000))
        hr = t_brk / 3600.0
        intent_v = "lunch" if 11.5 <= hr <= 14.5 else ("rest" if rng.random() < 0.55 else "coffee")
        inside.append(_act(t_brk, intent_v, intent_v, hosp_node, None, rng.uniform(1500, 3000), True, "low"))
        if rng.random() < 0.55:
            inside.append(_act(_clamp_t(t_brk + rng.uniform(2100, 3600)), "work_study", None, hosp_node, hosp_poi,
                               rng.uniform(2400, 4800), False, "low"))
    acts.extend(a for a in inside if _fits_window(a.start_t, t_arr, t_dep))

    acts.append(_act(t_dep, "commute_out", None, home_node, home_poi, 600, (origin_bucket == "center_israel_train"), "low"))

    return AgentSpec(
        pid=pid,
        role="soroka_visitor",
        role_idx=ROLE_TO_IDX["soroka_visitor"],
        origin_bucket=origin_bucket,
        origin_idx=ORIGIN_TO_IDX[origin_bucket],
        portal_id=portal_id,
        home_zone=home_zone,
        work_zone="soroka_hospital",
        home_node=home_node,
        work_node=hosp_node,
        walk_speed_mps=walk_speed,
        heat_sensitivity=heat_sens,
        price_sensitivity=price_sens,
        social_propensity=social,
        is_live_work=False,
        has_child=False,
        shift=None,
        initial_node=home_node,
        initial_state=STATE_INDOOR,
        schedule=_sort_and_space_schedule(acts),
        featured_name=featured["name"] if featured else None,
        story_tag=featured["story_tag"] if featured else None,
        blurb=featured["blurb"] if featured else None,
    )


def _build_district_resident(
    pid: int,
    rng: random.Random,
    pools: _AnchorPool,
    origin_bucket: str,
    featured: Optional[dict] = None,
    *,
    trng: random.Random,
    wrng: random.Random,
    hrng: random.Random,
    srng: random.Random,
    krng: random.Random,
) -> AgentSpec:
    # Paired streams (see _agent_streams): rng = schedule, trng = traits,
    # wrng = work/destination anchors (world-dependent), hrng = home anchor,
    # srng = scenario-only activities.
    is_lw = origin_bucket == "district_live_work"
    is_ext = origin_bucket in ("greater_beersheba_commuter", "center_israel_train")

    r_type = trng.random()
    has_district_job = r_type < 0.62
    if r_type < 0.34:
        work_zone = "gavyam_tech"
        if pools.has_infill_offices and wrng.random() < 0.55:
            picked_off = pools.pick_infill_office(wrng)
            work_node, work_poi = picked_off if picked_off is not None else pools.pick_node_in_zone(wrng, "gavyam_tech", ("tech_office", "gavyam_tech"))
        else:
            work_node, work_poi = pools.pick_node_in_zone(wrng, "gavyam_tech", ("tech_office", "gavyam_tech"))
    elif r_type < 0.62:
        work_zone = "bgu_campus"
        if pools.has_infill_campus and wrng.random() < 0.30:
            picked_c = pools.pick_infill_campus(wrng)
            work_node, work_poi = picked_c if picked_c is not None else pools.pick_node_in_zone(
                wrng, "bgu_campus", ("campus_building", "bgu_academic")
            )
        else:
            work_node, work_poi = pools.pick_node_in_zone(wrng, "bgu_campus", ("campus_building", "bgu_academic"))
    else:
        if is_lw and pools.has_infill_housing:
            picked_am = pools.pick_infill_amenity(wrng)
            if picked_am is not None:
                work_node, work_poi = picked_am
                work_zone = str(pools.graph.node_zone[work_node])
            else:
                work_zone = "north_innovation_open"
                work_node, work_poi = pools.pick_node_in_zone(
                    wrng, work_zone, ("supermarket", "shop", "cafe", "shaded_plaza"), prefer_base=False
                )
        else:
            work_zone = "north_innovation_open" if is_lw else "neighborhood_b"
            work_node, work_poi = pools.pick_node_in_zone(
                wrng, work_zone, ("supermarket", "shop", "cafe", "shaded_plaza"), prefer_base=not is_lw
            )

    home_zone, home_node, home_poi, portal_id = _resolve_origin_anchor(
        hrng, pools, origin_bucket, "district_resident", work_node
    )

    walk_speed = trng.uniform(1.05, 1.38)
    heat_sens = trng.uniform(0.50, 0.88)
    price_sens = trng.uniform(0.35, 0.72)
    social = trng.uniform(0.55, 0.95)
    u_child1 = trng.random()
    u_child2 = trng.random()
    has_child = (
        bool(featured["has_child"])
        if featured is not None
        else ((is_lw and u_child1 < 0.45) or (not is_ext and u_child2 < 0.25))
    )

    acts: List[ScheduledActivity] = []
    if is_ext:
        t_in = _clamp_t(rng.uniform(_hm(8, 30), _hm(13, 30)))
        acts.append(
            ScheduledActivity(
                start_t=t_in,
                activity_kind="errand" if rng.random() < 0.55 else "commute_in",
                intent="errand" if rng.random() < 0.55 else None,
                target_node=work_node,
                target_poi_id=work_poi,
                dwell_s=int(rng.uniform(2700, 6000)),
                is_outdoor_dwell=True,
                urgency="med",
            )
        )
        if rng.random() < 0.55:
            acts.append(
                ScheduledActivity(
                    start_t=_clamp_t(t_in + rng.uniform(3600, 6600), int(_hm(10, 30)), int(_hm(16, 30))),
                    activity_kind="coffee",
                    intent="coffee",
                    target_node=work_node,
                    target_poi_id=None,
                    dwell_s=int(rng.uniform(1200, 2400)),
                    is_outdoor_dwell=True,
                    urgency="low",
                )
            )
        acts.append(
            ScheduledActivity(
                start_t=_clamp_t(t_in + rng.uniform(7200, 14400), int(_hm(12, 30)), int(_hm(18, 15))),
                activity_kind="commute_out",
                intent=None,
                target_node=home_node,
                target_poi_id=home_poi,
                dwell_s=600,
                is_outdoor_dwell=False,
                urgency="med",
            )
        )
    else:
        if has_child and pools.has_kindergarten:
            kg = pools.pick_kindergarten_in_district(krng)
            t_kg_am = _clamp_t(rng.gauss(_hm(8, 0), 16 * 60), int(_hm(7, 25)), int(_hm(8, 45)))
            if kg is not None:
                acts.append(
                    ScheduledActivity(
                        start_t=t_kg_am,
                        activity_kind="kindergarten",
                        intent="kindergarten",
                        target_node=int(kg["node_id"]),
                        target_poi_id=str(kg["id"]),
                        dwell_s=600,
                        is_outdoor_dwell=True,
                        urgency="high",
                    )
                )

        # Day structure follows the resident type drawn from trng (job at Gav-Yam/BGU vs local
        # errands), not the zone of the anchor picked in this world: an S3 infill amenity can sit
        # in a Gav-Yam or BGU zone, which must not turn an errand day into a work day.
        if has_district_job:
            acts.append(
                ScheduledActivity(
                    start_t=_clamp_t(rng.gauss(_hm(8, 35), 25 * 60), int(_hm(7, 45)), int(_hm(9, 45))),
                    activity_kind="commute_in",
                    intent=None,
                    target_node=work_node,
                    target_poi_id=work_poi,
                    dwell_s=10800,
                    is_outdoor_dwell=False,
                    urgency="high",
                )
            )
            t_l = _clamp_t(rng.uniform(_hm(12, 10), _hm(13, 45)))
            acts.append(
                ScheduledActivity(
                    start_t=t_l,
                    activity_kind="lunch",
                    intent="lunch",
                    target_node=work_node,
                    target_poi_id=None,
                    dwell_s=int(rng.uniform(1800, 3000)),
                    is_outdoor_dwell=True,
                    urgency="low",
                )
            )
            acts.append(
                ScheduledActivity(
                    start_t=_clamp_t(t_l + rng.uniform(2700, 3900)),
                    activity_kind="work_study",
                    intent=None,
                    target_node=work_node,
                    target_poi_id=work_poi,
                    dwell_s=7200,
                    is_outdoor_dwell=False,
                    urgency="med",
                )
            )
        else:
            t_morn = _clamp_t(rng.uniform(_hm(9, 0), _hm(11, 20)))
            acts.append(
                ScheduledActivity(
                    start_t=t_morn,
                    activity_kind="errand",
                    intent="errand",
                    target_node=home_node,
                    target_poi_id=None,
                    dwell_s=int(rng.uniform(1200, 2400)),
                    is_outdoor_dwell=True,
                    urgency="low",
                )
            )
            acts.append(
                ScheduledActivity(
                    start_t=_clamp_t(t_morn + rng.uniform(2400, 4200)),
                    activity_kind="commute_out",
                    intent=None,
                    target_node=home_node,
                    target_poi_id=home_poi,
                    dwell_s=3600,
                    is_outdoor_dwell=False,
                    urgency="low",
                )
            )

        if has_child and pools.has_kindergarten:
            kg = pools.pick_kindergarten_in_district(krng)
            t_kg_pm = _clamp_t(rng.uniform(_hm(16, 5), _hm(16, 55)))
            if kg is not None:
                acts.append(
                    ScheduledActivity(
                        start_t=t_kg_pm,
                        activity_kind="kindergarten",
                        intent="kindergarten",
                        target_node=int(kg["node_id"]),
                        target_poi_id=str(kg["id"]),
                        dwell_s=720,
                        is_outdoor_dwell=True,
                        urgency="high",
                    )
                )

        if rng.random() < (0.65 if is_lw else 0.45):
            intent_pm = "errand" if rng.random() < 0.55 else "rest"
            acts.append(
                ScheduledActivity(
                    start_t=_clamp_t(rng.uniform(_hm(16, 45), _hm(18, 15))),
                    activity_kind=intent_pm,
                    intent=intent_pm,
                    target_node=home_node,
                    target_poi_id=None,
                    dwell_s=int(rng.uniform(1200, 2400)),
                    is_outdoor_dwell=True,
                    urgency="low",
                )
            )

        eve_prob = 0.90 if is_lw else 0.45
        if rng.random() < eve_prob:
            t_eve1 = _clamp_t(rng.gauss(_hm(19, 35), 40 * 60), int(_hm(18, 25)), int(_hm(21, 20)))
            intent_e1 = "dinner" if rng.random() < 0.54 else "evening_leisure"
            acts.append(
                ScheduledActivity(
                    start_t=t_eve1,
                    activity_kind=intent_e1,
                    intent=intent_e1,
                    target_node=home_node,
                    target_poi_id=None,
                    dwell_s=int(rng.uniform(2400, 4800)),
                    is_outdoor_dwell=True,
                    urgency="low",
                )
            )
            if rng.random() < (0.72 if is_lw else 0.25) and t_eve1 < _hm(21, 15):
                t_eve2 = _clamp_t(t_eve1 + rng.uniform(3300, 5100), int(_hm(20, 15)), int(_hm(22, 35)))
                acts.append(
                    ScheduledActivity(
                        start_t=t_eve2,
                        activity_kind="evening_leisure",
                        intent="evening_leisure",
                        target_node=home_node,
                        target_poi_id=None,
                        dwell_s=int(rng.uniform(1500, 3000)),
                        is_outdoor_dwell=True,
                        urgency="low",
                    )
                )
                t_home = _clamp_t(t_eve2 + rng.uniform(2100, 3900), int(_hm(21, 0)), int(_hm(23, 45)))
            else:
                t_home = _clamp_t(t_eve1 + rng.uniform(3000, 5100), int(_hm(20, 0)), int(_hm(23, 35)))

            acts.append(
                ScheduledActivity(
                    start_t=t_home,
                    activity_kind="commute_out",
                    intent=None,
                    target_node=home_node,
                    target_poi_id=home_poi,
                    dwell_s=1800,
                    is_outdoor_dwell=False,
                    urgency="low",
                )
            )
        else:
            acts.append(
                ScheduledActivity(
                    start_t=_clamp_t(rng.uniform(_hm(17, 15), _hm(18, 30))),
                    activity_kind="commute_out",
                    intent=None,
                    target_node=home_node,
                    target_poi_id=home_poi,
                    dwell_s=1800,
                    is_outdoor_dwell=False,
                    urgency="low",
                )
            )

    return AgentSpec(
        pid=pid,
        role="district_resident",
        role_idx=ROLE_TO_IDX["district_resident"],
        origin_bucket=origin_bucket,
        origin_idx=ORIGIN_TO_IDX[origin_bucket],
        portal_id=portal_id,
        home_zone=home_zone,
        work_zone=work_zone,
        home_node=home_node,
        work_node=work_node,
        walk_speed_mps=walk_speed,
        heat_sensitivity=heat_sens,
        price_sensitivity=price_sens,
        social_propensity=social,
        is_live_work=is_lw,
        has_child=has_child,
        shift=None,
        initial_node=home_node,
        initial_state=STATE_INDOOR,
        schedule=_sort_and_space_schedule(acts),
        featured_name=featured["name"] if featured else None,
        story_tag=featured["story_tag"] if featured else None,
        blurb=featured["blurb"] if featured else None,
    )


def build_featured_agents_summary(agents: Sequence[AgentSpec]) -> List[dict]:
    """Build SCHEMA.md v2.0 `summary.json["featured_agents"]` list."""
    out: List[dict] = []
    for spec in agents:
        if spec.featured_name is not None:
            out.append(
                {
                    "pid": spec.pid,
                    "name": spec.featured_name,
                    "role": spec.role,
                    "origin_bucket": spec.origin_bucket,
                    "story_tag": spec.story_tag or "",
                    "blurb": spec.blurb or "",
                }
            )
    return out


_BUILDERS = {
    "bgu_student": _build_bgu_student,
    "bgu_faculty": _build_bgu_faculty,
    "gavyam_worker": _build_gavyam_worker,
    "soroka_staff": _build_soroka_staff,
    "soroka_visitor": _build_soroka_visitor,
    "district_resident": _build_district_resident,
}


def _agent_streams(seed: int, pid: int) -> Tuple[random.Random, Dict[str, random.Random]]:
    """Independent per-PID random streams, identical in every scenario for the same (seed, pid).

    - schedule (``rng``): activity times, dwells and activity-choice draws. Seeded as before
      (``seed * 100003 + pid``) so seed 42 keeps its meaning.
    - traits (``trng``): walking speed, heat/price sensitivity, social propensity, has_child
      draws, Soroka shift and resident type. A fixed number of draws per archetype.
    - work (``wrng``): work/destination anchors (work nodes, meeting venues, kindergartens).
      These depend on the world (S3 infill pools), so they get their own stream.
    - home (``hrng``): home/origin anchor resolution in ``_resolve_origin_anchor``.
    - scenario (``srng``): draws of activities that exist only in some worlds (scenario
      mechanisms, e.g. late leisure near S3 infill housing), so they never shift other draws.
    - daycare (``krng``): kindergarten picks. ``randrange`` consumes a pool-size-dependent number
      of bits, so a world-dependent anchor draw on ``wrng`` would otherwise change which daycare
      (inside or outside the district boundary) a parent gets.

    Splitting the streams means a world-dependent draw (e.g. an S3 infill office pick) can
    never shift any later draw: a non-converted agent has the same traits and the same
    schedule in baseline, open_boulevard and connected_mixed_use. String seeds are hashed
    with SHA-512 by ``random.Random`` and do not depend on PYTHONHASHSEED.
    """
    rng = random.Random(seed * 100003 + pid)
    streams = {
        "trng": random.Random(f"{seed}:{pid}:traits"),
        "wrng": random.Random(f"{seed}:{pid}:work"),
        "hrng": random.Random(f"{seed}:{pid}:home"),
        "srng": random.Random(f"{seed}:{pid}:scenario"),
        "krng": random.Random(f"{seed}:{pid}:daycare"),
    }
    return rng, streams


def generate_population(
    world: dict,
    graph: RoadGraph,
    base_population: Optional[int] = None,
    infill_bonus: Optional[int] = None,
    seed: int = 42,
    pop_spec: Optional[dict] = None,
    visual_sample_size: Optional[int] = 4000,
    use_qgis_density: bool = False,
    qgis_pop_path: Optional[Path | str] = None,
) -> Tuple[List[AgentSpec], int, Dict[str, int]]:
    """Generate full real-scale CRN population + stratified visual cohort boundary.

    When buildings carry QGIS occupancy fields (`est_residents`, `est_jobs_visitors`),
    building/node selection weights anchors proportionally to QGIS occupancy automatically.
    When `use_qgis_density=True`, archetype totals and live-work shares also scale
    directly with the QGIS building density summary (`population_from_qgis.json` or
    `world["meta"]["qgis_population_summary"]`).

    Returns:
        (agents, n_visual, baseline_origin_counts)
        where `agents[0 : n_visual]` is the exact stratified visual sample
        (always including all 8 featured story agents at `pids 0..7`).
    """
    pools = _AnchorPool(world, graph)
    is_mixed_use = pools.has_infill_housing or (graph.scenario_id == "connected_mixed_use")

    effective_spec = pop_spec
    portal_adjusted = False
    sim_params_loaded = False
    if use_qgis_density:
        effective_spec, _qgis_info = apply_qgis_density_to_pop_spec(
            pop_spec=pop_spec,
            world=world,
            scenario_id=graph.scenario_id,
            qgis_pop_path=qgis_pop_path,
        )
        portal_adjusted = bool((_qgis_info or {}).get("portals_scaled"))
        sim_params_loaded = bool((_qgis_info or {}).get("sim_params_loaded"))
    else:
        orig_ref_totals = (
            ((pop_spec or {}).get("origin_matrix_by_scenario") or {}).get(graph.scenario_id, {}).get("totals_by_origin")
        )
        merged_spec, q_sp = merge_qgis_sim_params_into_pop_spec(
            pop_spec=pop_spec,
            world=world,
            scenario_id=graph.scenario_id,
            qgis_pop_path=qgis_pop_path,
        )
        if q_sp is not None:
            effective_spec = merged_spec
            sim_params_loaded = True
        # Also honor edited QGIS portal inflows whenever they diverge from baseline population_spec
        if effective_spec is not None:
            portal_sum = load_qgis_portal_summary(world, graph.scenario_id, qgis_pop_path)
            if portal_sum is not None:
                cand_spec = json.loads(json.dumps(effective_spec))
                if _apply_portal_inflow_scaling_to_matrix(
                    cand_spec,
                    graph.scenario_id,
                    portal_sum,
                    only_if_changed=True,
                    reference_totals=orig_ref_totals,
                ):
                    effective_spec = cand_spec
                    portal_adjusted = True

    pop_override = base_population
    if infill_bonus and is_mixed_use and pop_override is not None:
        pop_override = int(pop_override) + int(infill_bonus)

    paired, n_vis = build_paired_assignments(
        pop_spec=effective_spec,
        population_override=pop_override,
        visual_sample_size=visual_sample_size,
        seed=seed,
    )

    baseline_origin_counts: Dict[str, int] = {ob: 0 for ob in ORIGIN_BUCKETS}
    specs: List[AgentSpec] = []

    # If QGIS sim_origin_matrix, density, or portal edits adjusted open_boulevard's own origin matrix,
    # respect that exact scenario matrix cleanly (baseline and connected_mixed_use are already paired directly).
    use_s2_qgis_origins = (
        graph.scenario_id == "open_boulevard"
        and (portal_adjusted or sim_params_loaded or (use_qgis_density and pools.has_infill_housing))
        and effective_spec is not None
        and isinstance((effective_spec.get("origin_matrix_by_scenario") or {}).get("open_boulevard"), dict)
    )
    s2_qgis_origin_seq: Optional[List[str]] = None
    if use_s2_qgis_origins and effective_spec is not None:
        # Rebuild exact per-role origin assignments for open_boulevard matching paired roles
        role_queues: Dict[str, List[str]] = {}
        role_totals = defaultdict(int)
        for role, _, _, _ in paired:
            role_totals[role] += 1
        for role, tot in role_totals.items():
            oc = _extract_origin_counts_for_role(role, tot, "open_boulevard", effective_spec)
            q: List[str] = []
            for ob in ORIGIN_BUCKETS:
                q.extend([ob] * oc[ob])
            qrng = random.Random(seed * 733 + ROLE_TO_IDX[role] * 19)
            qrng.shuffle(q)
            role_queues[role] = q
        s2_qgis_origin_seq = [role_queues[role].pop() for role, _, _, _ in paired]

    for pid, (role, base_orig, s3_orig, featured) in enumerate(paired):
        baseline_origin_counts[base_orig] += 1
        if s2_qgis_origin_seq is not None:
            origin_bucket = s2_qgis_origin_seq[pid]
        else:
            origin_bucket = s3_orig if is_mixed_use else base_orig
        rng, streams = _agent_streams(seed, pid)
        pools.keep_baseline_home = base_orig == "district_live_work"
        builder = _BUILDERS.get(role, _build_district_resident)
        specs.append(builder(pid, rng, pools, origin_bucket, featured, **streams))

    return specs, n_vis, baseline_origin_counts
