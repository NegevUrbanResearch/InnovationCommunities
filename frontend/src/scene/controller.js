import * as THREE from 'three';
import { MapControls } from 'three/examples/jsm/controls/MapControls.js';

import { AtmosphereEngine } from './atmosphere.js';
import { GroundTileSystem } from './tiles.js';
import { CityBuilder } from './city.js';
import { AgentSystem } from './agents.js';
import { HeatmapSystem } from './heatmaps.js';
import { ActivityView } from './activityView.js';

const DEG2RAD = Math.PI / 180;
const FOV = 48;
const HALF_FOV_TAN = Math.tan(FOV * DEG2RAD / 2);
const PLAN_REFERENCE_DISTANCE = 1000;
const MIN_DISTANCE = 95;

function clamp(v, lo, hi) {
  return v < lo ? lo : v > hi ? hi : v;
}

function easeOutCubic(t) {
  return 1 - Math.pow(1 - t, 3);
}

function shortestAngleDelta(from, to) {
  let d = ((to - from + Math.PI) % (Math.PI * 2)) - Math.PI;
  if (d < -Math.PI) d += Math.PI * 2;
  return d;
}

// Oblique survey views keep the campuses and rail corridor in the frame.
const PRESET_CINEMATIC = {
  // Default hero view framing Soroka (left-mid), BGU (center), Station (right-mid), and the district perimeter.
  district: { targetSimXY: [700, 930], distanceM: 2775, polarDeg: 62, bearingDeg: -39 },
  seam: { distanceM: 440, polarDeg: 58.0, bearingDeg: -34 },
  bridge: { distanceM: 640, polarDeg: 58, bearingDeg: -26 },
  // Frame the Forum and its connection to the railway.
  north: { targetSimXY: [1110, 1245], distanceM: 880, polarDeg: 44, bearingDeg: 0 },
};

// Slow cinematic 3D orbit around the Innovation District core for Demo Mode.
const DEMO_ORBIT_DEFAULTS = {
  targetSimXY: [1150, 770],
  distanceM: 2350,
  polarDeg: 60,
  speedDegPerSec: 4.5, // ~80s per full 360-degree revolution
  direction: 1,
};

export class SceneController {
  constructor() {
    this.containerEl = null;
    this.bundle = null;

    this.renderer = null;
    this.scene = null;
    this.camera = null;
    this.controls = null;

    this.atmosphere = null;
    this.tiles = null;
    this.city = null;
    this.agents = null;
    this.heatmaps = null;

    this.widthM = 2426.5;
    this.heightM = 1774.0;
    this.halfW = 1213.25;
    this.halfH = 887.0;

    this.viewW = 1280;
    this.viewH = 800;

    // Scene state
    this.scIdx = 0;
    this.simSeconds = 23100; // 06:25
    this.season = 'summer';
    this.basemap = 'satellite'; // 'satellite' | 'dark'
    this.mapMode = 'live';
    this.colorMode = 'role';
    this.is3D = true;
    this.activePreset = 'district';
    this._atDistrictOverview = true;
    this._lastOrbit = {
      phi: PRESET_CINEMATIC.district.polarDeg * DEG2RAD,
      theta: -(PRESET_CINEMATIC.district.bearingDeg ?? 0) * DEG2RAD,
    };
    this.heatWindow = 'all_24h';
    this.heatMode = 'absolute';
    this.trackedPid = null;

    this.layers = {
      agents: true,
      encounters: true,
      buildings: true,
      surroundingBuildings: true,
      districtBoundary: true,
      trees: true,
      streetNetwork: true,
      interventions: true,
      pois: false,
      landmarks: true,
      flowHeat: false,
      interactionHeat: false,
      shadows: true,
      atmosphere: true,
    };

    // Camera transition, Demo Mode orbit, idle-skipping & auto-follow state
    this._camAnim = null;
    this._demoOrbit = {
      active: false,
      speedRadPerSec: DEMO_ORBIT_DEFAULTS.speedDegPerSec * DEG2RAD,
      direction: DEMO_ORBIT_DEFAULTS.direction,
      curTarget: new THREE.Vector3(),
      goalTarget: new THREE.Vector3(),
      curDist: DEMO_ORBIT_DEFAULTS.distanceM,
      goalDist: DEMO_ORBIT_DEFAULTS.distanceM,
      curPhi: DEMO_ORBIT_DEFAULTS.polarDeg * DEG2RAD,
      goalPhi: DEMO_ORBIT_DEFAULTS.polarDeg * DEG2RAD,
      curTheta: -(PRESET_CINEMATIC.district.bearingDeg ?? 0) * DEG2RAD,
    };
    this._demoOrbitCancelListeners = new Set();
    this._userInteracting = false;
    this._lastAutoFollowAt = 0;
    this.autoFollowCount = 0;
    this.trackedScreenPt = null;
    this.trackedInSafeZone = true;

    this._rafId = 0;
    this._disposed = false;
    this._playing = false;
    this._playbackSpeed = 60;
    this._needsRender = true;
    this._skippedFrames = 0;
    this._lastTrackedPulseMs = 0;
    this._lastFrameMs = performance.now();
    this._fpsSamples = [];
    this._fps = 60;
    this._frameListeners = new Set();

    this._lastAgentSimSec = -1;
    this._lastAgentDist = -1;
    this._lastAgentSc = -1;

    // Reusable scratch vectors (zero per-frame GC allocations!)
    this._projVec = new THREE.Vector3();
    this._spherical = new THREE.Spherical();
    this._offset = new THREE.Vector3();
    this._animTargetScratch = new THREE.Vector3();
    this._lastCamPos = new THREE.Vector3(Infinity, Infinity, Infinity);
    this._lastCamTarget = new THREE.Vector3(Infinity, Infinity, Infinity);

    this._onResizeBound = () => this.resize();
  }

