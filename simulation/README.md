# Simulation

Beer-Sheva Innovation District 24-hour agent-based simulation pipeline (38,000 daily agents across three urban scenarios) and recorded scenario data.

## Setup

```sh
cd simulation
python3.12 -m venv ../.venv
source ../.venv/bin/activate
python -m pip install -r requirements.txt
```

## Build worlds and run locally

Rebuild the three scenario worlds from `data/osm_raw.json`:

```sh
python3 scripts/build_world.py
```

Run a local mock simulation (offline heuristic backend):

```sh
python3 scripts/simulate.py --scenario all --engine mock --out-dir data/runs-mock
```

## Validate

Validate the population spec, scenario worlds, and recorded live runs:

```sh
python3 scripts/validate.py --all --require-live --min-pop 38000
```

## Run on TARS (MIT Media Lab)

Live `h2oai/h2o-lightning-4b` runs execute on the protected MIT Media Lab GPU server (`tars.media.mit.edu`, CUDA 12.8 + `uv` + SSH access required).

First-time setup (syncs `simulation/` and installs the pinned GPU runtime into `~/InnovationCommunities/.runtime/h2o-lightning-4b`):

```sh
python3 scripts/run_tars.py --user <user> --setup-only
```

Run all three scenarios on GPU 1 and pull recordings into `data/runs/`:

```sh
python3 scripts/run_tars.py --user <user>
```

Optional flags: `--probe-only` (6-template live check), `--scenarios connected_mixed_use`, `--remote-dir <path>`, or set `TARS_USER=<user>`.
