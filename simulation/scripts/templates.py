"""Universal reusable H2O-Lightning-4B decision templates and Beer Sheva weather model (v2.0).

Aligned strictly with `SCHEMA.md` (v2.0):
- Beer Sheva 24-hour diurnal desert temperature & solar exposure model.
- 6 ordered ARCHETYPES, 4 ordered ORIGIN_BUCKETS, 7 canonical ZONES, 6 ordered TEMPLATES.
- 6 universal, address-independent decision templates auto-populated from live
  world/weather/agent/commute-origin state:
    0. pick_route
    1. pick_destination
    2. stop_or_continue
    3. social_encounter
    4. barrier_crossing
    5. evening_stay_or_commute
- Clean human-readable `question_text`, `scene_summary`, and `catalog_option_labels`
  for the v2 floating per-agent scrollable conversation window.
- Canonical quantized tradeoff signatures for address-independent probability
  distribution caching and high-throughput shared-state KV-cache batching.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

SCHEMA_VERSION = "2.0"

SCENARIO_IDS: tuple[str, ...] = (
    "baseline",
    "open_boulevard",
    "connected_mixed_use",
)

ARCHETYPES: tuple[str, ...] = (
    "bgu_student",
    "bgu_faculty",
    "gavyam_worker",
    "soroka_staff",
    "soroka_visitor",
    "district_resident",
)

ARCHETYPE_LABELS: dict[str, str] = {
    "bgu_student": "BGU Student",
    "bgu_faculty": "BGU Faculty & Staff",
    "gavyam_worker": "Gav-Yam Tech Worker",
    "soroka_staff": "Soroka Medical Staff",
    "soroka_visitor": "Soroka Patient / Visitor",
    "district_resident": "District Resident",
}

ARCHETYPE_PROFILES: dict[str, str] = {
    "bgu_student": (
        "University student: budget-conscious, social, flexible schedule; "
        "avoids exposed midday desert heat when shaded routes or lively cafes exist."
    ),
    "bgu_faculty": (
        "University faculty/researcher: punctual between classes and meetings; "
        "prefers calm shaded walkways, quality coffee, and cross-campus collaboration."
    ),
    "gavyam_worker": (
        "High-tech park employee at Gav-Yam: time-conscious on commutes, "
        "willing to walk for good shaded lunch, coffee, errands, or kindergarten pickup."
    ),
    "soroka_staff": (
        "Hospital clinician/staff on 8-hour shift: short break windows, "
        "strongly deterred by slow road crossings/fences, welcomes quick shaded venues nearby."
    ),
    "soroka_visitor": (
        "Hospital patient or family visitor: slower pace, very sensitive to desert heat "
        "and long exposed crossings; seeks shaded benches, calm plazas, and nearby refreshments."
    ),
    "district_resident": (
        "Local district resident: values walkable daily errands (supermarket, kindergarten), "
        "shaded neighborhood paths, and lively evening dining and socializing."
    ),
}

# Ordered ORIGIN_BUCKETS locked by SCHEMA.md v2.0 §1.3
ORIGIN_BUCKETS: tuple[str, ...] = (
    "center_israel_train",
    "greater_beersheba_commuter",
    "adjacent_neighborhood_b",
    "district_live_work",
)

ORIGIN_TO_IDX: dict[str, int] = {o: i for i, o in enumerate(ORIGIN_BUCKETS)}

ORIGIN_LABELS: dict[str, str] = {
    "center_israel_train": "Center of Israel (Rail)",
    "greater_beersheba_commuter": "Greater Beer Sheva (Car/Bus)",
    "adjacent_neighborhood_b": "Neighborhood B / Ringelblum",
    "district_live_work": "Inside District (Live-Work)",
}

ORIGIN_PROFILES: dict[str, str] = {
    "center_israel_train": (
        "Regional rail commuter from Center of Israel (55-75 min train via Beer-Sheva North Station; "
        "bound to train schedule and strongly pulled home after work)."
    ),
    "greater_beersheba_commuter": (
        "Car/bus commuter from Greater Beer Sheva or Negev suburbs (20-35 min via outer arterials; "
        "usually heads home after work unless quick dining or errands sit along the way)."
    ),
    "adjacent_neighborhood_b": (
        "Walk/scooter commuter from adjacent Neighborhood B / Ringelblum St (10 min walk; "
        "flexible for nearby cafes, errands, and evening strolls)."
    ),
    "district_live_work": (
        "Lives and works/studies directly inside the Innovation District (5 min walk home; "
        "conducts daily dining, errands, kindergarten pickup, and evening life on foot)."
    ),
}

DEFAULT_COMMUTE_MIN: dict[str, float] = {
    "center_israel_train": 65.0,
    "greater_beersheba_commuter": 25.0,
    "adjacent_neighborhood_b": 10.0,
    "district_live_work": 5.0,
}

DEFAULT_HEAT_SENSITIVITY: dict[str, float] = {
    "bgu_student": 0.62,
    "bgu_faculty": 0.68,
    "gavyam_worker": 0.60,
    "soroka_staff": 0.58,
    "soroka_visitor": 0.90,
    "district_resident": 0.70,
}

# Community clusters for cross-community encounter detection
COMMUNITY_GROUP: dict[str, str] = {
    "bgu_student": "bgu",
    "bgu_faculty": "bgu",
    "gavyam_worker": "gavyam",
    "soroka_staff": "soroka",
    "soroka_visitor": "soroka",
    "district_resident": "resident",
}

ZONES: tuple[str, ...] = (
    "bgu_campus",
    "soroka_hospital",
    "gavyam_tech",
    "train_station",
    "neighborhood_b",
    "ben_gurion_blvd",
    "north_innovation_open",
)

ZONE_LABELS: dict[str, str] = {
    "bgu_campus": "BGU Main Campus",
    "soroka_hospital": "Soroka Hospital Campus",
    "gavyam_tech": "Gav-Yam Tech Park",
    "train_station": "Beer-Sheva North Station Hub",
    "neighborhood_b": "Neighborhood B / D (Ringelblum)",
    "ben_gurion_blvd": "Ben-Gurion Blvd seam (BGU-Soroka)",
    "north_innovation_open": "BGU North & Northern Mixed-Use District",
    "district_surround": "Beer Sheva Innovation District surroundings",
}

# Fine-grained campus & precinct orientation matching the Beer Sheva district map
CAMPUS_AREAS: tuple[str, ...] = (
    "bgu_main",      # BGU Main (Marcus) Campus
    "bgu_north",     # BGU North Campus (across northern road/rail seam)
    "soroka",        # Soroka Hospital Campus (south of Ben-Gurion Blvd)
    "gavyam",        # Gav-Yam Tech Park (east of railway corridor)
    "north_res",     # Residential & brownfield expansion between BGU North & Tech Park
    "train_hub",     # Beer-Sheva North Railway Station / transport hub
    "east_idf",      # Reserved East Education / IDF Campus area (southeast of Tech Park)
    "promenade",     # David Ben-Gurion Blvd / Tree-Shaded Promenade (BGU-Soroka seam)
    "neighb_bd",     # Neighborhood B (west of Rager) & Neighborhood D / Ringelblum (north of BGU)
    "neighb_g",      # Neighborhood G (east of Soroka, south of train)
    "surround",      # Surrounding district street
)

ENCLOSED_CAMPUSES: frozenset[str] = frozenset(
    ("bgu_main", "bgu_north", "soroka", "gavyam", "east_idf")
)

SHARED_PUBLIC_AREAS: frozenset[str] = frozenset(
    ("promenade", "north_res", "train_hub", "neighb_bd", "neighb_g", "surround")
)

CAMPUS_LABELS: dict[str, str] = {
    "bgu_main": "BGU Main Campus",
    "bgu_north": "BGU North Campus",
    "soroka": "Soroka Hospital Campus",
    "gavyam": "Gav-Yam Tech Park",
    "north_res": "Northern Residential & Mixed-Use Hub",
    "train_hub": "Beer-Sheva North Station Hub",
    "east_idf": "East Innovation / IDF Campus",
    "promenade": "Ben-Gurion Blvd Promenade",
    "neighb_bd": "Neighborhood B / D (Ringelblum)",
    "neighb_g": "Neighborhood G",
    "surround": "Surrounding District Street",
}

# Compact 5-way origin campus group keeping cache cardinality tight
_CAMPUS_TO_ORIG_GROUP: dict[str, str] = {
    "bgu_main": "bgu",
    "bgu_north": "bgn",
    "soroka": "sor",
    "gavyam": "gav",
    "east_idf": "gav",
    "promenade": "pub",
    "north_res": "pub",
    "train_hub": "pub",
    "neighb_bd": "pub",
    "neighb_g": "pub",
    "surround": "pub",
}


_ZONE_TO_CAMPUS_MAP: dict[str, str] = {
    "bgu_campus": "bgu_main",
    "soroka_hospital": "soroka",
    "gavyam_tech": "gavyam",
    "ben_gurion_blvd": "promenade",
    "train_station": "train_hub",
    "neighborhood_b": "neighb_bd",
}

_ZONE_PRECEDENCE: tuple[str, ...] = (
    "ben_gurion_blvd",
    "train_station",
    "bgu_campus",
    "soroka_hospital",
    "gavyam_tech",
    "north_innovation_open",
    "neighborhood_b",
)


def _point_in_zone_poly(x: float, y: float, poly: list[Any]) -> bool:
    n = len(poly)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = float(poly[i][0]), float(poly[i][1])
        xj, yj = float(poly[j][0]), float(poly[j][1])
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def resolve_campus_area(
    zone: str,
    x: float | None = None,
    y: float | None = None,
    is_infill: bool = False,
    zones: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Map a world zone + optional (x, y) meters (and optional QGIS `world['zones']`) to its campus/precinct."""
    # Prefer QGIS polygon-based `campus_precinct` lookup when `zones` and coordinates are provided
    if zones and x is not None and y is not None:
        xv = float(x)
        yv = float(y)
        ordered_zids = [zid for zid in _ZONE_PRECEDENCE if zid in zones] + [
            zid for zid in zones if zid not in _ZONE_PRECEDENCE and zid != "innovation_district_boundary"
        ]
        for zid in ordered_zids:
            zobj = zones.get(zid) or {}
            precinct = str(zobj.get("campus_precinct") or "").strip()
            if precinct == "district_boundary":
                continue
            bb = zobj.get("bbox")
            poly = zobj.get("polygon")
            if not poly or len(poly) < 3:
                continue
            if bb and len(bb) == 4 and not (float(bb[0]) <= xv <= float(bb[2]) and float(bb[1]) <= yv <= float(bb[3])):
                continue
            if _point_in_zone_poly(xv, yv, poly):
                if precinct in CAMPUS_AREAS:
                    return precinct
                eff_z = precinct or zid
                if eff_z in _ZONE_TO_CAMPUS_MAP:
                    return _ZONE_TO_CAMPUS_MAP[eff_z]
                if eff_z == "north_innovation_open":
                    return "north_res" if xv >= 1340.0 else "bgu_north"

    z = str(zone or "district_surround")
    if z in _ZONE_TO_CAMPUS_MAP:
        return _ZONE_TO_CAMPUS_MAP[z]
    if z == "north_innovation_open":
        if x is not None and float(x) >= 1340.0:
            return "north_res"
        return "bgu_north"
    # district_surround (refine by coordinates when available)
    if x is not None and y is not None:
        xv = float(x)
        yv = float(y)
        if xv >= 1980.0:
            return "east_idf"
        if yv >= 1040.0 and xv < 860.0:
            return "neighb_bd"
        if yv >= 1070.0 and 860.0 <= xv < 1340.0:
            return "bgu_north"
        if yv >= 880.0 and 1340.0 <= xv < 1980.0:
            return "north_res"
        if 1400.0 <= xv <= 1700.0 and 520.0 <= yv <= 840.0:
            return "train_hub"
        if 1150.0 <= xv < 1980.0 and yv < 650.0:
            return "neighb_g"
    return "north_res" if is_infill else "surround"


