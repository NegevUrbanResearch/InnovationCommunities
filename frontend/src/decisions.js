import {
  DEFAULT_TEMPLATES,
  ORIGINS,
  TPL_LABELS,
  resolveArchetypes,
  conciseQuestion,
  getChosenInfo,
  esc,
  fmtInt,
  fmtClock,
  fmtOpt,
} from './agentCard.js';

const COUNT_BINS = [
  [0, '0 decisions', '#71746a'], [2, '1–2', '#788375'], [5, '3–5', '#95a386'],
  [10, '6–10', '#bbc69e'], [Infinity, '11+', '#e4e7bc'],
];
const TYPE_NAMES = {
  ...TPL_LABELS,
  social_encounter: 'Social encounter',
  stop_or_continue: 'Stop / go',
  barrier_crossing: 'Barrier crossing',
};
const SLOT_SEC = 900; // 15-minute pre-indexed buckets
const NUM_SLOTS = 96;
const WINDOW_SLOTS = 4; // 1-hour rolling window centered on nearest 15-min mark
const MAX_FEED_ITEMS = 12;

const $ = id => document.getElementById(id);
const decisionLabel = count => (count === 1 ? 'decision' : 'decisions');
const fmtBound = sec => (sec >= 86400 ? '24:00' : fmtClock(sec));

