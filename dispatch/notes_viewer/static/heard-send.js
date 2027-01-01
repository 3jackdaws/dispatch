/* The text box shows what another endpoint (the kitchen, say) is hearing for the agent on screen. Meanwhile the round button is
 * a Send: one tap, and that endpoint sends what it has heard, without waiting for its pause or submit word
 * (POST /api/voice/send-heard). The words go out from there, as that endpoint's own prompt: never this page's text.
 *
 *   tracker   whose words are shown: each listening has an id from Dispatch, and the tap names the one that was on screen
 *   button    the button in the microphone's place, and what a tap does
 *
 * app.js (startLive, drawHud) uses both.
 */
(function (root) {
  'use strict';

  const SWAP_MS = 400; // after the round button became another, a tap meant for the one before does nothing
  const SETTLE_MS = 3000; // once it is sent, the stream says that the listening is over: this long is waited for that
  const NOTE_MS = 6000;

  // What is being said to the agent shown, by listening. isMine(directory): whether that is the agent shown; own: this
  // page's own endpoint, if it has one, whose words come first.
  function tracker(isMine, own = '') {
    let live = new Map(); // a listening's id ('' from a service that gives none) -> {listen, endpoint, text, partial}
    let under = new Set(); // every listening under way, as last said
    const over = new Set(); // ones known to be over before the stream says so
    let current = null; // the one whose words are on screen: it stays until it is over, also while another room listens

    // -> null: nothing changed; else {submitted: the text of a prompt that was sent from here, if one was}
    function take(ev) {
      const id = ev.listen || '';
      if (ev.event === 'voice') {
        const listening = ev.state === 'listening';
        under = new Set(listening ? ev.listens || [id] : []);
        for (const key of [...live.keys()]) if (!under.has(key)) live.delete(key);
        if (listening && !over.has(id)) {
          if (!ev.agent || !isMine(ev.agent)) live.delete(id);
          else if (!live.has(id)) live.set(id, { listen: id, endpoint: ev.endpoint || '', text: '', partial: '' });
        }
        return {};
      }
      if (ev.event === 'transcript') {
        if (!live.has(id) && !(id && under.has(id) && !over.has(id) && ev.agent && isMine(ev.agent))) return null;
        live.set(id, { endpoint: ev.endpoint || '', ...live.get(id), listen: id, text: ev.text || '', partial: ev.partial || '' });
        return {};
      }
      if (ev.event === 'submitted') {
        const said = live.get(id);
        if (!said) return null;
        live.delete(id);
        return { submitted: ev.text || said.text };
      }
      if (ev.event === 'offline') return clear();
      if (ev.event === 'command' || ev.event === 'error') return live.delete('') ? {} : null; // (one with an id ends with its voice event)
      return null;
    }

    function clear() {
      live = new Map();
      under = new Set();
      return {};
    }

    // whose words to show: {listen, endpoint, text, partial} or null
    function shown() {
      const words = [...live.values()].filter((d) => d.text || d.partial);
      const pick = words.find((d) => own && d.endpoint === own) || words.find((d) => d.listen === current) || words[words.length - 1] || null;
      current = pick ? pick.listen : null;
      return pick;
    }

    // the endpoint that is listening: the one whose words are shown, or one that has heard nothing yet
    const endpoint = () => ((shown() || live.values().next().value || {}).endpoint || null);
    const drop = (id) => { over.add(id); live.delete(id); };
    return { take, clear, shown, endpoint, drop };
  }

  // el: the button; form: the text box's, which gets the class to-send while it is there; mic: the phone's microphone button;
  // send(target) -> {outcome}; name(endpoint); note(text, error): a line over the box ('' clears it)
  function button({ el, form, mic, own = '', send, name, note }) {
    let said = null; // whose words the box shows
    let target = null; // ... and what a tap would send: null while the button isn't there
    let drop = () => {};
    let busy = null, pressed = null; // the listening being sent, and the one on screen when the button went down
    let swapTimer = null, settleTimer = null, noteTimer = null;
    let page = 0; // a reply that comes after the page was left says nothing there

    function draw() {
      const holding = mic && mic.dataset.state === 'holding'; // a finger is on the microphone: it stays under it
      const next = said && said.listen && !(own && said.endpoint === own) && !holding ? said : null;
      if ((next && next.listen) !== (target && target.listen)) {
        form.classList.add('swapping');
        clearTimeout(swapTimer);
        swapTimer = setTimeout(() => form.classList.remove('swapping'), SWAP_MS);
      }
      target = next;
      if (busy && (!said || said.listen !== busy)) done();
      el.hidden = !target;
      form.classList.toggle('to-send', !!target);
      if (!target) return;
      const sending = busy === target.listen;
      el.setAttribute('aria-busy', String(sending));
      el.setAttribute('aria-label', `${sending ? 'Sending' : 'Send'} what ${name(target.endpoint)} heard`);
    }

    function done() {
      busy = null;
      clearTimeout(settleTimer);
    }

    function say(text, error = false) {
      clearTimeout(noteTimer);
      note(text, error);
      if (text) noteTimer = setTimeout(() => note(''), NOTE_MS);
    }

    async function tap() {
      const at = target, down = pressed;
      pressed = null;
      if (!at || busy || (down && down !== at.listen)) return;
      const who = name(at.endpoint), mine = page;
      busy = at.listen;
      say('');
      draw();
      let outcome = '', why = '';
      try { outcome = (await send(at)).outcome; } catch (e) { why = e.message; }
      if (mine !== page) return;
      if (outcome === 'sent' || outcome === 'command' || outcome === 'over' || outcome === 'empty') {
        if (outcome === 'over') say(`${who} had already finished listening`);
        if (outcome === 'empty') say(`${who} heard nothing to send`);
        if (busy === at.listen) settleTimer = setTimeout(() => drop(at.listen), SETTLE_MS); // busy until the stream says it's over
        return;
      }
      if (busy === at.listen) done();
      say(`Couldn't send what ${who} heard${why ? `: ${why}` : ''}`, true);
      draw();
    }

    el.addEventListener('pointerdown', () => { pressed = target && target.listen; });
    el.addEventListener('click', tap);
    if (mic && typeof MutationObserver !== 'undefined') new MutationObserver(draw).observe(mic, { attributes: true, attributeFilter: ['data-state'] });

    return {
      // the words the box shows now (tracker.shown), or null; dropped(listen): take a listening that was sent off the page
      show(d, dropped) { said = d; if (dropped) drop = dropped; draw(); },
      reset() { page += 1; done(); clearTimeout(noteTimer); said = null; draw(); },
    };
  }

  Object.assign(root, { tracker, button });
})(typeof module !== 'undefined' ? module.exports : (window.heardSend = {}));
