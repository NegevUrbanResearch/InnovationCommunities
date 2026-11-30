import * as THREE from 'three';
import { mergeGeometries } from 'three/examples/jsm/utils/BufferGeometryUtils.js';

const MAX_AGENTS = 4500;
const MAX_RIPPLES = 220;

/**
 * Builds a sleek standing architectural 3D pawn/pin geometry with baked vertical gradient
 * vertex colors + dark grounding collar so agents pop crisply on Satellite, Dark, and Slate.
 */
function buildAgentPawnGeometry() {
  const parts = [];

  // 1. Dark grounding base ring for instant contrast against sunlit sand or dark canvas
  const base = new THREE.CylinderGeometry(1.95, 2.2, 0.55, 10);
  base.translate(0, 0.275, 0);
  const baseColors = new Float32Array(base.attributes.position.count * 3);
  for (let i = 0; i < base.attributes.position.count; i++) {
    baseColors[i * 3] = 0.14;
    baseColors[i * 3 + 1] = 0.18;
    baseColors[i * 3 + 2] = 0.22;
  }
  base.setAttribute('color', new THREE.BufferAttribute(baseColors, 3));
  parts.push(base);

  // 2. Sculpted glowing vertical body pillar
  const body = new THREE.CylinderGeometry(1.25, 1.55, 4.0, 10);
  body.translate(0, 2.55, 0);
  const bodyPos = body.attributes.position;
  const bodyColors = new Float32Array(bodyPos.count * 3);
  for (let i = 0; i < bodyPos.count; i++) {
    const t = Math.max(0, Math.min(1, (bodyPos.getY(i) - 0.55) / 4.0));
    const shade = 0.72 + t * 0.34;
    bodyColors[i * 3] = shade;
    bodyColors[i * 3 + 1] = shade;
    bodyColors[i * 3 + 2] = shade;
  }
  body.setAttribute('color', new THREE.BufferAttribute(bodyColors, 3));
  parts.push(body);

  // 3. Bright luminous spherical crown cap (pops cleanly from both oblique 3D & 2D top-down)
  const cap = new THREE.SphereGeometry(1.62, 10, 8);
  cap.translate(0, 4.95, 0);
  const capPos = cap.attributes.position;
  const capColors = new Float32Array(capPos.count * 3);
  for (let i = 0; i < capPos.count; i++) {
    const t = Math.max(0, Math.min(1, (capPos.getY(i) - 3.33) / 3.24));
    const shade = 0.96 + t * 0.28;
    capColors[i * 3] = shade;
    capColors[i * 3 + 1] = shade;
    capColors[i * 3 + 2] = shade;
  }
  cap.setAttribute('color', new THREE.BufferAttribute(capColors, 3));
  parts.push(cap);

  const merged = mergeGeometries(parts, false);
  for (const p of parts) p.dispose();
  return merged;
}

