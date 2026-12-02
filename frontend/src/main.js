// Shared scenario, workspace, map and playback controls.

import { SceneController } from './scene/controller.js';
import {
  SC_COLORS,
  SC_SHORT_TITLES,
  ORIGINS,
  resolveArchetypes,
  beerShevaTemp,
  fmtClock,
  fmtInt,
  fmtScaleValue,
  esc,
  createAgentCardController,
} from './agentCard.js';
import { createAnalyticsController } from './analytics.js';
import { createDecisionExplorer } from './decisions.js';
import { createOverlayController } from './overlay.js';

const $ = id => document.getElementById(id);
const wideDock = matchMedia('(min-width:761px)');

function fmtCompact(n) {
  const v = Number(n || 0);
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 10_000) return `${(v / 1_000).toFixed(1)}k`;
  return fmtInt(v);
}

// Load both raw gzip and server-decoded JSON.
async function loadBundle(url = './data/bundle.json.gz') {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Failed to fetch ${url}: HTTP ${res.status}`);
  const buf = await res.arrayBuffer();
  const bytes = new Uint8Array(buf);
  const isGzip = bytes.length >= 2 && bytes[0] === 0x1f && bytes[1] === 0x8b;
  if (isGzip) {
    const ds = new DecompressionStream('gzip');
    const text = await new Response(new Blob([bytes]).stream().pipeThrough(ds)).text();
    return JSON.parse(text);
  }
  return JSON.parse(new TextDecoder().decode(bytes));
}

const CAMERA_ICONS = {
  district:
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45"><rect x="2" y="2" width="12" height="12" rx="2"/><path d="M2 8h12M8 2v12"/></svg>',
  seam:
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45"><path d="M2 5h12M2 11h12M5 5v6M11 5v6"/></svg>',
  bridge:
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45"><path d="M1.5 11c2-4 11-4 13 0M3 11V8M8 11V7M13 11V8"/></svg>',
  north:
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45"><path d="M3 13V6l4-3 4 3v7M11 9h3v4H2"/></svg>',
};

const PLAY_SVG =
  '<svg viewBox="0 0 14 14" fill="currentColor"><path d="M3.4 2.2a.7.7 0 0 1 1.05-.6l7.2 4.8a.7.7 0 0 1 0 1.2l-7.2 4.8A.7.7 0 0 1 3.4 11.8V2.2Z"/></svg>';
const PAUSE_SVG =
  '<svg viewBox="0 0 14 14" fill="currentColor"><rect x="2.5" y="2" width="3.2" height="10" rx="1"/><rect x="8.3" y="2" width="3.2" height="10" rx="1"/></svg>';
const DEMO_PLAY_SVG =
  '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><g class="demo-orbit-ring"><path d="M13.2 8a5.2 5.2 0 1 1-1.52-3.68"/><path d="M11.7 2.2V4.3H9.6"/></g><path d="M6.6 5.8 10.2 8l-3.6 2.2V5.8Z" fill="currentColor" stroke="none"/></svg>';
const DEMO_PAUSE_SVG =
  '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><g class="demo-orbit-ring"><path d="M13.2 8a5.2 5.2 0 1 1-1.52-3.68"/><path d="M11.7 2.2V4.3H9.6"/></g><rect x="6.1" y="5.8" width="1.5" height="4.4" rx="0.5" fill="currentColor" stroke="none"/><rect x="8.5" y="5.8" width="1.5" height="4.4" rx="0.5" fill="currentColor" stroke="none"/></svg>';

const DEFAULT_TIME = 6 * 3600 + 25 * 60; // 06:25 (23100s)
const DEMO_SPEED = 1000;
const DEMO_OPACITY = 0.65;
const DEMO_AGENT_PID = 259;

function sunIconSvg(elevDeg, isNight) {
  if (isNight || elevDeg < -1) {
    return `<svg viewBox="0 0 16 16" fill="none" stroke="#a1dbff" stroke-width="1.45">
      <path d="M12.4 10.2A5.3 5.3 0 0 1 5.8 3.6a5.3 5.3 0 1 0 6.6 6.6Z" fill="rgba(161,219,255,0.22)"/>
    </svg>`;
  }
  if (elevDeg < 18) {
    return `<svg viewBox="0 0 16 16" fill="none" stroke="#e9a06c" stroke-width="1.45" stroke-linecap="round">
      <path d="M2 11.5h12"/>
      <path d="M4.6 11.5a3.4 3.4 0 0 1 6.8 0" fill="rgba(233,160,108,0.28)"/>
      <path d="M8 3.2v2M3.6 6.4l1.4 1.3M12.4 6.4 11 7.7"/>
    </svg>`;
  }
  return `<svg viewBox="0 0 16 16" fill="none" stroke="#e9bb63" stroke-width="1.45" stroke-linecap="round">
    <circle cx="8" cy="8" r="3" fill="rgba(233,187,99,0.32)"/>
    <path d="M8 1.8v1.7M8 12.5v1.7M1.8 8h1.7M12.5 8h1.7M3.6 3.6l1.2 1.2M11.2 11.2l1.2 1.2M12.4 3.6l-1.2 1.2M4.8 11.2l-1.2 1.2"/>
  </svg>`;
}

// ============================================================================
// Boot Sequence
// ============================================================================
let bundle;
try {
  $('load-msg').textContent = 'Loading the three district scenarios…';
  bundle = await loadBundle('./data/bundle.json.gz');
} catch (err) {
  $('load-title').textContent = 'Unable to load simulation data';
  $('load-msg').textContent = err.message;
  document.querySelector('.spinner').style.display = 'none';
  throw err;
}

const FRAME_DT = bundle.meta?.frame_interval_s || 30;
const MAX_T = 86400 - FRAME_DT;
const COORD_SCALE = bundle.meta?.coord_scale || 10;
const ARCHETYPES = resolveArchetypes(bundle.archetypes);

// Fallback derivations when reading pre-V6 bundles without timeline_48 / corridor_flows
function getTimeline48(sc) {
  if (Array.isArray(sc.timeline_48) && sc.timeline_48.length === 48) return sc.timeline_48;
  const hourlyAct = sc.summary?.hourly?.active_outdoor || new Array(24).fill(0);
  const hourlyEnc = sc.summary?.hourly?.encounters || sc.summary?.hourly?.cross_encounters || new Array(24).fill(0);
  const extShare = sc.summary?.commute_analysis?.external_commute_share ?? 0.6;
  const totalTrips = sc.summary?.total_trips || Math.round((sc.summary?.population || 38000) * 3.8);
  const sumAct = Math.max(1, hourlyAct.reduce((a, b) => a + Number(b || 0), 0));
  let cum = 0;
  const out = [];
  for (let i = 0; i < 48; i++) {
    const h = Math.floor(i / 2);
    const vAct = Number(hourlyAct[h] || 0);
    const ext = Math.round(vAct * extShare);
    const loc = Math.max(0, Math.round(vAct - ext));
    cum += (vAct * 0.5 / sumAct) * totalTrips;
    const inter = Math.round(Number(hourlyEnc[h] || 0) * 0.5);
    out.push([i * 1800, ext, loc, Math.round(cum), inter]);
  }
  return out;
}

function getCorridorFlows(sc) {
  if (sc.corridor_flows && typeof sc.corridor_flows === 'object') return sc.corridor_flows;
  const s = sc.summary || {};
  const counts = s.commute_analysis?.counts_by_origin || {};
  return {
    bgu_soroka: Number(s.bgu_soroka_crossings || 0),
    bgu_gavyam: Number(s.bgu_gavyam_crossings || 0),
    station_district: Number(counts.center_israel_train || 0) * 2,
    neighb_campus: Number(counts.adjacent_neighborhood_b || 0) * 2,
    internal_infill: Number(s.infill_poi_visits || 0),
    external_legs_total:
      (Number(counts.center_israel_train || 0) + Number(counts.greater_beersheba_commuter || 0)) * 2,
    total_trips: Number(s.total_trips || 0),
  };
}

// Canonical initial V8 state
const state = {
  topView: 'map',           // 'map' | 'analytics' | 'decisions'
  scIdx: 0, // 0: Today | 1: Open Ben-Gurion | 2: Connected Mixed-Use
  mapMode: 'live',          // 'live' | 'heatmap'
  timelineMode: 'activity', // 'activity' | 'growth' | 'interactions'
  basemap: 'satellite',     // 'satellite' | 'dark'
  environmentOpacity: 1,
  season: 'summer',         // 'summer' | 'spring' | 'winter'
  colorMode: 'role',        // 'origin' | 'role'
  is3D: true,
  activePreset: 'district',
  time: DEFAULT_TIME,       // 06:25 (23100s)
  playing: false,
  demoMode: false,
  speed: 250,
  layers: {
    agents: true,
    encounters: true,
    buildings: true,
    surroundingBuildings: true,
    districtBoundary: true,
    trees: true,
    streetNetwork: true,
    interventions: true,
    pois: false,            // OFF by default!
    landmarks: true,
    flowHeat: false,
    interactionHeat: false,
    shadows: true,
    atmosphere: true,
  },
  heatWindow: 'all_24h',
  heatMode: 'absolute',
  trackedPid: null,
  trackedFallbackStep: null,
  cardPos: { x: 240, y: 82 },
  activeStepIdx: 0,
  analytics: {
    metric: 'in_district',  // V8 #1 Default: Full 38,000-person "People in District"
    hour: DEFAULT_TIME / 3600,
  },
  panels: {
    scenario: false,
    layers: false,
    movement: false,
    legend: false,
  },
};

// Initialize Three.js + Takram Atmosphere SceneController
const viewportEl = $('viewport');
const scene = new SceneController();
try {
  $('load-msg').textContent = 'Preparing buildings, agents, and map layers…';
  await scene.init(viewportEl, bundle);
} catch (err) {
  $('load-title').textContent = '3D WebGL initialization failed';
  $('load-msg').textContent = err.message;
  document.querySelector('.spinner').style.display = 'none';
  throw err;
}

// ============================================================================
// Sub-Controllers (Agent Card, 2D Overlay, V8 Analytics Cockpit)
// ============================================================================
const agentCard = createAgentCardController({
  bundle,
  state,
  onJumpToStep(stp) {
    setTime(stp[0], { smooth: true });
    scene.flyToXY(stp[2] / COORD_SCALE, stp[3] / COORD_SCALE, 320);
  },
  onCenterTracked() {
    if (state.trackedPid === null) return;
    const sc = bundle.scenarios[state.scIdx];
    const conv = agentCard.getAgentConv(sc, state.trackedPid);
    const live = findAgentXYAtTime(sc, state.trackedPid, state.time);
    if (live) {
      scene.flyToXY(live.x, live.y, 320);
    } else if (conv.length) {
      const stp = conv[Math.min(conv.length - 1, Math.max(0, state.activeStepIdx))];
      scene.flyToXY(stp[2] / COORD_SCALE, stp[3] / COORD_SCALE, 320);
    }
  },
  onCloseTracked() {
    clearTrackedAgent();
  },
  onCardMoved() {
    overlay.draw(lastFramePayload, performance.now());
  },
});

const overlay = createOverlayController({
  canvas: $('overlay-canvas'),
  bundle,
  state,
  scene,
  agentCard,
});

const analytics = createAnalyticsController({
  bundle,
  state,
  onJumpToMap(tSec) {
    setTopView('map');
    setMapMode('live');
    setTime(tSec);
  },
  onTimeSeek(tSec, opts = {}) {
    setTime(tSec, opts);
  },
});

const decisions = createDecisionExplorer({
  bundle, state,
  onLocate(pid, step, index) {
    setTopView('map');
    setPlaying(false);
    setMapMode('live');
    setTime(step[0]);
    trackAgent(pid, false, step);
    agentCard.jumpToStep(index);
  },
  onTimeSeek(tSec, opts = {}) {
    setTime(tSec, opts);
  },
});

function findAgentXYAtTime(sc, pid, tSec) {
  const frames = sc.frames_flat || [];
  if (!frames.length) return null;
  const fi = Math.max(0, Math.min(frames.length - 1, Math.floor(tSec / FRAME_DT)));
  const f0 = frames[fi] || [];
  const f1 = frames[Math.min(frames.length - 1, fi + 1)] || [];
  const u = Math.max(0, Math.min(1, (tSec - fi * FRAME_DT) / FRAME_DT));
  for (let i = 0; i < f0.length; i += 4) {
    if (f0[i] === pid) {
      let xdm = f0[i + 1];
      let ydm = f0[i + 2];
      if (f1 !== f0 && u > 0.001) {
        for (let j = 0; j < f1.length; j += 4) {
          if (f1[j] === pid) {
            const dx = f1[j + 1] - xdm;
            const dy = f1[j + 2] - ydm;
            if (dx * dx + dy * dy < 902500) {
              xdm += dx * u;
              ydm += dy * u;
            }
            break;
          }
        }
      }
      return { x: xdm / COORD_SCALE, y: ydm / COORD_SCALE };
    }
  }
  return null;
}

// ============================================================================
// Left Rail Rendering
// ============================================================================
function renderScenarioButtons() {
  const list = $('an-sc-bar');
  const activeSc = bundle.scenarios[state.scIdx];
  const activeTag = $('scenario-active-tag');
  if (activeTag && activeSc) {
    activeTag.innerHTML = `<i style="background:${SC_COLORS[state.scIdx]}"></i><em>${esc(SC_SHORT_TITLES[state.scIdx] || activeSc.short_label)}</em>`;
  }
  if (list.childElementCount) {
    for (const button of list.children) button.setAttribute('aria-pressed', String(Number(button.dataset.sc) === state.scIdx));
    return;
  }
  bundle.scenarios.forEach((sc, idx) => {
    const button = document.createElement('button');
    button.className = 'an-sc-btn';
    button.dataset.sc = String(idx);
    button.setAttribute('aria-pressed', String(idx === state.scIdx));
    button.innerHTML = `<i style="background:${SC_COLORS[idx]}"></i>${esc(SC_SHORT_TITLES[idx] || sc.short_label)}`;
    button.onclick = () => selectScenario(idx);
    list.append(button);
  });
}

const DARK_LANDUSE_LEGEND = [
  { label: 'Mixed-Use Housing', color: '#c88b65' },
  { label: 'Housing & Dormitories', color: '#bfa56e' },
  { label: 'Academic & Research Labs', color: '#6e9b8f' },
  { label: 'Offices & Tech R&D', color: '#6684a3' },
  { label: 'Civic & Childcare', color: '#a67587' },
];

function renderAgentLegend() {
  const heat = state.mapMode === 'heatmap';
  $('legend-title').textContent = heat ? 'Heatmap legend' : 'Legend';
  const modeRow = $('legend-mode-row');
  if (modeRow) modeRow.hidden = heat;
  const colorSeg = $('color-seg');
  if (colorSeg) {
    colorSeg.hidden = heat;
    colorSeg.querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.color === state.colorMode)));
  }
  $('heat-legend').hidden = !heat;
  $('legend-entries').hidden = heat;
  $('legend-scale').hidden = heat;

  const sc = bundle.scenarios[state.scIdx];
  const entries = state.colorMode === 'role' ? resolveArchetypes(bundle.archetypes) : ORIGINS;
  $('legend-entries').innerHTML = entries.map(item => `<span><i style="background:${item.color}"></i>${esc(item.label)}</span>`).join('');
  const summary = sc.summary;
  $('legend-scale').textContent = `One map dot represents ${fmtScaleValue(summary.visual_scale_factor || 1)} people`;

  const bKey = $('building-key');
  const showBuildingsKey = !heat && state.layers.buildings && state.basemap === 'dark';
  bKey.hidden = !showBuildingsKey;
  if (showBuildingsKey) {
    const hasProposed = Boolean(
      sc.extra_buildings?.length ||
      sc.interventions?.some(i => i.id === 'int_infill_Z1_bgu_north_quarter')
    );
    const hasPocketParks = Boolean(
      sc.interventions?.some(i => i.id?.startsWith('int_park_pocket_'))
    );
    let html = '<div class="bk-head">Buildings</div><div class="bk-list">'
      + '<span class="bk-item"><i class="bk-rect" style="background:#6e706c"></i>Existing Buildings</span>';
    if (hasProposed) {
      html += '<div class="bk-sub">Proposed by land use</div>'
        + DARK_LANDUSE_LEGEND.map(
          item => `<span class="bk-item"><i class="bk-rect" style="background:${item.color}"></i>${esc(item.label)}</span>`
        ).join('');
    }
    if (hasPocketParks) {
      html += '<span class="bk-item"><i class="bk-rect" style="background:#4c6b42"></i>Pocket Parks</span>';
    }
    html += '</div>';
    bKey.innerHTML = html;
  }
}

function renderCameraPresets() {
  const presets = bundle.camera_presets || [
    { id: 'district', label: 'District' },
    { id: 'seam', label: 'Ben-Gurion' },
    { id: 'bridge', label: 'Gav-Yam & Rail' },
    { id: 'north', label: 'North Campus' },
  ];
  const cl = $('camera-list');
  cl.replaceChildren();
  presets.filter(p => p.id !== 'district').forEach(p => {
    const displayLabel = p.id === 'north' ? 'North Campus' : p.label;
    const b = document.createElement('button');
    b.className = 'cam-item';
    b.dataset.preset = p.id;
    b.setAttribute('aria-pressed', String(p.id === state.activePreset));
    b.innerHTML = `${CAMERA_ICONS[p.id] || CAMERA_ICONS.district}<span>${esc(displayLabel)}</span>`;
    b.onclick = () => flyPreset(p.id);
    cl.appendChild(b);
  });
}

// ============================================================================
// Crisp Right-Side Floating Movement & Activity Panel (274px)
// ============================================================================
const CORRIDOR_DEFS = [
  { key: 'bgu_soroka', label: 'BGU ↔ Soroka', color: '#74c2ee', higherGood: true },
  { key: 'bgu_gavyam', label: 'BGU ↔ Gav-Yam', color: '#a1dbff', higherGood: true },
  { key: 'station_district', label: 'Station ↔ District', color: '#e08063', higherGood: false },
  { key: 'neighb_campus', label: 'Neighb. B ↔ Campus', color: '#95a4f0', higherGood: true },
];

// Cached wave scale so live time dot updates in O(1) without rebuilding SVG
let waveMeta = { maxV: 1, series: new Array(24).fill(0) };

function renderRightAnalysis() {
  const scs = bundle.scenarios;
  const baseSc = scs[0];
  const curSc = scs[state.scIdx];
  const base = baseSc.summary;
  const cur = curSc.summary;
  const cm = cur.commute_analysis || {};

  // Scale note
  const pop = Number(cur.population || 0);
  const popVis = Number(cur.population_visualized || pop);
  const scale = Number(cur.visual_scale_factor || pop / Math.max(1, popVis));
  $('an-scale-note').innerHTML =
    scale > 1.05
      ? `<strong>${fmtInt(pop)} people/day</strong><span>1 dot = ${fmtScaleValue(scale)}</span>`
      : `<strong>${fmtInt(pop)} people/day</strong><span>1:1 agents</span>`;

  // Graph 1: Inter-District Movement Corridors
  const allFlows = scs.map(getCorridorFlows);
  const baseFlow = allFlows[0];
  const curFlow = allFlows[state.scIdx];
  $('mv-sub').textContent = 'Trips / day';
  $('movement-key').innerHTML = `<span><i></i>Today</span>${state.scIdx ? `<span><i></i>${esc(SC_SHORT_TITLES[state.scIdx])}</span>` : ''}`;
  const maxFlow = Math.max(1, ...allFlows.flatMap(f => CORRIDOR_DEFS.map(cd => Number(f[cd.key] || 0))));
  const corridorRows = CORRIDOR_DEFS.map(cd => {
    const val = Number(curFlow[cd.key] || 0);
    const baseline = Number(baseFlow[cd.key] || 0);
    const pct = baseline ? Math.round(100 * (val - baseline) / baseline) : null;
    const badge = state.scIdx && pct !== null ? `<span class="mv-badge">${pct > 0 ? '+' : ''}${pct}%</span>` : '';
    const bar = (n, cls, name) => `<div class="corridor-bar ${cls}" title="${esc(name)} · ${fmtInt(n)} trips"><i style="width:${100*n/maxFlow}%"></i></div>`;
    return `<div class="mv-row"><div class="mv-top"><span class="mv-name">${esc(cd.label)}</span>
      <span class="mv-vals">${fmtInt(val)}${badge}</span></div>
      ${bar(baseline, 'baseline', 'Today')}${state.scIdx ? bar(val, 'selected', SC_SHORT_TITLES[state.scIdx]) : ''}</div>`;
  });
  $('mv-corridors').innerHTML = corridorRows.slice(0, 2).join('');
  $('mv-other').innerHTML = corridorRows.slice(2).join('');

  // Graph 2: Commute Origins vs Live-Work Inside District
  const shares = cm.shares_by_origin || {};
  const extPct = Math.round((cm.external_commute_share ?? 0.64) * 100);
  const lwPct = Math.round((shares.district_live_work ?? cm.live_work_share ?? 0.06) * 100);
  const saved = Number(cm.external_commutes_saved_vs_baseline || 0);
  $('an-saved').textContent = saved > 0 ? `−${fmtInt(saved)} legs/d` : '';

  $('an-origin-bar').innerHTML = ORIGINS.map(
    o => `<span style="width:${Math.max(0, (shares[o.id] ?? 0) * 100).toFixed(1)}%;background:${o.color}" title="${esc(o.label)}: ${Math.round((shares[o.id] ?? 0) * 100)}%"></span>`,
  ).join('');
  $('an-origin-summary').innerHTML = `<strong>${extPct}%</strong> commute · <strong>${lwPct}%</strong> live inside`;

  // Graph 3: 24-Hour Activity Wave
  const baseWave = base.hourly?.active_outdoor || new Array(24).fill(0);
  const curWave = cur.hourly?.active_outdoor || new Array(24).fill(0);
  const maxW = Math.max(1, ...scs.flatMap(s => s.summary?.hourly?.active_outdoor || [0])) * 1.08;
  waveMeta = { maxV: maxW, series: curWave };

  const W = 262;
  const H = 72;
  const L = 4;
  const R = 4;
  const T = 6;
  const B = 15;
  const pw = W - L - R;
  const ph = H - T - B;
  const xOf = hr => L + (Math.max(0, Math.min(24, hr)) / 24) * pw;
  const yOf = v => T + ph - (Math.max(0, Math.min(maxW, v)) / maxW) * ph;

  const curCol = SC_COLORS[state.scIdx] || '#74c2ee';
  const curPts = curWave.map((v, h) => `${xOf(h + 0.5).toFixed(1)},${yOf(v).toFixed(1)}`).join(' ');
  const basePts = baseWave.map((v, h) => `${xOf(h + 0.5).toFixed(1)},${yOf(v).toFixed(1)}`).join(' ');

  let svg = `<defs>
    <linearGradient id="rc-wave-fill" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="${curCol}" stop-opacity="0.28"/>
      <stop offset="100%" stop-color="${curCol}" stop-opacity="0.01"/>
    </linearGradient>
  </defs>`;
  svg += `<rect x="${xOf(18).toFixed(1)}" y="${T}" width="${(xOf(23) - xOf(18)).toFixed(1)}" height="${ph}" fill="rgba(116,194,238,0.10)" rx="2"/>`;
  svg += `<polygon points="${xOf(0.5).toFixed(1)},${(T + ph).toFixed(1)} ${curPts} ${xOf(23.5).toFixed(1)},${(T + ph).toFixed(1)}" fill="url(#rc-wave-fill)"/>`;
  if (state.scIdx > 0) {
    svg += `<polyline points="${basePts}" fill="none" stroke="rgba(224,128,99,0.60)" stroke-width="1.35" stroke-dasharray="3,2.5"/>`;
  }
  svg += `<polyline points="${curPts}" fill="none" stroke="${curCol}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
  svg += `<line id="rc-wave-line" x1="0" y1="${T}" x2="0" y2="${T + ph}" stroke="rgba(228,238,243,0.55)" stroke-width="1" stroke-dasharray="2,2"/>`;
  svg += `<circle id="rc-wave-dot" cx="0" cy="0" r="3.6" fill="#ffffff" stroke="${curCol}" stroke-width="1.8"/>`;

  [0, 6, 12, 18, 24].forEach(hr => {
    const x = xOf(hr);
    const anchor = hr === 0 ? 'start' : hr === 24 ? 'end' : 'middle';
    svg += `<text x="${x.toFixed(1)}" y="${H - 2}" text-anchor="${anchor}" fill="#7690a0" font-size="8.5" font-family="monospace">${String(hr).padStart(2, '0')}h</text>`;
  });
  $('rc-wave-svg').innerHTML = svg;

  const evCur = Number(cur.evening_vitality || 0);
  const evBase = Number(base.evening_vitality || 1);
  const evPct = state.scIdx > 0 ? Math.round(((evCur - evBase) / evBase) * 100) : 0;
  $('rc-wave-foot').innerHTML =
    state.scIdx > 0 && Math.abs(evPct) >= 1
      ? `<span>Dashed = Today</span><span>Evening <strong>${evPct > 0 ? '+' : ''}${evPct}%</strong></span>`
      : `<span>Peak outdoor activity</span><span>Evening <strong>${fmtInt(evCur)}</strong></span>`;
  updateRightWaveDot();

  // Footer Compact Pills (Delay & Shade)
  const bDl = Number(base.mean_delay_s || 0);
  const cDl = Number(cur.mean_delay_s || 0);
  $('an-dl-val').innerHTML =
    state.scIdx > 0
      ? `${bDl.toFixed(0)}s → <em>${cDl.toFixed(1)}s</em>`
      : `${cDl.toFixed(1)}s`;

  const bSh = Math.round((base.mean_shade || 0) * 100);
  const cSh = Math.round((cur.mean_shade || 0) * 100);
  $('an-sh-val').innerHTML =
    state.scIdx > 0
      ? `${bSh}% → <em>${cSh}%</em>`
      : `${cSh}%`;
}

