# Be'er Sheva Innovation District — Editable QGIS Standalone GeoPackage

100% standalone GIS source of truth for street networks, buildings, entry points, POIs, landmarks, infill parcels, linear interventions, shade trees, and district zones across all 3 scenarios (`baseline`, `open_boulevard`, `connected_mixed_use`), backed by an OGC GeoPackage 1.3.1 (`street_networks.gpkg`, EPSG:4326) and synchronized into the simulation via `simulation/scripts/sync_from_qgis.py`.

## Quick Start in QGIS

- **Recommended:** Open `beer_sheva_street_networks.qgs` directly in QGIS 3.x / 4.x. All 23 editable vector layers are organized into groups, pre-styled, and backed by the editable GeoPackage.
- **Direct import:** Drag `street_networks.gpkg` into QGIS and select any subset of layers, or apply styles from `styles/*.qml` (`Layer Properties -> Symbology -> Style -> Load Style`).
- **Editing:** Select any layer and click **Toggle Editing** (pencil icon). Every vector layer is stored in **EPSG:4326 (WGS 84)** (`readOnly="0"`).
- **Sync edits back to simulation:** Run `python3 simulation/scripts/sync_from_qgis.py --verify` (or pass `--sync-qgis` to `simulate.py` / `run_tars.py`). The derived `simulation/data/world_*.json`, `context_surroundings.json`, and `population_from_qgis.json` files are gitignored build outputs regenerated directly from `street_networks.gpkg`.

## Layers in `street_networks.gpkg` (26 Editable Tables: 23 Spatial + 3 Non-Spatial)

### Simulation Parameters — Non-Spatial OGC Attribute Tables (`data_type='attributes'`)

| Table Name | Geometry | Rows | Description |
|---|---|---:|---|
| `sim_config` | No Geometry | 3 | Per-scenario simulation settings (`visual_sample_size`, `use_qgis_building_density`, `use_qgis_portal_inflows`, `total_daily_pop_override`) |
| `sim_archetypes` | No Geometry | 6 | Population archetypes (`baseline_daily_pop`, S3 live-work conversion rates `s3_conv_*`, `density_source`) |
| `sim_origin_matrix` | No Geometry | 18 | 3 scenarios × 6 archetypes commute origin matrix (`center_israel_train`, `greater_beersheba_commuter`, `adjacent_neighborhood_b`, `district_live_work`) |

### Simulation Entry Points, POIs, Landmarks & Trees

| Table Name | Geometry | Features | Description |
|---|---|---:|---|
| `simulation_entry_points` | Point | 10 | District rail, arterial road/bus, and adjacent-neighborhood walk/bike entry points with S1/S2/S3 daily inflow & outflow |
| `base_pois` | Point | 302 | Baseline OSM amenities/stops + S2/S3 Ben-Gurion Promenade POIs (`s1/s2/s3_active` flags) |
| `district_landmarks` | Point | 15 | Named district & S3 infill hub landmarks (`s1/s2/s3_active` flags) |
| `planned_trees` | Point | 785 | Deduplicated 3D shade trees across S1/S2/S3 (incl. Chyutin North Campus Forum & railside park trees; unchecked by default in `.qgs`) |

### Scenario Street, Barrier, Gate, Plaza, Parcel & Infill Building Layers

| Table Name | Geometry | Features | Description |
|---|---|---:|---|
| `s1_baseline_streets` | LineString | 3247 | Scenario 1 street, road, sidewalk, bike lane, crossing & bridge segments |
| `s1_baseline_gates_crossings` | Point | 119 | Scenario 1 active campus gates and signalized/grade crossings |
| `s1_baseline_barriers` | LineString | 7 | Scenario 1 perimeter fences, Ben-Gurion arterial divider & rail corridor |
| `s2_open_boulevard_streets` | LineString | 3317 | Scenario 2 street network with David Ben-Gurion Shaded Pedestrian Promenade |
| `s2_open_boulevard_infill_buildings` | Polygon | 0 | Scenario 2 editable infill building layer (empty by default; add buildings in QGIS) |
| `s2_open_boulevard_gates_crossings` | Point | 120 | Scenario 2 gates (BGU/Soroka/Gav-Yam outer fences) and Ben-Gurion crossings |
| `s2_open_boulevard_barriers` | LineString | 7 | Scenario 2 barriers (Ben-Gurion fences/divider marked `active=0`) |
| `s2_open_boulevard_plazas_promenades` | Polygon | 3 | Scenario 2 David Ben-Gurion Promenade corridor & shaded plazas |
| `s3_connected_mixed_use_streets` | LineString | 3494 | Scenario 3 borderless network, 4 rail bridges, Chyutin North Campus walks & infill links |
| `s3_connected_mixed_use_infill_buildings` | Polygon | 373 | Scenario 3 proposed infill buildings (includes the 11 Chyutin North Campus wings `b_infill_001`–`b_infill_011`) |
| `s3_connected_mixed_use_gates_crossings` | Point | 53 | Scenario 3 crossings (0 active perimeter gates) |
| `s3_connected_mixed_use_barriers` | LineString | 7 | Scenario 3 barriers (all fences `active=0`; `bar_rail_corridor` remains `active=1`) |
| `s3_connected_mixed_use_plazas_promenades` | Polygon | 13 | Scenario 3 promenades, shaded plazas, 8 pocket parks & 2 North Campus squares |
| `s3_infill_parcels` | Polygon | 33 | Scenario 3 unique mixed-use infill development parcel boundaries (`int_infill_*`) |

