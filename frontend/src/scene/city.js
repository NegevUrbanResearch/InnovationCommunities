import * as THREE from 'three';
import {applyAerialMaterial, sampleCanopy} from './districtAerial.js';
import { mergeGeometries } from 'three/examples/jsm/utils/BufferGeometryUtils.js';

/**
 * Curated architectural palettes for Satellite Aerial (warm Negev stone/glass/terracotta)
 * and Dark Canvas (sleek light-free clay-slate architectural model).
 * ZERO painted daytime window textures — pure matte surfaces with baked vertex AO!
 */
// Dark canvas describes development status & land use. Role and origin colors belong to agents.
const DARK_BUILDINGS = {
  existing: { wall: 0x767774, roof: 0x81827c, plan: 0x666965 },
  context:  { wall: 0x646660, roof: 0x646660, plan: 0x4d504e },
};

const DARK_LANDUSE = {
  mixed_use: { legend: '#c88b65', plan: 0xc88b65, wall: 0xb57a55, roof: 0xd69b75 },
  housing:   { legend: '#bfa56e', plan: 0xbfa56e, wall: 0xab925d, roof: 0xcfba86 },
  academic:  { legend: '#6e9b8f', plan: 0x6e9b8f, wall: 0x5e877c, roof: 0x82afa3 },
  office:    { legend: '#6684a3', plan: 0x6684a3, wall: 0x577391, roof: 0x7b99b8 },
  civic:     { legend: '#a67587', plan: 0xa67587, wall: 0x926375, roof: 0xb8899b },
};

const CAT_TO_DARK_LANDUSE = {
  mixed_use_infill:   'mixed_use',
  mixed_use_highrise: 'mixed_use',
  commercial:         'mixed_use',
  residential:        'housing',
  dormitory:          'housing',
  bgu_academic:       'academic',
  bgu_student_center: 'academic',
  soroka_hospital:    'academic',
  office_tower:       'office',
  gavyam_tech:        'office',
  kindergarten:       'civic',
  station:            'civic',
  other:              'civic',
};

const CAT_STYLES = {
  bgu_academic: {
    wallHex: 0xd9cfc1,
    roofHex: 0xe6dfd3,
    roughness: 0.84,
    metalness: 0.03,
    emissiveKind: 'institutional',
    nightEmissiveHex: 0xffcf82,
    nightGain: 0.42,
  },
  bgu_student_center: {
    wallHex: 0xd1c6b7,
    roofHex: 0xe2d9cc,
    roughness: 0.80,
    metalness: 0.04,
    emissiveKind: 'institutional',
    nightEmissiveHex: 0xffc76e,
    nightGain: 0.78,
  },
  soroka_hospital: {
    wallHex: 0xd5d2c8,
    roofHex: 0xe0ddd3,
    roughness: 0.78,
    metalness: 0.05,
    emissiveKind: 'hospital',
    nightEmissiveHex: 0xcceeff,
    nightGain: 0.68,
  },
  gavyam_tech: {
    wallHex: 0x8ea9bf,
    roofHex: 0xc2ccd4,
    roughness: 0.30,
    metalness: 0.28,
    emissiveKind: 'office',
    nightEmissiveHex: 0x9fc9f0,
    nightGain: 0.14,
  },
  office_tower: {
    wallHex: 0x84a3bd,
    roofHex: 0xc4cfd8,
    roughness: 0.28,
    metalness: 0.30,
    emissiveKind: 'office',
    nightEmissiveHex: 0xaad4f5,
    nightGain: 0.22,
  },
  mixed_use_highrise: {
    wallHex: 0xc4b59e,
    roofHex: 0xefe0c8,
    roughness: 0.70,
    metalness: 0.08,
    emissiveKind: 'infill',
    nightEmissiveHex: 0xffc25c,
    nightGain: 1.75,
  },
  station: {
    wallHex: 0xbac4cc,
    roofHex: 0xd7dfe5,
    roughness: 0.64,
    metalness: 0.16,
    emissiveKind: 'institutional',
    nightEmissiveHex: 0xd8ecff,
    nightGain: 0.64,
  },
  residential: {
    wallHex: 0xc5bfb5,
    roofHex: 0xd7d2c9,
    roughness: 0.88,
    metalness: 0.02,
    emissiveKind: 'residential',
    nightEmissiveHex: 0xffc875,
    nightGain: 0.42,
  },
  commercial: {
    wallHex: 0xcbc2b5,
    roofHex: 0xdcd5ca,
    roughness: 0.82,
    metalness: 0.04,
    emissiveKind: 'residential',
    nightEmissiveHex: 0xffca72,
    nightGain: 0.58,
  },
  dormitory: {
    wallHex: 0xd5c4af,
    roofHex: 0xe4d8c8,
    roughness: 0.82,
    metalness: 0.03,
    emissiveKind: 'residential',
    nightEmissiveHex: 0xffcb78,
    nightGain: 0.68,
  },
  kindergarten: {
    wallHex: 0x8cb8cc,
    roofHex: 0xc0dbe8,
    roughness: 0.80,
    metalness: 0.02,
    emissiveKind: 'infill',
    nightEmissiveHex: 0xffd58c,
    nightGain: 0.60,
  },
  mixed_use_infill: {
    wallHex: 0xc6b49b,
    roofHex: 0xedd5b4,
    roughness: 0.74,
    metalness: 0.06,
    emissiveKind: 'infill',
    nightEmissiveHex: 0xffbe54,
    nightGain: 1.75,
  },
  other: {
    wallHex: 0xbdb8b0,
    roofHex: 0xd1cdc5,
    roughness: 0.88,
    metalness: 0.02,
    emissiveKind: 'residential',
    nightEmissiveHex: 0xffca7c,
    nightGain: 0.24,
  },
};

// Satellite materials for new construction.
const INFILL_STYLES = {
  office_tower: {
    wallHex: 0x9caeb6,
    roofHex: 0xc9d5de,
    roughness: 0.26,
    metalness: 0.30,
    emissiveKind: 'office',
    nightEmissiveHex: 0xafd7f5,
    nightGain: 0.32,
  },
  mixed_use_highrise: {
    wallHex: 0xc1b39f,
    roofHex: 0xf1e1c8,
    roughness: 0.68,
    metalness: 0.08,
    emissiveKind: 'infill',
    nightEmissiveHex: 0xffc056,
    nightGain: 1.85,
  },
  mixed_use_infill: {
    wallHex: 0xd0bfaa,
    roofHex: 0xf0d8b6,
    roughness: 0.72,
    metalness: 0.05,
    emissiveKind: 'infill',
    nightEmissiveHex: 0xffbc4c,
    nightGain: 1.85,
  },
  dormitory: {
    wallHex: 0xc5ad95,
    roofHex: 0xeccfb8,
    roughness: 0.76,
    metalness: 0.04,
    emissiveKind: 'infill',
    nightEmissiveHex: 0xffc666,
    nightGain: 1.55,
  },
  residential: {
    wallHex: 0xc5b39d,
    roofHex: 0xefdbbe,
    roughness: 0.78,
    metalness: 0.03,
    emissiveKind: 'infill',
    nightEmissiveHex: 0xffca6e,
    nightGain: 1.50,
  },
  kindergarten: {
    wallHex: 0xc1b9a5,
    roofHex: 0xb7d9e8,
    roughness: 0.76,
    metalness: 0.03,
    emissiveKind: 'infill',
    nightEmissiveHex: 0xffe09c,
    nightGain: 0.95,
  },
  bgu_academic: {
    wallHex: 0xd4cbbe,
    roofHex: 0xe6dfd3,
    roughness: 0.80,
    metalness: 0.04,
    emissiveKind: 'infill',
    nightEmissiveHex: 0xffcf82,
    nightGain: 1.15,
  },
  bgu_student_center: {
    wallHex: 0xcfc4b5,
    roofHex: 0xe3d9cc,
    roughness: 0.78,
    metalness: 0.04,
    emissiveKind: 'infill',
    nightEmissiveHex: 0xffc76e,
    nightGain: 1.35,
  },
  gavyam_tech: {
    wallHex: 0x96b0c4,
    roofHex: 0xc6d2db,
    roughness: 0.28,
    metalness: 0.28,
    emissiveKind: 'office',
    nightEmissiveHex: 0xaad4f5,
    nightGain: 0.36,
  },
  soroka_hospital: {
    wallHex: 0xd3d0c6,
    roofHex: 0xe1ded4,
    roughness: 0.76,
    metalness: 0.05,
    emissiveKind: 'hospital',
    nightEmissiveHex: 0xcceeff,
    nightGain: 0.90,
  },
};

function seededRand(seed) {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 4294967296;
  };
}

/**
 * Generates ONLY a night-time emissive window mask (NEVER applied as a daytime albedo texture!).
 * Strictly invisible during daytime (emissiveIntensity = 0) and strictly off in Dark Canvas!
 */
function createNightEmissiveTexture(kind) {
  const w = 256;
  const h = 256;
  const cols = 8;
  const rows = 8;
  const cellW = w / cols;
  const cellH = h / rows;

  const canvas = document.createElement('canvas');
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#000000';
  ctx.fillRect(0, 0, w, h);

  const rand = seededRand(
    kind === 'infill' ? 4211 : kind === 'office' ? 9187 : kind === 'hospital' ? 3307 : 1777
  );

  for (let r = 0; r < rows; r++) {
    const y0 = r * cellH;
    const isGroundFloor = r === rows - 1;

    for (let c = 0; c < cols; c++) {
      const x0 = c * cellW;
      const padX = kind === 'office' ? 3.0 : isGroundFloor && kind === 'infill' ? 2.6 : 5.5;
      const padTop = kind === 'office' ? 6.0 : isGroundFloor && kind === 'infill' ? 5.2 : 7.5;
      const padBot = kind === 'office' ? 4.0 : isGroundFloor && kind === 'infill' ? 2.5 : 6.5;

      const p = rand();
      let litProb = 0.30;
      if (kind === 'infill') litProb = isGroundFloor ? 0.92 : 0.72;
      else if (kind === 'hospital') litProb = 0.62;
      else if (kind === 'institutional') litProb = 0.34;
      else if (kind === 'office') litProb = 0.14;

      if (p < litProb) {
        const lum =
          kind === 'infill' && isGroundFloor
            ? 0.90 + rand() * 0.10
            : 0.48 + rand() * 0.48;
        const rv = Math.round(255 * lum);
        const gv = Math.round((kind === 'hospital' ? 244 : 218) * lum);
        const bv = Math.round((kind === 'hospital' ? 255 : 150) * lum);
        ctx.fillStyle = `rgb(${rv},${gv},${bv})`;
        ctx.fillRect(x0 + padX, y0 + padTop, cellW - padX * 2, cellH - padTop - padBot);
      }
    }
  }

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.wrapS = THREE.RepeatWrapping;
  tex.wrapT = THREE.RepeatWrapping;
  tex.minFilter = THREE.LinearMipmapLinearFilter;
  tex.magFilter = THREE.LinearFilter;
  tex.anisotropy = 4;
  return tex;
}

/**
 * Normalizes a simulation footprint polygon into CCW-from-+Y XZ coordinates
 * and returns { poly, area, cx, cz }.
 */
