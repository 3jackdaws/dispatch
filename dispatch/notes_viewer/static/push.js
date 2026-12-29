/* Notifications on this device (Web Push): the Voice page's card that turns them on and off, says what is in the way, chooses
 * what they are for and sends a test. The server keeps the device (push.py); sw.js shows what comes.
 *
 * Safari asks for permission only in a tap, and wants subscribe called straight from it: so the key, the service worker and what
 * this browser has are fetched when the card is drawn, not after the tap.
 */
(() => {
  'use strict';

  const KEPT = 'nv.push'; // localStorage: this device's id while notifications are on here
  const BASE = '/api/voice/push';
  const WORKER_MS = 10_000; // the service worker has this long to be there

  const bytes = (key) => Uint8Array.from(atob(key.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));

  // win: the window; installed(): opened from the Home Screen; changed(): the card is to be drawn again
  function create({ win, installed, changed = () => {} }) {
    const nav = win.navigator;
    const iphone = nav.standalone !== undefined && nav.maxTouchPoints > 1; // or an iPad, which says it is a Mac
    const android = /Android/.test(nav.userAgent || '');
    const st = { ready: false, busy: false, on: false, events: {}, kinds: [], note: '', bad: false, reason: '' };
    let key = null, reg = null, sub = null;

    const kept = () => { try { return win.localStorage.getItem(KEPT); } catch (_) { return null; } };
    const keep = (id) => { try { if (id) win.localStorage.setItem(KEPT, id); else win.localStorage.removeItem(KEPT); } catch (_) { /* asked for each time */ } };
    const say = (note, bad = false) => { st.note = note; st.bad = bad; };

    async function call(action, body) {
      const res = await win.fetch(action ? `${BASE}/${action}` : BASE, { credentials: 'same-origin', cache: 'no-store',
        ...(action ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Notes-Viewer': '1' }, body: JSON.stringify(body) } : {}) });
      const got = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(got.error || `Error ${res.status}`);
      return got;
    }

    // why they can't be turned on here, and what to do about it; '' when they can
    function problem() {
      if (!win.isSecureContext) return 'Notifications need the app opened at its https address, not at the Mac\'s own on the home network.';
      if (iphone && !installed()) return 'On an iPhone, notifications work only in the installed app. In Safari, tap Share, then Add to Home Screen, and open Dispatch from its icon there.';
      if (!nav.serviceWorker || !win.PushManager || !win.Notification) {
        return iphone ? 'Notifications need iOS 16.4 or later: update the phone in Settings, General, Software Update.' : 'This browser can\'t show notifications from the app.';
      }
      if (win.Notification.permission === 'denied') {
        return iphone ? 'Notifications are blocked for this app. On the phone, open Settings, Notifications, Dispatch, turn on Allow Notifications, then come back here.'
          : android ? 'Notifications are blocked for this app. Open the phone\'s Settings, Apps, Dispatch (or this browser), Notifications, allow them, then come back here.'
            : 'Notifications are blocked for this site. Allow them in the browser\'s settings for this site, then come back here.';
      }
      return st.reason;
    }

    const took = (got) => { st.on = !!got.on; st.events = got.events || {}; keep(got.on ? got.id : null); };

    // what this browser and the server have
    async function look() {
      st.reason = '';
      if (problem()) { st.on = false; st.ready = true; return; }
      const info = await call('');
      st.kinds = info.events || [];
      st.reason = info.key ? '' : info.reason || 'The Mac can\'t send notifications.';
      if (!info.key) { st.on = false; st.ready = true; return; }
      key = bytes(info.key);
      reg = await Promise.race([nav.serviceWorker.ready, new Promise((_, no) => { win.setTimeout(() => no(new Error('The app isn\'t ready yet: close it and open it again.')), WORKER_MS); })]);
      sub = await reg.pushManager.getSubscription();
      const old = sub && sub.options && sub.options.applicationServerKey;
      if (old && String(new Uint8Array(old)) !== String(key)) { await sub.unsubscribe(); sub = null; } // the Mac's key is another one now
      const was = kept();
      const got = sub ? await call('state', { endpoint: sub.endpoint }) : { on: false };
      if (!got.on && was) { // on until now, and its subscription ended: a new one, if the browser gives it without a tap
        try {
          if (sub) await sub.unsubscribe();
          sub = null;
          sub = await subscribe();
          took(await call('on', { subscription: sub.toJSON() }));
        } catch (_) {
          took({ on: false });
          say('Notifications stopped on this device. Turn them on again.', true);
        }
      } else took(got);
      st.ready = true;
    }

    const subscribe = () => reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });

    // one thing at a time, and the card drawn before and after; f starts at once, still in the tap
    async function act(f) {
      if (st.busy) return;
      st.busy = true;
      say('');
      const going = f();
      changed();
      try { await going; } catch (e) { say(e.message, true); }
      st.busy = false;
      changed();
    }

    const refresh = () => act(look);

    const turnOn = () => act(async () => {
      let got;
      try {
        got = await subscribe(); // the browser asks for permission here
      } catch (e) {
        if (win.Notification.permission === 'denied') return; // problem() says what to do
        throw new Error(win.Notification.permission === 'default' ? 'Notifications weren\'t allowed. Tap again, and choose Allow.' : `Couldn't turn them on: ${e.message}`);
      }
      sub = got;
      took(await call('on', { subscription: sub.toJSON() }));
      say('Notifications are on. Send a test to see one.');
    });

    const turnOff = () => act(async () => {
      if (sub) {
        await call('off', { endpoint: sub.endpoint });
        await sub.unsubscribe().catch(() => { /* the Mac doesn't send to it any more */ });
      }
      sub = null;
      took({ on: false });
    });

    const test = () => act(async () => {
      const was = kept();
      try {
        took(await call('test', { endpoint: sub.endpoint }));
        say('Sent. It should show in a few seconds, here or among the phone\'s notifications.');
      } catch (e) {
        await look().catch(() => { /* the first error is the one to say */ });
        // one that had ended is made again there, when the browser allows it
        throw new Error(st.on && kept() !== was ? 'The subscription had ended, and there is a new one now. Send the test again.' : e.message);
      }
    });

    const choose = (id, on) => act(async () => took(await call('events', { endpoint: sub.endpoint, events: { [id]: on } })));

    return { st, problem, refresh, turnOn, turnOff, test, choose, was: () => !!kept(),
      // on what the page asks for while it is on screen, so that what it shows isn't notified of too
      header: () => { const id = kept(); return id ? { 'X-Push-Device': id } : {}; } };
  }

  if (typeof module !== 'undefined') { module.exports = { create }; return; }

  const { h, icon } = window.agentView;
  const el = h('section', { class: 'card look push', 'aria-label': 'Notifications' });
  const draw = () => {
    const { st } = push, problem = push.problem();
    const button = (label, onclick, cls = '') => h('button', { type: 'button', class: `btn ${cls}`, disabled: st.busy || !st.ready || null, onclick }, label);
    const on = st.on && !problem;
    el.replaceChildren(...[
      h('div', { class: 'card-head' }, h('span', null, icon('bell'), 'Notifications on this device'),
        h('span', { class: `pill${on ? ' ok' : ''}` }, !st.ready ? '…' : on ? 'on' : 'off')),
      problem ? h('p', { class: 'say' }, problem) : null,
      !problem && !on ? h('p', { class: 'say' }, 'When a worker finishes or fails, when the agent needs an answer from you, and when it has replied to a prompt from your phone.') : null,
      ...(on ? st.kinds.map((k) => h('label', { class: 'switch' }, k.label,
        h('input', { type: 'checkbox', role: 'switch', checked: st.events[k.id] || null, disabled: st.busy || null, onchange: (ev) => push.choose(k.id, ev.target.checked) }),
        h('span', { class: 'track' }))) : []),
      problem ? null : h('div', { class: 'btns' }, on ? [button('Send a test', push.test), button('Turn off', push.turnOff)]
        : button('Turn on notifications', push.turnOn, 'primary')),
      h('p', { class: `say${st.bad ? ' bad' : ''}`, role: 'status', hidden: !st.note || null }, st.note),
    ].filter(Boolean));
  };
  const push = create({ win: window, installed: window.glass.installed, changed: draw });
  document.addEventListener('visibilitychange', () => { if (!document.hidden && el.isConnected) push.refresh(); }); // back from Settings
  if (push.was()) push.refresh(); // a subscription that ended is made again
  window.pushes = { header: push.header, card: () => { draw(); push.refresh(); return el; }, el };
})();