def campus_origin_group(campus: str) -> str:
    return _CAMPUS_TO_ORIG_GROUP.get(campus, "pub")


def classify_dest_campus_relation(
    orig_campus: str,
    origin_gated: bool,
    cand_campus: str,
    *,
    is_infill: bool,
    crosses_rail: bool,
    crosses_gate: bool,
    target_gated: bool,
    delay_min: float,
) -> str:
    """Return a compact, cache-consistent campus-relation code shared by fast_lookup_key & build_prompt."""
    has_gate_friction = crosses_gate or target_gated or delay_min >= 0.4
    if cand_campus == orig_campus:
        return "same"
    if cand_campus == "promenade":
        return "x_blvd" if (crosses_gate or delay_min >= 0.4) else "prom"
    if cand_campus == "soroka":
        return "x_hosp_g" if has_gate_friction else "x_hosp"
    if cand_campus in ENCLOSED_CAMPUSES:
        if (orig_campus == "bgu_main" and cand_campus == "bgu_north") or (
            orig_campus == "bgu_north" and cand_campus == "bgu_main"
        ):
            return "x_bgn_g" if has_gate_friction else "x_bgn"
        if crosses_rail or (
            orig_campus in ("bgu_main", "soroka", "neighb_bd", "promenade")
            and cand_campus in ("gavyam", "east_idf")
        ) or (
            orig_campus in ("gavyam", "east_idf")
            and cand_campus in ("bgu_main", "soroka")
        ):
            return "x_rail_g" if has_gate_friction else "x_rail"
        return "x_camp_g" if has_gate_friction else "x_camp"
    if cand_campus in ("north_res", "train_hub"):
        return "hub_r" if (crosses_rail or crosses_gate or delay_min >= 0.4) else "hub"
    # Adjacent public neighborhood street (neighb_bd, neighb_g, surround)
    if origin_gated or crosses_gate or delay_min >= 0.4:
        return "str_g"
    return "str"


def _dest_loc_llm_text(orig_campus: str, cand_campus: str, loc_b: str, is_infill: bool) -> str:
    """Rich spatial description sent to H2O-Lightning-4B explaining campus orientation & barriers."""
    cand_lbl = CAMPUS_LABELS.get(cand_campus, "Innovation District")
    if loc_b == "same":
        if orig_campus in ENCLOSED_CAMPUSES:
            return f"inside {cand_lbl} (same campus, no gates)"
        return f"in {cand_lbl} (same neighborhood)"
    if loc_b == "prom":
        return "on Ben-Gurion Shaded Promenade (open shared boulevard directly between BGU Main & Soroka, no fences)"
    if loc_b == "x_blvd":
        return "along Ben-Gurion Blvd arterial (requires exiting campus gate & crossing busy multi-lane road)"
    if loc_b == "x_hosp_g":
        return (
            "inside Soroka Hospital Campus (separate gated medical center across multi-lane Ben-Gurion Blvd — "
            "requires exiting campus security gates, crossing the street, and entering hospital gates)"
        )
    if loc_b == "x_hosp":
        return (
            "inside Soroka Hospital Campus (separate medical center campus — "
            "internal hospital clinical venue, not a university or public hangout)"
        )
    if loc_b == "x_bgn_g":
        return (
            f"in {cand_lbl} (separate campus across the gated northern perimeter & road corridor — "
            "requires exiting campus gates and walking across the corridor)"
        )
    if loc_b == "x_bgn":
        return (
            f"in {cand_lbl} (separate BGU campus across the northern corridor — "
            "distinct campus requiring a longer walk across the corridor)"
        )
    if loc_b == "x_rail_g":
        return (
            f"inside {cand_lbl} (separate fenced campus across the railway bridge — "
            "requires exiting security gates, crossing the railway tracks, and entering another campus)"
        )
    if loc_b == "x_rail":
        return (
            f"in {cand_lbl} (separate campus across the railway corridor bridge — "
            "longer cross-track walk, exposed in hot weather)"
        )
    if loc_b == "x_camp_g":
        return (
            f"inside {cand_lbl} (separate gated campus — "
            "requires exiting your campus gates and entering another institution)"
        )
    if loc_b == "x_camp":
        return f"in {cand_lbl} (separate campus area)"
    if loc_b == "hub_r":
        if is_infill:
            return f"in {cand_lbl} (shared mixed-use district hub across the railway/perimeter seam)"
        return f"at {cand_lbl} (station transit hub across the perimeter seam)"
    if loc_b == "hub":
        if is_infill:
            return f"in {cand_lbl} (open shared mixed-use district hub between BGU North & Tech Park)"
        return f"at {cand_lbl} (open transit plaza)"
    if loc_b == "str_g":
        return f"in {cand_lbl} (off-campus public street — requires exiting campus security gate)"
    return f"in {cand_lbl} (adjacent open public neighborhood street)"


def _dest_loc_ui_prefix(orig_group: str, loc_b: str) -> str:
    """Cache-consistent concise UI label prefix (depends strictly on orig_group + loc_b)."""
    if loc_b == "same":
        return {"bgu": "BGU", "bgn": "BGU North", "sor": "Soroka", "gav": "Gav-Yam", "pub": "Local"}.get(orig_group, "Local")
    if loc_b == "prom":
        return "Promenade"
    if loc_b == "x_blvd":
        return "Blvd Arterial"
    if loc_b in ("x_hosp", "x_hosp_g"):
        return "Soroka Hospital"
    if loc_b in ("x_bgn", "x_bgn_g"):
        return "BGU North" if orig_group == "bgu" else "BGU Main"
    if loc_b in ("x_rail", "x_rail_g"):
        if orig_group in ("bgu", "bgn", "sor"):
            return "Gav-Yam"
        if orig_group == "gav":
            return "BGU Campus"
        return "Cross-Rail"
    if loc_b in ("x_camp", "x_camp_g"):
        return "Other Campus"
    if loc_b in ("hub", "hub_r"):
        return "Mixed-Use Hub"
    if loc_b == "str_g":
        return "Off-Campus"
    return "Nearby Street"

# Fixed index order (0..5) locked by SCHEMA.md v2.0 §1.5
TEMPLATES: tuple[str, ...] = (
    "pick_route",
    "pick_destination",
    "stop_or_continue",
    "social_encounter",
    "barrier_crossing",
    "evening_stay_or_commute",
)

TEMPLATE_TO_IDX: dict[str, int] = {t: i for i, t in enumerate(TEMPLATES)}

FIXED_TEMPLATE_OPTIONS: dict[str, tuple[str, ...]] = {
    "stop_or_continue": ("keep_walking", "brief_pause_here", "enter_venue"),
    "social_encounter": ("ignore", "quick_hello", "stop_and_chat"),
    "barrier_crossing": (
        "wait_and_cross",
        "detour_other_crossing",
        "stay_on_this_side",
    ),
    "evening_stay_or_commute": (
        "commute_home_now",
        "stay_for_dinner_or_cafe",
        "local_errand_or_pickup",
    ),
}

# Periodic diurnal temperature anchors for a warm Beer Sheva weekday (Negev desert)
_TEMP_ANCHORS: tuple[tuple[float, float], ...] = (
    (0.0, 22.0),
    (2.5, 20.8),
    (5.0, 20.0),
    (7.5, 23.5),
    (9.5, 28.0),
    (11.5, 33.5),
    (13.5, 37.5),
    (15.5, 36.0),
    (17.5, 32.0),
    (19.0, 28.5),
    (20.5, 26.0),
    (22.5, 23.5),
    (24.0, 22.0),
)