function normalizeFootprintXZ(ptsSim, halfW, halfH) {
  const out = [];
  for (let i = 0; i < ptsSim.length; i++) {
    const wx = ptsSim[i][0] - halfW;
    const wz = halfH - ptsSim[i][1];
    if (out.length > 0) {
      const prev = out[out.length - 1];
      if (Math.hypot(wx - prev[0], wz - prev[1]) < 0.15) continue;
    }
    out.push([wx, wz]);
  }
  if (out.length > 2) {
    const first = out[0];
    const last = out[out.length - 1];
    if (Math.hypot(first[0] - last[0], first[1] - last[1]) < 0.15) out.pop();
  }
  if (out.length < 3) return null;

  let area2 = 0;
  let cx = 0;
  let cz = 0;
  for (let i = 0; i < out.length; i++) {
    const a = out[i];
    const b = out[(i + 1) % out.length];
    area2 += a[0] * b[1] - b[0] * a[1];
    cx += a[0];
    cz += a[1];
  }
  const absArea = Math.abs(area2) * 0.5;
  if (absArea < 4.0) return null;
  if (area2 > 0) out.reverse(); // ensures CCW when viewed from +Y => outward normals!
  return { poly: out, area: absArea, cx: cx / out.length, cz: cz / out.length };
}

function scalePolygonAround(poly, cx, cz, factor, offsetX = 0, offsetZ = 0) {
  const out = new Array(poly.length);
  for (let i = 0; i < poly.length; i++) {
    out[i] = [
      cx + offsetX + (poly[i][0] - cx) * factor,
      cz + offsetZ + (poly[i][1] - cz) * factor,
    ];
  }
  return out;
}

/**
 * Appends extruded walls with smooth 2-tier vertical Ambient Occlusion baked directly into vertex colors.
 */
function appendExtrudedWalls(pos, norm, uv, col, poly, y0, y1, levels, tintR, tintG, tintB, baseAO = 0.74) {
  const n = poly.length;
  const h = y1 - y0;
  if (h < 0.2) return;

  // Split walls taller than 5.5m into a ground/podium contact AO band + clean upper shaft
  const useSplit = h > 5.5;
  const yMid = useSplit ? y0 + Math.min(4.2, h * 0.34) : y1;
  const bands = useSplit
    ? [
        { ya: y0, yb: yMid, aoA: baseAO, aoB: 0.96, vA: 0, vB: (levels * (yMid - y0)) / (h * 8.0) },
        { ya: yMid, yb: y1, aoA: 0.96, aoB: 1.03, vA: (levels * (yMid - y0)) / (h * 8.0), vB: levels / 8.0 },
      ]
    : [{ ya: y0, yb: y1, aoA: baseAO, aoB: 1.02, vA: 0, vB: levels / 8.0 }];

  let uAccum = 0;
  for (let i = 0; i < n; i++) {
    const p0 = poly[i];
    const p1 = poly[(i + 1) % n];
    const dx = p1[0] - p0[0];
    const dz = p1[1] - p0[1];
    const segLen = Math.hypot(dx, dz);
    if (segLen < 0.05) continue;

    const nx = -dz / segLen;
    const nz = dx / segLen;
    // Very subtle directional micro-shading variation by facade azimuth for crisp architectural creases
    const facetTone = 0.97 + 0.03 * (nx * 0.65 - nz * 0.35);

    const u0 = uAccum / (4.2 * 8.0);
    uAccum += segLen;
    const u1 = uAccum / (4.2 * 8.0);

    const x0 = p0[0], z0 = p0[1];
    const x1 = p1[0], z1 = p1[1];

    for (let b = 0; b < bands.length; b++) {
      const { ya, yb, aoA, aoB, vA, vB } = bands[b];
      const rA = tintR * facetTone * aoA;
      const gA = tintG * facetTone * aoA;
      const bA = tintB * facetTone * aoA;
      const rB = tintR * facetTone * aoB;
      const gB = tintG * facetTone * aoB;
      const bB = tintB * facetTone * aoB;

      // Tri 1: (p0,ya) -> (p1,ya) -> (p1,yb)
      pos.push(x0, ya, z0, x1, ya, z1, x1, yb, z1);
      norm.push(nx, 0, nz, nx, 0, nz, nx, 0, nz);
      uv.push(u0, vA, u1, vA, u1, vB);
      col.push(rA, gA, bA, rA, gA, bA, rB, gB, bB);

      // Tri 2: (p0,ya) -> (p1,yb) -> (p0,yb)
      pos.push(x0, ya, z0, x1, yb, z1, x0, yb, z0);
      norm.push(nx, 0, nz, nx, 0, nz, nx, 0, nz);
      uv.push(u0, vA, u1, vB, u0, vB);
      col.push(rA, gA, bA, rB, gB, bB, rB, gB, bB);
    }
  }
}

/**
 * Appends a triangulated flat roof cap at roofY with vertex color.
 */
function appendHorizontalFace(pos, poly, roofY) {
  const contour2D = poly.map((p) => new THREE.Vector2(p[0], -p[1]));
  const faces = THREE.ShapeUtils.triangulateShape(contour2D, []);
  for (let f = 0; f < faces.length; f++) {
    const [ia, ib, ic] = faces[f];
    const pa = poly[ia], pb = poly[ib], pc = poly[ic];
    const e1x = pb[0] - pa[0], e1z = pb[1] - pa[1];
    const e2x = pc[0] - pa[0], e2z = pc[1] - pa[1];
    const crossY = e1z * e2x - e1x * e2z;
    if (crossY >= 0) {
      pos.push(pa[0], roofY, pa[1], pb[0], roofY, pb[1], pc[0], roofY, pc[1]);
    } else {
      pos.push(pa[0], roofY, pa[1], pc[0], roofY, pc[1], pb[0], roofY, pb[1]);
    }

  }
}

function appendRoofCap(pos, norm, col, poly, roofY, r, g, b) {
  const start = pos.length;
  appendHorizontalFace(pos, poly, roofY);
  for (let i = start; i < pos.length; i += 3) {
    norm.push(0, 1, 0);
    col.push(r, g, b);
  }
}

/**
 * Appends a subtle raised architectural parapet coping rim around the roof perimeter
 * for crisp roofline definition under midday & golden-hour light!
 */
function appendParapetCoping(pos, norm, col, poly, roofY, copingH, r, g, b) {
  const n = poly.length;
  const yTop = roofY + copingH;
  for (let i = 0; i < n; i++) {
    const p0 = poly[i];
    const p1 = poly[(i + 1) % n];
    const dx = p1[0] - p0[0];
    const dz = p1[1] - p0[1];
    const segLen = Math.hypot(dx, dz);
    if (segLen < 0.25) continue;
    const nx = -dz / segLen;
    const nz = dx / segLen;
    const cr = r * 1.04, cg = g * 1.04, cb = b * 1.04;

    pos.push(
      p0[0], roofY, p0[1], p1[0], roofY, p1[1], p1[0], yTop, p1[1],
      p0[0], roofY, p0[1], p1[0], yTop, p1[1], p0[0], yTop, p0[1]
    );
    for (let k = 0; k < 6; k++) {
      norm.push(nx, 0, nz);
      col.push(cr, cg, cb);
    }
  }
}

/**
 * Appends a sculpted rooftop mechanical penthouse box on larger/taller buildings.
 */
function appendRooftopPenthouse(pos, norm, col, poly, cx, cz, roofY, mechH, scale, seed) {
  const rand = seededRand(seed);
  const mechPoly = scalePolygonAround(poly, cx, cz, scale);
  const shade = 0.80 + rand() * 0.08;
  const yTop = roofY + mechH;

  // Penthouse vertical walls
  for (let i = 0; i < mechPoly.length; i++) {
    const p0 = mechPoly[i];
    const p1 = mechPoly[(i + 1) % mechPoly.length];
    const dx = p1[0] - p0[0];
    const dz = p1[1] - p0[1];
    const segLen = Math.hypot(dx, dz);
    if (segLen < 0.2) continue;
    const nx = -dz / segLen;
    const nz = dx / segLen;
    const sBot = shade * 0.84;
    const sTop = shade * 0.98;

    pos.push(
      p0[0], roofY, p0[1], p1[0], roofY, p1[1], p1[0], yTop, p1[1],
      p0[0], roofY, p0[1], p1[0], yTop, p1[1], p0[0], yTop, p0[1]
    );
    for (let k = 0; k < 6; k++) norm.push(nx, 0, nz);
    col.push(
      sBot, sBot, sBot, sBot, sBot, sBot, sTop, sTop, sTop,
      sBot, sBot, sBot, sTop, sTop, sTop, sTop, sTop, sTop
    );
  }
  appendRoofCap(pos, norm, col, mechPoly, yTop + 0.03, shade * 0.96, shade * 0.96, shade * 0.96);
}

// Place photovoltaic tables on the clear part of a proposed roof. Using a
// triangulated roof face keeps every corner inside even on concave footprints.
function appendSolarTables(pos, norm, col, poly, roofY) {
  const points = poly.map(([x,z]) => new THREE.Vector2(x, z));
  const faces = THREE.ShapeUtils.triangulateShape(points, []);
  let best, largest = 0;
  for (const [ia, ib, ic] of faces) {
    const a = points[ia], b = points[ib], c = points[ic];
    const area = Math.abs((b.x-a.x)*(c.y-a.y) - (b.y-a.y)*(c.x-a.x));
    if (area > largest) { largest = area; best = [a,b,c]; }
  }
  if (largest < 75) return;
  const [a,b,c] = best;
  const along = b.clone().sub(a), across = c.clone().sub(a);
  const point = (u, v, h) => [a.x + along.x*u + across.x*v, roofY+h, a.y + along.y*u + across.y*v];
  const forward = along.cross(across) < 0;
  for (let row = 0; row < 2; row++) {
    for (let column = 0; column < 3; column++) {
      const u = 0.08 + 0.16*column, v = 0.08 + 0.115*row;
      const corners = [point(u,v,0.33),point(u+0.148,v,0.33),point(u+0.148,v+0.098,0.68),point(u,v+0.098,0.68)];
      const indices = forward ? [0,1,2,0,2,3] : [2,1,0,3,2,0];
      for (const i of indices) {
        pos.push(...corners[i]);
        norm.push(0, 1, 0);
        col.push(0.09, 0.15, 0.21);
      }
    }
  }
}

// Place a subtle low planted green-roof inset bed on the largest triangulated roof face.
// Using barycentric coordinates (u, v >= 0, u + v < 1) keeps every corner inside concave U/C/L wings.
function appendGreenRoofBed(pos, norm, col, poly, roofY) {
  const points = poly.map(([x, z]) => new THREE.Vector2(x, z));
  const faces = THREE.ShapeUtils.triangulateShape(points, []);
  let best;
  let largest = 0;
  for (const [ia, ib, ic] of faces) {
    const a = points[ia], b = points[ib], c = points[ic];
    const area = Math.abs((b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x));
    if (area > largest) { largest = area; best = [a, b, c]; }
  }
  if (largest < 65) return;
  const [a, b, c] = best;
  const along = b.clone().sub(a);
  const across = c.clone().sub(a);
  const point = (u, v, h) => [a.x + along.x * u + across.x * v, roofY + h, a.y + along.y * u + across.y * v];
  const forward = along.cross(across) < 0;
  const u0 = 0.10, u1 = 0.44, v0 = 0.10, v1 = 0.44;
  const topH = 0.35;
  const topCorners = [point(u0, v0, topH), point(u1, v0, topH), point(u1, v1, topH), point(u0, v1, topH)];
  const botCorners = [point(u0, v0, 0.02), point(u1, v0, 0.02), point(u1, v1, 0.02), point(u0, v1, 0.02)];
  const topIndices = forward ? [0, 1, 2, 0, 2, 3] : [2, 1, 0, 3, 2, 0];
  for (const i of topIndices) {
    pos.push(...topCorners[i]);
    norm.push(0, 1, 0);
    col.push(0.30, 0.39, 0.25);
  }
  for (let e = 0; e < 4; e++) {
    const n = (e + 1) % 4;
    const p0 = botCorners[e], p1 = botCorners[n], p2 = topCorners[n], p3 = topCorners[e];
    const ex = p1[0] - p0[0], ez = p1[2] - p0[2];
    const elen = Math.hypot(ex, ez) || 1;
    const nx = forward ? ez / elen : -ez / elen;
    const nz = forward ? -ex / elen : ex / elen;
    const sideVerts = forward ? [p0, p1, p2, p0, p2, p3] : [p1, p0, p3, p1, p3, p2];
    for (const v of sideVerts) {
      pos.push(...v);
      norm.push(nx, 0, nz);
      col.push(0.42, 0.40, 0.36);
    }
  }
}

