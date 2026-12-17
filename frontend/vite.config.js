import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vite';

export default defineConfig({
  plugins: [sveltekit()],
  // Parallel agents/runs can point VITE_CACHE_DIR at a private dir so dep-optimizer caches never collide.
  cacheDir: /** @type {any} */ (process.env).VITE_CACHE_DIR || 'node_modules/.vite',
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'https://dev.ramboq.com',
        changeOrigin: true,
        secure: true,
      },
      '/ws': {
        target: 'wss://dev.ramboq.com',
        ws: true,
        changeOrigin: true,
        secure: true,
      },
    },
  },
});
