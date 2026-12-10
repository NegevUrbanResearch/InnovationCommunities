# Innovation Communities

Innovation Communities simulates a weekday in Be'er Sheva's Innovation District. It investigates how changes to walking routes, campus edges, rail crossings, and nearby housing and services affect where people walk, where they stop, and whom they meet across Ben-Gurion University (BGU), Soroka Medical Center, Gav-Yam High-Tech Park, and adjacent neighborhoods.

> **Status: Private / Under Construction.** This repository is private while the district model and viewer are under active development. No live public website is currently hosted; build and run the viewer locally in your own environment (see [Frontend 3D Application](#frontend-3d-application)).

---

## Project Overview

### Three Urban Scenarios

All spatial layers and population parameters live in one editable QGIS GeoPackage (`simulation/data/qgis/street_networks.gpkg`). Synchronizing from QGIS turns streets, footpaths, crossings, and bridges into a routable pedestrian graph, then attaches buildings, venues, trees, and district entry points to it. Each link carries length, width, and estimated shade; gates and crossings can add waiting time.

| Scenario | ID | What it models |
| --- | --- | --- |
| **Today** | `baseline` | Fenced campuses, two crossings between BGU and Soroka, and one pedestrian connection across the railway. |
| **Open Ben-Gurion** | `open_boulevard` | Opens campus edges along David Ben-Gurion Boulevard and adds a shaded pedestrian promenade with ten crossings between BGU and Soroka; railway connectivity stays unchanged. |
| **Connected Mixed-Use** | `connected_mixed_use` | Keeps the promenade, replaces perimeter fences with permeable double-sided edge housing along Ben-Gurion Boulevard, preserves the Chyutin North Campus courts, adds four shaded railway crossings, introduces zero-lot desert courtyard ("Kasbah / rug") blocks aligned to `-28.5° / +61.5°` across redeveloped parking lots and northeast quarters with a `55 m` office/academic railway acoustic buffer, adds eight shaded pocket parks, and shifts a share of external commuters into inside-district live-work housing. |

### Simulated Population (37,633 Daily Agents)

Each run models 37,633 daily people on a busy academic weekday (CBS 2022 census residents; origins from Decell/PGL GPS arrivals; 1,000 inbound rail commuters/day) (totals scale with building density when `--use-qgis-density` is enabled), reusing paired agent IDs, roles, and random seeds across scenarios so the same modeled individuals can be compared directly. Baseline counts, origin matrices, and bibliographic citations live directly in the editable `sim_*` parameter tables inside `simulation/data/qgis/street_networks.gpkg`.

| Archetype | ID | Baseline Daily Agents |
| --- | --- | ---: |
| BGU Students | `bgu_student` | 13,200 |
| BGU Faculty & Staff | `bgu_faculty` | 3,100 |
| Soroka Medical Staff | `soroka_staff` | 4,100 |
| Soroka Patients & Visitors | `soroka_visitor` | 6,100 |
| Gav-Yam Tech & ICT Workers | `gavyam_worker` | 4,000 |
| District Residents | `district_resident` | 7,133 |

### How a Simulated Day & Decision Model Work

1. **Scheduled activities:** Each agent receives a role, commute origin (inside district, train station, arterial car/bus entry, or adjacent neighborhood walk/bike entry), walking speed, and 24-hour schedule. Flexible activities shortlist open, reachable venues.
2. **Multi-criteria routing:** `simulation/scripts/routing.py` evaluates candidate paths by walk time, shade, crowding, and gate/crossing delay, invoking the decision model whenever alternatives present meaningful tradeoffs.
3. **10-second step loop & LLM choices:** `simulation/scripts/simulate.py` advances in 10-second steps across the 24-hour Negev desert sun/temperature curve. For six structured choice templates (destination, route, barrier crossing, passing-venue stop, nearby-pair social encounter, evening stay/commute), `h2oai/h2o-lightning-4b` returns calibrated option probabilities (`simulation/scripts/decisions.py`, `simulation/scripts/templates.py`). Similar decision contexts are batched and cached (~98.3% cache reuse across ~1.24M decisions per 3-scenario run) while drawing fresh reproducible actions per agent.
4. **Recording:** Every 30 seconds the simulator detects encounters across all 38,000 agents and records replay trajectories for a stratified visual sample of 4,000 agents (including 8 featured story arcs).

For example, at 11:05 in the recorded Open Ben-Gurion run (`call_001977` in `simulation/data/runs/open_boulevard/calls.jsonl`), a Soroka staff member weighed three lunch options—Soroka outpatient bistro (1 min, 46% shade, 61.9%), Soroka hospital cafeteria (2 min, 56% shade, 31.1%), and Aliya–Soroka promenade café (2 min, 48% shade, 7.0%)—and crossed the newly opened boulevard to the promenade café without gate delay.

### Recorded Live TARS GPU Results (`h2oai/h2o-lightning-4b`)

Recorded live on MIT Media Lab TARS (GPU 0, NVIDIA RTX 6000 Ada) with `--sync-qgis --use-qgis-density` (100% native H2O-Lightning-4B probabilities, 0 fallbacks across 21,590 live batched calls, ~98.1% cache reuse):

| Measure | Today (`baseline`) | Open Ben-Gurion (`open_boulevard`) | Connected Mixed-Use (`connected_mixed_use`) |
| --- | ---: | ---: | ---: |
| Daily simulated agents | 38,000 | 38,000 | 38,754 |
| BGU–Soroka crossings | 3,633 | 24,169 *(6.65×)* | 29,129 *(8.02×)* |
| BGU–Gav-Yam / railway crossings | 18,597 | 19,248 | 43,789 *(2.35×)* |
| Walking distance in shade | 42.9% | 48.9% | 59.8% |
| Mean delay per trip (crossings & crowding) | 30.3 s | 14.9 s | 0.4 s *(-98.7%)* |
| Cross-community encounters | 40,112 | 46,764 | 84,481 *(2.11×)* |
| Evening outdoor vitality (18:00–23:00) | 13,066 | 12,965 | 21,912 *(+67.7%)* |
| Agents living inside district (`district_live_work`) | 5.9% (2,237) | 5.9% (2,237) | 39.1% (15,155) |
| District self-containment share | 40.9% | 40.8% | 71.2% |

See [Today summary](simulation/data/runs/baseline/summary.json), [Open Ben-Gurion summary](simulation/data/runs/open_boulevard/summary.json), and [Connected Mixed-Use summary](simulation/data/runs/connected_mixed_use/summary.json).

---

## Repository Layout

```text
.
├── README.md
├── simulation/
│   ├── requirements.txt
│   ├── data/
│   │   ├── qgis/
│   │   │   ├── street_networks.gpkg            # Single source of truth (32 OGC GeoPackage 1.3.1 tables)
│   │   │   ├── beer_sheva_street_networks.qgs  # Pre-styled QGIS 3/4 project (33 layers incl. Google Satellite)
│   │   │   └── styles/*.qml                    # 14 coordinated QGIS 3/4 QML symbology files
│   │   └── runs/{baseline,open_boulevard,connected_mixed_use}/
│   │       ├── summary.json                    # Full 38k-agent KPIs, hourly series, encounter matrix
│   │       ├── replay_data.json.gz             # 4,000-agent stratified 30s replay trajectories
│   │       └── calls.jsonl                     # Recorded H2O-Lightning-4B decision calls
│   └── scripts/
│       ├── sync_from_qgis.py                   # Standalone QGIS GeoPackage -> ephemeral JSON builder + verifier
│       ├── population.py                       # 38k-agent population & schedule synthesizer (QGIS density/param aware)
│       ├── routing.py                          # Routable pedestrian graph & multi-criteria pathfinder
│       ├── templates.py                        # 6-template decision prompts, weather curve & precinct lookup
│       ├── decisions.py                        # Batched/cached H2O-Lightning-4B & mock decision engines
│       ├── simulate.py                         # 24-hour agent-based simulation loop (--sync-qgis, --use-qgis-density)
│       ├── validate.py                         # World, population spec, and live run validator
│       ├── setup_tars.py                       # One-time TARS GPU runtime installer
│       ├── tars_server.py                      # Per-user UID lifecycle manager for H2O-Lightning-4B on TARS
│       └── run_tars.py                         # End-to-end SSH/rsync remote runner for MIT Media Lab TARS
└── frontend/
    ├── package.json
    ├── scripts/
    │   ├── export_app_data.py                  # Materializes temp JSONs from QGIS & packs public/data/bundle.json.gz
    │   └── validate_app.py                     # Static + headless Chrome WebGL2 viewer audit
    └── src/                                    # Vite + Three.js + Takram Atmosphere 3D web viewer
```

> **Zero persistent intermediate JSONs (ephemeral temp-directory lifecycle):** `simulation/data/` stores **only `qgis/`, `runs/` and the three population input files listed under *Population inputs outside the GeoPackage***. Whenever `simulate.py`, `validate.py`, `run_tars.py`, or `frontend/scripts/export_app_data.py` runs, it materializes temporary `world_*.json`, `context_surroundings.json`, `population_spec.json`, and `population_from_qgis.json` files from `street_networks.gpkg` inside a `tempfile.TemporaryDirectory()` and automatically deletes them in `finally:` right after finishing—leaving zero derived JSON files behind in `simulation/data/`.

---

## Data & QGIS Single Source of Truth

All geographic inputs, demographic parameters, and bibliographic citations reside in **`simulation/data/qgis/street_networks.gpkg`** (OGC GeoPackage 1.3.1, CRS **EPSG:4326 / WGS 84**, 32 editable tables: 28 spatial vector layers + 4 non-spatial attribute tables), organized in `beer_sheva_street_networks.qgs` so every scenario-specific layer (streets, gates/crossings, barriers, POIs, landmarks, infill buildings, plazas, shade trees, and linear interventions) lives inside its own Scenario group.

### Editing in QGIS

1. Open **`simulation/data/qgis/beer_sheva_street_networks.qgs`** directly in QGIS 3.x / 4.x (or drag `street_networks.gpkg` into QGIS and apply `styles/*.qml` via *Layer Properties → Symbology → Style → Load Style*).
2. Every vector layer and parameter table is editable (`readOnly="0"`): select a layer, click **Toggle Editing**, edit geometries or attributes, and save.
3. Run `simulate.py --sync-qgis`, `validate.py --all`, or `npm run dev`/`build`—each reads directly from `street_networks.gpkg` via an ephemeral temp directory (or inspect generated JSONs manually into any directory via `python3 simulation/scripts/sync_from_qgis.py --out-dir /tmp/qgis_out --verify`).

### GeoPackage Tables (`street_networks.gpkg`, 32 Tables)

#### Non-Spatial Simulation Parameter Tables (`data_type='attributes'`)

| Table Name | Rows | Description |
| --- | ---: | --- |
| `sim_config` | 3 | Per-scenario toggles (`scenario`, `label`, `visual_sample_size`, `use_qgis_building_density`, `use_qgis_portal_inflows`, `total_daily_pop_override`) |
| `sim_archetypes` | 6 | Population archetypes (`archetype_id`, `label`, `baseline_daily_pop`, `s3_conv_train`, `s3_conv_car`, `s3_conv_neighb`, `density_source`) |
| `sim_origin_matrix` | 18 | 3 scenarios × 6 archetypes commute counts (`scenario`, `archetype_id`, `center_israel_train`, `greater_beersheba_commuter`, `adjacent_neighborhood_b`, `district_live_work`) |
| `sim_citations` | 18 | Bibliographic demographic & rail sources (`source_id`, `title`, `organization`, `url`, `year`, `figure_used`) |

#### Population inputs outside the GeoPackage

The GeoPackage holds every number the generator uses. Three tracked files next to it hold what has no table column:

| File | Content |
| --- | --- |
| `simulation/data/population_provenance.json` | Narrative provenance merged into the synthesized `population_spec.json` (`archetype_derivation`, `origin_derivation`, `resident_census_profile`, rail-calibration GPS figures). Written by `scripts/write_spec_to_gpkg.py`. |
| `simulation/data/gps_schedule_profiles.json` | Aggregate arrival-hour and stay-per-visit profiles from the Decell/PGL GPS study (source `decell_pgl_gps`), used by `population.py` for visit windows. |
| `simulation/data/origin_buckets_cbs.csv` | CBS statistical area to origin bucket mapping (`build_origin_buckets.py`). |

To revise the population, rebuild a spec with `build_origin_buckets.py`, `derive_origins.py`, `apply_census_residents.py` and `apply_gps_origins.py`, then write it into the GeoPackage with `python3 simulation/scripts/write_spec_to_gpkg.py --spec <revised_spec.json>`. That script updates `sim_archetypes`, `sim_origin_matrix`, `sim_citations` and the `simulation_entry_points` daily inflows together (population.py rescales the origin matrix to the portal inflows when they differ by more than 1 %).

#### Spatial Layers (`data_type='features'`, EPSG:4326 — 28 Layers)

| Group / Table Name | Geometry | Features | Description |
| --- | --- | ---: | --- |
| `simulation_entry_points` | Point | 10 | Rail, arterial car/bus, and walk/bike district portals with S1/S2/S3 daily inflow & outflow |
| `s1_baseline_gates_crossings` | Point | 119 | Scenario 1 active campus gates and pedestrian crossings |
| `s1_baseline_barriers` | LineString | 7 | Scenario 1 perimeter fences, Ben-Gurion divider & rail corridor |
| `s1_baseline_streets` | LineString | 3,247 | Scenario 1 street, road, sidewalk, bike lane, crossing & bridge network |
| `s1_baseline_trees` | Point | 72 | Scenario 1 shade trees (unchecked by default in `.qgs`) |
| `s2_open_boulevard_pois` | Point | 4 | Scenario 2 Ben-Gurion Shaded Promenade cafes & plazas (`poi_prom_01..04`) |
| `s2_open_boulevard_gates_crossings` | Point | 120 | Scenario 2 outer campus gates and Ben-Gurion crossings |
| `s2_open_boulevard_barriers` | LineString | 7 | Scenario 2 barriers (Ben-Gurion fences/divider marked `active=0`) |
| `s2_open_boulevard_streets` | LineString | 3,317 | Scenario 2 network with David Ben-Gurion Shaded Pedestrian Promenade |
| `s2_open_boulevard_infill_buildings` | Polygon | 0 | Editable Scenario 2 infill building layer (empty by default; add buildings in QGIS) |
| `s2_open_boulevard_plazas_promenades` | Polygon | 3 | Scenario 2 Ben-Gurion Promenade & shaded plazas |
| `s2_open_boulevard_trees` | Point | 227 | Scenario 2 shade trees (unchecked by default in `.qgs`) |
| `s2_open_boulevard_interventions` | LineString | 1 | Scenario 2 Ben-Gurion fence-removal corridor |
| `s3_connected_mixed_use_pois` | Point | 649 | Scenario 3 Ben-Gurion promenade POIs (4) + all 645 editable infill building & park amenities |
| `s3_connected_mixed_use_landmarks` | Point | 4 | Scenario 3 proposed infill hub landmarks |
| `s3_connected_mixed_use_gates_crossings` | Point | 53 | Scenario 3 crossings (0 active perimeter gates) |
| `s3_connected_mixed_use_barriers` | LineString | 7 | Scenario 3 barriers (all fences `active=0`; `bar_rail_corridor` stays `active=1`) |
| `s3_connected_mixed_use_streets` | LineString | 3,494 | Scenario 3 borderless planar grid, 4 rail bridges, Chyutin North Campus walks & infill links |
| `s3_connected_mixed_use_infill_buildings` | Polygon | 373 | Scenario 3 proposed infill buildings (includes the 11 Chyutin North Campus wings `b_infill_001`–`011`) |
| `s3_connected_mixed_use_plazas_promenades` | Polygon | 13 | Scenario 3 promenades, shaded plazas, 8 pocket parks & 2 North Campus squares |
| `s3_connected_mixed_use_trees` | Point | 706 | Scenario 3 shade trees incl. Chyutin North Campus Forum & park (unchecked by default in `.qgs`) |
| `s3_connected_mixed_use_interventions` | LineString | 6 | Scenario 3 linear interventions (4 proposed rail crossings/skywalks + 2 fence-removal corridors) |
| `existing_landmarks` | Point | 11 | Shared baseline named district landmarks |
| `existing_pois` | Point | 298 | Shared baseline OSM amenities, campus anchors, transit stops & hospital entrances |
| `existing_buildings` | Polygon | 1,561 | Existing Innovation District & adjacent core buildings (`is_infill=0`; 2.87M m² GFA) |
| `context_buildings` | Polygon | 4,274 | Surrounding Be'er Sheva urban context buildings (6.74M m² GFA) |
| `rail_network` | LineString | 68 | Israel Railways track segments |
| `district_zones` | Polygon | 8 | 7 functional district zones + official Innovation District boundary (`campus_precinct` column) |

### Key Attribute Schemas

- **Entry Points (`simulation_entry_points`):** `portal_id`, `label`, `mode` (`rail` | `car_bus` | `walk_bike`), `origin_bucket` (`center_israel_train` | `greater_beersheba_commuter` | `adjacent_neighborhood_b`), `zone`, `weight`, `active` (`1`/`0`), `s{1,2,3}_daily_inflow`, `s{1,2,3}_daily_outflow`, `s{1,2,3}_daily_total`, `peak_am_inflow_hr` (`8`), `peak_pm_outflow_hr` (`18`), `notes`. Totals: **35,763** daily external inflow in S1/S2 (3,800 rail + 20,552 car/bus + 11,411 walk/bike) and **28,498** in S3 (2,660 rail + 15,499 car/bus + 10,339 walk/bike).
- **Buildings (unified across all 4 building layers):** `building_id`, `osm_id`, `name`, `zone`, `infill_parcel`, `land_use` (`mixed_use`, `residential`, `dormitory`, `academic`, `hospital`, `office_tech`, `commercial`, `civic_kindergarten`, `transit`, `other`), `category`, `is_mixed_use`, `ground_floor_use`, `upper_floor_use`, `is_infill`, `is_highrise`, `height_m`, `levels`, `podium_height_m`, `height_source`, `area_m2`, `gfa_m2`, `pop_density_per_1000m2`, `est_residents`, `est_jobs_visitors`, `est_daily_pop`, `dominant_archetype`. Existing district totals: 1,561 buildings (45,349 est. residents, 40,921 est. jobs/visitors); S3 infill totals: 373 buildings, 968,534 m² GFA (13,026 est. residents, 28,594 est. jobs/visitors).
- **Streets (`*_streets`):** `hierarchy_tier` (`1_arterial`..`4_pedestrian_cycling`), `element_type` (`arterial_primary`, `arterial_secondary`, `collector_tertiary`, `local_residential`, `living_street`, `service_road`, `promenade`, `pedestrian_bridge`, `bikelane_cycleway`, `sidewalk`, `crossing`, `pedestrian_street`, `footway`, `path_track`, `steps`, `infill_connector`), `mode_group`, `kind`, `highway`, `zone`, `corridor_tag`, `width_m`, `length_m`, `shade`, `barrier_friction_s`, `is_promenade`, `is_bridge`, `is_crossing`, `is_gate_link`, `is_new_in_scenario`, `source`, plus recovered OSM tags (`osm_way_id`, `name_en`, `name_he`, `sidewalk_tag`, `cycleway_tag`, `crossing_type`, `lanes`, `oneway`, `maxspeed`, `surface`, `lit`).
- **Coordinated QML Symbology (`simulation/data/qgis/styles/*.qml`):** 14 QGIS 3.x/4.x QML styles — white-haloed mode markers & flow labels (`entry_points.qml`), categorized amenities & haloed landmarks (`base_pois.qml`, `district_landmarks.qml`), muted stone/pastel existing buildings (`buildings_existing.qml`), high-contrast vibrant infill buildings (`buildings_infill.qml`), subtle neutral context footprints (`buildings_context.qml`), cased amber/ochre arterials + emerald promenades + sky-blue bridges + violet bike lanes (`streets_hierarchy.qml`), dashed crimson active barriers (`barriers.qml`), cased sky-blue rail bridges & dashed emerald fence removals (`scenario_interventions.qml`), and olive/sage/emerald shade trees (`planned_trees.qml`).

---

## Simulation Pipeline & TARS GPU Runs

### Python Setup

```sh
cd simulation
python3.12 -m venv ../.venv
source ../.venv/bin/activate
python -m pip install -r requirements.txt
```

### Sync Worlds from QGIS & Run Locally

Regenerate and verify the derived scenario JSONs (`world_*.json`, `context_surroundings.json`, `population_from_qgis.json`) from `street_networks.gpkg`:

```sh
python3 simulation/scripts/sync_from_qgis.py --verify
```

Run a local heuristic (`mock`) simulation directly from QGIS (auto-syncing worlds and honoring QGIS building density, portal inflows, and `sim_*` parameter tables):

```sh
python3 simulation/scripts/simulate.py --sync-qgis --use-qgis-density --scenario all --engine mock --out-dir simulation/data/runs-mock
```

### Validate Worlds, Population Spec & Live Runs

```sh
python3 simulation/scripts/validate.py --all --require-live --min-pop 38000
```

### Live `h2oai/h2o-lightning-4b` Runs on TARS (MIT Media Lab)

Live LLM runs execute on MIT Media Lab's GPU server (`tars.media.mit.edu`, CUDA 12.8 + `uv` + SSH access required). `tars_server.py` uses per-user UID `/tmp` paths (`/tmp/innovation_communities_h2o_{pids,logs}_<uid>`) so concurrent users never collide.

First-time remote environment setup (installs the pinned H2O runtime into `~/InnovationCommunities/.runtime/h2o-lightning-4b`):

```sh
python3 simulation/scripts/run_tars.py --user <user> --setup-only
```

Sync from QGIS, run all three 38,000-agent live scenarios on a chosen GPU, and pull recordings back locally:

```sh
python3 simulation/scripts/run_tars.py \
  --user <user> \
  --gpu 0 \
  --sync-qgis \
  --use-qgis-density \
  --local-out data/runs-live \
  --scenarios baseline,open_boulevard,connected_mixed_use
```

Key `run_tars.py` flags:
- `--gpu <N>` — GPU index on TARS (default `1`, or `TARS_GPU` env var)
- `--local-out <dir>` — local destination directory relative to `simulation/` (default `data/runs`; use `data/runs-live` to keep demo runs separate)
- `--runtime-dir <path>` — override remote H2O runtime path (e.g. if installed outside `~/InnovationCommunities/.runtime/`)
- `--sync-qgis` & `--use-qgis-density` — sync worlds on TARS directly from `street_networks.gpkg` and apply QGIS building/portal/parameter densities
- `--probe-only` — quick 6-template live model smoke test without running full 24h scenarios
- `--scenarios <csv>` — subset of `baseline,open_boulevard,connected_mixed_use`

---

## Frontend 3D Application

Interactive 3D web viewer built with **Vite + Three.js + Takram Atmosphere**. The browser plays back recorded runs with three views: **Map** (animated 4,000-agent sample, heatmaps, Dark Canvas land-use coloring with separated Agents/Buildings legend, and 1:1 QGIS North Campus & planned tree rendering), **Analytics** (full 38,000-agent scenario KPIs, hourly curves, and encounter matrices), and **Decisions** (recorded H2O-Lightning-4B prompts, option probabilities, and selected actions).

### Prerequisites

- Node.js 22+
- Python 3.12+ (automatically runs `frontend/scripts/export_app_data.py` during `predev` and `prebuild`, auto-syncing from `simulation/data/qgis/street_networks.gpkg` if derived JSONs are absent and packaging `frontend/public/data/bundle.json.gz`)

### Run Locally

```sh
cd frontend
npm ci
npm run dev
```

Open `http://127.0.0.1:4176/` in your browser.

### Build, Preview & Validate

```sh
cd frontend
npm run build
npm run preview
python3 scripts/validate_app.py --static-only
```

Omit `--static-only` to also run the headless Google Chrome WebGL2 audit (requires `Pillow` and `websockets` from `simulation/requirements.txt`).

---

## Maintainer

Maintained by **Ariel Noyman** (MIT Media Lab, City Science).