// Facade sections have real depth. Ledges and vertical brise-soleil share the
// existing opaque roof batch and shadow pass with the rest of each building.
function appendFacadeRelief(pos, norm, col, poly, bottom, top, floors, fins) {
  if (floors < 2) return;
  const quad = (a, b, c, d, nx, ny, nz, tone) => {
    for (const p of [a, b, c, a, c, d]) {
      pos.push(...p);
      norm.push(nx, ny, nz);
      col.push(tone, tone * 0.985, tone * 0.96);
    }
  };
  const storey = (top - bottom) / floors;
  for (let i = 0; i < poly.length; i++) {
    const [x, z] = poly[i];
    const end = poly[(i + 1) % poly.length];
    const len = Math.hypot(end[0] - x, end[1] - z);
    if (len < 8) continue;
    const ux = (end[0] - x) / len, uz = (end[1] - z) / len;
    const nx = -uz, nz = ux;
    const pt = (u, y, depth) => [x + ux*u + nx*depth, y, z + uz*u + nz*depth];
    const left = 0.7, right = len - 0.7;
    for (let f = 1; f <= floors; f++) {
      const y = bottom + storey*f - 0.45;
      const projection = fins ? 0.85 : 0.48;
      // Slab nose, top and soffit. A deeply shaded fascia gives the floor a readable section.
      quad(pt(left,y,projection), pt(right,y,projection), pt(right,y+0.34,projection), pt(left,y+0.34,projection), nx,0,nz,0.87);
      quad(pt(left,y+0.34,projection), pt(right,y+0.34,projection), pt(right,y+0.34,0), pt(left,y+0.34,0), 0,1,0,0.96);
      quad(pt(left,y,0), pt(right,y,0), pt(right,y,projection), pt(left,y,projection), 0,-1,0,0.54);
      if (fins) {
        quad(pt(left,y-1.24,0.12), pt(right,y-1.24,0.12), pt(right,y-0.08,0.12), pt(left,y-0.08,0.12), nx,0,nz,0.48);
      }
    }
    if (fins && len >= 16) {
      const bays = Math.min(15, Math.floor(len / 5.6));
      for (let bay = 1; bay < bays; bay++) {
        const a = bay * len / bays, b = a + 0.42;
        const lo = bottom + 2.2, hi = top - 0.1;
        quad(pt(a,lo,1.05), pt(b,lo,1.05), pt(b,hi,1.05), pt(a,hi,1.05), nx,0,nz,0.94);
        quad(pt(a,lo,0), pt(a,lo,1.05), pt(a,hi,1.05), pt(a,hi,0), -ux,0,-uz,0.64);
        quad(pt(b,lo,1.05), pt(b,lo,0), pt(b,hi,0), pt(b,hi,1.05), ux,0,uz,0.70);
      }
    }
  }
}

/**
 * Builds sculpted vertex-AO wall & roof geometries (including stepped podium + setback tower
 * for 10-15 story high-rises, parapet coping rims, and rooftop mechanical penthouses!).
 */
function buildCategoryGeometries(buildings, halfW, halfH, isInfillBatch) {
  const wallPos = [];
  const wallNorm = [];
  const wallUv = [];
  const wallCol = [];

  const roofPos = [];
  const roofNorm = [];
  const roofCol = [];

  for (let bIdx = 0; bIdx < buildings.length; bIdx++) {
    const b = buildings[bIdx];
    const fpRaw = b[4];
    if (!fpRaw || fpRaw.length < 3) continue;

    const h = Math.max(3.5, Number(b[7] || 10.0));
    const levels = Math.max(1, Number(b[9] || Math.round(h / 3.3)));
    const isHighrise = Boolean(b[10]) || (isInfillBatch && (h >= 27.5 || levels >= 9));
    const rawPodium = Number(b[11] || 0);

    const parsed = normalizeFootprintXZ(fpRaw, halfW, halfH);
    if (!parsed) continue;
    const { poly, area, cx, cz } = parsed;

    // Subtle deterministic architectural tone variation per building (±4.5%)
    const rand = seededRand((bIdx + 1) * 2654435761 + Math.round(cx * 7 + cz * 13));
    const vJitter = 0.955 + rand() * 0.09;
    const warmShift = (rand() - 0.5) * 0.035;
    const tintR = vJitter + warmShift;
    const tintG = vJitter;
    const tintB = vJitter - warmShift * 0.8;

    const articulated = area >= 180 && h >= 7;
    const institutional = /bgu|soroka|tech|office|station/.test(b[3] || '');
    if (isHighrise && h >= 22.0 && poly.length <= 16) {
      // Sculpted stepped 10-15 story high-rise: 2-3 story urban podium + setback tower shaft + crown!
      const podiumH = rawPodium > 4.0 ? Math.min(h * 0.36, rawPodium) : Math.min(11.0, Math.max(7.2, h * 0.24));
      const podiumLevels = Math.max(2, Math.round(podiumH / 3.6));
      const towerLevels = Math.max(4, levels - podiumLevels);

      // 1. Full-footprint active urban podium (slightly warmer limestone tone)
      appendExtrudedWalls(
        wallPos, wallNorm, wallUv, wallCol,
        poly, 0, podiumH, podiumLevels,
        tintR * 0.96, tintG * 0.95, tintB * 0.93, 0.72
      );
      appendRoofCap(roofPos, roofNorm, roofCol, poly, podiumH + 0.04, tintR * 0.94, tintG * 0.94, tintB * 0.93);
      appendParapetCoping(roofPos, roofNorm, roofCol, poly, podiumH + 0.04, 0.65, tintR * 0.98, tintG * 0.98, tintB * 0.97);

      // 2. Inset slender tower shaft (0.74 setback creating real architectural terrace silhouette!)
      const towerScale = area > 900 ? 0.72 : 0.78;
      const towerPoly = scalePolygonAround(poly, cx, cz, towerScale);
      appendExtrudedWalls(
        wallPos, wallNorm, wallUv, wallCol,
        towerPoly, podiumH, h, towerLevels,
        tintR * 1.03, tintG * 1.03, tintB * 1.04, 0.85
      );

      appendFacadeRelief(roofPos, roofNorm, roofCol, poly, 0, podiumH, podiumLevels, true);
      appendFacadeRelief(roofPos, roofNorm, roofCol, towerPoly, podiumH, h, towerLevels, bIdx % 3 !== 0);
      // 3. Sculpted tower crown roof, crisp parapet & rooftop mechanical penthouse core
      const roofY = h + 0.05;
      appendRoofCap(roofPos, roofNorm, roofCol, towerPoly, roofY, tintR * 0.96, tintG * 0.96, tintB * 0.97);
      appendParapetCoping(roofPos, roofNorm, roofCol, towerPoly, roofY, 1.15, tintR * 1.05, tintG * 1.05, tintB * 1.05);
      if (isInfillBatch && bIdx % 3 !== 0) {
        appendSolarTables(roofPos, roofNorm, roofCol, towerPoly, roofY);
      } else {
        appendRooftopPenthouse(roofPos, roofNorm, roofCol, towerPoly, cx, cz, roofY, Math.min(4.0, 2.4 + h * 0.03), 0.44, bIdx * 313 + 17);
      }
    } else {
      // Standard sculpted architectural block: vertex-AO walls + roof slab + subtle parapet + penthouse
      appendExtrudedWalls(
        wallPos, wallNorm, wallUv, wallCol,
        poly, 0, h, levels,
        tintR, tintG, tintB, 0.74
      );

      const roofY = h + 0.05;
      appendRoofCap(roofPos, roofNorm, roofCol, poly, roofY, tintR * 0.96, tintG * 0.96, tintB * 0.96);

      if (articulated) {
        appendFacadeRelief(roofPos, roofNorm, roofCol, poly, 0, h, Math.min(15, levels), institutional || isInfillBatch);
      }
      if (h >= 6.5) {
        appendParapetCoping(roofPos, roofNorm, roofCol, poly, roofY, 0.68, tintR, tintG, tintB);
      }
      if (isInfillBatch && !isHighrise && area >= 120) {
        if (bIdx % 2 === 0) appendSolarTables(roofPos, roofNorm, roofCol, poly, roofY);
        else appendGreenRoofBed(roofPos, roofNorm, roofCol, poly, roofY);
      } else if (isInfillBatch && area >= 150 && bIdx % 2 === 0) {
        appendSolarTables(roofPos, roofNorm, roofCol, poly, roofY);
      } else if (h >= 15.0 && area >= 320 && poly.length <= 16) {
        appendRooftopPenthouse(roofPos, roofNorm, roofCol, poly, cx, cz, roofY, 2.5 + (h > 22 ? 0.9 : 0), 0.36, bIdx * 199 + 7);
      }
    }
  }

  let wallGeo = null;
  if (wallPos.length > 0) {
    wallGeo = new THREE.BufferGeometry();
    wallGeo.setAttribute('position', new THREE.Float32BufferAttribute(wallPos, 3));
    wallGeo.setAttribute('normal', new THREE.Float32BufferAttribute(wallNorm, 3));
    wallGeo.setAttribute('uv', new THREE.Float32BufferAttribute(wallUv, 2));
    wallGeo.setAttribute('color', new THREE.Float32BufferAttribute(wallCol, 3));
  }

  let roofGeo = null;
  if (roofPos.length > 0) {
    roofGeo = new THREE.BufferGeometry();
    roofGeo.setAttribute('position', new THREE.Float32BufferAttribute(roofPos, 3));
    roofGeo.setAttribute('normal', new THREE.Float32BufferAttribute(roofNorm, 3));
    roofGeo.setAttribute('color', new THREE.Float32BufferAttribute(roofCol, 3));
  }

  return { wallGeo, roofGeo };
}

/**
 * Builds merged ultra-fast BufferGeometry for extended surrounding Beer Sheva 3D context buildings.
 */