function updateRightWaveDot() {
  const dot = $('rc-wave-dot');
  const line = $('rc-wave-line');
  if (!dot || !line) return;
  const hr = Math.max(0, Math.min(23.98, state.time / 3600));
  const u = Math.max(0, Math.min(23, hr - 0.5));
  const i0 = Math.floor(u);
  const i1 = Math.min(23, i0 + 1);
  const f = u - i0;
  const v = Number(waveMeta.series[i0] || 0) * (1 - f) + Number(waveMeta.series[i1] || 0) * f;
  const x = 4 + (hr / 24) * 254;
  const y = 6 + 51 - (Math.max(0, Math.min(waveMeta.maxV, v)) / waveMeta.maxV) * 51;
  line.setAttribute('x1', x.toFixed(1));
  line.setAttribute('x2', x.toFixed(1));
  dot.setAttribute('cx', x.toFixed(1));
  dot.setAttribute('cy', y.toFixed(1));
  $('wave-badge').textContent = fmtClock(state.time);
}

// ============================================================================
// MineScope-Styled Wide 48-Bar Bottom Timeline Dock
// ============================================================================
let currentBins48 = [];
let currentBarEls = [];

function renderTimelineBars() {
  const sc = bundle.scenarios[state.scIdx];
  const bins = getTimeline48(sc);
  currentBins48 = bins;
  const mode = state.timelineMode;

  const barsEl = $('tl-bars');
  barsEl.classList.toggle('mode-interactions', mode === 'interactions');

  const extShare = sc.summary?.commute_analysis?.external_commute_share ?? 0.6;
  const totals = bins.map(b => {
    if (mode === 'growth') return Math.max(0, Number(b[3] || 0));
    if (mode === 'interactions') return Math.max(0, Number(b[4] || 0));
    return Math.max(0, Number(b[1] || 0) + Number(b[2] || 0));
  });
  const maxVal = Math.max(1, ...totals);

  barsEl.innerHTML = bins
    .map((b, i) => {
      const hPct = Math.max(6, (totals[i] / maxVal) * 100);
      let topPct = 0;
      if (mode === 'activity') {
        const tot = Math.max(1, Number(b[1] || 0) + Number(b[2] || 0));
        topPct = (Number(b[1] || 0) / tot) * 100;
      } else if (mode === 'growth') {
        topPct = extShare * 100;
      }
      const capHtml = mode === 'interactions' ? '' : `<i style="height:${topPct.toFixed(1)}%"></i>`;
      return `<span class="td-bar" data-bin="${i}" style="height:${hPct.toFixed(1)}%">${capHtml}</span>`;
    })
    .join('');

  currentBarEls = Array.from(barsEl.querySelectorAll('.td-bar'));
  lastTimelineBin = -1;

  const keyEl = $('tl-bar-key');
  if (mode === 'interactions') {
    keyEl.innerHTML = '<span><i style="background:var(--gold)"></i>Social interactions / 30 min</span>';
  } else if (mode === 'growth') {
    keyEl.innerHTML =
      '<span><i style="background:var(--steel)"></i>External commuters</span><span><i style="background:var(--accent)"></i>Live-work &amp; local (cumulative trips)</span>';
  } else {
    keyEl.innerHTML =
      '<span><i style="background:var(--steel)"></i>External commuters</span><span><i style="background:var(--accent)"></i>Live-work &amp; local</span>';
  }

  updateTimelineProgress();
}

