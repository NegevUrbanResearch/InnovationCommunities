"""High-throughput batched DecisionEngine for Beer Sheva Innovation District ABM (v2.0).

Supports:
- `--engine h2o`: Concurrent multi-question batched calls against H2O-Lightning-4B
  (`POST http://127.0.0.1:8742/v1/systemone`), sharing diurnal KV-cache prefixes
  (up to 10 questions/POST x 12 concurrent threads).
- `--engine mock`: Fast deterministic behavioral heuristic fallback strictly for
  local offline unit/smoke tests (returns non-degenerate softmax distributions).

v2.0 capabilities aligned with `SCHEMA.md` (v2.0):
- Commute-origin aware (`origin_bucket`: `center_israel_train`,
  `greater_beersheba_commuter`, `adjacent_neighborhood_b`, `district_live_work`)
  across all 6 templates including `evening_stay_or_commute`.
- Deduplicated `decision_catalog` (`cat_idx` 0..K-1) + clean conversation fields
  (`question_text`, `scene_summary`, `option_labels`, `chosen_idx`, `cat_idx`)
  for full per-agent chronological `agent_conversations` in the floating UI window.
- Tradeoff-level probability distribution caching + CRN stochastic sampling.
- Strict `calls.jsonl` v2.0 logging + `h2o_telemetry` + balanced `decision_events`.
"""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
import math
import statistics
import threading
import time
import urllib.parse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

try:
    from . import templates as tpl
except ImportError:
    import templates as tpl


DEFAULT_ENDPOINT = "http://127.0.0.1:8742/v1/systemone"
DEFAULT_MODEL_NAME = "h2oai/h2o-lightning-4b"


@dataclass(slots=True)
class DecisionRequest:
    """Single Tier-1 pedestrian decision request passed into DecisionEngine."""

    template: str
    pid: int
    role: str
    sim_t: float
    zone: str
    x: float
    y: float
    context: dict[str, Any] = field(default_factory=dict)
    urgency: Any = "med"
    heat_sensitivity: float | None = None
    origin_bucket: str = "greater_beersheba_commuter"
    req_id: Any = None
    rng: Any = None


class DecisionResult:
    """Lightweight slots-backed stochastic decision result (zero dict churn on cache hits).

    Exposes every v2 attribute (`chosen`, `chosen_idx`, `cat_idx`, `tpl_idx`,
    `probabilities`, `prob_list`, `option_keys`, `option_labels`,
    `option_label_list`, `question_text`, `scene_summary`, `summary`,
    `cached`, `latency_ms`, `model`, `probability_source`, `cache_key`,
    `catalog_key`, `call_id`, `confidence`, `argmax_choice`) with lazy
    materialization of rarely-read dicts on 1M+ cache hits.
    """

    __slots__ = (
        "req_id",
        "template",
        "tpl_idx",
        "chosen",
        "chosen_idx",
        "cached",
        "latency_ms",
        "cat_idx",
        "confidence",
        "argmax_choice",
        "_entry",
        "_caller_keys",
        "_probabilities",
        "_option_labels",
        "_option_label_list",
        "_summary",
    )

    def __init__(
        self,
        *,
        req_id: Any,
        template: str,
        tpl_idx: int,
        chosen: str,
        chosen_idx: int,
        cached: bool,
        latency_ms: float,
        cat_idx: int,
        confidence: float,
        argmax_choice: str,
        entry: "_CacheEntry",
        caller_keys: tuple[str, ...] | None = None,
        probabilities: dict[str, float] | None = None,
        option_labels: dict[str, str] | None = None,
        option_label_list: list[str] | None = None,
        summary: str | None = None,
    ) -> None:
        self.req_id = req_id
        self.template = template
        self.tpl_idx = tpl_idx
        self.chosen = chosen
        self.chosen_idx = chosen_idx
        self.cached = cached
        self.latency_ms = latency_ms
        self.cat_idx = cat_idx
        self.confidence = confidence
        self.argmax_choice = argmax_choice
        self._entry = entry
        self._caller_keys = caller_keys
        self._probabilities = probabilities
        self._option_labels = option_labels
        self._option_label_list = option_label_list
        self._summary = summary

    @property
    def option_keys(self) -> list[str]:
        return list(self._caller_keys if self._caller_keys is not None else self._entry.canonical_keys)

    @property
    def prob_list(self) -> list[float]:
        return list(self._entry.prob_tuple)

    @property
    def probabilities(self) -> dict[str, float]:
        if self._probabilities is None:
            if self._caller_keys is None:
                self._probabilities = self._entry.fixed_probs_dict
            else:
                self._probabilities = dict(zip(self._caller_keys, self._entry.prob_tuple))
        return self._probabilities

    @property
    def option_labels(self) -> dict[str, str]:
        if self._option_labels is None:
            if self._caller_keys is None:
                self._option_labels = self._entry.fixed_labels_dict
            else:
                self._option_labels = dict(zip(self._caller_keys, self._entry.catalog_labels_tuple))
        return self._option_labels

    @property
    def option_label_list(self) -> list[str]:
        if self._option_label_list is None:
            return list(self._entry.catalog_labels_tuple)
        return self._option_label_list

    @property
    def question_text(self) -> str:
        return self._entry.question_text

    @property
    def scene_summary(self) -> str:
        return self._entry.scene_summary

    @property
    def summary(self) -> str:
        return self._summary if self._summary is not None else self._entry.scene_summary

    @property
    def model(self) -> str:
        return self._entry.model

    @property
    def probability_source(self) -> str:
        return self._entry.probability_source

    @property
    def cache_key(self) -> str:
        return self._entry.cache_key

    @property
    def catalog_key(self) -> str:
        return self._entry.cache_key

    @property
    def call_id(self) -> str | None:
        return self._entry.source_call_id


def _coerce_request(item: DecisionRequest | dict[str, Any], default_idx: int) -> DecisionRequest:
    if isinstance(item, DecisionRequest):
        if item.req_id is None:
            item.req_id = default_idx
        if item.origin_bucket not in tpl._VALID_ORIGINS:
            item.origin_bucket = tpl.normalize_origin_bucket(item.origin_bucket)
        return item
    return DecisionRequest(
        template=str(item["template"]),
        pid=int(item["pid"]),
        role=str(item["role"]),
        sim_t=float(item["sim_t"]),
        zone=str(item.get("zone", "district_surround")),
        x=float(item.get("x", 0.0)),
        y=float(item.get("y", 0.0)),
        context=dict(item.get("context") or {}),
        urgency=item.get("urgency", "med"),
        heat_sensitivity=item.get("heat_sensitivity"),
        origin_bucket=tpl.normalize_origin_bucket(item.get("origin_bucket", "greater_beersheba_commuter")),
        req_id=item.get("req_id", default_idx),
        rng=item.get("rng"),
    )


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (p / 100.0)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(ordered[lo], 3)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo), 3)


_MASK64 = 0xFFFFFFFFFFFFFFFF
_INV_2_53 = 1.0 / float(1 << 53)


def _crn_uniform_fast(seed: int, pid: int, sim_t_int: int, tpl_idx: int, seq: int) -> float:
    """Fast SplitMix64 CRN uniform [0, 1) draw (zero string/hashlib allocation)."""
    z = (
        (seed * 0x9E3779B97F4A7C15)
        ^ (pid * 0xBF58476D1CE4E5B9)
        ^ (sim_t_int * 0x94D049BB133111EB)
        ^ (tpl_idx * 0xD6E8FEB86659FD93)
        ^ (seq * 0xA0761D6478BD642F)
    ) & _MASK64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK64
    z = z ^ (z >> 31)
    return (z >> 11) * _INV_2_53


def _sample_cdf(
    cdf: tuple[float, ...],
    seed: int,
    pid: int,
    sim_t_int: int,
    tpl_idx: int,
    seq: int,
    rng: Any = None,
) -> int:
    """Fast O(k) stochastic index sample from precomputed CDF tuple."""
    if rng is not None:
        if hasattr(rng, "random"):
            u = float(rng.random())
        elif hasattr(rng, "uniform"):
            u = float(rng.uniform(0.0, 1.0))
        else:
            u = _crn_uniform_fast(seed, pid, sim_t_int, tpl_idx, seq)
    else:
        u = _crn_uniform_fast(seed, pid, sim_t_int, tpl_idx, seq)

    n = len(cdf)
    for i in range(n - 1):
        if u <= cdf[i]:
            return i
    return n - 1


