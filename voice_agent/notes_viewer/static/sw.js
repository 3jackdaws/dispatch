// Service worker for the notes viewer. Bump CACHE when the shell changes.
// App shell: stale-while-revalidate (opens instantly, refreshes in the background).
// Content (/api/*): network first, cached copy when offline.
const CACHE = 'notes-viewer-v3';
const SHELL = [
  '/',
  '/manifest.webmanifest',
  '/static/app.css',
  '/static/app.js',
  '/static/vendor/marked.min.js',
  '/static/vendor/purify.min.js',
  '/static/vendor/highlight.min.js',
  '/static/vendor/hl-light.css',
  '/static/vendor/hl-dark.css',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/icons/apple-touch-icon.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    // one failure (say, the cookie missing) must not stop the install
    await Promise.all(SHELL.map((url) => cache.add(new Request(url, { credentials: 'same-origin' })).catch(() => {})));
    self.skipWaiting();
  })());
});

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key !== CACHE) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  if (url.pathname.startsWith('/api/voice/')) {
    return; // the voice controls and the live stream: always the network, never cached
  } else if (url.pathname.startsWith('/api/')) {
    event.respondWith(networkFirst(req));
  } else if (url.pathname.startsWith('/static/') || SHELL.includes(url.pathname)) {
    event.respondWith(staleWhileRevalidate(req));
  }
});

async function networkFirst(req) {
  const cache = await caches.open(CACHE);
  try {
    const res = await fetch(req);
    if (res.status === 200) cache.put(req, res.clone());
    return res;
  } catch (err) {
    const cached = await cache.match(req);
    if (cached) return cached;
    throw err;
  }
}

async function staleWhileRevalidate(req) {
  // shell files are keyed by path alone, so the app's ?token= start page still finds them
  const key = new URL(req.url).pathname;
  const cache = await caches.open(CACHE);
  const cached = await cache.match(key);
  const fresh = fetch(req).then((res) => {
    if (res.status === 200) cache.put(key, res.clone());
    return res;
  }).catch(() => null);
  if (cached) return cached;
  return (await fresh) || Response.error();
}