let lastTimelineBin = -1;
let lastSunIconKey = '';

function updateTimelineProgress() {
  const clampedT = Math.min(MAX_T, state.time);
  const frac = Math.max(0, Math.min(1, clampedT / 86400));
  const curBin = Math.min(47, Math.floor(frac * 48));
  $('tl-playhead').style.left = `${(frac * 100).toFixed(2)}%`;

  if (curBin !== lastTimelineBin) {
    lastTimelineBin = curBin;
    for (let i = 0; i < currentBarEls.length; i++) {
      currentBarEls[i].classList.toggle('past', i <= curBin);
      currentBarEls[i].classList.toggle('cur', i === curBin);
    }

    const b = currentBins48[curBin];
    if (b) {
      if (state.timelineMode === 'growth') {
        $('tl-live-stat').textContent = `${fmtCompact(b[3])} trips`;
      } else if (state.timelineMode === 'interactions') {
        $('tl-live-stat').textContent = `${fmtInt(b[4])} chats/30m`;
      } else {
        $('tl-live-stat').textContent = `${fmtInt(Number(b[1] || 0) + Number(b[2] || 0))} active`;
      }
    }
  }
}

function updateRampUI() {
  const isDelta = state.heatMode === 'delta' && state.scIdx > 0;
  $('ramp-lo').textContent = isDelta ? 'Relieved' : 'Low';
  $('ramp-hi').textContent = isDelta ? 'Surge' : 'Peak';
  $('ramp-bar').style.background = isDelta
    ? 'linear-gradient(90deg, #e08063 0%, #314554 50%, #4a9fd6 74%, #74c2ee 90%, #e0f5ff 100%)'
    : 'linear-gradient(90deg, #1b3b5c 0%, #4a9fd6 34%, #74c2ee 56%, #e9bb63 80%, #fff4d2 100%)';
}