  async init(containerEl, bundle) {
    this.containerEl = containerEl;
    this.bundle = bundle;

    const meta = bundle?.meta || {};
    this.widthM = Number(meta.width_m || 2426.5);
    this.heightM = Number(meta.height_m || 1774.0);
    this.halfW = this.widthM * 0.5;
    this.halfH = this.heightM * 0.5;

    const rect = containerEl.getBoundingClientRect();
    this.viewW = Math.max(320, Math.round(rect.width || window.innerWidth || 1280));
    this.viewH = Math.max(240, Math.round(rect.height || window.innerHeight || 800));

    // WebGL2 Renderer — cap DPR at 1.5 (~44% fewer shaded pixels on Retina, crisp visuals!)
    this.renderer = new THREE.WebGLRenderer({
      antialias: true,
      powerPreference: 'high-performance',
      alpha: false,
    });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
    this.renderer.setSize(this.viewW, this.viewH, false);
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    this.renderer.shadowMap.autoUpdate = false;
    this.renderer.domElement.style.display = 'block';
    this.renderer.domElement.style.width = '100%';
    this.renderer.domElement.style.height = '100%';

    containerEl.innerHTML = '';
    containerEl.appendChild(this.renderer.domElement);

    this.scene = new THREE.Scene();
    this.orbitCamera = new THREE.PerspectiveCamera(FOV, this.viewW / this.viewH, 2, 48000);
    this.planCamera = new THREE.OrthographicCamera(-1, 1, 1, -1, 1, 3000);
    this.planCamera.up.set(0, 0, -1); // Geographic north is negative world Z.
    this.planCamera.position.set(0, PLAN_REFERENCE_DISTANCE, 0);
    this.orbitControls = new MapControls(this.orbitCamera, this.renderer.domElement);
    this.planControls = new MapControls(this.planCamera, this.renderer.domElement);
    this.planControls.enabled = false;
    this.planControls.enableRotate = false;
    this.planControls.screenSpacePanning = true;
    this.orbitControls.minPolarAngle = 4 * DEG2RAD;
    this.orbitControls.maxPolarAngle = 82 * DEG2RAD;
    this.orbitControls.rotateSpeed = 0.65;
    this.camera = this.orbitCamera;
    this.controls = this.orbitControls;

    for (const controls of [this.orbitControls, this.planControls]) {
      controls.enableDamping = true;
      controls.dampingFactor = 0.08;
      controls.zoomSpeed = 1.1;
      controls.panSpeed = 1.05;
      controls.addEventListener('start', () => {
        this._atDistrictOverview = false;
        this._userInteracting = true;
        this._camAnim = null;
        this._cancelDemoOrbit('pointer');
        this._needsRender = true;
      });
      controls.addEventListener('change', () => { this._needsRender = true; });
      controls.addEventListener('end', () => {
        this._userInteracting = false;
        this._lastAutoFollowAt = performance.now();
        this._needsRender = true;
      });
    }
    this._resizeCameras();

    // Subsystems
    this.tiles = new GroundTileSystem(this.renderer, this.scene, bundle, () => {
      this._needsRender = true;
    }, image => {
      this.city?.addPhotoCanopy(image);
      this.atmosphere?.markShadowsDirty();
    });
    this.city = new CityBuilder(this.scene, bundle, this.tiles);
    this.activityView = new ActivityView(this.renderer);
    this.scene.add(this.activityView.scene);
    this.environmentOpacity = 1;
    this.agents = new AgentSystem(this.activityView.scene, bundle, this.city);
    this.heatmaps = new HeatmapSystem(this.activityView.scene, bundle);
    this.atmosphere = new AtmosphereEngine(this.renderer, this.scene, this.camera, bundle);

    this._applyPresetImmediate('district');

    await this.atmosphere.init('./atmosphere/');
    this.atmosphere.resize(this.viewW, this.viewH);

    // Sync initial canonical V6 state cleanly
    this.setBasemap(this.basemap);
    this.setScenario(this.scIdx);
    this.setLayers(this.layers);
    this.setMapMode(this.mapMode);
    this.setColorMode(this.colorMode);
    this.setTime(this.simSeconds);

    window.addEventListener('resize', this._onResizeBound);

    this._lastFrameMs = performance.now();
    this._needsRender = true;
    this._startLoop();
  }

  setPlaying(playing) {
    this._playing = Boolean(playing);
    if (this._playing) {
      this._needsRender = true;
    } else if (this._playbackSpeed >= 500 && this.atmosphere) {
      // Pausing during fast time-lapse snaps shadows cleanly to exact current solar angle
      this.atmosphere.update(this.simSeconds, this.season, true);
      this._needsRender = true;
    }
  }

  setPlaybackSpeed(spd) {
    const s = Math.max(1, Number(spd) || 60);
    this._playbackSpeed = s;
    this.atmosphere?.setPlaybackSpeed(s);
    this._needsRender = true;
  }

  markDirty() {
    this._needsRender = true;
  }

  _simToWorld(x, y, z = 0) {
    return new THREE.Vector3(x - this.halfW, z, this.halfH - y);
  }

