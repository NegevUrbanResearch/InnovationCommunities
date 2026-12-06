# Innovation Communities

Innovation Communities simulates a weekday in Beer-Sheva’s Innovation District. It asks how changes to walking routes, campus entrances, and nearby housing and services could affect where people walk, where they stop, and whom they meet around Ben-Gurion University (BGU), Soroka Medical Center, and Gav-Yam High-Tech Park.

> **Status: Private / Under Construction.** This repository is private while the district model and viewer are under active development. No live public website is currently hosted; to explore or test the viewer, build and run it locally in your own environment (see [Run it locally](#run-it-locally)).

## The district and the three scenarios

All spatial and population inputs live in an editable QGIS GeoPackage (`simulation/data/qgis/street_networks.gpkg`, opened in QGIS via `simulation/data/qgis/beer_sheva_street_networks.qgs`). The sync script turns streets, footpaths, crossings, and bridges into a pedestrian network, then attaches buildings, venues, trees, and district entry points to it. Each link has a length, width, and estimated shade; gates and crossings can add waiting time. The three scenarios change which links are available and what a pedestrian can reach from them. [QGIS sync](simulation/scripts/sync_from_qgis.py) · [QGIS data guide](simulation/data/qgis/README.md)

| Scenario | What it models |
| --- | --- |
| **Today** (`baseline`) | Fenced campuses, two crossings between BGU and Soroka, and one pedestrian connection across the railway. |
| **Open Ben-Gurion** (`open_boulevard`) | Opens the campus edges along David Ben-Gurion Boulevard and adds a shaded promenade with ten crossings between BGU and Soroka. The railway connection stays the same. |
| **Connected Mixed-Use** (`connected_mixed_use`) | Keeps the promenade, replaces perimeter fences with permeable double-sided edge housing along Ben-Gurion Boulevard, preserves the Chyutin North Campus courts, adds four shaded railway crossings, introduces zero-lot desert courtyard ("Kasbah / rug") blocks aligned to `-28.5° / +61.5°` across redeveloped parking lots and Northeast quarters with a `55 m` office/academic railway acoustic buffer, adds eight shaded green pocket parks, and colors Dark Canvas buildings by land use with a separated Agents/Buildings legend. Some agents are assigned homes in the new housing. |

## Who is simulated

Each run uses 38,000 simulated people. The population specification estimates how many people from each group are in the district on a busy academic weekday. It records the institutional, neighborhood, and rail figures used to make those estimates and the assumptions used to turn them into weekday counts. [Population specification](simulation/data/population_spec.json)

| Group | Agents |
| --- | ---: |
| BGU students | 13,200 |
| BGU faculty and staff | 3,100 |
| Soroka medical staff | 4,100 |
| Soroka visitors | 6,100 |
| Gav-Yam tech and ICT workers | 4,000 |
| District residents | 7,500 |

The population generator assigns each agent a role, an origin, a walking speed, and a daily schedule. A student might have class and lunch on the schedule, while a hospital worker’s day is organized around a shift. Agents start from a home in the district or enter the walking network through the train station, a car or bus entry point, or a connection from nearby neighborhoods. The runs reuse agent IDs, roles, and random seeds so the same modeled people can be followed across scenarios. Connected Mixed-Use changes some home and commute assignments as part of the scenario. [Population generator](simulation/scripts/population.py)

## How a day runs

1. **Start scheduled activities.** The schedule gives an agent a reason to move, such as a class, a shift, or a lunch break. Work and class can have fixed destinations. For a flexible activity, the simulator can shortlist nearby venues that are open, reachable, and suited to the activity.
2. **Find a path.** The routing code calculates possible paths to the destination and estimates walk time, shade, crowding, and crossing delays. The simulator uses the fastest route when the alternatives offer little difference. It asks the decision model to weigh meaningful tradeoffs.
3. **Move and respond to events.** The simulator advances in 10-second steps. It moves pedestrians along the network, slows walking on crowded links, and tracks time spent waiting or stopped. A gate, a passing venue, or a nearby pedestrian can trigger another choice. The same modeled daily heat and sunlight pattern provides context across scenarios.
4. **Record what happened.** Every 30 seconds the simulator checks for nearby encounters across the full population and saves a replay frame for the same 4,000 agents in each scenario. The viewer animates that sample. The scenario totals include all 38,000 agents. [Simulation loop](simulation/scripts/simulate.py) · [Routing code](simulation/scripts/routing.py)

## Where the decision model comes in

The simulator decides when there is a choice and supplies the options. It describes the pedestrian and the situation, including details such as time pressure, heat, and what each option involves. The decision model, `h2oai/h2o-lightning-4b`, returns a probability for each option. The simulator makes a repeatable random draw using those probabilities and applies the result to the agent’s route, destination, stop, or remaining schedule.

| When a choice comes up | What the simulator can do with the answer |
| --- | --- |
| A flexible activity starts | Send the agent to one of the shortlisted venues. |
| A trip has meaningfully different routes | Start the agent on the selected route, for example a longer route with more shade. |
| A crossing has a delay or a bridge is crowded | Wait and cross, take an available detour, or stay on the same side for a flexible trip. |
| An agent passes an open venue | Keep walking, pause briefly, or spend time at the venue before continuing. |
| The simulator selects a nearby pair of pedestrians | Continue without interacting, count a greeting, or pause both agents for a three- to five-minute chat. |
| An agent reaches a scheduled end-of-day choice | Head home, stay for food or coffee, or run an errand or pick up a child before heading home. |

At 11:05 in the recorded Open Ben-Gurion run, a Soroka staff member had three options for lunch. The simulator described the walk to each venue, the shade along the way, and the price. The hospital cafeteria was the cheaper option, and the outpatient bistro was the closest.

| Lunch option | Walk | Route shade | Model probability |
| --- | ---: | ---: | ---: |
| Soroka outpatient bistro | 1 min | 46% | 61.9% |
| Soroka hospital cafeteria | 2 min | 56% | 31.1% |
| Aliya–Soroka promenade café | 2 min | 48% | 7.0% |

The draw selected the promenade café. The simulator set it as the agent’s destination and calculated a route there. Opening the boulevard changes choices like this by making a venue reachable by a short walk without a gate delay. The run log records this decision as `call_001977`. [Open Ben-Gurion call log](simulation/data/runs/open_boulevard/calls.jsonl)

Many pedestrians face similar choices. The simulator groups those situations using categories such as role, heat, walk time, shade, and gate delay. It sends new situations to the model in batches, saves the probabilities, and makes a fresh draw each time an agent faces a choice. Across the three recorded runs, 98.3% of roughly 1.24 million decisions reused saved probabilities. [Decision engine](simulation/scripts/decisions.py) · [Decision templates](simulation/scripts/templates.py)

## Reading the results

These figures come from the recorded runs. Crossings count uses of designated links. The share of walking in shade uses each link’s estimated shade and the distance walked on it. The simulator favors pairs from different communities when looking for potential encounters. The encounter count includes greetings and chats between those groups.

| Measure | Today | Open Ben-Gurion | Connected Mixed-Use |
| --- | ---: | ---: | ---: |
| BGU–Soroka crossings | 4,779 | 28,875 | 30,845 |
| Railway crossings | 18,982 | 19,493 | 28,594 |
| Walking distance in shade | 43.1% | 49.4% | 64.2% |
| Mean delay per trip from crossings and crowding | 31.5 s | 14.4 s | 0.3 s |
| Cross-community encounters | 41,299 | 48,252 | 67,936 |
| Agents assigned a home inside the district | 5.9% | 5.9% | 25.0% |

The last row is a scenario input. Read the Connected Mixed-Use results as the combined effect, within the model, of new paths and venues together with the change in where some agents live. The recorded probabilities and encounter rules are assumptions about behavior. [Today run](simulation/data/runs/baseline/summary.json) · [Open Ben-Gurion run](simulation/data/runs/open_boulevard/summary.json) · [Connected Mixed-Use run](simulation/data/runs/connected_mixed_use/summary.json)

## Run it locally

Because no live public site is hosted while the project is under construction, build and run the viewer locally in your own environment. The browser plays back saved runs. Use **Map** to follow agents and see where activity concentrates, **Analytics** to compare scenario totals, and **Decisions** to inspect recorded options, probabilities, and selected actions. Each run includes a summary, replay data, and a log of model calls. The frontend automatically packages the simulation recordings (`export_app_data.py`) during `predev` and `prebuild`.

Use Node.js 22 or later and Python 3.12 or later in your own build environment:

```sh
cd frontend
npm ci
npm run dev
```

Or create and preview a local production build:

```sh
cd frontend
npm ci
npm run build
npm run preview
```

Then open `http://127.0.0.1:4176/` in your browser.

- Build the viewer and run its checks. [Frontend guide](frontend/README.md)
- Rebuild the worlds, run locally with heuristic choices, validate the recordings, or run the decision model on MIT Media Lab’s TARS GPU server. [Simulation guide](simulation/README.md)

## Maintainer

Maintained by **Ariel Noyman** (MIT Media Lab, City Science).
