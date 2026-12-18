import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vite';

// E2E_API_TARGET: the hygiene pipeline points this at a dead port (http://127.0.0.1:9) so an UNMOCKED /api call
// fails loudly instead of reaching the live dev backend/brokers. Default unchanged.
const API_TARGET = /** @type {any} */ (process.env).E2E_API_TARGET || 'https://dev.ramboq.com';
const WS_TARGET = API_TARGET.replace(/^http/, 'ws');

export default defineConfig({
  plugins: [sveltekit()],
  // Parallel agents/runs can point VITE_CACHE_DIR at a private dir so dep-optimizer caches never collide.
  cacheDir: /** @type {any} */ (process.env).VITE_CACHE_DIR || 'node_modules/.vite',
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: API_TARGET,
        changeOrigin: true,
        secure: true,
      },
      '/ws': {
        target: WS_TARGET,
        ws: true,
        changeOrigin: true,
        secure: true,
      },
    },
  },
});