  _districtView(is3D) {
    if (is3D) {
      const cine = PRESET_CINEMATIC.district;
      const aspect = this.viewW / Math.max(1, this.viewH);
      // Match the reference oblique hero framing on desktop/square viewports; pull back gently on narrow portrait screens.
      const aspectFit = aspect < 1.0 ? clamp(1.0 / aspect, 1.0, 1.55) : 1.0;
      return {
        target: this._simToWorld(cine.targetSimXY[0], cine.targetSimXY[1], 0),
        distance: cine.distanceM * aspectFit,
        phi: cine.polarDeg * DEG2RAD,
        theta: -(cine.bearingDeg ?? 0) * DEG2RAD,
      };
    }

    const boundary = this.bundle.district_boundary || this.bundle.base?.district_boundary;
    const points = boundary?.length ? boundary : [[0, 0], [this.widthM, 0], [0, this.heightM], [this.widthM, this.heightM]];
    const xs = points.map(p => p[0]), ys = points.map(p => p[1]);
    const cx = (Math.min(...xs) + Math.max(...xs)) / 2;
    const cy = (Math.min(...ys) + Math.max(...ys)) / 2;
    // Leave space for the floating side panels on desktop and the timeline below in 2D plan view.
    let widthFraction = 0.90;
    if (this.viewW >= 1050) {
      const leftRect = document.getElementById('left-rail')?.getBoundingClientRect();
      const rightRect = document.getElementById('right-card')?.getBoundingClientRect();
      const left = leftRect ? leftRect.right : 0;
      const right = rightRect ? rightRect.left : 0;
      const inset = Math.max(left, right > 0 ? this.viewW - right : 0) + 12;
      widthFraction = clamp(1 - 2 * inset / this.viewW, 0.45, 0.90);
    }
    const slopeX = HALF_FOV_TAN * (this.viewW / Math.max(1, this.viewH)) * widthFraction;
    const slopeY = HALF_FOV_TAN * 0.75;
    let distance = MIN_DISTANCE;
    for (const [x, y] of points) {
      const z = cy - y;
      const required = Math.max(Math.abs(x - cx) / slopeX, Math.abs(z) / slopeY);
      distance = Math.max(distance, required);
    }
    let northShift = 0;
    if (this.viewW <= 760 && this.viewH > this.viewW) {
      // Center the outline in the opening between the mobile legend and transport.
      const legendRect = document.getElementById('agent-legend')?.getBoundingClientRect();
      const dockRect = document.getElementById('bottom-pill')?.getBoundingClientRect();
      if (legendRect && dockRect && dockRect.top > 0) {
        const shift = (legendRect.bottom + dockRect.top) / this.viewH - 1;
        const bottomLimit = 2 * (dockRect.top - 16) / this.viewH - 1;
        const pitchScale = HALF_FOV_TAN;
        northShift = shift * distance * pitchScale;
        for (const y of ys) {
          const z = cy - y;
          northShift = Math.min(northShift, bottomLimit * distance * pitchScale - z);
        }
        northShift = Math.max(0, northShift);
      }
    }
    return {
      target: this._simToWorld(cx, cy + northShift),
      distance,
      phi: 0,
      theta: 0,
    };
  }

  _getDemoOrbitGoal() {
    const aspect = this.viewW / Math.max(1, this.viewH);
    const aspectFit = aspect < 1.0 ? clamp(1.0 / aspect, 1.0, 1.55) : 1.0;
    const maxDist = this.maxDistance || 4200;
    return {
      target: this._simToWorld(DEMO_ORBIT_DEFAULTS.targetSimXY[0], DEMO_ORBIT_DEFAULTS.targetSimXY[1], 0),
      distance: clamp(DEMO_ORBIT_DEFAULTS.distanceM * aspectFit, MIN_DISTANCE, maxDist),
      phi: DEMO_ORBIT_DEFAULTS.polarDeg * DEG2RAD,
    };
  }

  _resizeCameras() {
    const aspect = this.viewW / this.viewH;
    this.orbitCamera.aspect = aspect;
    this.orbitCamera.updateProjectionMatrix();
    const halfHeight = PLAN_REFERENCE_DISTANCE * HALF_FOV_TAN;
    this.planCamera.top = halfHeight;
    this.planCamera.bottom = -halfHeight;
    this.planCamera.left = -halfHeight * aspect;
    this.planCamera.right = halfHeight * aspect;
    this.planCamera.updateProjectionMatrix();
    this.maxDistance = Math.max(4200, 1.2 * Math.max(this._districtView(false).distance, this._districtView(true).distance));
    this.orbitControls.minDistance = MIN_DISTANCE;
    this.orbitControls.maxDistance = this.maxDistance;
    this.planControls.maxZoom = PLAN_REFERENCE_DISTANCE / MIN_DISTANCE;
    this.planControls.minZoom = PLAN_REFERENCE_DISTANCE / this.maxDistance;
  }

  _getPresetTarget(presetId) {
    if (presetId === 'district') return this._districtView(this.is3D);
    const list = this.bundle?.camera_presets || [];
    const found = list.find((p) => p.id === presetId) || list[0];
    const cine = PRESET_CINEMATIC[presetId] || PRESET_CINEMATIC.district;

    const cx = cine.targetSimXY
      ? cine.targetSimXY[0]
      : found?.center_xy
        ? Number(found.center_xy[0])
        : this.halfW;
    const cy = cine.targetSimXY
      ? cine.targetSimXY[1]
      : found?.center_xy
        ? Number(found.center_xy[1])
        : this.halfH;
    const target = this._simToWorld(cx, cy, 0);

    return {
      target,
      distance: cine.distanceM ?? Number(found?.distance_m || 1480),
      phi: this.is3D ? (cine.polarDeg ?? 55) * DEG2RAD : 0,
      theta: this.is3D ? -(cine.bearingDeg ?? 0) * DEG2RAD : 0,
    };
  }