### Shared Building & Reference Layers

| Table Name | Geometry | Features | Description |
|---|---|---:|---|
| `existing_buildings` | Polygon | 1561 | Existing Be'er Sheva Innovation District & adjacent core buildings (`is_infill=0`) |
| `context_buildings` | Polygon | 4274 | Surrounding Be'er Sheva urban fabric context buildings (`context_surroundings.json`) |
| `scenario_interventions` | LineString | 6 | Proposed rail crossings/skywalks & perimeter fence removals (`s1/s2/s3_active` flags) |
| `rail_network` | LineString | 68 | Israel Railways track segments |
| `district_zones` | Polygon | 8 | 7 functional district zones + official Innovation District boundary (with `campus_precinct` column) |

## Simulation Entry Points (`simulation_entry_points`) — Daily Inflow & Outflow

Calibrated directly to `population_spec.json` (`origin_matrix_by_scenario`, `rail_calibration`) and empirical peak hours from `runs/*/summary.json` (AM peak hour `08:00`, PM peak hour `18:00`). Each external commuter performs a symmetric daily round trip (`daily_outflow = daily_inflow`, `daily_total = daily_inflow + daily_outflow`).

| `portal_id` | `mode` | `origin_bucket` | Weight | S1/S2 Inflow | S1/S2 Total | S3 Inflow | S3 Total |
|---|---|---|---:|---:|---:|---:|---:|
| `portal_train_north` | `rail` | `center_israel_train` | 1.00 | 3,800 | 7,600 | 2,660 | 5,320 |
| `portal_rager_south` | `car_bus` | `greater_beersheba_commuter` | 0.28 | 5,755 | 11,510 | 4,339 | 8,678 |
| `portal_rager_north` | `car_bus` | `greater_beersheba_commuter` | 0.18 | 3,699 | 7,398 | 2,790 | 5,580 |
| `portal_bengurion_east` | `car_bus` | `greater_beersheba_commuter` | 0.18 | 3,700 | 7,400 | 2,790 | 5,580 |
| `portal_carmel_north` | `car_bus` | `greater_beersheba_commuter` | 0.14 | 2,877 | 5,754 | 2,170 | 4,340 |
| `portal_carmel_east` | `car_bus` | `greater_beersheba_commuter` | 0.12 | 2,466 | 4,932 | 1,860 | 3,720 |
| `portal_masada_west` | `car_bus` | `greater_beersheba_commuter` | 0.10 | 2,055 | 4,110 | 1,550 | 3,100 |
| `portal_ringelblum_north` | `walk_bike` | `adjacent_neighborhood_b` | 0.45 | 5,135 | 10,270 | 4,652 | 9,304 |
| `portal_shchuna_d_west` | `walk_bike` | `adjacent_neighborhood_b` | 0.30 | 3,423 | 6,846 | 3,102 | 6,204 |
| `portal_shchuna_b_south` | `walk_bike` | `adjacent_neighborhood_b` | 0.25 | 2,853 | 5,706 | 2,585 | 5,170 |

- **Total external portal flows:** S1/S2 = 35,763 daily inflow (71,526 total crossings); S3 = 28,498 daily inflow (56,996 total crossings, as external commuters shift to inside-district live-work housing).
- **Editable columns:** `portal_id`, `label`, `mode` (`rail`/`car_bus`/`walk_bike`), `origin_bucket` (`center_israel_train`/`greater_beersheba_commuter`/`adjacent_neighborhood_b`), `zone`, `weight`, `active` (`1`/`0`), `s1_daily_inflow`, `s1_daily_outflow`, `s1_daily_total`, `s2_daily_inflow`, `s2_daily_outflow`, `s2_daily_total`, `s3_daily_inflow`, `s3_daily_outflow`, `s3_daily_total`, `peak_am_inflow_hr`, `peak_pm_outflow_hr`, `notes`.