function syncLayerSwitches() {
  document.querySelectorAll('#layers-body input[data-layer]').forEach(inp => {
    const k = inp.dataset.layer;
    const unavailable = !state.is3D && (k === 'atmosphere' || k === 'shadows');
    inp.disabled = unavailable;
    if (k in state.layers) inp.checked = !unavailable && Boolean(state.layers[k]);
  });
  $('h-flow-chip').setAttribute('aria-pressed', String(state.layers.flowHeat));
  $('h-int-chip').setAttribute('aria-pressed', String(state.layers.interactionHeat));
}

function syncBasemapClimateVisibility() {
  const isSat = state.basemap === 'satellite';
  $('climate-section').hidden = !isSat;
  $('sun-icon').hidden = !isSat;
}

function updateClockAndClimateUI(climateOverride = null) {
  const clampedT = Math.min(MAX_T, state.time);
  $('seek').value = String(Math.round(clampedT));
  $('clock-val').textContent = fmtClock(clampedT);

  const clim = state.topView === 'map'
    ? (climateOverride || scene.getClimateState?.() || null)
    : null;
  const tc = clim && Number.isFinite(clim.tempC) ? clim.tempC : beerShevaTemp(bundle, clampedT, state.season);
  const tv = $('temp-val');
  tv.textContent = `${tc.toFixed(1)}°C`;
  tv.className = `temp-tag ${tc >= 33 ? 'hot' : tc < 22 ? 'cool' : ''}`;

  if (state.basemap === 'satellite') {
    let elev = clim && Number.isFinite(clim.sunElevDeg) ? clim.sunElevDeg : null;
    let isNight = clim ? Boolean(clim.isNight) : false;
    if (elev === null) {
      const hr = clampedT / 3600;
      elev = Math.sin(((hr - 6) / 12) * Math.PI) * 65;
      isNight = hr < 5.75 || hr > 19.75;
    }
    const sunKey = (isNight || elev < -1) ? 'night' : elev < 18 ? 'low' : 'day';
    if (sunKey !== lastSunIconKey) {
      lastSunIconKey = sunKey;
      $('sun-icon').innerHTML = sunIconSvg(elev, isNight);
    }
  }

  $('time-jumps').querySelectorAll('.j-btn').forEach(b => {
    b.classList.toggle('active', Math.abs(clampedT - Number(b.dataset.t)) < 900);
  });

  updateTimelineProgress();
  if (state.topView === 'map') updateRightWaveDot();
}

function syncWorkspaceTime(opts = {}) {
  const clampedT = Math.min(MAX_T, state.time);
  state.analytics.hour = clampedT / 3600;
  if (state.topView === 'analytics') {
    if (typeof analytics.syncTime === 'function') analytics.syncTime(clampedT, opts);
    else analytics.setHour(state.analytics.hour, opts);
  } else if (state.topView === 'decisions') {
    decisions.syncTime?.(clampedT, opts);
  }
}

function syncTimelineDockMode() {
  const onMap = state.topView === 'map';
  const showHeat = onMap && state.mapMode === 'heatmap';
  $('sim-controls').hidden = showHeat;
  $('tl-mode-wrap').hidden = showHeat;
  $('heat-controls').hidden = !showHeat;
  document.querySelectorAll('.map-mode-btn').forEach(b => {
    const pressed = onMap && b.dataset.mode === state.mapMode;
    b.setAttribute('aria-pressed', String(pressed));
    if (!onMap) {
      b.title = b.dataset.mode === 'heatmap'
        ? 'Open Map in Heatmap mode'
        : 'Open Map in Simulation mode';
    } else {
      b.title = b.dataset.mode === 'heatmap'
        ? 'Switch map to Heatmap'
        : 'Switch map to Live Simulation';
    }
  });
}

let demoSnapshot = null;

function hasAgentInScenario(pid) {
  const sc = bundle.scenarios[state.scIdx];
  const roles = sc?.agent_meta?.roles;
  return Array.isArray(roles) && pid >= 0 && pid < roles.length;
}

