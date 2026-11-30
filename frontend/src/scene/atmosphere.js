import * as THREE from 'three';
import {
  AerialPerspectiveEffect,
  getECIToECEFRotationMatrix,
  getMoonDirectionECEF,
  getSunDirectionECEF,
  PrecomputedTexturesLoader,
  SkyLightProbe,
  SkyMaterial,
  StarsGeometry,
  StarsMaterial,
  SunDirectionalLight,
} from '@takram/three-atmosphere';
import {
  ArrayBufferLoader,
  Ellipsoid,
  Geodetic,
  radians,
} from '@takram/three-geospatial';
import {
  EffectComposer,
  EffectPass,
  RenderPass,
  SMAAEffect,
  SMAAPreset,
  ToneMappingEffect,
  ToneMappingMode,
} from 'postprocessing';

const RAD2DEG = 180 / Math.PI;

const DEFAULT_SEASONS = {
  summer: {
    id: 'summer',
    label: 'Summer · Jul 15',
    short_label: 'Summer 37°',
    date_iso: '2026-07-15',
    utc_offset_h: 3,
    temp_offset_c: 0,
    peak_temp_c: 37.5,
  },
  spring: {
    id: 'spring',
    label: 'Spring · Mar 21',
    short_label: 'Spring 26°',
    date_iso: '2026-03-21',
    utc_offset_h: 2,
    temp_offset_c: -10.8,
    peak_temp_c: 26.5,
  },
  winter: {
    id: 'winter',
    label: 'Winter · Dec 21',
    short_label: 'Winter 18°',
    date_iso: '2026-12-21',
    utc_offset_h: 2,
    temp_offset_c: -18.8,
    peak_temp_c: 18.5,
  },
};

function clamp(v, lo, hi) {
  return v < lo ? lo : v > hi ? hi : v;
}

function smoothstep(edge0, edge1, x) {
  const t = clamp((x - edge0) / (edge1 - edge0), 0, 1);
  return t * t * (3 - 2 * t);
}

function parseIsoUtcMidnight(dateIso) {
  const parts = String(dateIso || '2026-07-15').split('-').map(Number);
  const y = parts[0] || 2026;
  const m = (parts[1] || 7) - 1;
  const d = parts[2] || 15;
  return Date.UTC(y, m, d, 0, 0, 0);
}

/**
 * Fallback procedural gradient sky dome used only if Takram LUT loading or
 * WebGL2 HalfFloat postprocessing is unavailable.
 */
function createFallbackSkyDome() {
  const geo = new THREE.SphereGeometry(32000, 32, 20);
  const mat = new THREE.ShaderMaterial({
    side: THREE.BackSide,
    depthWrite: false,
    depthTest: true,
    uniforms: {
      uSunDir: { value: new THREE.Vector3(0, 1, 0) },
      uZenithColor: { value: new THREE.Color(0x285ea8) },
      uHorizonColor: { value: new THREE.Color(0xc9dced) },
      uGroundColor: { value: new THREE.Color(0x6b5f50) },
      uSunColor: { value: new THREE.Color(0xfff1d6) },
    },
    vertexShader: `
      varying vec3 vWorldDir;
      void main() {
        vec4 wp = modelMatrix * vec4(position, 1.0);
        vWorldDir = normalize(position);
        gl_Position = projectionMatrix * viewMatrix * wp;
      }
    `,
    fragmentShader: `
      uniform vec3 uSunDir;
      uniform vec3 uZenithColor;
      uniform vec3 uHorizonColor;
      uniform vec3 uGroundColor;
      uniform vec3 uSunColor;
      varying vec3 vWorldDir;
      void main() {
        vec3 d = normalize(vWorldDir);
        float h = d.y;
        vec3 col;
        if (h >= 0.0) {
          float t = pow(clamp(h, 0.0, 1.0), 0.45);
          col = mix(uHorizonColor, uZenithColor, t);
        } else {
          float t = pow(clamp(-h, 0.0, 1.0), 0.35);
          col = mix(uHorizonColor, uGroundColor, t);
        }
        float sunDot = max(dot(d, normalize(uSunDir)), 0.0);
        col += uSunColor * pow(sunDot, 24.0) * 0.35;
        col += uSunColor * smoothstep(0.9994, 0.99985, sunDot) * 2.5;
        gl_FragColor = vec4(col, 1.0);
      }
    `,
  });
  const mesh = new THREE.Mesh(geo, mat);
  mesh.frustumCulled = false;
  mesh.renderOrder = -10;
  return mesh;
}

/**
 * Camera-centered Horizon Mist Belt layered transparently over SkyMaterial/StarsMaterial
 * (depthTest: true, depthWrite: false, renderOrder: -12) so the fogged infinite ground skirt
 * (matching uHorizonColor 1:1 with scene.fog.color at el <= 0) dissolves seamlessly upward
 * into Takram's physical blue sky / golden sunset / starry night with ZERO hard horizon line.
 */