## Building Layers by Land Use

| `land_use` | Existing District | S3 Proposed Infill | Surrounding Context | Default Density (`/1,000 m2 GFA`) |
|---|---:|---:|---:|---:|
| `mixed_use` | 0 | 115 | 0 | 38–42 (60% res / 40% jobs) |
| `residential` | 1408 | 51 | 4127 | 28 (90% res / 10% vis) |
| `dormitory` | 19 | 30 | 0 | 45 (92% res / 8% vis) |
| `office_tech` | 6 | 107 | 0 | 45 (100% jobs/vis) |
| `academic` | 61 | 43 | 0 | 55–65 (100% students/faculty) |
| `hospital` | 26 | 0 | 0 | 28 (100% staff/patients) |
| `commercial` | 10 | 0 | 109 | 40 (100% jobs/vis) |
| `civic_kindergarten` | 3 | 27 | 6 | 60 (100% children/staff) |
| `transit` | 2 | 0 | 0 | 120 (100% commuters/staff) |
| `other` | 26 | 0 | 32 | 12 (100% jobs/vis) |

- **Existing district totals:** 1,561 buildings, 2,874,217 m2 GFA, 45,349 est. residents, 40,921 est. jobs/visitors
- **S3 proposed infill totals:** 373 buildings, 968,534 m2 GFA, 13,026 est. residents, 28,594 est. jobs/visitors
- **Surrounding context totals:** 4,274 buildings, 6,736,255 m2 GFA

## Building Attribute Schema (Unified Across All 4 Building Layers)

- **Identity & Location:** `building_id` (`TEXT`), `osm_id` (`INTEGER`, `NULL` for infill), `name` (`TEXT`), `zone` (`TEXT`), `infill_parcel` (`TEXT`, parcel slug such as `Z1_bgu_north_quarter` or `""` for non-infill)
- **Land Use & Program:** `land_use` (`mixed_use`, `residential`, `dormitory`, `academic`, `hospital`, `office_tech`, `commercial`, `civic_kindergarten`, `transit`, `other`), `category` (exact simulation category e.g. `mixed_use_infill`, `mixed_use_highrise`, `office_tower`, `bgu_academic`, `soroka_hospital`, `gavyam_tech`, `residential`, `dormitory`, `commercial`, `kindergarten`, `station`, `other`), `is_mixed_use` (`0`/`1`), `ground_floor_use` (`TEXT`), `upper_floor_use` (`TEXT`)
- **Massing & Morphology:** `is_infill` (`0`/`1`), `is_highrise` (`0`/`1`), `height_m` (`REAL`), `levels` (`INTEGER`), `podium_height_m` (`REAL`), `height_source` (`TEXT`), `area_m2` (`REAL`), `gfa_m2` (`REAL` = `area_m2 * levels`)
- **Population & Simulation Drivers (Editable in QGIS):** `pop_density_per_1000m2` (`REAL`), `est_residents` (`INTEGER`), `est_jobs_visitors` (`INTEGER`), `est_daily_pop` (`INTEGER` = `est_residents + est_jobs_visitors`), `dominant_archetype` (`bgu_student`, `bgu_faculty`, `gavyam_worker`, `soroka_staff`, `soroka_visitor`, `district_resident`)

## Street Hierarchy & Element Counts

| `element_type` | `hierarchy_tier` | S1 Baseline | S2 Open Blvd | S3 Mixed-Use |
|---|---|---:|---:|---:|
| `arterial_primary` | `1_arterial` | 97 | 96 | 97 |
| `arterial_secondary` | `1_arterial` | 177 | 155 | 155 |
| `collector_tertiary` | `2_collector` | 447 | 446 | 374 |
| `local_residential` | `3_local_road` | 608 | 608 | 559 |
| `living_street` | `3_local_road` | 23 | 23 | 23 |
| `service_road` | `3_local_road` | 596 | 598 | 380 |
| `promenade` | `4_pedestrian_cycling` | 0 | 88 | 185 |
| `pedestrian_bridge` | `4_pedestrian_cycling` | 26 | 26 | 30 |
| `bikelane_cycleway` | `4_pedestrian_cycling` | 114 | 112 | 110 |
| `sidewalk` | `4_pedestrian_cycling` | 29 | 29 | 27 |
| `crossing` | `4_pedestrian_cycling` | 20 | 20 | 20 |
| `pedestrian_street` | `4_pedestrian_cycling` | 72 | 72 | 72 |
| `footway` | `4_pedestrian_cycling` | 880 | 886 | 1177 |
| `path_track` | `4_pedestrian_cycling` | 113 | 113 | 110 |
| `steps` | `4_pedestrian_cycling` | 45 | 45 | 45 |
| `infill_connector` | `4_pedestrian_cycling` | 0 | 0 | 130 |