function buildContextBuildingsGeometry(contextList, halfW, halfH) {
  const pos = [];
  const norm = [];
  const col = [];

  for (let i = 0; i < contextList.length; i++) {
    const item = contextList[i];
    const fpRaw = Array.isArray(item) ? item[0] : item?.footprint;
    const h = Math.max(3.5, Number(Array.isArray(item) ? item[3] : item?.height_m) || 9.0);
    if (!fpRaw || fpRaw.length < 3) continue;

    const parsed = normalizeFootprintXZ(fpRaw, halfW, halfH);
    if (!parsed) continue;
    const { poly, cx, cz } = parsed;

    const rand = seededRand((i + 1) * 1103515245 + Math.round(cx * 3 + cz * 5));
    const v = 0.94 + rand() * 0.11;

    // Fast single-strip AO walls (ground contact 0.74 -> top 1.01)
    const n = poly.length;
    for (let e = 0; e < n; e++) {
      const p0 = poly[e];
      const p1 = poly[(e + 1) % n];
      const dx = p1[0] - p0[0];
      const dz = p1[1] - p0[1];
      const len = Math.hypot(dx, dz);
      if (len < 0.1) continue;
      const nx = -dz / len;
      const nz = dx / len;
      const ft = 0.97 + 0.03 * (nx * 0.6 - nz * 0.4);
      const bVal = v * ft * 0.74;
      const tVal = v * ft * 1.01;

      pos.push(
        p0[0], 0, p0[1], p1[0], 0, p1[1], p1[0], h, p1[1],
        p0[0], 0, p0[1], p1[0], h, p1[1], p0[0], h, p0[1]
      );
      for (let k = 0; k < 6; k++) norm.push(nx, 0, nz);
      col.push(
        bVal, bVal, bVal, bVal, bVal, bVal, tVal, tVal, tVal,
        bVal, bVal, bVal, tVal, tVal, tVal, tVal, tVal, tVal
      );
    }

    // Slightly lighter roof cap
    const rVal = Math.min(1.12, v * 1.07);
    appendRoofCap(pos, norm, col, poly, h + 0.04, rVal, rVal, rVal);
  }

  if (!pos.length) return null;
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  geo.setAttribute('normal', new THREE.Float32BufferAttribute(norm, 3));
  geo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
  return geo;
}

/**
 * Builds a flat ribbon BufferGeometry from an array of polylines [(wx, wz), ...] at elevation y.
 */
function buildPolylineRibbons(items, y, defaultWidth = 3.0) {
  const pos = [];
  const norm = [];

  for (let k = 0; k < items.length; k++) {
    const { pts, width } = items[k];
    const hw = (width || defaultWidth) * 0.5;
    if (!pts || pts.length < 2) continue;

    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i];
      const b = pts[i + 1];
      const dx = b[0] - a[0];
      const dz = b[1] - a[1];
      const len = Math.hypot(dx, dz);
      if (len < 0.05) continue;
      const px = (-dz / len) * hw;
      const pz = (dx / len) * hw;

      const ax0 = a[0] - px, az0 = a[1] - pz;
      const ax1 = a[0] + px, az1 = a[1] + pz;
      const bx0 = b[0] - px, bz0 = b[1] - pz;
      const bx1 = b[0] + px, bz1 = b[1] + pz;

      pos.push(
        ax0, y, az0, bx1, y, bz1, bx0, y, bz0,
        ax0, y, az0, ax1, y, az1, bx1, y, bz1
      );
      for (let v = 0; v < 6; v++) norm.push(0, 1, 0);
    }
  }

  if (!pos.length) return null;
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  geo.setAttribute('normal', new THREE.Float32BufferAttribute(norm, 3));
  return geo;
}

/**
 * Builds crisp dashed architectural ribbon segments along a closed polygon (for Innovation District boundary).
 */
function buildDashedBoundaryRibbons(ptsXZ, y, widthM, dashLen = 20, gapLen = 11) {
  const segments = [];
  const closed = ptsXZ.length >= 3 && Math.hypot(ptsXZ[0][0] - ptsXZ[ptsXZ.length - 1][0], ptsXZ[0][1] - ptsXZ[ptsXZ.length - 1][1]) > 1
    ? [...ptsXZ, ptsXZ[0]]
    : ptsXZ;

  let carry = 0;
  let drawing = true;

  for (let i = 0; i < closed.length - 1; i++) {
    const a = closed[i];
    const b = closed[i + 1];
    const dx = b[0] - a[0];
    const dz = b[1] - a[1];
    const segLen = Math.hypot(dx, dz);
    if (segLen < 0.1) continue;

    let dist = 0;
    while (dist < segLen) {
      const targetLen = drawing ? dashLen : gapLen;
      const rem = targetLen - carry;
      const step = Math.min(rem, segLen - dist);
      if (drawing && step > 0.2) {
        const t0 = dist / segLen;
        const t1 = (dist + step) / segLen;
        segments.push({
          pts: [
            [a[0] + dx * t0, a[1] + dz * t0],
            [a[0] + dx * t1, a[1] + dz * t1],
          ],
          width: widthM,
        });
      }
      dist += step;
      carry += step;
      if (carry >= targetLen - 1e-4) {
        carry = 0;
        drawing = !drawing;
      }
    }
  }

  return buildPolylineRibbons(segments, y, widthM);
}

/**
 * Builds a flat paved polygon BufferGeometry at elevation y.
 */
function buildPolygonsFlat(polygonsXZ, y) {
  const pos = [];
  const norm = [];

  for (let p = 0; p < polygonsXZ.length; p++) {
    const poly = polygonsXZ[p];
    if (!poly || poly.length < 3) continue;
    const contour = poly.map((pt) => new THREE.Vector2(pt[0], -pt[1]));
    const faces = THREE.ShapeUtils.triangulateShape(contour, []);
    for (let f = 0; f < faces.length; f++) {
      const [ia, ib, ic] = faces[f];
      const pa = poly[ia], pb = poly[ib], pc = poly[ic];
      const e1x = pb[0] - pa[0], e1z = pb[1] - pa[1];
      const e2x = pc[0] - pa[0], e2z = pc[1] - pa[1];
      const crossY = e1z * e2x - e1x * e2z;
      if (crossY >= 0) {
        pos.push(pa[0], y, pa[1], pb[0], y, pb[1], pc[0], y, pc[1]);
      } else {
        pos.push(pa[0], y, pa[1], pc[0], y, pc[1], pb[0], y, pb[1]);
      }
      norm.push(0, 1, 0, 0, 1, 0, 0, 1, 0);
    }
  }

  if (!pos.length) return null;
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  geo.setAttribute('normal', new THREE.Float32BufferAttribute(norm, 3));
  return geo;
}

function buildSculptedCanopyGeometry() {
  const lobes = [];
  const rand = seededRand(85822);
  for (let i = 0; i < 13; i++) {
    const angle = i * 2.39996;
    const rad = Math.sqrt(i / 13) * 0.76;
    const x = Math.cos(angle) * rad;
    const z = Math.sin(angle) * rad;
    const y = 0.25 - rad * rad * 0.6 + rand() * 0.22;
    const size = 0.34 + rand() * 0.22;
    const g = new THREE.IcosahedronGeometry(1, 0);
    g.rotateY(angle);
    g.scale(size, size * 0.86, size);
    g.translate(x, y, z);
    const vertices = g.attributes.position;
    const colors = [];
    for (let v = 0; v < vertices.count; v++) {
      const tone = 0.55 + 0.32 * vertices.getY(v) + rand() * 0.20;
      colors.push(tone, tone, tone * 0.94);
    }
    g.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
    lobes.push(g);
  }
  const merged = mergeGeometries(lobes, false);
  for (const g of lobes) g.dispose();
  merged.computeVertexNormals();
  return merged;
}

function buildVerticalWallRibbons(polylinesXZ, height = 2.6, yBase = 0.15) {
  const pos = [];
  const norm = [];
  const yTop = yBase + height;

  for (const pts of polylinesXZ) {
    if (!pts || pts.length < 2) continue;
    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i];
      const b = pts[i + 1];
      const dx = b[0] - a[0];
      const dz = b[1] - a[1];
      const len = Math.hypot(dx, dz);
      if (len < 0.05) continue;
      const nx = -dz / len;
      const nz = dx / len;
      pos.push(
        a[0], yBase, a[1], b[0], yBase, b[1], b[0], yTop, b[1],
        a[0], yBase, a[1], b[0], yTop, b[1], a[0], yTop, a[1]
      );
      for (let v = 0; v < 6; v++) norm.push(nx, 0, nz);
    }
  }
  if (!pos.length) return null;
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  geo.setAttribute('normal', new THREE.Float32BufferAttribute(norm, 3));
  return geo;
}

function buildBridgeGroup(ptsXZ, widthM, deckY, options = {}) {
  const group = new THREE.Group();
  const {
    deckColor = 0xcfd6dc,
    railColor = 0x5fb7e6,
    isDoubleHelix = false,
    isShadedSkywalk = false,
  } = options;

  const deckMat = new THREE.MeshStandardMaterial({
    color: deckColor,
    roughness: 0.65,
    metalness: 0.15,
  });
  const accentMat = new THREE.MeshStandardMaterial({
    color: railColor,
    roughness: 0.35,
    metalness: 0.45,
  });
  const pierMat = new THREE.MeshStandardMaterial({
    color: 0x9aa4ac,
    roughness: 0.82,
    metalness: 0.08,
  });

  const start = ptsXZ[0];
  const end = ptsXZ[ptsXZ.length - 1];
  const dx = end[0] - start[0];
  const dz = end[1] - start[1];
  const spanLen = Math.hypot(dx, dz);
  if (spanLen < 4) return group;

  const midX = (start[0] + end[0]) * 0.5;
  const midZ = (start[1] + end[1]) * 0.5;
  const angle = Math.atan2(dx, dz);

  const bridgeLocal = new THREE.Group();
  bridgeLocal.position.set(midX, 0, midZ);
  bridgeLocal.rotation.y = angle;

  const deckGeo = new THREE.BoxGeometry(widthM, 0.7, spanLen);
  const deck = new THREE.Mesh(deckGeo, deckMat);
  deck.position.y = deckY;
  deck.castShadow = true;
  deck.receiveShadow = true;
  bridgeLocal.add(deck);

  const parapetGeo = new THREE.BoxGeometry(0.28, 1.25, spanLen);
  for (const side of [-1, 1]) {
    const p = new THREE.Mesh(parapetGeo, accentMat);
    p.position.set(side * (widthM * 0.5 - 0.14), deckY + 0.9, 0);
    p.castShadow = true;
    bridgeLocal.add(p);
  }

  const pierPositions = spanLen > 65
    ? [-spanLen * 0.42, -spanLen * 0.16, spanLen * 0.16, spanLen * 0.42]
    : [-spanLen * 0.38, spanLen * 0.38];
  const pierGeo = new THREE.CylinderGeometry(0.65, 0.85, deckY, 8);
  for (const pz of pierPositions) {
    const pier = new THREE.Mesh(pierGeo, pierMat);
    pier.position.set(0, deckY * 0.5, pz);
    pier.castShadow = true;
    pier.receiveShadow = true;
    bridgeLocal.add(pier);
  }

  if (isDoubleHelix) {
    const ribMat = new THREE.MeshStandardMaterial({
      color: 0xdde5ec,
      roughness: 0.32,
      metalness: 0.55,
    });
    const numRibs = 14;
    const archR = widthM * 0.62;
    for (let i = 0; i < numRibs; i++) {
      const t = i / (numRibs - 1);
      const zOff = (t - 0.5) * (spanLen * 0.86);
      const twist = t * Math.PI * 2.2;
      const ringGeo = new THREE.TorusGeometry(archR, 0.34, 6, 16, Math.PI * 1.18);
      const ring = new THREE.Mesh(ringGeo, ribMat);
      ring.position.set(0, deckY + 2.2, zOff);
      ring.rotation.z = -0.18 + Math.sin(twist) * 0.38;
      ring.rotation.y = Math.cos(twist) * 0.25;
      ring.castShadow = true;
      bridgeLocal.add(ring);
    }
    for (const phase of [0, Math.PI]) {
      const curvePts = [];
      for (let s = 0; s <= 28; s++) {
        const u = s / 28;
        const z = (u - 0.5) * (spanLen * 0.88);
        const a = u * Math.PI * 3.0 + phase;
        curvePts.push(new THREE.Vector3(Math.cos(a) * archR * 0.95, deckY + 3.2 + Math.abs(Math.sin(a)) * 2.6, z));
      }
      const curve = new THREE.CatmullRomCurve3(curvePts);
      const tubeGeo = new THREE.TubeGeometry(curve, 36, 0.26, 6, false);
      const tube = new THREE.Mesh(tubeGeo, accentMat);
      tube.castShadow = true;
      bridgeLocal.add(tube);
    }
  }

  if (isShadedSkywalk) {
    const canopyMat = new THREE.MeshStandardMaterial({
      color: 0xd9b382,
      roughness: 0.68,
      metalness: 0.12,
    });
    const beamMat = new THREE.MeshStandardMaterial({
      color: 0x4ca8d8,
      roughness: 0.38,
      metalness: 0.42,
    });
    const roofH = deckY + 3.8;
    const louverCount = Math.max(8, Math.floor(spanLen / 4.5));
    const louverGeo = new THREE.BoxGeometry(widthM + 1.2, 0.22, 1.35);
    for (let i = 0; i < louverCount; i++) {
      const z = ((i + 0.5) / louverCount - 0.5) * (spanLen * 0.92);
      const lv = new THREE.Mesh(louverGeo, canopyMat);
      lv.position.set(0, roofH, z);
      lv.castShadow = true;
      bridgeLocal.add(lv);
    }
    const spineGeo = new THREE.BoxGeometry(0.32, 0.36, spanLen * 0.94);
    for (const side of [-1, 1]) {
      const sp = new THREE.Mesh(spineGeo, beamMat);
      sp.position.set(side * (widthM * 0.5 + 0.2), roofH - 0.2, 0);
      sp.castShadow = true;
      bridgeLocal.add(sp);
    }
  }

  group.add(bridgeLocal);
  return group;
}