def _build_cdf(probs: tuple[float, ...]) -> tuple[float, ...]:
    acc = 0.0
    out = []
    for p in probs:
        acc += p
        out.append(acc)
    if out:
        out[-1] = 1.0
    return tuple(out)


def _normalize_probs(raw_probs: dict[str, Any], expected_keys: Iterable[str]) -> dict[str, float]:
    keys = list(expected_keys)
    cleaned = {}
    for k in keys:
        try:
            v = float(raw_probs.get(k, 0.0))
        except (TypeError, ValueError):
            v = 0.0
        cleaned[k] = max(0.0, v) if math.isfinite(v) else 0.0
    total = sum(cleaned.values())
    if total <= 0.0:
        u = 1.0 / max(1, len(keys))
        return {k: u for k in keys}
    return {k: cleaned[k] / total for k in keys}


def _round_prob_list(values: list[float], decimals: int = 4) -> list[float]:
    if not values:
        return []
    rounded = [round(max(0.0, float(v)), decimals) for v in values]
    diff = round(1.0 - sum(rounded), decimals)
    if abs(diff) > 0:
        best_i = max(range(len(rounded)), key=lambda i: rounded[i])
        rounded[best_i] = round(max(0.0, rounded[best_i] + diff), decimals)
    return rounded


def _softmax(scores: dict[str, float], temperature: float = 1.0) -> dict[str, float]:
    keys = list(scores.keys())
    if not keys:
        return {}
    inv_t = 1.0 / max(temperature, 1e-6)
    max_s = max(scores[k] for k in keys)
    exps = {k: math.exp(max(-40.0, min(40.0, (scores[k] - max_s) * inv_t))) for k in keys}
    total = sum(exps.values())
    return {k: exps[k] / total for k in keys}


# ---------------------------------------------------------------------------
# Fast behavioral heuristic fallback (ONLY used under --engine mock)
# ---------------------------------------------------------------------------

PICK_DESTINATION_TEMPERATURE = 0.90


def destination_score(
    *,
    role: str,
    origin_bucket: str,
    intent: str,
    orig_campus: str,
    origin_gated: bool,
    cand: dict,
    urgency: str,
    heat_sensitivity: float,
    shade_val: float,
) -> float:
    """Behavioral utility of one pick_destination candidate (mock engine; softmax at
    PICK_DESTINATION_TEMPERATURE). Shared with population.py, which uses it to choose
    off-site break venues with the same destination-choice model."""
    c = cand
    hs = heat_sensitivity
    urg_mult = {"low": 0.5, "med": 1.0, "high": 1.8}[urgency]
    cclass = tpl.commuter_class(origin_bucket)
    walk_min = float(c.get("walk_min", float(c.get("distance_m", 350.0)) / 75.0))
    shade_pct = tpl._normalize_shade_pct(c) / 100.0
    delay_min = float(c.get("crossing_delay_min", 0.0))
    crowd = tpl._normalize_crowd(c.get("crowd_level", "med"))
    price = tpl._price_bucket(c.get("price_tier", "mid"))
    is_infill = bool(c.get("is_infill", False))
    kind = str(c.get("kind", "cafe")).lower()
    cand_campus = str(
        c.get("campus") or tpl.resolve_campus_area(str(c.get("zone", "district_surround")), is_infill=is_infill)
    )
    loc_b = tpl.classify_dest_campus_relation(
        orig_campus,
        origin_gated,
        cand_campus,
        is_infill=is_infill,
        crosses_rail=bool(c.get("crosses_rail", False)),
        crosses_gate=bool(c.get("crosses_gate", False)),
        target_gated=bool(c.get("target_gated", False)),
        delay_min=delay_min,
    )

    price_pen = 0.0
    if role == "bgu_student":
        price_pen = {"low": -0.35, "mid": 0.05, "high": 0.85}[price]
    elif role == "gavyam_worker":
        price_pen = {"low": 0.15, "mid": -0.25, "high": -0.05}[price]
    elif role == "soroka_visitor":
        price_pen = {"low": -0.1, "mid": 0.0, "high": 0.45}[price]

    campus_adj = {
        "same": 0.85,
        "prom": 0.55,
        "hub": 0.45,
        "str": 0.05,
        "hub_r": -0.25,
        "str_g": -0.75,
        "x_camp": -0.65,
        "x_bgn": -0.85 - 0.55 * shade_val,
        "x_rail": -1.05 - 0.65 * shade_val,
        "x_blvd": -1.35,
        "x_hosp": -2.40,
        "x_camp_g": -2.10,
        "x_bgn_g": -2.20 - 0.55 * shade_val,
        "x_rail_g": -2.45 - 0.65 * shade_val,
        "x_hosp_g": -3.20,
    }.get(loc_b, 0.0)

    appeal = campus_adj
    if is_infill:
        appeal += 0.55 if cclass == "loc" else 0.35
    if intent in ("evening_leisure", "dinner") and kind in ("restaurant", "cafe", "shaded_plaza"):
        appeal += 0.40 if cclass == "loc" else 0.25
    if intent == "coffee" and kind == "cafe":
        appeal += 0.35
    if intent == "rest" and kind == "shaded_plaza":
        appeal += 0.55

    crowd_pen = {"low": 0.0, "med": 0.15, "high": 0.65}[crowd]
    time_w = 0.24 * urg_mult * (1.3 if role == "soroka_staff" else (1.15 if cclass == "ext" else 0.90))
    delay_w = 0.95 * (1.4 if role in ("soroka_staff", "soroka_visitor") else 1.0)
    shade_w = 1.9 * shade_val * hs
    return (
        appeal
        - time_w * walk_min
        - delay_w * delay_min
        + shade_w * shade_pct
        - crowd_pen
        - price_pen
    )