export function createDecisionExplorer({ bundle, state, onLocate, onTimeSeek }) {
  const roles = resolveArchetypes(bundle.archetypes);
  const origins = bundle.origin_buckets || ORIGINS;
  const templates = bundle.templates || DEFAULT_TEMPLATES;
  const frameDt = bundle.meta?.frame_interval_s || 30;
  const MAX_T = 86400 - frameDt;

  const records = new Map();
  let currentPid = null;
  let eventIndex = 0;
  let fromDot = null;
  let timeScope = 'all'; // 'all' | 'window'

  // Fast-path caches for O(1) 60fps syncTime()
  let dotElMap = new Map();
  let activeWindowPids = new Set();
  let activeWindowCounts = new Map();
  let allDayStats = { sampled: 0, withHistory: 0, total: 0, mix: templates.map(() => 0) };
  let lastWindowStartSlot = -1;
  let lastWindowFilterSig = '';
  let lastWindowLabel = '';
  let lastRenderedStatsSig = '';
  let lastClockText = '';
  let lastSyncedTime = -1;
  let manualLockTime = null;
  let lastFutureBoundary = -2;
  let lastNowStepIdx = -2;
  let windowFeedItems = [];
  let lastNearestIdx = -1;

  const scenario = () => bundle.scenarios[state.scIdx];
  const clampTime = tSec =>
    Math.max(0, Math.min(MAX_T, Number.isFinite(Number(tSec)) ? Number(tSec) : Number(state.time || 0)));

  function getWindowBounds(tSec) {
    const clamped = clampTime(tSec);
    const centerSlot = Math.round(clamped / SLOT_SEC);
    const startSlot = Math.max(0, Math.min(NUM_SLOTS - WINDOW_SLOTS, centerSlot - 2));
    const startSec = startSlot * SLOT_SEC;
    const endSec = (startSlot + WINDOW_SLOTS) * SLOT_SEC;
    return { startSlot, startSec, endSec, label: `${fmtBound(startSec)}–${fmtBound(endSec)}` };
  }

  function scenarioCache() {
    if (!records.has(state.scIdx)) {
      const { agent_meta, agent_conversations = {} } = scenario();
      const slotEvents = Array.from({ length: NUM_SLOTS }, () => []);
      const rows = agent_meta.roles.map((role, id) => {
        const steps = agent_conversations[id] || [];
        const mix = templates.map(() => 0);
        const origin = agent_meta.origins[id];
        for (let stepIdx = 0; stepIdx < steps.length; stepIdx++) {
          const step = steps[stepIdx];
          mix[step[1]]++;
          const t = Number(step[0] || 0);
          const sIdx = Math.max(0, Math.min(NUM_SLOTS - 1, Math.floor(t / SLOT_SEC)));
          slotEvents[sIdx].push({
            pid: id,
            role,
            origin,
            stepIdx,
            t,
            tpl: step[1],
            catId: step[4],
            chosen: step[5],
            cached: step[6],
          });
        }
        return {
          id,
          role,
          origin,
          steps,
          mix,
          bin: COUNT_BINS.findIndex(([limit]) => steps.length <= limit),
        };
      });
      for (const bucket of slotEvents) {
        if (bucket.length > 1) bucket.sort((a, b) => a.t - b.t || a.pid - b.pid);
      }
      records.set(state.scIdx, { rows, slotEvents });
    }
    return records.get(state.scIdx);
  }

  const agents = () => scenarioCache().rows;

  // Inject shared-timeline sync strip & live window feed cleanly into existing workspace containers
  function ensureTimelineUI() {
    const statsEl = $('cohort-stats');
    if (statsEl && !$('dec-time-strip')) {
      const strip = document.createElement('div');
      strip.id = 'dec-time-strip';
      strip.className = 'dec-time-strip';
      strip.setAttribute('aria-label', 'Shared timeline window');
      strip.innerHTML = `<div class="dec-time-meta">
        <span class="dec-live-dot" aria-hidden="true"></span>
        <strong id="dec-live-clock">06:25</strong>
        <span id="dec-live-window" class="dec-window-tag">06:00–07:00</span>
        <span id="dec-live-count" class="dec-live-count"></span>
      </div>
      <div id="dec-scope-seg" class="dec-scope-seg" role="group" aria-label="Decision time scope">
        <button type="button" data-scope="all" aria-pressed="true">All day</button>
        <button type="button" data-scope="window" aria-pressed="false">Window</button>
      </div>`;
      statsEl.parentElement?.insertBefore(strip, statsEl);
      strip.querySelectorAll('[data-scope]').forEach(btn => {
        btn.onclick = () => setTimeScope(btn.dataset.scope);
      });
    }

    const dotLegend = document.querySelector('#decisions-view .dot-legend');
    if (dotLegend && !dotLegend.querySelector('.dot-active-key')) {
      const key = document.createElement('span');
      key.className = 'dot-active-key';
      key.innerHTML = '<i></i>Active in window';
      dotLegend.append(key);
    }

    const mixView = $('mix-view');
    if (mixView && !$('dec-window-feed')) {
      const feed = document.createElement('section');
      feed.id = 'dec-window-feed';
      feed.className = 'window-feed';
      feed.setAttribute('aria-label', 'Decisions around current timeline');
      feed.innerHTML = `<div class="wf-head">
        <h3 id="dec-wf-title">Active around 06:25</h3>
        <span id="dec-wf-meta" class="wf-meta"></span>
      </div>
      <div id="dec-wf-list" class="wf-list"></div>`;
      mixView.append(feed);
      feed.addEventListener('click', e => {
        const btn = e.target.closest('[data-feed-pid]');
        if (!btn) return;
        const pid = Number(btn.dataset.feedPid);
        const stepIdx = Number(btn.dataset.feedStep);
        const stepT = Number(btn.dataset.feedTime);
        openAgent(pid, stepIdx);
        const dot = $('agent-groups').querySelector(`[data-agent="${pid}"]`);
        dot?.scrollIntoView({ block: 'nearest' });
        if (Number.isFinite(stepT)) {
          manualLockTime = stepT;
          onTimeSeek?.(stepT);
        }
      });
    }
  }

  ensureTimelineUI();

  function setTimeScope(scope) {
    const next = scope === 'window' ? 'window' : 'all';
    if (next === timeScope) return;
    timeScope = next;
    syncScopeControls();
    $('agent-groups').classList.toggle('window-only', timeScope === 'window');
    updateSearch();
    syncTime(state.time, { force: true });
  }

  function syncScopeControls() {
    const seg = $('dec-scope-seg');
    if (!seg) return;
    seg.querySelectorAll('[data-scope]').forEach(btn => {
      btn.setAttribute('aria-pressed', String(btn.dataset.scope === timeScope));
    });
  }

  for (const [id, all, options] of [['role-filter', 'All roles', roles], ['origin-filter', 'All origins', origins]]) {
    $(id).innerHTML = '<option value="">' + all + '</option>' + options.map((item, index) =>
      `<option value="${index}">${esc(item.label)}</option>`).join('');
    $(id).onchange = renderOverview;
  }
  $('count-key').innerHTML = COUNT_BINS.map(([, label, color]) => `<span><i style="background:${color}"></i>${label}</span>`).join('');
  $('agent-search').oninput = updateSearch;
  $('agent-result').onclick = () => {
    const pid = Number($('agent-result').dataset.resultId);
    openAgent(pid);
    const dot = $('agent-groups').querySelector(`[data-agent="${pid}"]`);
    dot?.scrollIntoView({ block: 'nearest' });
    dot?.focus({ preventScroll: true });
  };
  $('agent-search').onkeydown = e => {
    if (e.key === 'Enter' && !$('agent-result').hidden) $('agent-result').click();
  };

  function clearFilters() {
    $('agent-search').value = '';
    $('role-filter').value = '';
    $('origin-filter').value = '';
    timeScope = 'all';
    syncScopeControls();
    $('agent-groups').classList.remove('window-only');
  }
  $('clear-filters').onclick = () => { clearFilters(); renderOverview(); $('agent-search').focus(); };

  function matchesFilters(agent) {
    const role = $('role-filter').value;
    const origin = $('origin-filter').value;
    return (!role || agent.role === Number(role)) && (!origin || agent.origin === Number(origin));
  }

  function updateSearch() {
    const query = $('agent-search').value.trim();
    const id = query.replace(/^#/, '');
    const found = /^\d+$/.test(id) ? agents()[Number(id)] : null;
    const result = $('agent-result');
    result.hidden = !found || !matchesFilters(found);
    $('search-status').textContent = query && result.hidden ? 'No matching agent in this sample.' : '';
    $('clear-filters').hidden = !(query || $('role-filter').value || $('origin-filter').value || timeScope === 'window');
    if (!result.hidden) {
      result.dataset.resultId = found.id;
      result.innerHTML = `<span><strong>Agent ${found.id}</strong> · ${esc(roles[found.role].label)} · ${found.steps.length} ${decisionLabel(found.steps.length)}</span><b>Inspect →</b>`;
    }
  }

  function renderMixBars(mixCounts, totalCount, scopeLabel) {
    const fieldLbl = $('mix-view')?.querySelector('.field-label');
    if (fieldLbl) fieldLbl.textContent = scopeLabel;
    $('decision-mix').innerHTML = templates.map((tpl, i) => ({ name: TYPE_NAMES[tpl] || fmtOpt(tpl), n: mixCounts[i] || 0 }))
      .sort((a, b) => b.n - a.n)
      .map(({ name, n }) => {
        const pct = totalCount ? (n / totalCount) * 100 : 0;
        return `<div class="mix-row"><span>${esc(name)}</span><b>${pct.toFixed(1)}%</b><div class="data-track"><i style="width:${pct}%"></i></div><small>${fmtInt(n)}</small></div>`;
      }).join('');
  }

  function renderCohortStats(items) {
    $('cohort-stats').innerHTML = items
      .map(([value, label]) => `<div><strong>${fmtInt(value)}</strong><span>${esc(label)}</span></div>`)
      .join('');
  }

  function renderWindowFeed(winEvents, clampedT, winLabel) {
    const listEl = $('dec-wf-list');
    const metaEl = $('dec-wf-meta');
    if (!listEl || !metaEl) return;

    windowFeedItems = [];
    lastNearestIdx = -1;

    if (!winEvents.length) {
      metaEl.textContent = winLabel;
      listEl.innerHTML = `<p class="wf-empty">No recorded decisions in ${esc(winLabel)} for this filter. Scrub the timeline to daytime hours.</p>`;
      return;
    }

    metaEl.textContent = `${winLabel} · ${fmtInt(winEvents.length)} total`;

    // Pick up to MAX_FEED_ITEMS closest to clampedT, prioritizing distinct agents first
    const ranked = winEvents
      .map(ev => ({ ev, dist: Math.abs(ev.t - clampedT) }))
      .sort((a, b) => a.dist - b.dist || a.ev.t - b.ev.t);

    const picked = [];
    const seenPids = new Set();
    for (const item of ranked) {
      if (picked.length >= MAX_FEED_ITEMS) break;
      if (!seenPids.has(item.ev.pid)) {
        seenPids.add(item.ev.pid);
        picked.push(item.ev);
      }
    }
    if (picked.length < MAX_FEED_ITEMS) {
      for (const item of ranked) {
        if (picked.length >= MAX_FEED_ITEMS) break;
        if (!picked.includes(item.ev)) picked.push(item.ev);
      }
    }
    picked.sort((a, b) => a.t - b.t || a.pid - b.pid);

    const catalog = scenario().decision_catalog || [];
    listEl.innerHTML = picked.map(ev => {
      const role = roles[ev.role] || roles[0];
      const tplKey = templates[ev.tpl] || 'pick_route';
      const tplLabel = TYPE_NAMES[tplKey] || fmtOpt(tplKey);
      const cat = catalog[ev.catId] || {};
      const q = conciseQuestion(tplKey, cat.question_text);
      const chosen = getChosenInfo(cat, ev.chosen);
      return `<button type="button" class="wf-item" data-feed-pid="${ev.pid}" data-feed-step="${ev.stepIdx}" data-feed-time="${ev.t}">
        <div class="wf-top">
          <time>${fmtClock(ev.t)}</time>
          <span class="wf-tpl">${esc(tplLabel)}</span>
          <span class="wf-who"><i style="background:${role.color}"></i>Agent ${ev.pid}</span>
        </div>
        <div class="wf-q">${esc(q)}</div>
        <div class="wf-choice">→ ${esc(chosen.label)}</div>
      </button>`;
    }).join('');

    windowFeedItems = Array.from(listEl.children).map((el, i) => ({ el, t: picked[i].t }));
    updateNearestFeedItem(clampedT);
  }

  function updateNearestFeedItem(clampedT) {
    if (!windowFeedItems.length) return;
    let best = 0;
    let bestDist = Infinity;
    for (let i = 0; i < windowFeedItems.length; i++) {
      const d = Math.abs(windowFeedItems[i].t - clampedT);
      if (d < bestDist) {
        bestDist = d;
        best = i;
      }
    }
    if (best === lastNearestIdx) return;
    if (lastNearestIdx >= 0 && windowFeedItems[lastNearestIdx]) {
      windowFeedItems[lastNearestIdx].el.classList.remove('is-nearest');
    }
    windowFeedItems[best].el.classList.add('is-nearest');
    lastNearestIdx = best;
  }

  function renderOverview() {
    $('dot-tip').hidden = true;
    const rows = agents().filter(matchesFilters);
    if (currentPid !== null && !matchesFilters(agents()[currentPid])) currentPid = null;
    updateSearch();
    const groups = roles.map(() => []);
    const mix = templates.map(() => 0);
    let withHistory = 0;
    for (const agent of rows) {
      groups[agent.role].push(agent);
      if (agent.steps.length) withHistory++;
      agent.mix.forEach((n, idx) => { mix[idx] += n; });
    }
    const total = mix.reduce((a, b) => a + b, 0);
    allDayStats = { sampled: rows.length, withHistory, total, mix };

    $('agent-groups').classList.toggle('window-only', timeScope === 'window');
    $('agent-groups').innerHTML = groups.map((members, roleId) => {
      if (!members.length) return '';
      const title = roles[roleId].groupLabel || roles[roleId].label;
      return `<section class="role-group"><h2>${esc(title)} <span>${fmtInt(members.length)}</span></h2><div class="agent-grid" role="group" aria-label="${esc(title)}">${members.map((a, i) =>
        `<button class="agent-dot" style="--dot-color:${COUNT_BINS[a.bin][2]}" data-agent="${a.id}" aria-pressed="${a.id === currentPid}" tabindex="${i === 0 || a.id === currentPid ? 0 : -1}" aria-label="Agent ${a.id}, ${a.steps.length} ${decisionLabel(a.steps.length)}"></button>`).join('')}</div></section>`;
    }).join('') || '<p class="empty-state">No sampled agents match these filters.</p>';

    // Cache dot DOM nodes for O(delta) active-window class toggles during playback/scrubbing
    dotElMap = new Map();
    for (const btn of $('agent-groups').querySelectorAll('[data-agent]')) {
      dotElMap.set(Number(btn.dataset.agent), btn);
    }
    activeWindowPids = new Set();
    activeWindowCounts = new Map();
    lastWindowStartSlot = -1;
    lastWindowFilterSig = '';
    lastRenderedStatsSig = '';

    renderInspector();
    syncTime(state.time, { force: true });
  }

  function renderInspector() {
    const selected = currentPid !== null;
    $('mix-view').hidden = selected;
    $('history-view').hidden = !selected;
    $('decision-inspector').classList.toggle('has-agent', selected);
    if (selected) renderHistory();
  }

  function showTip(dot) {
    const tip = $('dot-tip');
    if (!dot) { tip.hidden = true; return; }
    const a = agents()[Number(dot.dataset.agent)];
    const rect = dot.getBoundingClientRect();
    const winCnt = activeWindowCounts.get(a.id) || 0;
    const winNote = winCnt > 0 && lastWindowLabel ? ` · ${winCnt} in ${lastWindowLabel}` : '';
    tip.textContent = `Agent ${a.id} · ${a.steps.length} ${decisionLabel(a.steps.length)}${winNote}`;
    tip.hidden = false;
    tip.style.left = Math.min(innerWidth - tip.offsetWidth - 8, Math.max(8, rect.left - 10)) + 'px';
    tip.style.top = Math.max(6, rect.top - tip.offsetHeight - 8) + 'px';
  }

  const grids = $('agent-groups');
  grids.onclick = e => { const dot = e.target.closest('[data-agent]'); if (dot) openAgent(Number(dot.dataset.agent)); };
  grids.onpointerover = e => showTip(e.target.closest('[data-agent]'));
  grids.onpointerleave = () => showTip(null);
  grids.onfocusin = e => showTip(e.target.closest('[data-agent]'));
  grids.onfocusout = () => showTip(null);
  $('decisions-view').addEventListener('scroll', () => showTip(null), { passive: true, capture: true });
  grids.onkeydown = e => {
    const dot = e.target.closest('[data-agent]');
    if (!dot || !['ArrowLeft', 'ArrowRight', 'ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
    e.preventDefault();
    const siblings = Array.from(dot.parentElement.children);
    const columns = getComputedStyle(dot.parentElement).gridTemplateColumns.split(' ').length;
    const moves = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -columns, ArrowDown: columns, Home: -siblings.length, End: siblings.length };
    const next = siblings[Math.max(0, Math.min(siblings.length - 1, siblings.indexOf(dot) + moves[e.key]))];
    dot.tabIndex = -1; next.tabIndex = 0; next.focus();
  };

  function openAgent(pid, preferredIndex) {
    const a = agents()[pid];
    if (!a) return;
    if (!matchesFilters(a)) { clearFilters(); renderOverview(); }
    fromDot = pid;
    currentPid = pid;
    const curT = clampTime(state.time);
    if (!a.steps.length) {
      eventIndex = 0;
    } else if (Number.isInteger(preferredIndex)) {
      eventIndex = Math.max(0, Math.min(a.steps.length - 1, preferredIndex));
    } else {
      let idx = 0;
      for (let i = 0; i < a.steps.length; i++) {
        if (a.steps[i][0] <= curT + 15) idx = i;
        else break;
      }
      eventIndex = idx;
    }
    manualLockTime = a.steps[eventIndex] ? Number(a.steps[eventIndex][0]) : null;
    for (const dot of grids.querySelectorAll('[aria-pressed="true"]')) dot.setAttribute('aria-pressed', 'false');
    const dot = grids.querySelector(`[data-agent="${pid}"]`);
    dot?.setAttribute('aria-pressed', 'true');
    renderInspector();
    $('decision-inspector').scrollTop = 0;
    if (matchMedia('(max-width:760px)').matches) {
      $('decision-inspector').scrollIntoView({ block: 'nearest' });
    }
  }

  function renderEvent() {
    const a = agents()[currentPid];
    const step = a?.steps[eventIndex];
    if (!step) return;
    const [t, template, , , catId, chosen, cached] = step;
    const cat = (scenario().decision_catalog || [])[catId] || {};
    const rows = (cat.options || []).map((option, i) => ({
      label: cat.option_labels?.[i] || cat.option_labels?.[option] || fmtOpt(option),
      prob: cat.probabilities?.[i], chosen: i === chosen,
    })).sort((a, b) => (b.prob ?? 0) - (a.prob ?? 0));
    $('event-content').innerHTML = `<div class="field-label">${fmtClock(t)} · ${esc(TYPE_NAMES[templates[template]] || 'Decision')}</div>
      <h2>${esc(cat.question_text || 'Recorded decision')}</h2>
      ${cat.scene_summary ? `<p class="event-context">Model context · ${esc(cat.scene_summary)}</p>` : ''}
      <div class="option-chart">${rows.map(r => {
        const pct = Number.isFinite(r.prob) ? (r.prob * 100).toFixed(1) : null;
        return `<div class="option-row${r.chosen ? ' chosen' : ''}"><div><span>${esc(r.label)}</span>${r.chosen ? '<b>✓ Chosen</b>' : ''}<strong>${pct === null ? '—' : pct + '%'}</strong></div><div class="data-track"><i style="width:${pct || 0}%"></i></div></div>`;
      }).join('')}</div>
      <div class="event-source">${esc(cat.model === 'h2oai/h2o-lightning-4b' ? 'H2O-Lightning-4B' : cat.model || 'Model')} · ${cached ? 'Cached' : 'Live'} probabilities</div>`;
    const prompt = cat.raw?.request?.questions?.decision?.instructions;
    if (prompt) {
      const disclosure = document.createElement('details');
      disclosure.className = 'model-input';
      disclosure.innerHTML = '<summary>Recorded model input</summary><p></p>';
      disclosure.querySelector('p').textContent = prompt;
      $('event-content').append(disclosure);
    }
    $('prev-event').disabled = eventIndex === 0;
    $('next-event').disabled = eventIndex === a.steps.length - 1;
    $('event-position').textContent = `${eventIndex + 1} of ${a.steps.length}`;
    for (const button of $('history-view').querySelectorAll('[data-event]')) {
      button.setAttribute('aria-pressed', String(Number(button.dataset.event) === eventIndex));
    }
  }

  function updateHistoryTimeState(clampedT, opts = {}) {
    if (currentPid === null) return;
    const a = agents()[currentPid];
    if (!a || !a.steps.length) return;

    const playhead = $('dec-ribbon-playhead');
    if (playhead) {
      playhead.style.left = `${((100 * clampedT) / 86400).toFixed(3)}%`;
    }

    let activeIdx = 0;
    let futureStart = a.steps.length;
    for (let i = 0; i < a.steps.length; i++) {
      if (a.steps[i][0] <= clampedT + 15) {
        activeIdx = i;
      } else {
        futureStart = i;
        break;
      }
    }
    const hasStarted = clampedT + 15 >= a.steps[0][0];
    const nowIdx = hasStarted ? activeIdx : -1;

    if (opts.force || futureStart !== lastFutureBoundary || nowIdx !== lastNowStepIdx) {
      lastFutureBoundary = futureStart;
      lastNowStepIdx = nowIdx;
      const buttons = $('recorded-day').querySelectorAll('[data-event]');
      for (let i = 0; i < buttons.length; i++) {
        buttons[i].classList.toggle('is-future', i >= futureStart);
        buttons[i].classList.toggle('is-now', i === nowIdx);
      }
    }

    // Preserve an explicitly selected step at its timestamp (including simultaneous decisions)
    if (manualLockTime !== null && Math.abs(clampedT - manualLockTime) < 1) return;
    manualLockTime = null;

    const timeMoved = opts.scrubbing || opts.playing || state.playing || (lastSyncedTime >= 0 && Math.abs(clampedT - lastSyncedTime) > 1);
    if (timeMoved && activeIdx !== eventIndex) {
      eventIndex = activeIdx;
      renderEvent();
    }
  }

  function renderHistory() {
    const a = agents()[currentPid];
    $('dot-tip').hidden = true;
    $('history-view').hidden = false;
    $('history-head').setAttribute('aria-live', 'polite');
    $('history-head').innerHTML = `<h1>Agent ${a.id}</h1><p>${esc(roles[a.role].label)} · ${esc(origins[a.origin].label)}</p><span>${fmtInt(a.steps.length)} recorded ${decisionLabel(a.steps.length)}</span>`;
    $('locate-event').hidden = !a.steps.length;
    $('history-nav').hidden = !a.steps.length;
    $('history-columns').classList.toggle('empty', !a.steps.length);
    $('recorded-day').innerHTML = a.steps.map(([t, tpl], i) =>
      `<button data-event="${i}"><time>${fmtClock(t)}</time><i></i><span>${esc(TYPE_NAMES[templates[tpl]] || 'Decision')}</span></button>`).join('');
    lastFutureBoundary = -2;
    lastNowStepIdx = -2;
    if (!a.steps.length) {
      $('event-detail').innerHTML = '<p class="empty-state">No decisions were recorded for this agent in this scenario.</p>';
      return;
    }
    const curT = clampTime(state.time);
    $('day-ribbon').innerHTML = `<div class="ribbon-track"><span id="dec-ribbon-playhead" class="ribbon-playhead" style="left:${((100 * curT) / 86400).toFixed(3)}%" aria-hidden="true"></span>${a.steps.map(([t, tpl], i) => `<button tabindex="-1" data-event="${i}" style="left:${(100 * t) / 86400}%" title="${fmtClock(t)} · ${esc(TYPE_NAMES[templates[tpl]])}" aria-label="Event ${i + 1} at ${fmtClock(t)}"></button>`).join('')}</div><div class="ribbon-ticks"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div>`;
    $('event-detail').innerHTML = '<div id="event-content"></div>';
    renderEvent();
    updateHistoryTimeState(curT, { force: true });
  }

  function syncTime(tSec = state.time, opts = {}) {
    const clampedT = clampTime(tSec);
    const force = Boolean(opts.force);

    // 1. O(1) live clock readout updates
    const clk = fmtClock(clampedT);
    if (force || clk !== lastClockText) {
      lastClockText = clk;
      const clockEl = $('dec-live-clock');
      if (clockEl) clockEl.textContent = clk;
      const wfTitle = $('dec-wf-title');
      if (wfTitle) wfTitle.textContent = `Active around ${clk}`;
    }

    // 2. O(1) selected agent playhead needle & active-step sync
    if (currentPid !== null) {
      updateHistoryTimeState(clampedT, opts);
    }

    // 3. Bucketed 1-hour cohort window sync (recomputes only when 15-min slot or filters change)
    const win = getWindowBounds(clampedT);
    const roleVal = $('role-filter').value;
    const originVal = $('origin-filter').value;
    const filterSig = `${state.scIdx}|${roleVal}|${originVal}|${timeScope}`;

    if (force || win.startSlot !== lastWindowStartSlot || filterSig !== lastWindowFilterSig) {
      lastWindowStartSlot = win.startSlot;
      lastWindowFilterSig = filterSig;
      lastWindowLabel = win.label;

      const { slotEvents } = scenarioCache();
      const roleNum = roleVal === '' ? -1 : Number(roleVal);
      const originNum = originVal === '' ? -1 : Number(originVal);
      const nextActivePids = new Set();
      const nextCounts = new Map();
      const winMix = templates.map(() => 0);
      const winEvents = [];

      for (let s = win.startSlot; s < win.startSlot + WINDOW_SLOTS; s++) {
        const bucket = slotEvents[s];
        if (!bucket) continue;
        for (let i = 0; i < bucket.length; i++) {
          const ev = bucket[i];
          if (roleNum !== -1 && ev.role !== roleNum) continue;
          if (originNum !== -1 && ev.origin !== originNum) continue;
          winEvents.push(ev);
          nextActivePids.add(ev.pid);
          nextCounts.set(ev.pid, (nextCounts.get(ev.pid) || 0) + 1);
          winMix[ev.tpl]++;
        }
      }

      // Diff-only class toggle across sampled agent dots
      for (const pid of activeWindowPids) {
        if (!nextActivePids.has(pid)) dotElMap.get(pid)?.classList.remove('is-active-now');
      }
      for (const pid of nextActivePids) {
        if (!activeWindowPids.has(pid)) dotElMap.get(pid)?.classList.add('is-active-now');
      }
      activeWindowPids = nextActivePids;
      activeWindowCounts = nextCounts;

      const winEl = $('dec-live-window');
      if (winEl) winEl.textContent = win.label;
      const cntEl = $('dec-live-count');
      if (cntEl) {
        cntEl.textContent = `${fmtInt(nextActivePids.size)} active · ${fmtInt(winEvents.length)} ${decisionLabel(winEvents.length)}`;
      }

      const statsSig = timeScope === 'window'
        ? `win|${state.scIdx}|${roleVal}|${originVal}|${win.startSlot}`
        : `all|${state.scIdx}|${roleVal}|${originVal}`;
      if (statsSig !== lastRenderedStatsSig) {
        lastRenderedStatsSig = statsSig;
        if (timeScope === 'window') {
          renderCohortStats([
            [nextActivePids.size, `active in ${win.label}`],
            [winEvents.length, 'window decisions'],
            [allDayStats.sampled, 'sampled agents'],
          ]);
          renderMixBars(winMix, winEvents.length, `Filtered sample · ${win.label}`);
        } else {
          renderCohortStats([
            [allDayStats.sampled, 'sampled agents'],
            [allDayStats.withHistory, 'with a history'],
            [allDayStats.total, 'recorded decisions'],
          ]);
          renderMixBars(allDayStats.mix, allDayStats.total, 'Filtered sample · All day');
        }
      }

      renderWindowFeed(winEvents, clampedT, win.label);
    } else if (currentPid === null) {
      // Smoothly move nearest-decision indicator within the same 15-min bucket
      updateNearestFeedItem(clampedT);
    }

    lastSyncedTime = clampedT;
  }

  function selectEventIndex(nextIdx) {
    const a = agents()[currentPid];
    if (!a || !a.steps.length) return;
    eventIndex = Math.max(0, Math.min(a.steps.length - 1, nextIdx));
    const step = a.steps[eventIndex];
    renderEvent();
    if (step) {
      manualLockTime = Number(step[0]);
      onTimeSeek?.(manualLockTime);
    }
  }

  $('prev-event').onclick = () => selectEventIndex(eventIndex - 1);
  $('next-event').onclick = () => selectEventIndex(eventIndex + 1);
  $('history-view').addEventListener('click', e => {
    const button = e.target.closest('[data-event]');
    if (!button) return;
    selectEventIndex(Number(button.dataset.event));
    if (button.closest('#recorded-day') && matchMedia('(max-width:760px)').matches) {
      $('event-detail').scrollIntoView({ block: 'start' });
    }
  });
  $('locate-event').onclick = () => {
    const step = agents()[currentPid]?.steps[eventIndex];
    if (step) onLocate(currentPid, step, eventIndex);
  };
  $('all-agents').onclick = () => {
    const selectedDot = grids.querySelector('[aria-pressed="true"]');
    selectedDot?.setAttribute('aria-pressed', 'false');
    currentPid = null;
    manualLockTime = null;
    renderInspector();
    syncTime(state.time);
    const dot = grids.querySelector(`[data-agent="${fromDot}"]`);
    (dot || $('agent-search')).focus();
  };

  return {
    render: renderOverview,
    syncTime,
    reset() {
      currentPid = null;
      fromDot = null;
      eventIndex = 0;
      manualLockTime = null;
      lastWindowStartSlot = -1;
      lastWindowFilterSig = '';
      lastRenderedStatsSig = '';
      lastClockText = '';
      lastSyncedTime = -1;
      lastFutureBoundary = -2;
      lastNowStepIdx = -2;
      windowFeedItems = [];
      lastNearestIdx = -1;
      activeWindowPids = new Set();
      activeWindowCounts = new Map();
      dotElMap = new Map();
      clearFilters();
      $('decisions-view').scrollTop = 0;
    },
    openAgent,
  };
}
