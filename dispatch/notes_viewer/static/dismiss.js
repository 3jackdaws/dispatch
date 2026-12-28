/* Taking a finished sub-agent or worker off the list in the touch layout: a swipe sideways or its X, with a moment to undo.
 * A worker is dismissed as the X on the Mac does it (its session is closed), which can't be taken back: so it is asked for
 * only when the Undo is over. A sub-agent is Claude Code's own, there is nothing to close: it is hidden, on this device.
 * app.js draws the cards, and leaves out what hides() says. */
window.dismissing = (() => {
  'use strict';
  const HIDDEN = 'nv.hiddenRuns'; // localStorage: the sub-agents hidden here, the newest last
  const UNDO_MS = 5000;
  const EDGE = 28; // from the screen's side the swipe is Safari's (back)
  const SLOP = 10; // px before a drag is one way or the other

  let runs = [];
  try { runs = JSON.parse(localStorage.getItem(HIDDEN) || '[]'); if (!Array.isArray(runs)) runs = []; } catch (_) { runs = []; }
  const keep = () => { try { localStorage.setItem(HIDDEN, JSON.stringify(runs = runs.slice(-300))); } catch (_) { /* until the page is closed */ } };
  const gone = new Set(); // workers dismissed here: the list may still have them for a moment
  let waiting = null; // {kind, id, title, send, timer}: what Undo takes back
  let redraw = () => {};

  // ---- the swipe, apart from the page: what a finger's positions come to
  function track(x, y, width, t) {
    let way = null, dx = 0, last = { x, t }, speed = 0;
    const enough = Math.min(150, width * 0.4);
    return {
      move(nx, ny, nt) {
        if (way === null && Math.hypot(nx - x, ny - y) > SLOP) way = Math.abs(nx - x) > 1.5 * Math.abs(ny - y) ? 'side' : 'scroll';
        if (way === 'side') { dx = nx - x; if (nt > last.t) speed = (nx - last.x) / (nt - last.t); last = { x: nx, t: nt }; }
        return { way, dx, far: way === 'side' && Math.abs(dx) >= enough };
      },
      // far enough, or a flick the same way; a finger that rested first is no flick
      end(nt) { return way === 'side' && (Math.abs(dx) >= enough || (Math.abs(dx) > 48 && nt - last.t < 80 && speed * Math.sign(dx) > 0.6)); },
    };
  }

  // ---- what is off the list
  function hides(kind, entry, running) {
    const id = entry.id;
    if (running) { // it works again: back on the list, and not dismissed after all
      if (waiting && waiting.kind === kind && waiting.id === id) undo();
      if (kind === 'subagent' && runs.includes(id)) { runs = runs.filter((r) => r !== id); keep(); }
      gone.delete(id);
      return false;
    }
    return (waiting && waiting.kind === kind && waiting.id === id) || (kind === 'subagent' ? runs.includes(id) : gone.has(id));
  }

  let toast = null;
  function say(text, action) {
    if (toast) toast.remove();
    toast = null;
    if (!text) return;
    toast = document.createElement('div');
    toast.className = 'undo';
    toast.setAttribute('role', 'status');
    const words = document.createElement('span');
    words.textContent = text;
    toast.append(words);
    if (action) { const b = document.createElement('button'); b.type = 'button'; b.textContent = 'Undo'; b.onclick = action; toast.append(b); }
    document.body.append(toast);
  }

  function undo() {
    if (!waiting) return;
    clearTimeout(waiting.timer);
    waiting = null;
    say(null);
    redraw();
  }

  async function finish(leaving = false) {
    const w = waiting;
    if (!w) return;
    clearTimeout(w.timer);
    waiting = null;
    say(null);
    if (w.kind === 'subagent') { runs.push(w.id); keep(); return; }
    gone.add(w.id);
    try { await w.send(leaving); } catch (e) { // it stays on the list: running again, or Dispatch didn't answer
      gone.delete(w.id);
      say(`Not closed: ${e.message}`);
      const mine = toast;
      setTimeout(() => { if (toast === mine) say(null); }, UNDO_MS);
      redraw();
    }
  }

  // send(leaving) dismisses a worker: a promise
  function start({ kind, id, title, verb, send }) {
    finish(); // the one before has had its moment
    waiting = { kind, id, send, timer: setTimeout(() => finish(), UNDO_MS) };
    say(`${verb}: ${title}`, undo);
    redraw();
  }
  document.addEventListener('visibilitychange', () => { if (document.hidden) finish(true); });
  window.addEventListener('pagehide', () => finish(true));

  // ---- a row under a finger
  let held = null; // {row, back()}: the list isn't redrawn under it
  let missed = false; // a redraw waits for it
  const calm = matchMedia('(prefers-reduced-motion: reduce)');
  const letGo = () => { held = null; if (missed) { missed = false; redraw(); } };

  function row(li, key, verb, dismiss) {
    li.classList.add('swipes');
    let t = null, under = null, sliding = 0;
    const drop = () => { if (under) under.remove(); under = null; li.style.transform = li.style.transition = ''; li.classList.remove('swiping'); };
    const slide = (to, then) => {
      t = null;
      clearTimeout(sliding); // it was on its way out, and runs again
      if (calm.matches) { drop(); then(); return; }
      li.style.transition = 'transform 0.18s ease-out';
      li.style.transform = `translateX(${to}px)`;
      if (under && !to) under.style.opacity = '0';
      sliding = setTimeout(() => { drop(); then(); }, 190);
    };
    const back = () => slide(0, letGo);
    li.addEventListener('touchstart', (ev) => {
      if (held) { if (t && ev.touches.length > 1) back(); return; }
      const f = ev.touches[0];
      if (ev.touches.length !== 1 || f.clientX < EDGE || f.clientX > window.innerWidth - EDGE) return;
      t = track(f.clientX, f.clientY, li.offsetWidth, ev.timeStamp);
    }, { passive: true });
    li.addEventListener('touchmove', (ev) => {
      if (!t) return;
      const f = ev.touches[0], at = t.move(f.clientX, f.clientY, ev.timeStamp);
      if (at.way === 'scroll') { t = null; return; }
      if (at.way !== 'side') return;
      if (ev.cancelable) ev.preventDefault(); // the list doesn't scroll along
      if (!held) {
        held = { key, back };
        li.classList.add('swiping');
        under = document.createElement('div');
        under.className = 'swipe-under';
        under.setAttribute('aria-hidden', 'true');
        under.textContent = verb;
        under.style.top = `${li.offsetTop}px`; under.style.height = `${li.offsetHeight}px`;
        li.parentElement.append(under);
      }
      li.style.transform = `translateX(${at.dx}px)`;
      const wide = Math.max(0, Math.abs(at.dx) - 6);
      under.style.width = `${wide}px`;
      under.style.left = at.dx > 0 ? `${li.offsetLeft}px` : `${li.offsetLeft + li.offsetWidth - wide}px`;
      under.classList.toggle('far', at.far);
    }, { passive: false });
    const end = (ev) => {
      if (!t) return;
      const go = ev.type === 'touchend' && t.end(ev.timeStamp);
      if (!held || held.key !== key) { t = null; return; }
      if (go) slide(Math.sign(new DOMMatrix(li.style.transform).m41) * (li.offsetWidth + 20), () => { held = null; missed = false; dismiss(); });
      else back();
    };
    li.addEventListener('touchend', end);
    li.addEventListener('touchcancel', end);
  }

  return {
    row, start, undo, hides, track,
    // whether the list must wait to be drawn; one that runs again (running: its keys) goes back at once
    holds(running) {
      if (!held) return false;
      missed = true;
      if (running.includes(held.key)) held.back();
      return true;
    },
    ondraw(f) { redraw = f; held = null; missed = false; },
  };
})();
