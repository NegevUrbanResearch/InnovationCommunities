import * as THREE from 'three';

// Esri World Imagery export in EPSG:3857, bbox 3872902.2346,3665693.4538,
// 3876177.8795,3668160.0518. The 4096 × 3084 photograph covers these local
// metre coordinates in the simulation's equirectangular frame (subpixel error).
const WEST = -250, SOUTH = -240, WIDTH = 2800, HEIGHT = 2100;

export function loadDistrictAerial(halfW, halfH, anisotropy, onLoad) {
  const aerial = {
    texture: { value: null },
    extent: { value: new THREE.Vector4(WEST - halfW, SOUTH - halfH, WIDTH, HEIGHT) },
    ready: { value: 0 },
    enabled: { value: 1 },
  };
  const texture = new THREE.TextureLoader().load('./data/district-aerial.jpg', loaded => {
    aerial.ready.value = 1;
    onLoad(loaded.image);
  });
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = anisotropy;
  aerial.texture.value = texture;
  return aerial;
}

// Both surfaces sample the same photograph in world metres. The outer 2%
// feathers into the regional mosaic. Switching basemaps changes one uniform.
export function applyAerialMaterial(material, aerial, roofMosaic = null, regionalSpan = 1) {
  const roof = Boolean(roofMosaic);
  material.customProgramCacheKey = () => roof ? 'aerial-roof-v1' : 'aerial-ground-v1';
  material.onBeforeCompile = shader => {
    Object.assign(shader.uniforms, {
      districtImage: aerial.texture, districtExtent: aerial.extent,
      districtReady: aerial.ready, districtEnabled: aerial.enabled,
      regionalImage: { value: roofMosaic }, regionalSpan: { value: regionalSpan },
    });
    const varying = 'varying vec2 vLocalMetres;\nvarying float vUpward;';
    shader.vertexShader = shader.vertexShader
      .replace('#include <common>', '#include <common>\n' + varying)
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvLocalMetres = vec2(position.x, -position.z);\nvUpward = max(0., normal.y);');
    shader.fragmentShader = shader.fragmentShader.replace('#include <common>', `#include <common>
      ${varying}
      uniform sampler2D districtImage;
      uniform sampler2D regionalImage;
      uniform vec4 districtExtent;
      uniform float districtReady, districtEnabled, regionalSpan;
      vec3 districtPhoto(vec3 regional) {
        vec2 uv = (vLocalMetres - districtExtent.xy) / districtExtent.zw;
        vec2 edge = min(uv, 1.0 - uv);
        float weight = districtReady * smoothstep(0.0, 0.02, min(edge.x, edge.y));
        return mix(regional, texture2D(districtImage, uv).rgb, weight);
      }`);
    const color = roof
      ? `vec3 base = texture2D(regionalImage, vLocalMetres / regionalSpan + 0.5).rgb;
         vec3 tone = clamp(districtPhoto(base) * 1.16 + vec3(0.08), 0.10, 1.12);
         diffuseColor.rgb *= mix(vec3(1.0), tone, 0.93 * vUpward);`
      : `vec3 regional = diffuseColor.rgb / max(diffuse, vec3(0.001));
         diffuseColor.rgb = diffuse * districtPhoto(regional);`;
    shader.fragmentShader = shader.fragmentShader.replace('#include <map_fragment>',
      `#include <map_fragment>\nif (districtEnabled > 0.5) { ${color} }`);
  };
}

// Derive visual canopy from patches of textured foliage in the orthophoto.
// These points never enter the simulation or contribute to shade statistics.
export function sampleCanopy(image, bundle) {
  const cell = 4;
  const width = WIDTH / cell, height = HEIGHT / cell;
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  ctx.drawImage(image, 0, 0, width, height);
  const pixels = ctx.getImageData(0, 0, width, height).data;
  ctx.clearRect(0, 0, width, height);
  const block = ring => {
    if (!ring?.length) return;
    ctx.beginPath();
    for (const [i, p] of ring.entries()) {
      const x = (p[0] - WEST) / cell, y = height - (p[1] - SOUTH) / cell;
      if (i === 0) ctx.moveTo(x,y);
      else ctx.lineTo(x,y);
    }
    ctx.closePath();
    ctx.stroke();
    ctx.fill();
  };
  ctx.lineWidth = 2;
  for (const b of bundle.base?.buildings || []) block(b[4]);
  for (const b of bundle.context_buildings || []) block(Array.isArray(b) ? b[0] : b.footprint);
  for (const sc of bundle.scenarios) {
    for (const b of sc.extra_buildings || []) block(b[4]);
    for (const [x, y] of sc.tree_anchors || []) {
      ctx.fillRect((x-WEST)/cell - 2, height-(y-SOUTH)/cell - 2, 4, 4);
    }
  }
  const blocked = ctx.getImageData(0,0,width,height).data;
  const result = [];
  let seed = 291;
  const random = () => ((seed = (Math.imul(seed,1664525) + 1013904223) >>> 0) / 4294967296);
  for (let row = 3; row < height-5; row += 3) {
    for (let col = 3; col < width-5; col += 3) {
      const x = col + Math.floor(random()*3), y = row + Math.floor(random()*3);
      const i = 4 * (y * width + x);
      const r = pixels[i], g = pixels[i+1], b = pixels[i+2];
      if (blocked[i+3] || g < 26 || g > 131 || g < r*1.025 || g-b < 10) continue;
      const neighbors = [-8, 8, -width*8, width*8].map(d => pixels[i+d+1]);
      if (Math.max(...neighbors) - Math.min(...neighbors) < 24) continue;
      const radius = 3.1 + random()*2.9;
      result.push([WEST+(x+0.5)*cell, SOUTH+(height-y-0.5)*cell, radius, radius*1.8, 0]);
    }
  }
  return result;
}
