// ============================================================================
// Innovation Communities V7 — High-DPI 60fps 2D Architectural HUD Overlay
// Renders compact landmark labels (zero dots), optional
// non-circular POI/gate/portal glyphs (OFF by default), and the luminous 60fps
// leader wire linking the stationary draggable #agent-card to the 3D agent.
// ============================================================================

import { ORIGINS, resolveArchetypes } from './agentCard.js';

function rRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function nearestCardAnchor(rect, tx, ty) {
  const pad = 16;
  const cx = Math.max(rect.left + pad, Math.min(rect.right - pad, tx));
  const cy = Math.max(rect.top + pad, Math.min(rect.bottom - pad, ty));
  const dx = tx < rect.left ? rect.left - tx : tx > rect.right ? tx - rect.right : 0;
  const dy = ty < rect.top ? rect.top - ty : ty > rect.bottom ? ty - rect.bottom : 0;
  if (dx > 0 || dy > 0) {
    if (dx >= dy) return { x: tx < rect.left ? rect.left : rect.right, y: cy };
    return { x: cx, y: ty < rect.top ? rect.top : rect.bottom };
  }
  const dL = Math.abs(tx - rect.left);
  const dR = Math.abs(rect.right - tx);
  const dT = Math.abs(ty - rect.top);
  const dB = Math.abs(rect.bottom - ty);
  const m = Math.min(dL, dR, dT, dB);
  if (m === dL) return { x: rect.left, y: cy };
  if (m === dR) return { x: rect.right, y: cy };
  if (m === dT) return { x: cx, y: rect.top };
  return { x: cx, y: rect.bottom };
}