- **Total streets:** S1 = 3247, S2 = 3317, S3 = 3494
- **Gates & Crossings:** S1 = 119, S2 = 120, S3 = 53
- **Plazas & Promenades:** S2 = 3, S3 = 13

## Coordinated Symbology Guide (`styles/*.qml`)

- **Simulation Entry Points (`entry_points.qml`):** High-contrast white-haloed markers categorized by `mode` — cobalt square with white core for Regional Rail (`#2563eb`), vivid orange circle for Arterial Road/Bus (`#ea580c`), emerald diamond for Neighborhood Walk/Bike (`#059669`) — paired with bold haloed labels showing portal name and S1 vs. S3 daily inflow.
- **POIs, Landmarks, Parcels, Interventions & Trees (`base_pois.qml`, `district_landmarks.qml`, `infill_parcels.qml`, `scenario_interventions.qml`, `planned_trees.qml`):** Categorized amenity icons by `kind`, bold haloed landmark diamonds/stars, dashed warm-orange S3 parcel frames, cased sky-blue rail bridges & dashed emerald fence removals, and olive/sage/emerald shade tree markers (unchecked by default).
- **Existing District Buildings (`buildings_existing.qml`):** Muted architectural stone/pastel fills categorized by `land_use` (warm stone residential, slate-blue BGU academic, dusty rose Soroka hospital, sage-teal Gav-Yam tech, soft ochre commercial) with subtle dark outlines so streets and proposed infill read crisply.
- **Added / Proposed Infill Buildings (`buildings_infill.qml`):** Vibrant, high-contrast fills with crisp dark borders (vivid orange mixed-use, warm amber residential, gold dormitories, cyan innovation offices, cobalt BGU academic, emerald kindergartens) so proposed development pops immediately alongside streets and over satellite imagery.
- **Surrounding Context Buildings (`buildings_context.qml`):** Light translucent neutral footprints (`#cbd5e1` / `#d6cfc2`) providing wider Beer Sheva urban fabric context without visually competing with the district.
- **Vehicular Arterials & Collectors (`streets_hierarchy.qml`):** Primary arterials in warm amber-gold (`#e09f3e`) with dark slate casing; secondary arterials in soft ochre (`#f2cc6c`); tertiary collectors in off-white (`#f8fafc`) with slate casing; local/service roads in neutral cool grays.
- **Pedestrian Promenades, Bridges & Active Mobility:** Shaded promenades in cased emerald (`#10b981`), pedestrian bridges in cased sky-blue (`#38bdf8`), bike lanes in cased violet (`#7c3aed`), separate OSM sidewalks in teal (`#0d9488`), crossings in dashed rose-red (`#e11d48`), campus/courtyard walks in warm sand-umber (`#9a7b56`), and perimeter connectors in dashed cerulean (`#0284c7`).
- **Barriers, Gates & Rail:** Active fences/barriers appear in bold dashed crimson (`#dc2626`) while removed barriers (`active=0`) are hidden by default (`render="false"`); railway tracks use a classic charcoal-and-white tie pattern.

## Street Layer Attribute Schema (`*_streets`)

- `hierarchy_tier`: `1_arterial`, `2_collector`, `3_local_road`, `4_pedestrian_cycling`
- `element_type`: Detailed streetscape classification (`arterial_primary`, `arterial_secondary`, `collector_tertiary`, `local_residential`, `living_street`, `service_road`, `promenade`, `pedestrian_bridge`, `bikelane_cycleway`, `sidewalk`, `crossing`, `pedestrian_street`, `footway`, `path_track`, `steps`, `infill_connector`)
- `mode_group`: `vehicular_road`, `cycling`, `pedestrian`, `shared_promenade`, `bridge_crossing`
- `kind`, `highway`, `zone`, `corridor_tag`: Simulation network attributes
- `width_m`, `length_m`, `shade`, `barrier_friction_s`: Physical & microclimate geometry/friction attributes
- `is_promenade`, `is_bridge`, `is_crossing`, `is_gate_link`, `is_new_infill` / `is_new_in_scenario`: Boolean flags (`0`/`1`)
- `source`: `osm`, `scenario_intervention`, `infill_courtyard`, `infill_connector`, or `north_campus_plan`
- `osm_way_id`, `name_en`, `name_he`: Recovered OSM way ID and bilingual street/bridge names
- `sidewalk_tag`, `footway_subtag`, `cycleway_tag`, `bicycle_tag`, `segregated`, `crossing_type`, `lanes`, `oneway`, `maxspeed`, `surface`, `lit`: Recovered OSM streetscape tags