def beer_sheva_weather(hour: float) -> dict[str, Any]:
    """Return realistic Beer Sheva 24-hour desert weather & solar telemetry."""
    h = float(hour) % 24.0
    temp_c = 22.0
    for idx in range(len(_TEMP_ANCHORS) - 1):
        h0, t0 = _TEMP_ANCHORS[idx]
        h1, t1 = _TEMP_ANCHORS[idx + 1]
        if h0 <= h <= h1:
            u = (h - h0) / max(h1 - h0, 1e-9)
            w = 0.5 * (1.0 - math.cos(math.pi * u))
            temp_c = t0 + (t1 - t0) * w
            break
    temp_c = round(temp_c, 1)

    # Sunrise ~05:45, solar noon ~12:45, sunset ~19:45
    if 5.75 < h < 19.75:
        solar_intensity = math.sin(math.pi * (h - 5.75) / 14.0) ** 1.15
    else:
        solar_intensity = 0.0
    solar_intensity = round(max(0.0, min(1.0, solar_intensity)), 3)

    heat_excess = max(0.0, (temp_c - 24.0) / 13.5)
    shade_value = 0.15 * solar_intensity + 0.85 * heat_excess * (
        0.25 + 0.75 * solar_intensity
    )
    shade_value = round(max(0.0, min(1.0, shade_value)), 3)

    if h < 6.0:
        time_band = "night"
        diurnal_band = "night_cool"
    elif h < 9.5:
        time_band = "morning_rush"
        diurnal_band = "morning_mild"
    elif h < 11.5:
        time_band = "mid_morning"
        diurnal_band = "midday_extreme" if temp_c >= 31.0 else "morning_mild"
    elif h < 15.0:
        time_band = "midday_peak"
        diurnal_band = "midday_extreme"
    elif h < 18.0:
        time_band = "afternoon"
        diurnal_band = "afternoon_hot"
    elif h < 20.0:
        time_band = "evening_commute"
        diurnal_band = "evening_breeze"
    elif h < 22.5:
        time_band = "evening_life"
        diurnal_band = "evening_breeze"
    else:
        time_band = "late_night"
        diurnal_band = "night_cool"

    if temp_c >= 35.0:
        heat_stress = "extreme"
        temp_band = "extreme_sun"
    elif temp_c >= 30.5:
        heat_stress = "hot"
        temp_band = "hot_sun"
    elif temp_c >= 26.5:
        heat_stress = "warm"
        temp_band = "warm"
    elif temp_c >= 22.5:
        heat_stress = "mild"
        temp_band = "mild"
    else:
        heat_stress = "cool"
        temp_band = "cool"

    if solar_intensity >= 0.72 and temp_c >= 35.0:
        desc = "intense desert sun"
    elif solar_intensity >= 0.55 and temp_c >= 30.5:
        desc = "strong hot desert sun"
    elif solar_intensity >= 0.30 and temp_c >= 26.5:
        desc = "warm sunny afternoon" if h >= 15.0 else "sunny warming morning"
    elif solar_intensity > 0.05 and h < 10.0:
        desc = "mild bright morning"
    elif solar_intensity > 0.05 and h >= 17.5:
        desc = "warm late-afternoon glow"
    elif 19.5 <= h < 23.0:
        desc = "pleasant evening breeze"
    elif h < 5.75:
        desc = "cool clear pre-dawn"
    else:
        desc = "calm desert night"

    tag = f"{temp_c:.1f}C {desc}" if temp_c % 1 != 0 else f"{int(temp_c)}C {desc}"
    hh = int(h)
    mm = int(round((h - hh) * 60)) % 60
    clock_str = f"{hh:02d}:{mm:02d}"

    return {
        "hour": round(h, 3),
        "clock_str": clock_str,
        "temp_c": temp_c,
        "solar_intensity": solar_intensity,
        "shade_value": shade_value,
        "heat_stress": heat_stress,
        "temp_band": temp_band,
        "time_band": time_band,
        "diurnal_band": diurnal_band,
        "tag": tag,
    }


def _compute_minute_tables() -> tuple[tuple[dict[str, Any], ...], tuple[tuple[str, str, str, str], ...]]:
    """Precompute 1,440-entry weather & band tables for O(1) lookup at 1M+ decisions."""
    w_list: list[dict[str, Any]] = []
    b_list: list[tuple[str, str, str, str]] = []
    for m in range(1440):
        w = beer_sheva_weather(m / 60.0)
        t_b = (
            "hot_sun"
            if (w["solar_intensity"] >= 0.45 and w["temp_c"] >= 31.0)
            else ("warm_day" if (w["solar_intensity"] >= 0.15 and w["temp_c"] >= 25.0) else "cool_offpeak")
        )
        h = w["hour"]
        s_b = "night" if (h < 6.5 or h >= 22.5) else ("morning" if h < 11.0 else ("hot_day" if h < 17.5 else "evening"))
        e_p = "late_eve" if h >= 19.5 else "post_work"
        w_list.append(w)
        b_list.append((t_b, s_b, w["diurnal_band"], e_p))
    return tuple(w_list), tuple(b_list)


_WEATHER_BY_MIN, _BANDS_BY_MIN = _compute_minute_tables()