  _setCameraSpherical(target, distance, phi, theta) {
    this.controls.target.copy(target);
    if (this.is3D) {
      this._spherical.set(distance, clamp(phi, 4 * DEG2RAD, 82 * DEG2RAD), theta);
      this._offset.setFromSpherical(this._spherical);
      this.camera.position.copy(target).add(this._offset);
    } else {
      this.camera.position.copy(target);
      this.camera.position.y += PLAN_REFERENCE_DISTANCE;
      this.camera.zoom = PLAN_REFERENCE_DISTANCE / distance;
      this.camera.updateProjectionMatrix();
    }
    this.camera.lookAt(target);
    this.camera.updateMatrixWorld();
    this.controls.update();
    this._needsRender = true;
  }

  _getCameraSphericalInto(out) {
    if (!this.is3D) {
      out.distance = PLAN_REFERENCE_DISTANCE / this.camera.zoom;
      out.phi = out.theta = 0;
      return out;
    }
    this._offset.copy(this.camera.position).sub(this.controls.target);
    this._spherical.setFromVector3(this._offset);
    out.distance = this._spherical.radius;
    out.phi = this._spherical.phi;
    out.theta = this._spherical.theta;
    return out;
  }

  _getCameraSpherical() {
    return this._getCameraSphericalInto({ target: this.controls.target.clone() });
  }

  _applyPresetImmediate(presetId) {
    this.activePreset = presetId;
    const goal = this._getPresetTarget(presetId);
    this._setCameraSpherical(goal.target, goal.distance, goal.phi, goal.theta);
  }

  _stopCameraDamping() {
    // Consume any pending orbit or pan before taking control of the camera pose.
    this.controls.enableDamping = false;
    this.controls.update();
    this.controls.enableDamping = true;
  }

  _animateCameraTo(goal, durationMs = 700) {
    this._stopCameraDamping();
    this._needsRender = true;
    const start = this._getCameraSpherical();
    if (durationMs <= 0) {
      this._camAnim = null;
      this._setCameraSpherical(
        goal.target ?? start.target,
        goal.distance ?? start.distance,
        goal.phi ?? start.phi,
        goal.theta ?? start.theta
      );
      return;
    }

    const toTarget = goal.target ? goal.target.clone() : start.target.clone();
    const toDist = goal.distance ?? start.distance;
    const toPhi = goal.phi ?? start.phi;
    const toTheta = goal.theta !== undefined
      ? start.theta + shortestAngleDelta(start.theta, goal.theta)
      : start.theta;

    this._camAnim = {
      startMs: performance.now(),
      durationMs,
      fromTarget: start.target,
      toTarget,
      fromDist: start.distance,
      toDist,
      fromPhi: start.phi,
      toPhi,
      fromTheta: start.theta,
      toTheta,
    };
  }

  _clampControlsTarget() {
    // Allow generous panning to cover the entire 96-vertex official Way 789808035 boundary (east to x=2880, south to y=-86)
    const padX = 1750;
    const padZ = 1450;
    const target = this.controls.target;
    const x = clamp(target.x, -this.halfW - padX, this.halfW + padX);
    const z = clamp(target.z, -this.halfH - padZ, this.halfH + padZ);
    if (x === target.x && z === target.z && target.y === 0) return;
    // Translate the camera with its target so reaching the pan limit cannot tilt a plan.
    this.camera.position.add(this._offset.set(x - target.x, -target.y, z - target.z));
    target.set(x, 0, z);
    this.camera.updateMatrixWorld();
  }