def _mock_probabilities(req: DecisionRequest, prep: tpl.PreparedPrompt) -> dict[str, float]:
    """Compute realistic behavioral softmax probabilities over canonical keys."""
    weather = prep.weather
    shade_val = weather["shade_value"]
    role = req.role if req.role in tpl.DEFAULT_HEAT_SENSITIVITY else "district_resident"
    origin = prep.origin_bucket
    cclass = tpl.commuter_class(origin)
    hs = tpl.DEFAULT_HEAT_SENSITIVITY[role] if req.heat_sensitivity is None else float(req.heat_sensitivity)
    urg = tpl._normalize_urgency(req.urgency)
    urg_mult = {"low": 0.5, "med": 1.0, "high": 1.8}[urg]
    ctx = req.context

    if req.template == "pick_route":
        routes_by_id = {str(r.get("id", f"route_{i+1}")): r for i, r in enumerate(ctx.get("routes") or [])}
        scores: dict[str, float] = {}
        for ckey, caller_id in prep.canonical_to_caller.items():
            r = routes_by_id.get(caller_id, {})
            walk_min = float(r.get("walk_min", 5.0))
            shade_pct = tpl._normalize_shade_pct(r) / 100.0
            delay_min = float(r.get("crossing_delay_min", 0.0))
            crowd = tpl._normalize_crowd(r.get("crowd_level", "med"))
            crowd_pen = {"low": 0.0, "med": 0.25, "high": 0.85}[crowd]
            is_prom = bool(r.get("is_promenade", False))
            time_w = 0.28 * urg_mult * (1.2 if role in ("gavyam_worker", "soroka_staff") else 1.0)
            shade_w = 2.6 * shade_val * hs + (0.35 if is_prom else 0.0)
            delay_w = 0.75 * urg_mult * (1.35 if role in ("soroka_staff", "soroka_visitor") else 1.0)
            scores[ckey] = -time_w * walk_min - delay_w * delay_min + shade_w * shade_pct - crowd_pen
        return _softmax(scores, temperature=0.85)

    if req.template == "pick_destination":
        cands_by_id = {str(c.get("id", f"poi_{i+1}")): c for i, c in enumerate(ctx.get("candidates") or [])}
        intent = str(ctx.get("intent", "lunch")).lower()
        orig_campus = str(ctx.get("origin_campus") or tpl.resolve_campus_area(req.zone))
        origin_gated = bool(ctx.get("origin_gated", False))
        scores = {}
        for ckey, caller_id in prep.canonical_to_caller.items():
            scores[ckey] = destination_score(
                role=role,
                origin_bucket=origin,
                intent=intent,
                orig_campus=orig_campus,
                origin_gated=origin_gated,
                cand=cands_by_id.get(caller_id, {}),
                urgency=urg,
                heat_sensitivity=hs,
                shade_val=shade_val,
            )
        return _softmax(scores, temperature=PICK_DESTINATION_TEMPERATURE)

    if req.template == "stop_or_continue":
        need = str(ctx.get("need", "free_time")).lower()
        shade_pct = tpl._normalize_shade_pct(ctx, pct_key="poi_shade_pct", frac_key="shade") / 100.0
        crowd = tpl._normalize_crowd(ctx.get("crowd_level", "med"))
        is_infill = bool(ctx.get("is_infill", False))
        poi_kind = str(ctx.get("poi_kind", "cafe")).lower()

        need_boost = {
            "hungry": 0.9,
            "coffee": 0.75,
            "hot": 0.65 + 0.8 * shade_val * hs,
            "tired": 0.75,
            "errand": 0.85,
            "free_time": 0.55,
        }.get(need, 0.4)
        local_bonus = 0.32 if cclass == "loc" else -0.10
        walk_score = 0.75 * urg_mult + (0.45 if crowd == "high" else 0.0) - local_bonus * 0.5
        pause_score = 0.15 + 1.15 * shade_pct * shade_val * hs + (0.4 if need in ("hot", "tired") else 0.0)
        enter_score = (
            need_boost
            + local_bonus
            + (0.45 if is_infill else 0.0)
            + (0.35 if poi_kind in ("cafe", "restaurant", "shaded_plaza") else 0.1)
            + 0.45 * shade_pct * shade_val
            - 0.55 * urg_mult
        )
        return _softmax(
            {"keep_walking": walk_score, "brief_pause_here": pause_score, "enter_venue": enter_score},
            temperature=0.85,
        )

    if req.template == "social_encounter":
        other_role = str(ctx.get("other_role", "bgu_student"))
        same_comm = ctx.get("same_community")
        if same_comm is None:
            same_comm = tpl.COMMUNITY_GROUP.get(role) == tpl.COMMUNITY_GROUP.get(other_role)
        space_kind = str(ctx.get("space_kind", "promenade")).lower()
        shade_pct = tpl._normalize_shade_pct(ctx, pct_key="space_shade_pct", frac_key="shade") / 100.0
        is_convivial = space_kind in ("promenade", "plaza", "shaded_plaza", "infill_plaza", "courtyard")
        evening_boost = 0.55 if 18.0 <= weather["hour"] <= 23.0 else 0.0
        comfort = (0.75 if is_convivial else -0.15) + (1.1 * shade_pct - 0.55) * shade_val
        local_social = 0.30 if cclass == "loc" else -0.05

        social_trait = {
            "bgu_student": 0.45,
            "district_resident": 0.40,
            "bgu_faculty": 0.25,
            "gavyam_worker": 0.20,
            "soroka_visitor": 0.10,
            "soroka_staff": 0.05,
        }.get(role, 0.2)

        ignore_s = 0.65 * urg_mult + (0.35 if not same_comm else -0.15) - 0.5 * comfort - local_social * 0.5
        hello_s = 0.45 + (0.35 if same_comm else 0.15) + 0.2 * comfort + social_trait
        chat_s = (
            -0.35
            + local_social
            + (0.45 if same_comm else 0.10)
            + 0.85 * comfort
            + evening_boost
            + social_trait
            - 0.75 * urg_mult
        )
        return _softmax({"ignore": ignore_s, "quick_hello": hello_s, "stop_and_chat": chat_s}, temperature=0.90)

    if req.template == "barrier_crossing":
        wait_min = float(ctx.get("wait_min", 1.5))
        detour_min = float(ctx.get("detour_extra_min", 4.0))
        cross_shade = tpl._normalize_shade_pct(ctx, pct_key="crossing_shade_pct", frac_key="shade") / 100.0
        detour_shade = tpl._normalize_shade_pct(ctx, pct_key="detour_shade_pct", frac_key="detour_shade") / 100.0
        discretionary = bool(ctx.get("trip_discretionary", ctx.get("can_stay_on_side", True)))

        wait_s = 1.2 - 0.55 * wait_min * (1.0 + 0.8 * (1.0 - cross_shade) * shade_val * hs)
        detour_s = 0.5 - 0.24 * detour_min * urg_mult + 0.9 * detour_shade * shade_val * hs
        if discretionary:
            stay_s = 0.25 + 0.42 * wait_min + 0.65 * (1.0 - cross_shade) * shade_val * hs - 0.2 * urg_mult
        else:
            stay_s = -2.2 + 0.15 * wait_min
        return _softmax(
            {"wait_and_cross": wait_s, "detour_other_crossing": detour_s, "stay_on_this_side": stay_s},
            temperature=0.85,
        )

    # evening_stay_or_commute
    has_kinder = bool(ctx.get("has_kindergarten_pickup", False))
    has_infill = bool(ctx.get("has_infill_hub", False))
    local_dining = int(ctx.get("local_dining_count", 3))
    delay_min = float(ctx.get("crossing_delay_min", 0.0))
    social_invite = bool(ctx.get("social_invite", False))

    home_pull = {
        "center_israel_train": 1.15,
        "greater_beersheba_commuter": 0.80,
        "adjacent_neighborhood_b": 0.15,
        "district_live_work": -0.55,
    }[origin]
    infill_pull = 0.75 if has_infill else (0.20 if local_dining >= 3 else -0.25)
    barrier_pen = 0.40 * min(delay_min, 2.5)
    invite_pull = 0.40 if social_invite else 0.0

    home_s = home_pull + 0.35 * urg_mult + 0.20 * barrier_pen
    stay_s = 0.30 + infill_pull + invite_pull - barrier_pen - (0.30 if urg == "high" else 0.0)
    errand_s = (
        -0.10
        + (1.10 if has_kinder else 0.0)
        + (0.55 if origin == "district_live_work" else (0.20 if origin == "adjacent_neighborhood_b" else -0.25))
        + (0.40 if has_infill else -0.20)
        - 0.30 * barrier_pen
    )
    return _softmax(
        {
            "commute_home_now": home_s,
            "stay_for_dinner_or_cafe": stay_s,
            "local_errand_or_pickup": errand_s,
        },
        temperature=0.95,
    )


# ---------------------------------------------------------------------------
# Thread-local keep-alive HTTP client for H2O-Lightning-4B shim
# ---------------------------------------------------------------------------

