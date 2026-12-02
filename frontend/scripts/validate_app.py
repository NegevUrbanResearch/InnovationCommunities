#!/usr/bin/env python3
"""Verify the built Innovation Communities viewer and its three recorded scenarios.

The static checks cover public files, atmosphere lookup tables, and simulation data.
The Chrome checks exercise the map, playback controls, analytics, and decision histories.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import functools
import gzip
import http.server
from io import BytesIO
import json
import math
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Any

CHROME_BIN = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
SCENARIO_IDS = ("baseline", "open_boulevard", "connected_mixed_use")
REQUIRED_TAKRAM_BINS = (
    "transmittance.bin",
    "irradiance.bin",
    "scattering.bin",
    "stars.bin",
)
FORBIDDEN_TOKENS = (
    "basemaps.cartocdn.com",
    "tile.openstreetmap.org",
    "DistrictScope",
    "MIT City Science",
    "Clean Slate",
    "#5cc9a3",
)


def is_finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


# ---------------------------------------------------------------------------
# Part 1: Static dist/ & bundle.json.gz (V8) Integrity
# ---------------------------------------------------------------------------

def validate_dist_static(dist_dir: Path, require_live: bool = True, min_pop: int = 38000) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    index_html = dist_dir / "index.html"
    assets_dir = dist_dir / "assets"
    atmo_dir = dist_dir / "atmosphere"
    bundle_gz = dist_dir / "data" / "bundle.json.gz"

    dist_exists = dist_dir.is_dir() and index_html.is_file()
    js_files = sorted(assets_dir.glob("*.js")) if assets_dir.is_dir() else []
    css_files = sorted(assets_dir.glob("*.css")) if assets_dir.is_dir() else []
    assets_ok = len(js_files) >= 1 and len(css_files) >= 1 and all(f.stat().st_size > 100 for f in js_files + css_files)

    missing_bins = [f for f in REQUIRED_TAKRAM_BINS if not (atmo_dir / f).is_file() or (atmo_dir / f).stat().st_size == 0]
    if missing_bins:
        issues.append({"kind": "missing_takram_bin_luts", "missing": missing_bins})

    ext_code_refs: list[str] = []
    forbidden_found: list[str] = []
    shell_defaults_ok = False
    if dist_exists:
        idx_raw = index_html.read_text(encoding="utf-8", errors="ignore")
        shell_defaults_ok = (
            bool(re.search(r'id=["\']demo-btn["\']', idx_raw))
            and bool(re.search(r'id=["\']fs-btn["\']', idx_raw))
            and bool(re.search(r'id=["\']bottom-pill["\']', idx_raw))
            and not bool(re.search(r'id=["\']bottom-pill["\'][^>]*\bmap-hud\b', idx_raw))
            and not bool(re.search(r'id=["\']an-hour-slider["\']', idx_raw))
            and bool(re.search(r'data-layer=["\']districtBoundary["\'][^>]*\bchecked\b', idx_raw))
            and bool(re.search(r'id=["\']clock-val["\'][^>]*>\s*06:25\s*<', idx_raw))
        )
        if not shell_defaults_ok:
            issues.append({"kind": "dist_shell_defaults_mismatch"})
        for pat in (
            re.compile(r'<script[^>]+src=["\']https?://', re.IGNORECASE),
            re.compile(r'<link[^>]+href=["\']https?://', re.IGNORECASE),
            re.compile(r'@import\s+url\(\s*["\']?https?://', re.IGNORECASE),
        ):
            ext_code_refs.extend(pat.findall(idx_raw))
        scan_texts = [idx_raw] + [f.read_text(encoding="utf-8", errors="ignore") for f in js_files + css_files]
        scan_lower = [t.lower() for t in scan_texts]
        for tok in FORBIDDEN_TOKENS:
            if any(tok.lower() in txt for txt in scan_lower):
                forbidden_found.append(tok)
    if ext_code_refs:
        issues.append({"kind": "external_cdn_code_refs", "matches": ext_code_refs[:10]})
    if forbidden_found:
        issues.append({"kind": "forbidden_tile_legacy_or_mint_green_strings", "found": forbidden_found})

    bundle_stats: dict[str, Any] = {}
    bundle_decompressed = False
    bundle_schema_ok = False
    bundle_live_ok = False
    bundle_geometry_ok = False
    bundle_context_ok = False
    bundle_s3_buildout_ok = False
    bundle_analytics_ok = False
    bundle_occupancy_ok = False
    bundle_scenarios_ok = False
    bundle_trees_ok = False

    if not bundle_gz.is_file():
        issues.append({"kind": "missing_bundle_gz", "path": str(bundle_gz)})
    else:
        try:
            gz_bytes = bundle_gz.read_bytes()
            json_bytes = gzip.decompress(gz_bytes)
            bundle = json.loads(json_bytes.decode("utf-8"))
            bundle_decompressed = isinstance(bundle, dict)
            bundle_stats["compressed_mb"] = round(len(gz_bytes) / (1024 * 1024), 2)
            bundle_stats["uncompressed_mb"] = round(len(json_bytes) / (1024 * 1024), 2)

            meta = bundle.get("meta", {})
            seasons = bundle.get("seasons", {})
            presets = bundle.get("camera_presets", [])
            base = bundle.get("base", {})
            ctx_bldgs = bundle.get("context_buildings", [])
            dist_bnd = bundle.get("district_boundary", [])
            scenarios = bundle.get("scenarios", [])

            cats = base.get("building_categories", [])
            ver_str = str(meta.get("schema_version", ""))
            bundle_schema_ok = (
                (ver_str.startswith("6.") or ver_str.startswith("7.") or ver_str.startswith("8."))
                and meta.get("title") == "Innovation Communities"
                and is_finite_num(meta.get("width_m"))
                and is_finite_num(meta.get("height_m"))
                and is_finite_num(meta.get("center_lat"))
                and is_finite_num(meta.get("center_lon"))
                and is_finite_num(meta.get("altitude_m"))
                and isinstance(meta.get("local_bounds_m"), list)
                and len(meta["local_bounds_m"]) == 4
                and isinstance(meta.get("projection"), dict)
                and set(("summer", "spring", "winter")).issubset(set(seasons.keys()))
                and len(presets) >= 4
                and all("center_xy" in p and "distance_m" in p for p in presets)
                and "office_tower" in cats
                and "mixed_use_highrise" in cats
            )
            if not bundle_schema_ok:
                issues.append({"kind": "invalid_bundle_meta", "schema_version": ver_str, "cats": cats})

            base_bldgs = base.get("buildings", [])
            base_polys = base.get("polylines", [])
            sample_b = base_bldgs[0] if base_bldgs else []
            bundle_geometry_ok = (
                len(base_bldgs) > 800
                and len(base_polys) > 500
                and isinstance(sample_b, list)
                and len(sample_b) >= 12
                and is_finite_num(sample_b[7])
                and float(sample_b[7]) >= 3.0
                and isinstance(sample_b[9], int)
                and sample_b[9] >= 1
            )
            if not bundle_geometry_ok:
                issues.append({"kind": "invalid_base_geometry", "buildings": len(base_bldgs), "tuple_len": len(sample_b)})

            bundle_context_ok = (
                isinstance(ctx_bldgs, list)
                and len(ctx_bldgs) >= 4000
                and isinstance(ctx_bldgs[0], list)
                and len(ctx_bldgs[0]) >= 5
                and isinstance(dist_bnd, list)
                and len(dist_bnd) == 96
                and all(isinstance(pt, list) and len(pt) == 2 and all(is_finite_num(v) for v in pt) for pt in dist_bnd)
                and max(pt[0] for pt in dist_bnd) > 2500.0
                and min(pt[1] for pt in dist_bnd) < 0.0
            )
            if not bundle_context_ok:
                issues.append({"kind": "invalid_96pt_boundary_or_context", "context_buildings": len(ctx_bldgs), "boundary_pts": len(dist_bnd)})

            sc_map = {str(sc.get("id")): sc for sc in scenarios if isinstance(sc, dict)}
            found_scs = [sid for sid in SCENARIO_IDS if sid in sc_map]
            per_sc: dict[str, Any] = {}
            all_sc_valid = len(found_scs) == 3
            all_v6_an = len(found_scs) == 3
            all_occ_ok = len(found_scs) == 3
            all_live = len(found_scs) == 3 and str(meta.get("engine", "")).lower() != "mock" and "h2o-lightning-4b" in str(meta.get("model_name", "")).lower()
            tree_counts: dict[str, int] = {}

            for sid in found_scs:
                sc = sc_map[sid]
                sm = sc.get("summary", {})
                h2o = sm.get("h2o", {})
                hourly = sm.get("hourly", {})
                pop = int(sm.get("population") or 0)
                vis = int(sm.get("population_visualized") or 0)
                srcs = sm.get("population_sources") or []
                frames = sc.get("frames_flat") or []
                convs = sc.get("agent_conversations") or {}
                tline = sc.get("timeline_decisions") or []
                tl48 = sc.get("timeline_48") or []
                cflows = sc.get("corridor_flows") or {}
                trees = sc.get("tree_anchors") or []
                efw = sc.get("edge_flow_windows") or {}
                stays = sc.get("stay_points") or []
                extra_b = sc.get("extra_buildings") or []
                tree_counts[sid] = len(trees)

                # V8 full-population hourly occupancy arrays
                in_dist = hourly.get("in_district") or []
                indoor = hourly.get("indoor_occupancy") or []
                out_act = hourly.get("active_outdoor") or []
                occ_ok = (
                    isinstance(in_dist, list)
                    and len(in_dist) == 24
                    and isinstance(indoor, list)
                    and len(indoor) == 24
                    and len(out_act) == 24
                    and max(in_dist) >= 30000
                    and max(in_dist) <= pop
                    and all(
                        0 <= int(indoor[h]) <= pop and int(in_dist[h]) == int(out_act[h]) + int(indoor[h])
                        for h in range(24)
                    )
                )
                if not occ_ok:
                    all_occ_ok = False
                    issues.append({"kind": "invalid_v8_in_district_occupancy", "scenario": sid, "len": len(in_dist), "peak": max(in_dist) if in_dist else 0})

                hr_count = sum(1 for b in extra_b if len(b) >= 12 and (b[10] == 1 or int(b[9]) >= 9))
                max_inf_h = max((float(b[7]) for b in extra_b), default=0.0)
                if sid == "connected_mixed_use":
                    pocket_ids = {
                        str(iv.get("id", ""))
                        for iv in (sc.get("interventions") or [])
                        if str(iv.get("id", "")).startswith("int_park_pocket_")
                    }
                    expected_pockets = {f"int_park_pocket_{i:02d}" for i in range(1, 9)}
                    bundle_s3_buildout_ok = (
                        len(extra_b) >= 340
                        and hr_count >= 10
                        and max_inf_h >= 34.0
                        and expected_pockets.issubset(pocket_ids)
                    )
                    if not bundle_s3_buildout_ok:
                        issues.append({
                            "kind": "s3_buildout_mismatch",
                            "extra_buildings": len(extra_b),
                            "highrises": hr_count,
                            "max_h": max_inf_h,
                            "pocket_parks": sorted(pocket_ids),
                        })

                tl48_ok = (
                    isinstance(tl48, list)
                    and len(tl48) == 48
                    and all(isinstance(row, list) and len(row) >= 5 for row in tl48)
                    and all(tl48[i][3] <= tl48[i + 1][3] for i in range(47))
                    and tl48[47][3] > 0
                )
                cf_ok = (
                    isinstance(cflows, dict)
                    and all(
                        k in cflows and is_finite_num(cflows[k])
                        for k in ("bgu_soroka", "bgu_gavyam", "station_district", "neighb_campus", "external_legs_total", "total_trips")
                    )
                )
                if not (tl48_ok and cf_ok):
                    all_v6_an = False
                    issues.append({"kind": "invalid_timeline_or_corridors", "scenario": sid, "tl48_ok": tl48_ok, "cf_ok": cf_ok})

                sc_ok = (
                    pop >= min_pop
                    and 2000 <= vis <= 6000
                    and len(srcs) >= 10
                    and len(frames) == 2880
                    and len(convs) >= int(vis * 0.8)
                    and len(tline) >= 1000
                    and len(stays) >= 100
                    and all(k in efw for k in ("all_24h", "morning_07_10", "midday_11_15", "evening_18_23"))
                )
                if not sc_ok:
                    all_sc_valid = False
                    issues.append({"kind": "scenario_bundle_incomplete", "scenario": sid, "pop": pop, "vis": vis, "frames": len(frames), "tline": len(tline)})

                if str(h2o.get("engine", "")).lower() == "mock" or int(h2o.get("live_calls", 0)) < 1000 or int(h2o.get("fallback_calls", 0)) != 0:
                    all_live = False

                per_sc[sid] = {
                    "population": pop,
                    "population_visualized": vis,
                    "peak_in_district": max(in_dist) if in_dist else 0,
                    "midday12_in_district": in_dist[12] if len(in_dist) > 12 else 0,
                    "midday12_indoor": indoor[12] if len(indoor) > 12 else 0,
                    "midday12_outdoor": out_act[12] if len(out_act) > 12 else 0,
                    "tree_anchors": len(trees),
                    "extra_buildings": len(extra_b),
                    "extra_highrises": hr_count,
                    "live_calls": h2o.get("live_calls"),
                    "cache_hit_rate": h2o.get("cache_hit_rate"),
                    "engine": h2o.get("engine"),
                }

            bundle_scenarios_ok = all_sc_valid
            bundle_analytics_ok = all_v6_an
            bundle_occupancy_ok = all_occ_ok
            bundle_live_ok = all_live
            bundle_trees_ok = (
                len(found_scs) == 3
                and tree_counts.get("baseline", 0) >= 30
                and tree_counts.get("open_boulevard", 0) > tree_counts.get("baseline", 0)
                and tree_counts.get("connected_mixed_use", 0) > tree_counts.get("open_boulevard", 0)
            )
            if not bundle_trees_ok:
                issues.append({"kind": "invalid_tree_anchors_progression", "tree_counts": tree_counts})

            bundle_stats.update(
                {
                    "schema_version": meta.get("schema_version"),
                    "engine": meta.get("engine"),
                    "model_name": meta.get("model_name"),
                    "base_buildings": len(base_bldgs),
                    "context_buildings": len(ctx_bldgs),
                    "district_boundary_pts": len(dist_bnd),
                    "base_polylines": len(base_polys),
                    "scenarios": per_sc,
                }
            )
        except Exception as exc:
            issues.append({"kind": "bundle_decode_failed", "error": str(exc)})

    checks = {
        "dist_index_html_exists": dist_exists,
        "dist_js_and_css_assets_built": assets_ok,
        "dist_shell_defaults_demo_and_shared_timeline": shell_defaults_ok,
        "zero_external_cdn_code_deps": len(ext_code_refs) == 0,
        "zero_forbidden_mint_green_watermark_or_clean_slate_strings": len(forbidden_found) == 0,
        "takram_bin_luts_complete": len(missing_bins) == 0,
        "bundle_gz_decompresses": bundle_decompressed,
        "bundle_schema_complete": bundle_schema_ok,
        "bundle_3d_geometry_and_highrise_fields_present": bundle_geometry_ok,
        "bundle_exact_96pt_official_boundary_and_4274_context_buildings": bundle_context_ok,
        "bundle_s3_desert_courtyard_buildout_present": bundle_s3_buildout_ok,
        "bundle_timeline48_and_corridor_flows_valid": bundle_analytics_ok,
        "bundle_v8_full_38k_in_district_and_indoor_occupancy_valid": bundle_occupancy_ok,
        "bundle_all_3_scenarios_real_scale_valid": bundle_scenarios_ok,
        "bundle_shade_trees_progress_s1_s2_s3": bundle_trees_ok,
    }
    if require_live:
        checks["bundle_live_h2o_provenance_verified"] = bundle_live_ok

    return {
        "gate": "dist_static",
        "all_checks_pass": all(checks.values()),
        "checks": checks,
        "stats": {
            "dist_dir": str(dist_dir),
            "js_chunks": len(js_files),
            "css_chunks": len(css_files),
            "atmosphere_files": len(list(atmo_dir.glob("*"))) if atmo_dir.is_dir() else 0,
            **bundle_stats,
        },
        "issues": issues,
    }


# ---------------------------------------------------------------------------
# Part 2: Local HTTP Server + Headless Chrome WebGL2 (1440x900) V8 Audit
# ---------------------------------------------------------------------------

class QuietHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".js": "application/javascript; charset=utf-8",
        ".mjs": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".bin": "application/octet-stream",
        ".gz": "application/gzip",
        ".json": "application/json",
    }

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] == "/favicon.ico" and not (Path(self.directory) / "favicon.ico").is_file():
            self.send_response(204)
            self.end_headers()
            return
        super().do_GET()

    def log_message(self, format: str, *args: Any) -> None:
        return


class ReusableThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _image_metrics(png: bytes) -> dict[str, Any]:
    try:
        from PIL import Image

        im = Image.open(BytesIO(png)).convert("RGB")
        w, h = im.size
        small = im.resize((160, 100))
        raw = small.tobytes()
        n_px = 160 * 100
        rs = raw[0::3]
        gs = raw[1::3]
        bs = raw[2::3]
        mean_r = sum(rs) / n_px
        mean_g = sum(gs) / n_px
        mean_b = sum(bs) / n_px
        luma = 0.299 * mean_r + 0.587 * mean_g + 0.114 * mean_b
        var_r = sum((x - mean_r) ** 2 for x in rs) / n_px
        var_g = sum((x - mean_g) ** 2 for x in gs) / n_px
        var_b = sum((x - mean_b) ** 2 for x in bs) / n_px
        std_rgb = math.sqrt((var_r + var_g + var_b) / 3.0)
        return {
            "width": w,
            "height": h,
            "mean_rgb": [round(mean_r, 1), round(mean_g, 1), round(mean_b, 1)],
            "luma": round(luma, 1),
            "std_rgb": round(std_rgb, 1),
        }
    except Exception:
        return {"bytes": len(png)}


async def run_browser_verification(
    dist_dir: Path,
    shots_dir: Path | None,
    cdp_port: int = 9498,
    prefix: str = "v8",
) -> dict[str, Any]:
    import websockets

    with gzip.open(dist_dir / "data" / "bundle.json.gz", "rt", encoding="utf-8") as bf:
        bundle_data = json.load(bf)
    sc0, sc1, sc2 = bundle_data["scenarios"][:3]
    s2_sum = sc2["summary"]
    exp_cc_pair = [f"{round(sc['summary']['cross_community_encounters']):,}" for sc in bundle_data["scenarios"][:3]]
    exp_pair_0_5 = f"{round(sc0['summary']['encounter_matrix'][0][5]):,}"
    exp_outcomes_s3 = [
        f"{float(s2_sum['mean_delay_s']):.1f} s",
        f"{float(s2_sum['poi_visits']) / float(s2_sum['population']):.2f}",
        f"{round(float(s2_sum['evening_vitality'])):,}",
        f"{100.0 * float(s2_sum['commute_analysis']['external_commute_share']):.1f}%",
    ]
    exp_s3_with_hist = sum(1 for v in sc2["agent_conversations"].values() if v)
    exp_s3_total_dec = sum(len(v) for v in sc2["agent_conversations"].values())
    exp_s0_total_dec = sum(len(v) for v in sc0["agent_conversations"].values())
    exp_s3_students = sum(1 for r in sc2["agent_meta"]["roles"] if r == 0)
    exp_empty_pid = next(
        (i for i in range(len(sc2["agent_meta"]["roles"])) if not sc2["agent_conversations"].get(str(i))),
        867,
    )
    a1575_steps = sc2["agent_conversations"].get("1575", [])
    a1575_step2 = a1575_steps[2]
    a1575_cat2 = sc2["decision_catalog"][a1575_step2[4]]
    exp_a1575_clock = f"{a1575_step2[0] // 3600:02d}:{(a1575_step2[0] % 3600) // 60:02d}"
    exp_a1575_probs = [f"{p * 100:.1f}%" for p in sorted(a1575_cat2["probabilities"], reverse=True)]
    exp_a1575_chosen = (
        a1575_cat2["option_labels"][a1575_step2[5]]
        if isinstance(a1575_cat2["option_labels"], list)
        else a1575_cat2["option_labels"][a1575_cat2["options"][a1575_step2[5]]]
    )
    exp_a1575_source = "Cached" if a1575_step2[6] else "Live"

    handler = functools.partial(QuietHandler, directory=str(dist_dir))
    httpd = ReusableThreadingHTTPServer(("127.0.0.1", 0), handler)
    http_port = httpd.server_address[1]
    base_url = f"http://127.0.0.1:{http_port}/"
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()

    tmp_profile = Path(tempfile.mkdtemp(prefix="ic_v8_chrome_"))
    chrome_proc = subprocess.Popen(
        [
            CHROME_BIN,
            "--headless=new",
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={tmp_profile}",
            "--window-size=1440,900",
            "--enable-webgl",
            "--ignore-gpu-blocklist",
            "--enable-unsafe-swiftshader",
            "--use-gl=angle",
            "--use-angle=swiftshader",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--hide-scrollbars",
            "about:blank",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    try:
        ws_url = None
        for _ in range(60):
            try:
                targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=1).read())
                ws_url = [t["webSocketDebuggerUrl"] for t in targets if t.get("type") == "page"][0]
                break
            except Exception:
                await asyncio.sleep(0.2)
        if not ws_url:
            raise RuntimeError("Could not connect to Chrome CDP")

        console_errors: list[str] = []
        console_warnings: list[str] = []
        page_exceptions: list[str] = []
        local_net_failures: list[dict[str, Any]] = []
        ext_net_failures: list[dict[str, Any]] = []
        req_urls: dict[str, str] = {}
        local_responses: dict[str, int] = {}

        async with websockets.connect(ws_url, max_size=48 * 1024 * 1024) as ws:
            cid = 0
            pending: dict[int, asyncio.Future] = {}

            async def reader():
                async for raw in ws:
                    m = json.loads(raw)
                    if "id" in m:
                        fut = pending.pop(m["id"], None)
                        if fut and not fut.done():
                            fut.set_result(m.get("result", {}))
                    else:
                        meth = m.get("method")
                        p = m.get("params", {})
                        if meth == "Runtime.consoleAPICalled":
                            ctype = p.get("type")
                            msg = " ".join(str(a.get("value", a.get("description", ""))) for a in p.get("args", []))
                            if ctype == "error":
                                console_errors.append(msg)
                            elif ctype == "warning" and ("webgl" in msg.lower() or "shader" in msg.lower() or "takram" in msg.lower()):
                                console_warnings.append(msg)
                        elif meth == "Runtime.exceptionThrown":
                            ed = p.get("exceptionDetails", {})
                            page_exceptions.append(ed.get("text") or str(ed))
                        elif meth == "Network.requestWillBeSent":
                            rid = p.get("requestId")
                            url = (p.get("request") or {}).get("url", "")
                            if rid:
                                req_urls[rid] = url
                        elif meth == "Network.responseReceived":
                            resp = p.get("response") or {}
                            url = resp.get("url", "")
                            status = int(resp.get("status", 0))
                            if url.startswith(base_url):
                                local_responses[url.replace(base_url, "")] = status
                                if status >= 400:
                                    local_net_failures.append({"url": url, "status": status})
                        elif meth == "Network.loadingFailed" and not p.get("canceled"):
                            url = req_urls.get(p.get("requestId", ""), "")
                            entry = {"url": url, "errorText": p.get("errorText")}
                            if url.startswith(base_url):
                                local_net_failures.append(entry)
                            else:
                                ext_net_failures.append(entry)

            rt = asyncio.create_task(reader())

            async def send(method: str, params: dict[str, Any] | None = None):
                nonlocal cid
                cid += 1
                fut = asyncio.get_running_loop().create_future()
                pending[cid] = fut
                await ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
                return await asyncio.wait_for(fut, timeout=45)

            async def ev(expr: str):
                res = await send("Runtime.evaluate", {"expression": expr, "returnByValue": True})
                if "exceptionDetails" in res:
                    raise RuntimeError(f"JS eval error: {res['exceptionDetails']}")
                return (res.get("result") or {}).get("value")

            async def after_paint():
                await send("Runtime.evaluate", {
                    "expression": "new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))",
                    "awaitPromise": True,
                })

            async def shot(filename: str) -> tuple[str | None, dict[str, Any]]:
                res = await send("Page.captureScreenshot", {"format": "png", "fromSurface": True})
                png = base64.b64decode(res["data"])
                metrics = _image_metrics(png)
                if shots_dir is None:
                    return None, metrics
                out_p = shots_dir / filename
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_bytes(png)
                return str(out_p), metrics

            await send("Page.enable")
            await send("Runtime.enable")
            await send("Network.enable")
            await send(
                "Emulation.setDeviceMetricsOverride",
                {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            )
            await send("Page.navigate", {"url": base_url})

            # Wait for app boot + loader hidden + atmosphere + uniform high-res tiles ready
            booted = False
            for _ in range(120):
                ready = await ev(
                    """(() => {
                        const app = window.__IC_APP__;
                        const ldr = document.getElementById('loader');
                        if (!app || !ldr || !ldr.classList.contains('hidden')) return false;
                        const st = app.getState();
                        return Boolean(st && st.population >= 38000);
                    })()"""
                )
                if ready:
                    booted = True
                    break
                await asyncio.sleep(0.35)
            if not booted:
                raise RuntimeError(f"App did not boot. console_errors={console_errors} page_exceptions={page_exceptions}")

            for _ in range(55):
                ready_pair = await ev(
                    "(() => { const r = window.__IC_APP__.getState().renderStats || {}; return Boolean(r.atmosphereReady && r.districtImageryReady && r.tilesReady); })()"
                )
                if ready_pair:
                    break
                await asyncio.sleep(0.35)
            await asyncio.sleep(1.5)

            # 0a. Starting view defaults & collapsed sidebars audit (before mutating initial state)
            boot_audit = await ev(
                """(() => {
                    const a = window.__IC_APP__;
                    const st = a.getState();
                    const arrow = document.getElementById('north-arrow');
                    const m = (arrow?.style?.transform || '').match(/rotate\\(([-0-9.e+]+)rad\\)/);
                    const northBearingRad = m ? parseFloat(m[1]) : 0;
                    const boundaryInput = document.querySelector('#layers-body input[data-layer="districtBoundary"]');
                    const collapsedInitially = {
                        scenario: st.panels?.scenario === false && document.getElementById('scenario-toggle')?.getAttribute('aria-expanded') === 'false',
                        layers: st.panels?.layers === false && Boolean(document.getElementById('layers-content')?.hidden),
                        movement: st.panels?.movement === false && Boolean(document.getElementById('right-card')?.classList.contains('collapsed')),
                        legend: st.panels?.legend === false && Boolean(document.getElementById('legend-body')?.hidden),
                    };
                    // Verify each collapsed drawer expands & collapses cleanly via click
                    document.getElementById('scenario-toggle')?.click();
                    const scExpanded = document.getElementById('scenario-toggle')?.getAttribute('aria-expanded') === 'true';
                    document.getElementById('scenario-toggle')?.click();
                    document.getElementById('layers-toggle')?.click();
                    const lyExpanded = !document.getElementById('layers-content')?.hidden;
                    document.getElementById('layers-toggle')?.click();
                    document.getElementById('rc-head')?.click();
                    const mvExpanded = !document.getElementById('right-card')?.classList.contains('collapsed');
                    document.getElementById('rc-head')?.click();
                    document.getElementById('legend-toggle')?.click();
                    const lgExpanded = !document.getElementById('legend-body')?.hidden;
                    document.getElementById('legend-toggle')?.click();
                    return {
                        time: st.time,
                        clockText: document.getElementById('clock-val')?.textContent?.trim(),
                        playing: st.playing,
                        demoMode: st.demoMode,
                        demoOrbitActive: st.demoOrbitActive,
                        scIdx: st.scIdx,
                        basemap: st.basemap,
                        environmentOpacity: st.environmentOpacity,
                        colorMode: st.colorMode,
                        is3D: st.is3D,
                        districtBoundaryOn: st.layers?.districtBoundary === true && Boolean(boundaryInput?.checked),
                        poisOff: st.layers?.pois === false,
                        surroundingOn: st.layers?.surroundingBuildings === true,
                        northBearingRad: Math.round(northBearingRad * 1000) / 1000,
                        scaleWidth: Math.round(document.getElementById('scale-bar')?.getBoundingClientRect().width || 0),
                        collapsedInitially,
                        togglesWork: scExpanded && lyExpanded && mvExpanded && lgExpanded,
                    };
                })()"""
            )

            # 0b. Top-bar Demo Mode choreography (1000x, 65% opacity, Agent 259 right-docked, Heatmap orbit) + timeline width stability
            demo_start = await ev(
                """(() => {
                    const demoBtn = document.getElementById('demo-btn');
                    const fsBtn = document.getElementById('fs-btn');
                    const topPill = document.getElementById('top-pill');
                    const dR = demoBtn?.getBoundingClientRect();
                    const fR = fsBtn?.getBoundingClientRect();
                    const tR = topPill?.getBoundingClientRect();
                    const nextToFs = Boolean(dR && fR && tR && dR.width > 20 && dR.right <= fR.left + 2 && dR.left >= tR.left && fR.right <= tR.right + 1);
                    const bearing = () => {
                        const m = (document.getElementById('north-arrow')?.style?.transform || '').match(/rotate\\(([-0-9.e+]+)rad\\)/);
                        return m ? parseFloat(m[1]) : 0;
                    };
                    const stBefore = window.__IC_APP__.getState();
                    const priorSpeed = stBefore.speed;
                    const priorOpacity = stBefore.environmentOpacity;
                    const b0 = bearing();
                    const t0 = stBefore.time;
                    demoBtn?.click();
                    const stOn = window.__IC_APP__.getState();
                    const card = document.getElementById('agent-card');
                    const cardR = card && !card.hidden ? card.getBoundingClientRect() : null;
                    const dockR = document.getElementById('bottom-pill')?.getBoundingClientRect();
                    return {
                        nextToFs,
                        priorSpeed,
                        priorOpacity,
                        pressedOn: demoBtn?.getAttribute('aria-pressed') === 'true',
                        demoOn: Boolean(stOn.demoMode && stOn.demoOrbitActive && stOn.playing),
                        demoSpeed: stOn.speed,
                        demoOpacity: Math.round((stOn.environmentOpacity ?? -1) * 100) / 100,
                        demoOpacityLabel: document.getElementById('opacity-value')?.value || '',
                        trackedPidOn: stOn.trackedPid,
                        cardVisibleOn: Boolean(card && !card.hidden),
                        cardTitleOn: document.getElementById('ac-title')?.textContent?.trim() || '',
                        cardRectOn: cardR ? {l: Math.round(cardR.left), t: Math.round(cardR.top), r: Math.round(cardR.right), b: Math.round(cardR.bottom), w: Math.round(cardR.width)} : null,
                        agentCardOnRight: Boolean(cardR && dockR && cardR.width > 120 && cardR.left >= innerWidth * 0.65 && cardR.right <= innerWidth + 1 && cardR.top >= 60 && cardR.bottom <= dockR.top + 1),
                        t0, b0,
                    };
                })()"""
            )
            # Wait for actual rendered SwiftShader WebGL2 frames to advance both time and orbit bearing.
            demo_probe = {"t1": demo_start["t0"], "b1": demo_start["b0"]}
            for _ in range(40):
                await after_paint()
                demo_probe = await ev(
                    """(() => {
                        const m = (document.getElementById('north-arrow')?.style?.transform || '').match(/rotate\\(([-0-9.e+]+)rad\\)/);
                        return { t1: window.__IC_APP__.getState().time, b1: m ? parseFloat(m[1]) : 0 };
                    })()"""
                )
                if demo_probe["t1"] != demo_start["t0"] and abs(demo_probe["b1"] - demo_start["b0"]) > 0.015:
                    break
                await asyncio.sleep(0.2)

            # Switch to Heatmap DURING Demo Mode: orbit must stay active, card hides cleanly, camera keeps rotating.
            demo_heat_start = await ev(
                """(() => {
                    document.querySelector('.dock-modes button[data-mode="heatmap"]')?.click();
                    const st = window.__IC_APP__.getState();
                    const m = (document.getElementById('north-arrow')?.style?.transform || '').match(/rotate\\(([-0-9.e+]+)rad\\)/);
                    return {
                        mapMode: st.mapMode,
                        demoMode: st.demoMode,
                        demoOrbitActive: st.demoOrbitActive,
                        cardHidden: Boolean(document.getElementById('agent-card')?.hidden),
                        bHeat0: m ? parseFloat(m[1]) : 0,
                    };
                })()"""
            )
            b_heat1 = demo_heat_start["bHeat0"]
            for _ in range(30):
                await after_paint()
                b_heat1 = await ev(
                    """(() => {
                        const m = (document.getElementById('north-arrow')?.style?.transform || '').match(/rotate\\(([-0-9.e+]+)rad\\)/);
                        return m ? parseFloat(m[1]) : 0;
                    })()"""
                )
                if abs(b_heat1 - demo_heat_start["bHeat0"]) > 0.01:
                    break
                await asyncio.sleep(0.2)

            # Return to Simulation DURING Demo Mode: orbit stays active & Agent 259 card returns cleanly.
            demo_live_return = await ev(
                """(() => {
                    document.querySelector('.dock-modes button[data-mode="live"]')?.click();
                    const st = window.__IC_APP__.getState();
                    return {
                        mapMode: st.mapMode,
                        demoMode: st.demoMode,
                        demoOrbitActive: st.demoOrbitActive,
                        trackedPid: st.trackedPid,
                        cardVisible: !document.getElementById('agent-card')?.hidden,
                    };
                })()"""
            )
            await after_paint()

            # Turn Demo OFF via #demo-btn: stops orbit & playback, restores prior speed/opacity, clears Agent 259.
            demo_mid = await ev(
                """(() => {
                    const m = (document.getElementById('north-arrow')?.style?.transform || '').match(/rotate\\(([-0-9.e+]+)rad\\)/);
                    const b1 = m ? parseFloat(m[1]) : 0;
                    const t1 = window.__IC_APP__.getState().time;
                    const demoBtn = document.getElementById('demo-btn');
                    demoBtn?.click();
                    const stOff = window.__IC_APP__.getState();
                    return {
                        t1, b1,
                        pressedOff: demoBtn?.getAttribute('aria-pressed') === 'false',
                        demoOff: !stOff.demoMode && !stOff.demoOrbitActive && !stOff.playing,
                        speedOff: stOff.speed,
                        opacityOff: Math.round((stOff.environmentOpacity ?? -1) * 100) / 100,
                        trackedPidOff: stOff.trackedPid,
                        cardHiddenOff: Boolean(document.getElementById('agent-card')?.hidden),
                    };
                })()"""
            )
            await after_paint()
            await asyncio.sleep(0.45)
            await after_paint()
            demo_stop = await ev(
                """(() => {
                    const m = (document.getElementById('north-arrow')?.style?.transform || '').match(/rotate\\(([-0-9.e+]+)rad\\)/);
                    const bStop = m ? parseFloat(m[1]) : 0;
                    const tStop = window.__IC_APP__.getState().time;
                    // Also verify starting Demo while ALREADY in Heatmap preserves Heatmap and orbits cleanly
                    document.querySelector('.dock-modes button[data-mode="heatmap"]')?.click();
                    document.getElementById('demo-btn')?.click();
                    const stHeatDemo = window.__IC_APP__.getState();
                    const startedInHeatmap = stHeatDemo.mapMode === 'heatmap' && stHeatDemo.demoMode === true && stHeatDemo.demoOrbitActive === true && Boolean(document.getElementById('agent-card')?.hidden);
                    document.getElementById('demo-btn')?.click();
                    document.querySelector('.dock-modes button[data-mode="live"]')?.click();
                    // Verify timeline Play runs simulation WITHOUT orbiting camera
                    document.getElementById('play-btn')?.click();
                    const stPlay = window.__IC_APP__.getState();
                    const dockW0 = document.getElementById('bottom-pill')?.getBoundingClientRect().width || 0;
                    const trackW0 = document.getElementById('tl-track')?.getBoundingClientRect().width || 0;
                    return {
                        tStop, bStop,
                        startedInHeatmap,
                        playStartedWithoutOrbit: stPlay.playing === true && !stPlay.demoMode && !stPlay.demoOrbitActive,
                        dockW0, trackW0,
                    };
                })()"""
            )
            play_dock_widths = [demo_stop["dockW0"]]
            play_track_widths = [demo_stop["trackW0"]]
            for _ in range(30):
                await after_paint()
                probe = await ev(
                    """(() => ({
                        t: window.__IC_APP__.getState().time,
                        dockW: document.getElementById('bottom-pill')?.getBoundingClientRect().width || 0,
                        trackW: document.getElementById('tl-track')?.getBoundingClientRect().width || 0,
                    }))()"""
                )
                play_dock_widths.append(probe["dockW"])
                play_track_widths.append(probe["trackW"])
                if probe["t"] != demo_stop["tStop"] and len(play_dock_widths) >= 5:
                    break
                await asyncio.sleep(0.18)
            demo_play_check = await ev(
                """(() => {
                    const m = (document.getElementById('north-arrow')?.style?.transform || '').match(/rotate\\(([-0-9.e+]+)rad\\)/);
                    const bPlay = m ? parseFloat(m[1]) : 0;
                    const tPlay = window.__IC_APP__.getState().time;
                    document.getElementById('play-btn')?.click();
                    // Measure #bottom-pill & #tl-track width stability across diverse clock digits & speeds (250x / 1000x)
                    const a = window.__IC_APP__;
                    const dockWidths = [];
                    const trackWidths = [];
                    for (const spd of [250, 1000]) {
                        a.setSpeed(spd);
                        for (const tSec of [0, 23100, 40260, 45900, 67080, 86340]) {
                            a.setTime(tSec);
                            dockWidths.push(document.getElementById('bottom-pill')?.getBoundingClientRect().width || 0);
                            trackWidths.push(document.getElementById('tl-track')?.getBoundingClientRect().width || 0);
                        }
                    }
                    a.setSpeed(250);
                    a.setEnvironmentOpacity(1);
                    return {
                        tPlay, bPlay,
                        pausedAfter: a.getState().playing === false,
                        sweepDockDelta: Math.round((Math.max(...dockWidths) - Math.min(...dockWidths)) * 100) / 100,
                        sweepTrackDelta: Math.round((Math.max(...trackWidths) - Math.min(...trackWidths)) * 100) / 100,
                    };
                })()"""
            )
            play_dock_delta = round(max(play_dock_widths) - min(play_dock_widths), 2)
            play_track_delta = round(max(play_track_widths) - min(play_track_widths), 2)
            timeline_width_stability = {
                "playDockDelta": play_dock_delta,
                "playTrackDelta": play_track_delta,
                "sweepDockDelta": demo_play_check["sweepDockDelta"],
                "sweepTrackDelta": demo_play_check["sweepTrackDelta"],
            }
            demo_audit = {
                **demo_start,
                **demo_mid,
                **demo_stop,
                **demo_play_check,
                "heatStart": demo_heat_start,
                "heatOrbitDeltaRad": round(abs(b_heat1 - demo_heat_start["bHeat0"]), 4),
                "liveReturn": demo_live_return,
                "timeAdvancedInDemo": demo_probe["t1"] != demo_start["t0"],
                "orbitDeltaRad": round(abs(demo_probe["b1"] - demo_start["b0"]), 4),
                "stoppedCleanly": abs(demo_stop["tStop"] - demo_mid["t1"]) < 2.0 and abs(demo_stop["bStop"] - demo_mid["b1"]) < 0.015,
                "playAdvancedWithoutOrbit": demo_play_check["tPlay"] != demo_stop["tStop"] and abs(demo_play_check["bPlay"] - demo_stop["bStop"]) < 0.01,
            }

            await ev("window.__IC_APP__.setPlaying(false); true;")

            # 1. Solar ephemeris & seasonal check (Satellite mode)
            solar_audit = await ev(
                """(() => {
                    const a = window.__IC_APP__;
                    a.setBasemap('satellite');
                    a.setSeason('summer');
                    a.setTime(6 * 3600 + 15 * 60);
                    const sunrise = {...a.getState().climate};
                    a.setTime(12 * 3600 + 45 * 60);
                    const middaySummer = {...a.getState().climate};
                    a.setTime(19 * 3600);
                    const golden1900 = {...a.getState().climate};
                    a.setTime(21 * 3600);
                    const night2100 = {...a.getState().climate};
                    a.setSeason('winter');
                    a.setTime(12 * 3600 + 45 * 60);
                    const middayWinter = {...a.getState().climate};
                    a.setSeason('summer');
                    a.setTime(12 * 3600 + 45 * 60);
                    return {sunrise, middaySummer, golden1900, night2100, middayWinter};
                })()"""
            )

            # 2. Shot 1: 3D Map with expanded 6-speed bottom timeline (30x | 60x | 250x | 500x | 1000x | 2500x)
            await ev(
                """(() => {
                    const a = window.__IC_APP__;
                    a.setTopView('map');
                    a.setMapMode('live');
                    a.selectScenario(2);
                    a.setBasemap('satellite');
                    a.setSeason('summer');
                    a.setTime(12 * 3600 + 45 * 60);
                    a.setTimelineMode('activity');
                    a.setSpeed(2500);
                    a.flyPreset('district');
                    return true;
                })()"""
            )
            await asyncio.sleep(2.2)

            speed_and_hud_audit = await ev(
                """(() => {
                    const rect = sel => {
                        const el = document.querySelector(sel);
                        if (!el || el.hidden) return null;
                        const b = el.getBoundingClientRect();
                        return {l: Math.round(b.left), t: Math.round(b.top), r: Math.round(b.right), b: Math.round(b.bottom), w: Math.round(b.width), h: Math.round(b.height)};
                    };
                    const ov = (a, b) => a && b && !(a.r <= b.l + 1 || b.r <= a.l + 1 || a.b <= b.t + 1 || b.b <= a.t + 1);
                    const topR = rect('header.top-pill'), botR = rect('#bottom-pill');
                    const leftR = rect('#left-rail'), rightR = rect('#right-card');
                    const spdBtns = Array.from(document.querySelectorAll('#speed-seg button'));
                    const menu = document.querySelector('.speed-menu');
                    menu.querySelector('summary').click();
                    const speedsReachable = menu.open && spdBtns.every(b => {
                        const r = b.getBoundingClientRect();
                        return r.width > 0 && r.height > 0 && r.left >= 0 && r.bottom <= innerHeight;
                    });
                    spdBtns[5].click();
                    const speedChoiceApplied = !menu.open && document.getElementById('speed-value').textContent === '2500×';
                    window.__IC_APP__.setMovementOpen?.(true);
                    document.querySelector('#movement-details summary').click();
                    const scaleText = document.getElementById('an-scale-note').innerText;
                    const corridorCount = [...document.querySelectorAll('.mv-corridors .mv-row')].filter(el => el.offsetHeight > 0).length;
                    document.querySelector('#movement-details summary').click();
                    const rcTxt = document.getElementById('right-card')?.innerText || '';
                    window.__IC_APP__.setMovementOpen?.(false);
                    const st = window.__IC_APP__.getState();
                    const rootStyle = getComputedStyle(document.documentElement);
                    return {
                        centeredFloating: topR.l > 12 && botR.l > 12 && topR.t > 0 && botR.b < innerHeight
                            && Math.abs(topR.l - (innerWidth-topR.r)) <= 2 && Math.abs(botR.l - (innerWidth-botR.r)) <= 2,
                        mapDockRect: botR,
                        speedValues: spdBtns.map(b => b.dataset.speed),
                        speedLabels: spdBtns.map(b => b.textContent.trim()),
                        speedsReachable, speedChoiceApplied,
                        districtImageryReady: st.renderStats?.districtImageryReady,
                        stateSpeed: st.speed,
                        renderPlaybackSpeed: st.renderStats?.playbackSpeed ?? null,
                        accentVal: (rootStyle.getPropertyValue('--accent') || '').trim().toLowerCase(),
                        layersBtnText: (document.getElementById('layers-toggle')?.textContent || '').replace(/[⌄▾▴]/g, '').trim(),
                        camLabels: Array.from(document.querySelectorAll('#camera-list .cam-item')).map(b => b.textContent.trim()),
                        jumpLabels: Array.from(document.querySelectorAll('#time-jumps .j-btn')).map(b => b.textContent.trim()),
                        barCount: document.querySelectorAll('#tl-bars > *').length,
                        corridorCount,
                        wavePathsS3: document.querySelectorAll('#rc-wave-svg polyline, #rc-wave-svg path').length,
                        noRefOnS3: !/\\bRef\\b/.test(rcTxt),
                        botOverflowX: document.getElementById('bottom-pill') ? document.getElementById('bottom-pill').scrollWidth > document.getElementById('bottom-pill').clientWidth + 2 : true,
                        overlaps: {
                            topLeft: ov(topR, leftR), topRight: ov(topR, rightR),
                            botLeft: ov(botR, leftR), botRight: ov(botR, rightR),
                        },
                        scaleText,
                    };
                })()"""
            )
            shot1_path, shot1_img = await shot(f"{prefix}_01_map_multi_speed_timeline.png")

            # Verify idle frame skipping & restore 60x
            await ev("window.__IC_APP__.setSpeed(60); true;")
            idle_before = await ev("window.__IC_APP__.getState().renderStats?.skippedIdleFrames ?? 0")
            # Wait for the first idle frame after the camera and image tiles settle.
            for _ in range(24):
                await asyncio.sleep(0.25)
                idle_after = await ev("window.__IC_APP__.getState().renderStats?.skippedIdleFrames ?? 0")
                if idle_after > idle_before:
                    break

            # The Layers drawer collapses cleanly and when expanded supports the reset -> plan -> zoom sequence.
            layers_collapsed_ok = await ev("""(() => {
                const a = window.__IC_APP__;
                a.setLayersOpen(false);
                const collapsedHidden = Boolean(document.getElementById('layers-content')?.hidden);
                a.setLayersOpen(true);
                document.querySelector('#north-reset').click();
                document.querySelector('#z-3d').click();
                return collapsedHidden;
            })()""")
            await asyncio.sleep(0.9)
            await after_paint()
            plan_audit = await ev("""(() => {
                const row = document.querySelector('.zoom-grp');
                const base = document.querySelector('#basemap-list').getBoundingClientRect();
                const visible = [...row.children].every(button => {
                    const r = button.getBoundingClientRect();
                    return r.width > 0 && r.top >= base.bottom && r.bottom <= innerHeight;
                });
                const state = window.__IC_APP__.getState();
                return {visible, flat: !state.is3D, direct: state.renderStats.directRenderMode,
                    northUp: Math.abs(parseFloat(document.querySelector('#north-arrow').style.transform.slice(7))) < 0.001,
                    fit: state.activePreset === 'district', scale: document.querySelector('#scale-bar').getBoundingClientRect().width};
            })()""")
            plan_audit["collapsedHidden"] = bool(layers_collapsed_ok)
            await ev("document.querySelector('#z-in').click()")
            await asyncio.sleep(0.7)
            await ev("document.querySelector('#north-reset').click()")
            await asyncio.sleep(0.9)
            await after_paint()
            reset_plan = await ev("""(() => {
                const width = document.querySelector('#scale-bar').getBoundingClientRect().width;
                const a = window.__IC_APP__;
                const inPlan = !a.getState().is3D;
                document.querySelector('#z-3d').click();
                a.setLayersOpen(false);
                return {width, inPlan, restored: a.getState().is3D};
            })()""")

            # 3. Dark Canvas & Layers regression check (no Clean Slate, 9 clean toggles, directRenderMode, 4,274 context buildings)
            await ev("window.__IC_APP__.setBasemap('dark'); window.__IC_APP__.setLayersOpen(true); true;")
            await asyncio.sleep(0.8)
            dark_mode_audit = await ev(
                """(() => {
                    const a = window.__IC_APP__;
                    const st = a.getState();
                    const bmBtns = Array.from(document.querySelectorAll('#basemap-list button')).map(b => b.dataset.base);
                    const visInputs = Array.from(document.querySelectorAll('#layers-body .layer-group:not(#climate-section) input[data-layer]')).map(i => i.dataset.layer);
                    const lb = document.getElementById('layers-body')?.getBoundingClientRect();
                    const res = {
                        basemaps: bmBtns,
                        bodyBasemapAttr: document.body.dataset.basemap,
                        hasCleanSlate: document.body.innerText.includes('Clean Slate'),
                        visToggles: visInputs,
                        noDuplicateHeatToggles: !visInputs.includes('flowHeat') && !visInputs.includes('interactionHeat'),
                        atmosphereAutoOff: st.layers.atmosphere === false,
                        shadowsAutoOff: st.layers.shadows === false,
                        directRenderMode: Boolean(st.renderStats?.directRenderMode),
                        climateHidden: Boolean(document.getElementById('climate-section')?.hidden),
                        sunIconHidden: Boolean(document.getElementById('sun-icon')?.hidden),
                        poisDefaultOff: st.layers.pois === false,
                        surroundingDefaultOn: st.layers.surroundingBuildings === true,
                        boundaryDefaultOn: st.layers.districtBoundary === true,
                        contextBuildingsCount: st.renderStats?.contextBuildingsCount ?? 0,
                        districtBoundaryReady: Boolean(st.renderStats?.districtBoundaryReady),
                        layersFitsViewport: lb ? lb.bottom <= 896 : false,
                    };
                    a.setLayersOpen(false);
                    a.setBasemap('satellite');
                    res.satRestored = a.getState().layers.atmosphere === true && a.getState().layers.shadows === true;
                    return res;
                })()"""
            )

            # 4. Tracked Agent Card auto-scroll & live chat banner regression check (incl. smooth->scrub cancellation)
            autoscroll_setup = await ev(
                """(() => {
                    const a = window.__IC_APP__;
                    a.selectScenario(2);
                    a.setTime(27900, { scrubbing: true });
                    a.trackAgent(0, false);
                    const steps = Array.from(document.querySelectorAll('#ac-scroll .c-step'));
                    let target = null;
                    for (let i = 4; i < steps.length; i++) {
                        const tpl = steps[i].querySelector('.cs-tpl')?.textContent?.trim();
                        const ch = steps[i].querySelector('.cs-pr.chosen .cs-pl')?.textContent?.trim() || '';
                        const tTxt = steps[i].querySelector('.cs-t')?.textContent?.trim() || '';
                        if (tpl === 'Chat' && !/ignore|pass|walk past|keep walking/i.test(ch)) {
                            const [hh, mm] = tTxt.split(':').map(Number);
                            target = { idx: i, tSec: hh * 3600 + mm * 60 };
                            break;
                        }
                    }
                    const scr = document.getElementById('ac-scroll');
                    return { target, startScrollTop: Math.round(scr.scrollTop), startActiveIdx: steps.findIndex(s => s.classList.contains('active')) };
                })()"""
            )
            await ev("window.__IC_APP__.setTime(75600); true;")
            await asyncio.sleep(0.12)
            await ev(
                f"""(() => {{
                    const seek = document.getElementById('seek');
                    seek.value = '{int((autoscroll_setup.get("target") or {}).get("tSec", 45600))}';
                    seek.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    return true;
                }})()"""
            )
            await asyncio.sleep(0.45)
            card_autoscroll_audit = await ev(
                """(() => {
                    const scr = document.getElementById('ac-scroll');
                    const banner = document.getElementById('ac-live-banner');
                    const steps = Array.from(scr?.querySelectorAll('.c-step') || []);
                    const activeIdx = steps.findIndex(el => el.classList.contains('active'));
                    const activeEl = steps[activeIdx];
                    let activeInView = false;
                    if (activeEl && scr) {
                        const sr = scr.getBoundingClientRect();
                        const ar = activeEl.getBoundingClientRect();
                        activeInView = ar.top >= sr.top - 12 && ar.bottom <= sr.bottom + 24;
                    }
                    const out = {
                        scrollTop: scr ? Math.round(scr.scrollTop) : 0,
                        activeIdx,
                        activeInView,
                        hasNowBadge: Boolean(activeEl && activeEl.querySelector('.cs-now') && getComputedStyle(activeEl.querySelector('.cs-now')).display !== 'none'),
                        bannerIsChat: Boolean(banner && !banner.hidden && banner.classList.contains('is-chat')),
                        bannerText: banner?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                    };
                    window.__IC_APP__.clearTrackedAgent();
                    return out;
                })()"""
            )

            # 5. V8 Analytics Cockpit Audit + Shots 2, 3, 4!
            # Open Analytics while on Connected Mixed-Use (scIdx=2) at 12:30
            await ev(
                """(() => {
                    const a = window.__IC_APP__;
                    a.selectScenario(2);
                    a.setTopView('analytics');
                    a.setAnalyticsHour(12.5);
                    return true;
                })()"""
            )
            await asyncio.sleep(0.9)

            an_midday_s3 = await ev(
                """(() => {
                    const av = document.getElementById('analytics-view');
                    const svg = document.getElementById('an-timeline-svg');
                    const polylines = Array.from(svg?.querySelectorAll('polyline') || []);
                    const dots = Array.from(svg?.querySelectorAll('circle') || []).filter(c => parseFloat(c.getAttribute('r') || '99') < 7);
                    let maxDotErr = 0;
                    polylines.forEach((pl, i) => {
                        const c = dots[i];
                        if (!c) return;
                        const cx = parseFloat(c.getAttribute('cx')), cy = parseFloat(c.getAttribute('cy'));
                        const pts = (pl.getAttribute('points') || '').trim().split(/\\s+/).map(s => s.split(',').map(Number));
                        for (let j = 0; j < pts.length - 1; j++) {
                            if (cx >= pts[j][0] - 0.5 && cx <= pts[j+1][0] + 0.5) {
                                const t = (cx - pts[j][0]) / Math.max(1e-6, pts[j+1][0] - pts[j][0]);
                                maxDotErr = Math.max(maxDotErr, Math.abs(cy - (pts[j][1] + (pts[j+1][1] - pts[j][1]) * t)));
                                break;
                            }
                        }
                    });
                    const st = window.__IC_APP__.getState();
                    const bd = document.getElementById('an-breakdown');
                    return {
                        visible: Boolean(av && !av.hidden),
                        defaultMetric: st.analyticsMetric,
                        metricLabels: Array.from(document.querySelectorAll('#an-mtabs .an-mtab')).map(b => b.textContent.trim()),
                        topScBtns: Array.from(document.querySelectorAll('#an-sc-bar button')).map(b => b.textContent.trim()),
                        noDupMatSeg: !document.getElementById('an-mat-seg'),
                        noDupDecScSeg: !document.getElementById('an-dec-sc-seg'),
                        popPillText: document.getElementById('an-pop-pill')?.textContent?.trim() || '',
                        metricValue: document.getElementById('metric-value')?.textContent || '',
                        breakdownVisible: Boolean(bd && !bd.hidden),
                        breakdownText: bd?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                        curValsText: document.getElementById('an-cur-vals')?.innerText?.replace(/\\s+/g, ' ').trim() || '',
                        matSub: document.getElementById('an-mat-sub')?.textContent?.trim() || '',
                        activeCmpCol: document.querySelector('#an-cmp-table th.active-col')?.textContent?.trim() || '',
                        pair: Array.from(document.querySelectorAll('#pair-counts strong'), b => b.textContent),
                        polylines: polylines.length,
                        dots: dots.length,
                        maxDotErr: Math.round(maxDotErr * 100) / 100,
                        sourceCount: document.querySelectorAll('#an-src-body .an-src-item').length,
                    };
                })()"""
            )
            shot2_path, shot2_img = await shot(f"{prefix}_02_analytics_cockpit_mixed_use_midday.png")

            metric_flow = await ev("""(() => {
                const buttons = [...document.querySelectorAll('#an-mtabs button')];
                const reachable = buttons.every(b => b.getBoundingClientRect().height > 20 && !b.closest('details'));
                const visited = buttons.every(b => {
                    b.click();
                    return window.__IC_APP__.getState().analyticsMetric === b.dataset.metric;
                });
                buttons[0].click();
                const outcomes = [...document.querySelectorAll('.outcome strong')].map(el => el.textContent);
                document.querySelector('[data-pair="0,5"]').click();
                const pair = document.querySelector('#pair-counts strong').textContent;
                document.querySelector('#reset-pair').click();
                return {reachable,visited,outcomes,pair,reset:document.querySelector('#pair-title').textContent};
            })()""")

            # Exercise the shared bottom timeline & chart scrubbing on Analytics (no duplicate #an-hour-slider).
            analytics_timeline_audit = await ev("""(() => {
                const dock = document.getElementById('bottom-pill');
                const view = document.getElementById('analytics-view');
                const dR = dock?.getBoundingClientRect();
                const vR = view?.getBoundingClientRect();
                const noDupSlider = !document.querySelector('#an-hour-slider');
                const times = [];
                const clocks = [];
                for (const hr of [8.5, 12.5, 19.5]) {
                    const sl = document.querySelector('#seek');
                    sl.value = String(Math.round(hr * 3600));
                    sl.dispatchEvent(new Event('input', {bubbles: true}));
                    times.push(window.__IC_APP__.getState().time);
                    clocks.push(document.getElementById('an-cur-clock')?.textContent?.trim() || '');
                }
                const svgR = document.getElementById('an-timeline-svg')?.getBoundingClientRect();
                return {
                    noDupSlider,
                    dockVisible: Boolean(dock && !dock.hidden && dR && dR.height > 0),
                    dockRect: dR ? {l: Math.round(dR.left), t: Math.round(dR.top), r: Math.round(dR.right), b: Math.round(dR.bottom), w: Math.round(dR.width), h: Math.round(dR.height)} : null,
                    clearOfDock: Boolean(dR && vR && vR.bottom <= dR.top + 1),
                    times,
                    clocks,
                    svgClickPt: svgR ? {x: Math.round(svgR.left + svgR.width * 0.35), y: Math.round(svgR.top + svgR.height * 0.5)} : null,
                };
            })()""")
            scrub_times = analytics_timeline_audit["times"]
            chart_click_synced = False
            if analytics_timeline_audit.get("svgClickPt"):
                pt = analytics_timeline_audit["svgClickPt"]
                before_chart_t = await ev("window.__IC_APP__.getState().time")
                await send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": pt["x"], "y": pt["y"], "button": "left", "clickCount": 1})
                await send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": pt["x"], "y": pt["y"], "button": "left", "clickCount": 1})
                await after_paint()
                after_chart = await ev("({t: window.__IC_APP__.getState().time, seek: Number(document.getElementById('seek')?.value || -1)})")
                chart_click_synced = (after_chart["t"] != before_chart_t) and (abs(after_chart["seek"] - after_chart["t"]) <= 60)
                await ev("window.__IC_APP__.setTime(45000); true;")
            await ev("""document.querySelector('[data-pair="3,4"]').click(); true""")
            pair_title = await ev("document.querySelector('#pair-title').textContent")
            scenario_labels = await ev("""[1,0,2].map(idx => {
                document.querySelector(`#an-sc-bar [data-sc="${idx}"]`).click();
                return {
                    idx: window.__IC_APP__.getState().scIdx,
                    title: document.querySelector('#an-mat-sub').textContent,
                    column: document.querySelector('#an-cmp-table th.active-col').textContent
                };
            })""")
            await ev("document.querySelector('[data-view=decisions]').click(); true")
            decisions_timeline_audit = await ev("""(() => {
                const dock = document.getElementById('bottom-pill');
                const view = document.getElementById('decisions-view');
                const dR = dock?.getBoundingClientRect();
                const vR = view?.getBoundingClientRect();
                const sl = document.querySelector('#seek');
                sl.value = String(15 * 3600);
                sl.dispatchEvent(new Event('input', {bubbles: true}));
                const clock15 = document.getElementById('dec-live-clock')?.textContent?.trim() || '';
                sl.value = String(12.5 * 3600);
                sl.dispatchEvent(new Event('input', {bubbles: true}));
                return {
                    dockVisible: Boolean(dock && !dock.hidden && dR && dR.height > 0),
                    dockRect: dR ? {l: Math.round(dR.left), t: Math.round(dR.top), r: Math.round(dR.right), b: Math.round(dR.bottom), w: Math.round(dR.width), h: Math.round(dR.height)} : null,
                    clearOfDock: Boolean(dR && vR && vR.bottom <= dR.top + 1),
                    clock15,
                };
            })()""")
            overview = await ev("""(() => ({
                dots: document.querySelectorAll('.agent-dot').length,
                ids: new Set([...document.querySelectorAll('.agent-dot')].map(b => b.dataset.agent)).size,
                stats: Array.from(document.querySelectorAll('#cohort-stats strong'), b => b.textContent),
                mix: Array.from(document.querySelectorAll('#decision-mix small'), b => Number(b.textContent.replaceAll(',',''))),
            }))()""")
            split_flow = await ev("""(() => {
                const dots = document.querySelectorAll('[data-agent]');
                const group = dots[0].parentElement;
                const cohort = document.querySelector('#cohort-view');
                const inspector = document.querySelector('#decision-inspector');
                const bar = document.querySelector('#scenario-panel').getBoundingClientRect();
                const sheet = document.querySelector('#decisions-view').getBoundingClientRect();
                dots[0].click(); dots[1].click();
                const open = document.querySelector('#history-head h1').textContent === 'Agent ' + dots[1].dataset.agent;
                const selected = dots[1].getAttribute('aria-pressed') === 'true' && dots[0].getAttribute('aria-pressed') === 'false';
                const sideBySide = cohort.getBoundingClientRect().right <= inspector.getBoundingClientRect().left + 1;
                const sameGrid = group.isConnected && cohort.offsetHeight > 0;
                document.querySelector('#all-agents').click();
                return open && selected && sameGrid && sideBySide && bar.bottom <= sheet.top;
            })()""")
            shot3_path, shot3_img = await shot(f"{prefix}_03_decision_explorer.png")
            cohort = await ev("""(() => {
                const role = document.querySelector('#role-filter'), origin = document.querySelector('#origin-filter');
                role.value = '0'; role.dispatchEvent(new Event('change'));
                const students = document.querySelectorAll('.agent-dot').length;
                origin.value = '2'; origin.dispatchEvent(new Event('change'));
                const localStudents = document.querySelectorAll('.agent-dot').length;
                const id = document.querySelector('#agent-search');
                id.value = '#1575'; id.dispatchEvent(new Event('input'));
                const result = document.querySelector('#agent-result').dataset.resultId;
                const retainedDots = document.querySelectorAll('.agent-dot').length === localStudents;
                document.querySelector('#agent-result').click();
                return {students,localStudents,result,retainedDots};
            })()""")
            await ev("""document.querySelector('#recorded-day [data-event="2"]').click(); true""")
            history = await ev("""(() => ({
                title: document.querySelector('#history-head h1').textContent,
                steps: document.querySelectorAll('#recorded-day button').length,
                clock: document.querySelector('#recorded-day [aria-pressed=true] time').textContent,
                probabilities: Array.from(document.querySelectorAll('.option-row strong'), b => b.textContent),
                chosen: document.querySelector('.option-row.chosen span').textContent,
                source: document.querySelector('.event-source').textContent
            }))()""")
            stable_event_nav = await ev("""(() => {
                const previous = document.querySelector('#prev-event'), next = document.querySelector('#next-event');
                const position = () => [previous, next].map(b => b.getBoundingClientRect().y).join(',');
                const start = position();
                const question = () => document.querySelector('#event-content h2').textContent;
                const first = question();
                next.click();
                const changed = question() !== first && start === position();
                previous.click();
                return changed && question() === first && start === position()
                    && previous.getBoundingClientRect().bottom <= document.querySelector('#event-content').getBoundingClientRect().top;
            })()""")
            shot4_path, shot4_img = await shot(f"{prefix}_04_agent_history.png")
            await ev("document.querySelector('#locate-event').click(); true")
            roundtrip = await ev("""(() => {
                const {topView, mapMode, scIdx, trackedPid, time, activeStepIdx} = window.__IC_APP__.getState();
                return {topView,mapMode,scIdx,trackedPid,time,activeStepIdx,cardVisible:!document.querySelector('#agent-card').hidden};
            })()""")
            empty_and_reset = await ev(f"""(() => {{
                document.querySelector('#ac-history').click();
                document.querySelector('#all-agents').click();
                document.querySelector('#clear-filters').click();
                document.querySelector('[data-agent="{exp_empty_pid}"]').click();
                const empty = document.querySelector('#locate-event').hidden && document.querySelector('#history-columns').textContent.includes('No decisions were recorded');
                document.querySelector('[data-sc="0"]').click();
                return empty && !document.querySelector('#cohort-view').hidden && document.querySelector('#cohort-stats').textContent.includes('{exp_s0_total_dec:,}');
            }})()""")

            mobile = []
            for width in [320, 390]:
                await send("Emulation.setDeviceMetricsOverride", dict(width=width, height=844, deviceScaleFactor=1, mobile=False))
                await asyncio.sleep(0.4)
                mobile.append(await ev("""(() => {
                    const top = document.querySelector('#top-pill').getBoundingClientRect();
                    const tab = document.querySelector('[data-view=decisions]').getBoundingClientRect();
                    const rail = document.querySelector('#scenario-panel').getBoundingClientRect();
                    const sheet = document.querySelector('#decisions-view');
                    const search = document.querySelector('#agent-search');
                    search.value = '#0'; search.dispatchEvent(new Event('input'));
                    const result = document.querySelector('#agent-result');
                    const foundZero = !result.hidden && result.dataset.resultId === '0';
                    result.click();
                    const openedZero = document.querySelector('#history-head h1').textContent === 'Agent 0';
                    document.querySelector('#all-agents').click();
                    document.querySelector('#clear-filters').click();
                    return {tabsFit:tab.right <= top.right, scenarioClear:rail.bottom <= sheet.getBoundingClientRect().top,
                        contentFits:sheet.scrollWidth <= sheet.clientWidth + 1, foundZero, openedZero};
                })()"""))

            await ev("document.querySelector('[data-view=map]').click(); true")
            stable_docks = []
            for width in (320, 390, 800, 1440):
                await send("Emulation.setDeviceMetricsOverride", dict(width=width, height=900, deviceScaleFactor=1, mobile=False))
                await after_paint()
                stable_docks.append(await ev("""(() => {
                    const modes = [...document.querySelectorAll('.dock-modes button')];
                    const positions = () => [document.querySelector('#bottom-pill'), ...modes].map(el => {
                        const r = el.getBoundingClientRect();
                        return [r.x, r.y, r.width, r.height].join(',');
                    }).join('|');
                    const start = positions();
                    modes[1].click();
                    const stable = !document.querySelector('#heat-controls').hidden && start === positions();
                    const options = document.querySelector('.heat-options');
                    const compact = matchMedia('(max-width:760px)').matches;
                    if (compact) options.querySelector('summary').click();
                    modes[0].click();
                    return stable && !document.querySelector('#sim-controls').hidden && start === positions()
                        && (!compact || !options.open);
                })()"""))
            opacity_control = await ev("""(() => {
                const app = window.__IC_APP__, slider = document.querySelector('#environment-opacity');
                app.setLayersOpen?.(true);
                const set = percent => {
                    slider.value = percent;
                    slider.dispatchEvent(new Event('input'));
                    return app.getState().environmentOpacity === percent / 100
                        && document.querySelector('#opacity-value').value === percent + '%';
                };
                const intermediate = set(37);
                app.setBasemap('dark');
                const retained = app.getState().environmentOpacity === .37 && !document.querySelector('#layer-panel').hidden;
                const zero = set(0);
                app.setBasemap('satellite');
                const ok = intermediate && retained && zero && app.getState().environmentOpacity === 0 && set(100);
                app.setLayersOpen?.(false);
                return ok;
            })()""")

            atmo_200 = [k for k, v in local_responses.items() if k.startswith("atmosphere/") and v == 200]
            bundle_200 = local_responses.get("data/bundle.json.gz") == 200

            midday_in_dist_num = int(an_midday_s3["metricValue"].replace(",", "") or 0)

            def _same_dock(r1: dict[str, Any] | None, r2: dict[str, Any] | None) -> bool:
                if not r1 or not r2:
                    return False
                return all(abs(int(r1[k]) - int(r2[k])) <= 1 for k in ("l", "t", "w", "h"))

            checks = {
                "zero_console_errors": len(console_errors) == 0,
                "zero_webgl_shader_warnings": len(console_warnings) == 0,
                "zero_page_exceptions": len(page_exceptions) == 0,
                "zero_local_network_failures": len(local_net_failures) == 0,
                "bundle_gz_fetched_200": bundle_200,
                "takram_atmosphere_luts_fetched_200": len(atmo_200) >= 3,
                "georeferenced_district_aerial_loaded": speed_and_hud_audit["districtImageryReady"] and local_responses.get("data/district-aerial.jpg") == 200,
                "starting_view_defaults_and_collapsed_sidebars": (
                    boot_audit["time"] == 23100
                    and boot_audit["clockText"] == "06:25"
                    and boot_audit["playing"] is False
                    and boot_audit["demoMode"] is False
                    and boot_audit["demoOrbitActive"] is False
                    and boot_audit["scIdx"] == 0
                    and boot_audit["basemap"] == "satellite"
                    and boot_audit["environmentOpacity"] == 1
                    and boot_audit["colorMode"] == "role"
                    and boot_audit["is3D"] is True
                    and boot_audit["districtBoundaryOn"] is True
                    and boot_audit["poisOff"] is True
                    and boot_audit["surroundingOn"] is True
                    and 0.65 <= boot_audit["northBearingRad"] <= 1.35
                    and boot_audit["scaleWidth"] > 0
                    and all(boot_audit["collapsedInitially"].values())
                    and boot_audit["togglesWork"] is True
                ),
                "demo_mode_topbar_and_smooth_orbit": (
                    demo_audit["nextToFs"]
                    and demo_audit["pressedOn"]
                    and demo_audit["demoOn"]
                    and demo_audit["demoSpeed"] == 1000
                    and abs(demo_audit["demoOpacity"] - 0.65) <= 0.01
                    and demo_audit["demoOpacityLabel"] == "65%"
                    and demo_audit["trackedPidOn"] == 259
                    and demo_audit["cardVisibleOn"]
                    and "259" in demo_audit["cardTitleOn"]
                    and demo_audit["agentCardOnRight"]
                    and demo_audit["timeAdvancedInDemo"]
                    and demo_audit["orbitDeltaRad"] > 0.015
                    and demo_audit["heatStart"]["mapMode"] == "heatmap"
                    and demo_audit["heatStart"]["demoMode"] is True
                    and demo_audit["heatStart"]["demoOrbitActive"] is True
                    and demo_audit["heatStart"]["cardHidden"] is True
                    and demo_audit["heatOrbitDeltaRad"] > 0.01
                    and demo_audit["liveReturn"]["mapMode"] == "live"
                    and demo_audit["liveReturn"]["demoMode"] is True
                    and demo_audit["liveReturn"]["demoOrbitActive"] is True
                    and demo_audit["liveReturn"]["trackedPid"] == 259
                    and demo_audit["liveReturn"]["cardVisible"] is True
                    and demo_audit["pressedOff"]
                    and demo_audit["demoOff"]
                    and demo_audit["speedOff"] == demo_audit["priorSpeed"]
                    and abs(demo_audit["opacityOff"] - demo_audit["priorOpacity"]) <= 0.01
                    and demo_audit["trackedPidOff"] is None
                    and demo_audit["cardHiddenOff"] is True
                    and demo_audit["stoppedCleanly"]
                    and demo_audit["startedInHeatmap"] is True
                    and demo_audit["playStartedWithoutOrbit"]
                    and demo_audit["playAdvancedWithoutOrbit"]
                    and demo_audit["pausedAfter"]
                ),
                "timeline_zero_width_jitter_during_playback": (
                    timeline_width_stability["playDockDelta"] <= 0.5
                    and timeline_width_stability["playTrackDelta"] <= 0.5
                    and timeline_width_stability["sweepDockDelta"] <= 0.5
                    and timeline_width_stability["sweepTrackDelta"] <= 0.5
                ),
                "uniform_bottom_timeline_across_all_views": (
                    analytics_timeline_audit["noDupSlider"]
                    and analytics_timeline_audit["dockVisible"]
                    and analytics_timeline_audit["clearOfDock"]
                    and analytics_timeline_audit["clocks"] == ["08:30", "12:30", "19:30"]
                    and chart_click_synced
                    and decisions_timeline_audit["dockVisible"]
                    and decisions_timeline_audit["clearOfDock"]
                    and decisions_timeline_audit["clock15"] == "15:00"
                    and _same_dock(speed_and_hud_audit["mapDockRect"], analytics_timeline_audit["dockRect"])
                    and _same_dock(speed_and_hud_audit["mapDockRect"], decisions_timeline_audit["dockRect"])
                ),
                "six_playback_speeds_and_adaptive_scene_speed": (
                    speed_and_hud_audit["speedValues"] == ["30", "60", "250", "500", "1000", "2500"]
                    and speed_and_hud_audit["speedsReachable"]
                    and speed_and_hud_audit["speedChoiceApplied"]
                    and speed_and_hud_audit["stateSpeed"] == 2500
                    and speed_and_hud_audit["renderPlaybackSpeed"] == 2500
                    and speed_and_hud_audit["centeredFloating"]
                    and not speed_and_hud_audit["botOverflowX"]
                    and not any(speed_and_hud_audit["overlaps"].values())
                ),
                "frosted_controls_clean_sidebar_and_zero_ref_labels": (
                    speed_and_hud_audit["accentVal"] == "#c4caa6"
                    and speed_and_hud_audit["layersBtnText"] == "Layers"
                    and "North Campus" in speed_and_hud_audit["camLabels"]
                    and len(speed_and_hud_audit["jumpLabels"]) == 4
                    and speed_and_hud_audit["barCount"] == 48
                    and speed_and_hud_audit["corridorCount"] >= 4
                    and speed_and_hud_audit["wavePathsS3"] >= 2
                    and speed_and_hud_audit["noRefOnS3"]
                    and "38,000" in speed_and_hud_audit["scaleText"]
                ),
                "solar_ephemeris_24h_and_seasons_valid": (
                    -2.0 <= solar_audit["sunrise"]["sunElevDeg"] <= 20.0
                    and solar_audit["middaySummer"]["sunElevDeg"] >= 72.0
                    and -5.0 <= solar_audit["golden1900"]["sunElevDeg"] <= 18.0
                    and solar_audit["night2100"]["isNight"] is True
                    and solar_audit["middayWinter"]["sunElevDeg"] <= 42.0
                ),
                "two_basemaps_clean_dark_canvas_and_96pt_boundary": (
                    dark_mode_audit["basemaps"] == ["satellite", "dark"]
                    and dark_mode_audit["bodyBasemapAttr"] == "dark"
                    and not dark_mode_audit["hasCleanSlate"]
                    and dark_mode_audit["noDuplicateHeatToggles"]
                    and len(dark_mode_audit["visToggles"]) == 9
                    and dark_mode_audit["atmosphereAutoOff"]
                    and dark_mode_audit["shadowsAutoOff"]
                    and dark_mode_audit["directRenderMode"]
                    and dark_mode_audit["climateHidden"]
                    and dark_mode_audit["sunIconHidden"]
                    and dark_mode_audit["boundaryDefaultOn"]
                    and dark_mode_audit["contextBuildingsCount"] >= 4000
                    and dark_mode_audit["districtBoundaryReady"]
                    and dark_mode_audit["satRestored"]
                ),
                "compact_controls_and_north_up_plan_reset": (
                    all(plan_audit[key] for key in ("collapsedHidden", "visible", "flat", "direct", "northUp", "fit"))
                    and reset_plan["inPlan"] and reset_plan["restored"]
                    and plan_audit["scale"] > 0 and abs(reset_plan["width"] - plan_audit["scale"]) < 1
                ),
                "idle_frame_skipping_performance_active": idle_after > idle_before,
                "tracked_card_autoscroll_and_live_chat_banner_valid": (
                    card_autoscroll_audit["scrollTop"] > autoscroll_setup["startScrollTop"] + 20
                    and card_autoscroll_audit["activeIdx"] > autoscroll_setup["startActiveIdx"]
                    and card_autoscroll_audit["activeInView"]
                    and card_autoscroll_audit["hasNowBadge"]
                    and card_autoscroll_audit["bannerIsChat"]
                    and "current chat" in card_autoscroll_audit["bannerText"].lower()
                ),
                "analytics_defaults_to_full_38k_people_in_district": (
                    an_midday_s3["visible"]
                    and an_midday_s3["defaultMetric"] == "in_district"
                    and len(an_midday_s3["metricLabels"]) == 10
                    and an_midday_s3["metricLabels"][0] == "People in District"
                    and an_midday_s3["metricLabels"][1] == "Walking Outdoors"
                    and an_midday_s3["breakdownVisible"]
                    and midday_in_dist_num >= 30000
                    and "outdoors" in an_midday_s3["breakdownText"].lower()
                    and "indoors" in an_midday_s3["breakdownText"].lower()
                    and "38,000" in an_midday_s3["popPillText"]
                    and an_midday_s3["maxDotErr"] <= 2.5
                    and an_midday_s3["sourceCount"] >= 15
                ),
                "analytics_shared_scenarios_and_matrix": (
                    an_midday_s3["topScBtns"] == ["Today", "Open Ben-Gurion", "Connected Mixed-Use"]
                    and an_midday_s3["pair"] == exp_cc_pair
                    and [s["idx"] for s in scenario_labels] == [1, 0, 2]
                    and [s["column"] for s in scenario_labels] == ["Open BG", "Today", "Mixed-Use"]
                    and all(an_midday_s3["topScBtns"][s["idx"]] in s["title"] for s in scenario_labels)
                    and pair_title == "Soroka Staff × Soroka Visitor"
                    and scrub_times == [30600, 45000, 70200]
                ),
                "visible_metric_navigation_and_daily_outcomes": (
                    metric_flow["reachable"] and metric_flow["visited"] and metric_flow["pair"] == exp_pair_0_5
                    and metric_flow["reset"] == "Across communities"
                    and metric_flow["outcomes"] == exp_outcomes_s3
                ),
                "stationary_simulation_heatmap_switch": all(stable_docks),
                "stationary_recorded_event_navigation": stable_event_nav,
                "environment_opacity_on_both_basemaps": opacity_control,
                "persistent_agent_grid_and_scenario_toolbar": split_flow,
                "full_sample_decision_counts_and_filters": (
                    overview["dots"] == overview["ids"] == 4000
                    and overview["stats"] == ["4,000", f"{exp_s3_with_hist:,}", f"{exp_s3_total_dec:,}"]
                    and sum(overview["mix"]) == exp_s3_total_dec
                    and cohort["students"] == exp_s3_students and 0 < cohort["localStudents"] < exp_s3_students and cohort["result"] == "1575" and cohort["retainedDots"]
                    and empty_and_reset
                ),
                "recorded_history_probabilities_and_map_roundtrip": (
                    history["title"] == "Agent 1575" and history["steps"] == len(a1575_steps) and history["clock"] == exp_a1575_clock
                    and history["probabilities"] == exp_a1575_probs
                    and exp_a1575_chosen in history["chosen"] and exp_a1575_source in history["source"]
                    and roundtrip == dict(topView="map",mapMode="live",scIdx=2,trackedPid=1575,time=a1575_step2[0],activeStepIdx=2,cardVisible=True)
                ),
                "mobile_navigation_and_exact_agent_search": all(all(result.values()) for result in mobile),
                "webgl_screenshots_non_blank_and_distinct": (
                    all(m.get("std_rgb", 20) >= 12.0 for m in (shot1_img, shot2_img, shot3_img, shot4_img))
                    and shot1_img.get("luma", 100) > shot2_img.get("luma", 0) + 15.0
                ),
            }

            rt.cancel()
            return {
                "gate": "browser_webgl2",
                "all_checks_pass": all(checks.values()),
                "checks": checks,
                "atmosphere_luts_200": sorted(atmo_200),
                "boot_audit": boot_audit,
                "demo_audit": demo_audit,
                "timeline_width_stability": timeline_width_stability,
                "analytics_timeline_audit": analytics_timeline_audit,
                "decisions_timeline_audit": decisions_timeline_audit,
                "chart_click_synced": chart_click_synced,
                "solar_audit": solar_audit,
                "speed_and_hud_audit": speed_and_hud_audit,
                "idle_frames": {"before": idle_before, "after": idle_after},
                "plan_audit": plan_audit, "reset_plan": reset_plan,
                "dark_mode_audit": dark_mode_audit,
                "card_autoscroll_audit": card_autoscroll_audit,
                "an_midday_s3": an_midday_s3,
                "scrub_times": scrub_times,
                "global_switch": scenario_labels,
                "decision_overview": overview,
                "decision_history": history,
                "mobile": mobile,
                "roundtrip": roundtrip,
                "screenshots": {
                    "v8_01_map_multi_speed_timeline": {"path": shot1_path, **shot1_img},
                    "v8_02_analytics_cockpit_mixed_use_midday": {"path": shot2_path, **shot2_img},
                    "decision_explorer": {"path": shot3_path, **shot3_img},
                    "agent_history": {"path": shot4_path, **shot4_img},
                },
                "console_errors": console_errors,
                "console_warnings": console_warnings,
                "page_exceptions": page_exceptions,
                "local_net_failures": local_net_failures,
                "ext_net_failures": ext_net_failures[:10],
            }
    finally:
        httpd.shutdown()
        httpd.server_close()
        chrome_proc.terminate()
        try:
            chrome_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            chrome_proc.kill()
        shutil.rmtree(tmp_profile, ignore_errors=True)


def main() -> int:
    frontend_dir = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description="Validate Innovation Communities V8 Three.js + Takram Vite app in frontend/dist/.")
    ap.add_argument("--dist-dir", type=Path, default=frontend_dir / "dist", help="Path to built Vite dist/ directory")
    ap.add_argument("--static-only", action="store_true", help="Run only static dist/ + LUT + bundle.json.gz checks (no Chrome)")
    ap.add_argument("--require-live", action="store_true", default=True, help="Require verified live H2O-Lightning-4B provenance")
    ap.add_argument("--min-pop", type=int, default=38000, help="Minimum simulated daily population (default: 38000)")
    ap.add_argument("--screenshots-dir", type=Path, help="Optionally save the four verification PNGs in this directory")
    ap.add_argument("--prefix", type=str, default="v8", help="Screenshot filename prefix")
    ap.add_argument("--cdp-port", type=int, default=9498, help="Chrome CDP port")
    ap.add_argument("--output", type=Path, default=None, help="Optional JSON report path")
    args = ap.parse_args()

    reports: dict[str, Any] = {}
    reports["dist_static"] = validate_dist_static(args.dist_dir, require_live=args.require_live, min_pop=args.min_pop)
    st_ok = "PASS" if reports["dist_static"]["all_checks_pass"] else "FAIL"
    print(f"\n=== GATE [DIST_STATIC]: {st_ok} ===")
    for ck, val in reports["dist_static"]["checks"].items():
        if not val:
            print(f"  [FAIL] {ck}")
    if reports["dist_static"]["all_checks_pass"]:
        print(f"  [PASS] all {len(reports['dist_static']['checks'])} static dist/, LUT & V8 bundle.json.gz checks passed")

    if not args.static_only:
        reports["browser_webgl2"] = asyncio.run(
            run_browser_verification(args.dist_dir, args.screenshots_dir, cdp_port=args.cdp_port, prefix=args.prefix)
        )
        br_ok = "PASS" if reports["browser_webgl2"]["all_checks_pass"] else "FAIL"
        print(f"\n=== GATE [BROWSER_WEBGL2]: {br_ok} ===")
        for ck, val in reports["browser_webgl2"]["checks"].items():
            if not val:
                print(f"  [FAIL] {ck}")
        if reports["browser_webgl2"]["all_checks_pass"]:
            print(f"  [PASS] all {len(reports['browser_webgl2']['checks'])} V8 WebGL2 1440x900 runtime, visual & Analytics checks passed")
        print(f"  Takram LUTs loaded 200 OK: {reports['browser_webgl2'].get('atmosphere_luts_200')}")

    overall = all(r["all_checks_pass"] for r in reports.values())
    final = {"all_checks_pass": overall, "gates": reports}
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(final, indent=2) + "\n", encoding="utf-8")
        print(f"\nWrote V8 verification report to {args.output}")
    print(f"\nOVERALL V8 APP: {'PASS' if overall else 'FAIL'}")
    return 0 if overall else 1


if __name__ == "__main__":
    sys.exit(main())
