// Service worker for the companion site. Bump CACHE when the shell changes.
// App shell: network first (so a change shows on the next open), the cached copy when offline.
// Content (/api/*): network first, cached copy when offline, marked X-From-Cache: 1 so the page doesn't put it in place of
// a newer copy it has in memory. Never /api/voice/, /api/desk/, /api/agent-files or /api/ar/.
// An answer is read to its end before it is handed on or kept, never passed through as it comes: Safari ends a worker that
// a new version replaces, and a picture it was still passing through stayed broken. One that came short is asked for again.
const CACHE = 'notes-viewer-v78';
const SHELL = [
  '/',
  '/manifest.webmanifest',
  '/static/app.css',
  '/static/desk.css',
  '/static/mac-window.css',
  '/static/glass.css',
  '/static/moves.css',
  '/static/slash-menu.css',
  '/static/viewer.css',
  '/static/agent-files.css',
  '/static/asks.css',
  '/static/artifacts.css',
  '/static/artifacts.js',
  '/static/asks.js',
  '/static/agent.js',
  '/static/desk.js',
  '/static/glass.js',
  '/static/screen-log.js',
  '/static/speaking.js',
  '/static/heard-send.js',
  '/static/dismiss.js',
  '/static/hold-key.js',
  '/static/speech-models.js',
  '/static/slash-menu.js',
  '/static/memory.js',
  '/static/moves.js',
  '/static/viewer.js',
  '/static/agent-files.js',
  '/static/push.js',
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

  if (url.pathname.startsWith('/api/voice/') || url.pathname.startsWith('/api/desk/') || url.pathname.startsWith('/api/agent-files')
    || url.pathname.startsWith('/api/ar/')
    || url.searchParams.has('download') || req.headers.has('range')) {
    return; // the voice controls, the Mac's, files from outside the notes folder, the live streams, audio and downloads: always
    // the network, never cached
  } else if (url.pathname.startsWith('/api/')) {
    url.searchParams.delete('again'); // a picture asked for again (app.js) is the same picture
    if (url.pathname === '/api/preview') url.searchParams.delete('v'); // one is kept of a file, its latest
    event.respondWith(networkFirst(event, url.href));
  } else if (url.pathname.startsWith('/static/') || SHELL.includes(url.pathname)) {
    // shell files are keyed by path alone, so the app's ?token= start page still finds them
    event.respondWith(networkFirst(event, url.pathname).catch(() => Response.error()));
  }
});

// ---- notifications (push.py sends them, push.js turns them on)

// Every push has to show something: Safari takes the subscription away for one that doesn't. The message is written as
// Safari's Declarative Web Push has it. Where Safari hands over a notification it has made of it already, it is left to show
// that one and to open its page; anywhere else it is shown here.
self.addEventListener('push', (event) => {
  if (event.notification) return;
  let said = null;
  try { said = event.data.json().notification; } catch (_) { /* not one of ours */ }
  if (!said || !said.title) said = { title: 'Dispatch', body: 'Open the app to see what is new.' };
  event.waitUntil(self.registration.showNotification(said.title, {
    body: said.body || '', tag: said.tag || '', lang: said.lang || 'en', icon: '/static/icons/icon-192.png', data: { navigate: said.navigate },
  }));
});

// A tap opens its page: in the app if it is open, else in a new window. Only ever a page of this app (#/...)
self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  let page = '';
  try { page = new URL(event.notification.data.navigate).hash; } catch (_) { /* the app as it opens */ }
  if (!page.startsWith('#/')) page = '';
  event.waitUntil((async () => {
    const open = (await self.clients.matchAll({ type: 'window', includeUncontrolled: true })).filter((c) => c.frameType !== 'nested');
    const app = open.find((c) => c.focused) || open.find((c) => c.visibilityState === 'visible') || open[0];
    if (app) {
      try {
        const front = await app.focus();
        if (page) (front || app).postMessage({ open: page });
        return;
      } catch (_) { /* it is gone, or may not come forward */ }
    }
    await self.clients.openWindow(`/${page}`);
  })());
});

// The browser changed this device's subscription by itself: the server gets the new one in place of the old
self.addEventListener('pushsubscriptionchange', (event) => {
  event.waitUntil((async () => {
    const old = event.oldSubscription;
    const sub = event.newSubscription || (old && await self.registration.pushManager.subscribe(old.options));
    if (!sub) return; // the app makes a new one when it is opened (push.js)
    await fetch('/api/voice/push/on', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-Notes-Viewer': '1' },
      body: JSON.stringify({ subscription: sub.toJSON(), ...(old ? { old: old.endpoint } : {}) }) });
  })());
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
