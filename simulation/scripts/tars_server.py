#!/usr/bin/env python3
"""Standalone H2O-Lightning-4B server manager for TARS GPU 1 (no GAMA Docker).

Safety guarantees:
- Tracks ONLY its own processes via `/tmp/innovation_communities_h2o_pids_<uid>.json`.
- Verifies `/proc/<pid>/cmdline` markers before sending any signal on `stop`.
- Never touches `runtime/pids.json` or other users' GPU processes.
- Verifies GPU 1 free memory (>= 10,500 MiB) and port availability before starting.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SIM_DIR = Path(__file__).resolve().parents[1]
PROJECT = SIM_DIR.parent
DEFAULT_RUNTIME = PROJECT / ".runtime/h2o-lightning-4b"
DEFAULT_MODEL_NAME = "h2oai/h2o-lightning-4b"
# Per-user paths: /tmp is shared on TARS, and another user's files there are not writable.
_USER_TAG = str(os.getuid())
PID_FILE = Path(f"/tmp/innovation_communities_h2o_pids_{_USER_TAG}.json")
LOG_DIR = Path(f"/tmp/innovation_communities_h2o_logs_{_USER_TAG}")


def _query_gpu_memory(gpu_id: int) -> dict[str, int]:
    """Query nvidia-smi memory stats (MiB) for a single GPU."""
    cmd = [
        "nvidia-smi",
        f"--id={gpu_id}",
        "--query-gpu=memory.free,memory.used,memory.total",
        "--format=csv,noheader,nounits",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    line = proc.stdout.strip().splitlines()[0]
    free_mib, used_mib, total_mib = (int(x.strip()) for x in line.split(",")[:3])
    return {"gpu_id": gpu_id, "free_mib": free_mib, "used_mib": used_mib, "total_mib": total_mib}


def _port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def _pid_matches_marker(pid: int, marker: str) -> bool:
    cmdline_path = Path(f"/proc/{pid}/cmdline")
    if not cmdline_path.exists():
        return False
    try:
        raw = cmdline_path.read_bytes()
    except OSError:
        return False
    return marker.encode("utf-8") in raw


def _check_health(shim_port: int, timeout_s: float = 3.0) -> dict[str, Any] | None:
    url = f"http://127.0.0.1:{shim_port}/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as resp:
            if resp.status == 200:
                return json.load(resp)
    except (OSError, urllib.error.URLError, json.JSONDecodeError):
        return None
    return None


def runtime_environment(runtime_dir: Path, gpu_id: int) -> dict[str, str]:
    """Set the CUDA and cache paths for this project’s isolated GPU runtime."""
    env = os.environ.copy()
    cache = runtime_dir / "cache"
    cuda_bin = "/usr/local/cuda-12.8/bin"
    path_val = env.get("PATH", "")
    if cuda_bin not in path_val.split(":"):
        path_val = f"{cuda_bin}:{path_val}" if path_val else cuda_bin

    env.update(
        CUDA_VISIBLE_DEVICES=str(gpu_id),
        ABM_GPU=str(gpu_id),
        CUDA_HOME="/usr/local/cuda-12.8",
        PATH=path_val,
        UV_CACHE_DIR=str(cache / "uv"),
        UV_PYTHON_INSTALL_DIR=str(runtime_dir / "python"),
        HF_HOME=str(cache / "huggingface"),
        HF_HUB_DISABLE_XET="1",
        XDG_CACHE_HOME=str(cache / "xdg"),
        XDG_CONFIG_HOME=str(runtime_dir / "config"),
        VLLM_CACHE_ROOT=str(cache / "vllm"),
        VLLM_CONFIG_ROOT=str(runtime_dir / "config/vllm"),
        TRITON_CACHE_DIR=str(cache / "triton"),
        TILELANG_CACHE_DIR=str(cache / "tilelang"),
        HUMMING_CACHE_DIR=str(cache / "humming"),
        HUMMING_TMP_DIR=str(cache / "humming/tmp"),
        TORCHINDUCTOR_CACHE_DIR=str(cache / "torchinductor"),
        FLASHINFER_WORKSPACE_BASE=str(cache / "flashinfer"),
        TOKENIZERS_PARALLELISM="false",
        VLLM_USE_FLASHINFER_SAMPLER="0",
        SHIM_NOUL_FLOOR="0",
    )
    return env


def _tail_log(path: Path, lines: int = 35) -> str:
    if not path.exists():
        return "(log file not created)"
    content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(content[-lines:])


def _terminate_pid_record(records: dict[str, Any]) -> None:
    # Stop shim before vLLM so in-flight HTTP drains cleanly
    for name in ("shim", "vllm"):
        info = records.get(name)
        if not isinstance(info, dict):
            continue
        pid = int(info.get("pid", 0))
        marker = str(info.get("marker", ""))
        if pid <= 0 or not marker or not _pid_matches_marker(pid, marker):
            continue
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            continue

    deadline = time.monotonic() + 18.0
    while time.monotonic() < deadline:
        alive = False
        for name in ("shim", "vllm"):
            info = records.get(name)
            if isinstance(info, dict):
                pid = int(info.get("pid", 0))
                marker = str(info.get("marker", ""))
                if pid > 0 and marker and _pid_matches_marker(pid, marker):
                    alive = True
        if not alive:
            return
        time.sleep(0.5)

    for name in ("shim", "vllm"):
        info = records.get(name)
        if not isinstance(info, dict):
            continue
        pid = int(info.get("pid", 0))
        marker = str(info.get("marker", ""))
        if pid > 0 and marker and _pid_matches_marker(pid, marker):
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def _run_warmups(shim_port: int) -> list[dict[str, Any]]:
    endpoint = f"http://127.0.0.1:{shim_port}/v1/systemone"
    warmup_payloads = [
        {
            "state": "Beer Sheva Innovation District | 13:30 | Weather: 37.5C intense desert sun.",
            "questions": {
                "w1": {
                    "type": "choice",
                    "instructions": "Student walking to lunch with low urgency. Which route?",
                    "criteria": {
                        "exposed_fast": "5 min walk in direct sun with 1.5 min crossing delay.",
                        "shaded_promenade": "6.5 min walk on tree-shaded promenade with no delay.",
                    },
                }
            },
        },
        {
            "state": "Beer Sheva Innovation District | 20:30 | Weather: 26C pleasant evening breeze.",
            "questions": {
                "w2a": {
                    "type": "choice",
                    "instructions": "Resident meets a tech worker in a shaded plaza. Reaction?",
                    "criteria": {
                        "ignore": "Keep walking without greeting.",
                        "quick_hello": "Exchange a brief hello.",
                        "stop_and_chat": "Pause to chat for a few minutes.",
                    },
                },
                "w2b": {
                    "type": "noul",
                    "instructions": "Is the evening weather comfortable for outdoor dining?",
                    "criteria": {
                        "true": "Comfortable for outdoor dining.",
                        "false": "Too hot or uncomfortable.",
                    },
                },
            },
        },
    ]
    results = []
    for idx, payload in enumerate(warmup_payloads, start=1):
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        t0 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.load(resp)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if body.get("probability_source") != "native":
            raise RuntimeError(f"Warmup {idx} unexpected probability_source: {body!r}")
        results.append(
            {
                "warmup": idx,
                "latency_ms": elapsed_ms,
                "model": body.get("model"),
                "probability_source": body.get("probability_source"),
                "answers": body.get("answers"),
            }
        )
    return results


def cmd_start(args: argparse.Namespace) -> int:
    runtime_dir = Path(args.runtime).resolve()
    vllm_bin = runtime_dir / "venv/bin/vllm"
    py_bin = runtime_dir / "venv/bin/python"
    model_dir = runtime_dir / "model"
    shim_script = model_dir / "h2o_lightning_shim.py"
    serve_cfg = model_dir / "serve_config.json"

    for required in (vllm_bin, py_bin, model_dir / "config.json", shim_script, serve_cfg):
        if not required.exists():
            raise SystemExit(f"Missing required TARS runtime file: {required}")

    # Idempotency check if our own server is already up & healthy
    if PID_FILE.exists():
        existing = json.loads(PID_FILE.read_text(encoding="utf-8"))
        vllm_up = _pid_matches_marker(
            int(existing.get("vllm", {}).get("pid", 0)),
            str(existing.get("vllm", {}).get("marker", "h2o-lightning-4b")),
        )
        shim_up = _pid_matches_marker(
            int(existing.get("shim", {}).get("pid", 0)),
            str(existing.get("shim", {}).get("marker", "h2o_lightning_shim.py")),
        )
        if vllm_up and shim_up:
            health = _check_health(args.shim_port)
            if health and health.get("ok"):
                print(
                    f"H2O-Lightning-4B already running & healthy on 127.0.0.1:{args.shim_port} "
                    f"(vllm pid={existing['vllm']['pid']}, shim pid={existing['shim']['pid']}).",
                    flush=True,
                )
                return 0
        # Clean stale/partial PIDs belonging ONLY to us
        _terminate_pid_record(existing)
        PID_FILE.unlink(missing_ok=True)

    # Ensure ports are not occupied by someone else
    for port_name, port in (("vllm", args.vllm_port), ("shim", args.shim_port)):
        if not _port_is_free(port):
            raise SystemExit(
                f"Port 127.0.0.1:{port} ({port_name}) is already in use by another process; refusing to disturb it."
            )

    # Check GPU free memory BEFORE starting
    gpu_info = _query_gpu_memory(args.gpu)
    print(
        f"GPU {args.gpu}: {gpu_info['free_mib']} MiB free / {gpu_info['total_mib']} MiB total "
        f"(required >= {args.min_free_mib} MiB)",
        flush=True,
    )
    if gpu_info["free_mib"] < args.min_free_mib:
        raise SystemExit(
            f"Insufficient free memory on GPU {args.gpu}: {gpu_info['free_mib']} MiB < {args.min_free_mib} MiB."
        )

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    vllm_log = LOG_DIR / "vllm.log"
    shim_log = LOG_DIR / "shim.log"
    env = runtime_environment(runtime_dir, args.gpu)

    vllm_cmd = [
        str(vllm_bin),
        "serve",
        str(model_dir),
        "--served-model-name",
        DEFAULT_MODEL_NAME,
        "--host",
        "127.0.0.1",
        "--port",
        str(args.vllm_port),
        "--max-model-len",
        str(args.max_model_len),
        "--max-num-seqs",
        str(args.max_num_seqs),
        "--gpu-memory-utilization",
        str(args.gpu_memory_utilization),
        "--enforce-eager",
    ]
    shim_cmd = [
        str(py_bin),
        str(shim_script),
        "--config",
        str(serve_cfg),
        "--vllm",
        f"http://127.0.0.1:{args.vllm_port}",
        "--host",
        "127.0.0.1",
        "--port",
        str(args.shim_port),
        "--min-context",
        str(args.max_model_len),
    ]

    procs: dict[str, subprocess.Popen[Any]] = {}
    records: dict[str, Any] = {
        "gpu": args.gpu,
        "ports": {"vllm": args.vllm_port, "shim": args.shim_port},
        "started_at": time.time(),
    }

    try:
        with vllm_log.open("w", encoding="utf-8") as vf:
            procs["vllm"] = subprocess.Popen(
                vllm_cmd,
                cwd=str(SIM_DIR),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=vf,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        records["vllm"] = {"pid": procs["vllm"].pid, "marker": "h2o-lightning-4b"}

        with shim_log.open("w", encoding="utf-8") as sf:
            procs["shim"] = subprocess.Popen(
                shim_cmd,
                cwd=str(SIM_DIR),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=sf,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        records["shim"] = {"pid": procs["shim"].pid, "marker": "h2o_lightning_shim.py"}

        PID_FILE.write_text(json.dumps(records, indent=2), encoding="utf-8")
        print(
            f"Started vLLM (pid={procs['vllm'].pid}, port={args.vllm_port}) & "
            f"shim (pid={procs['shim'].pid}, port={args.shim_port}) on GPU {args.gpu}. Waiting for /health...",
            flush=True,
        )

        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            for name, proc in procs.items():
                rc = proc.poll()
                if rc is not None:
                    log_path = vllm_log if name == "vllm" else shim_log
                    raise RuntimeError(
                        f"{name} exited early with code {rc}.\n--- {log_path} ---\n{_tail_log(log_path)}"
                    )
            health = _check_health(args.shim_port, timeout_s=3.0)
            if health and health.get("ok"):
                break
            time.sleep(1.0)
        else:
            raise RuntimeError(
                f"Timed out after {args.timeout}s waiting for /health.\n"
                f"--- vllm.log ---\n{_tail_log(vllm_log)}\n"
                f"--- shim.log ---\n{_tail_log(shim_log)}"
            )

        print("Health check OK. Running 2 warmups...", flush=True)
        warmups = _run_warmups(args.shim_port)
        for w in warmups:
            print(
                f"  Warmup {w['warmup']}: {w['latency_ms']:.1f} ms "
                f"(model={w['model']}, source={w['probability_source']})",
                flush=True,
            )
        gpu_after = _query_gpu_memory(args.gpu)
        print(
            f"H2O-Lightning-4B READY on http://127.0.0.1:{args.shim_port}/v1/systemone "
            f"(GPU {args.gpu} free now: {gpu_after['free_mib']} MiB).",
            flush=True,
        )
        return 0
    except BaseException:
        _terminate_pid_record(records)
        PID_FILE.unlink(missing_ok=True)
        raise


def cmd_stop(args: argparse.Namespace) -> int:
    if not PID_FILE.exists():
        print("H2O-Lightning-4B already stopped (no PID file).", flush=True)
        try:
            gpu_info = _query_gpu_memory(args.gpu)
            print(f"GPU {args.gpu}: {gpu_info['free_mib']} MiB free / {gpu_info['total_mib']} MiB total.", flush=True)
        except Exception:
            pass
        return 0

    records = json.loads(PID_FILE.read_text(encoding="utf-8"))
    gpu_id = int(records.get("gpu", args.gpu))
    _terminate_pid_record(records)
    PID_FILE.unlink(missing_ok=True)

    # Brief settle for CUDA driver memory release
    time.sleep(1.5)
    try:
        gpu_info = _query_gpu_memory(gpu_id)
        print(
            f"H2O-Lightning-4B stopped cleanly. GPU {gpu_id}: "
            f"{gpu_info['free_mib']} MiB free / {gpu_info['total_mib']} MiB total.",
            flush=True,
        )
    except Exception:
        print("H2O-Lightning-4B stopped cleanly.", flush=True)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    status: dict[str, Any] = {
        "pid_file": str(PID_FILE),
        "running": False,
        "vllm_alive": False,
        "shim_alive": False,
        "health": None,
        "gpu": None,
    }
    gpu_id = args.gpu
    shim_port = args.shim_port
    if PID_FILE.exists():
        records = json.loads(PID_FILE.read_text(encoding="utf-8"))
        gpu_id = int(records.get("gpu", gpu_id))
        shim_port = int(records.get("ports", {}).get("shim", shim_port))
        status["pids"] = {
            "vllm": records.get("vllm", {}).get("pid"),
            "shim": records.get("shim", {}).get("pid"),
        }
        status["vllm_alive"] = _pid_matches_marker(
            int(records.get("vllm", {}).get("pid", 0)),
            str(records.get("vllm", {}).get("marker", "h2o-lightning-4b")),
        )
        status["shim_alive"] = _pid_matches_marker(
            int(records.get("shim", {}).get("pid", 0)),
            str(records.get("shim", {}).get("marker", "h2o_lightning_shim.py")),
        )
    status["health"] = _check_health(shim_port, timeout_s=2.0)
    status["running"] = bool(
        status["vllm_alive"] and status["shim_alive"] and (status["health"] or {}).get("ok")
    )
    try:
        status["gpu"] = _query_gpu_memory(gpu_id)
    except Exception as exc:
        status["gpu_error"] = str(exc)

    print(json.dumps(status, indent=2), flush=True)
    return 0 if status["running"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Standalone TARS GPU 1 H2O-Lightning-4B manager.")
    parser.add_argument("action", choices=("start", "stop", "status"))
    parser.add_argument("--runtime", default=str(DEFAULT_RUNTIME))
    parser.add_argument("--gpu", type=int, default=1)
    parser.add_argument("--vllm-port", type=int, default=18741)
    parser.add_argument("--shim-port", type=int, default=8742)
    parser.add_argument("--min-free-mib", type=int, default=10500)
    parser.add_argument("--max-model-len", type=int, default=4096)
    parser.add_argument("--max-num-seqs", type=int, default=32)
    parser.add_argument("--gpu-memory-utilization", type=float, default=0.22)
    parser.add_argument("--timeout", type=float, default=180.0)
    args = parser.parse_args()

    if args.action == "start":
        return cmd_start(args)
    if args.action == "stop":
        return cmd_stop(args)
    return cmd_status(args)


if __name__ == "__main__":
    raise SystemExit(main())
