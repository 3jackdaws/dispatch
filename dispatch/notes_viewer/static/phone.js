/* The phone's microphone button, for Dispatch's endpoint "phone" (a web endpoint: dispatch/browser.py).
 *
 * Hold the button to talk: what is said while it is held is sent when it is let go (the phrase is handled straight away).
 * Tap it to start continuous listening, which is the endpoint's wake phrases as on the Mac's endpoints; tap again to stop.
 * The page holds one session while it is open and in front: an event stream from Dispatch, through the companion
 * site. The microphone is open only while the button is held or continuous listening is on. Replies and chimes come
 * back on the same stream and play here, and the phone's own microphone is not sent while they play (so it doesn't hear
 * them). Going to the background, or the stream ending, ends the session and so stops listening on both sides.
 *
 *   off        not listening: hold to talk, or tap to keep listening
 *   holding    the button is down (or was just let go): the speech is being taken
 *   listening  continuous listening: waiting for a wake phrase
 *   dictating  continuous listening, and a wake phrase was heard: the prompt is being dictated
 */
(() => {
  'use strict';

  const EP = 'phone';
  const BASE = `/api/voice/web/${EP}`;
  const TAP_MS = 300; // a press shorter than this is a tap (it toggles continuous listening); longer is a hold
  const TAIL_MS = 300; // a hold keeps sending this long after the button is let go, so the last word is in
  const BLOCK = 2560; // samples per block from the worklet (160 ms at 16 kHz, what the pipeline reads)
  const PER_POST = 2; // blocks in each audio POST (320 ms)
  const MAX_QUEUED = 8; // audio POSTs waiting before new audio is dropped (a slow link must not build up a backlog)
  const RETRY_MS = 3000; // a dropped session is opened again after this, while the page is in front

  const btn = document.getElementById('phone-mic');
  const statusEl = document.getElementById('phone-status');
  if (!btn || !statusEl) return;

  let ctx = null; // the AudioContext: the microphone's graph and the replies' playback. Made by a press (iOS needs a tap)
  let workletReady = null; // the worklet module, loading
  let es = null; // the EventSource of the page's session
  let sid = null; // the session id Dispatch made, or null
  let taken = false; // another page took the session over: this one waits for a tap
  let retry = null;
  let continuous = false; // continuous listening is on (Dispatch says so)
  let pipe = { state: 'off', reason: '' }; // the endpoint's voice state, as its pipeline reports it
  let pressing = false; // the button is down here
  let pressAt = 0;
  let tailUntil = 0; // until then the microphone keeps streaming (a hold's tail; a tap's second, while listening starts)
  let micStream = null, micSrc = null, micNode = null, micPending = null;
  let pending = [], pendingLen = 0; // blocks from the worklet that are not sent yet
  let chain = Promise.resolve(); // the POSTs, one after another, so the audio and the controls keep their order
  let queued = 0;
  let sources = []; // the replies' scheduled sources
  let unheard = []; // reply pieces that came before there was an audio context to play them
  let nextAt = 0, playEnd = 0; // when the next piece of a reply starts, and when the last one ends (AudioContext time)
  let flashUntil = 0, flashTimer = null, stopTimer = null;
  let allowed = ''; // the microphone, for this page: 'granted', 'prompt', 'denied', or '' where the browser doesn't say
  let asks = null; // a press that asks for the microphone first: {tap: it was let go, and was a tap}
  let models = null; // whether the speech models are loaded, as the service says; null: not known
  let modelsTimer = null;

  const now = () => performance.now();
  // the microphone is wanted while a session is open and listening is on, or the button is held (or just was)
  const wantMic = () => !!sid && (continuous || pressing || now() < tailUntil);

  // ---- what the button says ------------------------------------------------------------------------------------

  function render() {
    let state = 'off';
    const idle = 'Hold to talk, or tap to keep listening';
    let text = idle;
    if (taken) {
      text = 'Another page has the phone. Tap to take it back.';
    } else if (!sid) {
      state = 'offline';
      text = es ? 'Connecting…' : 'Not connected. It reconnects while this page is in front.';
    } else if (pipe.state === 'loading' && models === false) {
      state = 'offline';
      text = 'Starting: the speech models are loading';
    } else if (allowed === 'denied') {
      state = 'offline';
      text = HOW;
    } else if (asks) {
      state = 'offline';
      text = 'Allow the microphone to talk';
    } else if (pressing || (!continuous && pipe.state === 'listening')) {
      state = 'holding';
      text = pressing ? 'Holding: release to send' : 'Sending…';
    } else if (continuous && pipe.state === 'listening') {
      state = 'dictating';
      text = 'Dictating. Say submit, or pause.';
    } else if (continuous) {
      state = 'listening';
      text = 'Listening for a wake phrase. Tap to stop.';
    } else if (pipe.state === 'off' && pipe.reason) {
      state = 'off';
      text = `Off: ${pipe.reason}`;
    } else if (allowed === 'prompt') {
      text = 'Tap to allow the microphone';
    }
    btn.dataset.state = state;
    btn.setAttribute('aria-pressed', String(continuous));
    if (now() < flashUntil) return;
    statusEl.textContent = text;
    statusEl.classList.toggle('idle', text === idle); // glass.css leaves it out where there is little height
  }

  // Whether the browser lets this page use the microphone. Only asked about: the question itself comes with a press.
  // iOS says 'prompt' again once the microphone is closed, though it was allowed and won't ask twice
  const HOW = navigator.standalone !== undefined ? 'The microphone is blocked. Allow it in Settings, Safari, Microphone, then open the app again.'
    : 'The microphone is blocked. Allow it in the browser\'s settings for this site.';
  let granted = false; // it was given to this page
  function permission(state) {
    allowed = state === 'granted' || (granted && state !== 'denied') ? 'granted' : state;
    render();
  }
  async function watchPermission() {
    try {
      const p = await navigator.permissions.query({ name: 'microphone' });
      permission(p.state);
      p.onchange = () => permission(p.state);
    } catch (_) { /* it doesn't say */ }
  }

  // 'loading' is also what Dispatch has for an endpoint before anything happened on it: the service's status says
  // whether the models really are
  async function askModels() {
    clearTimeout(modelsTimer);
    if (!sid || pipe.state !== 'loading' || models) return;
    try {
      const res = await fetch('/api/voice/status', { credentials: 'same-origin', cache: 'no-store' });
      const { voice } = await res.json();
      models = voice ? voice.loaded !== false || voice.state !== 'loading' : null;
    } catch (_) { models = null; }
    if (!models && sid) modelsTimer = setTimeout(askModels, 4000);
    render();
  }

  // A short vibration. iOS Safari has no navigator.vibrate, but toggling a switch checkbox gives a haptic tick there.
  let haptic = null;
  function buzz() {
    if (navigator.vibrate && navigator.vibrate(60)) return;
    if (!haptic) {
      haptic = document.createElement('label');
      haptic.style.display = 'none';
      haptic.innerHTML = '<input type="checkbox" switch>';
      document.body.appendChild(haptic);
    }
    haptic.click();
  }

  function flash(text, ms = 4000) {
    statusEl.textContent = text;
    statusEl.classList.remove('idle');
    flashUntil = now() + ms;
    clearTimeout(flashTimer);
    flashTimer = setTimeout(render, ms + 20);
  }

  function scheduleSync(ms) {
    clearTimeout(stopTimer);
    stopTimer = setTimeout(syncMic, ms);
  }

  // ---- the session ----------------------------------------------------------------------------------------------

  function connect() {
    if (es || !shown()) return;
    clearTimeout(retry);
    retry = null;
    taken = false;
    es = new EventSource(`${BASE}/events`);
    es.onmessage = (m) => {
      let ev;
      try { ev = JSON.parse(m.data); } catch (_) { return; }
      handle(ev);
    };
    es.onerror = () => drop('Connection lost. Listening has stopped.');
    render();
  }

  // The session is over: here, listening stops, and Dispatch ends the session when the stream closes.
  function drop(why, again = true) {
    if (es) es.close();
    es = null;
    sid = null;
    continuous = pressing = false;
    asks = models = null;
    clearTimeout(modelsTimer);
    tailUntil = 0;
    stopMic();
    cut();
    pipe = { state: 'off', reason: '' };
    clearTimeout(retry);
    retry = again && shown() ? setTimeout(connect, RETRY_MS) : null;
    if (why) flash(why, 5000);
    render();
  }

  function handle(ev) {
    switch (ev.event) {
      case 'session':
        sid = ev.id;
        askModels();
        break;
      case 'web':
        if (ev.ended && ev.ended === sid) {  // our session ended: another page took it, or the endpoint was muted
          if (ev.reason === 'another page took over') {
            taken = true;
            drop('Another page has the phone. Tap to take it back.', false);
            return;
          }
          sid = null;
        }
        continuous = !!ev.continuous;
        break;
      case 'state':
        pipe = { state: ev.state || 'off', reason: ev.reason || '' };
        askModels();
        break;
      case 'submitted':
        flash(`Sent: ${String(ev.text || '').slice(0, 120)}`, 2500);
        break;
      case 'buzz': // a wake phrase was heard (in place of the wake chime, which would cover what's said next)
        buzz();
        break;
      case 'auto-submit':
        if (ev.in != null) flash(`Sending in ${Math.ceil(ev.in)} s`, 1200);
        break;
      case 'refused':
      case 'error':
        flash(ev.message || 'Something went wrong', 6000);
        break;
      case 'audio':
        play(ev);
        break;
      case 'cut':
        cut();
        break;
      case 'offline':
        break;
      default:
        break;
    }
    syncMic();
    render();
  }

  // Commands and audio are POSTed one after another, so they arrive in order. Audio is dropped when the link is behind;
  // a command is not (a dropped "up" would leave the phone holding).
  function post(url, body, type, audio) {
    if (audio && queued >= MAX_QUEUED) return;
    queued++;
    chain = chain.then(() => fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': type, 'X-Notes-Viewer': '1' },
      body,
      credentials: 'same-origin',
      keepalive: !audio, // a command sent as the page goes to the background still goes
    })).catch(() => {}).then(() => { queued--; });
  }

  function control(action, extra = {}) {
    if (!sid) return;
    post(`${BASE}/control`, JSON.stringify({ session: sid, action, ...extra }), 'application/json', false);
  }

  // ---- the microphone -------------------------------------------------------------------------------------------

  // The audio context is made, and unlocked, by a press: iOS lets audio start only from a tap.
  function ensureAudio() {
    if (!ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      ctx = new AC();
      workletReady = ctx.audioWorklet ? ctx.audioWorklet.addModule('/static/phone-worklet.js') : Promise.reject(new Error('no AudioWorklet'));
      workletReady.catch(() => {});
    }
    if (ctx.state !== 'running') ctx.resume().catch(() => {});
    const waiting = unheard;
    unheard = [];
    waiting.forEach(play);
    return ctx;
  }

  // Called from a press: getUserMedia is asked for inside the tap, as iOS requires.
  function openMic() {
    if (!ctx || !workletReady) {
      asks = null;
      flash('This browser can\'t take the microphone here');
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      asks = null;
      flash('The microphone needs this page to be opened over https');
      return;
    }
    micPending = navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    }).then((stream) => workletReady.then(() => stream)).then((stream) => {
      micPending = null;
      micStream = stream;
      micSrc = ctx.createMediaStreamSource(stream);
      micNode = new AudioWorkletNode(ctx, 'mic-worklet');
      const silent = ctx.createGain(); // the node has to reach the output to run; this keeps it silent
      silent.gain.value = 0;
      micNode.port.onmessage = (m) => onBlock(new Int16Array(m.data));
      micSrc.connect(micNode);
      micNode.connect(silent);
      silent.connect(ctx.destination);
      given();
      syncMic();
    }).catch((e) => {
      micPending = null;
      if (asks) pressing = false;
      asks = null;
      if (e && e.name === 'NotAllowedError') { granted = false; permission('denied'); } // until it is given: a press asks again
      else { flash(`Microphone: ${e && e.message ? e.message : e}`, 6000); render(); }
    });
  }

  // The microphone came. A press that had to ask for it first goes on as one, or, when it was let go meanwhile (iOS's
  // question ends it), is done: nothing was said yet. One that no question came between is the tap it was
  function given() {
    granted = true;
    permission('granted');
    const press = asks;
    asks = null;
    if (!press) return;
    if (pressing) control('down');
    else if (press.tap && now() - pressAt < 1000) {
      control('down');
      control('up', { tap: true });
      tailUntil = now() + 1000;
      scheduleSync(1050);
    } else flash('The microphone is on: hold to talk, or tap to keep listening');
    render();
  }

  function stopMic() {
    if (micNode) {
      micNode.port.onmessage = null;
      micNode.disconnect();
    }
    if (micSrc) micSrc.disconnect();
    if (micStream) micStream.getTracks().forEach((t) => t.stop()); // releases the microphone (the iOS indicator goes)
    micNode = micSrc = micStream = null;
    pending = [];
    pendingLen = 0;
  }

  // Closes the microphone when nothing wants it any more. (Opening it is only ever done from a press.)
  function syncMic() {
    if (!wantMic() && !micPending) stopMic();
  }

  function onBlock(samples) {
    if (!wantMic()) return;
    if (ctx && ctx.currentTime < playEnd + 0.25) { // a reply is playing: the phone must not send it back
      pending = [];
      pendingLen = 0;
      return;
    }
    pending.push(samples);
    pendingLen += samples.length;
    if (pendingLen >= BLOCK * PER_POST) sendPending();
  }

  function sendPending() {
    if (!pendingLen || !sid) {
      pending = [];
      pendingLen = 0;
      return;
    }
    const out = new Int16Array(pendingLen);
    let at = 0;
    for (const p of pending) {
      out.set(p, at);
      at += p.length;
    }
    pending = [];
    pendingLen = 0;
    post(`${BASE}/audio?session=${encodeURIComponent(sid)}`, out.buffer, 'application/octet-stream', true);
  }

  // ---- replies --------------------------------------------------------------------------------------------------

  // A piece of a reply or a chime: 16-bit little-endian PCM at its own rate, scheduled to follow the last one.
  function play(ev) {
    if (!ctx) { // kept until a tap makes the audio context (a reply that waited for this page, after a reload)
      unheard.push(ev);
      if (unheard.length > 3000) unheard.shift();
      flash('Tap the button once to hear replies', 5000);
      return;
    }
    const bytes = atob(ev.pcm);
    const n = bytes.length >> 1;
    const buf = ctx.createBuffer(1, n, ev.sr);
    const data = buf.getChannelData(0);
    for (let i = 0; i < n; i++) {
      const v = (bytes.charCodeAt(2 * i + 1) << 8) | bytes.charCodeAt(2 * i);
      data[i] = (v & 0x8000 ? v - 0x10000 : v) / 32768;
    }
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(ctx.destination);
    const t = ctx.currentTime;
    if (nextAt < t + 0.05) nextAt = t + 0.15; // after a gap (or the first piece), a little room for it to start
    src.start(nextAt);
    nextAt += buf.duration;
    playEnd = nextAt;
    sources.push(src);
    src.onended = () => { sources = sources.filter((s) => s !== src); };
    if (ctx.state !== 'running') ctx.resume().catch(() => {});
  }

  // A stop: the scheduled pieces are dropped at once.
  function cut() {
    unheard = [];
    for (const s of sources) {
      try { s.stop(); } catch (_) { /* already ended */ }
    }
    sources = [];
    nextAt = 0;
    playEnd = 0;
  }

  // ---- the button -----------------------------------------------------------------------------------------------

  btn.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    try { btn.setPointerCapture(e.pointerId); } catch (_) { /* not needed for the press */ }
    ensureAudio();
    if (taken) {
      connect();
      flash('Taking the phone back…');
      return;
    }
    if (!sid) {
      flash(es ? 'Connecting…' : 'Not connected yet. Try again in a moment.');
      if (!es) connect();
      return;
    }
    if (pressing) return;
    pressing = true;
    pressAt = now();
    tailUntil = 0;
    asks = allowed !== 'granted' && !micStream ? { tap: false } : null;
    if (!asks) control('down');
    if (!micStream && !micPending) openMic();
    render();
  });

  function release() {
    if (!pressing) return;
    pressing = false;
    if (asks) { // nothing was sent yet (given)
      asks.tap = now() - pressAt < TAP_MS;
    } else if (now() - pressAt < TAP_MS) { // a tap: toggles continuous listening (Dispatch decides which)
      tailUntil = now() + 1000; // the microphone keeps going until the change is known
      sendPending();
      control('up', { tap: true });
      scheduleSync(1050);
    } else { // a hold: the speech goes on a moment, then is sent
      tailUntil = now() + TAIL_MS;
      setTimeout(() => {
        sendPending();
        control('up', { tap: false });
      }, TAIL_MS);
      scheduleSync(TAIL_MS + 50);
    }
    render();
  }

  btn.addEventListener('pointerup', release);
  btn.addEventListener('pointercancel', release);
  btn.addEventListener('lostpointercapture', release);
  btn.addEventListener('contextmenu', (e) => e.preventDefault());

  // Going to the background, or leaving an agent's conversation (app.js sets body.in-session and says so), ends
  // listening, and the session with it. Coming back opens it again.
  const shown = () => !document.hidden && document.body.classList.contains('in-session');
  const follow = () => {
    if (shown()) {
      connect();
    } else {
      if (sid) control('off');
      drop('', false);
    }
  };
  document.addEventListener('visibilitychange', follow);
  window.addEventListener('dispatch:session', follow);

  render();
  watchPermission();
  if (shown()) connect();
})();