export class CityBuilder {
  constructor(scene, bundle, tiles) {
    this.tiles = tiles;
    this.scene = scene;
    this.bundle = bundle;

    const meta = bundle.meta;
    this.widthM = Number(meta.width_m || 2426.5);
    this.heightM = Number(meta.height_m || 1774.0);
    this.halfW = this.widthM * 0.5;
    this.halfH = this.heightM * 0.5;

    this.root = new THREE.Group();
    this.root.name = 'city-root';
    this.scene.add(this.root);

    this.baseBuildingsGroup = new THREE.Group();
    this.baseBuildingsGroup.name = 'buildings-base';
    this.root.add(this.baseBuildingsGroup);

    this.surroundingGroup = new THREE.Group();
    this.surroundingGroup.name = 'surrounding-city-context';
    this.root.add(this.surroundingGroup);

    this.boundaryGroup = new THREE.Group();
    this.boundaryGroup.name = 'innovation-district-boundary';
    this.root.add(this.boundaryGroup);

    this.scenarioGroups = [];
    this.themedWallMaterials = []; // { mat, style, isInfill, catName }
    this.buildingViews = [];
    this.themedRoofMaterials = []; // { mat, style, dark }
    this.contextMaterials = [];
    this.boundaryMaterials = [];
    this.parkMaterials = [];
    this.lanternMaterials = [];
    this.bridgeSegments = [];
    this.contextBuildingsCount = 0;
    this.hasDistrictBoundary = false;

    // Night-ONLY emissive window maps (NO daytime albedo textures!)
    this.nightEmissiveTextures = {
      institutional: createNightEmissiveTexture('institutional'),
      hospital: createNightEmissiveTexture('hospital'),
      office: createNightEmissiveTexture('office'),
      residential: createNightEmissiveTexture('residential'),
      infill: createNightEmissiveTexture('infill'),
    };

    this.photoTrees = new THREE.Group();
    this.root.add(this.photoTrees);
    this.canopyGeo = buildSculptedCanopyGeometry();
    this.trunkGeo = new THREE.CylinderGeometry(0.26, 0.42, 1.0, 6);
    this.trunkGeo.translate(0, 0.5, 0);

    this.activeScenario = 0;
    this.basemap = null;
    this.layerVis = {
      buildings: true,
      surroundingBuildings: true,
      districtBoundary: true,
      trees: true,
      streetNetwork: true,
      interventions: true,
    };

    this._buildBaseBuildings();
    this._buildSurroundingContext();
    this._buildDistrictBoundary();
    this._buildScenarios();
    this.setBasemap('satellite');
    this.setScenario(0);
  }

  _simToXZ(pt) {
    return [pt[0] - this.halfW, this.halfH - pt[1]];
  }

  _addBuildingViews(parent, footprints, dark, isInfill) {
    const positions = [];
    for (const footprint of footprints) {
      if (!footprint) continue;
      const shape = normalizeFootprintXZ(footprint, this.halfW, this.halfH);
      if (shape) appendHorizontalFace(positions, shape.poly, 0.06);
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
    const plan = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({
      transparent: true, depthWrite: false, toneMapped: false,
    }));
    plan.renderOrder = -1;
    plan.visible = false;
    const model = new THREE.Group();
    parent.add(model, plan);
    this.buildingViews.push({ model, plan, dark, isInfill });
    return model;
  }

  setPlanView(enabled) {
    for (const { model, plan } of this.buildingViews) {
      model.visible = !enabled;
      plan.visible = enabled;
    }
  }

  _buildBuildingBatch(buildings, parent, isInfillBatch) {
    if (!buildings.length) return;
    const cats = this.bundle.base.building_categories || [];

    if (!isInfillBatch) {
      const dark = DARK_BUILDINGS.existing;
      const targetGroup = this._addBuildingViews(parent, buildings.map(b => b[4]), dark, false);
      const grouped = new Map();
      for (let i = 0; i < buildings.length; i++) {
        const b = buildings[i];
        const catName = cats[b[2]] || 'other';
        if (!grouped.has(catName)) grouped.set(catName, []);
        grouped.get(catName).push(b);
      }
      for (const [catName, list] of grouped.entries()) {
        this._buildCategoryMeshes(list, targetGroup, catName, false, dark);
      }
      return;
    }

    // Proposed buildings: group by DARK_LANDUSE bucket so 2D plan views (<= 5 draw calls)
    // and 3D wall/roof materials inherit per-land-use Dark Canvas colors.
    const byLandUse = new Map();
    for (let i = 0; i < buildings.length; i++) {
      const b = buildings[i];
      const catName = cats[b[2]] || 'other';
      const luKey = CAT_TO_DARK_LANDUSE[catName] || 'mixed_use';
      if (!byLandUse.has(luKey)) byLandUse.set(luKey, { dark: DARK_LANDUSE[luKey], byCat: new Map() });
      const bucket = byLandUse.get(luKey);
      if (!bucket.byCat.has(catName)) bucket.byCat.set(catName, []);
      bucket.byCat.get(catName).push(b);
    }

    for (const { dark, byCat } of byLandUse.values()) {
      const footprints = [];
      for (const list of byCat.values()) {
        for (let i = 0; i < list.length; i++) footprints.push(list[i][4]);
      }
      const targetGroup = this._addBuildingViews(parent, footprints, dark, true);
      for (const [catName, list] of byCat.entries()) {
        this._buildCategoryMeshes(list, targetGroup, catName, true, dark);
      }
    }
  }

  _buildCategoryMeshes(list, targetGroup, catName, isInfillBatch, dark) {
    const style = isInfillBatch
      ? INFILL_STYLES[catName] || INFILL_STYLES.mixed_use_infill
      : CAT_STYLES[catName] || CAT_STYLES.other;

    const { wallGeo, roofGeo } = buildCategoryGeometries(list, this.halfW, this.halfH, isInfillBatch);
    const emisTex = this.nightEmissiveTextures[style.emissiveKind] || this.nightEmissiveTextures.residential;

    if (wallGeo) {
      // Pure texture-free architectural wall with baked vertex AO + night-ONLY emissive glow!
      const wallMat = new THREE.MeshStandardMaterial({
        color: style.wallHex,
        vertexColors: true,
        emissive: new THREE.Color(style.nightEmissiveHex),
        emissiveMap: emisTex,
        emissiveIntensity: 0.0,
        roughness: style.roughness,
        metalness: style.metalness,
      });
      const wallMesh = new THREE.Mesh(wallGeo, wallMat);
      wallMesh.castShadow = true;
      wallMesh.receiveShadow = true;
      targetGroup.add(wallMesh);

      this.themedWallMaterials.push({
        mat: wallMat,
        style,
        dark,
        isInfill: isInfillBatch,
        catName,
      });
    }

    if (roofGeo) {
      const roofMat = new THREE.MeshStandardMaterial({
        color: style.roofHex,
        vertexColors: true,
        roughness: Math.min(0.95, style.roughness + 0.08),
        metalness: Math.max(0.0, style.metalness * 0.45),
        polygonOffset: true,
        polygonOffsetFactor: -1,
        polygonOffsetUnits: -1,
      });
      if (!isInfillBatch) applyAerialMaterial(roofMat, this.tiles.districtAerial, this.tiles.basemapCache.satellite.tex, this.tiles.planeSpanM);
      const roofMesh = new THREE.Mesh(roofGeo, roofMat);
      roofMesh.castShadow = true;
      roofMesh.receiveShadow = true;
      targetGroup.add(roofMesh);

      this.themedRoofMaterials.push({ mat: roofMat, style, dark });
    }
  }

  _buildBaseBuildings() {
    const baseBldgs = this.bundle.base?.buildings || [];
    this._buildBuildingBatch(baseBldgs, this.baseBuildingsGroup, false);
  }

  _buildSurroundingContext() {
    const rawList = this.bundle.context_buildings || this.bundle.base?.context_buildings || [];
    this.contextBuildingsCount = rawList.length;
    if (!rawList.length) return;

    const footprints = rawList.map(item => Array.isArray(item) ? item[0] : item?.footprint);
    const model = this._addBuildingViews(this.surroundingGroup, footprints, DARK_BUILDINGS.context, false);
    // Split into near-ring (casts shadows cleanly across border) and far-ring (fast zero shadow overhead!)
    const nearList = [];
    const farList = [];
    for (let i = 0; i < rawList.length; i++) {
      const item = rawList[i];
      const cx = Array.isArray(item) ? Number(item[1]) : Number(item?.cx ?? this.halfW);
      const cy = Array.isArray(item) ? Number(item[2]) : Number(item?.cy ?? this.halfH);
      const dist = Math.hypot(cx - this.halfW, cy - this.halfH);
      if (dist <= 1650) nearList.push(item);
      else farList.push(item);
    }

    const buildRing = (list, castShadow) => {
      if (!list.length) return;
      const geo = buildContextBuildingsGeometry(list, this.halfW, this.halfH);
      if (!geo) return;
      const mat = new THREE.MeshStandardMaterial({
        color: 0xbbb5ab,
        vertexColors: true,
        roughness: 0.90,
        metalness: 0.02,
      });
      applyAerialMaterial(mat, this.tiles.districtAerial, this.tiles.basemapCache.satellite.tex, this.tiles.planeSpanM);
      const mesh = new THREE.Mesh(geo, mat);
      mesh.castShadow = castShadow;
      mesh.receiveShadow = true;
      model.add(mesh);
      this.contextMaterials.push(mat);
    };

    buildRing(nearList, true);
    buildRing(farList, false);
  }

