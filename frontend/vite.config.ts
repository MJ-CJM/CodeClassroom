import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import { createHash } from 'node:crypto'

export default defineConfig({
  plugins: [vue(), {
    name: 'offline-app-shell',
    enforce: 'post',
    apply: 'build',
    generateBundle(_options, bundle) {
      const assets = [...new Set(['/index.html', ...Object.keys(bundle).filter(name => !name.endsWith('.map')).map(name => `/${name}`)])]
      const version = createHash('sha256').update(JSON.stringify(assets)).digest('hex').slice(0, 16)
      this.emitFile({ type: 'asset', fileName: 'sw.js', source: `
const CACHE = 'codeclassroom-static-${version}';
const ASSETS = ${JSON.stringify(assets)};
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(ASSETS)));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key.startsWith('codeclassroom-static-') && key !== CACHE).map(key => caches.delete(key)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', event => {
  const request = event.request;
  const url = new URL(request.url);
  // Account, API and student data always go to the server; never store them in HTTP cache.
  if (request.method !== 'GET' || url.origin !== self.location.origin || url.pathname === '/api' || url.pathname.startsWith('/api/')) return;
  if (request.mode === 'navigate') {
    event.respondWith(fetch(request).catch(() => caches.open(CACHE).then(cache => cache.match('/index.html'))));
  } else if (ASSETS.includes(url.pathname)) {
    event.respondWith(caches.open(CACHE).then(cache => cache.match(url.pathname).then(cached => cached || fetch(request))));
  }
});
` })
    },
  }],
  server: { proxy: { '/api': { target: process.env.API_PROXY_TARGET || 'http://127.0.0.1:8000', changeOrigin: false } } },
  worker: { format: 'es' },
  test: { environment: 'jsdom', restoreMocks: true, include: ['src/**/*.test.ts'] },
  build: { chunkSizeWarningLimit: 1500 },
})