def weather_for_sim_t(sim_t: float) -> dict[str, Any]:
    """O(1) cached Beer Sheva weather lookup for simulation timestamp in seconds."""
    return _WEATHER_BY_MIN[int(sim_t // 60) % 1440]


_CONVIVIAL_SPACES = frozenset(
    ("promenade", "plaza", "shaded_plaza", "infill_plaza", "courtyard", "campus_plaza")
)
_MANDATORY_PURPOSES = frozenset(
    ("commute", "class", "shift", "meeting", "work", "hospital_shift", "kindergarten")
)
_NAMED_ROUTE_IDS = frozenset(("fastest", "shadiest", "promenade", "direct", "uncrowded"))
_LOCAL_ORIGINS = frozenset(("adjacent_neighborhood_b", "district_live_work"))
_VALID_ROLES = frozenset(ARCHETYPE_PROFILES.keys())
_VALID_ORIGINS = frozenset(ORIGIN_PROFILES.keys())


def fast_lookup_key(
    template: str,
    role: str,
    sim_t: float,
    zone: str,
    urgency: Any,
    context: dict[str, Any],
    origin_bucket: str = "greater_beersheba_commuter",
) -> tuple[str, int, tuple[str, ...] | None, str | None]:
    """Zero-prompt-allocation fast path computing the EXACT same cache_key as build_prompt().

    Returns:
        (cache_key, tpl_idx, ordered_caller_keys_or_None, trivial_choice_or_None)
        For fixed-option templates, ordered_caller_keys is None (meaning identity
        mapping to FIXED_TEMPLATE_OPTIONS[template]).
    """
    tpl_idx = TEMPLATE_TO_IDX.get(template, -1)
    if tpl_idx < 0:
        raise ValueError(f"Unknown template: {template!r}. Expected one of {TEMPLATES}")

    role_id = role if role in _VALID_ROLES else "district_resident"
    origin_id = origin_bucket if origin_bucket in _VALID_ORIGINS else normalize_origin_bucket(origin_bucket)
    t_band, s_band, _, eve_phase = _BANDS_BY_MIN[int(sim_t // 60) % 1440]

    if template == "barrier_crossing":
        barrier_kind = _clean_key(str(context.get("barrier_kind", "boulevard_crosswalk")))
        wait_min = max(0.0, float(context.get("wait_min", 1.5)))
        detour_min = max(0.5, float(context.get("detour_extra_min", 4.0)))
        cross_shade = _normalize_shade_pct(context, pct_key="crossing_shade_pct", frac_key="shade")
        discretionary = bool(context.get("trip_discretionary", context.get("can_stay_on_side", True)))
        wait_b = "0" if wait_min < 0.35 else ("mod" if wait_min < 1.25 else "hi")
        detour_b = "easy" if detour_min <= 4.5 else "hard"
        cross_sh_b = "shd" if cross_shade >= 48.0 else "sun"
        return (
            f"barrier_crossing|{role_id}|{t_band}|{barrier_kind}|{wait_b}|{detour_b}|{cross_sh_b}|{'disc' if discretionary else 'mand'}",
            4,
            None,
            None,
        )

    if template == "social_encounter":
        other_role = str(context.get("other_role", "bgu_student"))
        if other_role not in ARCHETYPE_LABELS:
            other_role = "district_resident"
        space_kind = _clean_key(str(context.get("space_kind", "promenade")))
        shade_pct = _normalize_shade_pct(context, pct_key="space_shade_pct", frac_key="shade")
        if space_kind in _CONVIVIAL_SPACES:
            space_quality = "shaded_convivial" if shade_pct >= 50.0 else "exposed_convivial"
        else:
            space_quality = "shaded_corridor" if shade_pct >= 50.0 else "exposed_corridor"
        urg_c = "hi" if _normalize_urgency(urgency) == "high" else "ok"
        cclass = "loc" if origin_id in _LOCAL_ORIGINS else "ext"
        return (
            f"social_encounter|{role_id}|{cclass}|{urg_c}|{s_band}|{other_role}|{space_quality}",
            3,
            None,
            None,
        )

    if template == "stop_or_continue":
        need = _clean_key(str(context.get("need", "free_time")))
        poi_kind = _clean_key(str(context.get("poi_kind", "cafe")))
        shade_pct = _normalize_shade_pct(context, pct_key="poi_shade_pct", frac_key="shade")
        is_infill = bool(context.get("is_infill", False))
        shade_b = "shd" if shade_pct >= 50.0 else "sun"
        cclass = "loc" if origin_id in _LOCAL_ORIGINS else "ext"
        return (
            f"stop_or_continue|{role_id}|{cclass}|{s_band}|{need}|{poi_kind}|{shade_b}|{'new' if is_infill else 'ext'}",
            2,
            None,
            None,
        )

    if template == "evening_stay_or_commute":
        has_kinder = bool(context.get("has_kindergarten_pickup", False))
        local_dining = int(context.get("local_dining_count", 3))
        has_infill_hub = bool(context.get("has_infill_hub", False))
        delay_min = max(0.0, float(context.get("crossing_delay_min", 0.0)))
        social_invite = bool(context.get("social_invite", False))
        amen_tier = "rich_infill" if has_infill_hub else ("mod" if local_dining >= 3 else "sparse")
        delay_b = "bar" if delay_min >= 0.4 else "open"
        return (
            f"evening_stay_or_commute|{role_id}|{origin_id}|{eve_phase}|{amen_tier}|{'kinder' if has_kinder else 'nok'}|{delay_b}|{'inv' if social_invite else 'solo'}",
            5,
            None,
            None,
        )

    if template == "pick_route":
        routes = context.get("routes") or ()
        n_r = len(routes)
        if n_r <= 1:
            only_id = str(routes[0]["id"]) if n_r == 1 else "fastest"
            return (f"pick_route|trivial|{only_id}", 0, (only_id,), only_id)
        if n_r > 4:
            routes = routes[:4]
        purpose = str(context.get("purpose", "trip")).strip().lower()
        purpose_class = "mand" if purpose in _MANDATORY_PURPOSES else "disc"
        min_walk = min(float(r.get("walk_min", 5.0)) for r in routes)
        parsed = []
        for idx, r in enumerate(routes):
            cid = str(r.get("id", f"route_{idx + 1}"))
            walk_min = max(0.5, float(r.get("walk_min", 5.0)))
            delta_min = max(0.0, walk_min - min_walk)
            shade_pct = _normalize_shade_pct(r)
            delay_min = max(0.0, float(r.get("crossing_delay_min", 0.0)))
            is_prom = bool(r.get("is_promenade", False))
            delta_b = "0" if delta_min <= 0.7 else ("+2m" if delta_min <= 3.0 else "+5m")
            shade_b = "sun" if shade_pct < 35.0 else ("mix" if shade_pct < 65.0 else "shd")
            delay_b = "0" if delay_min < 0.4 else "bar"
            ck_base = _clean_key(cid)
            if ck_base == "promenade" and not is_prom:
                ck_base = "alt"
            q_sig = (
                ck_base if ck_base in _NAMED_ROUTE_IDS else "alt",
                delta_b,
                shade_b,
                delay_b,
                "prom" if is_prom else "std",
            )
            parsed.append((q_sig, idx, cid))
        parsed.sort(key=lambda item: (item[0], item[1]))
        used_keys: set[str] = set()
        sig_parts: list[str] = []
        ordered_cids: list[str] = []
        for pos, (q_sig, _, cid) in enumerate(parsed):
            base_key = q_sig[0] if q_sig[0] != "alt" else f"route_{pos + 1}"
            ckey = base_key if base_key not in used_keys else f"{base_key}_{pos + 1}"
            used_keys.add(ckey)
            sig_parts.append(f"{ckey}:{q_sig[1]}:{q_sig[2]}:{q_sig[3]}:{q_sig[4]}")
            ordered_cids.append(cid)
        urg_c = "hi" if _normalize_urgency(urgency) == "high" else "ok"
        return (
            f"pick_route|{role_id}|{urg_c}|{t_band}|{purpose_class}|" + "|".join(sig_parts),
            0,
            tuple(ordered_cids),
            None,
        )

    # pick_destination
    candidates = context.get("candidates") or ()
    n_c = len(candidates)
    if n_c <= 1:
        only_id = str(candidates[0]["id"]) if n_c == 1 else "none"
        return (f"pick_destination|trivial|{only_id}", 1, (only_id,), only_id)
    if n_c > 5:
        candidates = candidates[:5]
    intent = str(context.get("intent", "lunch")).strip().lower()
    agent_zone = zone or "district_surround"
    orig_campus = str(context.get("origin_campus") or resolve_campus_area(agent_zone))
    orig_group = campus_origin_group(orig_campus)
    origin_gated = bool(context.get("origin_gated", False))
    parsed_d = []
    for idx, c in enumerate(candidates):
        cid = str(c.get("id", f"poi_{idx + 1}"))
        kind = _clean_key(str(c.get("kind", "venue")))
        walk_min = max(0.5, float(c.get("walk_min", float(c.get("distance_m", 350.0)) / 75.0)))
        shade_pct = _normalize_shade_pct(c)
        delay_min = max(0.0, float(c.get("crossing_delay_min", 0.0)))
        is_infill = bool(c.get("is_infill", False))
        cand_campus = str(
            c.get("campus") or resolve_campus_area(str(c.get("zone", "district_surround")), is_infill=is_infill)
        )
        walk_b = "near" if walk_min <= 4.5 else ("med" if walk_min <= 9.0 else "far")
        shade_b = "shd" if shade_pct >= 48.0 else "sun"
        delay_b = "bar" if delay_min >= 0.4 else "open"
        loc_b = classify_dest_campus_relation(
            orig_campus,
            origin_gated,
            cand_campus,
            is_infill=is_infill,
            crosses_rail=bool(c.get("crosses_rail", False)),
            crosses_gate=bool(c.get("crosses_gate", False)),
            target_gated=bool(c.get("target_gated", False)),
            delay_min=delay_min,
        )
        q_sig = (kind, walk_b, shade_b, delay_b, loc_b)
        parsed_d.append((q_sig, idx, cid))
    parsed_d.sort(key=lambda item: (item[0], item[1]))
    cclass = "loc" if origin_id in _LOCAL_ORIGINS else "ext"
    sig_parts_d = [f"{q[0]}:{q[1]}:{q[2]}:{q[3]}:{q[4]}" for q, _, _ in parsed_d]
    ordered_d = tuple(cid for _, _, cid in parsed_d)
    return (
        f"pick_destination|{role_id}|{cclass}|{orig_group}|{s_band}|{intent}|" + "|".join(sig_parts_d),
        1,
        ordered_d,
        None,
    )


def normalize_origin_bucket(origin: Any) -> str:
    if isinstance(origin, str):
        val = origin.strip().lower()
        if val in ORIGIN_PROFILES:
            return val
    return "greater_beersheba_commuter"


def commuter_class(origin_bucket: str) -> str:
    """2-level commuter class ('ext' vs 'loc') keeping cache cardinality tight."""
    return "loc" if origin_bucket in ("adjacent_neighborhood_b", "district_live_work") else "ext"


def _commuter_class_label(cclass: str) -> str:
    return "Local / live-work resident" if cclass == "loc" else "External commuter"


def _normalize_urgency(urgency: Any) -> str:
    if isinstance(urgency, str):
        u = urgency.strip().lower()
        if u in ("low", "relaxed", "none", "leisure"):
            return "low"
        if u in ("high", "urgent", "rush", "tight"):
            return "high"
        return "med"
    try:
        val = float(urgency)
    except (TypeError, ValueError):
        return "med"
    if val < 0.34:
        return "low"
    if val >= 0.67:
        return "high"
    return "med"


def _normalize_shade_pct(item: dict[str, Any], pct_key: str = "shade_pct", frac_key: str = "shade") -> float:
    if pct_key in item and item[pct_key] is not None:
        v = float(item[pct_key])
        if 0.0 < v <= 1.0 and isinstance(item[pct_key], float):
            v *= 100.0
        return max(0.0, min(100.0, v))
    if frac_key in item and item[frac_key] is not None:
        v = float(item[frac_key])
        if v <= 1.0:
            v *= 100.0
        return max(0.0, min(100.0, v))
    return 40.0


def _normalize_crowd(crowd: Any) -> str:
    if isinstance(crowd, str):
        c = crowd.strip().lower()
        if c in ("low", "light", "quiet", "empty", "uncrowded"):
            return "low"
        if c in ("high", "busy", "heavy", "crowded", "congested"):
            return "high"
        return "med"
    try:
        val = float(crowd)
    except (TypeError, ValueError):
        return "med"
    if val < 0.34:
        return "low"
    if val >= 0.67:
        return "high"
    return "med"


def _delay_bucket(delay_min: float) -> str:
    if delay_min < 0.35:
        return "0"
    if delay_min < 1.25:
        return "mod"
    return "hi"


def _price_bucket(price_tier: Any) -> str:
    p = str(price_tier or "mid").strip().lower()
    if p in ("free", "low", "budget", "cheap"):
        return "low"
    if p in ("high", "expensive"):
        return "high"
    return "mid"


def _clean_key(raw: str) -> str:
    out = []
    for ch in raw.lower():
        if ch.isalnum():
            out.append(ch)
        else:
            out.append("_")
    key = "".join(out).strip("_")
    while "__" in key:
        key = key.replace("__", "_")
    return key or "opt"


def _thermal_band(weather: dict[str, Any]) -> str:
    if weather["solar_intensity"] >= 0.45 and weather["temp_c"] >= 31.0:
        return "hot_sun"
    if weather["solar_intensity"] >= 0.15 and weather["temp_c"] >= 25.0:
        return "warm_day"
    return "cool_offpeak"


def _thermal_band_label(band: str) -> str:
    return {
        "hot_sun": "Hot desert sun (31-38°C)",
        "warm_day": "Warm sunny day (25-31°C)",
        "cool_offpeak": "Cool / evening air (20-26°C)",
    }.get(band, "Beer Sheva weather")


def _social_time_band(weather: dict[str, Any]) -> str:
    h = weather["hour"]
    if h < 6.5 or h >= 22.5:
        return "night"
    if h < 11.0:
        return "morning"
    if h < 17.5:
        return "hot_day"
    return "evening"


def _social_time_label(band: str) -> str:
    return {
        "night": "Night (22:30-06:30 · ~21°C)",
        "morning": "Morning (06:30-11:00 · ~25-30°C)",
        "hot_day": "Midday desert sun (11:00-17:30 · ~34-37.5°C)",
        "evening": "Pleasant evening (17:30-22:30 · ~26-30°C)",
    }.get(band, "Beer Sheva")


@dataclass
class PreparedPrompt:
    """Canonicalized decision prompt ready for batching, caching, catalog, and H2O inference."""

    template: str
    tpl_idx: int
    cache_key: str
    batch_group: tuple[str, str, str]  # (zone, diurnal_band, template)
    shared_state: str
    instructions: str
    criteria: dict[str, str]             # canonical_key -> description sent to H2O
    canonical_to_caller: dict[str, str]  # canonical_key -> caller option_id
    caller_to_canonical: dict[str, str]  # caller option_id -> canonical_key
    option_display: dict[str, str]       # caller option_id -> instance-specific display label
    catalog_option_labels: list[str]     # ordered cache-consistent display labels for decision_catalog
    question_text: str                   # clean natural-language question for conversation window
    scene_summary: str                   # cache-consistent scene summary for decision_catalog
    event_summary: str                   # instance-specific summary (exact clock/zone/origin) for decision_events
    weather: dict[str, Any]
    origin_bucket: str
    trivial_choice: str | None = None


def build_shared_state(zone: str, weather: dict[str, Any], template: str) -> str:
    """Compact shared-state prefix (~35 tokens) reused across a batch via vLLM KV cache."""
    return (
        f"Beer Sheva Innovation District | {weather['clock_str']} ({weather['time_band'].replace('_', ' ')}) | "
        f"Weather: {weather['tag']}. "
        "Choose the most realistic urban mobility option for each pedestrian's profile, commute origin, time pressure, and Negev desert comfort."
    )


def build_prompt(
    template: str,
    role: str,
    sim_t: float,
    zone: str,
    urgency: Any,
    context: dict[str, Any],
    heat_sensitivity: float | None = None,
    origin_bucket: str = "greater_beersheba_commuter",
) -> PreparedPrompt:
    """Build a compact H2O prompt + address-independent tradeoff cache key + conversation fields."""
    if template not in TEMPLATES:
        raise ValueError(f"Unknown template: {template!r}. Expected one of {TEMPLATES}")

    role_id = role if role in ARCHETYPE_PROFILES else "district_resident"
    origin_id = normalize_origin_bucket(origin_bucket)
    weather = weather_for_sim_t(sim_t)
    urg = _normalize_urgency(urgency)
    diurnal = weather["diurnal_band"]
    shared_state = build_shared_state(zone, weather, template)
    batch_group = (zone or "district_surround", diurnal, template)

    if template == "pick_route":
        return _build_pick_route(
            role_id, origin_id, urg, weather, shared_state, batch_group, context, heat_sensitivity
        )
    if template == "pick_destination":
        return _build_pick_destination(
            role_id, origin_id, urg, weather, shared_state, batch_group, context, heat_sensitivity
        )
    if template == "stop_or_continue":
        return _build_stop_or_continue(
            role_id, origin_id, urg, weather, shared_state, batch_group, context, heat_sensitivity
        )
    if template == "social_encounter":
        return _build_social_encounter(
            role_id, origin_id, urg, weather, shared_state, batch_group, context, heat_sensitivity
        )
    if template == "barrier_crossing":
        return _build_barrier_crossing(
            role_id, origin_id, urg, weather, shared_state, batch_group, context, heat_sensitivity
        )
    return _build_evening_stay_or_commute(
        role_id, origin_id, urg, weather, shared_state, batch_group, context, heat_sensitivity
    )


def _heat_note(role_id: str, heat_sensitivity: float | None, weather: dict[str, Any]) -> str:
    hs = DEFAULT_HEAT_SENSITIVITY[role_id] if heat_sensitivity is None else float(heat_sensitivity)
    if weather["shade_value"] >= 0.55 and hs >= 0.78:
        return " High heat sensitivity."
    if weather["shade_value"] >= 0.65:
        return " Midday Negev sun makes shade valuable."
    return ""


def _build_pick_route(
    role_id: str,
    origin_id: str,
    urg: str,
    weather: dict[str, Any],
    shared_state: str,
    batch_group: tuple[str, str, str],
    context: dict[str, Any],
    heat_sensitivity: float | None,
) -> PreparedPrompt:
    routes = list(context.get("routes") or [])[:4]
    purpose = str(context.get("purpose", "trip")).strip().lower()
    purpose_class = (
        "mand"
        if purpose in ("commute", "class", "shift", "meeting", "work", "hospital_shift", "kindergarten")
        else "disc"
    )
    t_band = _thermal_band(weather)
    z_label = ZONE_LABELS.get(batch_group[0], "Innovation District")

    if len(routes) <= 1:
        only_id = str(routes[0]["id"]) if routes else "fastest"
        only_lbl = str(routes[0].get("label", only_id)) if routes else "Direct route"
        return PreparedPrompt(
            template="pick_route",
            tpl_idx=TEMPLATE_TO_IDX["pick_route"],
            cache_key=f"pick_route|trivial|{only_id}",
            batch_group=batch_group,
            shared_state=shared_state,
            instructions="",
            criteria={only_id: only_lbl},
            canonical_to_caller={only_id: only_id},
            caller_to_canonical={only_id: only_id},
            option_display={only_id: only_lbl},
            catalog_option_labels=[only_lbl],
            question_text=f"Single available route ({only_lbl}).",
            scene_summary=f"{_thermal_band_label(t_band)} · {ARCHETYPE_LABELS[role_id]}",
            event_summary=f"{weather['clock_str']} · {weather['tag']} · {z_label} · Single route ({only_lbl})",
            weather=weather,
            origin_bucket=origin_id,
            trivial_choice=only_id,
        )

    min_walk = min(float(r.get("walk_min", 5.0)) for r in routes)
    parsed = []
    for idx, r in enumerate(routes):
        cid = str(r.get("id", f"route_{idx + 1}"))
        walk_min = max(0.5, float(r.get("walk_min", 5.0)))
        delta_min = max(0.0, walk_min - min_walk)
        shade_pct = _normalize_shade_pct(r)
        crowd = _normalize_crowd(r.get("crowd_level", "med"))
        delay_min = max(0.0, float(r.get("crossing_delay_min", 0.0)))
        is_prom = bool(r.get("is_promenade", False))
        delta_b = "0" if delta_min <= 0.7 else ("+2m" if delta_min <= 3.0 else "+5m")
        shade_b = "sun" if shade_pct < 35.0 else ("mix" if shade_pct < 65.0 else "shd")
        delay_b = "0" if delay_min < 0.4 else "bar"
        ck_base = _clean_key(cid)
        if ck_base == "promenade" and not is_prom:
            ck_base = "alt"
        q_sig = (
            ck_base if ck_base in _NAMED_ROUTE_IDS else "alt",
            delta_b,
            shade_b,
            delay_b,
            "prom" if is_prom else "std",
        )
        parsed.append((q_sig, idx, cid, r, walk_min, delta_min, shade_pct, crowd, delay_min, is_prom))

    parsed.sort(key=lambda item: (item[0], item[1]))

    criteria: dict[str, str] = {}
    c2caller: dict[str, str] = {}
    caller2c: dict[str, str] = {}
    option_display: dict[str, str] = {}
    catalog_labels: list[str] = []
    sig_parts: list[str] = []

    used_keys: set[str] = set()
    for pos, (q_sig, _, cid, r, walk_min, delta_min, shade_pct, crowd, delay_min, is_prom) in enumerate(parsed):
        base_key = q_sig[0] if q_sig[0] != "alt" else f"route_{pos + 1}"
        ckey = base_key if base_key not in used_keys else f"{base_key}_{pos + 1}"
        used_keys.add(ckey)

        delta_str = f" (+{delta_min:.1f} min)" if delta_min >= 0.4 else " (fastest)"
        is_day = weather["solar_intensity"] >= 0.08
        if is_day:
            shade_desc = (
                f"{int(round(shade_pct))}% shaded"
                + (" tree promenade" if is_prom else (" (direct sun)" if shade_pct < 30 else ""))
            )
        else:
            shade_desc = (
                "lit tree-lined promenade"
                if is_prom
                else (f"{int(round(shade_pct))}% tree-lined walkway" if shade_pct >= 50 else "open street")
            )
        delay_str = (
            f"{delay_min:.1f} min crossing/gate delay"
            if delay_min >= 0.25
            else "no crossing delay"
        )
        criteria[ckey] = f"{walk_min:.1f} min walk{delta_str}, {shade_desc}, {crowd} crowd, {delay_str}."
        c2caller[ckey] = cid
        caller2c[cid] = ckey
        label = str(r.get("label") or cid.replace("_", " ").title())
        option_display[cid] = f"{label} ({walk_min:.0f}m, {int(round(shade_pct))}% shade)"
        # Clean generalized label matching cache key
        cat_name = (
            "Shaded Promenade"
            if is_prom
            else ("Fastest Path" if base_key == "fastest" else ("Shadiest Path" if base_key == "shadiest" else "Alternate Walkway"))
        )
        cat_delta = "fastest" if q_sig[1] == "0" else q_sig[1]
        cat_shade = {"sun": "low shade", "mix": "partial shade", "shd": "high shade"}[q_sig[2]]
        cat_delay = ", gate delay" if q_sig[3] == "bar" else ", open"
        catalog_labels.append(f"{cat_name} ({cat_delta}, {cat_shade}{cat_delay})")
        sig_parts.append(f"{ckey}:{':'.join(q_sig[1:])}")

    urg_c = "hi" if urg == "high" else "ok"
    cache_key = (
        f"pick_route|{role_id}|{urg_c}|{t_band}|{purpose_class}|"
        + "|".join(sig_parts)
    )
    instructions = (
        f"Pedestrian: {ARCHETYPE_LABELS[role_id]} — {ARCHETYPE_PROFILES[role_id]} "
        f"Trip: {purpose.replace('_', ' ')}, urgency: {urg}.{_heat_note(role_id, heat_sensitivity, weather)} "
        "Which walking route do you choose?"
    )
    trip_word = "scheduled trip" if purpose_class == "mand" else "flexible outing"
    urg_word = "high urgency" if urg_c == "hi" else "normal pace"
    question_text = f"Choosing a walking route for a {trip_word} ({urg_word}). Which path do you take?"
    scene_summary = f"{_thermal_band_label(t_band)} · {ARCHETYPE_LABELS[role_id]} · {trip_word.capitalize()}"
    event_summary = (
        f"{weather['clock_str']} · {weather['tag']} · {z_label} · "
        f"{purpose.replace('_', ' ')} route ({len(routes)} paths, urgency {urg})"
    )
    return PreparedPrompt(
        template="pick_route",
        tpl_idx=TEMPLATE_TO_IDX["pick_route"],
        cache_key=cache_key,
        batch_group=batch_group,
        shared_state=shared_state,
        instructions=instructions,
        criteria=criteria,
        canonical_to_caller=c2caller,
        caller_to_canonical=caller2c,
        option_display=option_display,
        catalog_option_labels=catalog_labels,
        question_text=question_text,
        scene_summary=scene_summary,
        event_summary=event_summary,
        weather=weather,
        origin_bucket=origin_id,
    )


def _build_pick_destination(
    role_id: str,
    origin_id: str,
    urg: str,
    weather: dict[str, Any],
    shared_state: str,
    batch_group: tuple[str, str, str],
    context: dict[str, Any],
    heat_sensitivity: float | None,
) -> PreparedPrompt:
    candidates = list(context.get("candidates") or [])[:5]
    intent = str(context.get("intent", "lunch")).strip().lower()
    agent_zone = str(batch_group[0])
    z_label = ZONE_LABELS.get(agent_zone, "Innovation District")
    cclass = commuter_class(origin_id)
    s_band = _social_time_band(weather)

    if len(candidates) <= 1:
        only_id = str(candidates[0]["id"]) if candidates else "none"
        only_lbl = str(candidates[0].get("name", only_id)) if candidates else "No venue"
        return PreparedPrompt(
            template="pick_destination",
            tpl_idx=TEMPLATE_TO_IDX["pick_destination"],
            cache_key=f"pick_destination|trivial|{only_id}",
            batch_group=batch_group,
            shared_state=shared_state,
            instructions="",
            criteria={only_id: only_lbl},
            canonical_to_caller={only_id: only_id},
            caller_to_canonical={only_id: only_id},
            option_display={only_id: only_lbl},
            catalog_option_labels=[only_lbl],
            question_text=f"Heading to {only_lbl} for {intent.replace('_', ' ')}.",
            scene_summary=f"{_social_time_label(s_band)} · {ARCHETYPE_LABELS[role_id]}",
            event_summary=f"{weather['clock_str']} · {weather['tag']} · {z_label} · {only_lbl}",
            weather=weather,
            origin_bucket=origin_id,
            trivial_choice=only_id,
        )

    orig_campus = str(context.get("origin_campus") or resolve_campus_area(agent_zone))
    orig_group = campus_origin_group(orig_campus)
    origin_gated = bool(context.get("origin_gated", False))
    orig_label = CAMPUS_LABELS.get(orig_campus, z_label)

    parsed = []
    for idx, c in enumerate(candidates):
        cid = str(c.get("id", f"poi_{idx + 1}"))
        kind = _clean_key(str(c.get("kind", "venue")))
        walk_min = max(0.5, float(c.get("walk_min", float(c.get("distance_m", 350.0)) / 75.0)))
        shade_pct = _normalize_shade_pct(c)
        crowd = _normalize_crowd(c.get("crowd_level", "med"))
        price = _price_bucket(c.get("price_tier", "mid"))
        delay_min = max(0.0, float(c.get("crossing_delay_min", 0.0)))
        is_infill = bool(c.get("is_infill", False))
        cand_campus = str(
            c.get("campus") or resolve_campus_area(str(c.get("zone", "district_surround")), is_infill=is_infill)
        )
        walk_b = "near" if walk_min <= 4.5 else ("med" if walk_min <= 9.0 else "far")
        shade_b = "shd" if shade_pct >= 48.0 else "sun"
        delay_b = "bar" if delay_min >= 0.4 else "open"
        loc_b = classify_dest_campus_relation(
            orig_campus,
            origin_gated,
            cand_campus,
            is_infill=is_infill,
            crosses_rail=bool(c.get("crosses_rail", False)),
            crosses_gate=bool(c.get("crosses_gate", False)),
            target_gated=bool(c.get("target_gated", False)),
            delay_min=delay_min,
        )
        q_sig = (kind, walk_b, shade_b, delay_b, loc_b)
        parsed.append((q_sig, idx, cid, c, kind, walk_min, shade_pct, crowd, price, delay_min, cand_campus, is_infill))

    parsed.sort(key=lambda item: (item[0], item[1]))

    criteria: dict[str, str] = {}
    c2caller: dict[str, str] = {}
    caller2c: dict[str, str] = {}
    option_display: dict[str, str] = {}
    catalog_labels: list[str] = []
    sig_parts: list[str] = []

    for pos, (q_sig, _, cid, c, kind, walk_min, shade_pct, crowd, price, delay_min, cand_campus, is_infill) in enumerate(parsed):
        ckey = f"{kind}_{pos + 1}"
        loc_b = q_sig[4]
        loc_tag = _dest_loc_llm_text(orig_campus, cand_campus, loc_b, is_infill)
        delay_str = f", {delay_min:.1f} min gate/crossing delay" if delay_min >= 0.3 else ", no gate delay"
        criteria[ckey] = (
            f"{kind.replace('_', ' ').title()} — {loc_tag}: {walk_min:.0f} min walk, "
            f"{int(round(shade_pct))}% shaded route, {price} price, {crowd} crowd{delay_str}."
        )
        c2caller[ckey] = cid
        caller2c[cid] = ckey
        name = str(c.get("name") or kind.replace("_", " ").title())
        option_display[cid] = f"{name} ({walk_min:.0f}m, {int(round(shade_pct))}% shade)"
        # Cache-consistent human label (depends strictly on orig_group + q_sig)
        loc_short = _dest_loc_ui_prefix(orig_group, loc_b)
        dist_short = {"near": "nearby", "med": "med walk", "far": "far"}[q_sig[1]]
        shd_short = "shaded" if q_sig[2] == "shd" else "exposed"
        acc_short = ", gate delay" if q_sig[3] == "bar" else ""
        catalog_labels.append(
            f"{loc_short} {kind.replace('_', ' ').title()} ({dist_short}, {shd_short}{acc_short})"
        )
        sig_parts.append(":".join(q_sig))

    cache_key = (
        f"pick_destination|{role_id}|{cclass}|{orig_group}|{s_band}|{intent}|"
        + "|".join(sig_parts)
    )
    origin_hint = (
        "Local/live-work resident with flexible on-foot access."
        if cclass == "loc"
        else "External commuter traveling in from outside the district."
    )
    if orig_campus in ENCLOSED_CAMPUSES:
        campus_note = (
            f" Currently inside {orig_label}. "
            "People strongly prefer dining or taking breaks on their own campus or an immediately adjacent open public plaza/street "
            "rather than leaving through gates or crossing corridors/rail tracks into a separate hospital, university, or tech park, "
            "especially in hot Negev weather."
        )
    else:
        campus_note = f" Currently in {orig_label}."
    instructions = (
        f"Pedestrian: {ARCHETYPE_LABELS[role_id]} ({origin_hint}) — {ARCHETYPE_PROFILES[role_id]}"
        f"{campus_note} "
        f"Intent: {intent.replace('_', ' ')}, urgency: {urg}.{_heat_note(role_id, heat_sensitivity, weather)} "
        "Which destination do you choose?"
    )
    intent_clean = intent.replace("_", " ")
    question_text = f"Planning a {intent_clean} trip. Which venue do you walk to?"
    orig_scene = {"bgu": "BGU Main", "bgn": "BGU North", "sor": "Soroka", "gav": "Gav-Yam", "pub": "District"}.get(orig_group, "District")
    scene_summary = (
        f"{_social_time_label(s_band)} · {ARCHETYPE_LABELS[role_id]} · {orig_scene} · {_commuter_class_label(cclass)}"
    )
    event_summary = (
        f"{weather['clock_str']} · {weather['tag']} · {z_label} · "
        f"{ORIGIN_LABELS[origin_id]} choosing {intent_clean}"
    )
    return PreparedPrompt(
        template="pick_destination",
        tpl_idx=TEMPLATE_TO_IDX["pick_destination"],
        cache_key=cache_key,
        batch_group=batch_group,
        shared_state=shared_state,
        instructions=instructions,
        criteria=criteria,
        canonical_to_caller=c2caller,
        caller_to_canonical=caller2c,
        option_display=option_display,
        catalog_option_labels=catalog_labels,
        question_text=question_text,
        scene_summary=scene_summary,
        event_summary=event_summary,
        weather=weather,
        origin_bucket=origin_id,
    )


def _build_stop_or_continue(
    role_id: str,
    origin_id: str,
    urg: str,
    weather: dict[str, Any],
    shared_state: str,
    batch_group: tuple[str, str, str],
    context: dict[str, Any],
    heat_sensitivity: float | None,
) -> PreparedPrompt:
    need = _clean_key(str(context.get("need", "free_time")))
    poi_kind = _clean_key(str(context.get("poi_kind", "cafe")))
    poi_name = str(context.get("poi_name") or poi_kind.replace("_", " ").title())
    shade_pct = _normalize_shade_pct(context, pct_key="poi_shade_pct", frac_key="shade")
    crowd = _normalize_crowd(context.get("crowd_level", "med"))
    price = _price_bucket(context.get("price_tier", "mid"))
    is_infill = bool(context.get("is_infill", False))
    cclass = commuter_class(origin_id)
    s_band = _social_time_band(weather)
    z_label = ZONE_LABELS.get(batch_group[0], "Innovation District")

    shade_b = "shd" if shade_pct >= 50.0 else "sun"
    place_short = f"{'mixed-use ' if is_infill else ''}{poi_kind.replace('_', ' ')}"
    place_desc = f"{place_short} ({int(round(shade_pct))}% shaded, {crowd} crowd, {price} price)"

    criteria = {
        "keep_walking": "Continue straight toward current destination without stopping.",
        "brief_pause_here": f"Pause 2-4 min in the shade outside the {poi_kind.replace('_', ' ')} to cool down or glance in.",
        "enter_venue": f"Stop and spend time inside/at this {place_desc}.",
    }
    cache_key = (
        f"stop_or_continue|{role_id}|{cclass}|{s_band}|"
        f"{need}|{poi_kind}|{shade_b}|{'new' if is_infill else 'ext'}"
    )
    origin_hint = (
        "Local/live-work resident." if cclass == "loc" else "External commuter."
    )
    instructions = (
        f"Pedestrian: {ARCHETYPE_LABELS[role_id]} ({origin_hint}) — {ARCHETYPE_PROFILES[role_id]} "
        f"Current state: {need.replace('_', ' ')}, urgency: {urg}.{_heat_note(role_id, heat_sensitivity, weather)} "
        f"Passing a {place_desc}. Do you stop or keep walking?"
    )
    opts = FIXED_TEMPLATE_OPTIONS["stop_or_continue"]
    shade_word = "shaded" if shade_b == "shd" else "open"
    place_phrase = place_short if place_short.startswith(shade_word) else f"{shade_word} {place_short}"
    question_text = (
        f"Passing a {place_phrase} while {need.replace('_', ' ')}. Stop or keep walking?"
    )
    scene_summary = (
        f"{_social_time_label(s_band)} · {ARCHETYPE_LABELS[role_id]} · {_commuter_class_label(cclass)}"
    )
    event_summary = (
        f"{weather['clock_str']} · {weather['tag']} · {z_label} · passing {poi_name} ({need.replace('_', ' ')})"
    )
    return PreparedPrompt(
        template="stop_or_continue",
        tpl_idx=TEMPLATE_TO_IDX["stop_or_continue"],
        cache_key=cache_key,
        batch_group=batch_group,
        shared_state=shared_state,
        instructions=instructions,
        criteria=criteria,
        canonical_to_caller={k: k for k in opts},
        caller_to_canonical={k: k for k in opts},
        option_display={
            "keep_walking": "Keep walking",
            "brief_pause_here": f"Brief shaded pause ({poi_name})",
            "enter_venue": f"Enter {poi_name}",
        },
        catalog_option_labels=[
            "Keep walking",
            f"Brief pause at {place_short}",
            f"Enter {place_short}",
        ],
        question_text=question_text,
        scene_summary=scene_summary,
        event_summary=event_summary,
        weather=weather,
        origin_bucket=origin_id,
    )


def _build_social_encounter(
    role_id: str,
    origin_id: str,
    urg: str,
    weather: dict[str, Any],
    shared_state: str,
    batch_group: tuple[str, str, str],
    context: dict[str, Any],
    heat_sensitivity: float | None,
) -> PreparedPrompt:
    other_role = str(context.get("other_role", "bgu_student"))
    if other_role not in ARCHETYPE_LABELS:
        other_role = "district_resident"
    same_comm = context.get("same_community")
    if same_comm is None:
        same_comm = COMMUNITY_GROUP.get(role_id) == COMMUNITY_GROUP.get(other_role)
    same_comm = bool(same_comm)

    space_kind = _clean_key(str(context.get("space_kind", "promenade")))
    shade_pct = _normalize_shade_pct(context, pct_key="space_shade_pct", frac_key="shade")
    crowd = _normalize_crowd(context.get("crowd_level", "med"))
    cclass = commuter_class(origin_id)
    s_band = _social_time_band(weather)
    z_label = ZONE_LABELS.get(batch_group[0], "Innovation District")

    is_day = weather["solar_intensity"] >= 0.08
    is_convivial = space_kind in (
        "promenade",
        "plaza",
        "shaded_plaza",
        "infill_plaza",
        "courtyard",
        "campus_plaza",
    )
    if is_convivial and shade_pct >= 50.0:
        space_quality = "shaded_convivial"
        space_label = "tree-shaded promenade / plaza"
        space_desc = f"comfortable tree-shaded {space_kind.replace('_', ' ')} ({int(round(shade_pct))}% canopy, {crowd} crowd)"
    elif is_convivial:
        space_quality = "exposed_convivial"
        space_label = "open plaza"
        space_desc = f"open {space_kind.replace('_', ' ')} ({int(round(shade_pct))}% shade, {crowd} crowd)"
    elif shade_pct >= 50.0:
        space_quality = "shaded_corridor"
        space_label = "tree-lined walkway"
        space_desc = f"tree-lined walkway ({int(round(shade_pct))}% canopy, {crowd} crowd)"
    else:
        space_quality = "exposed_corridor"
        space_label = "open street corridor"
        exposure = "sun-exposed" if is_day else "open"
        space_desc = f"{exposure} street/corridor ({int(round(shade_pct))}% canopy, {crowd} crowd)"

    relation = "same campus/community" if same_comm else "different district community"
    criteria = {
        "ignore": "Keep moving without acknowledging each other.",
        "quick_hello": "Exchange a brief nod or quick hello while walking past.",
        "stop_and_chat": "Pause together for 3-5 minutes to chat in this space.",
    }
    urg_c = "hi" if urg == "high" else "ok"
    cache_key = (
        f"social_encounter|{role_id}|{cclass}|{urg_c}|{s_band}|"
        f"{other_role}|{space_quality}"
    )
    instructions = (
        f"Pedestrian: {ARCHETYPE_LABELS[role_id]} ({_commuter_class_label(cclass)}, urgency: {urg}) "
        f"crosses paths with a {ARCHETYPE_LABELS[other_role]} ({relation}) in a {space_desc}. "
        "How do you react?"
    )
    opts = FIXED_TEMPLATE_OPTIONS["social_encounter"]
    rel_short = "same community" if same_comm else "cross-community"
    question_text = (
        f"Crossing paths with a {ARCHETYPE_LABELS[other_role]} ({rel_short}) in a {space_label}. How do you react?"
    )
    scene_summary = (
        f"{_social_time_label(s_band)} · {ARCHETYPE_LABELS[role_id]} · {_commuter_class_label(cclass)}"
    )
    event_summary = (
        f"{weather['clock_str']} · {z_label} · {ARCHETYPE_LABELS[role_id]} meets "
        f"{ARCHETYPE_LABELS[other_role]} ({rel_short})"
    )
    return PreparedPrompt(
        template="social_encounter",
        tpl_idx=TEMPLATE_TO_IDX["social_encounter"],
        cache_key=cache_key,
        batch_group=batch_group,
        shared_state=shared_state,
        instructions=instructions,
        criteria=criteria,
        canonical_to_caller={k: k for k in opts},
        caller_to_canonical={k: k for k in opts},
        option_display={
            "ignore": "Pass by",
            "quick_hello": "Quick hello",
            "stop_and_chat": f"Stop & chat with {ARCHETYPE_LABELS[other_role]}",
        },
        catalog_option_labels=[
            "Pass by",
            "Quick hello",
            f"Stop & chat ({ARCHETYPE_LABELS[other_role]})",
        ],
        question_text=question_text,
        scene_summary=scene_summary,
        event_summary=event_summary,
        weather=weather,
        origin_bucket=origin_id,
    )


def _build_barrier_crossing(
    role_id: str,
    origin_id: str,
    urg: str,
    weather: dict[str, Any],
    shared_state: str,
    batch_group: tuple[str, str, str],
    context: dict[str, Any],
    heat_sensitivity: float | None,
) -> PreparedPrompt:
    barrier_kind = _clean_key(str(context.get("barrier_kind", "boulevard_crosswalk")))
    barrier_label = str(context.get("barrier_label") or barrier_kind.replace("_", " ").title())
    wait_min = max(0.0, float(context.get("wait_min", 1.5)))
    detour_min = max(0.5, float(context.get("detour_extra_min", 4.0)))
    cross_shade = _normalize_shade_pct(context, pct_key="crossing_shade_pct", frac_key="shade")
    detour_shade = _normalize_shade_pct(context, pct_key="detour_shade_pct", frac_key="detour_shade")
    crowd = _normalize_crowd(context.get("crowd_level", "med"))
    discretionary = bool(context.get("trip_discretionary", context.get("can_stay_on_side", True)))
    t_band = _thermal_band(weather)
    z_label = ZONE_LABELS.get(batch_group[0], "Innovation District")

    wait_b = _delay_bucket(wait_min)
    detour_b = "easy" if detour_min <= 4.5 else "hard"
    cross_sh_b = "shd" if cross_shade >= 48.0 else "sun"

    criteria = {
        "wait_and_cross": (
            f"Wait ~{wait_min:.1f} min in {int(round(cross_shade))}% shade ({crowd} crowd) and cross here."
        ),
        "detour_other_crossing": (
            f"Walk +{detour_min:.0f} min detour ({int(round(detour_shade))}% shade) to a less obstructed crossing."
        ),
        "stay_on_this_side": (
            "Skip crossing and use an alternative on this side instead."
            if discretionary
            else "Abandon crossing (costly since trip goal is across the barrier)."
        ),
    }
    cache_key = (
        f"barrier_crossing|{role_id}|{t_band}|"
        f"{barrier_kind}|{wait_b}|{detour_b}|{cross_sh_b}|"
        f"{'disc' if discretionary else 'mand'}"
    )
    trip_note = "discretionary break/errand" if discretionary else "mandatory destination across barrier"
    instructions = (
        f"Pedestrian: {ARCHETYPE_LABELS[role_id]} — {ARCHETYPE_PROFILES[role_id]} "
        f"Trip: {trip_note}, urgency: {urg}.{_heat_note(role_id, heat_sensitivity, weather)} "
        f"Approaching a {barrier_kind.replace('_', ' ')} ({wait_min:.1f} min delay, {crowd} crowd). What do you do?"
    )
    opts = FIXED_TEMPLATE_OPTIONS["barrier_crossing"]
    wait_desc = {"0": "short wait", "mod": "~1 min wait", "hi": "long wait"}[wait_b]
    detour_desc = "short detour" if detour_b == "easy" else "long detour"
    b_clean = barrier_kind.replace("_", " ")
    question_text = (
        f"Blocked at {b_clean} ({wait_desc}, {trip_note}). Wait, detour, or stay on this side?"
    )
    scene_summary = f"{_thermal_band_label(t_band)} · {ARCHETYPE_LABELS[role_id]} · {b_clean.title()}"
    event_summary = (
        f"{weather['clock_str']} · {weather['tag']} · {z_label} · at {barrier_label} ({wait_min:.1f}m wait)"
    )
    return PreparedPrompt(
        template="barrier_crossing",
        tpl_idx=TEMPLATE_TO_IDX["barrier_crossing"],
        cache_key=cache_key,
        batch_group=batch_group,
        shared_state=shared_state,
        instructions=instructions,
        criteria=criteria,
        canonical_to_caller={k: k for k in opts},
        caller_to_canonical={k: k for k in opts},
        option_display={
            "wait_and_cross": f"Wait & cross ({wait_min:.1f}m)",
            "detour_other_crossing": f"Detour (+{detour_min:.0f}m)",
            "stay_on_this_side": "Stay on this side",
        },
        catalog_option_labels=[
            f"Wait & cross ({wait_desc})",
            f"Detour to other crossing ({detour_desc})",
            "Stay on this side",
        ],
        question_text=question_text,
        scene_summary=scene_summary,
        event_summary=event_summary,
        weather=weather,
        origin_bucket=origin_id,
    )


def _build_evening_stay_or_commute(
    role_id: str,
    origin_id: str,
    urg: str,
    weather: dict[str, Any],
    shared_state: str,
    batch_group: tuple[str, str, str],
    context: dict[str, Any],
    heat_sensitivity: float | None,
) -> PreparedPrompt:
    """Template 5: Post-work / evening stay-in-district vs commute-home decision.

    Explicitly keys on full 4-bucket `origin_bucket` so H2O-Lightning-4B contrasts
    Center-of-Israel train commuters (55-75m rail home) and Greater Beer Sheva car/bus
    commuters against Neighborhood B walkers and S3 district live-work residents!
    """
    commute_min = float(context.get("commute_min_home", DEFAULT_COMMUTE_MIN[origin_id]))
    has_kinder = bool(context.get("has_kindergarten_pickup", False))
    local_dining = int(context.get("local_dining_count", 3))
    local_errands = int(context.get("local_errand_count", 2))
    has_infill_hub = bool(context.get("has_infill_hub", False))
    delay_min = max(0.0, float(context.get("crossing_delay_min", 0.0)))
    social_invite = bool(context.get("social_invite", False))
    z_label = ZONE_LABELS.get(batch_group[0], "Innovation District")

    # Quantized amenity & barrier buckets
    if has_infill_hub:
        amen_tier = "rich_infill"
        dining_desc = "lively new mixed-use restaurants, cafes, and shaded plazas 3-5 min away on foot"
        errand_desc = "on-site supermarket, shops" + (" and kindergarten pickup" if has_kinder else "") + " right in the district"
    elif local_dining >= 3:
        amen_tier = "mod"
        dining_desc = "several campus/promenade cafes and restaurants nearby"
        errand_desc = "nearby neighborhood shops/supermarket" + (" and kindergarten pickup" if has_kinder else "")
    else:
        amen_tier = "sparse"
        dining_desc = "limited dining options nearby; most venues require crossing perimeter barriers"
        errand_desc = "few open errand venues inside the campus" + (" (kindergarten pickup needed)" if has_kinder else "")

    delay_b = "bar" if delay_min >= 0.4 else "open"
    delay_note = f" ({delay_min:.1f} min crossing delay)" if delay_b == "bar" else " (open walkable access)"

    # Home departure label tailored by origin_bucket
    home_desc_map = {
        "center_israel_train": f"Head straight to Beer-Sheva North Station to catch the train home (~{commute_min:.0f} min regional rail ride).",
        "greater_beersheba_commuter": f"Head directly out to car/bus exit for the ~{commute_min:.0f} min commute home across Greater Beer Sheva.",
        "adjacent_neighborhood_b": f"Walk ~{commute_min:.0f} min straight home to adjacent Neighborhood B.",
        "district_live_work": f"Walk ~{commute_min:.0f} min directly home to your residence inside the district.",
    }
    home_short_map = {
        "center_israel_train": f"Catch train home (~{commute_min:.0f}m rail)",
        "greater_beersheba_commuter": f"Commute home (~{commute_min:.0f}m car/bus)",
        "adjacent_neighborhood_b": f"Walk home to Neighborhood B (~{commute_min:.0f}m)",
        "district_live_work": f"Walk straight home (~{commute_min:.0f}m inside district)",
    }

    criteria = {
        "commute_home_now": home_desc_map[origin_id],
        "stay_for_dinner_or_cafe": (
            f"Stay in the Innovation District for evening dinner, coffee, or socializing: {dining_desc}{delay_note}."
            + (" Colleagues/friends are staying nearby." if social_invite else "")
        ),
        "local_errand_or_pickup": (
            f"Run a local district errand before heading home: {errand_desc}{delay_note}."
            if (local_errands > 0 or has_kinder)
            else "Detour for a quick local errand before leaving (limited options nearby)."
        ),
    }

    eve_phase = "late_eve" if weather["hour"] >= 19.5 else "post_work"
    cache_key = (
        f"evening_stay_or_commute|{role_id}|{origin_id}|{eve_phase}|"
        f"{amen_tier}|{'kinder' if has_kinder else 'nok'}|{delay_b}|{'inv' if social_invite else 'solo'}"
    )
    instructions = (
        f"Pedestrian: {ARCHETYPE_LABELS[role_id]} — {ARCHETYPE_PROFILES[role_id]} "
        f"Origin: {ORIGIN_LABELS[origin_id]} — {ORIGIN_PROFILES[origin_id]} "
        f"Workday/shift is wrapping up (urgency: {urg}). "
        "Do you head home now, stay for dinner/cafe in the district, or do a local errand/pickup?"
    )
    opts = FIXED_TEMPLATE_OPTIONS["evening_stay_or_commute"]
    phase_label = "Evening (19:30+)" if eve_phase == "late_eve" else "End of workday (16:30-19:30)"
    kinder_note = " with kindergarten pickup" if has_kinder else ""
    question_text = (
        f"{phase_label} as {ORIGIN_LABELS[origin_id]}{kinder_note}. "
        "Head home now, stay for evening dinner/cafe, or run a local errand?"
    )
    scene_summary = (
        f"{phase_label} · 26-30°C evening · {ARCHETYPE_LABELS[role_id]} · {ORIGIN_LABELS[origin_id]}"
    )
    event_summary = (
        f"{weather['clock_str']} · {weather['tag']} · {z_label} · "
        f"{ORIGIN_LABELS[origin_id]} post-work stay vs. commute"
    )
    errand_label = "Kindergarten pickup & local errand" if has_kinder else "Local supermarket / shop errand"
    stay_label = (
        "Stay for dinner / cafe (mixed-use hub)"
        if has_infill_hub
        else "Stay for dinner / cafe in district"
    )
    return PreparedPrompt(
        template="evening_stay_or_commute",
        tpl_idx=TEMPLATE_TO_IDX["evening_stay_or_commute"],
        cache_key=cache_key,
        batch_group=batch_group,
        shared_state=shared_state,
        instructions=instructions,
        criteria=criteria,
        canonical_to_caller={k: k for k in opts},
        caller_to_canonical={k: k for k in opts},
        option_display={
            "commute_home_now": home_short_map[origin_id],
            "stay_for_dinner_or_cafe": stay_label,
            "local_errand_or_pickup": errand_label,
        },
        catalog_option_labels=[
            home_short_map[origin_id],
            stay_label,
            errand_label,
        ],
        question_text=question_text,
        scene_summary=scene_summary,
        event_summary=event_summary,
        weather=weather,
        origin_bucket=origin_id,
    )


def build_campus_barrier_checker(world: dict):
    """Build a fast predicate(src_campus, dst_campus) -> bool from active world barriers."""
    active_ids = {str(b.get("id", "")) for b in world.get("barriers", ()) if b.get("active")}
    bgu_south_g = "bar_bgu_south_fence" in active_ids
    bgu_other_g = "bar_bgu_perimeter_other" in active_ids
    sor_north_g = "bar_soroka_north_fence" in active_ids
    sor_other_g = "bar_soroka_perimeter_other" in active_ids
    gav_g = "bar_gavyam_fence" in active_ids

    def is_gated(src_c: str, dst_c: str) -> bool:
        if src_c == dst_c:
            return False
        pair = (src_c, dst_c)
        if pair == ("bgu_main", "promenade") or pair == ("promenade", "bgu_main"):
            return bgu_south_g
        if pair == ("soroka", "promenade") or pair == ("promenade", "soroka"):
            return sor_north_g
        if pair == ("bgu_main", "soroka") or pair == ("soroka", "bgu_main"):
            return bgu_south_g or sor_north_g
        src_g = (
            (src_c == "bgu_main" and bgu_other_g)
            or (src_c == "soroka" and sor_other_g)
            or (src_c == "gavyam" and gav_g)
        )
        dst_g = (
            (dst_c == "bgu_main" and bgu_other_g)
            or (dst_c == "soroka" and sor_other_g)
            or (dst_c == "gavyam" and gav_g)
        )
        return src_g or dst_g

    return is_gated