  _buildDistrictBoundary() {
    const rawPts = this.bundle.district_boundary || this.bundle.base?.district_boundary || [];
    if (!rawPts || rawPts.length < 3) return;
    this.hasDistrictBoundary = true;

    const ptsXZ = rawPts.map((p) => this._simToXZ(p));
    const closedXZ =
      Math.hypot(ptsXZ[0][0] - ptsXZ[ptsXZ.length - 1][0], ptsXZ[0][1] - ptsXZ[ptsXZ.length - 1][1]) > 1
        ? [...ptsXZ, ptsXZ[0]]
        : ptsXZ;

    // Soft glowing continuous outer perimeter halo (MineScope Ice-Sky Blue — renders all 96 vertices without clipping!)
    const haloGeo = buildPolylineRibbons([{ pts: closedXZ, width: 6.0 }], 1.08, 6.0);
    if (haloGeo) {
      haloGeo.computeBoundingSphere();
      const haloMat = new THREE.MeshBasicMaterial({
        color: 0x74c2ee,
        transparent: true,
        opacity: 0.28,
        depthWrite: false,
        side: THREE.DoubleSide,
        toneMapped: false,
      });
      const hm = new THREE.Mesh(haloGeo, haloMat);
      hm.frustumCulled = false;
      hm.renderOrder = 17;
      this.boundaryGroup.add(hm);
      this.boundaryMaterials.push({ mat: haloMat, role: 'halo' });
    }

    // Crisp dashed architectural core perimeter line (MineScope #a1dbff)
    const dashGeo = buildDashedBoundaryRibbons(ptsXZ, 1.28, 2.4, 28, 5);
    if (dashGeo) {
      dashGeo.computeBoundingSphere();
      const dashMat = new THREE.MeshBasicMaterial({
        color: 0xa1dbff,
        transparent: true,
        opacity: 0.96,
        depthWrite: false,
        side: THREE.DoubleSide,
        toneMapped: false,
      });
      const dm = new THREE.Mesh(dashGeo, dashMat);
      dm.frustumCulled = false;
      dm.renderOrder = 18;
      this.boundaryGroup.add(dm);
      this.boundaryMaterials.push({ mat: dashMat, role: 'dash' });
    }
  }

  _buildScenarios() {
    const polylines = this.bundle.base?.polylines || [];
    const edgeKinds = this.bundle.base?.edge_kinds || [];
    const treeKinds = this.bundle.base?.tree_kinds || ['acacia', 'olive', 'ficus', 'palm'];

    for (let sIdx = 0; sIdx < this.bundle.scenarios.length; sIdx++) {
      const sc = this.bundle.scenarios[sIdx];
      const scRoot = new THREE.Group();
      scRoot.name = `scenario-${sIdx}`;
      scRoot.visible = false;
      this.root.add(scRoot);

      const infillBuildingsGroup = new THREE.Group();
      const treesGroup = new THREE.Group();
      const streetsGroup = new THREE.Group();
      const interventionsGroup = new THREE.Group();
      const bridgesGroup = new THREE.Group();
      const railGroup = new THREE.Group();

      scRoot.add(
        infillBuildingsGroup,
        treesGroup,
        streetsGroup,
        interventionsGroup,
        bridgesGroup,
        railGroup
      );

      // 1. Extra S3 infill buildings & 10-15 story high-rises (1:1 from QGIS-synced bundle)
      const displayBuildings = sc.extra_buildings || [];
      this._buildBuildingBatch(displayBuildings, infillBuildingsGroup, true);

      // Collect infill clip zones (infill building footprints buffered 4m + shaded plazas/parks)
      // to hide overlapping satellite-photo canopy trees when this scenario is active.
      const infillClipZones = [];
      for (let i = 0; i < displayBuildings.length; i++) {
        const fp = displayBuildings[i]?.[1];
        if (fp && fp.length >= 3) {
          infillClipZones.push(this._makeClipZone(fp, 4.0));
        }
      }
      if (displayBuildings.length > 0) {
        for (const iv of sc.interventions || []) {
          if (iv.kind === 'shaded_plaza' && iv.geometry?.length >= 3) {
            infillClipZones.push(this._makeClipZone(iv.geometry, 0.0));
          }
        }
      }
      const hasInfillClip = infillClipZones.length > 0;

      // 2. Street Network Ribbons
      const roadItems = [];
      const pathItems = [];
      const promItems = [];
      const bridgeEdges = [];

      for (let i = 0; i < (sc.edges || []).length; i++) {
        const e = sc.edges[i];
        const polyIdx = e[1];
        if (polyIdx < 0 || polyIdx >= polylines.length) continue;
        const ptsRaw = polylines[polyIdx];
        if (!ptsRaw || ptsRaw.length < 2) continue;

        const kind = edgeKinds[e[2]] || 'footway';
        const widthM = Math.max(1.6, Math.min(11.0, (e[4] || 30) / 10));
        const flags = e[5] || 0;
        const isProm = Boolean(flags & 1) || kind === 'promenade';
        const isBridge = Boolean(flags & 8) || kind === 'bridge';
        const isNew = Boolean(flags & 16);

        const ptsXZ = ptsRaw.map((p) => this._simToXZ(p));

        if (isBridge) {
          bridgeEdges.push({ ptsXZ, ptsRaw, widthM, isNew });
        } else if (isProm) {
          promItems.push({ pts: ptsXZ, width: Math.max(3.6, widthM * 0.95) });
        } else if (kind === 'road') {
          roadItems.push({ pts: ptsXZ, width: Math.min(8.5, Math.max(3.4, widthM * 0.78)) });
        } else {
          pathItems.push({ pts: ptsXZ, width: Math.max(1.8, Math.min(3.5, widthM * 0.7)) });
        }
      }
      const roadGeo = buildPolylineRibbons(roadItems, 0.16, 4.8);
      if (roadGeo) {
        const mat = new THREE.MeshStandardMaterial({
          color: 0x4b555f,
          roughness: 0.92,
          metalness: 0.02,
          transparent: true,
          opacity: 0.65,
          depthWrite: false,
          polygonOffset: true,
          polygonOffsetFactor: -1,
          polygonOffsetUnits: -1,
        });
        const m = new THREE.Mesh(roadGeo, mat);
        m.renderOrder = 2;
        m.receiveShadow = true;
        streetsGroup.add(m);
      }

      const pathGeo = buildPolylineRibbons(pathItems, 0.21, 2.2);
      if (pathGeo) {
        const mat = new THREE.MeshStandardMaterial({
          color: 0xb7b2a8,
          roughness: 0.90,
          metalness: 0.0,
          transparent: true,
          opacity: 0.54,
          depthWrite: false,
          polygonOffset: true,
          polygonOffsetFactor: -2,
          polygonOffsetUnits: -2,
        });
        const m = new THREE.Mesh(pathGeo, mat);
        m.renderOrder = 3;
        m.receiveShadow = true;
        streetsGroup.add(m);
      }

      const promGeo = buildPolylineRibbons(promItems, 0.30, 4.6);
      if (promGeo) {
        const mat = new THREE.MeshStandardMaterial({
          color: 0xcabc9e,
          roughness: 0.84,
          metalness: 0.02,
          transparent: true,
          opacity: 0.72,
          depthWrite: false,
          polygonOffset: true,
          polygonOffsetFactor: -3,
          polygonOffsetUnits: -3,
        });
        const m = new THREE.Mesh(promGeo, mat);
        m.renderOrder = 4;
        m.receiveShadow = true;
        streetsGroup.add(m);
      }

      // 3. Interventions: Promenade, Shaded Plazas, Pocket Parks & Rail Bridges
      const promPolys = [];
      const parkPolys = [];
      const railCrossingLines = [];

      for (const iv of sc.interventions || []) {
        if (!iv.geometry?.length) continue;
        if (iv.id?.startsWith('int_park_pocket_')) {
          if (iv.geometry.length >= 3) {
            parkPolys.push(iv.geometry.map((p) => this._simToXZ(p)));
          }
        } else if (iv.kind === 'pedestrian_promenade' || iv.kind === 'shaded_plaza') {
          if (iv.geometry.length >= 3) {
            promPolys.push(iv.geometry.map((p) => this._simToXZ(p)));
          }
        } else if (iv.kind === 'rail_crossing' && iv.geometry.length >= 2) {
          railCrossingLines.push(iv.geometry.map((p) => this._simToXZ(p)));
        }
      }

      if (parkPolys.length) {
        const isDark = this.basemap === 'dark';
        const parkDeckGeo = buildPolygonsFlat(parkPolys, 0.28);
        const parkDeckMat = new THREE.MeshStandardMaterial({
          color: isDark ? 0x223420 : 0x3e5936,
          roughness: 0.92,
          metalness: 0.0,
          polygonOffset: true,
          polygonOffsetFactor: -2,
          polygonOffsetUnits: -2,
        });
        if (parkDeckGeo) {
          const pm = new THREE.Mesh(parkDeckGeo, parkDeckMat);
          pm.receiveShadow = true;
          interventionsGroup.add(pm);
        }
        const parkBorders = parkPolys.map((poly) => ({ pts: [...poly, poly[0]], width: 1.8 }));
        const parkBorderGeo = buildPolylineRibbons(parkBorders, 0.34, 1.8);
        const parkBorderMat = new THREE.MeshStandardMaterial({
          color: isDark ? 0x4c6b42 : 0x677b54,
          roughness: 0.86,
          metalness: 0.02,
        });
        if (parkBorderGeo) {
          const pbm = new THREE.Mesh(parkBorderGeo, parkBorderMat);
          pbm.receiveShadow = true;
          interventionsGroup.add(pbm);
        }
        this.parkMaterials.push({ deckMat: parkDeckMat, borderMat: parkBorderMat });
      }

      if (promPolys.length) {
        const deckGeo = buildPolygonsFlat(promPolys, 0.27);
        if (deckGeo) {
          const deckMat = new THREE.MeshStandardMaterial({
            color: 0xc7bba3,
            roughness: 0.86,
            metalness: 0.02,
            polygonOffset: true,
            polygonOffsetFactor: -2,
            polygonOffsetUnits: -2,
          });
          const m = new THREE.Mesh(deckGeo, deckMat);
          m.receiveShadow = true;
          interventionsGroup.add(m);
        }
        const borderItems = promPolys.map((poly) => ({ pts: [...poly, poly[0]], width: 2.2 }));
        const borderGeo = buildPolylineRibbons(borderItems, 0.33, 2.2);
        if (borderGeo) {
          const bMat = new THREE.MeshStandardMaterial({
            color: 0xb5a687,
            roughness: 0.84,
            metalness: 0.06,
          });
          const bm = new THREE.Mesh(borderGeo, bMat);
          bm.receiveShadow = true;
          interventionsGroup.add(bm);
        }
        this._addPromenadePergolasAndLanterns(interventionsGroup, sc, sIdx, displayBuildings);
      }

      // 4. Railway Trackbed + Active Coral Fences
      const activeFenceLines = [];
      for (const br of sc.barriers || []) {
        if (!br.points || br.points.length < 2) continue;
        const ptsXZ = br.points.map((p) => this._simToXZ(p));
        if (br.kind === 'rail_corridor') {
          const bedGeo = buildPolylineRibbons([{ pts: ptsXZ, width: 12.0 }], 0.29, 12.0);
          if (bedGeo) {
            const bedMat = new THREE.MeshStandardMaterial({
              color: 0x6c645d,
              roughness: 0.96,
              metalness: 0.04,
            });
            const bm = new THREE.Mesh(bedGeo, bedMat);
            bm.receiveShadow = true;
            railGroup.add(bm);
          }
          for (const offset of [-3.15, -1.72, 1.72, 3.15]) {
            const offsetPts = this._offsetPolylineXZ(ptsXZ, offset);
            const rGeo = buildPolylineRibbons([{ pts: offsetPts, width: 0.55 }], 0.48, 0.55);
            if (rGeo) {
              const rMat = new THREE.MeshStandardMaterial({
                color: 0x99aab8,
                roughness: 0.42,
                metalness: 0.68,
              });
              railGroup.add(new THREE.Mesh(rGeo, rMat));
            }
          }
        } else if (br.active) {
          activeFenceLines.push(ptsXZ);
        }
      }

      if (activeFenceLines.length) {
        const fenceGeo = buildVerticalWallRibbons(activeFenceLines, 2.8, 0.12);
        if (fenceGeo) {
          const fenceMat = new THREE.MeshStandardMaterial({
            color: 0x8b7370,
            emissive: new THREE.Color(0x412a27),
            emissiveIntensity: 0.22,
            roughness: 0.62,
            metalness: 0.15,
            side: THREE.DoubleSide,
          });
          const fm = new THREE.Mesh(fenceGeo, fenceMat);
          fm.castShadow = true;
          interventionsGroup.add(fm);
        }
      }

      // 5. Sculptural 3D Bridges
      const segList = [];
      for (const be of bridgeEdges) {
        const p0 = be.ptsXZ[0];
        const p1 = be.ptsXZ[be.ptsXZ.length - 1];
        const span = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]);
        if (span < 16) continue;
        const midSimX = (be.ptsRaw[0][0] + be.ptsRaw[be.ptsRaw.length - 1][0]) * 0.5;
        const midSimY = (be.ptsRaw[0][1] + be.ptsRaw[be.ptsRaw.length - 1][1]) * 0.5;
        const isDoubleHelix = span > 130 && midSimX > 1440 && midSimX < 1620 && midSimY > 720 && midSimY < 860;
        const isShadedSkywalk = be.isNew && span > 60;

        const bGrp = buildBridgeGroup(be.ptsXZ, Math.max(4.6, be.widthM), 5.6, {
          deckColor: isShadedSkywalk ? 0xd8dfe6 : 0xcfd6dc,
          railColor: isShadedSkywalk ? 0x74c2ee : 0x62a9d6,
          isDoubleHelix,
          isShadedSkywalk,
        });
        if (isShadedSkywalk) interventionsGroup.add(bGrp);
        else bridgesGroup.add(bGrp);

        segList.push({
          ax: be.ptsRaw[0][0],
          ay: be.ptsRaw[0][1],
          bx: be.ptsRaw[be.ptsRaw.length - 1][0],
          by: be.ptsRaw[be.ptsRaw.length - 1][1],
          deckY: 5.95,
          halfW: Math.max(6.0, be.widthM),
        });
      }