  _startLoop() {
    const camScratch = { distance: 1460, phi: 1.26, theta: 0.28 };

    const tick = (now) => {
      if (this._disposed) return;
      this._rafId = requestAnimationFrame(tick);

      const dt = Math.min(0.1, Math.max(0.001, (now - this._lastFrameMs) / 1000));
      this._lastFrameMs = now;

      // 1. Camera animation, Demo Mode smooth orbit, or damped MapControls update
      if (this._camAnim) {
        const a = this._camAnim;
        const u = clamp((now - a.startMs) / a.durationMs, 0, 1);
        const e = easeOutCubic(u);
        this._animTargetScratch.copy(a.fromTarget).lerp(a.toTarget, e);
        const curDist = a.fromDist + (a.toDist - a.fromDist) * e;
        const curPhi = a.fromPhi + (a.toPhi - a.fromPhi) * e;
        const curTheta = a.fromTheta + (a.toTheta - a.fromTheta) * e;
        this._setCameraSpherical(this._animTargetScratch, curDist, curPhi, curTheta);
        if (u >= 1) this._camAnim = null;
      } else if (this._demoOrbit.active && this.is3D) {
        const orbit = this._demoOrbit;
        const orbitDt = Math.min(0.05, dt);
        const poseBlend = 1 - Math.exp(-0.95 * orbitDt);
        const pitchBlend = 1 - Math.exp(-1.15 * orbitDt);
        orbit.curTarget.lerp(orbit.goalTarget, poseBlend);
        orbit.curDist += (orbit.goalDist - orbit.curDist) * poseBlend;
        orbit.curPhi += (orbit.goalPhi - orbit.curPhi) * pitchBlend;
        orbit.curTheta += orbit.direction * orbit.speedRadPerSec * orbitDt;
        if (orbit.curTheta > Math.PI * 2 || orbit.curTheta < -Math.PI * 2) {
          orbit.curTheta %= Math.PI * 2;
        }
        this._setCameraSpherical(orbit.curTarget, orbit.curDist, orbit.curPhi, orbit.curTheta);
      } else {
        this.controls.update();
        this._clampControlsTarget();
      }

      const camMoved =
        this.camera.position.distanceToSquared(this._lastCamPos) > 1e-6 ||
        this.controls.target.distanceToSquared(this._lastCamTarget) > 1e-6;

      // On-demand idle frame skipping: when paused, settled, and nothing animating, skip GPU redraw!
      const trackedPulseDue =
        this.trackedPid !== null && (this._playing || now - this._lastTrackedPulseMs > 66);
      const shouldRender =
        this._needsRender ||
        camMoved ||
        Boolean(this._camAnim) ||
        this._demoOrbit.active ||
        this._userInteracting ||
        trackedPulseDue;

      if (!shouldRender) {
        this._skippedFrames++;
        return;
      }

      if (this.trackedPid !== null) this._lastTrackedPulseMs = now;
      this._lastCamPos.copy(this.camera.position);
      this._lastCamTarget.copy(this.controls.target);
      this._needsRender = false;

      // Rolling FPS over active rendered frames
      this._fpsSamples.push(1 / dt);
      if (this._fpsSamples.length > 24) this._fpsSamples.shift();
      let fpsSum = 0;
      for (let i = 0; i < this._fpsSamples.length; i++) fpsSum += this._fpsSamples[i];
      this._fps = Math.round(fpsSum / this._fpsSamples.length);

      this._getCameraSphericalInto(camScratch);

      // 2. Dirty-flagged directional shadow focus (only rebuilds shadows if frustum shifts > 24m!)
      this.atmosphere.updateShadowFocus(this.controls.target, camScratch.distance);

      // 3. Update animated 3D agents, ripples & tracked beacon only when state changed
      const needsAgentUpdate =
        this._lastAgentSimSec !== this.simSeconds ||
        this._lastAgentSc !== this.scIdx ||
        Math.abs(this._lastAgentDist - camScratch.distance) > 1.5 ||
        this.trackedPid !== null;
      if (needsAgentUpdate) {
        this.agents.update(this.simSeconds, camScratch.distance, now);
        this._lastAgentSimSec = this.simSeconds;
        this._lastAgentDist = camScratch.distance;
        this._lastAgentSc = this.scIdx;
      }

      // 4. Safe-zone auto-follow for tracked agent
      this._updateTrackedAutoFollow(now);

      // 5. Render (EffectComposer in Satellite Aerial / direct lightweight renderer in Dark Canvas!)
      if (this.environmentOpacity > 0) this.atmosphere.render(dt, this.camera, camScratch.distance);
      if (this.environmentOpacity < 1) this.activityView.render(this.camera, this.environmentOpacity);

      // 6. Fire 60fps HUD sync callbacks
      if (this._frameListeners.size > 0) {
        const ta = this.agents.trackedAgent;
        const payload = {
          simSeconds: this.simSeconds,
          dt,
          climate: this.getClimateState(),
          stats: this.getRenderStats(),
          trackedAgent: ta
            ? {
                pid: ta.pid,
                x: Math.round(ta.x * 10) / 10,
                y: Math.round(ta.y * 10) / 10,
                role: ta.role,
                origin: ta.origin,
                st: ta.st,
              }
            : null,
          trackedScreenPt: this.trackedScreenPt,
          is3D: this.is3D,
          demoOrbitActive: this._demoOrbit.active,
        };
        for (const cb of this._frameListeners) {
          try {
            cb(payload);
          } catch (_err) {
            // Protect render loop from UI listener errors
          }
        }
      }
    };

    this._rafId = requestAnimationFrame(tick);
  }

  _updateTrackedAutoFollow(now) {
    const ta = this.agents?.trackedAgent;
    if (!ta) {
      this.trackedScreenPt = null;
      this.trackedInSafeZone = true;
      return;
    }

    const pt = this.projectXY(ta.x, ta.y, ta.wy + 3.2);
    this.trackedScreenPt = pt;

    let leftSafe = 236;
    let rightSafe = this.viewW - 304;
    let topSafe = 74;
    let bottomSafe = this.viewH - 122;
    if (rightSafe - leftSafe < 160) {
      leftSafe = 48;
      rightSafe = this.viewW - 48;
    }
    if (bottomSafe - topSafe < 160) {
      topSafe = 48;
      bottomSafe = this.viewH - 48;
    }

    const inSafe =
      pt.visible &&
      pt.x >= leftSafe &&
      pt.x <= rightSafe &&
      pt.y >= topSafe &&
      pt.y <= bottomSafe;
    this.trackedInSafeZone = inSafe;

    if (!inSafe && !this._atDistrictOverview && !this._demoOrbit.active && !this._userInteracting && !this._camAnim && now - this._lastAutoFollowAt > 420) {
      this._lastAutoFollowAt = now;
      this.autoFollowCount += 1;
      const targetWorld = this._simToWorld(ta.x, ta.y, 0);
      this._animateCameraTo({ target: targetWorld }, 500);
    }
  }

