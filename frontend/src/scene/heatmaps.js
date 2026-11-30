import * as THREE from 'three';

const HEAT_WINDOWS = ['all_24h', 'morning_07_10', 'midday_11_15', 'evening_18_23'];

function lerpColorStops(stops, t, outColor) {
  const clamped = Math.max(0, Math.min(1, t));
  for (let i = 0; i < stops.length - 1; i++) {
    const a = stops[i];
    const b = stops[i + 1];
    if (clamped >= a.t && clamped <= b.t) {
      const f = (clamped - a.t) / Math.max(1e-6, b.t - a.t);
      outColor.setRGB(
        a.r + (b.r - a.r) * f,
        a.g + (b.g - a.g) * f,
        a.b + (b.b - a.b) * f
      );
      return outColor;
    }
  }
  const last = stops[stops.length - 1];
  return outColor.setRGB(last.r, last.g, last.b);
}

// Absolute flow palette (MineScope blue-gold thermal spectrum — zero neon green!)
const ABS_FLOW_STOPS = [
  { t: 0.0, r: 0.11, g: 0.24, b: 0.42 },
  { t: 0.28, r: 0.29, g: 0.62, b: 0.84 },
  { t: 0.56, r: 0.45, g: 0.76, b: 0.93 },
  { t: 0.80, r: 0.91, g: 0.73, b: 0.39 },
  { t: 1.0, r: 1.0, g: 0.96, b: 0.82 },
];

// Delta positive (surge): MineScope Luminous Ice-Sky Blue (#4a9fd6 -> #74c2ee -> #e0f5ff)
const DELTA_POS_STOPS = [
  { t: 0.0, r: 0.22, g: 0.52, b: 0.78 },
  { t: 0.40, r: 0.29, g: 0.62, b: 0.84 },
  { t: 0.75, r: 0.45, g: 0.76, b: 0.93 },
  { t: 1.0, r: 0.88, g: 0.96, b: 1.0 },
];

// Delta negative (relieved): muted terracotta -> Warm Coral (#e08063)
const DELTA_NEG_STOPS = [
  { t: 0.0, r: 0.58, g: 0.28, b: 0.22 },
  { t: 0.55, r: 0.88, g: 0.50, b: 0.39 },
  { t: 1.0, r: 0.98, g: 0.69, b: 0.58 },
];

function stayWeightForWindow(sp, wk) {
  // sp: [0:x_dm, 1:y_dm, 2:dwell_s, 3:meetings, 4:visits, 5:morning_w, 6:midday_w, 7:evening_w, 8:kind, 9:label]
  if (wk === 'morning_07_10') return Number(sp[5] || 0);
  if (wk === 'midday_11_15') return Number(sp[6] || 0);
  if (wk === 'evening_18_23') return Number(sp[7] || 0);
  return Number(sp[2] || 0) * 0.02 + Number(sp[3] || 0) * 14.0 + Number(sp[4] || 0) * 1.4;
}

