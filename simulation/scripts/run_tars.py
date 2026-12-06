#!/usr/bin/env python3
"""Sync the InnovationCommunities simulation pipeline to TARS, run on the selected GPU, and pull recordings."""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
DEFAULT_HOST = "tars.media.mit.edu"
DEFAULT_USER = os.environ.get("TARS_USER") or os.environ.get("USER") or ""
ALL_SCENARIOS = ("baseline", "open_boulevard", "connected_mixed_use")


def _run_cmd(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    print(f"$ {' '.join(shlex.quote(c) for c in cmd)}", flush=True)
    return subprocess.run(cmd, check=check, text=True)


def _ssh(target: str, remote_cmd: str, *, check: bool = True) -> subprocess.CompletedProcess[str]:
    cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "TCPKeepAlive=yes",
        "-o",
        "ServerAliveInterval=30",
        "-o",
        "ServerAliveCountMax=20",
        target,
        remote_cmd,
    ]
    return _run_cmd(cmd, check=check)


def sync_to_tars(target: str, remote_sim_dir: str) -> None:
    """Deploy simulation/ while preserving recordings, local settings, and the GPU runtime."""
    _ssh(target, f"mkdir -p {shlex.quote(remote_sim_dir)}")
    cmd = [
        "rsync",
        "-az",
        "--exclude", ".git/",
        "--exclude", ".runtime/",
        "--exclude", ".venv/",
        "--exclude", ".env*",
        "--exclude", "/data/runs/",
        "--exclude", "/data/runs-mock/",
        "--exclude", "/data/runs-live/",
        "--exclude", "*.qgs~",
        "--exclude", "*_attachments.zip",
        "--exclude", "__pycache__/",
        "--exclude", "*.pyc",
        "--exclude", ".DS_Store",
        f"{SIM_DIR}/",
        f"{target}:{remote_sim_dir}/",
    ]
    _run_cmd(cmd)


