// ============================================================================
// Innovation Communities V7 — Shared Formatters & Auto-Scrolling Agent Card
// Harmonized MineScope Ice-Blue/Steel-Navy palette + Live Current Chat banner
// + Smooth automatic scroll syncing directly to the 24-hour time horizon.
// ============================================================================

export const SC_COLORS = ['#df957e', '#dbbb72', '#bfc79b'];
export const SC_SHORT_TITLES = ['Today', 'Open Ben-Gurion', 'Connected Mixed-Use'];

export const DEFAULT_ARCHETYPES = [
  { id: 'bgu_student', groupLabel: 'BGU students', label: 'BGU Student', short: 'Stu', color: '#74c2ee' },
  { id: 'bgu_faculty', groupLabel: 'BGU faculty & staff', label: 'BGU Faculty', short: 'Fac', color: '#a893e6' },
  { id: 'gavyam_worker', groupLabel: 'Gav-Yam tech', label: 'Gav-Yam Tech', short: 'Gav', color: '#e9bb63' },
  { id: 'soroka_staff', groupLabel: 'Soroka staff', label: 'Soroka Staff', short: 'Sor', color: '#64b0d6' },
  { id: 'soroka_visitor', groupLabel: 'Soroka visitors', label: 'Soroka Visitor', short: 'Vis', color: '#e08063' },
  { id: 'district_resident', groupLabel: 'Residents', label: 'Resident', short: 'Res', color: '#95a4f0' },
];

export const ORIGINS = [
  { id: 'center_israel_train', label: 'Rail · Center', mini: 'Rail', color: '#e08063' },
  { id: 'greater_beersheba_commuter', label: 'Car · Metro', mini: 'Metro', color: '#e9bb63' },
  { id: 'adjacent_neighborhood_b', label: 'Neighb. B', mini: 'NB', color: '#95a4f0' },
  { id: 'district_live_work', label: 'Live-Work', mini: 'Local', color: '#74c2ee' },
];

export function resolveArchetypes(bundleArchetypes) {
  const src = Array.isArray(bundleArchetypes) && bundleArchetypes.length ? bundleArchetypes : DEFAULT_ARCHETYPES;
  return src.map((a, idx) => {
    const def = DEFAULT_ARCHETYPES[idx] || DEFAULT_ARCHETYPES[0];
    return { ...def, ...a, color: def.color };
  });
}

export const DEFAULT_TEMPLATES = [
  'pick_route',
  'pick_destination',
  'stop_or_continue',
  'social_encounter',
  'barrier_crossing',
  'evening_stay_or_commute',
];

export const TPL_LABELS = {
  pick_route: 'Route',
  pick_destination: 'Destination',
  stop_or_continue: 'Stop / Go',
  social_encounter: 'Chat',
  barrier_crossing: 'Crossing',
  evening_stay_or_commute: 'Evening',
};

export const SEASON_TEMPS = {
  summer: { base: 28.6, amp: 8.9, min: 19.5, max: 37.8, peakLabel: '37°' },
  spring: { base: 20.4, amp: 6.4, min: 13.5, max: 27.2, peakLabel: '26°' },
  winter: { base: 13.4, amp: 5.0, min: 8.0, max: 18.8, peakLabel: '18°' },
};

export function beerShevaTemp(bundle, tSec, season = 'summer') {
  const h = ((tSec / 3600) % 24 + 24) % 24;
  const offset = Number(bundle?.seasons?.[season]?.temp_offset_c ?? (season === 'spring' ? -10.5 : season === 'winter' ? -18.5 : 0));
  if (bundle?.weather && bundle.weather.length >= 24) {
    const i = Math.floor(h) % 24;
    const n = (i + 1) % 24;
    const f = h - Math.floor(h);
    const summerT = bundle.weather[i].temp_c + (bundle.weather[n].temp_c - bundle.weather[i].temp_c) * f;
    return summerT + offset;
  }
  const cfg = SEASON_TEMPS[season] || SEASON_TEMPS.summer;
  return Math.max(cfg.min, Math.min(cfg.max, cfg.base + cfg.amp * Math.sin(((h - 8.2) * Math.PI) / 12)));
}

export function fmtClock(tSec) {
  const m = Math.floor(Math.max(0, Math.min(86399, Number(tSec || 0))) / 60);
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
}

