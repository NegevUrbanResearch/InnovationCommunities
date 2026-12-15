import {
  SC_COLORS,
  SC_SHORT_TITLES,
  resolveArchetypes,
  beerShevaTemp,
  fmtClock,
  fmtInt,
  esc,
} from './agentCard.js';

function fmtAxisInt(v) {
  const n = Number(v || 0);
  if (n >= 10000) return `${Math.round(n / 1000)}k`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return fmtInt(n);
}

export const ANALYTICS_METRICS = [
  { key: 'in_district', label: 'People in District', fmt: v => fmtInt(v), axisFmt: fmtAxisInt, higherGood: true },
  { key: 'active_outdoor', label: 'Walking Outdoors', fmt: v => fmtInt(v), axisFmt: fmtAxisInt, higherGood: true },
  { key: 'bgu_soroka_crossings', label: 'BGU ↔ Soroka', fmt: v => `${fmtInt(v)}/h`, axisFmt: fmtAxisInt, higherGood: true },
  { key: 'bgu_gavyam_crossings', label: 'BGU ↔ Gav-Yam', fmt: v => `${fmtInt(v)}/h`, axisFmt: fmtAxisInt, higherGood: true },
  { key: 'rail_bridge_crossings', label: 'Rail bridge crossings', fmt: v => `${fmtInt(v)}/h`, axisFmt: fmtAxisInt, higherGood: true },
  { key: 'cross_encounters', label: 'Cross-community encounters', fmt: v => `${fmtInt(v)}/h`, axisFmt: fmtAxisInt, higherGood: true },
  { key: 'poi_visits', label: 'Local Venues', fmt: v => `${fmtInt(v)}/h`, axisFmt: fmtAxisInt, higherGood: true },
  { key: 'external_arrivals', label: 'Arrivals', fmt: v => `${fmtInt(v)}/h`, axisFmt: fmtAxisInt },
  { key: 'external_departures', label: 'Departures', fmt: v => `${fmtInt(v)}/h`, axisFmt: fmtAxisInt },
  { key: 'mean_delay_s', label: 'Gate Delay', fmt: v => `${Number(v).toFixed(1)}s`, axisFmt: v => `${Math.round(v)}s`, higherGood: false },
  { key: 'mean_shade', label: 'Route shade', fmt: v => `${Math.round(Number(v) * 100)}%`, axisFmt: v => `${Math.round(v * 100)}%`, higherGood: true, fixedMax: 1 },
];

const TL_BOX = { W: 900, H: 248, L: 50, R: 16, T: 26, B: 28 };

// Derive full-population hourly occupancy (in_district / indoor_occupancy) with fallback
export function getHourlySeries(sc, key) {
  const s = sc?.summary || {};
  const hourly = s.hourly || {};
  if (Array.isArray(hourly[key]) && hourly[key].length >= 24) {
    return hourly[key].slice(0, 24).map(Number);
  }
  // Raw simulate.py summaries carry hourly as a list of records with in_district per hour.
  if (Array.isArray(hourly) && hourly.length >= 24 && hourly.every(r => r && r.in_district != null)) {
    const inDist = hourly.slice(0, 24).map(r => Number(r.in_district));
    if (key === 'in_district') return inDist;
    if (key === 'indoor_occupancy') {
      return hourly.slice(0, 24).map((r, h) => Math.max(0, inDist[h] - Number(r.in_district_outdoor || 0)));
    }
    if (key === 'in_district_outdoor') return hourly.slice(0, 24).map(r => Number(r.in_district_outdoor || 0));
  }
  if (key === 'in_district' || key === 'indoor_occupancy') {
    // Fallback for old summaries without a simulated in_district series. Approximation only:
    // it counts every adjacent_neighborhood_b resident as present in the district at night.
    const pop = Number(s.population || 38000);
    const counts = s.commute_analysis?.counts_by_origin || {};
    const baseLocal = Number(counts.district_live_work || 0) + Number(counts.adjacent_neighborhood_b || 0);
    const out = hourly.active_outdoor || new Array(24).fill(0);
    const arr = hourly.external_arrivals || new Array(24).fill(0);
    const dep = hourly.external_departures || new Array(24).fill(0);
    const inDist = [];
    const indoor = [];
    let netExt = 0;
    for (let h = 0; h < 24; h++) {
      netExt += Number(arr[h] || 0) - Number(dep[h] || 0);
      const present = Math.min(pop, Math.max(Number(out[h] || 0), Math.round(baseLocal + Math.max(0, netExt))));
      inDist.push(present);
      indoor.push(Math.max(0, Math.round(present - Number(out[h] || 0))));
    }
    return key === 'in_district' ? inDist : indoor;
  }
  return new Array(24).fill(0);
}