def pull_run_from_tars(target: str, remote_sim_dir: str, scenario: str, local_out: str = "data/runs") -> None:
    """Pull back <remote simulation>/<local_out>/<scenario>/ into simulation/<local_out>/<scenario>/."""
    local_dir = SIM_DIR / local_out / scenario
    local_dir.mkdir(parents=True, exist_ok=True)
    remote_dir = f"{remote_sim_dir}/{local_out}/{scenario}/"
    cmd = [
        "rsync",
        "-az",
        f"{target}:{remote_dir}",
        f"{local_dir}/",
    ]
    _run_cmd(cmd)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sync InnovationCommunities simulation to TARS, run live H2O-Lightning-4B on the selected GPU (--gpu, default 1), and pull results."
    )
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument(
        "--user",
        default=DEFAULT_USER,
        help="SSH username on TARS (defaults to $TARS_USER or $USER).",
    )
    parser.add_argument(
        "--remote-dir",
        help="Full project directory on TARS (default: /home/<user>/InnovationCommunities).",
    )
    parser.add_argument(
        "--runtime-dir",
        help="Installed TARS model and venv directory (default: <remote-dir>/.runtime/h2o-lightning-4b).",
    )
    parser.add_argument(
        "--remote-python",
        help="Python executable for the simulation (defaults to the GPU runtime venv).",
    )
    parser.add_argument(
        "--setup-only",
        action="store_true",
        help="Sync simulation/ and install the pinned GPU runtime, then exit.",
    )
    parser.add_argument(
        "--scenarios",
        default=",".join(ALL_SCENARIOS),
        help="Comma-separated scenario IDs to run (default: all 3).",
    )
    parser.add_argument(
        "--population",
        type=int,
        default=None,
        help="Optional --population override forwarded to simulate.py.",
    )
    parser.add_argument(
        "--population-spec",
        default=None,
        help="Optional population specification path, relative to simulation/ (or repo root) or absolute.",
    )
    parser.add_argument(
        "--visual-sample",
        type=int,
        default=None,
        help="Optional --visual-sample override forwarded to simulate.py.",
    )
    parser.add_argument(
        "--infill-bonus",
        type=int,
        default=None,
        help="Optional --infill-bonus override forwarded to simulate.py.",
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--endpoint", default="http://127.0.0.1:8742/v1/systemone")
    parser.add_argument("--skip-sync", action="store_true")
    parser.add_argument(
        "--probe-only",
        action="store_true",
        help="Only start H2O on the selected GPU (--gpu, default 1), run decisions.py live 6-template probe, and stop.",
    )
    parser.add_argument(
        "--local-out",
        default="data/runs",
        help="Local folder (relative to simulation/) to pull results into, e.g. data/runs-live "
        "to keep the demo runs in data/runs untouched (default: data/runs).",
    )
    parser.add_argument(
        "--gpu",
        type=int,
        default=int(os.environ.get("TARS_GPU", "1")),
        help="TARS GPU index for the H2O server (default: 1, or TARS_GPU).",
    )
    parser.add_argument(
        "--sync-qgis",
        action="store_true",
        help="Rebuild simulation/data world JSONs, context, and population_from_qgis.json from QGIS GeoPackage locally before syncing to TARS.",
    )
    parser.add_argument(
        "--gpkg",
        type=Path,
        default=SIM_DIR / "data" / "qgis" / "street_networks.gpkg",
        help="Path to QGIS GeoPackage when --sync-qgis is enabled.",
    )
    parser.add_argument(
        "--use-qgis-density",
        action="store_true",
        help="Forward --use-qgis-density to simulate.py on TARS.",
    )
    parser.add_argument(
        "--extra-sim-args",
        default="",
        help="Additional CLI arguments forwarded verbatim to simulate.py.",
    )
    args = parser.parse_args()

    if not args.user:
        parser.error("TARS username is required. Pass --user <username> or set TARS_USER.")

    target = f"{args.user}@{args.host}"
    remote_dir = args.remote_dir or f"/home/{args.user}/InnovationCommunities"
    remote_sim_dir = f"{remote_dir}/simulation"
    runtime = args.runtime_dir or f"{remote_dir}/.runtime/h2o-lightning-4b"
    remote_py = shlex.quote(args.remote_python or f"{runtime}/venv/bin/python")
    remote_server_script = shlex.quote(f"{remote_sim_dir}/scripts/tars_server.py")

    t_total = time.perf_counter()

    scenarios = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    missing_worlds = [
        sc for sc in scenarios if not (SIM_DIR / "data" / f"world_{sc}.json").exists()
    ]
    need_qgis_sync = args.sync_qgis or (
        not args.setup_only
        and not args.probe_only
        and bool(missing_worlds)
        and args.gpkg.exists()
    )
    if need_qgis_sync:
        if args.sync_qgis:
            print("=== Step 0: Syncing worlds & population density from QGIS GeoPackage ===", flush=True)
        else:
            print(
                f"=== Step 0: Missing local world JSON(s) {missing_worlds}; auto-syncing from QGIS GeoPackage ===",
                flush=True,
            )
        sync_script = SIM_DIR / "scripts" / "sync_from_qgis.py"
        _run_cmd(
            [
                sys.executable,
                str(sync_script),
                "--gpkg",
                str(args.gpkg),
                "--out-dir",
                str(SIM_DIR / "data"),
                "--scenarios",
                args.scenarios,
                "--verify",
            ]
        )

    if not args.skip_sync:
        print("=== Step 1: Syncing InnovationCommunities/simulation to TARS ===", flush=True)
        sync_to_tars(target, remote_sim_dir)

    if args.setup_only:
        setup = shlex.quote(f"{remote_sim_dir}/scripts/setup_tars.py")
        _ssh(target, f"python3 {setup} --runtime {shlex.quote(runtime)}")
        return 0

    print(f"=== Step 2: Starting H2O-Lightning-4B on TARS GPU {args.gpu} ===", flush=True)
    server_started = False
    try:
        _ssh(target, f"{remote_py} {remote_server_script} start --runtime {shlex.quote(runtime)} --gpu {args.gpu}")
        server_started = True

        if args.probe_only:
            print(f"=== Step 3: Running live 6-template H2O probe on TARS GPU {args.gpu} ===", flush=True)
            probe_script = shlex.quote(f"{remote_sim_dir}/scripts/decisions.py")
            _ssh(
                target,
                f"{remote_py} {probe_script} --engine h2o --endpoint {shlex.quote(args.endpoint)}",
            )
        else:
            sim_script = shlex.quote(f"{remote_sim_dir}/scripts/simulate.py")
            for scenario in scenarios:
                print(
                    f"=== Step 3 ({scenario}): Running live H2O simulation on TARS ===",
                    flush=True,
                )
                t_sc = time.perf_counter()
                sim_parts = [
                    remote_py,
                    sim_script,
                    "--scenario",
                    shlex.quote(scenario),
                    "--engine",
                    "h2o",
                    "--endpoint",
                    shlex.quote(args.endpoint),
                    "--seed",
                    str(args.seed),
                    "--out-dir",
                    shlex.quote(f"{remote_sim_dir}/{args.local_out}"),
                ]
                if args.population is not None:
                    sim_parts.extend(["--population", str(args.population)])
                if args.population_spec is not None:
                    spec_arg = args.population_spec
                    if not spec_arg.startswith("/"):
                        if spec_arg.startswith("simulation/"):
                            spec_arg = f"{remote_dir}/{spec_arg}"
                        else:
                            spec_arg = f"{remote_sim_dir}/{spec_arg}"
                    sim_parts.extend(["--population-spec", shlex.quote(spec_arg)])
                if args.visual_sample is not None:
                    sim_parts.extend(["--visual-sample", str(args.visual_sample)])
                if args.infill_bonus is not None:
                    sim_parts.extend(["--infill-bonus", str(args.infill_bonus)])
                if args.use_qgis_density:
                    sim_parts.append("--use-qgis-density")
                if args.extra_sim_args.strip():
                    sim_parts.append(args.extra_sim_args.strip())

                _ssh(target, " ".join(sim_parts))
                print(
                    f"--- {scenario} finished on TARS in {time.perf_counter() - t_sc:.1f}s. Pulling outputs... ---",
                    flush=True,
                )
                pull_run_from_tars(target, remote_sim_dir, scenario, args.local_out)

        print(
            f"=== All TARS tasks completed in {time.perf_counter() - t_total:.1f}s ===",
            flush=True,
        )
        return 0
    finally:
        print(f"=== Final Step: Stopping H2O-Lightning-4B & verifying GPU {args.gpu} cleanup ===", flush=True)
        try:
            _ssh(target, f"{remote_py} {remote_server_script} stop --gpu {args.gpu}", check=False)
        except Exception as exc:
            print(f"WARNING: stop command raised {exc}", file=sys.stderr, flush=True)
        if server_started:
            _ssh(
                target,
                f"nvidia-smi --id={args.gpu} --query-gpu=index,memory.free,memory.used,memory.total --format=csv",
                check=False,
            )


if __name__ == "__main__":
    raise SystemExit(main())