export function fmtInt(n) {
  return Math.round(Number(n || 0)).toLocaleString('en-US');
}

export function esc(s) {
  return String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

export function fmtOpt(s) {
  return String(s || '').replace(/_/g, ' ').replace(/\b\w/g, m => m.toUpperCase());
}

export function fmtScaleValue(scale) {
  const n = Number(scale || 1);
  return Math.abs(n - Math.round(n)) < 0.05 ? String(Math.round(n)) : n.toFixed(1);
}

export function conciseQuestion(tpl, rawQ) {
  const q = String(rawQ || '').trim();
  if (!q) return 'Decision';
  let m;
  if (tpl === 'pick_destination' && (m = q.match(/^Planning an?\s+(.+?)\s+trip\b/i))) {
    return `Where to for ${m[1].toLowerCase()}?`;
  }
  if (tpl === 'pick_route' && (m = q.match(/route for an?\s+(.+?)\s*\(([^)]+)\)/i))) {
    const urg = /high|urgent/i.test(m[2]) ? ' (urgent)' : '';
    return `Route for ${m[1].toLowerCase()}${urg}?`;
  }
  if (tpl === 'stop_or_continue' && (m = q.match(/^Passing an?\s+(.+?)\s+while\s+(.+?)\./i))) {
    const place = m[1].replace(/\bmixed-use\s+/gi, '').replace(/\bshaded\s+shaded\b/gi, 'shaded').trim();
    const cond = /hot|heat/i.test(m[2]) ? ' (hot)' : '';
    return `Passing ${place}${cond} — stop?`;
  }
  if (tpl === 'social_encounter' && (m = q.match(/with an?\s+(.+?)\s*\(([^)]+)\)\s+in an?\s+(.+?)\./i))) {
    const who = m[1]
      .replace(/Medical Staff/i, 'Staff')
      .replace(/Faculty & Staff/i, 'Faculty')
      .replace(/Tech Worker/i, 'Tech')
      .trim();
    const rel = /cross/i.test(m[2]) ? 'cross' : 'same';
    const where = /promenade|plaza/i.test(m[3]) ? 'promenade' : /cafe|hub|infill/i.test(m[3]) ? 'hub' : 'street';
    return `Met ${who} (${rel}) · ${where}`;
  }
  if (tpl === 'barrier_crossing' && (m = q.match(/^Blocked at\s+(.+?)\s*\(([^,)]+)/i))) {
    const gate = m[1].charAt(0).toUpperCase() + m[1].slice(1);
    const wait = m[2].replace(/\bmin\b/gi, 'm').trim();
    return `${gate} (${wait}) — cross?`;
  }
  if (tpl === 'evening_stay_or_commute') {
    return 'End of workday — head home or stay?';
  }
  return q.length > 56 ? `${q.slice(0, 55).trimEnd()}…` : q;
}

export function conciseOption(rawLbl) {
  let s = String(rawLbl || '').trim();
  s = s.replace(/^Stop & chat\s*\([^)]+\)$/i, 'Stop & chat');
  s = s.replace(/^Detour to other crossing\s*\(([^)]+)\)$/i, (_, d) => `Detour (${d.replace(/\s*detour/i, '').trim()})`);
  s = s.replace(/^Stay on this side$/i, 'Stay this side');
  s = s.replace(/^Brief pause at\s+.+$/i, 'Brief pause');
  s = s.replace(/^Enter\s+mixed-use\s+/i, 'Enter ');
  s = s.replace(/\bmixed-use\s+/gi, '');
  s = s.replace(/\s*\(mixed-use hub\)/gi, '');
  s = s.replace(/\bLocal supermarket \/ shop errand\b/i, 'Local shop errand');
  s = s.replace(/\blonger walk\b/gi, 'far');
  s = s.replace(/\bpartial shade\b/gi, 'part shade');
  s = s.replace(/\bhigh shade\b/gi, 'shaded');
  s = s.replace(/\blow shade\b/gi, 'exposed');
  s = s.replace(/\bbarrier delay\b/gi, 'delay');
  s = s.replace(/\bgate delay\b/gi, 'gate');
  s = s.replace(/\b(\d+)\s*min\b/gi, '$1m');
  s = s.replace(/\bshaded\s+shaded\b/gi, 'shaded');
  return s;
}