export class AgentSystem {
  constructor(scene, bundle, cityBuilder) {
    this.scene = scene;
    this.bundle = bundle;
    this.city = cityBuilder;

    const meta = bundle.meta;
    this.widthM = Number(meta.width_m || 2426.5);
    this.heightM = Number(meta.height_m || 1774.0);
    this.halfW = this.widthM * 0.5;
    this.halfH = this.heightM * 0.5;
    this.frameDt = Number(meta.frame_interval_s || 30);
    this.coordScale = Number(meta.coord_scale || 10);
    this.invScale = 1 / this.coordScale;

    this.archetypes = bundle.archetypes || [];
    this.origins = bundle.origin_buckets || [];

    // V7 MineScope-harmonized origin & role palettes (ZERO neon mint-green!)
    const MINESCOPE_ORIGIN_HEX = [
      '#e08063', // 0: Rail · Center (Warm Coral)
      '#e9bb63', // 1: Car/Bus · Metro (Warm Gold)
      '#95a4f0', // 2: Neighborhood B (Periwinkle)
      '#74c2ee', // 3: Live-Work Inside District (MineScope Ice-Sky Blue)
    ];
    const MINESCOPE_ROLE_HEX = [
      '#74c2ee', // 0: BGU Student (Ice-Sky Blue)
      '#a893e6', // 1: BGU Faculty & Staff (Soft Lavender)
      '#e9bb63', // 2: Gav-Yam Tech (Warm Gold)
      '#64b0d6', // 3: Soroka Staff (Steel Sky)
      '#e08063', // 4: Soroka Visitor (Warm Coral)
      '#95a4f0', // 5: Resident (Periwinkle)
    ];

    this.originColors = MINESCOPE_ORIGIN_HEX.map((hex) => new THREE.Color(hex));
    this.roleColors = MINESCOPE_ROLE_HEX.map((hex) => new THREE.Color(hex));
    this.dimColor = new THREE.Color(0x2c425a);

    this.scIdx = 0;
    this.colorMode = 'origin';
    this.agentsVisible = true;
    this.encountersVisible = true;
    this.trackedPid = null;

    this.activeAgents = []; // [{ pid, x, y, wx, wy, wz, role, origin, st }]
    this.trackedAgent = null;
    this.visibleCount = 0;

    // Trail cache per scenario: Map<pid, Float32Array segments>
    this.trailCache = new Map();
    // Sorted sparks per scenario
    this.sparksByScenario = (bundle.scenarios || []).map((sc) =>
      (sc.sparks || []).slice().sort((a, b) => a[0] - b[0])
    );

    this.group = new THREE.Group();
    this.group.name = 'agents-and-encounters';
    this.scene.add(this.group);

    this._dummy = new THREE.Object3D();
    this._tmpColor = new THREE.Color();
    this._whiteColor = new THREE.Color(0xffffff);
    this._nextMap = new Map();

    this._initMeshes();
  }

