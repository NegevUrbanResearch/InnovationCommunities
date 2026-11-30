import * as THREE from 'three';
import { FullScreenQuad } from 'three/examples/jsm/postprocessing/Pass.js';

// Render the same agents, encounter rings, trails and heatmaps against charcoal.
// Blending this view over the complete map fades the environment continuously,
// even where a building normally occludes an agent.
export class ActivityView {
  constructor(renderer) {
    this.renderer = renderer;
    this.scene = new THREE.Scene();
    this.scene.name = 'simulation-activity';
    this.scene.background = new THREE.Color(0x151715);
    this.size = new THREE.Vector2();
    this.target = null;
    this.quad = null;
  }

  render(camera, environmentOpacity) {
    const renderer = this.renderer;
    if (environmentOpacity === 0) {
      renderer.render(this.scene, camera);
      return;
    }
    renderer.getDrawingBufferSize(this.size);
    if (!this.target) {
      this.target = new THREE.WebGLRenderTarget(this.size.x, this.size.y, {
        colorSpace: THREE.SRGBColorSpace,
        samples: Math.min(4, renderer.capabilities.maxSamples),
      });
      this.quad = new FullScreenQuad(new THREE.MeshBasicMaterial({
        map: this.target.texture, transparent: true, depthTest: false, depthWrite: false, toneMapped: false,
      }));
    } else {
      this.target.setSize(this.size.x, this.size.y);
    }

    const previousTarget = renderer.getRenderTarget();
    const autoClear = renderer.autoClear;
    try {
      renderer.setRenderTarget(this.target);
      renderer.autoClear = true;
      renderer.render(this.scene, camera);
      renderer.setRenderTarget(previousTarget);
      renderer.autoClear = false;
      this.quad.material.opacity = 1 - environmentOpacity;
      this.quad.render(renderer);
    } finally {
      renderer.autoClear = autoClear;
      renderer.setRenderTarget(previousTarget);
    }
  }

  dispose() {
    this.target?.dispose();
    this.quad?.material.dispose();
    this.quad?.dispose();
  }
}
