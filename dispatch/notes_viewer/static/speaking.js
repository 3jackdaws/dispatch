/* The speaker button at the right end of the top bar: pauses what Dispatch says, on every endpoint, and plays it again.
 * The service keeps the state (its setting speaking_muted), so every page asks for it (GET /api/voice/speaking) while it is
 * on screen. It is not a mute of a microphone: those are on the Voice and Status pages.
 *
 * Its tooltip says what a click does. It opens on a mouse's hover and on keyboard focus, never on a touch, where it could
 * stay open; there it only shows for a moment, when the change failed. The button's name stays the same and aria-pressed
 * says whether it is muted; the tooltip describes the way back. */
(() => {
  'use strict';
  const URL = '/api/voice/speaking';
  const POLL_MS = 3000;
  const HOVER_MS = 100;
  const FAILED_MS = 4000;
  const EDGE = 8; // px kept between the tooltip and the window's edges
  const PAUSE = 'Pause speaking output', PLAY = 'Play speaking output';

  const button = document.getElementById('speaking');
  const tip = document.createElement('div');
  tip.id = 'speaking-tip';
  tip.className = 'speaking-tip';
  tip.hidden = true;
  document.body.append(tip);

  let muted = false;  // as shown
  let saved = false;  // as the service last had it
  let sending = false;
  let changes = 0;    // an answer asked for before a click is older than the click
  let over = false, focused = false, failed = '';
  let hoverTimer = null, failedTimer = null;

  function place() {
    const b = button.getBoundingClientRect();
    if (!b.width) { tip.hidden = true; return; } // the bar is gone (a phone's keyboard)
    const width = document.documentElement.clientWidth, middle = b.left + b.width / 2;
    const w = tip.offsetWidth;
    const left = Math.max(EDGE, Math.min(middle - w / 2, width - EDGE - w));
    tip.style.left = `${left}px`;
    tip.style.top = `${b.bottom + 8}px`;
    tip.style.setProperty('--at', `${middle - left}px`);
  }

  function draw() {
    button.setAttribute('aria-pressed', String(muted));
    if (muted) button.setAttribute('aria-describedby', tip.id); else button.removeAttribute('aria-describedby');
    tip.setAttribute('role', failed ? 'alert' : 'tooltip');
    tip.textContent = failed || (muted ? PLAY : PAUSE);
    tip.hidden = !(over || focused || failed);
    if (!tip.hidden) place();
  }

  function close() {
    clearTimeout(hoverTimer);
    clearTimeout(failedTimer);
    over = focused = false;
    failed = '';
    draw();
  }

  function say(why) {
    failed = why;
    clearTimeout(failedTimer);
    failedTimer = setTimeout(() => { failed = ''; draw(); }, FAILED_MS);
  }

  async function ask() {
    if (document.hidden || sending) return;
    const at = changes;
    try {
      const res = await fetch(URL, { credentials: 'same-origin', cache: 'no-store' });
      if (!res.ok) return;
      const got = await res.json();
      if (at !== changes || sending) return;
      saved = !!got.muted;
      if (saved !== muted) { muted = saved; draw(); }
    } catch (_) { /* as it was; asked again soon */ }
  }

  // one change at a time: clicks meanwhile only say what is wanted in the end
  async function send() {
    if (sending) return;
    sending = true;
    while (muted !== saved) {
      const want = muted;
      let why = '';
      try {
        const res = await fetch(URL, { method: 'POST', credentials: 'same-origin', body: JSON.stringify({ muted: want }),
          headers: { 'Content-Type': 'application/json', 'X-Notes-Viewer': '1' } });
        if (!res.ok) why = (await res.json().catch(() => ({}))).error || `Error ${res.status}`;
      } catch (_) { why = 'No connection'; }
      if (why) { muted = saved; say(`Not changed: ${why}`); } else saved = want;
    }
    sending = false;
    changes += 1;
    draw();
  }

  button.addEventListener('click', () => {
    changes += 1;
    clearTimeout(failedTimer);
    failed = '';
    muted = !muted;
    draw();
    send();
  });

  button.addEventListener('pointerenter', (ev) => {
    if (ev.pointerType === 'touch') return;
    clearTimeout(hoverTimer);
    hoverTimer = setTimeout(() => { over = true; draw(); }, HOVER_MS);
  });
  button.addEventListener('pointerleave', () => { clearTimeout(hoverTimer); over = false; draw(); });
  button.addEventListener('pointerdown', (ev) => { if (ev.pointerType === 'touch') close(); });
  button.addEventListener('focus', () => { focused = button.matches(':focus-visible'); draw(); });
  button.addEventListener('blur', () => { focused = false; draw(); });
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') close(); });
  window.addEventListener('resize', () => { if (!tip.hidden) place(); });

  document.addEventListener('visibilitychange', () => { if (document.hidden) close(); else ask(); });
  window.addEventListener('focus', ask);
  setInterval(ask, POLL_MS);
  draw();
  ask();
})();
