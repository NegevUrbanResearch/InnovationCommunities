#!/usr/bin/env python3
"""Install the pinned H2O runtime and model for the Innovation Communities simulation on TARS."""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SIM_DIR = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from tars_server import DEFAULT_MODEL_NAME, DEFAULT_RUNTIME, runtime_environment

MODEL_REVISION = "193ad740925b176a3b70a5a13a7cff2f2fadd01e"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, default=DEFAULT_RUNTIME)
    runtime = parser.parse_args().runtime.resolve()
    runtime.mkdir(parents=True, exist_ok=True)
    env = runtime_environment(runtime, 1)
    venv = runtime / "venv"
    python = venv / "bin/python"
    if not python.is_file():
        subprocess.run(["uv", "venv", "--python", "3.12.11", "--managed-python", venv], env=env, check=True)
    subprocess.run([
        "uv", "pip", "install", "--python", python, "-r", SIM_DIR / "requirements-tars.lock",
        "--extra-index-url", "https://wheels.vllm.ai/0.30.0/cu129",
        "--extra-index-url", "https://download.pytorch.org/whl/cu129", "--index-strategy", "unsafe-best-match",
    ], env=env, check=True)
    subprocess.run([
        python, "-c", "import sys; from huggingface_hub import snapshot_download; "
        "snapshot_download(sys.argv[1], revision=sys.argv[2], local_dir=sys.argv[3])",
        DEFAULT_MODEL_NAME, MODEL_REVISION, runtime / "model",
    ], env=env, check=True)


if __name__ == "__main__":
    main()