      for (const rcPts of railCrossingLines) {
        const p0 = rcPts[0];
        const p1 = rcPts[rcPts.length - 1];
        const midX = (p0[0] + p1[0]) * 0.5 + this.halfW;
        const midY = this.halfH - (p0[1] + p1[1]) * 0.5;
        const already = segList.some(
          (s) => Math.hypot((s.ax + s.bx) * 0.5 - midX, (s.ay + s.by) * 0.5 - midY) < 25
        );
        if (!already) {
          const bGrp = buildBridgeGroup(rcPts, 6.4, 5.6, {
            deckColor: 0xd8dfe6,
            railColor: 0x74c2ee,
            isShadedSkywalk: true,
          });
          interventionsGroup.add(bGrp);
        }
      }
      this.bridgeSegments.push(segList);

      // 6. Sculpted Instanced 3D Shade Trees (1:1 from QGIS per-scenario *_trees layers via bundle)
      const anchors = sc.tree_anchors || [];
      this._buildTrees(treesGroup, anchors, treeKinds, sIdx);

      this.scenarioGroups.push({
        hasInfillClip,
        infillClipZones,
        root: scRoot,
        infillBuildingsGroup,
        treesGroup,
        streetsGroup,
        interventionsGroup,
        bridgesGroup,
        railGroup,
      });
    }
  }

  _offsetPolylineXZ(pts, offset) {
    const out = [];
    for (let i = 0; i < pts.length; i++) {
      const prev = pts[Math.max(0, i - 1)];
      const next = pts[Math.min(pts.length - 1, i + 1)];
      const dx = next[0] - prev[0];
      const dz = next[1] - prev[1];
      const len = Math.hypot(dx, dz) || 1;
      out.push([pts[i][0] + (-dz / len) * offset, pts[i][1] + (dx / len) * offset]);
    }
    return out;
  }

  _addPromenadePergolasAndLanterns(targetGroup, sc, sIdx, buildings) {
    const promIv = (sc.interventions || []).find((iv) => iv.kind === 'pedestrian_promenade');
    if (!promIv || !promIv.geometry || promIv.geometry.length < 4) return;

    const pergolaCentersSim = [
      [560, 610],
      [675, 606],
      [795, 602],
      [915, 598],
      [1045, 594],
      [1135, 592],
    ];

    if (sIdx === 2) {
      for (const iv of sc.interventions || []) {
        if (
          iv.kind === 'shaded_plaza'
          && !iv.id?.startsWith('int_plaza_Z1_')
          && !iv.id?.startsWith('int_park_pocket_')
          && iv.geometry?.length >= 3
        ) {
          let sx = 0, sy = 0;
          for (const p of iv.geometry) { sx += p[0]; sy += p[1]; }
          pergolaCentersSim.push([sx / iv.geometry.length, sy / iv.geometry.length]);
        }
      }
    }

    const postMat = new THREE.MeshStandardMaterial({ color: 0x5c666e, roughness: 0.55, metalness: 0.45 });
    const timberMat = new THREE.MeshStandardMaterial({ color: 0xc99c68, roughness: 0.72, metalness: 0.05 });

    const postGeo = new THREE.BoxGeometry(0.32, 3.8, 0.32);
    const roofGeo = new THREE.BoxGeometry(16.0, 0.24, 6.2);

    const postInst = new THREE.InstancedMesh(postGeo, postMat, pergolaCentersSim.length * 4);
    postInst.castShadow = true;
    const roofInst = new THREE.InstancedMesh(roofGeo, timberMat, pergolaCentersSim.length);
    roofInst.castShadow = true;
    roofInst.receiveShadow = true;

    const dummy = new THREE.Object3D();
    let pi = 0;
    for (let i = 0; i < pergolaCentersSim.length; i++) {
      const [wx, wz] = this._simToXZ(pergolaCentersSim[i]);
      const yaw = i < 6 ? 0.035 : (i * 0.45) % 1.5;

      dummy.position.set(wx, 3.85, wz);
      dummy.rotation.set(0, yaw, 0);
      dummy.scale.set(1, 1, 1);
      dummy.updateMatrix();
      roofInst.setMatrixAt(i, dummy.matrix);

      for (const ox of [-7.0, 7.0]) {
        for (const oz of [-2.5, 2.5]) {
          const rx = ox * Math.cos(yaw) + oz * Math.sin(yaw);
          const rz = -ox * Math.sin(yaw) + oz * Math.cos(yaw);
          dummy.position.set(wx + rx, 1.9, wz + rz);
          dummy.rotation.set(0, yaw, 0);
          dummy.updateMatrix();
          postInst.setMatrixAt(pi++, dummy.matrix);
        }
      }
    }
    postInst.instanceMatrix.needsUpdate = true;
    roofInst.instanceMatrix.needsUpdate = true;
    targetGroup.add(postInst, roofInst);

    // Warm pedestrian evening lantern globes (strictly night-only in Satellite mode!)
    const lanternPts = [];
    for (let x = 485; x <= 1175; x += 44) {
      const y = 612 - ((x - 485) / 690) * 18;
      lanternPts.push([x, y - 6.5]);
      lanternPts.push([x, y + 6.5]);
    }
    if (sIdx === 2) {
      const extras = buildings;
      const stride = Math.max(1, Math.floor(extras.length / 45));
      for (let i = 0; i < extras.length; i += stride) {
        const b = extras[i];
        lanternPts.push([b[5] + 12, b[6] - 10]);
      }
    }
    const lanternGeo = new THREE.SphereGeometry(0.95, 8, 6);
    const lanternMat = new THREE.MeshBasicMaterial({
      color: 0xffd280,
      transparent: true,
      opacity: 0.0,
    });
    const lanternInst = new THREE.InstancedMesh(lanternGeo, lanternMat, lanternPts.length);
    for (let i = 0; i < lanternPts.length; i++) {
      const [wx, wz] = this._simToXZ(lanternPts[i]);
      dummy.position.set(wx, 4.4, wz);
      dummy.rotation.set(0, 0, 0);
      dummy.scale.set(1, 1, 1);
      dummy.updateMatrix();
      lanternInst.setMatrixAt(i, dummy.matrix);
    }
    lanternInst.instanceMatrix.needsUpdate = true;
    lanternInst.visible = false;
    targetGroup.add(lanternInst);
    this.lanternMaterials.push({ mat: lanternMat, mesh: lanternInst });
  }

  _makeClipZone(poly, pad = 0) {
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (let i = 0; i < poly.length; i++) {
      const px = poly[i][0], py = poly[i][1];
      if (px < minX) minX = px;
      if (py < minY) minY = py;
      if (px > maxX) maxX = px;
      if (py > maxY) maxY = py;
    }
    return {
      poly,
      pad,
      padSq: pad * pad,
      minX: minX - pad,
      minY: minY - pad,
      maxX: maxX + pad,
      maxY: maxY + pad,
    };
  }

  _pointInPoly(poly, x, y) {
    let inside = false;
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const ax = poly[i][0], ay = poly[i][1];
      const bx = poly[j][0], by = poly[j][1];
      if ((ay > y) !== (by > y) && x < ((bx - ax) * (y - ay)) / (by - ay) + ax) inside = !inside;
    }
    return inside;
  }

  _pointInClipZone(zone, x, y) {
    if (x < zone.minX || x > zone.maxX || y < zone.minY || y > zone.maxY) return false;
    const poly = zone.poly;
    if (this._pointInPoly(poly, x, y)) return true;
    if (zone.padSq <= 0) return false;
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const ax = poly[j][0], ay = poly[j][1];
      const bx = poly[i][0], by = poly[i][1];
      const dx = bx - ax, dy = by - ay;
      const lenSq = dx * dx + dy * dy;
      const t = lenSq > 1e-9 ? Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / lenSq)) : 0;
      const px = ax + t * dx, py = ay + t * dy;
      const ex = x - px, ey = y - py;
      if (ex * ex + ey * ey <= zone.padSq) return true;
    }
    return false;
  }

  addPhotoCanopy(image) {
    const canopy = sampleCanopy(image, this.bundle);
    const clipZones = this.scenarioGroups.flatMap(group => group.infillClipZones || []);
    if (clipZones.length > 0) {
      const isClipped = (t) => {
        for (let i = 0; i < clipZones.length; i++) {
          if (this._pointInClipZone(clipZones[i], t[0], t[1])) return true;
        }
        return false;
      };
      const inside = [];
      const outside = [];
      for (let i = 0; i < canopy.length; i++) {
        if (isClipped(canopy[i])) inside.push(canopy[i]);
        else outside.push(canopy[i]);
      }
      this.originalCampusTrees = new THREE.Group();
      this.photoTrees.add(this.originalCampusTrees);
      this._buildTrees(this.originalCampusTrees, inside, ['olive'], 0);
      this.originalCampusTrees.visible = !this.scenarioGroups[this.activeScenario].hasInfillClip;
      this._buildTrees(this.photoTrees, outside, ['olive'], 0);
    } else {
      this._buildTrees(this.photoTrees, canopy, ['olive'], 0);
    }
    this.photoTrees.visible = this.layerVis.trees;
  }

  _buildTrees(targetGroup, anchors, treeKinds, sIdx) {
    if (!anchors.length) return;

    const count = anchors.length;
    const trunkMat = new THREE.MeshStandardMaterial({
      color: 0x6f5742,
      roughness: 0.94,
      metalness: 0.0,
    });
    const canopyMat = new THREE.MeshStandardMaterial({
      color: 0xffffff,
      vertexColors: true,
      roughness: 0.93,
      metalness: 0.0,
    });

    const trunks = new THREE.InstancedMesh(this.trunkGeo, trunkMat, count);
    trunks.castShadow = true;
    trunks.receiveShadow = true;

    const canopies = new THREE.InstancedMesh(this.canopyGeo, canopyMat, count);
    canopies.castShadow = true;
    canopies.receiveShadow = true;

    const paletteByKind = {
      acacia: [0x676f45, 0x778054, 0x535e3a],
      olive: [0x626c4e, 0x717c56, 0x545e42],
      ficus: [0x3d6e44, 0x487a4d, 0x35623c],
      palm: [0x5b8247, 0x678e52, 0x4f763e],
    };

    const dummy = new THREE.Object3D();
    const color = new THREE.Color();
    const rand = seededRand(8101 + sIdx * 97);

    for (let i = 0; i < count; i++) {
      const [sx, sy, radRaw, hRaw, kindIdx] = anchors[i];
      const [wx, wz] = this._simToXZ([sx, sy]);
      const r = Math.max(2.6, Math.min(7.5, Number(radRaw || 4.2)));
      const h = Math.max(5.0, Math.min(13.5, Number(hRaw || 8.0)));
      const trunkH = h * 0.52;
      const yaw = rand() * Math.PI * 2;

      dummy.position.set(wx, 0.2, wz);
      dummy.rotation.set(0, yaw, 0);
      dummy.scale.set(r * 0.26, trunkH, r * 0.26);
      dummy.updateMatrix();
      trunks.setMatrixAt(i, dummy.matrix);

      dummy.position.set(wx, trunkH + h * 0.22, wz);
      dummy.rotation.set((rand() - 0.5) * 0.14, yaw, (rand() - 0.5) * 0.14);
      dummy.scale.set(r * 0.92, h * 0.42, r * 0.92);
      dummy.updateMatrix();
      canopies.setMatrixAt(i, dummy.matrix);

      const kindName = treeKinds[kindIdx] || 'acacia';
      const swatches = paletteByKind[kindName] || paletteByKind.acacia;
      color.setHex(swatches[i % swatches.length]);
      color.offsetHSL((rand() - 0.5) * 0.025, (rand() - 0.5) * 0.05, (rand() - 0.5) * 0.06);
      canopies.setColorAt(i, color);
    }

    trunks.instanceMatrix.needsUpdate = true;
    canopies.instanceMatrix.needsUpdate = true;
    if (canopies.instanceColor) canopies.instanceColor.needsUpdate = true;

    targetGroup.add(trunks, canopies);
  }

  setScenario(scIdx) {
    this.activeScenario = Math.max(0, Math.min(this.scenarioGroups.length - 1, scIdx));
    for (let i = 0; i < this.scenarioGroups.length; i++) {
      this.scenarioGroups[i].root.visible = i === this.activeScenario;
    }
    this._applyLayerVisibility();
  }

  setBasemap(basemap) {
    const next = basemap === 'dark' ? 'dark' : 'satellite';
    if (next === this.basemap) return;
    this.basemap = next;
    const isDark = next === 'dark';

    for (const { plan, dark, isInfill } of this.buildingViews) {
      const color = isDark ? dark.plan : (isInfill ? 0xb99f7e : 0xd3c9b4);
      plan.material.color.setHex(color);
      plan.material.opacity = isInfill || isDark ? 0.94 : 0.25;
    }
    for (let i = 0; i < this.themedWallMaterials.length; i++) {
      const { mat, style, dark } = this.themedWallMaterials[i];
      mat.color.setHex(isDark ? dark.wall : style.wallHex);
      mat.metalness = isDark ? 0 : style.metalness;
      mat.roughness = isDark ? 0.92 : style.roughness;
      if (isDark) mat.emissiveIntensity = 0.0;
    }
    for (let i = 0; i < this.themedRoofMaterials.length; i++) {
      const { mat, style, dark } = this.themedRoofMaterials[i];
      mat.color.setHex(isDark ? dark.roof : style.roofHex);
      mat.metalness = isDark ? 0 : Math.max(0, style.metalness * 0.45);
      mat.roughness = isDark ? 0.95 : Math.min(0.95, style.roughness + 0.08);
    }
    for (let i = 0; i < this.contextMaterials.length; i++) {
      this.contextMaterials[i].color.setHex(isDark ? DARK_BUILDINGS.context.roof : 0xbbb5ab);
    }
    for (let i = 0; i < this.boundaryMaterials.length; i++) {
      const bm = this.boundaryMaterials[i];
      if (bm.role === 'dash') {
        bm.mat.color.setHex(isDark ? 0xc4c7b2 : 0x74c2ee);
        bm.mat.opacity = isDark ? 0.76 : 0.96;
      } else {
        bm.mat.color.setHex(isDark ? 0xa6ac98 : 0x74c2ee);
        bm.mat.opacity = isDark ? 0.14 : 0.28;
      }
    }
    for (let i = 0; i < this.parkMaterials.length; i++) {
      const pm = this.parkMaterials[i];
      pm.deckMat.color.setHex(isDark ? 0x223420 : 0x3e5936);
      pm.borderMat.color.setHex(isDark ? 0x4c6b42 : 0x677b54);
    }
  }

  setLayerVisibility(layers) {
    if (layers.buildings !== undefined) this.layerVis.buildings = Boolean(layers.buildings);
    if (layers.surroundingBuildings !== undefined) {
      this.layerVis.surroundingBuildings = Boolean(layers.surroundingBuildings);
    } else if (layers.surroundingCity !== undefined) {
      this.layerVis.surroundingBuildings = Boolean(layers.surroundingCity);
    }
    if (layers.districtBoundary !== undefined) {
      this.layerVis.districtBoundary = Boolean(layers.districtBoundary);
    }
    if (layers.trees !== undefined) this.layerVis.trees = Boolean(layers.trees);
    if (layers.streetNetwork !== undefined) this.layerVis.streetNetwork = Boolean(layers.streetNetwork);
    if (layers.interventions !== undefined) this.layerVis.interventions = Boolean(layers.interventions);
    this._applyLayerVisibility();
  }

  _applyLayerVisibility() {
    this.photoTrees.visible = this.layerVis.trees;
    if (this.originalCampusTrees) {
      this.originalCampusTrees.visible = !this.scenarioGroups[this.activeScenario].hasInfillClip;
    }
    this.baseBuildingsGroup.visible = this.layerVis.buildings;
    this.surroundingGroup.visible = this.layerVis.buildings && this.layerVis.surroundingBuildings;
    this.boundaryGroup.visible = this.layerVis.districtBoundary;

    const grp = this.scenarioGroups[this.activeScenario];
    if (!grp) return;
    grp.infillBuildingsGroup.visible = this.layerVis.buildings;
    grp.treesGroup.visible = this.layerVis.trees;
    grp.streetsGroup.visible = this.layerVis.streetNetwork;
    grp.interventionsGroup.visible = this.layerVis.interventions;
    grp.bridgesGroup.visible = this.layerVis.streetNetwork || this.layerVis.interventions;
    grp.railGroup.visible = this.layerVis.streetNetwork || this.layerVis.interventions;
  }

  /**
   * Drives night-ONLY subtle architectural window glow & promenade lanterns:
   * - Strictly 0 during ALL daytime (sunElevDeg >= 3.0°)
   * - Strictly 0 in Dark Canvas mode (pure light-free view!)
   * - Warm architectural glow after sunset in Satellite Aerial mode!
   */
  updateLighting(simSeconds, sunElevDeg, nightFactor, basemap) {
    const isDark = basemap === 'dark';
    const allowNightGlow = !isDark && sunElevDeg < 3.0 && nightFactor > 0.01;

    if (!allowNightGlow) {
      for (let i = 0; i < this.themedWallMaterials.length; i++) {
        this.themedWallMaterials[i].mat.emissiveIntensity = 0.0;
      }
      for (let i = 0; i < this.lanternMaterials.length; i++) {
        this.lanternMaterials[i].mesh.visible = false;
        this.lanternMaterials[i].mat.opacity = 0.0;
      }
      return;
    }

    const h = ((simSeconds / 3600) % 24 + 24) % 24;
    let eveningActivity = 1.0;
    if (h >= 0.5 && h < 5.0) eveningActivity = 0.42;
    else if (h >= 19.0 && h <= 23.0) eveningActivity = 1.15;

    for (let i = 0; i < this.themedWallMaterials.length; i++) {
      const entry = this.themedWallMaterials[i];
      const act = entry.catName === 'soroka_hospital' ? 1.0 : eveningActivity;
      entry.mat.emissiveIntensity = nightFactor * entry.style.nightGain * act;
    }

    const showLanterns = nightFactor > 0.18;
    for (let i = 0; i < this.lanternMaterials.length; i++) {
      const lm = this.lanternMaterials[i];
      lm.mesh.visible = showLanterns;
      lm.mat.opacity = Math.min(0.92, nightFactor * 0.92);
    }
  }

  getElevationAtSimXY(x, y) {
    const segs = this.bridgeSegments[this.activeScenario];
    if (!segs || !segs.length) return 0.42;
    for (let i = 0; i < segs.length; i++) {
      const s = segs[i];
      const vx = s.bx - s.ax;
      const vy = s.by - s.ay;
      const len2 = vx * vx + vy * vy;
      if (len2 < 1) continue;
      const t = ((x - s.ax) * vx + (y - s.ay) * vy) / len2;
      if (t < 0.04 || t > 0.96) continue;
      const px = s.ax + vx * t;
      const py = s.ay + vy * t;
      const d2 = (x - px) * (x - px) + (y - py) * (y - py);
      if (d2 <= s.halfW * s.halfW) {
        const ramp = Math.min(1, Math.min((t - 0.04) / 0.12, (0.96 - t) / 0.12));
        return 0.42 + (s.deckY - 0.42) * ramp;
      }
    }
    return 0.42;
  }

  dispose() {
    for (const tex of Object.values(this.nightEmissiveTextures)) {
      tex.dispose();
    }
    this.canopyGeo?.dispose();
    this.trunkGeo?.dispose();
    this.root.traverse((obj) => {
      if (obj.isMesh || obj.isInstancedMesh) {
        obj.geometry?.dispose?.();
        if (Array.isArray(obj.material)) obj.material.forEach((m) => m.dispose?.());
        else obj.material?.dispose?.();
      }
    });
  }
}
