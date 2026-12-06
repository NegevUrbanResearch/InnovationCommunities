# Simulation

Beer-Sheva Innovation District 24-hour agent-based simulation pipeline (38,000 daily agents across three urban scenarios) and recorded scenario data.

## Setup

```sh
cd simulation
python3.12 -m venv ../.venv
source ../.venv/bin/activate
python -m pip install -r requirements.txt
```

## QGIS Single Source of Truth

All geographic layers (streets, gates/crossings, barriers, plazas/promenades, existing/context/infill buildings, entry points/portals, base POIs, landmarks, infill parcels, linear interventions, planned 3D trees, district zones + precincts) and simulation population parameter tables (`sim_config`, `sim_archetypes`, `sim_origin_matrix`) live in `data/qgis/street_networks.gpkg` (26 OGC GeoPackage 1.3.1 tables) and are edited in `data/qgis/beer_sheva_street_networks.qgs`.

Sync derived build artifacts (`world_{baseline,open_boulevard,connected_mixed_use}.json`, `context_surroundings.json`, and `population_from_qgis.json` — gitignored and regenerated on demand) directly from QGIS:

```sh
python3 scripts/sync_from_qgis.py --verify
```

Run a local mock simulation directly from the latest QGIS GeoPackage (syncing worlds before loading, and optionally scaling population totals/live-work/portal flows from QGIS building density & parameter tables):

```sh
python3 scripts/simulate.py --sync-qgis --use-qgis-density --scenario all --engine mock --out-dir data/runs-mock
```

Or run against already-synced `data/world_*.json`:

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

Sync from QGIS, run all three scenarios on TARS, and pull recordings into `data/runs/` (or a separate folder via `--local-out`):

```sh
python3 scripts/run_tars.py --user <user> --sync-qgis --gpu 0 --local-out data/runs-live
```

Optional flags: `--gpu <N>` (default `1`, or `TARS_GPU`), `--local-out <dir>` (default `data/runs`, e.g. `data/runs-live` to avoid overwriting demo runs), `--use-qgis-density`, `--probe-only` (6-template live check), `--scenarios connected_mixed_use`, `--remote-dir <path>`, or set `TARS_USER=<user>`.

## Lean Script Layout

- `scripts/sync_from_qgis.py` — Standalone QGIS GeoPackage → simulation JSON builder + verifier (pure stdlib + `numpy`).
- `scripts/population.py` — 38,000-agent population synthesizer (QGIS building density & parameter table aware).
- `scripts/routing.py` — Routable pedestrian graph & multi-criteria pathfinder.
- `scripts/templates.py` & `scripts/decisions.py` — 6-template LLM decision prompts, batching, caching, and mock/H2O engines.
- `scripts/simulate.py` — 24-hour agent-based simulation loop (supports `--sync-qgis` and `--use-qgis-density`).
- `scripts/validate.py` — Schema, causal invariant, and live run validator.
- `scripts/setup_tars.py`, `scripts/tars_server.py`, `scripts/run_tars.py` — TARS GPU server setup, per-user lifecycle manager, and remote runner.