function syncAgentCardVisibility() {
  const visible = state.topView === 'map' && state.mapMode === 'live' && state.trackedPid !== null;
  agentCard.setVisible(visible);
}

function updateDemoButtonUI() {
  const btn = $('demo-btn');
  if (!btn) return;
  const active = Boolean(state.demoMode);
  btn.setAttribute('aria-pressed', String(active));
  btn.title = active
    ? 'Stop Demo Mode (pause simulation & camera orbit)'
    : 'Start Demo Mode (play simulation & orbit camera)';
  btn.setAttribute('aria-label', active ? 'Stop Demo Mode' : 'Start Demo Mode');
  const iconWrap = btn.querySelector('.demo-btn-icon');
  if (iconWrap) iconWrap.innerHTML = active ? DEMO_PAUSE_SVG : DEMO_PLAY_SVG;
}

function restoreDemoSnapshot({ clearTracked = true } = {}) {
  const snap = demoSnapshot;
  demoSnapshot = null;
  if (!snap) return;
  if (!snap.speedDirty && Number.isFinite(snap.speed)) {
    setSpeed(snap.speed, { fromDemo: true });
  }
  if (!snap.opacityDirty && Number.isFinite(snap.environmentOpacity)) {
    setEnvironmentOpacity(snap.environmentOpacity, { fromDemo: true });
  }
  if (clearTracked && snap.trackedByDemo && state.trackedPid === DEMO_AGENT_PID) {
    clearTrackedAgent();
  }
}

function stopDemoOrbitOnly() {
  if (!state.demoMode) return;
  state.demoMode = false;
  demoSnapshot = null;
  scene.setDemoOrbit?.(false);
  updateDemoButtonUI();
}

function setDemoMode(active) {
  const next = Boolean(active);
  if (next) {
    if (state.demoMode) return;
    if (state.topView !== 'map') setTopView('map');
    if (!state.is3D) setView3D(true);
    demoSnapshot = {
      speed: state.speed,
      environmentOpacity: state.environmentOpacity,
      speedDirty: false,
      opacityDirty: false,
      trackedByDemo: false,
    };
    state.demoMode = true;
    updateDemoButtonUI();
    setSpeed(DEMO_SPEED, { fromDemo: true });
    setEnvironmentOpacity(DEMO_OPACITY, { fromDemo: true });
    scene.setDemoOrbit?.(true);
    if (!state.playing) setPlaying(true);
    if (state.mapMode === 'live' && state.trackedPid === null && hasAgentInScenario(DEMO_AGENT_PID)) {
      demoSnapshot.trackedByDemo = true;
      trackAgent(DEMO_AGENT_PID, false, null, { fromDemo: true });
    }
  } else {
    const wasDemo = state.demoMode;
    state.demoMode = false;
    scene.setDemoOrbit?.(false);
    updateDemoButtonUI();
    if (wasDemo && state.playing) setPlaying(false);
    if (wasDemo) restoreDemoSnapshot({ clearTracked: true });
  }
}

// ============================================================================
// Core State Mutators
// ============================================================================
function selectScenario(idx) {
  const clamped = Math.max(0, Math.min(bundle.scenarios.length - 1, Number(idx)));
  if (!Number.isInteger(clamped) || clamped === state.scIdx) return;
  const retrackDemoAgent = Boolean(state.demoMode && demoSnapshot?.trackedByDemo && state.trackedPid === DEMO_AGENT_PID);
  if (state.trackedPid !== null) clearTrackedAgent({ preserveDemoTrack: retrackDemoAgent });
  decisions.reset();
  state.scIdx = clamped;
  scene.setScenario(clamped);
  renderScenarioButtons();
  renderRightAnalysis();
  renderTimelineBars();
  updateRampUI();
  renderAgentLegend();
  if (retrackDemoAgent && state.mapMode === 'live' && hasAgentInScenario(DEMO_AGENT_PID)) {
    if (demoSnapshot) demoSnapshot.trackedByDemo = true;
    trackAgent(DEMO_AGENT_PID, false, null, { fromDemo: true });
  }
  if (state.topView === 'analytics') {
    analytics.renderAll();
    analytics.syncTime?.(Math.min(MAX_T, state.time));
  }
  if (state.topView === 'decisions') {
    decisions.render();
    decisions.syncTime?.(Math.min(MAX_T, state.time));
  }
  overlay.draw(lastFramePayload, performance.now());
}

function setTopView(view) {
  const v = ['map', 'analytics', 'decisions'].includes(view) ? view : 'map';
  if (v !== 'map') {
    stopDemoOrbitOnly();
  }
  if (v !== state.topView) {
    const clampedT = Math.min(state.time, MAX_T);
    state.analytics.hour = clampedT / 3600;
    if (v === 'map') scene.setTime(clampedT);
  }
  state.topView = v;
  document.body.dataset.workspace = v;
  $('decisions-view').hidden = v !== 'decisions';
  document.querySelectorAll('.top-view-btn').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.view === v)));
  $('analytics-view').hidden = v !== 'analytics';
  document.querySelectorAll('.map-hud').forEach(el => { el.hidden = v !== 'map'; });
  syncTimelineDockMode();
  syncAgentCardVisibility();
  $('hover-tip').style.display = 'none';

  if (v !== 'map') {
    overlay.clear();
    scene.setPlaying?.(false);
    updateClockAndClimateUI();
    if (v === 'analytics') {
      analytics.renderAll();
      analytics.syncTime?.(Math.min(MAX_T, state.time));
    } else {
      decisions.render();
      decisions.syncTime?.(Math.min(MAX_T, state.time));
    }
  } else {
    scene.setPlaying?.(state.playing);
    if (state.trackedPid !== null && state.mapMode === 'live') agentCard.syncActiveStep(false, true);
    updateClockAndClimateUI();
    scene.resize();
    overlay.resize();
    overlay.draw(lastFramePayload, performance.now());
  }
}

function setMapMode(mode) {
  const m = mode === 'simulation' ? 'live' : mode === 'heatmap' ? 'heatmap' : 'live';
  if (m !== state.mapMode) {
    for (const menu of document.querySelectorAll('#bottom-pill details[open]')) {
      if (menu.matches('.heat-options') && wideDock.matches) continue;
      menu.open = false;
    }
  }
  state.mapMode = m;
  document.body.dataset.mapMode = m;
  renderAgentLegend();
  syncTimelineDockMode();

  if (m === 'heatmap') {
    state.layers.flowHeat = true;
    state.layers.interactionHeat = true;
    state.layers.agents = false;
    state.layers.encounters = false;
    state.layers.pois = false;
    state.layers.streetNetwork = false;
  } else {
    state.layers.flowHeat = false;
    state.layers.interactionHeat = false;
    state.layers.agents = true;
    state.layers.encounters = true;
    state.layers.streetNetwork = true;
  }

  scene.setMapMode(m);
  scene.setLayers(state.layers);
  syncLayerSwitches();
  updateRampUI();
  syncAgentCardVisibility();
  if (m === 'live') {
    if (state.demoMode && state.trackedPid === null && hasAgentInScenario(DEMO_AGENT_PID)) {
      if (demoSnapshot) demoSnapshot.trackedByDemo = true;
      trackAgent(DEMO_AGENT_PID, false, null, { fromDemo: true });
    } else if (state.trackedPid !== null && state.topView === 'map') {
      agentCard.applyCardPos(state.cardPos.x, state.cardPos.y);
      agentCard.syncActiveStep(false, true);
    }
  }
  overlay.draw(lastFramePayload, performance.now());
}

function setTimelineMode(mode) {
  if (!['activity', 'growth', 'interactions'].includes(mode)) return;
  state.timelineMode = mode;
  $('tl-mode-seg').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.tlmode === mode)));
  renderTimelineBars();
}

function setTime(tSec, opts = {}) {
  const numeric = Number(tSec);
  if (!Number.isFinite(numeric)) return;
  state.time = Math.max(0, Math.min(MAX_T, numeric));
  state.analytics.hour = state.time / 3600;
  if (state.topView === 'map') {
    scene.setTime(state.time);
  }
  updateClockAndClimateUI();
  syncWorkspaceTime(opts);
  if (state.topView === 'map') {
    if (state.trackedPid !== null) {
      agentCard.syncActiveStep(false, opts.smooth ? false : true);
    }
    overlay.draw(lastFramePayload, performance.now());
  }
}

function setSeason(season) {
  if (!['summer', 'spring', 'winter'].includes(season)) return;
  state.season = season;
  $('season-seg').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.season === season)));
  scene.setSeason(season);
  updateClockAndClimateUI();
  if (state.topView === 'analytics') analytics.renderTimeline();
}

const INITIAL_PLAYING = state.playing;
const AUTO_DIM_TARGET_OPACITY = 0.25;
const AUTO_DIM_DURATION_MS = 680;
let autoDimEligible = !INITIAL_PLAYING;
let opacityAnimRaf = 0;