  _syncEffectiveLayers() {
    const isHeat = this.mapMode === 'heatmap';
    const showAgents = !isHeat && this.layers.agents;
    const showEncounters = !isHeat && this.layers.encounters;

    this.agents?.setVisibility(showAgents, showEncounters);
    this.city?.setLayerVisibility({
      buildings: this.layers.buildings,
      surroundingBuildings: this.layers.surroundingBuildings,
      districtBoundary: this.layers.districtBoundary,
      trees: this.layers.trees,
      streetNetwork: isHeat ? false : this.layers.streetNetwork,
      interventions: this.layers.interventions,
    });
    this.heatmaps?.setState({
      scIdx: this.scIdx,
      windowKey: this.heatWindow,
      heatMode: this.heatMode,
      showFlow: this.layers.flowHeat,
      showInteraction: this.layers.interactionHeat,
    });
    this.atmosphere?.setShadowsEnabled(this.layers.shadows);
    this.atmosphere?.setAtmosphereEnabled(this.layers.atmosphere);
    this.atmosphere?.markShadowsDirty();
    this._needsRender = true;
  }

  // ============================================================================
  // Scene controls
  // ============================================================================

  setScenario(scIdx) {
    const n = this.bundle?.scenarios?.length || 3;
    this.scIdx = Math.max(0, Math.min(n - 1, Number(scIdx) || 0));
    this.city?.setScenario(this.scIdx);
    this.agents?.setScenario(this.scIdx);
    this._syncEffectiveLayers();
    if (this.agents) {
      const dist = this._getCameraSpherical().distance;
      this.agents.update(this.simSeconds, dist, performance.now());
      this._lastAgentSimSec = this.simSeconds;
      this._lastAgentDist = dist;
      this._lastAgentSc = this.scIdx;
    }
    this._needsRender = true;
  }

  setTime(simSeconds) {
    this.simSeconds = ((Number(simSeconds) % 86400) + 86400) % 86400;
    if (this.atmosphere) {
      const clim = this.atmosphere.update(this.simSeconds, this.season);
      this.city?.updateLighting(
        this.simSeconds,
        clim.sunElevDeg,
        this.atmosphere.getNightFactor(),
        this.basemap
      );
    }
    if (this.agents) {
      const dist = this._getCameraSpherical().distance;
      this.agents.update(this.simSeconds, dist, performance.now());
      this._lastAgentSimSec = this.simSeconds;
      this._lastAgentDist = dist;
      this._lastAgentSc = this.scIdx;
    }
    this._needsRender = true;
  }

  setSeason(season) {
    if (season !== 'summer' && season !== 'spring' && season !== 'winter') return;
    this.season = season;
    if (this.atmosphere) {
      const clim = this.atmosphere.update(this.simSeconds, this.season, true);
      this.city?.updateLighting(
        this.simSeconds,
        clim.sunElevDeg,
        this.atmosphere.getNightFactor(),
        this.basemap
      );
    }
    this._needsRender = true;
  }

  setBasemap(basemap) {
    // V6: strictly 'satellite' | 'dark' — switching basemap auto-configures atmosphere & shadows!
    const next = basemap === 'dark' ? 'dark' : 'satellite';
    this.basemap = next;

    if (next === 'dark') {
      this.layers.atmosphere = false;
      this.layers.shadows = false;
    } else {
      this.layers.atmosphere = true;
      this.layers.shadows = true;
    }

    this.tiles?.setBasemap(next);
    this.city?.setBasemap(next);
    this.atmosphere?.setShadowsEnabled(this.layers.shadows);
    this.atmosphere?.setAtmosphereEnabled(this.layers.atmosphere);
    this.atmosphere?.setBasemap(next);
    if (this.atmosphere) {
      const clim = this.atmosphere.getClimateState();
      this.city?.updateLighting(
        this.simSeconds,
        clim.sunElevDeg,
        this.atmosphere.getNightFactor(),
        this.basemap
      );
    }
    this._needsRender = true;
  }

  setEnvironmentOpacity(value) {
    this.environmentOpacity = value;
    this._needsRender = true;
  }

  setMapMode(mode) {
    const next = mode === 'heatmap' ? 'heatmap' : 'live';
    this.mapMode = next;
    if (next === 'heatmap') {
      if (!this.layers.flowHeat && !this.layers.interactionHeat) {
        this.layers.flowHeat = true;
        this.layers.interactionHeat = true;
      }
    } else {
      this.layers.flowHeat = false;
      this.layers.interactionHeat = false;
    }
    this.atmosphere?.setMapMode(next);
    this._syncEffectiveLayers();
  }

  setHeatOptions(windowKey, heatMode) {
    if (windowKey) this.heatWindow = windowKey;
    if (heatMode) this.heatMode = heatMode === 'delta' ? 'delta' : 'absolute';
    this._syncEffectiveLayers();
  }

  setLayers(layersObj) {
    if (!layersObj || typeof layersObj !== 'object') return;
    if ('surroundingCity' in layersObj && !('surroundingBuildings' in layersObj)) {
      this.layers.surroundingBuildings = Boolean(layersObj.surroundingCity);
    }
    Object.assign(this.layers, layersObj);
    this._syncEffectiveLayers();
  }

  setColorMode(mode) {
    this.colorMode = mode === 'role' ? 'role' : 'origin';
    this.agents?.setColorMode(this.colorMode);
    if (this.agents) {
      const dist = this._getCameraSpherical().distance;
      this.agents.update(this.simSeconds, dist, performance.now());
    }
    this._needsRender = true;
  }