// Polylines plot hourly bucket h at xOf(h + 0.5), so sample at u = hrFloat - 0.5
// for 0.00px alignment of all 3 cursor dots directly onto the 3 scenario curves!
function sampleHourlySeries(arr, hrFloat) {
  const u = Math.max(0, Math.min(23, hrFloat - 0.5));
  const i0 = Math.floor(u);
  const i1 = Math.min(23, i0 + 1);
  const f = u - i0;
  return Number(arr[i0] || 0) * (1 - f) + Number(arr[i1] || 0) * f;
}

export function createAnalyticsController({ bundle, state, onJumpToMap, onTimeSeek }) {
  const $ = id => document.getElementById(id);
  const archetypes = resolveArchetypes(bundle.archetypes);
  const frameDt = bundle.meta?.frame_interval_s || 30;
  const MAX_T = 86400 - frameDt;
  let selectedPair = null;
  let tlCache = null;
  let lastSvgW = 0;
  let lastSvgH = 0;

  const clampTime = tSec =>
    Math.max(0, Math.min(MAX_T, Number.isFinite(Number(tSec)) ? Number(tSec) : Number(state.time || 0)));

  if (!state.analytics) {
    state.analytics = { metric: ANALYTICS_METRICS[0].key, hour: clampTime(state.time) / 3600 };
  }

  // Pair "View this time on map" with a subtle shared-timeline sync hint (no duplicate scrubber).
  const jumpMapBtn = $('an-jump-map');
  if (jumpMapBtn && !$('an-timeline-actions')) {
    const row = document.createElement('div');
    row.id = 'an-timeline-actions';
    row.className = 'an-timeline-actions';
    jumpMapBtn.parentElement?.insertBefore(row, jumpMapBtn);
    row.append(jumpMapBtn);
    const hint = document.createElement('span');
    hint.className = 'an-sync-hint';
    hint.textContent = 'Synced with bottom timeline · drag chart to scrub';
    row.append(hint);
  }

  function renderTopBar() {
    const scs = bundle.scenarios;
    const pop = Number(scs[state.scIdx]?.summary?.population || scs[0]?.summary?.population || 38000);
    $('an-pop-pill').textContent = `${fmtInt(pop)} simulated people / day`;
  }

  function renderTimeline() {
    const scs = bundle.scenarios;
    const activeScIdx = state.scIdx;
    const mDef = ANALYTICS_METRICS.find(m => m.key === state.analytics.metric) || ANALYTICS_METRICS[0];
    state.analytics.metric = mDef.key;

    $('an-legend').innerHTML = scs
      .map(
        (s, i) =>
          `<span class="${i === activeScIdx ? 'active' : ''}"><i style="background:${SC_COLORS[i]}"></i>${esc(SC_SHORT_TITLES[i] || s.short_label)}</span>`,
      )
      .join('');

    const mt = $('an-mtabs');
    if (!mt.childElementCount) {
      ANALYTICS_METRICS.forEach(m => {
        const b = document.createElement('button');
        b.className = 'an-mtab';
        b.dataset.metric = m.key;
        b.textContent = m.label;
        b.onclick = () => setMetric(m.key);
        mt.append(b);
      });
    }
    for (const b of mt.children) b.setAttribute('aria-pressed', String(b.dataset.metric === mDef.key));
    $('metric-title').textContent = mDef.key === 'in_district' ? 'People in district' : mDef.label;

    const series = scs.map(s => getHourlySeries(s, mDef.key));
    const rawMax = Math.max(0.01, ...series.flat().map(Number));
    const magnitude = 10 ** Math.floor(Math.log10(rawMax / 4));
    const step = [1, 2, 2.5, 5, 10].find(n => n * magnitude >= rawMax / 4) || 10;
    const maxV = mDef.fixedMax || 4 * step * magnitude;
    const svgEl = $('an-timeline-svg');
    const W = svgEl.clientWidth || TL_BOX.W;
    const H = svgEl.clientHeight || TL_BOX.H;
    lastSvgW = svgEl.clientWidth;
    lastSvgH = svgEl.clientHeight;
    const { L, R, T, B } = TL_BOX;
    svgEl.setAttribute('viewBox', `0 0 ${W} ${H}`);
    const pw = W - L - R;
    const ph = H - T - B;
    const xOf = hr => L + (Math.max(0, Math.min(24, hr)) / 24) * pw;
    const yOf = v => T + ph - (Math.max(0, Math.min(maxV, v)) / maxV) * ph;

    const activeColor = SC_COLORS[activeScIdx] || '#74c2ee';
    let svg = `<defs>
      <linearGradient id="an-active-area" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="${activeColor}" stop-opacity="0.24"/>
        <stop offset="100%" stop-color="${activeColor}" stop-opacity="0.01"/>
      </linearGradient>
    </defs>`;

    // Gridlines + Y labels
    for (let g = 0; g <= 4; g++) {
      const y = T + (ph * g) / 4;
      const v = maxV * (1 - g / 4);
      svg += `<line x1="${L}" y1="${y.toFixed(1)}" x2="${W - R}" y2="${y.toFixed(1)}" stroke="rgba(215,218,202,0.10)"/>`;
      svg += `<text x="${L - 7}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" fill="#bebfb6" font-size="11" font-family="monospace">${mDef.axisFmt(v)}</text>`;
    }

    for (let hr = 0; hr <= 24; hr += 6) {
      const x = xOf(hr);
      svg += `<line x1="${x.toFixed(1)}" y1="${T + ph + 3}" x2="${x.toFixed(1)}" y2="${T + ph + 7}" stroke="rgba(215,218,202,0.22)"/>`;
      svg += `<text x="${x.toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="#bebfb6" font-size="11" font-family="monospace">${String(hr).padStart(2, '0')}:00</text>`;
    }

    // Soft gradient area under the globally selected scenario
    if (series[activeScIdx]) {
      const ptsA = series[activeScIdx].map((v, h) => `${xOf(h + 0.5).toFixed(1)},${yOf(v).toFixed(1)}`);
      svg += `<polygon points="${xOf(0.5).toFixed(1)},${(T + ph).toFixed(1)} ${ptsA.join(' ')} ${xOf(23.5).toFixed(1)},${(T + ph).toFixed(1)}" fill="url(#an-active-area)"/>`;
    }

    // Draw inactive scenarios first, then selected scenario on top
    series.forEach((arr, idx) => {
      if (idx === activeScIdx) return;
      const pts = arr.map((v, h) => `${xOf(h + 0.5).toFixed(1)},${yOf(v).toFixed(1)}`).join(' ');
      svg += `<polyline points="${pts}" fill="none" stroke="${SC_COLORS[idx]}" stroke-width="1.8" opacity="0.8" stroke-linejoin="round" stroke-linecap="round"/>`;
    });
    if (series[activeScIdx]) {
      const pts = series[activeScIdx].map((v, h) => `${xOf(h + 0.5).toFixed(1)},${yOf(v).toFixed(1)}`).join(' ');
      svg += `<polyline points="${pts}" fill="none" stroke="${activeColor}" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/>`;
    }

    // Dynamic playhead group updated in O(1) by syncTime() without rebuilding SVG
    const inactiveDotMarkup = scs
      .map((_, idx) =>
        idx === activeScIdx
          ? ''
          : `<circle data-cur-dot="${idx}" cx="0" cy="0" r="3.8" fill="${SC_COLORS[idx]}" opacity="0.58" stroke="#242621" stroke-width="1.4"/>`,
      )
      .join('');
    svg += `<g class="an-playhead">
      <line id="an-cur-line" x1="${L}" y1="${T - 4}" x2="${L}" y2="${T + ph}" stroke="rgba(228,238,243,0.84)" stroke-width="1.4" stroke-dasharray="3,3"/>
      <rect id="an-cur-pill-bg" x="${L}" y="3" width="48" height="18" rx="5.5" fill="#272924" stroke="rgba(190,199,157,0.78)" stroke-width="1.15"/>
      <text id="an-cur-pill-txt" x="${L + 24}" y="15.5" text-anchor="middle" fill="#ffffff" font-size="10" font-weight="700" font-family="monospace"></text>
      ${inactiveDotMarkup}
      <circle id="an-cur-halo" cx="${L}" cy="${T}" r="9.5" fill="${activeColor}" opacity="0.24"/>
      <circle id="an-cur-dot" cx="${L}" cy="${T}" r="5.4" fill="${activeColor}" stroke="#ffffff" stroke-width="2"/>
    </g>`;
    svgEl.innerHTML = svg;

    // Build stable readout slots once so syncTime() only updates textContent
    const curValsEl = $('an-cur-vals');
    curValsEl.innerHTML = scs
      .map(
        (s, i) =>
          `<span class="an-cv ${i === activeScIdx ? 'active' : ''}" data-cv-idx="${i}"><i style="width:7px;height:7px;border-radius:50%;background:${SC_COLORS[i]};display:inline-block"></i>${esc(SC_SHORT_TITLES[i])}: <b data-cv-val></b><em data-cv-delta hidden></em></span>`,
      )
      .join('');
    const cvRows = Array.from(curValsEl.querySelectorAll('.an-cv')).map(row => ({
      valEl: row.querySelector('[data-cv-val]'),
      deltaEl: row.querySelector('[data-cv-delta]'),
    }));

    const bdEl = $('an-breakdown');
    let outdoorSeries = null;
    let bdInEl = null;
    let bdOutEl = null;
    if (mDef.key === 'in_district') {
      // Outdoor people inside the district when available (newer bundles), else all outdoor walkers.
      const inDistOut = getHourlySeries(scs[activeScIdx], 'in_district_outdoor');
      outdoorSeries = inDistOut.some(v => v > 0) ? inDistOut : getHourlySeries(scs[activeScIdx], 'active_outdoor');
      bdEl.hidden = false;
      bdEl.innerHTML = '<span><strong id="an-bd-in"></strong> indoors</span><span><strong id="an-bd-out"></strong> outdoors</span>';
      bdInEl = $('an-bd-in');
      bdOutEl = $('an-bd-out');
    } else {
      bdEl.hidden = true;
    }

    const inactiveDots = Array.from(svgEl.querySelectorAll('[data-cur-dot]')).map(el => ({
      idx: Number(el.dataset.curDot),
      el,
    }));

    tlCache = {
      W,
      L,
      R,
      T,
      pw,
      ph,
      maxV,
      series,
      outdoorSeries,
      mDef,
      activeScIdx,
      curLine: $('an-cur-line'),
      pillBg: $('an-cur-pill-bg'),
      pillTxt: $('an-cur-pill-txt'),
      halo: $('an-cur-halo'),
      activeDot: $('an-cur-dot'),
      inactiveDots,
      curClockEl: $('an-cur-clock'),
      curTempEl: $('an-cur-temp'),
      metricValueEl: $('metric-value'),
      cvRows,
      bdInEl,
      bdOutEl,
    };

    syncTime(state.time, { force: true });
  }

  function syncTime(tSec = state.time) {
    const clampedT = clampTime(tSec);
    const hr = clampedT / 3600;
    state.analytics.hour = hr;

    if (!tlCache || tlCache.activeScIdx !== state.scIdx || tlCache.mDef.key !== state.analytics.metric) {
      renderTimeline();
      return;
    }

    const {
      W, L, R, T, pw, ph, maxV, series, outdoorSeries, mDef, activeScIdx,
      curLine, pillBg, pillTxt, halo, activeDot, inactiveDots,
      curClockEl, curTempEl, metricValueEl, cvRows, bdInEl, bdOutEl,
    } = tlCache;

    const xOf = h => L + (Math.max(0, Math.min(24, h)) / 24) * pw;
    const yOf = v => T + ph - (Math.max(0, Math.min(maxV, v)) / maxV) * ph;

    const cx = xOf(hr);
    const cxStr = cx.toFixed(1);
    const pillX = Math.max(L + 24, Math.min(W - R - 24, cx));
    const clk = fmtClock(clampedT);
    const curVals = series.map(arr => sampleHourlySeries(arr, hr));

    // O(1) direct SVG playhead updates
    curLine.setAttribute('x1', cxStr);
    curLine.setAttribute('x2', cxStr);
    pillBg.setAttribute('x', (pillX - 24).toFixed(1));
    pillTxt.setAttribute('x', pillX.toFixed(1));
    if (pillTxt.textContent !== clk) pillTxt.textContent = clk;

    for (let i = 0; i < inactiveDots.length; i++) {
      const item = inactiveDots[i];
      item.el.setAttribute('cx', cxStr);
      item.el.setAttribute('cy', yOf(curVals[item.idx]).toFixed(1));
    }
    const activeCyStr = yOf(curVals[activeScIdx] || 0).toFixed(1);
    halo.setAttribute('cx', cxStr);
    halo.setAttribute('cy', activeCyStr);
    activeDot.setAttribute('cx', cxStr);
    activeDot.setAttribute('cy', activeCyStr);

    // O(1) readout text updates (mutate only when displayed strings change)
    if (curClockEl && curClockEl.textContent !== clk) curClockEl.textContent = clk;
    const tc = beerShevaTemp(bundle, clampedT, state.season);
    const tempStr = `${tc.toFixed(1)}°C`;
    if (curTempEl && curTempEl.textContent !== tempStr) curTempEl.textContent = tempStr;

    const activeValStr = mDef.fmt(curVals[activeScIdx]);
    if (metricValueEl && metricValueEl.textContent !== activeValStr) metricValueEl.textContent = activeValStr;

    const baseV = curVals[0];
    for (let i = 0; i < cvRows.length; i++) {
      const { valEl, deltaEl } = cvRows[i];
      const formatted = mDef.fmt(curVals[i]);
      if (valEl.textContent !== formatted) valEl.textContent = formatted;
      if (i > 0 && baseV > 0.001) {
        const pct = ((curVals[i] - baseV) / baseV) * 100;
        if (Math.abs(pct) >= 1) {
          const good = mDef.higherGood === undefined || (mDef.higherGood ? pct >= 0 : pct <= 0);
          const dText = `${pct > 0 ? '+' : ''}${Math.round(pct)}%`;
          const cls = good ? '' : 'warn';
          if (deltaEl.hidden) deltaEl.hidden = false;
          if (deltaEl.className !== cls) deltaEl.className = cls;
          if (deltaEl.textContent !== dText) deltaEl.textContent = dText;
        } else if (!deltaEl.hidden) {
          deltaEl.hidden = true;
        }
      } else if (!deltaEl.hidden) {
        deltaEl.hidden = true;
      }
    }

    if (mDef.key === 'in_district' && outdoorSeries && bdInEl && bdOutEl) {
      const inDistNow = Math.round(curVals[activeScIdx]);
      const outNow = Math.round(sampleHourlySeries(outdoorSeries, hr));
      const inStr = fmtInt(Math.max(0, inDistNow - outNow));
      const outStr = fmtInt(Math.max(0, outNow));
      if (bdInEl.textContent !== inStr) bdInEl.textContent = inStr;
      if (bdOutEl.textContent !== outStr) bdOutEl.textContent = outStr;
    }
  }

  function renderOutcomes() {
    const base = bundle.scenarios[0].summary;
    const current = bundle.scenarios[state.scIdx].summary;
    const comparison = state.scIdx !== 0;
    $('outcome-scope').textContent = `${SC_SHORT_TITLES[state.scIdx]} · Recorded weekday`;
    const metrics = [
      ['Gate delay', 'Average gate delay per trip', s => s.mean_delay_s, v => v.toFixed(1) + ' s'],
      ['Local visits per person', 'Venue visits ÷ daily population', s => s.population > 0 ? s.poi_visits / s.population : null, v => v.toFixed(2)],
      ['Evening outdoor activity', 'Mean people outdoors, 18:00–23:00', s => s.evening_vitality, fmtInt],
      ['External commuters', 'Share living outside the district and adjacent neighborhood', s => s.commute_analysis?.external_commute_share, v => (100*v).toFixed(1)+'%'],
    ];
    $('district-outcomes').innerHTML = metrics.map(([label, unit, read, format]) => {
      const value = read(current), baseline = read(base);
      const reference = comparison && Number.isFinite(baseline) ? `Today · ${format(baseline)}` : '';
      return `<div class="outcome"><div><h3>${label}</h3><strong>${Number.isFinite(value) ? format(value) : '—'}</strong></div>
        <p>${unit}</p>${reference ? `<small>${reference}</small>` : ''}</div>`;
    }).join('');
  }

  function renderComparison() {
    const scs = bundle.scenarios;
    const activeScIdx = state.scIdx;
    const s0 = scs[0].summary;
    const pop = Number(s0.population || 0);
    $('an-pop-badge').textContent = `Share of ${fmtInt(pop)} daily people commuting from outside`;

    $('an-origin-compare').innerHTML =
      scs
        .map((sc, i) => {
          const cm = sc.summary.commute_analysis || {};
          const extPct = Math.round((cm.external_commute_share ?? 0) * 100);
          return `<div class="an-oc-row ${i === activeScIdx ? 'active' : ''}">
            <span class="an-oc-lbl">${esc(SC_SHORT_TITLES[i])}</span>
            <div class="an-oc-bar"><span style="width:${extPct}%;background:${SC_COLORS[i]}"></span></div>
            <span class="an-oc-stat">${extPct}%</span>
          </div>`;
        })
        .join('');

    const rows = [
      ['SECTION', 'Population & Commute Origins'],
      ['Simulated Daily Population', s => fmtInt(s.population)],
      ['External Commute Share', s => `${Math.round((s.commute_analysis?.external_commute_share ?? 0) * 100)}%`, true],
      ['Rail · Center of Israel', s => fmtInt(s.commute_analysis?.counts_by_origin?.center_israel_train ?? 0), true],
      ['Car / Bus · Metro', s => fmtInt(s.commute_analysis?.counts_by_origin?.greater_beersheba_commuter ?? 0), true],
      ['Adjacent Neighborhood B', s => fmtInt(s.commute_analysis?.counts_by_origin?.adjacent_neighborhood_b ?? 0)],
      ['Inside District (Live-Work)', s => fmtInt(s.commute_analysis?.counts_by_origin?.district_live_work ?? 0), true],
      [
        'External Commutes Saved / Day',
        s =>
          s.commute_analysis?.external_commutes_saved_vs_baseline
            ? `−${fmtInt(s.commute_analysis.external_commutes_saved_vs_baseline)}`
            : '—',
        true,
      ],
      ['Self-Containment', s => `${Math.round((s.commute_analysis?.district_self_containment_share ?? 0) * 100)}%`, true],
      ['SECTION', 'Connectivity, Vitality & H2O'],
      ['BGU ↔ Soroka Crossings', s => fmtInt(s.bgu_soroka_crossings), true],
      ['BGU ↔ Gav-Yam Flows', s => fmtInt(s.bgu_gavyam_crossings), true],
      ['Rail Bridge Crossings', s => (s.rail_bridge_crossings != null ? fmtInt(s.rail_bridge_crossings) : '—'), true],
      ['Cross-Community Chats', s => fmtInt(s.cross_community_encounters), true],
      ['Evening Activity (18–23h)', s => fmtInt(s.evening_vitality), true],
      ['Local Venue Visits', s => fmtInt(s.poi_visits), true],
      ['Gate Delay · Shade', s => `${(s.mean_delay_s || 0).toFixed(1)}s · ${Math.round((s.mean_shade || 0) * 100)}%`, true],
      [
        'H2O Live · Cache · Med',
        s =>
          `${fmtInt(s.h2o?.live_calls || 0)} · ${((s.h2o?.cache_hit_rate || 0) * 100).toFixed(1)}% · ${(s.h2o?.latency_median_ms || 0).toFixed(0)}ms`,
      ],
    ];

    let tbl = `<thead><tr><th>Metric</th>${scs
      .map(
        (s, i) =>
          `<th class="${i === activeScIdx ? 'active-col' : ''}" style="color:${SC_COLORS[i]}">${esc(i === 0 ? 'Today' : i === 1 ? 'Open BG' : 'Mixed-Use')}</th>`,
      )
      .join('')}</tr></thead><tbody>`;
    for (const r of rows) {
      if (r[0] === 'SECTION') {
        tbl += `<tr class="sec-row"><td colspan="4">${esc(r[1])}</td></tr>`;
      } else {
        const [label, fn, hi] = r;
        tbl += `<tr><td>${label}</td>${scs
          .map((s, i) => {
            const cls = [i === activeScIdx ? 'active-col' : '', i === 2 && hi ? 'hi' : ''].filter(Boolean).join(' ');
            return `<td class="${cls}">${fn(s.summary)}</td>`;
          })
          .join('')}</tr>`;
      }
    }
    $('an-cmp-table').innerHTML = `${tbl}</tbody>`;
  }

  function renderMatrix() {
    const scs = bundle.scenarios;
    const idx = Math.max(0, Math.min(scs.length - 1, state.scIdx));
    const cur = scs[idx].summary;
    const mat = cur.encounter_matrix || [];
    let maxC = 1;
    mat.forEach(r => r.forEach(v => { if (v > maxC) maxC = v; }));
    const tot = cur.total_encounters || 1;
    const cross = cur.cross_community_encounters || 0;
    $('an-mat-sub').textContent = `${SC_SHORT_TITLES[idx]} · ${fmtInt(cross)} cross-community (${Math.round((cross / tot) * 100)}%)`;
    const commOf = i => (i <= 1 ? 0 : i === 2 ? 1 : i <= 4 ? 2 : 3);
    let mh = `<table class="matrix-tbl"><thead><tr><th></th>${archetypes.map(a => `<th title="${esc(a.label)}" style="color:${a.color}">${esc(a.short)}</th>`).join('')}</tr></thead><tbody>`;
    archetypes.forEach((a, i) => {
      mh += `<tr><th class="rh" title="${esc(a.label)}" style="color:${a.color}">${esc(a.short)}</th>`;
      archetypes.forEach((b, j) => {
        const v = (mat[i] && mat[i][j]) || 0;
        const same = commOf(i) === commOf(j);
        const r = Math.pow(v / maxC, 0.55);
        const bg = `rgba(190,199,157,${(0.08 + r * 0.84).toFixed(2)})`;
        mh += `<td class="${same ? 'same' : ''}" style="background:${bg};color:${r > 0.56 ? '#1b201a' : '#eff5f7'}"><button data-pair="${i},${j}" aria-pressed="${selectedPair?.[0] === i && selectedPair?.[1] === j}" aria-label="${esc(a.label)} × ${esc(b.label)}, ${fmtInt(v)} encounters">${fmtInt(v)}</button></td>`;
      });
      mh += '</tr>';
    });
    $('an-mat-wrap').innerHTML = `${mh}</tbody></table>`;
  }

  function renderPair() {
    const counts = bundle.scenarios.map(({summary}) => selectedPair
      ? summary.encounter_matrix?.[selectedPair[0]]?.[selectedPair[1]] || 0
      : summary.cross_community_encounters);
    $('reset-pair').hidden = !selectedPair;
    const max = Math.max(1, ...counts);
    $('pair-title').textContent = selectedPair ? `${archetypes[selectedPair[0]].label} × ${archetypes[selectedPair[1]].label}` : 'Across communities';
    $('pair-counts').innerHTML = counts.map((count, sc) => `<div class="pair-row${sc === state.scIdx ? ' current' : ''}"><div><span>${esc(SC_SHORT_TITLES[sc])}</span><strong>${fmtInt(count)}</strong></div><div class="data-track"><i style="width:${100*count/max}%;background:${SC_COLORS[sc]}"></i></div></div>`).join('');
  }

  $('reset-pair').onclick = () => {
    const previous = selectedPair;
    selectedPair = null;
    renderMatrix(); renderPair();
    if (previous) $('an-mat-wrap').querySelector(`[data-pair="${previous.join(',')}"]`)?.focus();
  };

  $('an-mat-wrap').addEventListener('click', e => {
    const cell = e.target.closest('[data-pair]');
    if (!cell) return;
    selectedPair = cell.dataset.pair.split(',').map(Number);
    for (const b of $('an-mat-wrap').querySelectorAll('button')) b.setAttribute('aria-pressed', String(b === cell));
    renderPair();
  });

  function renderSources() {
    const s0 = bundle.scenarios[0].summary;
    const pop = Number(s0.population || 38000);
    const sources = s0.population_sources || bundle.population_sources || [];
    $('an-scale-pill').textContent = sources.length
      ? `${sources.length} sources · ${fmtInt(pop)} people`
      : `100% real scale · ${fmtInt(pop)} people`;

    const body = $('an-src-body');
    if (sources.length) {
      body.innerHTML = sources
        .map(src => {
          const title = src.title || src.institution || src.cohort || src.name || src.id || 'District Source';
          const detail = src.figure_used || src.metric || src.note || src.summary || src.figure || '';
          const url = src.url || src.source_url || '';
          const linkLabel = src.organization
            ? `${src.organization}${src.year ? ` (${src.year})` : ''}`
            : src.citation || url;
          return `<div class="an-src-item">
            <strong>${esc(title)}</strong>
            ${detail ? `<span>${esc(detail)}</span>` : ''}
            ${url ? `<a href="${esc(url)}" target="_blank" rel="noopener">${esc(linkLabel)} ↗</a>` : linkLabel ? `<span style="color:var(--accent-soft);font-size:10px">${esc(linkLabel)}</span>` : ''}
          </div>`;
        })
        .join('');
    } else {
      body.innerHTML = `<div class="an-src-item" style="grid-column:1/-1">
        <strong>Beer Sheva Innovation District Cohort Scale</strong>
        <span>All KPIs, 24-hour occupancy curves, heatmaps, and commute splits are computed from 100% of simulated daily agents (${fmtInt(pop)} per scenario).</span>
      </div>`;
    }
  }

  function renderAll() {
    renderTopBar();
    renderTimeline();
    renderComparison();
    renderOutcomes();
    renderMatrix();
    renderPair();
    renderSources();
  }

  function setMetric(metricKey) {
    if (!ANALYTICS_METRICS.some(m => m.key === metricKey)) return;
    state.analytics.metric = metricKey;
    renderTimeline();
  }

  function setHour(hrFloat, opts = {}) {
    const tSec = clampTime(Number(hrFloat) * 3600);
    state.time = tSec;
    syncTime(tSec, opts);
  }

  const svgEl = $('an-timeline-svg');
  new ResizeObserver(() => {
    if (state.topView !== 'analytics' || !svgEl.clientWidth) return;
    if (svgEl.clientWidth === lastSvgW && svgEl.clientHeight === lastSvgH) return;
    renderTimeline();
  }).observe(svgEl);

  let scrubbing = false;
  const timeFromClientX = clientX => {
    const rect = svgEl.getBoundingClientRect();
    const vbW = svgEl.viewBox.baseVal.width || TL_BOX.W;
    const xSvg = ((clientX - rect.left) / Math.max(1, rect.width)) * vbW;
    const frac = Math.max(0, Math.min(1, (xSvg - TL_BOX.L) / Math.max(1, vbW - TL_BOX.L - TL_BOX.R)));
    return clampTime(Math.round((frac * 86400) / 60) * 60);
  };
  const seekFromChart = clientX => {
    const tSec = timeFromClientX(clientX);
    if (onTimeSeek) {
      onTimeSeek(tSec, { scrubbing: true });
    } else {
      state.time = tSec;
      syncTime(tSec, { scrubbing: true });
    }
  };
  svgEl.addEventListener('pointerdown', e => {
    scrubbing = true;
    svgEl.setPointerCapture(e.pointerId);
    seekFromChart(e.clientX);
  });
  svgEl.addEventListener('pointermove', e => {
    if (!scrubbing) return;
    seekFromChart(e.clientX);
  });
  svgEl.addEventListener('pointerup', () => { scrubbing = false; });
  svgEl.addEventListener('pointercancel', () => { scrubbing = false; });

  if (jumpMapBtn) {
    jumpMapBtn.onclick = () => onJumpToMap?.(Math.round(clampTime(state.time)));
  }

  return { renderAll, renderTimeline, syncTime, setMetric, setHour };
}