function cancelEnvironmentOpacityAnimation() {
  if (opacityAnimRaf) {
    cancelAnimationFrame(opacityAnimRaf);
    opacityAnimRaf = 0;
  }
}

function applyEnvironmentOpacity(value) {
  if (!Number.isFinite(value)) return;
  state.environmentOpacity = Math.min(1, Math.max(0, value));
  const percent = Math.round(state.environmentOpacity * 100);
  const input = $('environment-opacity');
  input.value = String(percent);
  input.setAttribute('aria-valuetext', `${percent}%`);
  $('opacity-value').value = `${percent}%`;
  scene.setEnvironmentOpacity(state.environmentOpacity);
  if (state.topView === 'map') overlay.draw(lastFramePayload, performance.now());
}

function animateEnvironmentOpacity(from, to, durationMs = AUTO_DIM_DURATION_MS) {
  cancelEnvironmentOpacityAnimation();
  const startValue = Math.min(1, Math.max(0, from));
  const targetValue = Math.min(1, Math.max(0, to));
  if (Math.abs(targetValue - startValue) < 1e-4) {
    applyEnvironmentOpacity(targetValue);
    return;
  }
  let startTime = null;
  const step = now => {
    if (startTime === null) startTime = now;
    const elapsed = Math.max(0, now - startTime);
    const t = Math.min(1, elapsed / durationMs);
    const eased = 1 - Math.pow(1 - t, 3);
    const nextValue = startValue + (targetValue - startValue) * eased;
    applyEnvironmentOpacity(t >= 1 ? targetValue : nextValue);
    if (t < 1) {
      opacityAnimRaf = requestAnimationFrame(step);
    } else {
      opacityAnimRaf = 0;
    }
  };
  opacityAnimRaf = requestAnimationFrame(step);
}

function maybeAutoDimEnvironmentOnFirstPlay() {
  if (!autoDimEligible || state.demoMode) return;
  if (state.topView !== 'map' || state.mapMode !== 'live') return;
  if (state.basemap !== 'satellite' || state.environmentOpacity < 0.999) return;
  autoDimEligible = false;
  animateEnvironmentOpacity(state.environmentOpacity, AUTO_DIM_TARGET_OPACITY, AUTO_DIM_DURATION_MS);
}

function setBasemap(base) {
  cancelEnvironmentOpacityAnimation();
  const key = base === 'dark' ? 'dark' : 'satellite';
  state.basemap = key;
  document.body.dataset.basemap = key;
  $('basemap-list').querySelectorAll('.bm-btn').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.base === key)));

  const enableAtmo = key === 'satellite';
  state.layers.atmosphere = enableAtmo;
  state.layers.shadows = enableAtmo;

  scene.setBasemap(key);
  renderAgentLegend();
  scene.setLayers({ atmosphere: enableAtmo, shadows: enableAtmo });
  syncBasemapClimateVisibility();
  syncLayerSwitches();
  updateClockAndClimateUI();
}

function setEnvironmentOpacity(value, opts = {}) {
  if (!Number.isFinite(value)) return;
  cancelEnvironmentOpacityAnimation();
  if (!opts.fromDemo) {
    autoDimEligible = false;
    if (demoSnapshot) demoSnapshot.opacityDirty = true;
  }
  applyEnvironmentOpacity(value);
}

function setLayer(key, val) {
  if (!(key in state.layers)) return;
  state.layers[key] = Boolean(val);
  scene.setLayers({ [key]: state.layers[key] });
  if (key === 'buildings') renderAgentLegend();
  syncLayerSwitches();
  overlay.draw(lastFramePayload, performance.now());
}

function setScenarioOpen(open) {
  const isOpen = Boolean(open);
  state.panels.scenario = isOpen;
  const panel = $('scenario-panel');
  const btn = $('scenario-toggle');
  if (panel) panel.dataset.collapsed = String(!isOpen);
  if (btn) btn.setAttribute('aria-expanded', String(isOpen));
  scene.markDirty();
  if (lastFramePayload && state.topView === 'map') overlay.draw(lastFramePayload, performance.now());
}

function setLayersOpen(open) {
  const isOpen = Boolean(open);
  state.panels.layers = isOpen;
  const content = $('layers-content');
  if (content) content.hidden = !isOpen;
  $('layers-toggle')?.setAttribute('aria-expanded', String(isOpen));
  scene.markDirty();
  if (lastFramePayload && state.topView === 'map') overlay.draw(lastFramePayload, performance.now());
}

function setMovementOpen(open) {
  const isOpen = Boolean(open);
  state.panels.movement = isOpen;
  const movement = $('right-card');
  const movementButton = $('rc-head')?.querySelector('button');
  if (movement) movement.classList.toggle('collapsed', !isOpen);
  if (movementButton) {
    movementButton.setAttribute('aria-expanded', String(isOpen));
    movementButton.setAttribute('aria-label', (isOpen ? 'Collapse' : 'Expand') + ' district movement');
  }
  scene.markDirty();
  if (lastFramePayload && state.topView === 'map') overlay.draw(lastFramePayload, performance.now());
}

function setLegendOpen(open) {
  const isOpen = Boolean(open);
  state.panels.legend = isOpen;
  const legend = $('agent-legend');
  const body = $('legend-body');
  const btn = $('legend-toggle');
  if (legend) legend.dataset.collapsed = String(!isOpen);
  if (body) body.hidden = !isOpen;
  if (btn) btn.setAttribute('aria-expanded', String(isOpen));
  scene.markDirty();
  if (lastFramePayload && state.topView === 'map') overlay.draw(lastFramePayload, performance.now());
}

function setHeatOptions(win, hmode) {
  if (win) state.heatWindow = win;
  if (hmode) state.heatMode = hmode;
  if (state.heatMode === 'delta' && state.scIdx === 0 && bundle.scenarios[2]) {
    selectScenario(2);
  }
  $('heat-win-seg').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.win === state.heatWindow)));
  $('heat-mode-seg').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.hmode === state.heatMode)));
  scene.setHeatOptions(state.heatWindow, state.heatMode);
  updateRampUI();
}

function flyPreset(presetId) {
  stopDemoOrbitOnly();
  state.activePreset = presetId;
  $('camera-list').querySelectorAll('.cam-item').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.preset === presetId)));
  scene.flyPreset(presetId);
}

function setView3D(enabled) {
  const next = Boolean(enabled);
  if (!next) stopDemoOrbitOnly();
  state.is3D = next;
  $('z-3d').setAttribute('aria-pressed', String(!state.is3D));
  $('z-3d').title = state.is3D ? 'Switch to a flat, overhead map' : 'Return to the 3D perspective';
  syncLayerSwitches();
  scene.setView3D(state.is3D);
}

function setPlaying(v) {
  const nextPlaying = Boolean(v);
  const startingPlay = nextPlaying && !state.playing;
  state.playing = nextPlaying;
  if (!nextPlaying && state.demoMode) stopDemoOrbitOnly();
  $('play-btn').innerHTML = state.playing ? PAUSE_SVG : PLAY_SVG;
  $('play-btn').setAttribute('aria-pressed', String(state.playing));
  scene.setPlaying?.(state.topView === 'map' && state.playing);
  lastTick = performance.now();
  if (startingPlay) maybeAutoDimEnvironmentOnFirstPlay();
}

function setSpeed(spd, opts = {}) {
  const s = Number(spd);
  if (!Number.isFinite(s) || s <= 0) return;
  if (!opts.fromDemo && demoSnapshot) demoSnapshot.speedDirty = true;
  state.speed = s;
  $('speed-value').textContent = s + '×';
  $('speed-seg').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(Number(b.dataset.speed) === s)));
  scene.setPlaybackSpeed?.(s);
}

function trackAgent(pid, jumpToStep = false, fallbackStep = null, opts = {}) {
  const wasUntracked = state.trackedPid === null;
  state.trackedPid = Number(pid);
  state.trackedFallbackStep = fallbackStep;
  if (!opts.fromDemo && demoSnapshot && state.trackedPid !== DEMO_AGENT_PID) {
    demoSnapshot.trackedByDemo = false;
  }
  scene.setTrackedAgent(state.trackedPid);
  syncAgentCardVisibility();
  agentCard.renderContent();

  const sc = bundle.scenarios[state.scIdx];
  const conv = agentCard.getAgentConv(sc, state.trackedPid);
  if (wasUntracked) {
    agentCard.chooseOpenCardSpot();
  }
  if (jumpToStep && conv.length) {
    let idx = conv.findIndex(s => s[0] >= state.time);
    if (idx < 0) idx = Math.min(conv.length - 1, Math.floor(conv.length / 2));
    agentCard.jumpToStep(idx);
  } else {
    agentCard.syncActiveStep(true, true);
  }
  overlay.draw(lastFramePayload, performance.now());
}

