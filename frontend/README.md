# Frontend

Interactive 3D web viewer for Innovation Communities (Vite + Three.js + Takram Atmosphere).

> **Note:** This project is under construction with no hosted live website. Build and test the viewer locally in your own Node.js / Python environment.

## Prerequisites

- Node.js 22+
- Python 3.12+ (used during dev/build to package `simulation/data/` into `public/data/bundle.json.gz`)

## Run locally

```sh
cd frontend
npm install
npm run dev
```

Open `http://127.0.0.1:4176/`.

## Build and preview

```sh
npm run build
npm run preview
```

## Validate

```sh
python3 scripts/validate_app.py --static-only
```

Omit `--static-only` to also run the headless Google Chrome WebGL2 audit (requires `Pillow` and `websockets` from `../simulation/requirements.txt`).