function createHorizonMistBelt() {
  const geo = new THREE.SphereGeometry(28000, 48, 24);
  const mat = new THREE.ShaderMaterial({
    side: THREE.BackSide,
    transparent: true,
    depthWrite: false,
    depthTest: true,
    fog: false,
    toneMapped: false,
    uniforms: {
      uHorizonColor: { value: new THREE.Color(0.42, 0.48, 0.56) },
      uSunGlowColor: { value: new THREE.Color(0.56, 0.30, 0.14) },
      uSunDir: { value: new THREE.Vector3(0, 1, 0) },
      uGoldenFactor: { value: 0.0 },
    },
    vertexShader: `
      varying vec3 vDir;
      void main() {
        vDir = position;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: `
      uniform vec3 uHorizonColor;
      uniform vec3 uSunGlowColor;
      uniform vec3 uSunDir;
      uniform float uGoldenFactor;
      varying vec3 vDir;
      void main() {
        vec3 d = normalize(vDir);
        float el = d.y;
        float above = max(el, 0.0);
        // Smooth exponential atmospheric haze veil: 1.0 at/below horizon -> 0.0 by ~14 deg elevation
        float mistAlpha = exp(-pow(above / 0.092, 1.58));
        if (mistAlpha < 0.002) discard;

        // Gentle azimuthal sun warmth strictly above horizon during golden hour/sunset
        vec2 hDir = normalize(vec2(d.x, d.z) + vec2(1e-5, 0.0));
        vec2 sDir = normalize(vec2(uSunDir.x, uSunDir.z) + vec2(1e-5, 0.0));
        float sunAlign = pow(max(dot(hDir, sDir), 0.0), 3.0);
        float sunBand = smoothstep(0.0, 0.05, el) * exp(-pow(above / 0.14, 1.4));
        vec3 col = mix(uHorizonColor, uSunGlowColor, uGoldenFactor * sunAlign * sunBand * 0.55);

        gl_FragColor = vec4(col, mistAlpha);
      }
    `,
  });
  const mesh = new THREE.Mesh(geo, mat);
  mesh.frustumCulled = false;
  mesh.renderOrder = -12;
  return mesh;
}

export class AtmosphereEngine {
  constructor(renderer, scene, camera, bundle) {
    this.renderer = renderer;
    this.scene = scene;
    this.camera = camera;
    this.planView = false;
    this.bundle = bundle;

    const meta = bundle?.meta || {};
    this.centerLat = Number(meta.center_lat ?? meta.projection?.center_lonlat?.[1] ?? 31.2635);
    this.centerLon = Number(meta.center_lon ?? meta.projection?.center_lonlat?.[0] ?? 34.80625);
    this.altitudeM = Number(meta.altitude_m ?? 295.0);

    this.seasons = {
      ...DEFAULT_SEASONS,
      ...(bundle?.seasons || {}),
    };
    this.weather = Array.isArray(bundle?.weather) ? bundle.weather : [];

    // Right-handed ENU -> ECEF basis: +X = East, +Y = Up, +Z = South (-Z = North)
    this.centerECEF = new Geodetic(
      radians(this.centerLon),
      radians(this.centerLat),
      this.altitudeM
    ).toECEF();

    const east = new THREE.Vector3();
    const north = new THREE.Vector3();
    const up = new THREE.Vector3();
    Ellipsoid.WGS84.getEastNorthUpVectors(this.centerECEF, east, north, up);
    const south = north.clone().negate(); // east x up = south => det(+1)

    this.worldToECEFMatrix = new THREE.Matrix4()
      .makeBasis(east, up, south)
      .setPosition(this.centerECEF);
    this.ecefToWorldMat3 = new THREE.Matrix3()
      .setFromMatrix4(this.worldToECEFMatrix)
      .transpose();
    this.ecefToWorldMat4 = new THREE.Matrix4().setFromMatrix3(this.ecefToWorldMat3);

    // Pre-allocated scratch math objects (zero per-frame GC!)
    this.sunDirECEF = new THREE.Vector3(0, 1, 0);
    this.moonDirECEF = new THREE.Vector3(0, -1, 0);
    this.sunDirWorld = new THREE.Vector3(0, 1, 0);
    this.moonDirWorld = new THREE.Vector3(0, -1, 0);
    this.eciToEcefMat4 = new THREE.Matrix4();
    this._sunPosScratch = new THREE.Vector3();
    this._colScratch1 = new THREE.Color();
    this._colScratch2 = new THREE.Color();
    this._colScratch3 = new THREE.Color();
    this._colScratch4 = new THREE.Color();
    this._bgColor = new THREE.Color();
    this._horizonColor = new THREE.Color(0.42, 0.48, 0.56);
    this._sunGlowColor = new THREE.Color(0.56, 0.30, 0.14);
    this._fogSat = new THREE.Fog(0x7c96b2, 1850, 4100);
    this._fogDark = new THREE.Fog(0x1d1e1c, 2100, 4400);

    // Runtime state
    this.season = 'summer';
    this.simSeconds = 23100; // 06:25
    this.basemap = 'satellite';
    this.mapMode = 'live';
    this.shadowsEnabled = true;
    this.atmosphereEnabled = true;

    this.takramReady = false;
    this.composerReady = false;
    this.textures = null;

    this.skyMaterial = null;
    this.skyMesh = null;
    this.starsMaterial = null;
    this.starsMesh = null;
    this.skyLight = null;
    this.sunLight = null;
    this.nightDirLight = null;
    this.darkRimLight = null;
    this.hemiFill = null;
    this.fallbackSky = null;
    this.horizonMistMesh = null;

    this.composer = null;
    this.renderPass = null;
    this.effectPass = null;
    this.aerialPerspective = null;
    this.toneMappingEffect = null;
    this.smaaEffect = null;

    // Dirty-flag shadow & SkyLightProbe throttling state (V6 perf + V8 adaptive fast time-lapse!)
    this.shadowCenter = new THREE.Vector3(0, 0, 0);
    this.shadowHalfSpan = 1480;
    this.playbackSpeed = 60;
    this._shadowAngleThresholdDeg = 0.15;
    this._probeAngleThresholdDeg = 0.3;
    this._lastShadowSunElev = -999;
    this._lastShadowSunAzim = -999;
    this._lastProbeSunElev = -999;
    this._lastProbeSunAzim = -999;

    this.climateState = {
      sunElevDeg: 80.2,
      sunAzimDeg: 177.5,
      isNight: false,
      tempC: 36.8,
      weatherLabel: 'Intense Negev sun',
      seasonLabel: this.seasons.summer.label,
      nightFactor: 0,
      goldenFactor: 0,
    };

    this._initBaseLights();
  }

  _initBaseLights() {
    // Architectural ground-bounce & Dark Canvas clay-slate ambient fill
    this.hemiFill = new THREE.HemisphereLight(0xbdd7f2, 0x8f7a62, 0.34);
    this.hemiFill.position.set(0, 1200, 0);
    this.scene.add(this.hemiFill);

    // Moonlit rim (Satellite night) / Clean shadow-free architectural key light (Dark Canvas)
    this.nightDirLight = new THREE.DirectionalLight(0x88b4e8, 0.0);
    this.nightDirLight.position.set(-900, 1500, 850);
    this.nightDirLight.castShadow = false;
    this.scene.add(this.nightDirLight);
    this.scene.add(this.nightDirLight.target);

    // Subtle secondary cool back-fill strictly for shadow-free Dark Canvas architectural form
    this.darkRimLight = new THREE.DirectionalLight(0x7ca2c4, 0.0);
    this.darkRimLight.position.set(1100, 900, -900);
    this.darkRimLight.castShadow = false;
    this.scene.add(this.darkRimLight);

    // Fallback procedural sky (hidden once Takram SkyMaterial activates or in Dark Canvas)
    this.fallbackSky = createFallbackSkyDome();
    this.scene.add(this.fallbackSky);

    // Silky atmospheric Horizon Mist Belt blending fogged distant desert into Takram sky
    this.horizonMistMesh = createHorizonMistBelt();
    this.horizonMistMesh.visible = false;
    this.scene.add(this.horizonMistMesh);

    // Primary SunDirectionalLight with crisp dirty-flagged 2048×2048 PCFSoftShadowMap (4x faster than 4096!)
    const maxTex = this.renderer.capabilities?.maxTextureSize || 2048;
    const shadowRes = Math.min(2048, maxTex);

    this.sunLight = new SunDirectionalLight({
      ellipsoid: Ellipsoid.WGS84,
      correctAltitude: true,
      distance: 2600,
    });
    this.sunLight.worldToECEFMatrix.copy(this.worldToECEFMatrix);
    this.sunLight.target.position.set(0, 0, 0);
    this.sunLight.castShadow = true;
    this.sunLight.shadow.mapSize.set(shadowRes, shadowRes);
    this.sunLight.shadow.camera.near = 250;
    this.sunLight.shadow.camera.far = 5400;
    this.sunLight.shadow.camera.left = -1480;
    this.sunLight.shadow.camera.right = 1480;
    this.sunLight.shadow.camera.top = 1280;
    this.sunLight.shadow.camera.bottom = -1280;
    this.sunLight.shadow.bias = -0.00045;
    this.sunLight.shadow.normalBias = 0.65;
    this.sunLight.shadow.radius = 2.2;
    this.sunLight.intensity = 2.85;
    this.scene.add(this.sunLight);
    this.scene.add(this.sunLight.target);

    // Dirty-flag shadows: never re-render shadow map on idle/orbit frames!
    this.renderer.shadowMap.autoUpdate = false;
    this.renderer.shadowMap.needsUpdate = true;

    // Physical SkyLightProbe
    this.skyLight = new SkyLightProbe({
      ellipsoid: Ellipsoid.WGS84,
      correctAltitude: true,
    });
    this.skyLight.worldToECEFMatrix.copy(this.worldToECEFMatrix);
    this.skyLight.position.set(0, 10, 0);
    this.skyLight.intensity = 1.65;
    this.scene.add(this.skyLight);
  }

  async init(atmosphereBaseUrl = './atmosphere/') {
    const isWebGL2 = Boolean(this.renderer.capabilities?.isWebGL2);
    if (!isWebGL2) {
      this._activateFallbackMode();
      this.update(this.simSeconds, this.season, true);
      return false;
    }

    try {
      const textures = await this._loadPrecomputedTextures(atmosphereBaseUrl);
      this.textures = textures;

      // Explicit assignment required in @takram/three-atmosphere@0.19.1 (ctor typo bug!)
      this.sunLight.transmittanceTexture = textures.transmittanceTexture;
      this.skyLight.irradianceTexture = textures.irradianceTexture;

      this.skyMaterial = new SkyMaterial({
        irradianceTexture: textures.irradianceTexture,
        scatteringTexture: textures.scatteringTexture,
        transmittanceTexture: textures.transmittanceTexture,
        ellipsoid: Ellipsoid.WGS84,
        correctAltitude: true,
        sun: true,
        moon: true,
        ground: false,
        lunarRadianceScale: 4.0,
        groundAlbedo: new THREE.Color(0, 0, 0),
      });
      this.skyMaterial.worldToECEFMatrix.copy(this.worldToECEFMatrix);

      this.skyMesh = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), this.skyMaterial);
      this.skyMesh.frustumCulled = false;
      this.skyMesh.renderOrder = 999;
      this.scene.add(this.skyMesh);

      try {
        const starUrl = atmosphereBaseUrl.replace(/\/?$/, '/') + 'stars.bin';
        const starsBuf = await new ArrayBufferLoader().loadAsync(starUrl);
        const starsGeo = new StarsGeometry(starsBuf);
        this.starsMaterial = new StarsMaterial({
          irradianceTexture: textures.irradianceTexture,
          scatteringTexture: textures.scatteringTexture,
          transmittanceTexture: textures.transmittanceTexture,
          ellipsoid: Ellipsoid.WGS84,
          correctAltitude: true,
          pointSize: 3.1,
          intensity: 14.0,
          background: true,
          ground: true,
        });
        this.starsMaterial.magnitudeRange.set(-0.5, 5.8);
        this.starsMaterial.worldToECEFMatrix.copy(this.worldToECEFMatrix);
        this.starsMaterial.depthWrite = false;
        this.starsMaterial.depthTest = true;

        this.starsMesh = new THREE.Points(starsGeo, this.starsMaterial);
        this.starsMesh.frustumCulled = false;
        this.starsMesh.renderOrder = 1000;
        this.starsMesh.matrixAutoUpdate = false;
        this.scene.add(this.starsMesh);
      } catch (_starErr) {
        // Non-fatal
      }

      this._initComposer(textures);
      this.takramReady = true;
      this.fallbackSky.visible = false;
      this.update(this.simSeconds, this.season, true);
      return true;
    } catch (_err) {
      this._activateFallbackMode();
      this.update(this.simSeconds, this.season, true);
      return false;
    }
  }

  _loadPrecomputedTextures(baseUrl) {
    return new Promise((resolve, reject) => {
      let settled = false;
      const timer = setTimeout(() => {
        if (!settled) {
          settled = true;
          reject(new Error('Atmosphere LUT load timed out'));
        }
      }, 20000);

      const loader = new PrecomputedTexturesLoader({
        format: 'binary',
        combinedScattering: true,
        higherOrderScattering: false,
      }).setType(this.renderer);

      loader.load(
        baseUrl,
        (textures) => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          resolve(textures);
        },
        undefined,
        (err) => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          reject(err || new Error('Failed to load precomputed atmosphere textures'));
        }
      );
    });
  }

  _initComposer(textures) {
    this.composer = new EffectComposer(this.renderer, {
      frameBufferType: THREE.HalfFloatType,
      multisampling: 0,
    });

    this.renderPass = new RenderPass(this.scene, this.camera);
    this.composer.addPass(this.renderPass);

    this.aerialPerspective = new AerialPerspectiveEffect(this.camera, {
      irradianceTexture: textures.irradianceTexture,
      scatteringTexture: textures.scatteringTexture,
      transmittanceTexture: textures.transmittanceTexture,
      ellipsoid: Ellipsoid.WGS84,
      correctAltitude: true,
      correctGeometricError: false,
      sunLight: false,
      skyLight: false,
      transmittance: true,
      inscatter: true,
      sky: false,
      sun: false,
      moon: false,
      ground: true,
    });
    this.aerialPerspective.worldToECEFMatrix.copy(this.worldToECEFMatrix);

    this.toneMappingEffect = new ToneMappingEffect({
      mode: ToneMappingMode.ACES_FILMIC,
    });

    this.smaaEffect = new SMAAEffect({
      preset: SMAAPreset.MEDIUM,
    });

    this.effectPass = new EffectPass(
      this.camera,
      this.aerialPerspective,
      this.toneMappingEffect,
      this.smaaEffect
    );
    this.effectPass.dithering = true;
    this.composer.addPass(this.effectPass);
    this.composerReady = true;
  }

  _activateFallbackMode() {
    this.takramReady = false;
    this.composerReady = false;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.06;
    if (this.skyMesh) this.skyMesh.visible = false;
    if (this.starsMesh) this.starsMesh.visible = false;
    if (this.fallbackSky) this.fallbackSky.visible = this.atmosphereEnabled;
  }

  markShadowsDirty() {
    if (this.shadowsEnabled && this.renderer?.shadowMap) {
      this.renderer.shadowMap.needsUpdate = true;
    }
  }

  isDirectLightweightMode() {
    // Bypass EffectComposer / HalfFloat / AerialPerspective whenever Atmosphere is OFF (including default Dark Canvas!)
    return this.planView || !this.atmosphereEnabled || !this.composerReady || !this.takramReady;
  }

  setPlanView(enabled) {
    this.planView = enabled;
    this._applyLightingAndSkyStyle();
    if (!enabled) this.markShadowsDirty();
  }

  setBasemap(basemap) {
    this.basemap = basemap === 'dark' ? 'dark' : 'satellite';
    this._applyLightingAndSkyStyle();
    this.markShadowsDirty();
  }

  setMapMode(mode) {
    this.mapMode = mode === 'heatmap' ? 'heatmap' : 'live';
    this._applyLightingAndSkyStyle();
  }

  setShadowsEnabled(enabled) {
    const next = Boolean(enabled);
    if (next !== this.shadowsEnabled) {
      this.shadowsEnabled = next;
      this.renderer.shadowMap.enabled = next;
      if (next) this.renderer.shadowMap.needsUpdate = true;
      this._applyLightingAndSkyStyle();
    }
  }

  setAtmosphereEnabled(enabled) {
    const next = Boolean(enabled);
    if (next !== this.atmosphereEnabled) {
      this.atmosphereEnabled = next;
      this._applyLightingAndSkyStyle();
    }
  }

  /**
   * Adaptively widens dirty-flag shadow & SkyLightProbe angle thresholds during fast
   * time-lapse playback (>= 500x) so 500x/1000x/2500x glides smoothly at 60fps without
   * rebuilding 2048x2048 shadow maps every frame while still sweeping shadows fluidly.
   */
  setPlaybackSpeed(spd) {
    const s = Math.max(1, Number(spd) || 60);
    const wasFast = this.playbackSpeed >= 500;
    this.playbackSpeed = s;
    const isFast = s >= 500;

    if (s >= 1800) {
      this._shadowAngleThresholdDeg = 1.2;
      this._probeAngleThresholdDeg = 1.6;
    } else if (isFast) {
      this._shadowAngleThresholdDeg = 0.9;
      this._probeAngleThresholdDeg = 1.2;
    } else {
      this._shadowAngleThresholdDeg = 0.15;
      this._probeAngleThresholdDeg = 0.3;
    }

    // Returning from fast time-lapse to normal speed snaps shadows & sky probe immediately to fine precision
    if (wasFast && !isFast) {
      this._lastShadowSunElev = -999;
      this._lastProbeSunElev = -999;
      this.markShadowsDirty();
    }
  }

  /**
   * Focuses & texel-snaps the 2048×2048 directional shadow frustum cleanly around the active view.
   * Only marks shadow map dirty if frustum shifts meaningfully (> 24m) so smooth camera orbits cost 0 shadow passes!
   */
  updateShadowFocus(targetWorld, cameraDist) {
    if (!this.sunLight || !this.shadowsEnabled || !this.sunLight.castShadow) return;

    const desiredSpan = clamp(cameraDist * 1.15, 760, 1520);
    const cam = this.sunLight.shadow.camera;
    const maxShiftX = Math.max(0, 1280 - desiredSpan * 0.62);
    const maxShiftZ = Math.max(0, 960 - desiredSpan * 0.62);
    const cx = clamp(targetWorld.x, -maxShiftX, maxShiftX);
    const cz = clamp(targetWorld.z, -maxShiftZ, maxShiftZ);

    // Quantize to 24m grid so gentle panning never triggers unnecessary shadow rebuilds
    const snap = 24.0;
    const sx = Math.round(cx / snap) * snap;
    const sz = Math.round(cz / snap) * snap;
    const qSpan = Math.round(desiredSpan / 48) * 48;

    const changed =
      Math.abs(sx - this.shadowCenter.x) >= 24.0 ||
      Math.abs(sz - this.shadowCenter.z) >= 24.0 ||
      Math.abs(cam.right - qSpan) >= 48.0;

    if (changed) {
      this.shadowCenter.set(sx, 0, sz);
      this.shadowHalfSpan = qSpan;
      this.sunLight.target.position.set(sx, 0, sz);
      this.sunLight.target.updateMatrixWorld();

      cam.left = -qSpan;
      cam.right = qSpan;
      cam.top = qSpan;
      cam.bottom = -qSpan;
      cam.updateProjectionMatrix();

      this._positionSunLight();
      this.markShadowsDirty();
    }
  }

  _positionSunLight() {
    if (!this.sunLight) return;
    const dir = this._sunPosScratch.copy(this.sunDirWorld);
    if (dir.y < 0.08 && dir.y > -0.1) {
      dir.y = 0.08;
      dir.normalize();
    }
    this.sunLight.position
      .copy(dir)
      .multiplyScalar(2600)
      .add(this.sunLight.target.position);
  }

  _computeTempAndWeather(simSeconds, seasonDef, sunElevDeg) {
    const h = ((simSeconds / 3600) % 24 + 24) % 24;
    let baseTemp;
    if (this.weather.length >= 24) {
      const i = Math.floor(h) % 24;
      const n = (i + 1) % 24;
      const f = h - Math.floor(h);
      baseTemp = this.weather[i].temp_c + (this.weather[n].temp_c - this.weather[i].temp_c) * f;
    } else {
      baseTemp = clamp(28.6 + 8.9 * Math.sin(((h - 8.2) * Math.PI) / 12), 19.5, 37.8);
    }

    const offset = Number(seasonDef.temp_offset_c || 0);
    const diurnalScale = seasonDef.id === 'winter' ? 0.72 : seasonDef.id === 'spring' ? 0.88 : 1.0;
    const meanSummer = 28.6;
    const tempC = Math.round((meanSummer + (baseTemp - meanSummer) * diurnalScale + offset) * 10) / 10;

    let label;
    if (sunElevDeg < -4) {
      label = seasonDef.id === 'winter' ? 'Crisp desert night' : 'Clear Negev night';
    } else if (sunElevDeg < 3) {
      label = h < 12 ? 'Desert sunrise' : 'Golden desert dusk';
    } else if (sunElevDeg < 16) {
      label = h < 12 ? 'Cool morning sun' : 'Golden late afternoon';
    } else if (tempC >= 33.5) {
      label = 'Intense Negev sun';
    } else if (tempC >= 26) {
      label = 'Bright desert sun';
    } else if (tempC >= 18) {
      label = 'Mild sunny sky';
    } else {
      label = 'Crisp winter sun';
    }

    return { tempC, weatherLabel: label };
  }

  update(simSeconds, season = this.season, forceFull = false) {
    this.simSeconds = ((Number(simSeconds) % 86400) + 86400) % 86400;
    const seasonChanged = Boolean(season && this.seasons[season] && season !== this.season);
    if (season && this.seasons[season]) {
      this.season = season;
    }

    const seasonDef = this.seasons[this.season] || DEFAULT_SEASONS.summer;
    const utcMidnightMs = parseIsoUtcMidnight(seasonDef.date_iso);
    const utcOffsetH = Number(seasonDef.utc_offset_h ?? 3);
    const utcMs = utcMidnightMs + (this.simSeconds - utcOffsetH * 3600) * 1000;
    const date = new Date(utcMs);

    getSunDirectionECEF(date, this.sunDirECEF);
    getMoonDirectionECEF(date, this.moonDirECEF);
    getECIToECEFRotationMatrix(date, this.eciToEcefMat4);

    this.sunDirWorld.copy(this.sunDirECEF).applyMatrix3(this.ecefToWorldMat3).normalize();
    this.moonDirWorld.copy(this.moonDirECEF).applyMatrix3(this.ecefToWorldMat3).normalize();

    const sunElevDeg = Math.asin(clamp(this.sunDirWorld.y, -1, 1)) * RAD2DEG;
    const sunAzimDeg = ((Math.atan2(this.sunDirWorld.x, -this.sunDirWorld.z) * RAD2DEG) + 360) % 360;
    const isNight = sunElevDeg < -2.0;

    const nightFactor = smoothstep(3.0, -5.5, sunElevDeg);
    const goldenFactor =
      smoothstep(-2.5, 5.5, sunElevDeg) * (1.0 - smoothstep(10.0, 26.0, sunElevDeg));

    const { tempC, weatherLabel } = this._computeTempAndWeather(this.simSeconds, seasonDef, sunElevDeg);

    this.climateState = {
      sunElevDeg: Math.round(sunElevDeg * 10) / 10,
      sunAzimDeg: Math.round(sunAzimDeg * 10) / 10,
      isNight,
      tempC,
      weatherLabel,
      seasonLabel: seasonDef.label,
      nightFactor,
      goldenFactor,
    };

    if (this.skyMaterial) {
      this.skyMaterial.sunDirection.copy(this.sunDirECEF);
      this.skyMaterial.moonDirection.copy(this.moonDirECEF);
    }
    if (this.starsMaterial && this.starsMesh) {
      this.starsMaterial.sunDirection.copy(this.sunDirECEF);
      this.starsMesh.matrix.multiplyMatrices(this.ecefToWorldMat4, this.eciToEcefMat4);
      this.starsMesh.matrixWorldNeedsUpdate = true;
    }
    if (this.aerialPerspective) {
      this.aerialPerspective.sunDirection.copy(this.sunDirECEF);
      this.aerialPerspective.moonDirection.copy(this.moonDirECEF);
    }

    const isLightFreeDark = this.basemap === 'dark' && !this.atmosphereEnabled;

    // Angular distance helper handling 0/360 azimuth wrap cleanly
    const azimDelta = (a, b) => {
      const raw = Math.abs(a - b) % 360;
      return raw > 180 ? 360 - raw : raw;
    };

    // Dirty-flag shadow rebuild using speed-adaptive angle threshold (0.15° normal, 0.9°+ at >=500x!)
    const dShadow = Math.hypot(
      sunElevDeg - this._lastShadowSunElev,
      azimDelta(sunAzimDeg, this._lastShadowSunAzim)
    );
    const shadowAngleDirty = forceFull || seasonChanged || dShadow > this._shadowAngleThresholdDeg;

    if (this.sunLight && !isLightFreeDark) {
      this.sunLight.sunDirection.copy(this.sunDirECEF);
      if (this.takramReady && this.sunLight.transmittanceTexture) {
        if (shadowAngleDirty) this.sunLight.update();
      } else {
        const warmT = clamp(1.0 - sunElevDeg / 22.0, 0, 1);
        this.sunLight.color.setRGB(1.45, 1.35 - warmT * 0.52, 1.22 - warmT * 0.85);
      }
      if (shadowAngleDirty) {
        this._positionSunLight();
        this._lastShadowSunElev = sunElevDeg;
        this._lastShadowSunAzim = sunAzimDeg;
        this.markShadowsDirty();
      }
    }

    // Throttle CPU SkyLightProbe spherical-harmonics updates using speed-adaptive threshold (0.3° normal, 1.2°+ at >=500x!)
    const dProbe = Math.hypot(
      sunElevDeg - this._lastProbeSunElev,
      azimDelta(sunAzimDeg, this._lastProbeSunAzim)
    );
    if (this.skyLight && !isLightFreeDark && (forceFull || seasonChanged || dProbe > this._probeAngleThresholdDeg)) {
      this.skyLight.sunDirection.copy(this.sunDirECEF);
      if (this.takramReady && this.skyLight.irradianceTexture) {
        this.skyLight.update();
      }
      this._lastProbeSunElev = sunElevDeg;
      this._lastProbeSunAzim = sunAzimDeg;
    }

    this._applyLightingAndSkyStyle();
    return this.climateState;
  }

  _applyLightingAndSkyStyle() {
    const { sunElevDeg, nightFactor, goldenFactor } = this.climateState;
    const isDark = this.basemap === 'dark';
    const isHeat = this.mapMode === 'heatmap';
    const useAtmo = this.atmosphereEnabled && this.takramReady && !isDark;

    // ------------------------------------------------------------------------
    // CLEAN LIGHT-FREE DARK CANVAS MODE (Zero Atmosphere, Zero Sun/Shadows!)
    // ------------------------------------------------------------------------
    if (this.planView || (isDark && !this.atmosphereEnabled)) {
      this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
      this.renderer.toneMappingExposure = 1.06;
      this.renderer.shadowMap.enabled = false;

      this.sunLight.intensity = 0;
      this.sunLight.castShadow = false;
      this.skyLight.intensity = 0;

      // Soft neutral fill exposes the wall relief without coloring the material palette.
      this.hemiFill.color.setHex(0xe3e1d9);
      this.hemiFill.groundColor.setHex(0x767874);
      this.hemiFill.intensity = isHeat ? 0.92 : 1.06;

      this.nightDirLight.position.set(-900, 1500, 850);
      this.nightDirLight.color.setHex(0xfffaf1);
      this.nightDirLight.intensity = isHeat ? 0.95 : 1.15;

      this.darkRimLight.color.setHex(0xedeeeb);
      this.darkRimLight.intensity = isHeat ? 0.35 : 0.48;

      if (this.skyMesh) this.skyMesh.visible = false;
      if (this.starsMesh) this.starsMesh.visible = false;
      if (this.fallbackSky) this.fallbackSky.visible = false;
      if (this.horizonMistMesh) this.horizonMistMesh.visible = false;
      this.scene.background = this._bgColor.setHex(0x1d1e1c);
      this._fogDark.color.setHex(0x1d1e1c);
      this.scene.fog = this.planView ? null : this._fogDark;
      if (this.planView) {
        // Uniform illumination keeps the basemap legible at every zoom and hour.
        this.hemiFill.color.setHex(0xffffff);
        this.hemiFill.groundColor.setHex(0xffffff);
        this.hemiFill.intensity = isDark ? 1.65 : 2.5;
        this.nightDirLight.intensity = 0;
        this.darkRimLight.intensity = 0;
      }
      return;
    }

    // ------------------------------------------------------------------------
    // PHYSICALLY BASED SATELLITE AERIAL / ATMOSPHERE MODE
    // ------------------------------------------------------------------------
    this.darkRimLight.intensity = 0;
    const useDirect = this.isDirectLightweightMode();
    if (useDirect) {
      this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
      this.renderer.toneMappingExposure = 1.06;
    } else {
      this.renderer.toneMapping = THREE.NoToneMapping;
    }
    this.renderer.shadowMap.enabled = this.shadowsEnabled;

    // 1. Direct Sun Light intensity (physically calibrated for ACES_FILMIC + Takram LUTs)
    const dayVisibility = smoothstep(-1.2, 4.5, sunElevDeg);
    const baseSunGain = isDark ? (isHeat ? 1.05 : 1.55) : 2.28;
    const goldenBoost = 1.0 + goldenFactor * 0.28;
    this.sunLight.intensity = baseSunGain * goldenBoost * dayVisibility;
    this.sunLight.castShadow = this.shadowsEnabled && sunElevDeg > 1.4;

    // 2. Takram SkyLightProbe indirect diffuse bounce
    const skyBase = isDark ? 0.95 : 1.55;
    this.skyLight.intensity = skyBase * (1.0 - nightFactor * 0.88);

    // 3. Moonlit night rim + hemisphere desert ground bounce
    const moonAbove = this.moonDirWorld.y > 0.14;
    if (moonAbove) {
      this.nightDirLight.position.copy(this.moonDirWorld).multiplyScalar(2200);
    } else {
      this.nightDirLight.position.set(-1100, 1500, -800);
    }
    this.nightDirLight.intensity = (isDark ? 0.52 : 0.68) * nightFactor;
    this.nightDirLight.color.setHex(isDark ? 0x6c96c9 : 0x7ba8df);

    const dayHemiSky = this._colScratch1.setHex(isDark ? 0x48647d : 0xbdd7f2);
    const dayHemiGnd = this._colScratch2.setHex(isDark ? 0x16212b : 0x99836a);
    const nightHemiSky = this._colScratch3.setHex(isDark ? 0x1b2e47 : 0x2a456e);
    const nightHemiGnd = this._colScratch4.setHex(isDark ? 0x0b121a : 0x152030);

    this.hemiFill.color.copy(dayHemiSky).lerp(nightHemiSky, nightFactor);
    this.hemiFill.groundColor.copy(dayHemiGnd).lerp(nightHemiGnd, nightFactor);
    const dayHemiInt = isDark ? 0.34 : 0.34;
    const nightHemiInt = isDark ? 0.58 : 0.78;
    this.hemiFill.intensity = dayHemiInt + (nightHemiInt - dayHemiInt) * nightFactor;

    // 4. Compute exact luminous linear HDR Horizon Mist & Distance Fog color synced to solar cycle
    // Midday: airy pale desert-sky mist; Sunset: warm golden-peach haze; Night: deep Negev midnight navy!
    const hDay = this._colScratch1.setRGB(0.42, 0.49, 0.58);
    const hGold = this._colScratch2.setRGB(0.40, 0.24, 0.14);
    const hNight = this._colScratch3.setRGB(0.012, 0.020, 0.038);
    this._horizonColor
      .copy(hDay)
      .lerp(hGold, goldenFactor * 0.92)
      .lerp(hNight, nightFactor);

    // Sync scene.fog color 1:1 with Horizon Mist Belt so groundSkirt meets mist belt with ZERO pixel seam!
    this._fogSat.color.copy(this._horizonColor);
    this.scene.fog = isDark ? this._fogDark : this._fogSat;

    if (this.horizonMistMesh) {
      const showMist = !isDark && this.atmosphereEnabled;
      this.horizonMistMesh.visible = showMist;
      if (showMist) {
        const u = this.horizonMistMesh.material.uniforms;
        u.uHorizonColor.value.copy(this._horizonColor);
        u.uSunGlowColor.value.setRGB(0.60, 0.31, 0.14).lerp(hNight, nightFactor);
        u.uSunDir.value.copy(this.sunDirWorld);
        u.uGoldenFactor.value = goldenFactor;
      }
    }

    // 5. Takram Sky & Stars (flat planetary ground slab disabled -> silky HorizonMistBelt handles el <= 0!)
    if (this.skyMaterial && this.skyMesh) {
      this.skyMaterial.groundAlbedo.setRGB(0, 0, 0);
      this.skyMesh.visible = this.takramReady && this.atmosphereEnabled;
    }

    if (this.starsMesh && this.starsMaterial) {
      this.starsMesh.visible = this.takramReady && this.atmosphereEnabled && sunElevDeg < 9.0;
      const starBoost = smoothstep(6.0, -5.0, sunElevDeg);
      this.starsMaterial.intensity = 3.5 + starBoost * 14.5;
      this.starsMaterial.pointSize = 2.4 + starBoost * 1.1;
    }

    // 6. AerialPerspectiveEffect atmospheric haze control
    if (this.aerialPerspective) {
      const enableAerial = this.atmosphereEnabled && !(isDark && isHeat);
      this.aerialPerspective.transmittance = enableAerial;
      this.aerialPerspective.inscatter = enableAerial;
    }

    // 7. Scene background / fallback sky
    if (!this.atmosphereEnabled) {
      if (this.fallbackSky) this.fallbackSky.visible = false;
      this.scene.background = this._bgColor.copy(
        isDark ? this._colScratch4.setHex(0x1d1e1c) : this._horizonColor
      );
    } else if (!this.takramReady) {
      this.scene.background = null;
      if (this.fallbackSky) {
        this.fallbackSky.visible = true;
        const u = this.fallbackSky.material.uniforms;
        u.uSunDir.value.copy(this.sunDirWorld);
        u.uZenithColor.value
          .setHex(0x2862b0)
          .lerp(this._colScratch1.setHex(0x2d4375), goldenFactor)
          .lerp(this._colScratch2.setHex(0x060c18), nightFactor);
        u.uHorizonColor.value
          .setHex(0xd0e2f0)
          .lerp(this._colScratch1.setHex(0xe8894c), goldenFactor)
          .lerp(this._colScratch2.setHex(0x132036), nightFactor);
        u.uGroundColor.value
          .setHex(isDark ? 0x1d1e1c : 0x7d6d58)
          .lerp(this._colScratch1.setHex(0x090f18), nightFactor);
      }
    } else {
      this.scene.background = null;
      if (this.fallbackSky) this.fallbackSky.visible = false;
    }
    void useAtmo;
  }

  getClimateState() {
    const c = this.climateState;
    return {
      sunElevDeg: c.sunElevDeg,
      sunAzimDeg: c.sunAzimDeg,
      isNight: c.isNight,
      tempC: c.tempC,
      weatherLabel: c.weatherLabel,
      seasonLabel: c.seasonLabel,
    };
  }

  getNightFactor() {
    return this.climateState.nightFactor;
  }

  getGoldenFactor() {
    return this.climateState.goldenFactor;
  }

  resize(width, height) {
    if (this.composer) {
      this.composer.setSize(width, height);
    }
  }

  render(dt, camera, focusDistance) {
    // Keep the point of interest in clear air when the orbit pulls back to fit the district.
    if (this.scene.fog) {
      const dark = this.scene.fog === this._fogDark;
      this.scene.fog.near = Math.max(dark ? 2100 : 1850, focusDistance * 1.2);
      this.scene.fog.far = this.scene.fog.near + (dark ? 2300 : 2250);
    }
    // Keep camera-centered Horizon Mist Belt & fallback dome anchored at infinity around viewer
    if (this.horizonMistMesh && this.horizonMistMesh.visible) {
      this.horizonMistMesh.position.copy(this.camera.position);
    }
    if (this.fallbackSky && this.fallbackSky.visible) {
      this.fallbackSky.position.copy(this.camera.position);
    }

    // Direct lightweight path whenever Atmosphere is OFF (e.g. Dark Canvas) — zero FBO / postprocessing cost!
    if (this.isDirectLightweightMode()) {
      this.renderer.render(this.scene, camera);
      return;
    }

    try {
      this.composer.render(dt);
    } catch (_err) {
      this._activateFallbackMode();
      this.renderer.render(this.scene, camera);
    }
  }

  dispose() {
    try {
      this.composer?.dispose();
      this.aerialPerspective?.dispose();
      this.toneMappingEffect?.dispose();
      this.smaaEffect?.dispose();
      this.skyMaterial?.dispose();
      this.skyMesh?.geometry?.dispose();
      this.starsMaterial?.dispose();
      this.starsMesh?.geometry?.dispose();
      this.fallbackSky?.geometry?.dispose();
      this.fallbackSky?.material?.dispose();
      this.horizonMistMesh?.geometry?.dispose();
      this.horizonMistMesh?.material?.dispose();
      if (this.textures) {
        for (const tex of Object.values(this.textures)) {
          tex?.dispose?.();
        }
      }
    } catch (_e) {
      // ignore disposal errors
    }
  }
}