export class HeatmapSystem {
  constructor(scene, bundle) {
    this.scene = scene;
    this.bundle = bundle;

    const meta = bundle.meta;
    this.widthM = Number(meta.width_m || 2426.5);
    this.heightM = Number(meta.height_m || 1774.0);
    this.halfW = this.widthM * 0.5;
    this.halfH = this.heightM * 0.5;
    this.invScale = 1 / Number(meta.coord_scale || 10);

    this.scIdx = 0;
    this.windowKey = 'all_24h';
    this.heatMode = 'absolute';
    this.showFlow = false;
    this.showInteraction = false;

    this.flowCache = new Map();
    this.interactionCache = new Map();

    this.group = new THREE.Group();
    this.group.name = 'heatmaps';
    this.scene.add(this.group);

    this.flowMesh = null;

    // Ground-draped interaction heatmap plane
    const planeGeo = new THREE.PlaneGeometry(this.widthM, this.heightM);
    planeGeo.rotateX(-Math.PI / 2);
    this.interactionMat = new THREE.MeshBasicMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: 0.88,
      depthWrite: false,
      polygonOffset: true,
      polygonOffsetFactor: -4,
      polygonOffsetUnits: -4,
      toneMapped: false,
    });
    this.interactionMesh = new THREE.Mesh(planeGeo, this.interactionMat);
    this.interactionMesh.position.y = 0.44;
    this.interactionMesh.renderOrder = 20;
    this.interactionMesh.visible = false;
    this.group.add(this.interactionMesh);

    this._precomputeNormalization();
  }

  _precomputeNormalization() {
    this.p94Flow = {};
    this.p94DeltaFlow = {};
    this.baselineFlowByPoly = {};
    this.p94Stay = {};

    const sc0 = this.bundle.scenarios[0];
    for (const wk of HEAT_WINDOWS) {
      // Build baseline flow lookup by polyline index for accurate delta comparison
      const baseMap = new Map();
      const baseFlows = sc0?.edge_flow_windows?.[wk] || [];
      for (let i = 0; i < (sc0?.edges?.length || 0); i++) {
        const polyIdx = sc0.edges[i][1];
        const v = Number(baseFlows[i] || 0);
        baseMap.set(polyIdx, Math.max(baseMap.get(polyIdx) || 0, v));
      }
      this.baselineFlowByPoly[wk] = baseMap;

      const allVals = [];
      const allDeltas = [];
      const stayVals = [];

      for (const sc of this.bundle.scenarios) {
        const ef = sc.edge_flow_windows?.[wk] || [];
        for (let i = 0; i < ef.length; i++) {
          const v = Number(ef[i] || 0);
          if (v > 0) allVals.push(v);
          const polyIdx = sc.edges[i]?.[1];
          const bv = baseMap.get(polyIdx) || 0;
          const d = Math.abs(v - bv);
          if (d > 2) allDeltas.push(d);
        }

        for (const sp of sc.stay_points || []) {
          const w = stayWeightForWindow(sp, wk);
          if (w > 0) stayVals.push(w);
        }
      }

      allVals.sort((a, b) => a - b);
      allDeltas.sort((a, b) => a - b);
      stayVals.sort((a, b) => a - b);

      const pickP = (arr, p, floor) =>
        arr.length ? Math.max(floor, arr[Math.min(arr.length - 1, Math.floor(arr.length * p))]) : floor;

      this.p94Flow[wk] = pickP(allVals, 0.94, 40);
      this.p94DeltaFlow[wk] = pickP(allDeltas, 0.94, 25);
      this.p94Stay[wk] = pickP(stayVals, 0.94, 50);
    }
  }

  setState({ scIdx, windowKey, heatMode, showFlow, showInteraction }) {
    let dirtyFlow = false;
    let dirtyInter = false;

    if (scIdx !== undefined && scIdx !== this.scIdx) {
      this.scIdx = Math.max(0, Math.min(this.bundle.scenarios.length - 1, scIdx));
      dirtyFlow = true;
      dirtyInter = true;
    }
    if (windowKey !== undefined && windowKey !== this.windowKey) {
      this.windowKey = HEAT_WINDOWS.includes(windowKey) ? windowKey : 'all_24h';
      dirtyFlow = true;
      dirtyInter = true;
    }
    if (heatMode !== undefined && heatMode !== this.heatMode) {
      this.heatMode = heatMode === 'delta' ? 'delta' : 'absolute';
      dirtyFlow = true;
      dirtyInter = true;
    }
    if (showFlow !== undefined) {
      const next = Boolean(showFlow);
      if (next !== this.showFlow) {
        this.showFlow = next;
        if (next) dirtyFlow = true;
      }
    }
    if (showInteraction !== undefined) {
      const next = Boolean(showInteraction);
      if (next !== this.showInteraction) {
        this.showInteraction = next;
        if (next) dirtyInter = true;
      }
    }

    if (this.showFlow && (dirtyFlow || !this.flowMesh)) {
      this._updateFlowMesh();
    }
    if (this.flowMesh) {
      this.flowMesh.visible = this.showFlow;
    }

    if (this.showInteraction && (dirtyInter || !this.interactionMat.map)) {
      this._updateInteractionTexture();
    }
    this.interactionMesh.visible = this.showInteraction;
  }

  _buildFlowGeometry(scIdx, wk, mode) {
    const sc = this.bundle.scenarios[scIdx];
    const polylines = this.bundle.base.polylines || [];
    const flows = sc?.edge_flow_windows?.[wk] || [];
    const baseMap = this.baselineFlowByPoly[wk];
    const scaleAbs = this.p94Flow[wk] || 100;
    const scaleDel = this.p94DeltaFlow[wk] || 50;

    const isDelta = mode === 'delta' && scIdx > 0;

    const pos = [];
    const col = [];
    const c = new THREE.Color();

    for (let i = 0; i < (sc?.edges?.length || 0); i++) {
      const e = sc.edges[i];
      const polyIdx = e[1];
      if (polyIdx < 0 || polyIdx >= polylines.length) continue;
      const pts = polylines[polyIdx];
      if (!pts || pts.length < 2) continue;

      const v = Number(flows[i] || 0);
      let norm = 0;
      let widthM = 2.0;
      let yElev = 0.62;

      if (isDelta) {
        const bv = baseMap.get(polyIdx) || 0;
        const delta = v - bv;
        const mag = Math.min(1.0, Math.pow(Math.abs(delta) / scaleDel, 0.72));
        if (mag < 0.06) continue; // Keep unchanged streets clean so surges/relief pop!
        norm = mag;
        widthM = 2.6 + mag * 11.5;
        yElev = 0.65 + mag * 1.15;
        lerpColorStops(delta >= 0 ? DELTA_POS_STOPS : DELTA_NEG_STOPS, mag, c);
      } else {
        if (v <= 0) continue;
        norm = Math.min(1.0, Math.pow(v / scaleAbs, 0.68));
        if (norm < 0.04) continue;
        widthM = 2.2 + norm * 11.2;
        yElev = 0.60 + norm * 1.25;
        lerpColorStops(ABS_FLOW_STOPS, norm, c);
      }

      // Lift bridge flows neatly onto bridge deck height
      const isBridge = Boolean((e[5] || 0) & 8);
      if (isBridge) yElev += 5.4;

      const hw = widthM * 0.5;
      for (let j = 0; j < pts.length - 1; j++) {
        const ax = pts[j][0] - this.halfW;
        const az = this.halfH - pts[j][1];
        const bx = pts[j + 1][0] - this.halfW;
        const bz = this.halfH - pts[j + 1][1];
        const dx = bx - ax;
        const dz = bz - az;
        const len = Math.hypot(dx, dz);
        if (len < 0.05) continue;
        const px = (-dz / len) * hw;
        const pz = (dx / len) * hw;

        pos.push(
          ax - px, yElev, az - pz,
          bx + px, yElev, bz + pz,
          bx - px, yElev, bz - pz,
          ax - px, yElev, az - pz,
          ax + px, yElev, az + pz,
          bx + px, yElev, bz + pz
        );
        for (let k = 0; k < 6; k++) {
          col.push(c.r, c.g, c.b);
        }
      }
    }

    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    geo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
    return geo;
  }

  _updateFlowMesh() {
    const key = `${this.scIdx}:${this.windowKey}:${this.heatMode}`;
    let geo = this.flowCache.get(key);
    if (!geo) {
      geo = this._buildFlowGeometry(this.scIdx, this.windowKey, this.heatMode);
      this.flowCache.set(key, geo);
    }

    if (!this.flowMesh) {
      const mat = new THREE.MeshBasicMaterial({
        vertexColors: true,
        transparent: true,
        opacity: 0.90,
        depthWrite: false,
        side: THREE.DoubleSide,
        toneMapped: false,
      });
      this.flowMesh = new THREE.Mesh(geo, mat);
      this.flowMesh.renderOrder = 25;
      this.group.add(this.flowMesh);
    } else {
      this.flowMesh.geometry = geo;
    }
  }

  _accumulateStayField(sc, wk, gridW, gridH) {
    const field = new Float32Array(gridW * gridH);
    const scale = this.p94Stay[wk] || 80;
    const radPx = 22; // ~70m Gaussian radius in simulation meters
    const sigma2 = (radPx * 0.44) ** 2;

    for (const sp of sc?.stay_points || []) {
      const w = stayWeightForWindow(sp, wk);
      if (w <= 0) continue;
      const normW = Math.min(2.2, w / scale);
      const sx = sp[0] * this.invScale;
      const sy = sp[1] * this.invScale;

      const cx = (sx / this.widthM) * gridW;
      const cy = ((this.heightM - sy) / this.heightM) * gridH;

      const x0 = Math.max(0, Math.floor(cx - radPx));
      const x1 = Math.min(gridW - 1, Math.ceil(cx + radPx));
      const y0 = Math.max(0, Math.floor(cy - radPx));
      const y1 = Math.min(gridH - 1, Math.ceil(cy + radPx));

      for (let py = y0; py <= y1; py++) {
        const dy = py - cy;
        const dy2 = dy * dy;
        const rowOff = py * gridW;
        for (let px = x0; px <= x1; px++) {
          const dx = px - cx;
          const d2 = dx * dx + dy2;
          if (d2 > radPx * radPx) continue;
          field[rowOff + px] += normW * Math.exp(-d2 / (2 * sigma2));
        }
      }
    }
    return field;
  }

  _buildInteractionTexture(scIdx, wk, mode) {
    const gridW = 512;
    const gridH = 384;
    const sc = this.bundle.scenarios[scIdx];
    const isDelta = mode === 'delta' && scIdx > 0;

    const field = this._accumulateStayField(sc, wk, gridW, gridH);
    const baseField = isDelta ? this._accumulateStayField(this.bundle.scenarios[0], wk, gridW, gridH) : null;

    const canvas = document.createElement('canvas');
    canvas.width = gridW;
    canvas.height = gridH;
    const ctx = canvas.getContext('2d');
    const img = ctx.createImageData(gridW, gridH);
    const data = img.data;
    const c = new THREE.Color();

    // Dynamic peak scaling so the density field always glows cleanly without hard clipping
    let peak = 0.01;
    for (let i = 0; i < field.length; i++) {
      const val = isDelta ? Math.abs(field[i] - baseField[i]) : field[i];
      if (val > peak) peak = val;
    }
    const normDiv = Math.max(0.45, peak * 0.68);

    for (let i = 0; i < field.length; i++) {
      const o = i * 4;
      if (isDelta) {
        const diff = field[i] - baseField[i];
        const t = Math.min(1.0, Math.abs(diff) / normDiv);
        if (t < 0.05) {
          data[o + 3] = 0;
          continue;
        }
        lerpColorStops(diff >= 0 ? DELTA_POS_STOPS : DELTA_NEG_STOPS, t, c);
        data[o] = Math.round(c.r * 255);
        data[o + 1] = Math.round(c.g * 255);
        data[o + 2] = Math.round(c.b * 255);
        data[o + 3] = Math.round(Math.pow(t, 0.72) * 218);
      } else {
        const t = Math.min(1.0, field[i] / normDiv);
        if (t < 0.04) {
          data[o + 3] = 0;
          continue;
        }
        lerpColorStops(ABS_FLOW_STOPS, t, c);
        data[o] = Math.round(c.r * 255);
        data[o + 1] = Math.round(c.g * 255);
        data[o + 2] = Math.round(c.b * 255);
        data[o + 3] = Math.round(Math.pow(t, 0.75) * 212);
      }
    }

    ctx.putImageData(img, 0, 0);
    const tex = new THREE.CanvasTexture(canvas);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.minFilter = THREE.LinearFilter;
    tex.magFilter = THREE.LinearFilter;
    tex.needsUpdate = true;
    return tex;
  }

  _updateInteractionTexture() {
    const key = `${this.scIdx}:${this.windowKey}:${this.heatMode}`;
    let tex = this.interactionCache.get(key);
    if (!tex) {
      tex = this._buildInteractionTexture(this.scIdx, this.windowKey, this.heatMode);
      this.interactionCache.set(key, tex);
    }
    this.interactionMat.map = tex;
    this.interactionMat.needsUpdate = true;
  }

  dispose() {
    for (const g of this.flowCache.values()) g.dispose();
    for (const t of this.interactionCache.values()) t.dispose();
    this.flowMesh?.material?.dispose();
    this.interactionMesh.geometry.dispose();
    this.interactionMat.dispose();
  }
}
