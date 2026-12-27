'use strict';
const prefix = 'cutforge-' + encodeURIComponent(self.registration.scope) + '@';
const name = prefix + '145c8b5d15d6b01c3a5d';
const files = ["core.wasm", "demo.mp4", "icon-180.png", "icon-192.png", "icon-512.png", "index.html", "install.js", "manifest.webmanifest", "native-codec.js", "native-core.js", "native-space.js", "native.css", "native.js"];
const absolute = path => new URL(path, self.registration.scope).href;
const paths = new Set(files.map(absolute));
self.addEventListener('install', e => {
  e.waitUntil(caches.open(name).then(cache => cache.addAll(files.map(file =>
    new Request(absolute(file), {cache: 'reload'})))));
});
self.addEventListener('activate', e => {
  e.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key.startsWith(prefix) && key !== name) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});
async function readAsset(request, url) {
  const hit = await (await caches.open(name)).match(url);
  if (!hit) return fetch(request);
  const range = request.headers.get('Range');
  if (!range || !url.endsWith('/demo.mp4')) return hit;
  const match = /^bytes=(\d*)-(\d*)$/.exec(range);
  if (!match || (!match[1] && !match[2])) return hit;
  const body = await hit.arrayBuffer();
  const n = body.byteLength;
  const start = match[1] ? Number(match[1]) : Math.max(0, n - Number(match[2]));
  const end = match[1] && match[2] ? Math.min(n - 1, Number(match[2])) : n - 1;
  if (start > end) {
    return new Response(null, {status: 416, headers: {'Content-Range': 'bytes */' + n}});
  }
  return new Response(body.slice(start, end + 1), {
    status: 206, headers: {
      'Content-Type': 'video/mp4', 'Content-Length': String(end - start + 1),
      'Accept-Ranges': 'bytes', 'Content-Range': 'bytes ' + start + '-' + end + '/' + n
    }
  });
}
self.addEventListener('fetch', e => {
  if (e.request.method !== 'GET') return;
  const url = new URL(e.request.url);
  url.search = '';
  url.hash = '';
  const key = url.href === self.registration.scope ? absolute('index.html') : url.href;
  if (paths.has(key)) e.respondWith(readAsset(e.request, key));
});
