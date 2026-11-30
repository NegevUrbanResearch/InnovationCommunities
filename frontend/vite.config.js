import { defineConfig } from 'vite';

export default defineConfig({
  base: './',
  publicDir: 'public',
  server: {
    host: '127.0.0.1',
    port: 4176,
    strictPort: false,
  },
  preview: {
    host: '127.0.0.1',
    port: 4176,
    strictPort: false,
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    assetsDir: 'assets',
    target: 'es2022',
    sourcemap: false,
    chunkSizeWarningLimit: 1500,
    rollupOptions: {
      output: {
        manualChunks: {
          three: ['three'],
          atmosphere: [
            '@takram/three-atmosphere',
            '@takram/three-geospatial',
            'astronomy-engine',
            'postprocessing',
          ],
        },
      },
    },
  },
  optimizeDeps: {
    include: [
      'three',
      'postprocessing',
      '@takram/three-atmosphere',
      '@takram/three-geospatial',
      'astronomy-engine',
    ],
  },
});
