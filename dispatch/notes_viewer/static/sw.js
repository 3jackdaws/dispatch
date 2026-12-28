// Service worker for the notes viewer. Bump CACHE when the shell changes.
// App shell: network first (so a change shows on the next open), the cached copy when offline.
// Content (/api/*): network first, cached copy when offline, marked X-From-Cache: 1 so the page doesn't put it in place of
// a newer copy it has in memory. Never /api/voice/ or /api/desk/.
// An answer is read to its end before it is handed on or kept, never passed through as it comes: Safari ends a worker that
// a new version replaces, and a picture it was still passing through stayed broken. One that came short is asked for again.
const CACHE = 'notes-viewer-v54';
const SHELL = [
  '/',
  '/manifest.webmanifest',
  '/static/app.css',
  '/static/desk.css',
  '/static/mac-window.css',
  '/static/glass.css',
  '/static/moves.css',
  '/static/viewer.css',
  '/static/agent.js',
  '/static/desk.js',
  '/static/glass.js',
  '/static/screen-log.js',
  '/static/dismiss.js',
  '/static/memory.js',
  '/static/moves.js',
  '/static/viewer.js',
  '/static/app.js',
  '/static/mac-window.js',
  '/static/phone.js',
  '/static/phone-worklet.js',
  '/static/vendor/marked.min.js',
  '/static/vendor/qrcode.js',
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

  if (url.pathname.startsWith('/api/voice/') || url.pathname.startsWith('/api/desk/') || url.searchParams.has('download')) {
    return; // the voice controls, the Mac's, the live streams and downloads: always the network, never cached
  } else if (url.pathname.startsWith('/api/')) {
    url.searchParams.delete('again'); // a picture asked for again (app.js) is the same picture
    event.respondWith(networkFirst(event, url.href));
  } else if (url.pathname.startsWith('/static/') || SHELL.includes(url.pathname)) {
    // shell files are keyed by path alone, so the app's ?token= start page still finds them
    event.respondWith(networkFirst(event, url.pathname).catch(() => Response.error()));
  }
});

const LARGEST = 30 * 1024 * 1024; // bytes held here at once: a larger file goes through as it comes, and isn't kept

// An answer's length is what it says it is (a compressed one says how long it is compressed)
const whole = (res, body) => {
  const length = res.headers.get('Content-Length');
  return length === null || res.headers.has('Content-Encoding') || Number(length) === body.byteLength;
};

// {res, body}: a 200 with all of it. body is null for any other answer, and for one too large to hold
async function load(req) {
  for (let left = 1; ; left--) {
    const res = await fetch(req);
    if (res.status !== 200 || Number(res.headers.get('Content-Length')) > LARGEST) return { res, body: null };
    try {
      const body = await res.arrayBuffer();
      if (whole(res, body)) return { res, body };
    } catch (err) {
      if (!left) throw err;
    }
    if (!left) throw new TypeError('the answer came short');
  }
}

async function networkFirst(event, key) {
  const req = event.request;
  const cache = await caches.open(CACHE);
  try {
    const { res, body } = await load(req);
    if (!body) return res;
    const { status, statusText, headers } = res;
    event.waitUntil(cache.put(key, new Response(body, { status, statusText, headers })).catch(() => { /* no room */ }));
    return new Response(body, { status, statusText, headers });
  } catch (err) {
    const cached = await cache.match(key);
    if (!cached) throw err;
    const body = await cached.arrayBuffer();
    if (!whole(cached, body)) throw err;
    const headers = new Headers(cached.headers);
    if (key.includes('/api/')) headers.set('X-From-Cache', '1');
    return new Response(body, { status: cached.status, statusText: cached.statusText, headers });
  }
}