export function createOverlayController({ canvas, bundle, state, scene, agentCard }) {
  const ctx = canvas.getContext('2d');
  const coordScale = bundle.meta?.coord_scale || 10;
  const invScale = 1 / coordScale;
  const archetypes = resolveArchetypes(bundle.archetypes);

  let viewW = Math.max(320, window.innerWidth);
  let viewH = Math.max(320, window.innerHeight);
  let dpr = Math.min(window.devicePixelRatio || 1, 2);
  const key = document.getElementById('map-key');
  const bar = document.getElementById('scale-bar');
  const arrow = document.getElementById('north-arrow');
  const overviewIds = new Set(['lm_bgu_campus', 'lm_soroka', 'lm_train_station','lm_s3_north_hub']);
  const landmarkLists = bundle.scenarios.map((scenario, index) => {
    const campus = scene.city.scenarioGroups[index]?.campus;
    const landmarks = scenario.landmarks || [];
    if (!campus) return landmarks;
    return [
      {id:'lm_s3_north_hub', label:'North Campus', x:1006, y:1342},
      {id:'lm_forum', label:'Forum', x:campus.forum[0], y:campus.forum[1]},
      ...landmarks.filter(lm => lm.id !== 'lm_s3_north_hub'),
    ];
  });
  let lastDrawnPois = [];
  let lastWirePt = null;

  function resize() {
    viewW = Math.max(320, window.innerWidth);
    viewH = Math.max(320, window.innerHeight);
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(viewW * dpr);
    canvas.height = Math.round(viewH * dpr);
  }
  resize();

  function clear() {
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, viewW, viewH);
    lastDrawnPois = [];
    lastWirePt = null;
  }

  function draw(framePayload = null, now = performance.now()) {
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, viewW, viewH);
    lastDrawnPois = [];
    lastWirePt = null;

    if (state.topView !== 'map') return;

    const sc = bundle.scenarios[state.scIdx];
    if (!sc) return;

    const keyBounds = key.getBoundingClientRect();
    const scale = scene.getMapKey(keyBounds.bottom - 5);
    if (scale) {
      arrow.style.transform = `rotate(${scale.bearing}rad)`;
      bar.textContent = scale.meters >= 1000 ? `${scale.meters / 1000} km` : `${scale.meters} m`;
      bar.style.width = scale.pixels.toFixed(1) + 'px';
    }

    ctx.save();
    ctx.globalAlpha = state.environmentOpacity;
    // 1. Optional Non-Circular POI, Active Gate & Portal Glyphs (HIDDEN BY DEFAULT!)
    if (state.environmentOpacity > 0 && state.layers.pois) {
      // Stay spots / POIs: crisp tiny upward triangle (▲, ~4.5px) in warm gold
      for (const sp of sc.stay_points || []) {
        const pt = scene.projectXY(sp[0] * invScale, sp[1] * invScale, 2.5);
        if (!pt || !pt.visible || pt.x < 8 || pt.x > viewW - 8 || pt.y < 8 || pt.y > viewH - 8) continue;
        lastDrawnPois.push({
          sx: pt.x,
          sy: pt.y,
          label: sp[9] || 'Venue',
          dwell: Math.round(Number(sp[2] || 0)),
          meetings: Number(sp[3] || 0),
        });
        const r = 4.6;
        ctx.beginPath();
        ctx.moveTo(pt.x, pt.y - r);
        ctx.lineTo(pt.x + r * 0.88, pt.y + r * 0.72);
        ctx.lineTo(pt.x - r * 0.88, pt.y + r * 0.72);
        ctx.closePath();
        ctx.fillStyle = 'rgba(233, 187, 99, 0.90)';
        ctx.fill();
        ctx.strokeStyle = 'rgba(11, 20, 34, 0.92)';
        ctx.lineWidth = 1.0;
        ctx.stroke();
      }

      // Active access gates: tiny rotated diamond + crossbar (◆)
      for (const gt of sc.gates || []) {
        if (!(gt[2] > 0)) continue;
        const pt = scene.projectXY(gt[0], gt[1], 2.5);
        if (!pt || !pt.visible || pt.x < 8 || pt.x > viewW - 8 || pt.y < 8 || pt.y > viewH - 8) continue;
        const d = 3.8;
        ctx.beginPath();
        ctx.moveTo(pt.x, pt.y - d);
        ctx.lineTo(pt.x + d, pt.y);
        ctx.lineTo(pt.x, pt.y + d);
        ctx.lineTo(pt.x - d, pt.y);
        ctx.closePath();
        ctx.fillStyle = 'rgba(224, 128, 99, 0.88)';
        ctx.fill();
        ctx.strokeStyle = 'rgba(11, 20, 34, 0.92)';
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(pt.x - d - 1.6, pt.y);
        ctx.lineTo(pt.x + d + 1.6, pt.y);
        ctx.strokeStyle = 'rgba(244, 164, 141, 0.90)';
        ctx.lineWidth = 1.1;
        ctx.stroke();
      }

      // Commuter portals: tiny hollow triangle (△) in MineScope-harmonized origin color
      for (const p of sc.portals || []) {
        const pt = scene.projectXY(p.x, p.y, 4.0);
        if (!pt || !pt.visible || pt.x < 10 || pt.x > viewW - 10 || pt.y < 10 || pt.y > viewH - 10) continue;
        const pCol =
          p.origin_bucket === 'center_israel_train'
            ? '#e08063'
            : p.origin_bucket === 'greater_beersheba_commuter'
              ? '#e9bb63'
              : '#95a4f0';
        const r = 5.1;
        ctx.beginPath();
        ctx.moveTo(pt.x, pt.y - r);
        ctx.lineTo(pt.x + r * 0.9, pt.y + r * 0.72);
        ctx.lineTo(pt.x - r * 0.9, pt.y + r * 0.72);
        ctx.closePath();
        ctx.fillStyle = 'rgba(16, 32, 48, 0.78)';
        ctx.fill();
        ctx.strokeStyle = pCol;
        ctx.lineWidth = 1.65;
        ctx.stroke();
      }
    }

    // 2. Compact landmark labels (no dots, clipped clear of all HUD cards)
    if (state.environmentOpacity > 0 && state.layers.landmarks) {
      const hudRects = [];
      const layerPanel = document.getElementById('layer-panel');
      const rightRail = document.getElementById('right-rail');
      const rightRailRect = rightRail && !rightRail.hidden ? rightRail.getBoundingClientRect() : null;
      for (const hid of ['scenario-panel', 'layer-panel', 'agent-legend', 'right-card', 'top-pill', 'bottom-pill', 'agent-card', 'map-key']) {
        const el = document.getElementById(hid);
        if (!el || el.hidden || el.closest('[hidden]')) continue;
        // On mobile, #agent-legend is docked inside #layer-panel, which is already avoided as a whole.
        if (hid === 'agent-legend' && layerPanel && layerPanel.contains(el)) continue;
        const r = el.getBoundingClientRect();
        let l = r.left;
        let right = r.right;
        let t = r.top;
        let b = r.bottom;
        if (rightRailRect && rightRail.contains(el)) {
          l = Math.max(l, rightRailRect.left);
          right = Math.min(right, rightRailRect.right);
          t = Math.max(t, rightRailRect.top);
          b = Math.min(b, rightRailRect.bottom);
        }
        if (right - l > 0 && b - t > 0) {
          hudRects.push({ l: l - 6, r: right + 6, t: t - 6, b: b + 6 });
        }
      }
      const hitsHud = (bx, by, tw, th) =>
        hudRects.some(h => bx < h.r && bx + tw > h.l && by < h.b && by + th > h.t);

      const placed = [];
      const collides = (x, y, w, h) =>
        placed.some(b => Math.abs(b.x - x) < (b.w + w) * 0.56 && Math.abs(b.y - y) < (b.h + h) * 0.72);
      ctx.font = `600 12px ${getComputedStyle(document.body).fontFamily}`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';

      const overview = state.activePreset === 'district' && scene.controls.getDistance() > 780;
      for (const lm of landmarkLists[state.scIdx]) {
        if (overview && !overviewIds.has(lm.id)) continue;
        const pt = scene.projectXY(lm.x, lm.y, 6);
        if (!pt.visible) continue;
        const tw = Math.ceil(ctx.measureText(lm.label).width) + 18;
        const th = 24;
        const bx = Math.round(pt.x - tw / 2);
        const by = Math.round(pt.y - th - 26);
        const cy = by + th / 2;
        if (bx < 8 || bx + tw > viewW - 8 || by < 8 || by + th > viewH || hitsHud(bx, by, tw, th) || collides(pt.x, cy, tw, th)) continue;
        placed.push({ x: pt.x, y: cy, w: tw, h: th });
        ctx.save();
        ctx.strokeStyle = '#29333b';
        ctx.lineWidth = 2.5;
        ctx.beginPath();
        ctx.moveTo(pt.x, by + th);
        ctx.lineTo(pt.x, pt.y);
        ctx.stroke();
        ctx.lineWidth = 1;
        ctx.strokeStyle = '#f5f2e9';
        ctx.stroke();
        ctx.fillStyle = '#dddace';
        ctx.fillRect(pt.x - 2, pt.y - 2, 4, 4);
        ctx.shadowColor = 'rgba(12,24,34,0.26)';
        ctx.shadowBlur = 4;
        ctx.shadowOffsetY = 1;
        ctx.fillStyle = 'rgba(48,48,44,.88)';
        rRect(ctx, bx, by, tw, th, 10);
        ctx.fill();
        ctx.shadowBlur = 0;
        ctx.strokeStyle = 'rgba(225,222,206,.55)';
        ctx.stroke();
        ctx.fillStyle = '#faf8ef';
        ctx.fillText(lm.label, pt.x, cy + 0.5);
        ctx.restore();
      }
    }

    ctx.restore();

    // 3. 60fps Luminous Leader Wire from Stationary Draggable Card -> Tracked 3D Agent
    if (state.trackedPid !== null && !agentCard.isHidden()) {
      let ax;
      let ay;
      const rIdx = sc.agent_meta?.roles?.[state.trackedPid] ?? 0;
      const oIdx = sc.agent_meta?.origins?.[state.trackedPid] ?? 1;
      const wireCol =
        state.colorMode === 'origin'
          ? (ORIGINS[oIdx] || ORIGINS[3]).color
          : (archetypes[rIdx] || archetypes[0]).color || '#74c2ee';

      const sPt = framePayload?.trackedScreenPt || scene.getRenderStats?.()?.trackedScreenPt;
      if (
        sPt &&
        Number.isFinite(sPt.x) &&
        Number.isFinite(sPt.y) &&
        sPt.x > -400 &&
        sPt.x < viewW + 400 &&
        sPt.y > -400 &&
        sPt.y < viewH + 400
      ) {
        ax = sPt.x;
        ay = sPt.y;
      } else {
        const conv = agentCard.getAgentConv(sc, state.trackedPid);
        if (conv.length) {
          const stp = conv[Math.min(conv.length - 1, Math.max(0, state.activeStepIdx))];
          const proj = scene.projectXY(stp[2] * invScale, stp[3] * invScale, 4.0);
          if (proj && Number.isFinite(proj.x) && Number.isFinite(proj.y)) {
            ax = proj.x;
            ay = proj.y;
          }
        }
      }

      if (ax !== undefined && ay !== undefined) {
        lastWirePt = { x: Math.round(ax), y: Math.round(ay) };
        const cardRect = agentCard.getRect();
        const anchor = nearestCardAnchor(cardRect, ax, ay);

        ctx.save();
        // Luminous outer wire halo
        ctx.beginPath();
        ctx.moveTo(anchor.x, anchor.y);
        ctx.lineTo(ax, ay);
        ctx.strokeStyle = wireCol;
        ctx.globalAlpha = 0.26;
        ctx.lineWidth = 5.2;
        ctx.lineCap = 'round';
        ctx.stroke();

        // Crisp 1.6px architectural wire
        ctx.beginPath();
        ctx.moveTo(anchor.x, anchor.y);
        ctx.lineTo(ax, ay);
        ctx.strokeStyle = wireCol;
        ctx.globalAlpha = 0.95;
        ctx.lineWidth = 1.6;
        ctx.stroke();

        // Anchor dot on card edge
        ctx.beginPath();
        ctx.arc(anchor.x, anchor.y, 4.0, 0, Math.PI * 2);
        ctx.fillStyle = wireCol;
        ctx.fill();
        ctx.strokeStyle = '#0b1422';
        ctx.lineWidth = 1.5;
        ctx.stroke();

        // Concentric pulsing target ring around moving 3D agent
        const pulse = 11 + Math.sin(now * 0.007) * 2.8;
        ctx.beginPath();
        ctx.arc(ax, ay, pulse, 0, Math.PI * 2);
        ctx.strokeStyle = wireCol;
        ctx.globalAlpha = 0.88;
        ctx.lineWidth = 1.8;
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(ax, ay, 4.6, 0, Math.PI * 2);
        ctx.fillStyle = '#ffffff';
        ctx.globalAlpha = 1;
        ctx.fill();
        ctx.strokeStyle = wireCol;
        ctx.lineWidth = 2.0;
        ctx.stroke();
        ctx.restore();
      }

      // Always keep active step & live chat banner synced to current simulation time
      agentCard.syncActiveStep(false, false);
    }
  }

  function hitTestPoi(clientX, clientY) {
    if (!state.layers.pois || !lastDrawnPois.length) return null;
    let best = null;
    let bestD2 = 121;
    for (let i = 0; i < lastDrawnPois.length; i++) {
      const p = lastDrawnPois[i];
      const d2 = (p.sx - clientX) ** 2 + (p.sy - clientY) ** 2;
      if (d2 < bestD2) {
        bestD2 = d2;
        best = p;
      }
    }
    return best;
  }

  return {
    resize,
    clear,
    draw,
    hitTestPoi,
    getDrawnPoiCount: () => lastDrawnPois.length,
    getLastWirePt: () => lastWirePt,
  };
}