function clearTrackedAgent(opts = {}) {
  if (!opts.preserveDemoTrack && demoSnapshot) demoSnapshot.trackedByDemo = false;
  state.trackedPid = null;
  state.trackedFallbackStep = null;
  syncAgentCardVisibility();
  scene.setTrackedAgent(null);
  overlay.draw(lastFramePayload, performance.now());
}

// ============================================================================
// Wire DOM Events & Direct 3D Agent Click-to-Track
// ============================================================================
function bindEvents() {
  document.querySelectorAll('.top-view-btn').forEach(b => { b.onclick = () => setTopView(b.dataset.view); });
  document.querySelectorAll('.map-mode-btn').forEach(b => {
    b.onclick = () => {
      const mode = b.dataset.mode;
      if (state.topView !== 'map') {
        setMapMode(mode);
        setTopView('map');
      } else {
        setMapMode(mode);
      }
    };
  });
  $('tl-mode-seg').querySelectorAll('button').forEach(b => { b.onclick = () => setTimelineMode(b.dataset.tlmode); });

  $('demo-btn')?.addEventListener('click', () => setDemoMode(!state.demoMode));
  scene.onDemoOrbitCancel?.(() => {
    if (!state.demoMode) return;
    state.demoMode = false;
    demoSnapshot = null;
    updateDemoButtonUI();
  });

  $('ac-history').onclick = () => {
    if (state.trackedPid === null) return;
    setTopView('decisions');
    decisions.openAgent(state.trackedPid, state.activeStepIdx);
  };
  $('fs-btn').onclick = () => {
    if (!document.fullscreenElement) document.documentElement.requestFullscreen?.().catch(() => {});
    else document.exitFullscreen?.().catch(() => {});
  };

  // Zoom / 3D / Fit
  $('north-reset').onclick = () => flyPreset('district');
  $('z-in').onclick = () => scene.zoomBy(1.28);
  $('z-out').onclick = () => scene.zoomBy(0.78);
  $('z-3d').onclick = () => setView3D(!state.is3D);

  const opacityInput = $('environment-opacity');
  opacityInput.addEventListener('pointerdown', () => {
    cancelEnvironmentOpacityAnimation();
    autoDimEligible = false;
  });
  opacityInput.oninput = e => setEnvironmentOpacity(Number(e.target.value) / 100);

  // Collapsible sidebar drawers (Scenario, Layers, District movement, Legend)
  $('scenario-toggle')?.addEventListener('click', () => setScenarioOpen(!state.panels.scenario));
  $('layers-toggle').onclick = () => setLayersOpen(!state.panels.layers);
  $('legend-toggle')?.addEventListener('click', () => setLegendOpen($('legend-body').hidden));
  $('basemap-list').querySelectorAll('.bm-btn').forEach(b => { b.onclick = () => setBasemap(b.dataset.base); });
  $('season-seg').querySelectorAll('button').forEach(b => { b.onclick = () => setSeason(b.dataset.season); });
  document.querySelectorAll('#layers-body input[data-layer]').forEach(inp => {
    inp.onchange = () => {
      if (inp.dataset.layer === 'streetNetwork') {
        setLayer('streetNetwork', inp.checked);
        setLayer('interventions', inp.checked);
      } else {
        setLayer(inp.dataset.layer, inp.checked);
      }
    };
  });
  $('color-seg')?.querySelectorAll('button').forEach(b => {
    b.onclick = () => {
      state.colorMode = b.dataset.color;
      scene.setColorMode(state.colorMode);
      renderAgentLegend();
      if (state.trackedPid !== null) agentCard.renderContent();
      if (state.topView === 'map') overlay.draw(lastFramePayload, performance.now());
    };
  });

  // Right card collapse + Full Analytics
  const narrowMap = window.matchMedia('(max-width: 760px)');
  const dockAgentLegend = isMobile => {
    const legend = $('agent-legend');
    const target = isMobile ? $('layers-body') : $('right-rail');
    if (!legend || !target || legend.parentElement === target) return;
    target.append(legend);
    if (isMobile) {
      $('legend-body').hidden = false;
      $('legend-toggle')?.setAttribute('aria-expanded', 'true');
      legend.dataset.collapsed = 'false';
    } else {
      setLegendOpen(state.panels.legend);
    }
    scene.markDirty();
    if (lastFramePayload && state.topView === 'map') overlay.draw(lastFramePayload, performance.now());
  };
  dockAgentLegend(narrowMap.matches);
  narrowMap.addEventListener('change', event => {
    if (event.matches) {
      setMovementOpen(false);
      setLayersOpen(false);
    }
    dockAgentLegend(event.matches);
  });
  $('rc-head').onclick = () => setMovementOpen(!state.panels.movement);
  document.addEventListener('pointerdown', e => {
    document.querySelectorAll('details.atlas-menu[open]').forEach(menu => {
      if (menu.classList.contains('heat-options') && wideDock.matches) return;
      if (!menu.contains(e.target)) menu.open = false;
    });
  });
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    document.querySelectorAll('details.atlas-menu[open]').forEach(menu => {
      if (menu.classList.contains('heat-options') && wideDock.matches) return;
      menu.open = false;
      menu.querySelector('summary').focus();
    });
  });
  $('open-analytics-btn').onclick = () => setTopView('analytics');

  const heatOptions = document.querySelector('.heat-options');
  const arrangeHeatOptions = () => { heatOptions.open = wideDock.matches; };
  wideDock.addEventListener('change', arrangeHeatOptions);
  arrangeHeatOptions();

  // Timeline dock controls
  $('seek').max = String(MAX_T);
  $('play-btn').onclick = () => setPlaying(!state.playing);
  $('reset-btn').onclick = () => {
    setTime(0);
    setPlaying(true);
  };
  $('speed-seg').querySelectorAll('button').forEach(b => {
    b.onclick = () => {
      setSpeed(b.dataset.speed);
      const menu = b.closest('details');
      menu.open = false;
      menu.querySelector('summary').focus();
    };
  });
  $('seek').oninput = e => setTime(Number(e.target.value), { scrubbing: true });
  $('time-jumps').querySelectorAll('.j-btn').forEach(b => { b.onclick = () => setTime(Number(b.dataset.t)); });

  // Histogram hover time + metric tooltip
  const trackEl = $('tl-track');
  const hTip = $('tl-hover-tip');
  trackEl.addEventListener('pointermove', e => {
    const rect = trackEl.getBoundingClientRect();
    const frac = Math.max(0, Math.min(0.999, (e.clientX - rect.left) / Math.max(1, rect.width)));
    const idx = Math.min(47, Math.floor(frac * 48));
    const b = currentBins48[idx];
    if (!b) return;
    const tClk = fmtClock(b[0]);
    let valStr = '';
    if (state.timelineMode === 'growth') valStr = `${fmtCompact(b[3])} trips`;
    else if (state.timelineMode === 'interactions') valStr = `${fmtInt(b[4])} chats`;
    else valStr = `${fmtInt(Number(b[1] || 0) + Number(b[2] || 0))} active`;
    hTip.innerHTML = `${tClk}<small>${valStr}</small>`;
    hTip.style.left = `${Math.max(42, Math.min(rect.width - 42, e.clientX - rect.left)).toFixed(0)}px`;
    hTip.hidden = false;
  });
  trackEl.addEventListener('pointerleave', () => { hTip.hidden = true; });

  // Heatmap controls
  $('heat-win-seg').querySelectorAll('button').forEach(b => { b.onclick = () => setHeatOptions(b.dataset.win, null); });
  $('heat-mode-seg').querySelectorAll('button').forEach(b => { b.onclick = () => setHeatOptions(null, b.dataset.hmode); });
  $('h-flow-chip').onclick = () => setLayer('flowHeat', !state.layers.flowHeat);
  $('h-int-chip').onclick = () => setLayer('interactionHeat', !state.layers.interactionHeat);

  // Keyboard shortcuts
  window.addEventListener('keydown', e => {
    if (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT' || e.target.tagName === 'TEXTAREA') return;
    if (e.code === 'Space' && (state.topView !== 'map' || state.mapMode === 'live') && !e.target.closest('button,summary')) {
      e.preventDefault();
      setPlaying(!state.playing);
    } else if (e.key === '1') selectScenario(0);
    else if (e.key === '2' && bundle.scenarios[1]) selectScenario(1);
    else if (e.key === '3' && bundle.scenarios[2]) selectScenario(2);
    else if (e.key === '0' && state.topView === 'map') flyPreset('district');
    else if (e.key === 'Escape' && state.trackedPid !== null) clearTrackedAgent();
  });

  // Direct click-to-track 3D agent
  let downX = 0;
  let downY = 0;
  let isDown = false;
  viewportEl.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    isDown = true;
    downX = e.clientX;
    downY = e.clientY;
  });
  viewportEl.addEventListener('pointerup', e => {
    if (!isDown) return;
    isDown = false;
    if (state.topView !== 'map' || !state.layers.agents || state.mapMode !== 'live') return;
    if (Math.hypot(e.clientX - downX, e.clientY - downY) >= 6) return;
    const picked = scene.pickAgentAt(e.clientX, e.clientY);
    if (picked) trackAgent(picked.pid, false);
  });

  // Throttled hover tooltip for 3D Agents & Optional Non-Circular POIs
  let lastHoverCheck = 0;
  const tip = $('hover-tip');
  viewportEl.addEventListener('pointermove', e => {
    if (isDown || state.topView !== 'map') {
      tip.style.display = 'none';
      return;
    }
    const now = performance.now();
    if (now - lastHoverCheck < 45) return;
    lastHoverCheck = now;

    if (state.layers.agents && state.mapMode === 'live') {
      const picked = scene.pickAgentAt(e.clientX, e.clientY);
      if (picked) {
        viewportEl.style.cursor = 'pointer';
        const arch = ARCHETYPES[picked.role] || ARCHETYPES[0];
        const orig = ORIGINS[picked.origin] || ORIGINS[1];
        tip.innerHTML = `<strong>Agent #${picked.pid} · ${esc(arch.label)}</strong><span>${esc(orig.label)} · Click to inspect</span>`;
        tip.style.display = 'block';
        tip.style.left = `${Math.min(window.innerWidth - 230, e.clientX + 14)}px`;
        tip.style.top = `${Math.max(12, e.clientY - 44)}px`;
        return;
      }
      viewportEl.style.cursor = '';
    }

    const poi = overlay.hitTestPoi(e.clientX, e.clientY);
    if (poi) {
      tip.innerHTML = `<strong>${esc(poi.label)}</strong><span>${fmtInt(poi.dwell)} dwell min · ${fmtInt(poi.meetings)} chats</span>`;
      tip.style.display = 'block';
      tip.style.left = `${Math.min(window.innerWidth - 230, e.clientX + 14)}px`;
      tip.style.top = `${Math.max(12, e.clientY - 44)}px`;
      return;
    }
    tip.style.display = 'none';
  });

  viewportEl.addEventListener('pointerleave', () => {
    viewportEl.style.cursor = '';
    tip.style.display = 'none';
  });

  window.addEventListener('resize', () => {
    scene.resize();
    overlay.resize();
    if (state.trackedPid !== null) agentCard.applyCardPos(state.cardPos.x, state.cardPos.y);
    overlay.draw(lastFramePayload, performance.now());
  });
}

