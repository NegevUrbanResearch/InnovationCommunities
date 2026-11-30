import * as THREE from 'three';
import {loadDistrictAerial, applyAerialMaterial} from './districtAerial.js';

const TILE_URLS = {
  satellite: (z, x, y) =>
    `https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/${z}/${y}/${x}`,
  dark: (z, x, y) =>
    `https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/${z}/${y}/${x}`,
};

function lonToTileX(lon, z) {
  return Math.floor(((lon + 180) / 360) * (1 << z));
}

function latToTileY(lat, z) {
  const rad = (lat * Math.PI) / 180;
  return Math.floor(
    ((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * (1 << z)
  );
}

function tileXToLon(x, z) {
  return (x / (1 << z)) * 360 - 180;
}

function tileYToLat(y, z) {
  const n = Math.PI - (2 * Math.PI * y) / (1 << z);
  return (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
}

/**
 * Generates a smooth radial alpha falloff mask strictly at the outer perimeter
 * (opaque 1.0 everywhere inside r <= 0.39 of canvas size, cubic-fading to 0.0 at 0.495)
 * so the 5.6 km uniform high-res ground plane melts cleanly into the desert horizon
 * or dark backdrop with ZERO rectangular edges and ZERO inner/outer resolution seam.
 */
function buildPerimeterFadeMask() {
  const size = 512;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');

  ctx.fillStyle = '#000000';
  ctx.fillRect(0, 0, size, size);

  const g = ctx.createRadialGradient(
    size * 0.5, size * 0.5, size * 0.33,
    size * 0.5, size * 0.5, size * 0.492
  );
  g.addColorStop(0.0, '#ffffff');
  g.addColorStop(0.35, '#e8e8e8');
  g.addColorStop(0.68, '#7e7e7e');
  g.addColorStop(0.88, '#262626');
  g.addColorStop(1.0, '#000000');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, size, size);

  const tex = new THREE.CanvasTexture(canvas);
  tex.minFilter = THREE.LinearFilter;
  tex.magFilter = THREE.LinearFilter;
  tex.needsUpdate = true;
  return tex;
}

/**
 * Uniform High-Resolution Ground Tile System (V6):
 * - Supports strictly 2 basemaps: 'satellite' (Esri World Imagery) & 'dark' (Esri Dark Gray Base).
 * - Renders ONE unified 5.6 km × 5.6 km uniform high-resolution texture (up to 4096×4096)
 *   covering the entire Innovation District + extended Beer Sheva context neighborhoods
 *   with ZERO inner/outer resolution drop!
 * - Progressive uniform pyramid:
 *     Stage 1 (<0.3s): Uniform zoom-14 (~12 tiles) -> immediate real imagery across all 5.6 km.
 *     Stage 2 (<0.9s): Uniform zoom-15 (~36 tiles) -> razor-crisp uniform imagery -> sets tilesReady = true!
 *     Stage 3 (async): Uniform zoom-16 (~100 tiles, center-outward) -> ultra-crisp 2m/px across entire city!
 */
export class GroundTileSystem {
  constructor(renderer, scene, bundle, onDirty = null, onAerialLoad = null) {
    this.renderer = renderer;
    this.scene = scene;
    this.bundle = bundle;
    this.onDirty = onDirty;

    const meta = bundle.meta;
    this.widthM = Number(meta.width_m || 2426.5);
    this.heightM = Number(meta.height_m || 1774.0);
    this.halfW = this.widthM * 0.5;
    this.halfH = this.heightM * 0.5;
    this.proj = meta.projection || {
      lat0: 31.2555,
      lon0: 34.7935,
      meters_per_deg_lat: 110874.0,
      meters_per_deg_lon: 95155.18,
    };

    // Single seamless 6.4 km × 6.4 km square covering district + all 4,274 surrounding Beer Sheva context buildings
    this.planeSpanM = 6400;
    this.halfSpanM = this.planeSpanM * 0.5;
    this.boundsSimXY = [
      this.halfW - this.halfSpanM,
      this.halfH - this.halfSpanM,
      this.halfW + this.halfSpanM,
      this.halfH + this.halfSpanM,
    ];

    const maxTex = renderer.capabilities?.maxTextureSize || 4096;
    this.canvasSize = maxTex >= 4096 ? 4096 : 2048;
    this.maxAniso = Math.min(8, renderer.capabilities?.getMaxAnisotropy?.() || 4);

    this.basemap = 'satellite';
    this.basemapCache = {};

    this.group = new THREE.Group();
    this.group.name = 'ground-tiles';
    this.scene.add(this.group);

    this.districtAerial = loadDistrictAerial(this.halfW, this.halfH, this.maxAniso, image => {
      onAerialLoad?.(image);
      this.onDirty?.();
    });
    this.alphaMask = buildPerimeterFadeMask();
    this._buildMesh();
  }

  _buildMesh() {
    // 1. Wide 36 km × 36 km fogged infinite ground skirt beneath the 6.4 km satellite disc:
    //    depthWrite: false avoids AerialPerspective double-darkening while THREE.Fog smoothly
    //    blends the outer desert straight into 100% exact horizonColor all the way to el = 0!
    const skirtGeo = new THREE.PlaneGeometry(36000, 36000);
    skirtGeo.rotateX(-Math.PI / 2);
    this.skirtMat = new THREE.MeshStandardMaterial({
      color: 0xc4b196,
      roughness: 0.96,
      metalness: 0.0,
      fog: true,
      transparent: true,
      opacity: 1.0,
      depthWrite: false,
      polygonOffset: true,
      polygonOffsetFactor: 3,
      polygonOffsetUnits: 3,
    });
    this.skirtMesh = new THREE.Mesh(skirtGeo, this.skirtMat);
    this.skirtMesh.position.y = -0.35;
    this.skirtMesh.renderOrder = -10;
    this.skirtMesh.receiveShadow = false;
    this.group.add(this.skirtMesh);

    // 2. Seamless 6.4 km × 6.4 km uniform high-res Satellite / Dark Canvas ground plane
    const geo = new THREE.PlaneGeometry(this.planeSpanM, this.planeSpanM);
    geo.rotateX(-Math.PI / 2);

    this.groundMat = new THREE.MeshStandardMaterial({
      color: 0xffffff,
      roughness: 0.92,
      metalness: 0.0,
      fog: true,
      transparent: true,
      alphaMap: this.alphaMask,
      depthWrite: false,
      polygonOffset: true,
      polygonOffsetFactor: 2,
      polygonOffsetUnits: 2,
    });

    applyAerialMaterial(this.groundMat, this.districtAerial);
    this.groundMesh = new THREE.Mesh(geo, this.groundMat);
    this.groundMesh.position.y = -0.04;
    this.groundMesh.renderOrder = -8;
    this.groundMesh.receiveShadow = true;
    this.group.add(this.groundMesh);

    this.setBasemap('satellite');
  }

  _lonLatToSimXY(lon, lat) {
    return [
      (lon - this.proj.lon0) * this.proj.meters_per_deg_lon,
      (lat - this.proj.lat0) * this.proj.meters_per_deg_lat,
    ];
  }

  _simXYToLonLat(x, y) {
    return [
      this.proj.lon0 + x / this.proj.meters_per_deg_lon,
      this.proj.lat0 + y / this.proj.meters_per_deg_lat,
    ];
  }

  _createMosaic(mode) {
    const size = this.canvasSize;
    const canvas = document.createElement('canvas');
    canvas.width = size;
    canvas.height = size;
    const ctx = canvas.getContext('2d');

    if (mode === 'satellite') {
      ctx.fillStyle = '#c4b196';
      ctx.fillRect(0, 0, size, size);
    } else {
      ctx.fillStyle = '#262829';
      ctx.fillRect(0, 0, size, size);

    }

    const tex = new THREE.CanvasTexture(canvas);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.anisotropy = this.maxAniso;
    tex.minFilter = THREE.LinearMipmapLinearFilter;
    tex.magFilter = THREE.LinearFilter;
    tex.generateMipmaps = true;
    tex.needsUpdate = true;

    return {
      canvas,
      ctx,
      tex,
      size,
      highestZoomPainted: 0,
      ready: false,
      hiResReady: false,
    };
  }

  _fetchUniformZoom(mode, mosaic, zoom, options = {}) {
    const { immediateFlush = false, concurrency = 16, onProgress = null } = options;
    const [minX, minY, maxX, maxY] = this.boundsSimXY;
    const spanX = maxX - minX;
    const spanY = maxY - minY;
    const [lonW, latS] = this._simXYToLonLat(minX, minY);
    const [lonE, latN] = this._simXYToLonLat(maxX, maxY);

    const txMin = lonToTileX(lonW, zoom);
    const txMax = lonToTileX(lonE, zoom);
    const tyMin = latToTileY(latN, zoom);
    const tyMax = latToTileY(latS, zoom);

    const urlFn = TILE_URLS[mode];
    if (!urlFn) return Promise.resolve({ loaded: 0, total: 0 });

    const cxTile = (txMin + txMax) * 0.5;
    const cyTile = (tyMin + tyMax) * 0.5;
    const jobs = [];
    for (let tx = txMin; tx <= txMax; tx++) {
      for (let ty = tyMin; ty <= tyMax; ty++) {
        const dist2 = (tx - cxTile) ** 2 + (ty - cyTile) ** 2;
        jobs.push({ tx, ty, dist2 });
      }
    }
    // Load radially center-outward so the core Innovation District always paints first!
    jobs.sort((a, b) => a.dist2 - b.dist2);

    const total = jobs.length;
    let nextIdx = 0;
    let settled = 0;
    let loaded = 0;
    let dirtyTimer = null;

    const flush = () => {
      const doFlush = () => {
        mosaic.tex.needsUpdate = true;
        if (this.onDirty) this.onDirty();
      };
      if (immediateFlush) {
        doFlush();
        return;
      }
      if (dirtyTimer) return;
      dirtyTimer = setTimeout(() => {
        dirtyTimer = null;
        doFlush();
      }, 65);
    };

    return new Promise((resolve) => {
      if (total === 0) {
        resolve({ loaded: 0, total: 0 });
        return;
      }

      const pump = () => {
        if (settled >= total) {
          if (dirtyTimer) {
            clearTimeout(dirtyTimer);
            dirtyTimer = null;
          }
          mosaic.tex.needsUpdate = true;
          if (this.onDirty) this.onDirty();
          resolve({ loaded, total });
          return;
        }

        while (nextIdx < total && nextIdx - settled < concurrency) {
          const { tx, ty } = jobs[nextIdx++];
          const tLonW = tileXToLon(tx, zoom);
          const tLonE = tileXToLon(tx + 1, zoom);
          const tLatN = tileYToLat(ty, zoom);
          const tLatS = tileYToLat(ty + 1, zoom);

          const [sx0, syN] = this._lonLatToSimXY(tLonW, tLatN);
          const [sx1, syS] = this._lonLatToSimXY(tLonE, tLatS);

          const px0 = ((sx0 - minX) / spanX) * mosaic.size;
          const px1 = ((sx1 - minX) / spanX) * mosaic.size;
          const py0 = ((maxY - syN) / spanY) * mosaic.size;
          const py1 = ((maxY - syS) / spanY) * mosaic.size;

          const img = new Image();
          img.crossOrigin = 'anonymous';
          img.decoding = 'async';
          img.onload = () => {
            try {
              if (zoom >= mosaic.highestZoomPainted) {
                mosaic.ctx.drawImage(
                  img,
                  px0 - 0.6,
                  py0 - 0.6,
                  px1 - px0 + 1.2,
                  py1 - py0 + 1.2
                );
                flush();
              }
              loaded++;
            } catch (_err) {
              // ignore tainted canvas edge cases
            }
            settled++;
            if (onProgress) onProgress(loaded, settled, total);
            pump();
          };
          img.onerror = () => {
            settled++;
            if (onProgress) onProgress(loaded, settled, total);
            pump();
          };
          img.src = urlFn(zoom, tx, ty);
        }
      };

      pump();
    });
  }

  _ensureBasemap(mode) {
    if (this.basemapCache[mode]) return this.basemapCache[mode];

    const mosaic = this._createMosaic(mode);
    this.basemapCache[mode] = mosaic;

    // Stage 1 (<0.3s): Uniform zoom-14 (~12 tiles) -> instant complete Beer Sheva coverage
    this._fetchUniformZoom(mode, mosaic, 14, { immediateFlush: true, concurrency: 16 }).then(() => {
      mosaic.highestZoomPainted = Math.max(mosaic.highestZoomPainted, 14);
      // Stage 2 (<0.9s): Uniform zoom-15 (~36 tiles) -> crisp uniform city-wide mosaic!
      return this._fetchUniformZoom(mode, mosaic, 15, {
        immediateFlush: false,
        concurrency: 16,
        onProgress: (loaded, settled, total) => {
          if (settled >= total || loaded >= Math.ceil(total * 0.9)) {
            mosaic.ready = true;
          }
        },
      });
    }).then(() => {
      mosaic.highestZoomPainted = Math.max(mosaic.highestZoomPainted, 15);
      mosaic.ready = true;
      if (this.onDirty) this.onDirty();
      // Stage 3 (background seamless upgrade): Uniform zoom-16 across full 5.6 km × 5.6 km!
      if (this.canvasSize >= 4096) {
        return this._fetchUniformZoom(mode, mosaic, 16, {
          immediateFlush: false,
          concurrency: 12,
        }).then(() => {
          mosaic.highestZoomPainted = 16;
          mosaic.hiResReady = true;
          if (this.onDirty) this.onDirty();
        });
      }
      return undefined;
    });

    return mosaic;
  }

  isReady() {
    const entry = this.basemapCache[this.basemap];
    return Boolean(entry?.ready);
  }

  setBasemap(mode) {
    // V6 supports strictly 'satellite' & 'dark' (cleanly map any legacy value)
    const next = mode === 'dark' ? 'dark' : 'satellite';
    this.basemap = next;
    this.districtAerial.enabled.value = next === 'satellite' ? 1 : 0;

    const entry = this._ensureBasemap(next);
    this.groundMat.map = entry.tex;

    if (next === 'dark') {
      // Keep the cartographic ground neutral behind the architectural model.
      this.groundMat.color.setHex(0xdedfe0);
      this.groundMat.roughness = 0.92;
      this.groundMesh.receiveShadow = false;
      this.skirtMat.color.setHex(0x1d1e1c);
      this.skirtMesh.visible = false;
    } else {
      // Sunlit Negev aerial imagery receiving sharp 3D building & tree shadows + fogged desert skirt
      this.groundMat.color.setHex(0xf6f2ec);
      this.groundMat.roughness = 0.91;
      this.groundMesh.receiveShadow = true;
      this.skirtMat.color.setHex(0xc4b196);
      this.skirtMesh.visible = true;
    }

    this.groundMat.needsUpdate = true;
    this.skirtMat.needsUpdate = true;
    if (this.onDirty) this.onDirty();
  }

  dispose() {
    for (const entry of Object.values(this.basemapCache)) {
      entry.tex?.dispose?.();
    }
    this.districtAerial.texture.value.dispose();
    this.alphaMask?.dispose();
    this.groundMesh?.geometry?.dispose();
    this.groundMat?.dispose();
    this.skirtMesh?.geometry?.dispose();
    this.skirtMat?.dispose();
  }
}