  _initMeshes() {
    // 1. Single InstancedMesh for all 4,000 visual agents
    const pawnGeo = buildAgentPawnGeometry();
    this.agentMat = new THREE.MeshBasicMaterial({
      color: 0xffffff,
      vertexColors: true,
      toneMapped: false, // keeps origin/role palette razor-crisp in daylight AND night!
    });
    this.agentMesh = new THREE.InstancedMesh(pawnGeo, this.agentMat, MAX_AGENTS);
    this.agentMesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    this.agentMesh.frustumCulled = false;
    this.agentMesh.count = 0;
    this.group.add(this.agentMesh);

    // 2. Expanding Golden Cross-Community Encounter Ripples (InstancedMesh)
    const ringGeo = new THREE.RingGeometry(0.76, 1.0, 24);
    ringGeo.rotateX(-Math.PI / 2);
    this.rippleMat = new THREE.MeshBasicMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: 0.78,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.AdditiveBlending,
      toneMapped: false,
    });
    this.rippleMesh = new THREE.InstancedMesh(ringGeo, this.rippleMat, MAX_RIPPLES);
    this.rippleMesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    this.rippleMesh.frustumCulled = false;
    this.rippleMesh.renderOrder = 30;
    this.rippleMesh.count = 0;
    this.group.add(this.rippleMesh);

    // 3. Tracked Agent 3D Beacon Halo + Pulsing Outer Ring
    this.trackedGroup = new THREE.Group();
    this.trackedGroup.visible = false;

    const beaconInnerGeo = new THREE.RingGeometry(3.2, 4.6, 32);
    beaconInnerGeo.rotateX(-Math.PI / 2);
    this.beaconInnerMat = new THREE.MeshBasicMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: 0.95,
      depthWrite: false,
      side: THREE.DoubleSide,
      toneMapped: false,
    });
    this.beaconInner = new THREE.Mesh(beaconInnerGeo, this.beaconInnerMat);

    const beaconOuterGeo = new THREE.RingGeometry(6.0, 7.6, 32);
    beaconOuterGeo.rotateX(-Math.PI / 2);
    this.beaconOuterMat = new THREE.MeshBasicMaterial({
      color: 0x74c2ee,
      transparent: true,
      opacity: 0.78,
      depthWrite: false,
      side: THREE.DoubleSide,
      toneMapped: false,
    });
    this.beaconOuter = new THREE.Mesh(beaconOuterGeo, this.beaconOuterMat);

    this.trackedGroup.add(this.beaconInner, this.beaconOuter);
    this.group.add(this.trackedGroup);

    // 4. Tracked Agent 24h 3D Walking Trail Group
    this.trailGroup = new THREE.Group();
    this.trailGroup.name = 'tracked-trail';
    this.group.add(this.trailGroup);
  }

  setScenario(scIdx) {
    this.scIdx = Math.max(0, Math.min(this.bundle.scenarios.length - 1, scIdx));
    this._rebuildTrackedTrail();
  }

  setColorMode(mode) {
    this.colorMode = mode === 'role' ? 'role' : 'origin';
    this._updateTrackedBeaconColor();
  }

  setVisibility(agentsVis, encountersVis) {
    this.agentsVisible = Boolean(agentsVis);
    this.encountersVisible = Boolean(encountersVis);
    this.agentMesh.visible = this.agentsVisible;
    this.rippleMesh.visible = this.encountersVisible;
    this.trailGroup.visible = this.agentsVisible;
    if (!this.agentsVisible) {
      this.trackedGroup.visible = false;
      this.visibleCount = 0;
    } else if (this.trackedAgent) {
      this.trackedGroup.visible = true;
    }
  }

  setTrackedAgent(pid) {
    this.trackedPid = pid === null || pid === undefined ? null : Number(pid);
    this._rebuildTrackedTrail();
    this._updateTrackedBeaconColor();
  }

  _getColorForAgent(roleIdx, originIdx) {
    if (this.colorMode === 'role') {
      return this.roleColors[roleIdx] || this.roleColors[0] || this.dimColor;
    }
    return this.originColors[originIdx] || this.originColors[1] || this.dimColor;
  }

  _updateTrackedBeaconColor() {
    if (this.trackedPid === null) return;
    const sc = this.bundle.scenarios[this.scIdx];
    const r = sc?.agent_meta?.roles?.[this.trackedPid] ?? 0;
    const o = sc?.agent_meta?.origins?.[this.trackedPid] ?? 3;
    const col = this._getColorForAgent(r, o);
    this.beaconOuterMat.color.copy(col);
    this.trailGroup.traverse((obj) => {
      if (obj.isMesh && obj.material && obj.userData.isTrailAccent) {
        obj.material.color.copy(col);
      }
    });
  }

  _clearTrailGroup() {
    while (this.trailGroup.children.length > 0) {
      const child = this.trailGroup.children.pop();
      child.geometry?.dispose?.();
      child.material?.dispose?.();
    }
  }

  _rebuildTrackedTrail() {
    this._clearTrailGroup();
    if (this.trackedPid === null) return;

    const sc = this.bundle.scenarios[this.scIdx];
    if (!sc) return;

    const cacheKey = `${this.scIdx}:${this.trackedPid}`;
    let polylines = this.trailCache.get(cacheKey);
    if (!polylines) {
      polylines = [];
      let cur = [];
      const frames = sc.frames_flat || [];
      let prevX = null, prevY = null;

      for (let fi = 0; fi < frames.length; fi++) {
        const fr = frames[fi];
        let found = false;
        for (let i = 0; i < fr.length; i += 4) {
          if (fr[i] === this.trackedPid) {
            const x = fr[i + 1] * this.invScale;
            const y = fr[i + 2] * this.invScale;
            if (prevX !== null && Math.hypot(x - prevX, y - prevY) > 120) {
              if (cur.length >= 2) polylines.push(cur);
              cur = [];
            }
            if (cur.length === 0 || Math.hypot(x - cur[cur.length - 1][0], y - cur[cur.length - 1][1]) >= 2.5) {
              cur.push([x, y]);
            }
            prevX = x;
            prevY = y;
            found = true;
            break;
          }
        }
        if (!found && cur.length >= 2) {
          polylines.push(cur);
          cur = [];
          prevX = null;
          prevY = null;
        }
      }
      if (cur.length >= 2) polylines.push(cur);
      this.trailCache.set(cacheKey, polylines);
    }

    if (!polylines.length) return;

    const r = sc?.agent_meta?.roles?.[this.trackedPid] ?? 0;
    const o = sc?.agent_meta?.origins?.[this.trackedPid] ?? 3;
    const accentCol = this._getColorForAgent(r, o).clone();

    // Build clean 3D ribbon tubes along the tracked agent's full-day walking path
    const coreGeos = [];
    const glowGeos = [];
    for (const seg of polylines) {
      if (seg.length < 2) continue;
      const pts3 = seg.map(([sx, sy]) => {
        const y = (this.city ? this.city.getElevationAtSimXY(sx, sy) : 0.42) + 1.15;
        return new THREE.Vector3(sx - this.halfW, y, this.halfH - sy);
      });
      // Remove duplicate adjacent points
      const cleanPts = [pts3[0]];
      for (let i = 1; i < pts3.length; i++) {
        if (pts3[i].distanceToSquared(cleanPts[cleanPts.length - 1]) > 0.5) {
          cleanPts.push(pts3[i]);
        }
      }
      if (cleanPts.length < 2) continue;
      const curve = new THREE.CatmullRomCurve3(cleanPts, false, 'centripetal', 0.2);
      const tubularSegs = Math.min(260, Math.max(12, cleanPts.length * 2));
      coreGeos.push(new THREE.TubeGeometry(curve, tubularSegs, 1.05, 5, false));
      glowGeos.push(new THREE.TubeGeometry(curve, tubularSegs, 2.6, 5, false));
    }

    if (glowGeos.length) {
      const mergedGlow = mergeGeometries(glowGeos, false);
      glowGeos.forEach((g) => g.dispose());
      const glowMat = new THREE.MeshBasicMaterial({
        color: accentCol,
        transparent: true,
        opacity: 0.24,
        depthWrite: false,
        toneMapped: false,
      });
      const glowMesh = new THREE.Mesh(mergedGlow, glowMat);
      glowMesh.userData.isTrailAccent = true;
      this.trailGroup.add(glowMesh);
    }

    if (coreGeos.length) {
      const mergedCore = mergeGeometries(coreGeos, false);
      coreGeos.forEach((g) => g.dispose());
      const coreMat = new THREE.MeshBasicMaterial({
        color: accentCol.clone().lerp(new THREE.Color(0xffffff), 0.32),
        transparent: true,
        opacity: 0.94,
        toneMapped: false,
      });
      const coreMesh = new THREE.Mesh(mergedCore, coreMat);
      coreMesh.userData.isTrailAccent = true;
      this.trailGroup.add(coreMesh);
    }
  }

  /**
   * Updates interpolated agent 3D poses, encounter ripples, and tracked agent beacon.
   */
  update(simSeconds, cameraDist, nowMs) {
    const sc = this.bundle.scenarios[this.scIdx];
    if (!sc) return;

    const frames = sc.frames_flat || [];
    const nFrames = frames.length;
    this.activeAgents.length = 0;
    this.trackedAgent = null;

    if (nFrames > 0) {
      const clampedT = Math.max(0, Math.min(86399, simSeconds));
      const fi = Math.max(0, Math.min(nFrames - 1, Math.floor(clampedT / this.frameDt)));
      const f0 = frames[fi] || [];
      const f1 = frames[Math.min(nFrames - 1, fi + 1)] || [];
      const u = Math.max(0, Math.min(1, (clampedT - fi * this.frameDt) / this.frameDt));

      this._nextMap.clear();
      if (f1 !== f0 && u > 0.001) {
        for (let i = 0; i < f1.length; i += 4) {
          this._nextMap.set(f1[i], i);
        }
      }

      const roles = sc.agent_meta?.roles || [];
      const origins = sc.agent_meta?.origins || [];

      // Smooth camera-distance scaling so pawns look crisp at both district overview & promenade close-up
      const distScale = Math.max(0.55, Math.min(1.75, cameraDist / 920));
      const dummy = this._dummy;
      const tmpCol = this._tmpColor;
      const hasTracked = this.trackedPid !== null;

      let instIdx = 0;
      for (let i = 0; i < f0.length && instIdx < MAX_AGENTS; i += 4) {
        const pid = f0[i];
        let xdm = f0[i + 1];
        let ydm = f0[i + 2];
        const st = f0[i + 3];

        const ni = this._nextMap.get(pid);
        if (ni !== undefined) {
          const dx = f1[ni + 1] - xdm;
          const dy = f1[ni + 2] - ydm;
          // Avoid interpolating across portal teleport jumps (>95m in 30s)
          if (dx * dx + dy * dy < 902500) {
            xdm += dx * u;
            ydm += dy * u;
          }
        }

        const sx = xdm * this.invScale;
        const sy = ydm * this.invScale;
        const role = roles[pid] ?? 0;
        const origin = origins[pid] ?? 1;
        const wx = sx - this.halfW;
        const wz = this.halfH - sy;
        const wy = this.city ? this.city.getElevationAtSimXY(sx, sy) : 0.42;

        const rec = { pid, x: sx, y: sy, wx, wy, wz, role, origin, st };
        this.activeAgents.push(rec);

        const isTracked = hasTracked && pid === this.trackedPid;
        if (isTracked) {
          this.trackedAgent = rec;
        }

        if (this.agentsVisible) {
          const baseCol = this._getColorForAgent(role, origin);
          let s = distScale;
          if (isTracked) {
            s = distScale * 1.58;
            tmpCol.copy(baseCol).lerp(this._whiteColor, 0.35);
          } else if (hasTracked) {
            s = distScale * 0.78;
            tmpCol.copy(baseCol).lerp(this.dimColor, 0.52);
          } else {
            // Subtle emphasis for active cross-community encounters (state === 4)
            s = st === 4 ? distScale * 1.24 : distScale;
            tmpCol.copy(baseCol);
          }

          dummy.position.set(wx, wy, wz);
          dummy.rotation.set(0, 0, 0);
          dummy.scale.set(s, s, s);
          dummy.updateMatrix();
          this.agentMesh.setMatrixAt(instIdx, dummy.matrix);
          this.agentMesh.setColorAt(instIdx, tmpCol);
          instIdx++;
        }
      }

      this.agentMesh.count = instIdx;
      this.visibleCount = instIdx;
      this.agentMesh.instanceMatrix.needsUpdate = true;
      if (this.agentMesh.instanceColor) this.agentMesh.instanceColor.needsUpdate = true;
    }

    // Fallback tracked agent position from active conversation step if currently indoor
    if (this.trackedPid !== null && !this.trackedAgent) {
      const conv = sc.agent_conversations?.[String(this.trackedPid)];
      if (conv && conv.length) {
        let best = conv[0];
        for (let i = 0; i < conv.length; i++) {
          if (conv[i][0] <= simSeconds) best = conv[i];
          else break;
        }
        const sx = best[2] * this.invScale;
        const sy = best[3] * this.invScale;
        const wx = sx - this.halfW;
        const wz = this.halfH - sy;
        const wy = this.city ? this.city.getElevationAtSimXY(sx, sy) : 0.42;
        this.trackedAgent = {
          pid: this.trackedPid,
          x: sx,
          y: sy,
          wx,
          wy,
          wz,
          role: sc.agent_meta?.roles?.[this.trackedPid] ?? 0,
          origin: sc.agent_meta?.origins?.[this.trackedPid] ?? 1,
          st: 5,
        };
      }
    }

    // Update Tracked Agent pulsing 3D beacon halo (hidden whenever agents layer is hidden, e.g. Heatmap mode)
    if (this.agentsVisible && this.trackedAgent) {
      this.trackedGroup.visible = true;
      const ta = this.trackedAgent;
      const distScale = Math.max(0.6, Math.min(1.65, cameraDist / 900));
      const pulse = 1.0 + Math.sin(nowMs * 0.006) * 0.22;
      this.trackedGroup.position.set(ta.wx, ta.wy + 0.35, ta.wz);
      this.beaconInner.scale.setScalar(distScale);
      this.beaconOuter.scale.setScalar(distScale * pulse);
      this.beaconOuterMat.opacity = 0.55 + Math.cos(nowMs * 0.006) * 0.25;
    } else {
      this.trackedGroup.visible = false;
    }

    // Update Cross-Community Encounter Ripples
    this._updateRipples(simSeconds, cameraDist);
  }

  _updateRipples(simSeconds, cameraDist) {
    if (!this.encountersVisible) {
      this.rippleMesh.count = 0;
      return;
    }
    const sparks = this.sparksByScenario[this.scIdx];
    if (!sparks || !sparks.length) {
      this.rippleMesh.count = 0;
      return;
    }

    const win = 180;
    const tMin = simSeconds - win;
    const tMax = simSeconds + 5;

    // Binary search lower bound
    let lo = 0;
    let hi = sparks.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (sparks[mid][0] < tMin) lo = mid + 1;
      else hi = mid;
    }

    const distScale = Math.max(0.65, Math.min(1.8, cameraDist / 950));
    const dummy = this._dummy;
    const col = this._tmpColor;
    let count = 0;

    for (let i = lo; i < sparks.length && count < MAX_RIPPLES; i++) {
      const sp = sparks[i];
      if (sp[0] > tMax) break;
      const isCross = sp[5] !== undefined ? Boolean(sp[5]) : sp[3] !== sp[4];
      if (!isCross) continue;

      const age = Math.max(0, Math.min(1, (simSeconds - sp[0]) / win));
      const fade = Math.pow(1 - age, 1.35);
      const radius = (4.5 + age * 19.0) * distScale;

      const sx = sp[1] * this.invScale;
      const sy = sp[2] * this.invScale;
      const wx = sx - this.halfW;
      const wz = this.halfH - sy;
      const wy = (this.city ? this.city.getElevationAtSimXY(sx, sy) : 0.42) + 0.45;

      dummy.position.set(wx, wy, wz);
      dummy.rotation.set(0, 0, 0);
      dummy.scale.set(radius, 1, radius);
      dummy.updateMatrix();
      this.rippleMesh.setMatrixAt(count, dummy.matrix);

      // Luminous golden ripple modulated by fade
      col.setRGB(0.96 * fade, 0.79 * fade, 0.36 * fade);
      this.rippleMesh.setColorAt(count, col);
      count++;
    }

    this.rippleMesh.count = count;
    this.rippleMesh.instanceMatrix.needsUpdate = true;
    if (this.rippleMesh.instanceColor) this.rippleMesh.instanceColor.needsUpdate = true;
  }

  /**
   * Projects all active agents and returns the closest agent within hitPx of (localX, localY).
   */
  pickAtScreen(localX, localY, camera, viewW, viewH, hitPx = 22) {
    if (!this.agentsVisible || !this.activeAgents.length) return null;
    const v = new THREE.Vector3();
    let best = null;
    let bestD2 = hitPx * hitPx;

    for (let i = 0; i < this.activeAgents.length; i++) {
      const a = this.activeAgents[i];
      v.set(a.wx, a.wy + 3.0, a.wz).project(camera);
      if (v.z < -1 || v.z > 1) continue;
      const sx = (v.x * 0.5 + 0.5) * viewW;
      const sy = (-v.y * 0.5 + 0.5) * viewH;
      const dx = sx - localX;
      const dy = sy - localY;
      const d2 = dx * dx + dy * dy;
      if (d2 < bestD2) {
        bestD2 = d2;
        best = a;
      }
    }

    if (!best) return null;
    return {
      pid: best.pid,
      x: Math.round(best.x * 10) / 10,
      y: Math.round(best.y * 10) / 10,
      role: best.role,
      origin: best.origin,
      st: best.st,
    };
  }

  dispose() {
    this._clearTrailGroup();
    this.agentMesh.geometry.dispose();
    this.agentMat.dispose();
    this.rippleMesh.geometry.dispose();
    this.rippleMat.dispose();
    this.beaconInner.geometry.dispose();
    this.beaconInnerMat.dispose();
    this.beaconOuter.geometry.dispose();
    this.beaconOuterMat.dispose();
  }
}