class _HTTPClientPool:
    """Pure-stdlib persistent HTTP/1.1 connection per worker thread."""

    def __init__(self, endpoint: str, timeout_s: float = 90.0) -> None:
        parsed = urllib.parse.urlparse(endpoint)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"Unsupported endpoint URL: {endpoint!r}")
        self.scheme = parsed.scheme
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or (443 if self.scheme == "https" else 80)
        self.path = parsed.path or "/v1/systemone"
        if parsed.query:
            self.path = f"{self.path}?{parsed.query}"
        self.timeout_s = timeout_s
        self._local = threading.local()
        self._lock = threading.Lock()
        self._connections: list[http.client.HTTPConnection] = []

    def _get_conn(self) -> http.client.HTTPConnection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            if self.scheme == "https":
                conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout_s)
            else:
                conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout_s)
            self._local.conn = conn
            with self._lock:
                self._connections.append(conn)
        return conn

    def _reset_conn(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None

    def post_json(self, payload: dict[str, Any], retries: int = 3) -> tuple[dict[str, Any], float]:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Connection": "keep-alive",
        }
        last_err: Exception | None = None
        for attempt in range(retries):
            start = time.perf_counter()
            try:
                conn = self._get_conn()
                conn.request("POST", self.path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                if resp.status != 200:
                    raise RuntimeError(
                        f"HTTP {resp.status} from {self.host}:{self.port}{self.path}: "
                        f"{raw[:300].decode('utf-8', errors='replace')}"
                    )
                return json.loads(raw), elapsed_ms
            except Exception as exc:
                last_err = exc
                self._reset_conn()
                if attempt + 1 < retries:
                    time.sleep(0.15 * (2.5 ** attempt))
        raise RuntimeError(f"H2O API call failed after {retries} attempts: {last_err}") from last_err

    def close(self) -> None:
        with self._lock:
            for conn in self._connections:
                try:
                    conn.close()
                except Exception:
                    pass
            self._connections.clear()


# ---------------------------------------------------------------------------
# DecisionEngine
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class _CacheEntry:
    cache_key: str
    canonical_keys: tuple[str, ...]
    prob_tuple: tuple[float, ...]
    cdf: tuple[float, ...]
    argmax_idx: int
    confidence: float
    fixed_probs_dict: dict[str, float]
    fixed_labels_dict: dict[str, str]
    catalog_labels_tuple: tuple[str, ...]
    question_text: str
    scene_summary: str
    source_call_id: str | None
    model: str
    probability_source: str
    latency_ms: float
    cat_idx: int


def _make_cache_entry(
    *,
    prep: tpl.PreparedPrompt,
    canonical_keys: list[str],
    probs: dict[str, float],
    source_call_id: str | None,
    model: str,
    probability_source: str,
    latency_ms: float,
    cat_idx: int,
) -> _CacheEntry:
    ck_tuple = tuple(canonical_keys)
    prob_tuple = tuple(probs[k] for k in ck_tuple)
    cdf = _build_cdf(prob_tuple)
    argmax_idx = max(range(len(prob_tuple)), key=lambda i: prob_tuple[i])
    confidence = round(prob_tuple[argmax_idx], 4)
    cat_labels = tuple(prep.catalog_option_labels)
    return _CacheEntry(
        cache_key=prep.cache_key,
        canonical_keys=ck_tuple,
        prob_tuple=prob_tuple,
        cdf=cdf,
        argmax_idx=argmax_idx,
        confidence=confidence,
        fixed_probs_dict=dict(zip(ck_tuple, prob_tuple)),
        fixed_labels_dict=dict(zip(ck_tuple, cat_labels)),
        catalog_labels_tuple=cat_labels,
        question_text=prep.question_text,
        scene_summary=prep.scene_summary,
        source_call_id=source_call_id,
        model=model,
        probability_source=probability_source,
        latency_ms=latency_ms,
        cat_idx=cat_idx,
    )


class DecisionEngine:
    """Batched, tradeoff-cached stochastic decision engine for BGU District ABM (v2.0 / V4-scale)."""

    def __init__(
        self,
        engine: str = "mock",
        endpoint: str = DEFAULT_ENDPOINT,
        scenario_id: str = "baseline",
        calls_log_path: str | Path | None = None,
        seed: int = 42,
        max_batch_size: int = 10,
        max_concurrency: int = 12,
        timeout_s: float = 90.0,
        allow_fallback: bool = False,
        max_replay_events: int = 700,
    ) -> None:
        if engine not in ("h2o", "mock"):
            raise ValueError(f"engine must be 'h2o' or 'mock', got {engine!r}")
        self.engine = engine
        self.endpoint = endpoint
        self.scenario_id = scenario_id
        self.seed = int(seed)
        self.max_batch_size = max(1, int(max_batch_size))
        self.max_concurrency = max(1, int(max_concurrency))
        self.allow_fallback = bool(allow_fallback)
        self.max_replay_events = max(50, int(max_replay_events))

        self._cache: dict[str, _CacheEntry] = {}
        self._catalog: list[dict[str, Any]] = []
        self._trivial_entries: dict[str, _CacheEntry] = {}
        self._agent_seq: dict[int, int] = {}
        self._call_counter = 0
        self._batch_counter = 0
        self._event_counter = 0

        # Telemetry
        self.live_api_calls = 0
        self.batched_http_requests = 0
        self.cache_hits = 0
        self.cache_misses = 0
        self.fallback_calls = 0
        self.trivial_decisions = 0
        self.decisions_by_template: dict[str, int] = {t: 0 for t in tpl.TEMPLATES}
        self.per_decision_latencies_ms: list[float] = []
        self.batch_latencies_ms: list[float] = []
        self._stochastic_total = 0
        self._argmax_matches = 0
        self._seen_models: Counter[str] = Counter()
        self._seen_prob_sources: Counter[str] = Counter()

        # Recorded events for replay viewer (Algorithm R bounded reservoir -> O(1) skip on 1M hits)
        self._live_events: list[dict[str, Any]] = []
        self._cached_events_by_hour: list[list[dict[str, Any]]] = [[] for _ in range(24)]
        self._cached_seen_by_hour: list[int] = [0] * 24

        # Output log file for calls.jsonl
        self._calls_path = Path(calls_log_path) if calls_log_path is not None else None
        self._calls_fh = None
        if self._calls_path is not None:
            self._calls_path.parent.mkdir(parents=True, exist_ok=True)
            self._calls_fh = self._calls_path.open("w", encoding="utf-8")

        self._http_pool = _HTTPClientPool(endpoint, timeout_s=timeout_s) if engine == "h2o" else None
        self._executor = (
            ThreadPoolExecutor(max_workers=self.max_concurrency) if engine == "h2o" else None
        )
        self._closed = False

    def __enter__(self) -> "DecisionEngine":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._executor is not None:
            self._executor.shutdown(wait=True)
        if self._http_pool is not None:
            self._http_pool.close()
        if self._calls_fh is not None:
            self._calls_fh.flush()
            self._calls_fh.close()
            self._calls_fh = None

    def _register_catalog_entry(
        self,
        *,
        prep: tpl.PreparedPrompt,
        canonical_keys: list[str],
        canonical_probs: dict[str, float],
        latency_ms: float,
        model: str,
        probability_source: str,
        raw_call_id: str | None,
    ) -> int:
        cat_idx = len(self._catalog)
        prob_vec = _round_prob_list([canonical_probs[k] for k in canonical_keys], decimals=4)
        self._catalog.append(
            {
                "cat_idx": cat_idx,
                "catalog_key": prep.cache_key,
                "template": prep.template,
                "scene_summary": prep.scene_summary,
                "question_text": prep.question_text,
                "options": list(canonical_keys),
                "option_labels": list(prep.catalog_option_labels),
                "probabilities": prob_vec,
                "latency_ms": round(float(latency_ms), 2),
                "model": model,
                "probability_source": probability_source,
                "raw_call_id": raw_call_id,
            }
        )
        return cat_idx

    def _get_or_register_trivial_entry(self, req: DecisionRequest, cache_key: str, only: str) -> _CacheEntry:
        existing = self._trivial_entries.get(cache_key)
        if existing is not None:
            return existing
        prep = tpl.build_prompt(
            template=req.template,
            role=req.role,
            sim_t=req.sim_t,
            zone=req.zone,
            urgency=req.urgency,
            context=req.context,
            heat_sensitivity=req.heat_sensitivity,
            origin_bucket=req.origin_bucket,
        )
        model_str = DEFAULT_MODEL_NAME if self.engine == "h2o" else "mock-behavioral-heuristic"
        psrc_str = "native" if self.engine == "h2o" else "mock"
        cat_idx = self._register_catalog_entry(
            prep=prep,
            canonical_keys=[only],
            canonical_probs={only: 1.0},
            latency_ms=0.0,
            model=model_str,
            probability_source=psrc_str,
            raw_call_id=None,
        )
        entry = _make_cache_entry(
            prep=prep,
            canonical_keys=[only],
            probs={only: 1.0},
            source_call_id=None,
            model=model_str,
            probability_source=psrc_str,
            latency_ms=0.0,
            cat_idx=cat_idx,
        )
        self._trivial_entries[cache_key] = entry
        return entry

    def resolve_one(self, request: DecisionRequest | dict[str, Any]) -> DecisionResult:
        """Resolve a single decision request."""
        return self.resolve_batch([request])[0]

    async def resolve_batch_async(
        self, requests: list[DecisionRequest | dict[str, Any]]
    ) -> list[DecisionResult]:
        """Async wrapper around resolve_batch for asyncio simulation loops."""
        return await asyncio.to_thread(self.resolve_batch, requests)

    def resolve_batch(
        self, requests: list[DecisionRequest | dict[str, Any]]
    ) -> list[DecisionResult]:
        """Resolve a batch of pending Tier-1 decisions with O(1) cache fast path.

        At 40,000 agents (~1M+ cached draws), cache hits bypass full prompt string
        formatting and allocate only a lightweight __slots__ DecisionResult.
        Only the ~0.5% unique cache misses construct full prompts and hit H2O-Lightning-4B.
        """
        if not requests:
            return []

        coerced = [_coerce_request(r, idx) for idx, r in enumerate(requests)]

        # Fast key pass (zero prompt string formatting on cache hits!)
        fast_info: list[tuple[str, int, tuple[str, ...] | None, str | None]] = []
        unique_misses: dict[str, tuple[int, DecisionRequest, tpl.PreparedPrompt]] = {}
        first_live_idx: dict[int, tpl.PreparedPrompt] = {}
        cache = self._cache
        fast_fn = tpl.fast_lookup_key

        for idx, req in enumerate(coerced):
            ckey, tpl_idx, caller_keys, trivial = fast_fn(
                req.template,
                req.role,
                req.sim_t,
                req.zone,
                req.urgency,
                req.context,
                req.origin_bucket,
            )
            fast_info.append((ckey, tpl_idx, caller_keys, trivial))
            if trivial is not None:
                continue
            if ckey not in cache and ckey not in unique_misses:
                prep = tpl.build_prompt(
                    template=req.template,
                    role=req.role,
                    sim_t=req.sim_t,
                    zone=req.zone,
                    urgency=req.urgency,
                    context=req.context,
                    heat_sensitivity=req.heat_sensitivity,
                    origin_bucket=req.origin_bucket,
                )
                unique_misses[ckey] = (idx, req, prep)
                first_live_idx[idx] = prep

        # Resolve all unique misses concurrently in shared-state batches
        live_meta_by_key: dict[str, dict[str, Any]] = {}
        if unique_misses:
            if self.engine == "h2o":
                live_meta_by_key = self._resolve_misses_h2o(list(unique_misses.values()))
            else:
                live_meta_by_key = self._resolve_misses_mock(list(unique_misses.values()))

        # Sample stochastic choice for every request in original order
        results: list[DecisionResult] = []
        agent_seq = self._agent_seq
        dec_by_tpl = self.decisions_by_template
        seed = self.seed
        sample_cdf = _sample_cdf
        cached_seen = self._cached_seen_by_hour
        cached_buckets = self._cached_events_by_hour

        for idx, (req, (ckey, tpl_idx, caller_keys, trivial)) in enumerate(zip(coerced, fast_info)):
            dec_by_tpl[req.template] = dec_by_tpl.get(req.template, 0) + 1
            pid = req.pid
            seq = agent_seq.get(pid, 0)
            agent_seq[pid] = seq + 1

            if trivial is not None:
                self.trivial_decisions += 1
                t_entry = self._get_or_register_trivial_entry(req, ckey, trivial)
                results.append(
                    DecisionResult(
                        req_id=req.req_id,
                        template=req.template,
                        tpl_idx=tpl_idx,
                        chosen=trivial,
                        chosen_idx=0,
                        cached=True,
                        latency_ms=0.0,
                        cat_idx=t_entry.cat_idx,
                        confidence=1.0,
                        argmax_choice=trivial,
                        entry=t_entry,
                        caller_keys=(trivial,),
                    )
                )
                continue

            entry = cache[ckey]
            live_prep = first_live_idx.get(idx)
            sim_t_int = int(round(req.sim_t))
            chosen_idx = sample_cdf(entry.cdf, seed, pid, sim_t_int, tpl_idx, seq, req.rng)

            keys_seq = caller_keys if caller_keys is not None else entry.canonical_keys
            chosen = keys_seq[chosen_idx]
            argmax_choice = keys_seq[entry.argmax_idx]

            self._stochastic_total += 1
            if chosen_idx == entry.argmax_idx:
                self._argmax_matches += 1

            if live_prep is not None:
                self.cache_misses += 1
                live_meta = live_meta_by_key.get(ckey)
                latency_ms = round(float(live_meta["latency_ms"]) if live_meta else entry.latency_ms, 3)
                caller_probs = (
                    entry.fixed_probs_dict
                    if caller_keys is None
                    else dict(zip(caller_keys, entry.prob_tuple))
                )
                if live_meta is not None:
                    self._flush_call_log(
                        live_meta=live_meta,
                        req=req,
                        prep=live_prep,
                        caller_probs=caller_probs,
                        chosen=chosen,
                        argmax_choice=argmax_choice,
                        confidence=entry.confidence,
                    )
                res = DecisionResult(
                    req_id=req.req_id,
                    template=req.template,
                    tpl_idx=tpl_idx,
                    chosen=chosen,
                    chosen_idx=chosen_idx,
                    cached=False,
                    latency_ms=latency_ms,
                    cat_idx=entry.cat_idx,
                    confidence=entry.confidence,
                    argmax_choice=argmax_choice,
                    entry=entry,
                    caller_keys=caller_keys,
                    probabilities=caller_probs,
                    option_labels=dict(live_prep.option_display),
                    option_label_list=[live_prep.option_display.get(k, k) for k in keys_seq],
                    summary=live_prep.event_summary,
                )
                results.append(res)
                self._record_live_event(req, live_prep, res)
            else:
                self.cache_hits += 1
                res = DecisionResult(
                    req_id=req.req_id,
                    template=req.template,
                    tpl_idx=tpl_idx,
                    chosen=chosen,
                    chosen_idx=chosen_idx,
                    cached=True,
                    latency_ms=0.0,
                    cat_idx=entry.cat_idx,
                    confidence=entry.confidence,
                    argmax_choice=argmax_choice,
                    entry=entry,
                    caller_keys=caller_keys,
                )
                results.append(res)
                # O(1) Algorithm R reservoir check -> skips 99.6%+ of 1M hits with zero dict allocation!
                hour_idx = (sim_t_int // 3600) % 24
                seen_h = cached_seen[hour_idx] + 1
                cached_seen[hour_idx] = seen_h
                cap = 18
                if seen_h <= cap:
                    cached_buckets[hour_idx].append(self._build_cached_event(req, res))
                else:
                    slot = ((pid * 2654435761) ^ (sim_t_int * 40503) ^ (seen_h * 11400714819323198485)) % seen_h
                    if slot < cap:
                        cached_buckets[hour_idx][slot] = self._build_cached_event(req, res)

        return results

    def _resolve_misses_mock(
        self, items: list[tuple[int, DecisionRequest, tpl.PreparedPrompt]]
    ) -> dict[str, dict[str, Any]]:
        live_meta: dict[str, dict[str, Any]] = {}
        self._batch_counter += 1
        batch_id = f"mock_batch_{self._batch_counter:05d}"

        for _, req, prep in items:
            t0 = time.perf_counter()
            probs = _mock_probabilities(req, prep)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            canonical_keys = list(prep.criteria.keys())
            probs = _normalize_probs(probs, canonical_keys)

            self._call_counter += 1
            call_id = f"mock_{self._call_counter:06d}"
            self.live_api_calls += 1
            self._seen_models["mock-behavioral-heuristic"] += 1
            self._seen_prob_sources["mock"] += 1
            self.per_decision_latencies_ms.append(elapsed_ms)

            cat_idx = self._register_catalog_entry(
                prep=prep,
                canonical_keys=canonical_keys,
                canonical_probs=probs,
                latency_ms=elapsed_ms,
                model="mock-behavioral-heuristic",
                probability_source="mock",
                raw_call_id=call_id,
            )
            self._cache[prep.cache_key] = _make_cache_entry(
                prep=prep,
                canonical_keys=canonical_keys,
                probs=probs,
                source_call_id=call_id,
                model="mock-behavioral-heuristic",
                probability_source="mock",
                latency_ms=elapsed_ms,
                cat_idx=cat_idx,
            )
            q_payload = {
                "type": "choice",
                "instructions": prep.instructions,
                "criteria": prep.criteria,
            }
            raw_choice = max(probs, key=probs.get)
            live_meta[prep.cache_key] = {
                "call_id": call_id,
                "batch_id": batch_id,
                "batch_size": len(items),
                "model": "mock-behavioral-heuristic",
                "probability_source": "mock",
                "latency_ms": elapsed_ms,
                "batch_latency_ms": elapsed_ms,
                "status": "ok",
                "raw_response": raw_choice,
                "canonical_probs": probs,
                "shared_state": prep.shared_state,
                "q_payload": q_payload,
                "raw_resp": {
                    "model": "mock-behavioral-heuristic",
                    "probability_source": "mock",
                    "answers": {
                        "decision": {
                            "type": "choice",
                            "choice": raw_choice,
                            "probabilities": {k: round(v, 6) for k, v in probs.items()},
                            "confidence": round(max(probs.values()), 6),
                        }
                    },
                },
            }
        return live_meta

    def _resolve_misses_h2o(
        self, items: list[tuple[int, DecisionRequest, tpl.PreparedPrompt]]
    ) -> dict[str, dict[str, Any]]:
        assert self._http_pool is not None and self._executor is not None

        # Pack misses by diurnal_band (sorted by template & zone for coherent batches)
        groups: dict[str, list[tuple[int, DecisionRequest, tpl.PreparedPrompt]]] = defaultdict(list)
        for item in items:
            diurnal_band = item[2].batch_group[1]
            groups[diurnal_band].append(item)

        chunks: list[tuple[str, list[tuple[int, DecisionRequest, tpl.PreparedPrompt]]]] = []
        for group_items in groups.values():
            group_items.sort(key=lambda it: (it[2].template, it[2].batch_group[0]))
            for start in range(0, len(group_items), self.max_batch_size):
                self._batch_counter += 1
                batch_id = f"batch_{self._batch_counter:05d}"
                chunks.append((batch_id, group_items[start : start + self.max_batch_size]))

        def _execute_chunk(
            chunk_info: tuple[str, list[tuple[int, DecisionRequest, tpl.PreparedPrompt]]]
        ) -> tuple[str, list[tuple[int, DecisionRequest, tpl.PreparedPrompt]], dict[str, Any], dict[str, Any] | None, float, str | None]:
            batch_id, chunk_items = chunk_info
            shared_state = chunk_items[0][2].shared_state
            questions: dict[str, Any] = {}
            for q_idx, (_, _, prep) in enumerate(chunk_items):
                questions[f"q{q_idx}"] = {
                    "type": "choice",
                    "instructions": prep.instructions,
                    "criteria": prep.criteria,
                }
            payload = {"state": shared_state, "questions": questions}
            try:
                raw_resp, batch_ms = self._http_pool.post_json(payload)
                return batch_id, chunk_items, payload, raw_resp, batch_ms, None
            except Exception as exc:
                return batch_id, chunk_items, payload, None, 0.0, str(exc)

        futures = [self._executor.submit(_execute_chunk, ch) for ch in chunks]
        live_meta: dict[str, dict[str, Any]] = {}

        for fut in futures:
            batch_id, chunk_items, payload, raw_resp, batch_ms, err = fut.result()
            self.batched_http_requests += 1
            batch_size = len(chunk_items)

            if err is not None or raw_resp is None:
                if not self.allow_fallback:
                    raise RuntimeError(
                        f"H2O batch {batch_id} (size={batch_size}) failed: {err}"
                    )
                for q_idx, (_, req, prep) in enumerate(chunk_items):
                    canonical_keys = list(prep.criteria.keys())
                    probs = _normalize_probs(_mock_probabilities(req, prep), canonical_keys)
                    self._call_counter += 1
                    call_id = f"call_{self._call_counter:06d}"
                    self.fallback_calls += 1
                    cat_idx = self._register_catalog_entry(
                        prep=prep,
                        canonical_keys=canonical_keys,
                        canonical_probs=probs,
                        latency_ms=0.0,
                        model="fallback-heuristic",
                        probability_source="fallback",
                        raw_call_id=call_id,
                    )
                    self._cache[prep.cache_key] = _make_cache_entry(
                        prep=prep,
                        canonical_keys=canonical_keys,
                        probs=probs,
                        source_call_id=call_id,
                        model="fallback-heuristic",
                        probability_source="fallback",
                        latency_ms=0.0,
                        cat_idx=cat_idx,
                    )
                    live_meta[prep.cache_key] = {
                        "call_id": call_id,
                        "batch_id": batch_id,
                        "batch_size": batch_size,
                        "model": "fallback-heuristic",
                        "probability_source": "fallback",
                        "latency_ms": 0.0,
                        "batch_latency_ms": 0.0,
                        "status": "fallback",
                        "raw_response": max(probs, key=probs.get),
                        "canonical_probs": probs,
                        "shared_state": payload["state"],
                        "q_payload": payload["questions"][f"q{q_idx}"],
                        "raw_resp": {"error": err},
                    }
                continue

            self.batch_latencies_ms.append(batch_ms)
            per_q_ms = batch_ms / max(1, batch_size)
            answers = raw_resp.get("answers") or {}
            model_name = str(raw_resp.get("model") or DEFAULT_MODEL_NAME)
            prob_source = str(raw_resp.get("probability_source") or "native")
            usage = raw_resp.get("usage") or {}

            for q_idx, (_, req, prep) in enumerate(chunk_items):
                qid = f"q{q_idx}"
                q_ans = answers.get(qid)
                if not isinstance(q_ans, dict) or not isinstance(q_ans.get("probabilities"), dict):
                    raise RuntimeError(
                        f"Malformed H2O response in {batch_id} for {qid}: {q_ans!r}"
                    )
                canonical_keys = list(prep.criteria.keys())
                probs = _normalize_probs(q_ans["probabilities"], canonical_keys)
                self._call_counter += 1
                call_id = f"call_{self._call_counter:06d}"
                self.live_api_calls += 1
                self._seen_models[model_name] += 1
                self._seen_prob_sources[prob_source] += 1
                self.per_decision_latencies_ms.append(per_q_ms)

                cat_idx = self._register_catalog_entry(
                    prep=prep,
                    canonical_keys=canonical_keys,
                    canonical_probs=probs,
                    latency_ms=per_q_ms,
                    model=model_name,
                    probability_source=prob_source,
                    raw_call_id=call_id,
                )
                self._cache[prep.cache_key] = _make_cache_entry(
                    prep=prep,
                    canonical_keys=canonical_keys,
                    probs=probs,
                    source_call_id=call_id,
                    model=model_name,
                    probability_source=prob_source,
                    latency_ms=per_q_ms,
                    cat_idx=cat_idx,
                )
                live_meta[prep.cache_key] = {
                    "call_id": call_id,
                    "batch_id": batch_id,
                    "batch_size": batch_size,
                    "model": model_name,
                    "probability_source": prob_source,
                    "latency_ms": per_q_ms,
                    "batch_latency_ms": batch_ms,
                    "status": "ok",
                    "raw_response": str(q_ans.get("choice", "")),
                    "canonical_probs": probs,
                    "shared_state": payload["state"],
                    "q_payload": payload["questions"][qid],
                    "raw_resp": {
                        "model": model_name,
                        "probability_source": prob_source,
                        "answers": {qid: q_ans},
                        "effort_used": raw_resp.get("effort_used"),
                        "usage": usage,
                    },
                }

        return live_meta

    def _flush_call_log(
        self,
        *,
        live_meta: dict[str, Any],
        req: DecisionRequest,
        prep: tpl.PreparedPrompt,
        caller_probs: dict[str, float],
        chosen: str,
        argmax_choice: str,
        confidence: float,
    ) -> None:
        if self._calls_fh is None:
            return
        q_payload = live_meta["q_payload"]
        shared_state = live_meta["shared_state"]
        ordered_opts = list(caller_probs.keys())
        rounded_vals = _round_prob_list([caller_probs[k] for k in ordered_opts], decimals=6)
        probs_rounded = dict(zip(ordered_opts, rounded_vals))
        canonical_probs = live_meta["canonical_probs"]
        record = {
            "call_id": live_meta["call_id"],
            "ts_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "scenario_id": self.scenario_id,
            "sim_t": round(req.sim_t, 2),
            "pid": req.pid,
            "role": req.role,
            "origin_bucket": prep.origin_bucket,
            "zone": req.zone,
            "template": req.template,
            "cache_key": prep.cache_key,
            "batch_id": live_meta["batch_id"],
            "batch_size": live_meta["batch_size"],
            "engine": self.engine,
            "model": live_meta["model"],
            "endpoint": self.endpoint if self.engine == "h2o" else "mock://local",
            "probability_source": live_meta["probability_source"],
            "prompt": f"{shared_state}\n{q_payload.get('instructions', '')}",
            "question_text": prep.question_text,
            "scene_summary": prep.scene_summary,
            "options": ordered_opts,
            "canonical_options": list(prep.criteria.keys()),
            "option_display": prep.option_display,
            "raw_response": live_meta["raw_response"],
            "probabilities": probs_rounded,
            "canonical_probabilities": {k: round(v, 6) for k, v in canonical_probs.items()},
            "confidence": round(confidence, 6),
            "argmax_choice": argmax_choice,
            "chosen": chosen,
            "latency_ms": round(float(live_meta["latency_ms"]), 3),
            "batch_latency_ms": round(float(live_meta["batch_latency_ms"]), 3),
            "status": live_meta["status"],
            "request": {
                "state": shared_state,
                "questions": {"decision": q_payload},
            },
            "response": live_meta["raw_resp"],
        }
        self._calls_fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _record_live_event(
        self, req: DecisionRequest, prep: tpl.PreparedPrompt, res: DecisionResult
    ) -> None:
        self._event_counter += 1
        rounded_vals = _round_prob_list(res.prob_list, decimals=4)
        opt_keys = res.option_keys
        self._live_events.append(
            {
                "id": f"dec_{self._event_counter:05d}",
                "t": int(round(req.sim_t)),
                "x": round(req.x, 1),
                "y": round(req.y, 1),
                "pid": req.pid,
                "role": req.role,
                "origin_bucket": prep.origin_bucket,
                "zone": req.zone,
                "template": req.template,
                "summary": prep.event_summary,
                "question_text": res.question_text,
                "options": opt_keys,
                "option_labels": res.option_label_list,
                "probabilities": dict(zip(opt_keys, rounded_vals)),
                "chosen": res.chosen,
                "chosen_idx": res.chosen_idx,
                "cat_idx": res.cat_idx,
                "cached": False,
                "latency_ms": round(res.latency_ms, 2),
                "call_id": res.call_id,
                "weather_tag": prep.weather["tag"],
            }
        )

    def _build_cached_event(self, req: DecisionRequest, res: DecisionResult) -> dict[str, Any]:
        self._event_counter += 1
        weather = tpl.weather_for_sim_t(req.sim_t)
        rounded_vals = _round_prob_list(res.prob_list, decimals=4)
        opt_keys = res.option_keys
        z_label = tpl.ZONE_LABELS.get(req.zone, "Innovation District")
        return {
            "id": f"dec_{self._event_counter:05d}",
            "t": int(round(req.sim_t)),
            "x": round(req.x, 1),
            "y": round(req.y, 1),
            "pid": req.pid,
            "role": req.role,
            "origin_bucket": req.origin_bucket,
            "zone": req.zone,
            "template": req.template,
            "summary": f"{weather['clock_str']} · {weather['tag']} · {z_label} · {tpl.ORIGIN_LABELS.get(req.origin_bucket, req.origin_bucket)}",
            "question_text": res.question_text,
            "options": opt_keys,
            "option_labels": res.option_label_list,
            "probabilities": dict(zip(opt_keys, rounded_vals)),
            "chosen": res.chosen,
            "chosen_idx": res.chosen_idx,
            "cat_idx": res.cat_idx,
            "cached": True,
            "latency_ms": 0.0,
            "call_id": res.call_id,
            "weather_tag": weather["tag"],
        }

    def get_decision_catalog(self) -> list[dict[str, Any]]:
        """Return dense SCHEMA.md v2.0 §5.2 `decision_catalog` array (`cat_idx == index`)."""
        return list(self._catalog)

    def get_replay_decision_events(self, max_events: int | None = None) -> list[dict[str, Any]]:
        """Return balanced, time-sorted decision events (~400-800) for replay_data.json.gz."""
        target = self.max_replay_events if max_events is None else int(max_events)
        live_quota = int(target * 0.72)
        cached_quota = target - live_quota

        selected_live: list[dict[str, Any]] = []
        if len(self._live_events) <= live_quota:
            selected_live = list(self._live_events)
        else:
            by_ht: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
            for ev in self._live_events:
                by_ht[(int(ev["t"] // 3600) % 24, ev["template"])].append(ev)
            keys = sorted(by_ht.keys())
            cursors = {k: 0 for k in keys}
            while len(selected_live) < live_quota:
                progressed = False
                for k in keys:
                    if len(selected_live) >= live_quota:
                        break
                    lst = by_ht[k]
                    c = cursors[k]
                    if c < len(lst):
                        stride = max(1, len(lst) // max(1, live_quota // max(1, len(keys))))
                        idx = min(len(lst) - 1, c * stride)
                        selected_live.append(lst[idx])
                        cursors[k] = c + 1
                        progressed = True
                        if idx == len(lst) - 1:
                            cursors[k] = len(lst)
                if not progressed:
                    break

        selected_cached: list[dict[str, Any]] = []
        all_hours = [h for h in range(24) if self._cached_events_by_hour[h]]
        cursors_h = {h: 0 for h in all_hours}
        remaining_quota = max(cached_quota, target - len(selected_live))
        while len(selected_cached) < remaining_quota and all_hours:
            progressed = False
            for h in all_hours:
                if len(selected_cached) >= remaining_quota:
                    break
                lst = self._cached_events_by_hour[h]
                c = cursors_h[h]
                if c < len(lst):
                    selected_cached.append(lst[c])
                    cursors_h[h] = c + 1
                    progressed = True
            if not progressed:
                break

        combined = selected_live + selected_cached
        combined.sort(key=lambda e: (e["t"], e["id"]))
        return combined

    def get_telemetry(self) -> dict[str, Any]:
        """Return SCHEMA.md v2.0 §5.1 `h2o_telemetry` summary dictionary."""
        total_cached_or_live = self.cache_hits + self.cache_misses
        total_decisions = total_cached_or_live + self.trivial_decisions
        hit_rate = (
            round(self.cache_hits / total_cached_or_live, 4)
            if total_cached_or_live > 0
            else 0.0
        )
        model_name = (
            self._seen_models.most_common(1)[0][0]
            if self._seen_models
            else (DEFAULT_MODEL_NAME if self.engine == "h2o" else "mock-behavioral-heuristic")
        )
        prob_source = (
            self._seen_prob_sources.most_common(1)[0][0]
            if self._seen_prob_sources
            else ("native" if self.engine == "h2o" else "mock")
        )
        median_ms = (
            round(statistics.median(self.per_decision_latencies_ms), 3)
            if self.per_decision_latencies_ms
            else 0.0
        )
        p95_ms = _percentile(self.per_decision_latencies_ms, 95.0) or 0.0
        p99_ms = _percentile(self.per_decision_latencies_ms, 99.0) or 0.0
        batch_med_ms = (
            round(statistics.median(self.batch_latencies_ms), 3)
            if self.batch_latencies_ms
            else 0.0
        )
        batch_p95_ms = _percentile(self.batch_latencies_ms, 95.0) or 0.0
        argmax_rate = (
            round(self._argmax_matches / self._stochastic_total, 4)
            if self._stochastic_total > 0
            else 0.0
        )

        return {
            "engine": self.engine,
            "model": model_name,
            "probability_source": prob_source,
            "endpoint": self.endpoint if self.engine == "h2o" else "mock://local",
            "live_calls": self.live_api_calls,
            "batched_requests": self.batched_http_requests,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "cache_hit_rate": hit_rate,
            "unique_cached_distributions": len(self._cache),
            "catalog_size": len(self._catalog),
            "fallback_calls": self.fallback_calls,
            "trivial_decisions": self.trivial_decisions,
            "latency_median_ms": median_ms,
            "latency_p95_ms": p95_ms,
            "latency_p99_ms": p99_ms,
            "batch_latency_median_ms": batch_med_ms,
            "batch_latency_p95_ms": batch_p95_ms,
            "total_decisions": total_decisions,
            "total_decisions_by_template": {
                t: int(self.decisions_by_template.get(t, 0)) for t in tpl.TEMPLATES
            },
            "sampling_argmax_agreement_rate": argmax_rate,
        }


def run_probe(endpoint: str = DEFAULT_ENDPOINT, engine: str = "h2o") -> dict[str, Any]:
    """Run a quick multi-template v2 probe across all 6 templates + origin contrasts."""
    sample_requests = [
        DecisionRequest(
            template="pick_route",
            pid=1,
            role="bgu_student",
            origin_bucket="adjacent_neighborhood_b",
            sim_t=13.5 * 3600,
            zone="ben_gurion_blvd",
            x=1010.0,
            y=540.0,
            urgency="low",
            context={
                "purpose": "lunch",
                "routes": [
                    {"id": "fastest", "label": "Exposed Boulevard", "walk_min": 5.5, "shade_pct": 15, "crowd_level": "high", "crossing_delay_min": 1.6},
                    {"id": "shadiest", "label": "Shaded Promenade", "walk_min": 7.0, "shade_pct": 82, "crowd_level": "low", "crossing_delay_min": 0.2, "is_promenade": True},
                ],
            },
        ),
        DecisionRequest(
            template="pick_destination",
            pid=998,
            role="bgu_student",
            origin_bucket="adjacent_neighborhood_b",
            sim_t=12.1 * 3600,
            zone="bgu_campus",
            x=955.8,
            y=692.5,
            urgency="low",
            context={
                "intent": "lunch",
                "origin_campus": "bgu_main",
                "origin_gated": True,
                "candidates": [
                    {"id": "poi_bgu_diner", "name": "Diner 24", "kind": "restaurant", "zone": "bgu_campus", "campus": "bgu_main", "walk_min": 1.0, "shade_pct": 60, "crowd_level": "low", "price_tier": "mid", "crossing_delay_min": 0.0, "is_infill": False, "crosses_gate": False, "target_gated": False},
                    {"id": "poi_bgu_caf", "name": "BGU Student Center Cafeteria", "kind": "cafeteria", "zone": "bgu_campus", "campus": "bgu_main", "walk_min": 3.0, "shade_pct": 72, "crowd_level": "med", "price_tier": "low", "crossing_delay_min": 0.0, "is_infill": False, "crosses_gate": False, "target_gated": False},
                    {"id": "poi_soroka_caf", "name": "Soroka Central Hospital Cafeteria", "kind": "cafeteria", "zone": "soroka_hospital", "campus": "soroka", "walk_min": 12.0, "shade_pct": 52, "crowd_level": "low", "price_tier": "low", "crossing_delay_min": 3.4, "is_infill": False, "crosses_gate": True, "target_gated": True},
                ],
            },
        ),
        DecisionRequest(
            template="pick_destination",
            pid=999,
            role="bgu_student",
            origin_bucket="adjacent_neighborhood_b",
            sim_t=12.1 * 3600,
            zone="bgu_campus",
            x=955.8,
            y=692.5,
            urgency="low",
            context={
                "intent": "lunch",
                "origin_campus": "bgu_main",
                "origin_gated": False,
                "candidates": [
                    {"id": "poi_bgu_diner", "name": "Diner 24", "kind": "restaurant", "zone": "bgu_campus", "campus": "bgu_main", "walk_min": 1.0, "shade_pct": 60, "crowd_level": "low", "price_tier": "mid", "crossing_delay_min": 0.0, "is_infill": False, "crosses_gate": False, "target_gated": False},
                    {"id": "poi_bgu_caf", "name": "BGU Student Center Cafeteria", "kind": "cafeteria", "zone": "bgu_campus", "campus": "bgu_main", "walk_min": 3.0, "shade_pct": 72, "crowd_level": "med", "price_tier": "low", "crossing_delay_min": 0.0, "is_infill": False, "crosses_gate": False, "target_gated": False},
                    {"id": "poi_prom_cafe", "name": "Aliya-Soroka Promenade Cafe", "kind": "cafe", "zone": "ben_gurion_blvd", "campus": "promenade", "walk_min": 4.5, "shade_pct": 85, "crowd_level": "low", "price_tier": "mid", "crossing_delay_min": 0.0, "is_infill": False, "crosses_gate": False, "target_gated": False},
                ],
            },
        ),
        DecisionRequest(
            template="pick_destination",
            pid=2,
            role="soroka_staff",
            origin_bucket="greater_beersheba_commuter",
            sim_t=12.75 * 3600,
            zone="soroka_hospital",
            x=980.0,
            y=480.0,
            urgency="med",
            context={
                "intent": "lunch",
                "origin_campus": "soroka",
                "origin_gated": False,
                "candidates": [
                    {"id": "poi_soroka_caf", "name": "Soroka Cafeteria", "kind": "cafeteria", "zone": "soroka_hospital", "campus": "soroka", "walk_min": 2.5, "shade_pct": 85, "crowd_level": "high", "price_tier": "low", "crossing_delay_min": 0.0, "is_infill": False},
                    {"id": "poi_bgu_cafe", "name": "Promenade Cafe", "kind": "cafe", "zone": "ben_gurion_blvd", "campus": "promenade", "walk_min": 4.0, "shade_pct": 80, "crowd_level": "med", "price_tier": "mid", "crossing_delay_min": 0.0, "is_infill": False},
                    {"id": "poi_infill_bistro", "name": "North Hub Bistro", "kind": "restaurant", "zone": "north_innovation_open", "campus": "north_res", "walk_min": 9.5, "shade_pct": 60, "crowd_level": "low", "price_tier": "mid", "crossing_delay_min": 0.5, "is_infill": True},
                ],
            },
        ),
        DecisionRequest(
            template="stop_or_continue",
            pid=3,
            role="soroka_visitor",
            origin_bucket="greater_beersheba_commuter",
            sim_t=14.0 * 3600,
            zone="ben_gurion_blvd",
            x=1005.0,
            y=535.0,
            urgency="low",
            context={
                "need": "hot",
                "poi_name": "Ben-Gurion Shaded Plaza",
                "poi_kind": "shaded_plaza",
                "poi_shade_pct": 85,
                "crowd_level": "low",
                "price_tier": "free",
            },
        ),
        DecisionRequest(
            template="social_encounter",
            pid=4,
            role="bgu_faculty",
            origin_bucket="district_live_work",
            sim_t=20.5 * 3600,
            zone="north_innovation_open",
            x=1520.0,
            y=1180.0,
            urgency="low",
            context={
                "other_role": "gavyam_worker",
                "same_community": False,
                "space_kind": "infill_plaza",
                "space_shade_pct": 75,
                "crowd_level": "med",
            },
        ),
        DecisionRequest(
            template="barrier_crossing",
            pid=5,
            role="soroka_staff",
            origin_bucket="greater_beersheba_commuter",
            sim_t=13.0 * 3600,
            zone="ben_gurion_blvd",
            x=1015.0,
            y=530.0,
            urgency="high",
            context={
                "barrier_kind": "boulevard_crosswalk",
                "barrier_label": "Ben-Gurion Blvd Crosswalk",
                "wait_min": 2.4,
                "detour_extra_min": 6.0,
                "crossing_shade_pct": 12,
                "detour_shade_pct": 45,
                "crowd_level": "high",
                "trip_discretionary": True,
            },
        ),
        # Contrast: same Gav-Yam engineer commuting from Tel Aviv vs living in S3 district!
        DecisionRequest(
            template="evening_stay_or_commute",
            pid=42,
            role="gavyam_worker",
            origin_bucket="center_israel_train",
            sim_t=17.75 * 3600,
            zone="gavyam_tech",
            x=1680.0,
            y=860.0,
            urgency="med",
            context={
                "commute_min_home": 65.0,
                "has_kindergarten_pickup": False,
                "local_dining_count": 1,
                "local_errand_count": 0,
                "has_infill_hub": False,
                "crossing_delay_min": 1.2,
            },
        ),
        DecisionRequest(
            template="evening_stay_or_commute",
            pid=42,
            role="gavyam_worker",
            origin_bucket="district_live_work",
            sim_t=17.75 * 3600,
            zone="north_innovation_open",
            x=1680.0,
            y=950.0,
            urgency="low",
            context={
                "commute_min_home": 5.0,
                "has_kindergarten_pickup": True,
                "local_dining_count": 8,
                "local_errand_count": 6,
                "has_infill_hub": True,
                "crossing_delay_min": 0.0,
                "social_invite": True,
            },
        ),
    ]
    with DecisionEngine(engine=engine, endpoint=endpoint, scenario_id="probe_v2", seed=42) as de:
        res = de.resolve_batch(sample_requests)
        return {
            "telemetry": de.get_telemetry(),
            "catalog_count": len(de.get_decision_catalog()),
            "results": [
                {
                    "pid": r.req_id,
                    "template": r.template,
                    "tpl_idx": r.tpl_idx,
                    "cat_idx": r.cat_idx,
                    "chosen": r.chosen,
                    "chosen_idx": r.chosen_idx,
                    "question_text": r.question_text,
                    "scene_summary": r.scene_summary,
                    "probabilities": {k: round(v, 4) for k, v in r.probabilities.items()},
                }
                for r in res
            ],
        }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Probe DecisionEngine v2 across all 6 templates.")
    parser.add_argument("--engine", choices=("mock", "h2o"), default="mock")
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    args = parser.parse_args()
    out = run_probe(endpoint=args.endpoint, engine=args.engine)
    print(json.dumps(out, indent=2))