// ============================================================================
// 60fps Frame Sync (Overlay + Climate Readout + High-Speed Playback Driver)
// ============================================================================
let lastFramePayload = null;
let lastTick = performance.now();
let lastClockUI = 0;

scene.onFrame(payload => {
  lastFramePayload = payload;
  if (state.topView === 'map') {
    overlay.draw(payload, performance.now());
    const now = performance.now();
    if (now - lastClockUI > 100) {
      updateClockAndClimateUI(payload.climate);
      lastClockUI = now;
    }
  }
});

function clockLoop(now) {
  const dt = Math.min(0.05, Math.max(0, (now - lastTick) / 1000));
  lastTick = now;
  const canAdvance = state.playing && (state.topView !== 'map' || state.mapMode === 'live');
  if (canAdvance) {
    state.time = ((state.time + dt * state.speed) % 86400 + 86400) % 86400;
    const clampedT = Math.min(MAX_T, state.time);
    state.analytics.hour = clampedT / 3600;
    if (state.topView === 'map') {
      scene.setTime(clampedT);
    } else {
      updateClockAndClimateUI();
      syncWorkspaceTime({ playing: true });
    }
  }
  requestAnimationFrame(clockLoop);
}

// ============================================================================
// Automation & Verification API (window.__IC_APP__)
// ============================================================================
function getVisibleAgents(limit = 60) {
  const sc = bundle.scenarios[state.scIdx];
  const frames = sc.frames_flat || [];
  if (!frames.length) return [];
  const fi = Math.max(0, Math.min(frames.length - 1, Math.floor(Math.min(MAX_T, state.time) / FRAME_DT)));
  const fr = frames[fi] || [];
  const roles = sc.agent_meta?.roles || [];
  const origins = sc.agent_meta?.origins || [];
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const out = [];
  for (let i = 0; i < fr.length && out.length < limit; i += 4) {
    const pid = fr[i];
    const x = fr[i + 1] / COORD_SCALE;
    const y = fr[i + 2] / COORD_SCALE;
    const pt = scene.projectXY(x, y, 2.5);
    if (pt && pt.visible && pt.x > 236 && pt.x < vw - 298 && pt.y > 85 && pt.y < vh - 135) {
      out.push({
        pid,
        x,
        y,
        sx: Math.round(pt.x),
        sy: Math.round(pt.y),
        role: roles[pid] ?? 0,
        origin: origins[pid] ?? 1,
      });
    }
  }
  return out;
}

const APP_API = {
  selectScenario,
  setTopView,
  setMapMode,
  setMode: setMapMode,
  setTimelineMode,
  setTime,
  setSeason,
  setBasemap,
  setEnvironmentOpacity,
  setLayer,
  setScenarioOpen,
  setLayersOpen,
  setMovementOpen,
  setLegendOpen,
  setDemoMode,
  setHeatOptions,
  setSpeed,
  setAnalyticsMetric: key => analytics.setMetric(key),
  setAnalyticsHour: (hr, opts) => setTime(hr * 3600, opts),
  setAnalyticsFilters: ({ scIdx, matScIdx } = {}) => { if ((scIdx ?? matScIdx) !== undefined) selectScenario(scIdx ?? matScIdx); },
  flyPreset,
  flyPresetById: flyPreset,
  setView3D,
  zoomBy: f => scene.zoomBy(f),
  resetNorth: () => flyPreset('district'),
  flyToXY: (x, y, dist) => scene.flyToXY(x, y, dist),
  trackAgent,
  clearTrackedAgent,
  moveTrackedCard: (x, y) => {
    agentCard.applyCardPos(x, y);
    overlay.draw(lastFramePayload, performance.now());
  },
  setPlaying,
  getVisibleAgents,
  getState: () => {
    const cur = bundle.scenarios[state.scIdx].summary;
    const climate = scene.getClimateState?.() || {};
    const rStats = scene.getRenderStats?.() || {};
    return {
      topView: state.topView,
      mapMode: state.mapMode,
      mode: state.mapMode,
      timelineMode: state.timelineMode,
      scIdx: state.scIdx,
      playing: state.playing,
      demoMode: state.demoMode,
      demoOrbitActive: Boolean(scene.isDemoOrbitActive?.()),
      time: state.time,
      speed: state.speed,
      season: state.season,
      basemap: state.basemap,
      environmentOpacity: state.environmentOpacity,
      colorMode: state.colorMode,
      is3D: state.is3D,
      activePreset: state.activePreset,
      layers: { ...state.layers },
      panels: { ...state.panels },
      heatWindow: state.heatWindow,
      heatMode: state.heatMode,
      trackedPid: state.trackedPid,
      activeStepIdx: state.activeStepIdx,
      cardPos: { ...state.cardPos },
      trackedScreenPt: rStats.trackedScreenPt || overlay.getLastWirePt(),
      trackedInSafeZone: rStats.trackedInSafeZone ?? true,
      autoFollowCount: rStats.autoFollowCount ?? 0,
      drawnPoiCount: overlay.getDrawnPoiCount(),
      climate,
      renderStats: rStats,
      analyticsMetric: state.analytics.metric,
      analyticsHour: state.analytics.hour,
      population: cur.population,
      populationVisualized: cur.population_visualized || cur.population,
      visualScaleFactor: cur.visual_scale_factor || 1,
    };
  },
};

window.__IC_APP__ = APP_API;
window.__BGU_VIEWER__ = APP_API;

// ============================================================================
// Initial Render & Launch
// ============================================================================
document.body.dataset.basemap = state.basemap;
bindEvents();
setScenarioOpen(false);
setLayersOpen(false);
setMovementOpen(false);
if (!window.matchMedia('(max-width: 760px)').matches) setLegendOpen(false);
renderAgentLegend();
renderCameraPresets();
renderScenarioButtons();
renderRightAnalysis();
renderTimelineBars();
syncBasemapClimateVisibility();
syncLayerSwitches();
syncTimelineDockMode();
updateDemoButtonUI();
updateRampUI();

scene.setScenario(state.scIdx);
scene.setSeason(state.season);
scene.setBasemap(state.basemap);
scene.setMapMode(state.mapMode);
scene.setLayers(state.layers);
scene.setColorMode(state.colorMode);
scene.setPlaybackSpeed?.(state.speed);
scene.setTime(state.time);
applyEnvironmentOpacity(state.environmentOpacity);
setPlaying(state.playing);
setSpeed(state.speed);
updateClockAndClimateUI();
overlay.draw(lastFramePayload, performance.now());

$('loader').classList.add('hidden');
$('loader').setAttribute('aria-hidden', 'true');
requestAnimationFrame(clockLoop);