  setTrackedAgent(pid, _options = {}) {
    this.trackedPid = pid === null || pid === undefined ? null : Number(pid);
    if (this.trackedPid !== null) {
      this._atDistrictOverview = false;
    }
    this.agents?.setTrackedAgent(this.trackedPid);
    if (this.agents) {
      const dist = this._getCameraSpherical().distance;
      this.agents.update(this.simSeconds, dist, performance.now());
      this._updateTrackedAutoFollow(performance.now());
    }
    this._needsRender = true;
  }

  flyPreset(presetId) {
    this._cancelDemoOrbit('preset');
    this.activePreset = presetId || 'district';
    this._atDistrictOverview = this.activePreset === 'district';
    const goal = this._getPresetTarget(this.activePreset);
    this._animateCameraTo(goal, 720);
  }

  setView3D(enabled) {
    const next3D = Boolean(enabled);
    if (!next3D) this._cancelDemoOrbit('plan');
    if (this.is3D === next3D) return;
    const current = this._getCameraSpherical();
    if (this.is3D) this._lastOrbit = { phi: current.phi, theta: current.theta };
    const target = this._camAnim?.toTarget ?? current.target;
    const distance = this._camAnim?.toDist ?? current.distance;
    this._camAnim = null;
    this.controls.enabled = false;
    this.is3D = next3D;
    this.camera = this.is3D ? this.orbitCamera : this.planCamera;
    this.controls = this.is3D ? this.orbitControls : this.planControls;
    this.controls.enabled = true;
    this._stopCameraDamping();
    this.city.setPlanView(!this.is3D);
    this.atmosphere.setPlanView(!this.is3D);
    if (this._atDistrictOverview) {
      this._applyPresetImmediate('district');
    } else {
      this._setCameraSpherical(target, distance, this._lastOrbit.phi, this._lastOrbit.theta);
    }
  }

  zoomBy(factor) {
    const f = Number(factor);
    if (!Number.isFinite(f) || f <= 0) return;
    this._cancelDemoOrbit('zoom');
    const cur = this._getCameraSpherical();
    this._atDistrictOverview = false;
    const nextDist = clamp((this._camAnim?.toDist ?? cur.distance) / f, MIN_DISTANCE, this.maxDistance);
    this._animateCameraTo({ distance: nextDist }, 320);
  }

  flyToXY(x, y, dist) {
    this._cancelDemoOrbit('fly');
    this._atDistrictOverview = false;
    const target = this._simToWorld(Number(x), Number(y), 0);
    const goal = { target };
    if (dist !== undefined && Number.isFinite(Number(dist))) {
      goal.distance = clamp(Number(dist), MIN_DISTANCE, this.maxDistance);
    }
    this._animateCameraTo(goal, 650);
  }

  setDemoOrbit(active, options = {}) {
    const next = Boolean(active);
    if (!next) {
      if (!this._demoOrbit.active) return;
      this._demoOrbit.active = false;
      if (this.controls) this._stopCameraDamping();
      this._needsRender = true;
      return;
    }

    if (!this.controls || !this.camera) return;

    const speedDeg = Number(options?.speedDegPerSec);
    const speedRad =
      (Number.isFinite(speedDeg) && speedDeg > 0 ? speedDeg : DEMO_ORBIT_DEFAULTS.speedDegPerSec) * DEG2RAD;
    const dir = options?.direction === -1 ? -1 : options?.direction === 1 ? 1 : DEMO_ORBIT_DEFAULTS.direction;

    if (this._demoOrbit.active && this.is3D) {
      this._demoOrbit.speedRadPerSec = speedRad;
      this._demoOrbit.direction = dir;
      this._needsRender = true;
      return;
    }

    let was2D = false;
    if (!this.is3D) {
      was2D = true;
      this.setView3D(true);
    }

    this._camAnim = null;
    this._atDistrictOverview = false;
    this._stopCameraDamping();

    const cur = this._getCameraSpherical();
    const goal = this._getDemoOrbitGoal();

    this._demoOrbit.active = true;
    this._demoOrbit.speedRadPerSec = speedRad;
    this._demoOrbit.direction = dir;
    this._demoOrbit.curTarget.copy(cur.target);
    this._demoOrbit.goalTarget.copy(goal.target);
    this._demoOrbit.curDist = clamp(cur.distance, MIN_DISTANCE, this.maxDistance || 4200);
    this._demoOrbit.goalDist = goal.distance;
    this._demoOrbit.curPhi = clamp(was2D ? Math.min(cur.phi, 28 * DEG2RAD) : cur.phi, 4 * DEG2RAD, 82 * DEG2RAD);
    this._demoOrbit.goalPhi = goal.phi;
    this._demoOrbit.curTheta = cur.theta;

    this._lastFrameMs = performance.now();
    this._needsRender = true;
  }

  isDemoOrbitActive() {
    return Boolean(this._demoOrbit.active);
  }

  onDemoOrbitCancel(callback) {
    if (typeof callback !== 'function') return () => {};
    this._demoOrbitCancelListeners.add(callback);
    return () => {
      this._demoOrbitCancelListeners.delete(callback);
    };
  }

  _cancelDemoOrbit(reason = 'pointer') {
    if (!this._demoOrbit.active) return;
    this._demoOrbit.active = false;
    this._needsRender = true;
    for (const cb of this._demoOrbitCancelListeners) {
      try {
        cb(reason);
      } catch (_err) {
        // Protect scene controller from UI listener errors
      }
    }
  }