export function getChosenInfo(cat, chosenIdx) {
  const opts = cat?.options || [];
  const labels = cat?.option_labels || opts;
  const rawOpt = String(opts[chosenIdx] ?? '');
  const fullLbl = Array.isArray(labels)
    ? labels[chosenIdx] || fmtOpt(rawOpt)
    : labels[rawOpt] || fmtOpt(rawOpt);
  return { rawOpt, label: conciseOption(fullLbl) || fmtOpt(rawOpt) || 'Active' };
}

export function buildProbRowsHtml(cat, chosenIdx, alternativesOnly = false) {
  const opts = cat?.options || [];
  const labels = cat?.option_labels || opts;
  const probs = cat?.probabilities || [];

  const rows = opts
    .map((opt, oi) => {
      const fullLbl = Array.isArray(labels) ? labels[oi] || fmtOpt(opt) : labels[opt] || fmtOpt(opt);
      return {
        fullLbl,
        lbl: conciseOption(fullLbl),
        p: Number(probs[oi] ?? 0),
        isChosen: oi === chosenIdx,
      };
    })
    .filter(row => !alternativesOnly || !row.isChosen)
    .sort((a, b) => b.p - a.p);

  return rows
    .map(r => {
      const pct = Math.max(0, Math.min(100, r.p * 100));
      return `<div class="cs-pr ${r.isChosen ? 'chosen' : ''}">
        <span class="cs-pl" title="${esc(r.fullLbl)}">${r.isChosen ? '▸ ' : ''}${esc(r.lbl)}</span>
        ${r.isChosen ? '<span class="cs-samp">sampled</span>' : ''}
        <div class="cs-pt"><div class="cs-pf" style="width:${pct.toFixed(1)}%"></div></div>
        <span class="cs-pp">${pct.toFixed(0)}%</span>
      </div>`;
    })
    .join('');
}