  pickAgentAt(clientX, clientY) {
    if (!this.containerEl || !this.agents || !this.camera) return null;
    const rect = this.containerEl.getBoundingClientRect();
    const localX = clientX - rect.left;
    const localY = clientY - rect.top;
    return this.agents.pickAtScreen(localX, localY, this.camera, this.viewW, this.viewH, 24);
  }

  projectXY(x, y, z = 0) {
    if (!this.camera) return { x: 0, y: 0, visible: false };
    this._projVec.set(Number(x) - this.halfW, Number(z || 0), this.halfH - Number(y));
    this._projVec.project(this.camera);
    const inDepth = this._projVec.z >= -1 && this._projVec.z <= 1;
    const sx = (this._projVec.x * 0.5 + 0.5) * this.viewW;
    const sy = (-this._projVec.y * 0.5 + 0.5) * this.viewH;
    const visible = inDepth && sx >= -24 && sx <= this.viewW + 24 && sy >= -24 && sy <= this.viewH + 24;
    return {
      x: Math.round(sx * 10) / 10,
      y: Math.round(sy * 10) / 10,
      visible,
    };
  }

  // Ground distance represented by one horizontal screen pixel at the scale bar.
  getMapKey(screenY) {
    const camera = this.camera;
    let metersPerPixel;
    if (camera.isOrthographicCamera) {
      metersPerPixel = (camera.top - camera.bottom) / (camera.zoom * this.viewH);
    } else {
      const pixelY = 1 - 2 * screenY / this.viewH;
      const ray = this._projVec.set(0, pixelY, 0.5).unproject(camera).sub(camera.position).normalize();
      if (ray.y >= -0.001) return null;
      const depth = (-camera.position.y / ray.y) * ray.dot(camera.getWorldDirection(this._offset));
      metersPerPixel = 2 * depth * HALF_FOV_TAN / this.viewH;
    }
    const targetLength = 95 * metersPerPixel;
    const unit = 10 ** Math.floor(Math.log10(targetLength));
    const meters = (targetLength >= 5 * unit ? 5 : targetLength >= 2 * unit ? 2 : 1) * unit;
    const target = this.controls.target;
    const north = this._projVec.copy(target);
    north.z -= 10;
    north.project(camera);
    const center = this._offset.copy(target).project(camera);
    const bearing = Math.atan2((north.x - center.x) * this.viewW, (north.y - center.y) * this.viewH);
    return { meters, pixels: meters / metersPerPixel, bearing };
  }

  getClimateState() {
    if (this.atmosphere) return this.atmosphere.getClimateState();
    return {
      sunElevDeg: 80.2,
      sunAzimDeg: 177.5,
      isNight: false,
      tempC: 36.8,
      weatherLabel: 'Intense Negev sun',
      seasonLabel: 'Summer · Jul 15',
    };
  }

  getRenderStats() {
    return {
      fps: this._fps,
      visibleAgents: this.agents?.visibleCount || 0,
      autoFollowCount: this.autoFollowCount,
      trackedScreenPt: this.trackedScreenPt,
      trackedInSafeZone: this.trackedInSafeZone,
      atmosphereReady: Boolean(this.atmosphere?.takramReady),
      tilesReady: Boolean(this.tiles?.isReady()),
      districtImageryReady: Boolean(this.tiles?.districtAerial.ready.value),
      directRenderMode: Boolean(this.atmosphere?.isDirectLightweightMode()),
      contextBuildingsCount: this.city?.contextBuildingsCount || 0,
      districtBoundaryReady: Boolean(this.city?.hasDistrictBoundary),
      demoOrbitActive: Boolean(this._demoOrbit.active),
      skippedIdleFrames: this._skippedFrames,
      playbackSpeed: this._playbackSpeed,
      drawCalls: this.renderer?.info?.render?.calls || 0,
    };
  }

  onFrame(callback) {
    if (typeof callback !== 'function') return () => {};
    this._frameListeners.add(callback);
    return () => {
      this._frameListeners.delete(callback);
    };
  }

  resize() {
    if (!this.containerEl || !this.renderer || !this.camera) return;
    const rect = this.containerEl.getBoundingClientRect();
    const w = Math.max(320, Math.round(rect.width || window.innerWidth || 1280));
    const h = Math.max(240, Math.round(rect.height || window.innerHeight || 800));
    if (w === this.viewW && h === this.viewH) return;

    this.viewW = w;
    this.viewH = h;
    this._resizeCameras();
    if (this._demoOrbit.active) {
      const goal = this._getDemoOrbitGoal();
      this._demoOrbit.goalTarget.copy(goal.target);
      this._demoOrbit.goalDist = goal.distance;
      this._demoOrbit.goalPhi = goal.phi;
    } else if (this._atDistrictOverview) {
      this._camAnim = null;
      this._applyPresetImmediate('district');
    }
    this.renderer.setSize(w, h, false);
    this.atmosphere?.resize(w, h);
    this._needsRender = true;
  }

  dispose() {
    this._disposed = true;
    this._demoOrbit.active = false;
    if (this._rafId) cancelAnimationFrame(this._rafId);
    window.removeEventListener('resize', this._onResizeBound);
    this._frameListeners.clear();
    this._demoOrbitCancelListeners.clear();

    this.orbitControls?.dispose();
    this.planControls?.dispose();
    this.atmosphere?.dispose();
    this.tiles?.dispose();
    this.city?.dispose();
    this.agents?.dispose();
    this.heatmaps?.dispose();
    this.activityView?.dispose();

    if (this.renderer) {
      this.renderer.dispose();
      this.renderer.domElement?.remove();
    }
  }
}

export default SceneController;