export function createAgentCardController({
  bundle,
  state,
  onJumpToStep,
  onCenterTracked,
  onCloseTracked,
  onCardMoved,
}) {
  const $ = id => document.getElementById(id);
  const archetypes = resolveArchetypes(bundle.archetypes);
  const templates = bundle.templates || DEFAULT_TEMPLATES;

  const cardEl = $('agent-card');
  const headEl = $('ac-head');
  const scrollEl = $('ac-scroll');
  const liveBannerEl = $('ac-live-banner');
  let lastBannerSig = '';
  let scrollAnimRaf = 0;

  function cancelScrollAnim() {
    if (scrollAnimRaf) {
      cancelAnimationFrame(scrollAnimRaf);
      scrollAnimRaf = 0;
    }
  }
  scrollEl.addEventListener('wheel', cancelScrollAnim, { passive: true });
  scrollEl.addEventListener('pointerdown', cancelScrollAnim, { passive: true });

  function getAgentConv(sc, pid) {
    const real = (sc.agent_conversations && sc.agent_conversations[String(pid)]) || [];
    if (real.length) return real;
    if (state.trackedPid === Number(pid) && state.trackedFallbackStep) return [state.trackedFallbackStep];
    return [];
  }

  function getCardBounds() {
    const vw = Math.max(320, window.innerWidth);
    const vh = Math.max(320, window.innerHeight);
    const w = Math.min(304, Math.max(240, vw - 24));
    const h = Math.min(392, cardEl.offsetHeight || 368);
    const headerRect = document.getElementById('top-pill')?.getBoundingClientRect();
    const dockRect = document.getElementById('bottom-pill')?.getBoundingClientRect();
    const headerBottom = headerRect && headerRect.height > 0 ? headerRect.bottom : 60;
    const dockTop = dockRect && dockRect.top > 0 ? dockRect.top : vh;
    return { vw, vh, w, h, headerBottom, dockTop };
  }

  function applyCardPos(x, y) {
    const { vw, w, h, headerBottom, dockTop } = getCardBounds();
    const margin = 12;
    const cx = Math.max(margin, Math.min(vw - w - margin, Math.round(x)));
    const minY = headerBottom + 8;
    const maxY = Math.max(minY, dockTop - h - 10);
    const cy = Math.max(minY, Math.min(maxY, Math.round(y)));
    state.cardPos = { x: cx, y: cy };
    cardEl.style.left = `${cx}px`;
    cardEl.style.top = `${cy}px`;
  }

  function chooseOpenCardSpot() {
    const { vw, w, h, headerBottom, dockTop } = getCardBounds();
    const rightRail = document.getElementById('right-rail');
    const rightRailRect = rightRail && !rightRail.hidden ? rightRail.getBoundingClientRect() : null;
    const outer = rightRailRect && rightRailRect.width > 0
      ? Math.max(12, Math.round(vw - rightRailRect.right))
      : Math.max(12, Math.min(26, Math.round(vw * 0.0155)));

    // Anchor cleanly along the far-right margin so the center 3D district stays unobstructed.
    const xRight = vw - w - outer;
    const minY = headerBottom + 10;
    const maxY = Math.max(minY, dockTop - h - 12);

    if (vw > 760) {
      let railCardsBottom = minY;
      for (const id of ['right-card', 'agent-legend']) {
        const el = document.getElementById(id);
        if (!el || el.hidden || el.closest('[hidden]')) continue;
        if (rightRail && !rightRail.contains(el)) continue;
        const r = el.getBoundingClientRect();
        if (r.height > 0) railCardsBottom = Math.max(railCardsBottom, r.bottom);
      }
      const belowRailY = railCardsBottom + 12;
      if (belowRailY <= maxY) {
        applyCardPos(xRight, belowRailY);
        return;
      }
      if (rightRailRect && rightRailRect.left - w - 12 >= 240) {
        const xBesideRail = rightRailRect.left - w - 12;
        const yMid = Math.max(minY, Math.min(maxY, Math.round((minY + maxY) * 0.5)));
        applyCardPos(xBesideRail, yMid);
        return;
      }
      applyCardPos(xRight, maxY);
      return;
    }

    const scenRect = document.getElementById('scenario-panel')?.getBoundingClientRect();
    const mobileTop = scenRect && scenRect.height > 0 ? scenRect.bottom + 8 : minY;
    applyCardPos(xRight, Math.min(maxY, mobileTop));
  }

  function scrollStepIntoView(card, instant = false) {
    if (!card || !scrollEl) return;
    cancelScrollAnim();
    const maxScroll = Math.max(0, scrollEl.scrollHeight - scrollEl.clientHeight);
    const targetTop = Math.max(
      0,
      Math.min(maxScroll, Math.round(card.offsetTop - Math.max(0, (scrollEl.clientHeight - card.offsetHeight) * 0.42))),
    );
    const startTop = scrollEl.scrollTop;
    const delta = targetTop - startTop;
    if (instant || Math.abs(delta) < 2) {
      scrollEl.scrollTop = targetTop;
      return;
    }
    const duration = 220;
    const t0 = performance.now();
    const step = now => {
      const p = Math.min(1, (now - t0) / duration);
      const eased = 1 - (1 - p) * (1 - p) * (1 - p);
      scrollEl.scrollTop = Math.round(startTop + delta * eased);
      if (p < 1) {
        scrollAnimRaf = requestAnimationFrame(step);
      } else {
        scrollEl.scrollTop = targetTop;
        scrollAnimRaf = 0;
      }
    };
    scrollAnimRaf = requestAnimationFrame(step);
  }

  function updateLiveBanner(conv, activeIdx, catalog) {
    if (!liveBannerEl) return;
    if (!conv.length) {
      if (lastBannerSig !== 'HIDDEN') {
        liveBannerEl.hidden = true;
        lastBannerSig = 'HIDDEN';
      }
      return;
    }

    // Check if state.time is near (±120s) a social_encounter where the agent stopped or greeted
    let nearChat = null;
    let nearChatDist = 121;
    for (let i = 0; i < conv.length; i++) {
      const stp = conv[i];
      const dt = Math.abs(stp[0] - state.time);
      if (dt > 120) continue;
      const cat = catalog[stp[4]] || {};
      const tpl = cat.template || templates[stp[1]] || '';
      if (tpl !== 'social_encounter') continue;
      const chosen = getChosenInfo(cat, stp[5]);
      const isPass = /pass_by|keep_walking|walk_past|ignore|skip/i.test(`${chosen.rawOpt} ${chosen.label}`);
      if (!isPass && dt < nearChatDist) {
        nearChatDist = dt;
        nearChat = { stp, cat, chosen };
      }
    }

    let isChat = false;
    let tag = '';
    let body = '';
    if (nearChat) {
      isChat = true;
      tag = 'Current chat';
      const who = conciseQuestion('social_encounter', nearChat.cat.question_text).replace(/\s*·\s*[^·]+$/, '');
      body = `${who} — ${nearChat.chosen.label}`;
    } else {
      const stp = conv[Math.max(0, Math.min(conv.length - 1, activeIdx))];
      const cat = catalog[stp[4]] || {};
      const tpl = cat.template || templates[stp[1]] || 'pick_route';
      const chosen = getChosenInfo(cat, stp[5]);
      tag = `${fmtClock(stp[0])} · ${TPL_LABELS[tpl] || tpl}`;
      body = chosen.label;
    }

    const sig = `${isChat ? '1' : '0'}|${tag}|${body}`;
    if (sig === lastBannerSig) return;
    lastBannerSig = sig;
    liveBannerEl.hidden = false;
    liveBannerEl.className = isChat ? 'ac-live is-chat' : 'ac-live';
    liveBannerEl.title = `${tag} · ${body}`;
    liveBannerEl.innerHTML = `<span class="ac-live-dot"></span><span class="ac-live-text"><span class="ac-live-tag">${esc(tag)}</span>${esc(body)}</span>`;
  }

  function renderContent() {
    const pid = state.trackedPid;
    if (pid === null) return;
    const sc = bundle.scenarios[state.scIdx];
    const rIdx = sc.agent_meta?.roles?.[pid] ?? 0;
    const oIdx = sc.agent_meta?.origins?.[pid] ?? 1;
    const arch = archetypes[rIdx] || archetypes[0];
    const orig = ORIGINS[oIdx] || ORIGINS[1];
    const feat = (sc.summary.featured_agents || []).find(f => Number(f.pid) === Number(pid));

    $('ac-dot').style.background = state.colorMode === 'origin' ? orig.color : arch.color;
    $('ac-title').textContent = feat ? feat.name : `Agent #${pid} · ${arch.label}`;
    $('ac-sub').innerHTML = `
      <span class="orig-pill" style="background:${orig.color}24;color:${orig.color};border:1px solid ${orig.color}55">${esc(orig.label)}</span>
      <span>${esc(arch.label)} · #${pid}</span>
    `;

    const conv = getAgentConv(sc, pid);
    const catalog = sc.decision_catalog || [];
    const scEng = sc.summary.h2o?.engine || bundle.meta.engine;
    cancelScrollAnim();
    scrollEl.replaceChildren();
    lastBannerSig = '';

    if (!conv.length) {
      $('ac-step-info').innerHTML = 'No logged decisions';
      updateLiveBanner([], 0, catalog);
      scrollEl.innerHTML =
        '<div style="padding:14px;text-align:center;color:var(--muted);font-size:11px">Routine movement without decision prompts.</div>';
      return;
    }

    conv.forEach((step, idx) => {
      const [t, tplIdx, , , catIdx, chosenIdx, cachedFlag] = step;
      const cat = catalog[catIdx] || {};
      const tpl = cat.template || templates[tplIdx] || 'pick_route';
      const cached = Boolean(cachedFlag);
      const probHtml = buildProbRowsHtml(cat, chosenIdx);

      const srcBadge = cached
        ? '<span class="cs-src cached">Cached</span>'
        : scEng === 'mock'
          ? '<span class="cs-src cached" style="color:var(--gold)">Mock</span>'
          : `<span class="cs-src live">Live${cat.latency_ms ? ` ${Number(cat.latency_ms).toFixed(0)}ms` : ''}</span>`;

      const el = document.createElement('div');
      el.className = 'c-step';
      el.innerHTML = `
        <div class="cs-top">
          <div class="cs-l"><span class="cs-t">${fmtClock(t)}</span><span class="cs-tpl t-${esc(tpl)}">${esc(TPL_LABELS[tpl] || tpl)}</span><span class="cs-now">NOW</span></div>
          ${srcBadge}
        </div>
        <div class="cs-q" title="${esc(cat.question_text || '')}">${esc(conciseQuestion(tpl, cat.question_text))}</div>
        <div class="cs-probs">${probHtml}</div>
      `;
      el.addEventListener('click', () => jumpToStep(idx));
      scrollEl.appendChild(el);
    });
    syncActiveStep(true, true);
  }

  function syncActiveStep(force = false, instant = false) {
    if (state.trackedPid === null) return;
    const sc = bundle.scenarios[state.scIdx];
    const conv = getAgentConv(sc, state.trackedPid);
    const catalog = sc.decision_catalog || [];
    if (!conv.length) {
      updateLiveBanner([], 0, catalog);
      return;
    }
    let active = 0;
    for (let i = 0; i < conv.length; i++) {
      if (conv[i][0] <= state.time + 15) active = i;
      else break;
    }
    // Keep an explicitly selected event at its timestamp, including simultaneous decisions.
    if (conv[state.activeStepIdx]?.[0] === state.time) active = state.activeStepIdx;
    const changed = active !== state.activeStepIdx || force;
    if (changed) {
      state.activeStepIdx = active;
      $('ac-step-info').innerHTML = `Step <strong>${active + 1} / ${conv.length}</strong> · ${fmtClock(conv[active][0])}`;
      const cards = scrollEl.querySelectorAll('.c-step');
      cards.forEach((c, i) => {
        c.classList.toggle('active', i === active);
        c.classList.toggle('future', i > active);
      });
      if (cards[active]) {
        scrollStepIntoView(cards[active], Boolean(instant || force));
      }
    } else if (instant && scrollAnimRaf) {
      const cards = scrollEl.querySelectorAll('.c-step');
      if (cards[active]) scrollStepIntoView(cards[active], true);
    }
    updateLiveBanner(conv, active, catalog);
  }

  function jumpToStep(idx) {
    const sc = bundle.scenarios[state.scIdx];
    const conv = getAgentConv(sc, state.trackedPid);
    if (!conv.length) return;
    const clamped = Math.max(0, Math.min(conv.length - 1, idx));
    const stp = conv[clamped];
    state.activeStepIdx = clamped;
    const cards = scrollEl.querySelectorAll('.c-step');
    cards.forEach((c, i) => {
      c.classList.toggle('active', i === clamped);
      c.classList.toggle('future', i > clamped);
    });
    if (cards[clamped]) scrollStepIntoView(cards[clamped], false);
    $('ac-step-info').innerHTML = `Step <strong>${clamped + 1} / ${conv.length}</strong> · ${fmtClock(stp[0])}`;
    updateLiveBanner(conv, clamped, sc.decision_catalog || []);
    onJumpToStep?.(stp, clamped);
  }

  // Smooth Pointer Dragging on Header Grip
  let dragging = false;
  let offX = 0;
  let offY = 0;
  headEl.addEventListener('pointerdown', e => {
    if (e.target.closest('button')) return;
    dragging = true;
    const rect = cardEl.getBoundingClientRect();
    offX = e.clientX - rect.left;
    offY = e.clientY - rect.top;
    headEl.setPointerCapture(e.pointerId);
  });
  headEl.addEventListener('pointermove', e => {
    if (!dragging) return;
    applyCardPos(e.clientX - offX, e.clientY - offY);
    onCardMoved?.();
  });
  headEl.addEventListener('pointerup', () => { dragging = false; });
  headEl.addEventListener('pointercancel', () => { dragging = false; });

  $('ac-close').onclick = () => onCloseTracked?.();
  $('ac-center').onclick = () => onCenterTracked?.();
  $('ac-prev').onclick = () => jumpToStep(state.activeStepIdx - 1);
  $('ac-next').onclick = () => jumpToStep(state.activeStepIdx + 1);

  return {
    getAgentConv,
    applyCardPos,
    chooseOpenCardSpot,
    renderContent,
    syncActiveStep,
    jumpToStep,
    setVisible(vis) {
      if (!vis) cancelScrollAnim();
      cardEl.hidden = !vis;
    },
    getRect() {
      return cardEl.getBoundingClientRect();
    },
    isHidden() {
      return cardEl.hidden;
    },
  };
}
