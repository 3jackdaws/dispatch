// The camera page, for guests and the owner alike: finds QR codes in the live picture and keeps a panel on each of ours. What a panel
// shows and which buttons it has is the server's word for whoever is asking (api/state); this page only draws it. The owner's extras
// (owner.js) come on top through window.AR. Camera frames stay in the page and its worker: no picture ever leaves the phone.
(() => {
  const said = JSON.parse(document.body.dataset.said); // {role, bases, tag, site, api}
  const files = document.currentScript.dataset;
  const $ = (id) => document.getElementById(id);
  const h = (tag, props = {}, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (k === 'class') e.className = v;
      else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
      else if (k.includes('-') || k === 'role') e.setAttribute(k, v);
      else e[k] = v;
    }
    e.append(...kids.flat().filter((k) => k != null && k !== false)); // text goes in as text, never as HTML
    return e;
  };
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const ID = /^[abcdefghjkmnpqrstuvwxyz23456789]{12}$/;

  // ---- the server

  class Refusal extends Error { constructor(status, text) { super(text); this.status = status; } }
  async function ask(path, body, type = 'application/json') {
    const post = body !== undefined;
    const res = await fetch(said.api + path, {
      method: post ? 'POST' : 'GET', cache: 'no-store', credentials: 'same-origin', signal: AbortSignal.timeout ? AbortSignal.timeout(20e3) : undefined,
      ...(post ? { headers: { 'Content-Type': type, 'X-Notes-Viewer': '1' }, body: type === 'application/json' ? JSON.stringify(body) : body } : {}),
    });
    const out = await res.json().catch(() => ({}));
    if (!res.ok) throw new Refusal(res.status, res.status === 401 ? 'This phone isn’t signed in. Open the companion site’s link with its token once in this browser.' : out.error || `Error ${res.status}`);
    return out;
  }

  let toasting = 0;
  function toast(text, ms = 5000) {
    const t = $('toast');
    (document.querySelector('dialog[open]') || document.body).append(t); // an open dialog is over everything else
    t.textContent = text;
    t.hidden = false;
    clearTimeout(toasting);
    toasting = setTimeout(() => { t.hidden = true; }, ms);
  }

  // ---- a code's text: ours only when it is exactly one of our addresses and an id

  function idOf(text) {
    for (const base of said.bases) {
      if (text.toLowerCase().startsWith(`${base}/t/`) && ID.test(text.slice(base.length + 3))) return text.slice(base.length + 3);
    }
    return null;
  }

  // ---- panels

  const panels = new Map(); // key -> Panel. key: a code's id, or x:<text> for a code that isn't ours
  const hooks = { head: [], body: [], unset: null, note: null, lock: null, camera: null }; // the owner's (owner.js)
  const WORDS = { on: 'On', off: 'Off', unavailable: 'Not reachable', unknown: 'Unknown', locked: 'Locked', unlocked: 'Unlocked', locking: 'Locking…', unlocking: 'Unlocking…', jammed: 'Jammed', open: 'Open', opening: 'Opening…', docked: 'Docked', cleaning: 'Cleaning', returning: 'Going back', idle: 'Idle', paused: 'Paused', playing: 'Playing', buffering: 'Loading', standby: 'Off', error: 'Has a problem' };
  const word = (it) => (it.state == null ? '…' : WORDS[it.state] || `${it.state}${it.unit ? ` ${it.unit}` : ''}`);

  const isOff = (it) => it.state === 'off' || it.state === 'standby';
  const isOn = (it) => it.state === 'on' || (it.kind === 'media_player' && ['playing', 'paused', 'idle', 'buffering'].includes(it.state));

  function brief(v) { // a panel in a few words
    if (!v) return v === null ? '' : '…';
    if (v.unset) return v.off ? 'Tap to change' : 'Tap to set up';
    if (v.state === 'error') return 'Not reachable';
    if (v.items.length === 1 && v.items[0].kind === 'media_player') return [word(v.items[0]), !isOff(v.items[0]) && (v.items[0].playing || v.items[0].source)].filter(Boolean).join(' · ');
    if (v.items.length === 1) return word(v.items[0]) + (v.items[0].state === 'on' && v.items[0].brightness ? ` · ${v.items[0].brightness}%` : '');
    if (v.items.length) return `${v.items.filter(isOn).length} of ${v.items.length} on`;
    if (v.rows.length) return v.type === 'server' || v.type === 'mac' ? `CPU ${v.rows[0].value}` : [v.rows[0].value, v.rows.find((r) => r.bar != null)?.value].filter(Boolean).join(' · ');
    return v.note ? 'Tap to read' : '';
  }

  const near = (k, v, is) => (k === 'hs' ? !!is && Math.abs(((v[0] - is[0] + 540) % 360) - 180) <= 6 && Math.abs(v[1] - is[1]) <= 6 : typeof v === 'number' ? Math.abs(is - v) <= (k === 'kelvin' ? 80 : k === 'volume' ? 0 : 2) : is === v);

  // a light's colors on the page: of a white tone in kelvin, roughly, and of a hue and a saturation
  const WHITES = [[2000, 255, 137, 14], [2700, 255, 169, 87], [3500, 255, 196, 137], [4500, 255, 219, 186], [5500, 255, 236, 224], [6500, 255, 249, 253], [7500, 230, 235, 255]];
  function ofTone(k) {
    const i = clamp(WHITES.findIndex((w) => w[0] >= k), 1, WHITES.length - 1), [a, b] = [WHITES[i - 1], WHITES[i]], t = clamp((k - a[0]) / (b[0] - a[0]), 0, 1);
    return `rgb(${[1, 2, 3].map((c) => Math.round(a[c] + (b[c] - a[c]) * t)).join(', ')})`;
  }
  const ofColor = ([hue, much]) => `hsl(${hue}, 100%, ${100 - much / 2}%)`;
  const tintOf = (it) => (it.state !== 'on' ? null : it.mode === 'color' && it.hs ? ofColor(it.hs) : it.mode === 'tone' && it.kelvin ? ofTone(it.kelvin) : it.mode ? '#fff4e5' : null);
  const SWATCHES = [['Red', 0, 100], ['Orange', 28, 100], ['Yellow', 50, 90], ['Green', 120, 90], ['Turquoise', 175, 80], ['Blue', 230, 95], ['Purple', 275, 85], ['Pink', 325, 60]];
  const paintOn = (e, name, color) => { e.style.setProperty(name, color); return e; };
  const PACE = 700; // ms at least between what a dragged slider sends

  // How a panel looks by its code: as tiles that are their own slider, or as the cards from before. ar.html has the default (data-popups), and the owner
  // can choose the other one for a phone under Set up
  const LOOK = 'ar-popups';
  const TILES = (() => { try { return localStorage.getItem(LOOK) || files.popups; } catch (_) { return files.popups; } })() !== 'cards';
  document.body.classList.toggle('tiled', TILES);

  class Panel {
    constructor(key) {
      this.key = key;
      this.view = null; // the server's last word
      this.fails = 0;
      this.pinned = false; // held still at the bottom
      this.waiting = false; // there only until the camera sees its code (the one that was scanned)
      this.track = null;
      this.held = 0; // a finger is on it: it doesn't move, and isn't redrawn
      this.el = h('article', { class: 'panel', 'data-key': key });
      this.el.addEventListener('pointerdown', () => { this.held = Infinity; });
      this.el.addEventListener('click', (ev) => { if (!this.pinned && !ev.target.closest('button, input, a, label, [role=slider]')) pin(this); });
      this.small = false; // a chip: its name and one line, when there isn't room for all of it (arrange)
      this.sizes = { full: TILES ? [180, 184] : [270, 130], small: [150, 50] };
      new ResizeObserver(() => { if (this.el.offsetWidth && !this.pinned) this.sizes[this.small ? 'small' : 'full'] = [this.el.offsetWidth, this.el.offsetHeight]; }).observe(this.el);
    }

    set(view) {
      const want = this.wanted, it = want && view?.items?.find((i) => i.key === want.key);
      if (it) { // some lamps say for seconds that nothing has changed: until then it shows what was asked for
        if (performance.now() > want.until || Object.entries(want.soon).every(([k, v]) => near(k, v, it[k]))) this.wanted = null;
        else if (it.state !== 'unavailable') Object.assign(it, want.soon);
      }
      const was = this.sig;
      this.view = view;
      this.sig = JSON.stringify([view && { ...view, age: view.state === 'ok' ? 0 : view.age }, this.pinned, this.waiting, this.lost]);
      if (this.sig !== was && !(this.held > performance.now())) this.draw();
      else if (this.sig !== was) this.late = true;
    }

    redraw() { this.sig = null; this.set(this.view); }

    draw() {
      this.late = false;
      const v = this.view, foreign = this.key.startsWith('x:');
      const scroll = this.el.querySelector('.note')?.scrollTop;
      const title = foreign ? 'Not one of our codes' : !v ? (v === null ? 'Not available' : 'Reading…') : v.unset ? (v.off ? 'Switched off' : 'New code') : v.title;
      const slight = foreign || v === null; // nothing to do on it, so it takes less room
      const body = [];
      if (foreign) body.push(h('p', { class: 'text' }, this.key.slice(2, 302)));
      else if (v === null) body.push(h('p', { class: 'quiet' }, said.role === 'guest' ? 'There is nothing here for guests.' : 'This panel isn’t there any more.'));
      else if (v && v.unset) body.push(...(hooks.unset ? hooks.unset(this, v) : []));
      else if (v) {
        for (const it of v.items) body.push(this.item(it));
        for (const r of v.rows) body.push(row(r));
        if (v.list) body.push(h('details', { open: this.open, ontoggle: (ev) => { this.open = ev.target.open; } }, h('summary', {}, 'All containers'), ...v.list.map(row)));
        if (v.note && hooks.note) body.push(hooks.note(v.note));
        for (const f of hooks.body) body.push(f(this, v));
        if (v.said) body.push(h('p', { class: `said ${v.state}` }, v.said));
      }
      if (this.lost) body.push(h('p', { class: 'said error' }, this.lost));
      const head = h('header', {}, h('h2', {}, title), ...(v && !v.unset ? hooks.head.map((f) => f(this, v)) : []));
      if (this.pinned) head.append(h('button', { type: 'button', class: 'icon', 'aria-label': 'Close', onclick: () => unpin(this) }, '✕'));
      else if (!slight) head.append(h('button', { type: 'button', class: 'icon', 'aria-label': 'Hold it still', onclick: () => pin(this) }, icon('pin')));
      this.brief = foreign ? this.key.slice(2, 80) : brief(v);
      if (TILES && !this.pinned && !slight) { body.length = 0; body.push(this.tiles(v, title)); }
      this.el.className = `panel${this.small && !this.pinned ? ' small' : ''}${v && v.state === 'stale' ? ' old' : ''}${slight ? ' slight' : ''}`;
      if (!this.pinned) head.append(h('p', { class: 'brief' }, this.brief));
      this.el.replaceChildren(head, ...body.filter(Boolean));
      if (scroll) this.el.querySelector('.note').scrollTop = scroll;
      this.measure();
    }

    measure() { // both of its sizes, or a chip would be made large on a guess, and then a chip again when it didn't fit
      if (!this.el.isConnected || this.pinned) return;
      for (const small of [!this.small, this.small]) {
        this.el.classList.toggle('small', small);
        if (this.el.offsetWidth) this.sizes[small ? 'small' : 'full'] = [this.el.offsetWidth, this.el.offsetHeight];
      }
    }

    shrink(small) {
      if (this.small === small) return;
      this.small = small;
      this.el.classList.toggle('small', small && !this.pinned);
    }

    // the tiles by the code: one for each of up to two things, filled as far as it is on, with round buttons for the rest. What has more to it opens at
    // the bottom with a tap
    tiles(v, title) {
      const set = h('div', { class: 'set' }), cell = (tile, side = []) => h('div', { class: 'cell' }, tile, side.length ? h('div', { class: 'side' }, side) : null);
      const gear = v && !v.unset && hooks.head.length ? [this.round('more', `More about ${title}`, () => pin(this))] : []; // the owner's way to set it up
      const opens = (big, name, part) => this.face(h('button', { type: 'button', class: 'tile read', 'aria-label': `${title}: ${big}`, onclick: () => pin(this) }), big, name, part);
      const items = v && !v.unset ? v.items : [];
      if (items.length && items.length <= 2) {
        set.classList.toggle('two', items.length === 2);
        items.forEach((it, i) => {
          const name = it.name || title, can = (c) => it.controls.includes(c);
          if (it.kind === 'media_player') { // a tap opens the rest. Turning it off is there, and not a slip away
            const off = isOff(it), text = [name, !off && (it.playing || it.source)].filter(Boolean).join('\n'), pause = !['paused', 'idle'].includes(it.state);
            const button = off ? can('power') && !it.remote && this.round('power', `Turn ${name} on`, () => this.act(it, 'on', undefined, { state: 'on' }))
              : can('play') && this.round(pause ? 'pause' : 'play', `${pause ? 'Pause' : 'Play'} ${name}`, () => this.act(it, pause ? 'pause' : 'play', undefined, { state: pause ? 'paused' : 'playing' }));
            set.append(cell(!off && can('volume') ? this.volume(it, word(it), text, false, () => pin(this)) : opens(word(it), text), [button].filter(Boolean)));
            return;
          }
          const color = can('power') ? this.tint(it) : [], side = color.filter((e) => e.matches('button'));
          if (can('dock')) side.push(this.round('home', `Send ${name} to dock`, () => this.act(it, 'dock'), it.state === 'docked'));
          if (can('start')) side.push(this.round('play', `Start ${name}`, () => this.act(it, 'start'), it.state === 'cleaning'));
          if (!side.length && i === 0 && can('power')) side.push(...gear);
          set.append(cell(can('power') ? this.grip(it, name, false) : opens(word(it), name, it.kind === 'light' && it.state === 'on' ? (it.brightness ?? 100) / 100 : null), side));
        });
      } else if (items.length) set.append(cell(opens(brief(v), title)));
      else {
        const bar = v?.rows?.find((r) => r.bar != null), first = bar || v?.rows?.[0];
        if (!v || v.unset) set.append(cell(opens(title, v ? brief(v) : '')));
        else if (v.note) set.append(cell(opens(title, brief(v))));
        else set.append(cell(opens(first ? first.value : brief(v), v.type === 'printer' || !first ? title : `${title} ${first.label}`, bar?.bar)));
      }
      const bad = this.lost || v?.said;
      return h('div', { class: 'tileset' }, set, bad && h('p', { class: 'said' }, bad));
    }

    round(name, label, go, off = false) { return h('button', { type: 'button', class: `round ${name}`, 'aria-label': label, disabled: off, onclick: go }, icon(name)); }

    // its words twice: light ones on the dark tile, and dark ones on the filled part, which is cut off where it ends
    face(tile, big, name, part = null) {
      const fill = h('i', { class: 'fill', 'aria-hidden': 'true' });
      const show = (b, p) => {
        tile.firstChild.firstChild.textContent = fill.dataset.big = b;
        tile.classList.toggle('wordy', b.length > 5);
        paintOn(fill, '--at', `${clamp(p || 0, 0, 1) * 100}%`);
      };
      fill.dataset.name = name;
      tile.append(h('span', { class: 'say' }, h('b', {}), h('span', {}, name)), fill);
      tile.show = show;
      show(big, part);
      return tile;
    }

    // a light or a switch: a tap turns it on and off, and a drag along the tile sets how bright it is
    grip(it, name, wide) {
      const dims = it.controls.includes('brightness'), on = it.state === 'on', level = on ? it.brightness ?? 100 : 0;
      const flip = () => { const now = it.state === 'on'; this.act(it, now ? 'off' : 'on', undefined, { state: now ? 'off' : 'on' }); };
      const text = (l) => (dims && l ? `${l}%` : word(it));
      const label = it.name || this.view.title;
      const tile = this.face(h(dims ? 'div' : 'button', { class: `tile${dims ? ' dims' : ''}`, role: dims ? 'slider' : 'switch', 'aria-label': label,
        ...(dims ? { tabIndex: 0, 'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': level, 'aria-valuetext': text(level), 'aria-orientation': wide ? 'horizontal' : 'vertical' } : { type: 'button', 'aria-checked': String(on) }) }),
      text(level), name, level / 100);
      if (!dims) { tile.addEventListener('click', flip); return tile; }
      return this.slides(tile, { label, wide, level, now: () => (it.state === 'on' ? it.brightness ?? 100 : 0), tap: flip, send: (at, last) => this.drag(it, 'brightness', at, { brightness: at, state: 'on' }, last) });
    }

    // a tile as a slider: a drag along it, or the arrow keys, sets its level, and a tap, or Enter, does what tap does. gain: how far it goes for a drag
    slides(tile, { label, wide, level, now, tap, send, min = 1, gain = 1, step = 5 }) {
      const to = (l, last) => {
        const at = clamp(Math.round(l), min, 100);
        tile.show(`${at}%`, at / 100);
        tile.setAttribute('aria-valuenow', at);
        tile.setAttribute('aria-valuetext', `${at}%`);
        send(at, last);
        return at;
      };
      let from = null, moved = false;
      const along = (ev) => (wide ? ev.clientX : -ev.clientY), long = () => { const r = tile.getBoundingClientRect(); return wide ? r.width : r.height; };
      tile.addEventListener('pointerdown', (ev) => { if (!ev.isPrimary || ev.button > 0) return; from = { at: along(ev), level, now: level }; moved = false; tile.setPointerCapture(ev.pointerId); });
      tile.addEventListener('pointermove', (ev) => {
        if (!from || !ev.isPrimary) return;
        const by = along(ev) - from.at;
        if (Math.abs(by) > 8) moved = true; // less is a tap by a finger that isn't quite still
        if (moved) from.now = to(from.level + (by / long()) * 100 * gain, false);
      });
      for (const end of ['pointerup', 'pointercancel']) tile.addEventListener(end, () => { if (from && moved) to(from.now, true); from = null; });
      tile.addEventListener('click', () => { if (!moved) tap(); moved = false; });
      tile.addEventListener('keydown', (ev) => {
        const by = { ArrowUp: step, ArrowRight: step, ArrowDown: -step, ArrowLeft: -step }[ev.key];
        if (ev.key === 'Enter' || ev.key === ' ') tap(); else if (by) to(now() + by, true); else return;
        ev.preventDefault();
        setTimeout(() => this.el.querySelector(`[role=slider][aria-label="${CSS.escape(label)}"]`)?.focus(), 50); // it was drawn anew
      });
      return tile;
    }

    // a TV or a speaker: its tile is filled as far as its volume, and a drag along it sets that, slowly, so that a slip isn't loud
    volume(it, big, name, wide, tap) {
      const label = `Volume of ${it.name || this.view.title}`, level = it.volume ?? 0;
      const tile = this.face(h('div', { class: 'tile dims sound', role: 'slider', 'aria-label': label, tabIndex: 0, 'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': level,
        'aria-valuetext': it.muted ? 'Muted' : `${level}%`, 'aria-orientation': wide ? 'horizontal' : 'vertical' }), big, name, level / 100);
      return this.slides(tile, { label, wide, level, min: 0, gain: 0.3, step: 1, tap, now: () => it.volume ?? 0, send: (at, last) => this.drag(it, 'volume', at, { volume: at }, last) });
    }

    player(it) { // all of it, at the bottom
      const can = (c) => it.controls.includes(c), off = isOff(it), out = [row({ label: it.name || 'State', value: word(it) })];
      const button = (text, action, state, props = {}) => h('button', { type: 'button', onclick: () => this.act(it, action, undefined, { state }), ...props }, text);
      if (!off && it.playing) out.push(row({ label: 'Title', value: it.playing }));
      if (!off && it.source) out.push(row({ label: 'Source', value: it.source }));
      if (!off && can('volume')) out.push(h('div', { class: 'item wide' }, this.volume(it, it.muted ? 'Muted' : `${it.volume ?? 0}%`, 'Volume', true, () => {})));
      else if (!off && it.volume != null) out.push(row({ label: 'Volume', value: it.muted ? 'Muted' : `${it.volume}%` }));
      const row1 = off ? [can('power') && !it.remote && button('Turn on', 'on', 'on', { class: 'primary' })]
        : [can('play') && button('Play', 'play', 'playing', { disabled: it.state === 'playing' }), can('play') && button('Pause', 'pause', 'paused', { disabled: it.state === 'paused' }), can('power') && button('Turn off', 'off', 'off')];
      if (row1.some(Boolean)) out.push(h('div', { class: 'row' }, row1));
      if (it.remote && (off || can('power'))) out.push(h('p', { class: 'quiet' }, off ? 'Its own remote turns it on.' : 'Only its own remote can turn it on again.'));
      return h('div', { class: 'thing' }, ...out);
    }

    item(it) {
      if (it.kind === 'media_player') return this.player(it);
      const can = (c) => it.controls.includes(c);
      const line = h('div', { class: 'item' });
      const on = it.state === 'on', tiled = TILES && can('power');
      if (tiled) {
        line.classList.add('wide');
        line.append(this.grip(it, it.name || (can('brightness') ? 'Brightness' : 'Power'), true), ...this.tint(it));
      } else if (can('power')) {
        line.append(h('span', { class: 'name' }, it.name || 'Power'), ...this.tint(it), h('button', { type: 'button', class: 'switch', role: 'switch', 'aria-checked': String(on), 'aria-label': it.name || this.view.title,
          onclick: () => this.act(it, on ? 'off' : 'on', undefined, { state: on ? 'off' : 'on' }) }, h('i')));
      } else {
        line.append(h('span', { class: 'name' }, it.name || 'State'), ...this.tint(it), h('span', { class: `word ${['unlocked', 'jammed', 'open', 'opening', 'error'].includes(it.state) ? 'bad' : ''}` }, word(it)));
      }
      const out = [line];
      if (it.kind === 'lock' && can('unlock') && this.pinned && hooks.lock) out.push(...hooks.lock(this, it)); // only once it is opened at the bottom
      if (it.battery != null) out.push(row({ label: 'Battery', value: `${it.battery}%`, bar: it.battery / 100 }));
      if (can('brightness') && on && !tiled) {
        const value = h('output', {}, `${it.brightness ?? 0}%`);
        out.push(h('label', { class: 'slide' }, h('input', { type: 'range', min: 1, max: 100, value: it.brightness ?? 50, 'aria-label': `Brightness${it.name ? ` of ${it.name}` : ''}`,
          oninput: (ev) => { value.textContent = `${ev.target.value}%`; this.drag(it, 'brightness', Number(ev.target.value), { brightness: Number(ev.target.value) }); },
          onchange: (ev) => this.drag(it, 'brightness', Number(ev.target.value), { brightness: Number(ev.target.value) }, true) }), value));
      }
      if (this.pinned && this.tinting === it.key && on && (can('tone') || can('color'))) out.push(this.tints(it, can));
      if (can('start') || can('dock')) {
        out.push(h('div', { class: 'row' }, can('start') && h('button', { type: 'button', class: 'primary', disabled: it.state === 'cleaning', onclick: () => this.act(it, 'start') }, 'Start'),
          can('dock') && h('button', { type: 'button', disabled: it.state === 'docked', onclick: () => this.act(it, 'dock') }, 'Send to dock')));
      }
      return h('div', { class: 'thing' }, ...out);
    }

    tint(it) { // the light's color now; where it can be changed, a button that opens the controls for it, at the bottom, where there is room
      const now = tintOf(it), can = it.state === 'on' && (it.controls.includes('tone') || it.controls.includes('color'));
      if (!now && !can) return [];
      const dot = paintOn(h('i', { class: 'dot' }), 'background', now || '#fff4e5'), open = this.pinned && this.tinting === it.key;
      if (!can) return [dot];
      return [h('button', { type: 'button', class: 'tint', 'aria-label': `Color${it.name ? ` of ${it.name}` : ''}`, 'aria-expanded': String(open), onclick: () => {
        this.held = 0;
        this.tinting = open ? null : it.key;
        if (this.pinned) this.redraw(); else pin(this);
      } }, dot)];
    }

    tints(it, can) {
      const box = h('div', { class: 'tints' }), of = it.name ? ` of ${it.name}` : '';
      const range = (label, min, max, value, track, text, move) => {
        const out = h('output', {}, text(value)), go = (ev, last) => { const v = Number(ev.target.value); out.textContent = text(v); move(v, last); };
        const input = paintOn(h('input', { type: 'range', class: 'tinted', min, max, value, 'aria-label': label + of, oninput: (ev) => go(ev, false), onchange: (ev) => go(ev, true) }), '--track', track);
        box.append(h('label', { class: 'slide' }, input, out));
        return input;
      };
      if (can('tone') && it.kelvins) {
        const [a, b] = it.kelvins, steps = [0, 1, 2, 3, 4, 5].map((i) => ofTone(a + ((b - a) * i) / 5));
        range('White tone', a, b, it.mode === 'tone' && it.kelvin ? it.kelvin : clamp(3000, a, b), `linear-gradient(90deg, ${steps.join(', ')})`, (k) => `${Math.round(k / 50) * 50} K`,
          (k, last) => this.drag(it, 'tone', k, { mode: 'tone', kelvin: k }, last));
      }
      const swatches = [];
      if (can('tone') && it.white) swatches.push(paintOn(h('button', { type: 'button', 'aria-label': `White${of}`, 'aria-pressed': String(it.mode === 'white'), onclick: () => this.act(it, 'tone', 'white', { mode: 'white' }) }), 'background', '#fff4e5'));
      if (can('color')) {
        for (const [name, hue, much] of SWATCHES) {
          swatches.push(paintOn(h('button', { type: 'button', 'aria-label': `${name}${of}`, 'aria-pressed': String(it.mode === 'color' && near('hs', [hue, much], it.hs)),
            onclick: () => this.act(it, 'color', [hue, much], { mode: 'color', hs: [hue, much] }) }), 'background', ofColor([hue, much])));
        }
      }
      if (swatches.length) box.append(h('div', { class: 'swatches' }, swatches));
      if (can('color')) {
        let [hue, much] = it.hs || [30, 80];
        const send = (last) => { paintOn(full, '--track', fade()); this.drag(it, 'color', [hue, much], { mode: 'color', hs: [hue, much] }, last); };
        const fade = () => `linear-gradient(90deg, #fff, hsl(${hue}, 100%, 50%))`;
        range('Hue', 0, 360, hue, 'linear-gradient(90deg, #f00, #ff0, #0f0, #0ff, #00f, #f0f, #f00)', (v) => `${v}°`, (v, last) => { hue = v; send(last); });
        const full = range('Saturation', 0, 100, much, fade(), (v) => `${v}%`, (v, last) => { much = v; send(last); });
      }
      return box;
    }

    async drag(it, action, value, soon, last) { // a slider: what it is at now, at most every PACE ms and one at a time, and in the end where it was left
      this.next = { action, value, soon, it, last };
      if (last) this.hurry?.();
      if (this.sending) return;
      this.sending = true;
      while (this.next) {
        const n = this.next;
        this.next = null;
        if (n.last || JSON.stringify([n.action, n.value]) !== this.sent) await this.act(n.it, n.action, n.value, n.soon, !n.last);
        this.sent = n.last ? null : JSON.stringify([n.action, n.value]);
        if (!n.last && !this.next?.last) await new Promise((done) => { this.hurry = done; setTimeout(done, PACE); });
      }
      this.sending = false;
    }

    want(it, soon) { // what was asked for, shown until the house says the same
      const { mode, hs, kelvin, ...before } = this.wanted?.key === it.key ? this.wanted.soon : {};
      Object.assign(it, soon);
      this.wanted = { key: it.key, soon: { ...before, ...(soon.mode ? {} : { ...(mode && { mode }), ...(hs && { hs }), ...(kelvin && { kelvin }) }), ...soon }, until: performance.now() + 6000 };
    }

    async act(it, action, value, soon, dragging) {
      if (dragging) { // under the finger nothing is drawn anew
        this.quiet = performance.now() + 1500;
        this.want(it, soon);
        try { await ask('/act', { tag: this.key, item: it.key, action, value }); } catch (err) { toast(err.status ? err.message : 'The house can’t be reached. Try again.'); }
        return;
      }
      this.held = 0;
      this.quiet = performance.now() + 1500; // the state from before the change isn't drawn over it
      if (soon) { this.want(it, soon); this.redraw(); }
      try {
        await ask('/act', { tag: this.key, item: it.key, action, ...(value === undefined ? {} : { value }) });
      } catch (err) {
        toast(err.status ? err.message : 'The house can’t be reached. Try again.');
        this.quiet = 0;
        this.wanted = null;
      }
      setTimeout(look, 500);
      setTimeout(look, 1600);
    }
  }
  // a finger lifted anywhere: a moment to look at what was pressed, and then the panel moves again
  for (const type of ['pointerup', 'pointercancel']) {
    addEventListener(type, () => {
      for (const p of panels.values()) if (p.held === Infinity) { p.held = performance.now() + 500; setTimeout(() => p.late && p.redraw(), 550); }
    }, true);
  }

  const ICONS = { past: 'M4 5v5h5M4.6 10a8 8 0 1 1-.5 4.5M12 8v4.5l3 1.8', play: 'M8 5.5v13l10.5-6.5z', pause: 'M9 6v12M15 6v12', power: 'M12 4v8M7.5 7a7 7 0 1 0 9 0', home: 'M4 11.5 12 5l8 6.5M6.5 10v9h11v-9M10 19v-5h4v5', more: 'M6 12h.01M12 12h.01M18 12h.01', swap: 'M4 8h3l2-3h6l2 3h3v11H4zM9 14.5a3 3 0 0 1 5-2.2l1 .9M15 12.5a3 3 0 0 1-5 2.2l-1-.9', rotate: 'M4 5v5h5M4.6 10a8 8 0 1 1-.5 4.5', pin: 'M9 3h6l-1 6 4 4v2H6v-2l4-4zM12 15v6', gear: 'M4 7h9M19 7h1M4 17h1M11 17h9M16 4a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM8 14a3 3 0 1 0 0 6 3 3 0 0 0 0-6z' };
  function icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg'), path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    path.setAttribute('d', ICONS[name]);
    svg.append(path);
    return svg;
  }
  function row(r) {
    const line = h('div', { class: `line ${r.tone || ''}` }, h('span', { class: 'name' }, r.label || r.name), h('span', { class: 'word' }, r.value));
    if (r.bar == null) return line;
    const bar = h('i');
    bar.style.width = `${clamp(r.bar, 0, 1) * 100}%`;
    return h('div', {}, line, h('div', { class: `bar ${r.tone || ''}` }, bar));
  }

  function panel(key) {
    let p = panels.get(key);
    if (!p) {
      p = new Panel(key);
      panels.set(key, p);
      p.view = undefined;
      p.draw();
      if (!key.startsWith('x:')) soon();
    }
    return p;
  }
  function remove(p) {
    p.el.remove();
    panels.delete(p.key);
    tracks.delete(p.key);
    fit();
  }
  function pin(p) {
    for (const q of panels.values()) if (q !== p && q.pinned) unpin(q);
    p.pinned = true;
    p.opened = performance.now();
    p.waiting = false;
    p.el.style.cssText = '';
    $('dock').replaceChildren(p.el);
    p.redraw();
    fit();
  }
  function unpin(p) {
    p.pinned = p.waiting = p.recalled = false;
    p.el.remove();
    if (p.track) p.redraw(); else remove(p);
    fit();
  }
  const fit = () => document.body.classList.toggle('docked', !!$('dock').firstChild);

  // ---- what the panels show: asked for every two seconds, for those on screen only, and not while the page is hidden

  let timer = 0, asking = false, again = false;
  function soon() { clearTimeout(timer); timer = setTimeout(look, 30); }
  async function look() {
    clearTimeout(timer);
    if (asking) { again = true; return; }
    const now = performance.now();
    const shown = [...panels.values()].filter((p) => !p.key.startsWith('x:') && (p.pinned || p.track)
      && !(p.view === null && now - p.asked < 30e3)) // one with nothing for this visitor is asked about seldom
      .sort((a, b) => b.pinned - a.pinned); // the open one always, since only so many go in one request
    if (!shown.length || document.hidden) return;
    asking = true;
    try {
      const { tags } = await ask(`/state?t=${shown.slice(0, 12).map((p) => encodeURIComponent(p.key)).join(',')}`);
      for (const p of shown) {
        if (!(p.key in tags)) continue;
        p.asked = now;
        p.lost = '';
        if (!(p.quiet > performance.now())) p.set(tags[p.key]);
        remember(p, tags[p.key]);
      }
    } catch (err) {
      for (const p of shown) { p.lost = err.status ? err.message : 'No connection: this is from before.'; p.set(p.view); }
    }
    asking = false;
    timer = setTimeout(look, again ? 50 : 2000);
    again = false;
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { soon(); stayAwake(); } });

  // ---- for guests: the codes of ours this phone has seen, kept on it: a code's id, its panel's title and when it was last seen, and nothing else.
  // What an entry leads to is asked of the server when it is opened, as for a code in view. One that it has nothing for any more is dropped

  const SEEN = 'ar-seen', MOST = 30;
  const memory = said.role === 'guest';
  function recall() { // what is stored, as far as it makes sense
    try {
      const got = JSON.parse(localStorage.getItem(SEEN)), had = new Set();
      return (Array.isArray(got) ? got : []).filter((e) => e && typeof e.id === 'string' && ID.test(e.id) && typeof e.title === 'string' && e.title.trim() && Number.isFinite(e.at) && e.at > 0)
        .map((e) => ({ id: e.id, title: e.title.trim().slice(0, 60), at: Math.min(e.at, Date.now()) })).sort((a, b) => b.at - a.at)
        .filter((e) => !had.has(e.id) && had.add(e.id)).slice(0, MOST);
    } catch (_) { return []; }
  }
  let before = memory ? recall() : [];
  const forgotten = new Map(); // id -> the time in view in which it was taken off: it comes back when it is seen again after that
  function keepSeen(list) {
    before = list.sort((a, b) => b.at - a.at).slice(0, MOST);
    try { if (before.length) localStorage.setItem(SEEN, JSON.stringify(before)); else localStorage.removeItem(SEEN); } catch (_) { /* full, or not allowed: until the page closes */ }
    history();
  }
  function remember(p, view) { // the server's answer for one that is shown
    if (!memory) return;
    const had = before.find((e) => e.id === p.key), scanned = p.key === said.tag && !forgotten.has(p.key);
    if (view === null) {
      if (had) keepSeen(before.filter((e) => e !== had));
      if (p.recalled) { toast(`${had?.title || 'That panel'} isn’t available any more.`); unpin(p); }
      return;
    }
    const title = typeof view?.title === 'string' ? view.title.trim().slice(0, 60) : '', now = Date.now();
    if (!title) return;
    if (p.track ? forgotten.get(p.key) !== p.track : scanned && !had) {
      if (!had || had.title !== title || now - had.at > 60e3) keepSeen([...before.filter((e) => e !== had), { id: p.key, title, at: now }]);
    } else if (had && had.title !== title) keepSeen([...before.filter((e) => e !== had), { ...had, title }]);
  }
  function forget(ids) {
    for (const id of ids) forgotten.set(id, panels.get(id)?.track || null);
    keepSeen(before.filter((e) => !ids.includes(e.id)));
  }
  function reopen(id) {
    const p = panel(id);
    if (p.view === null) p.view = undefined; // asked anew
    if (!p.pinned) pin(p);
    p.recalled = true;
    soon();
  }
  const ago = (at) => { const m = Math.round((Date.now() - at) / 60e3); return m < 2 ? 'Just now' : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : m < 2880 ? 'Yesterday' : `${Math.round(m / 1440)} days ago`; };
  const past = h('div', { class: 'menu past', role: 'group', 'aria-label': 'Seen before', hidden: true });
  const pastly = h('button', { type: 'button', class: 'pill round', 'aria-label': 'Seen before', 'aria-expanded': 'false', hidden: true, onclick: () => unfold(past.hidden) }, icon('past'));
  function fold(open) { past.hidden = !open; pastly.setAttribute('aria-expanded', String(open)); }
  function unfold(on) { fold(on); if (on) history(); }
  function history() {
    pastly.hidden = !before.length;
    if (!before.length) fold(false);
    if (past.hidden) return;
    const top = past.scrollTop;
    past.replaceChildren(...before.map((e) => h('div', { class: 'was' },
      h('button', { type: 'button', class: 'open', onclick: () => { unfold(false); reopen(e.id); } }, h('span', {}, e.title), h('small', {}, ago(e.at))),
      h('button', { type: 'button', class: 'off', 'aria-label': `Remove ${e.title}`, onclick: () => forget([e.id]) }, '✕'))),
    h('button', { type: 'button', class: 'clear', onclick: () => forget(before.map((e) => e.id)) }, 'Clear the list'));
    past.scrollTop = top;
  }
  if (memory) {
    $('top').after(past);
    addEventListener('pointerdown', (ev) => { if (!past.hidden && !past.contains(ev.target) && !pastly.contains(ev.target)) unfold(false); }, true);
    addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && !past.hidden) { unfold(false); pastly.focus(); } });
    addEventListener('storage', (ev) => { if (ev.key === SEEN || ev.key === null) { before = recall(); history(); } }); // another tab
  }

  // ---- the camera

  let video = $('video'), stream = null, wake = null, starts = 0;
  const live = () => stream?.getVideoTracks()[0]?.readyState === 'live';
  const WHY = {
    NotAllowedError: ['The camera isn’t allowed', 'iPhone: tap the page menu in the address bar, Website Settings, Camera, Allow. Android: tap the icon left of the address, Permissions, Camera. Then try again.'],
    NotFoundError: ['No camera found', 'This device has no camera that the browser can use.'],
    NotReadableError: ['The camera is busy', 'Another app is using it, or the phone has paused it. Try again.'],
    other: ['The camera didn’t start', 'Try again, or reload the page.'],
  };
  function cover(name) {
    document.body.classList.remove('live');
    $('cover').hidden = false;
    if (name) [$('cover-title').textContent, $('cover-text').textContent] = WHY[name] || WHY.other;
    if (name && $('dock').firstChild) $('cover-text').textContent += ' The panel below works without it.';
    $('start').textContent = name ? 'Try again' : 'Start the camera';
  }
  const REAR = { facingMode: { ideal: 'environment' } };
  const film = (which) => navigator.mediaDevices.getUserMedia({ audio: false, video: { ...which, width: { ideal: 1920 }, height: { ideal: 1080 }, frameRate: { ideal: 30 } } });
  async function start(why) { // the first time from a tap, as iOS wants
    if (!navigator.mediaDevices?.getUserMedia) return cover('other');
    stream?.getTracks().forEach((t) => t.stop());
    const mine = starts += 1;
    try {
      let missing = false;
      const got = !choice ? await film(REAR) : await film({ deviceId: { exact: choice.id } }).catch((err) => {
        if (err.name === 'NotAllowedError' || mine !== starts) throw err;
        missing = true;
        return film(REAR);
      });
      if (mine !== starts) { got.getTracks().forEach((t) => t.stop()); return; } // the phone was turned again meanwhile, and a later start is on its way
      stream = got;
      lens();
      got.getVideoTracks()[0].addEventListener('ended', () => { if (stream === got) { stream = null; cover('NotReadableError'); } });
      if (video.srcObject) { // a second stream in the same element is painted too small on iOS 27 (webkit.org/b/330932)
        const fresh = video.cloneNode();
        video.srcObject = null;
        video.replaceWith(fresh);
        video = fresh;
      }
      video.srcObject = got;
      await video.play().catch(() => {});
      await arm();
      if (mine !== starts) return;
      $('cover').hidden = true;
      document.body.classList.add('live');
      stayAwake();
      begin();
      cameras(missing);
      watch(typeof why === 'string' ? why : 'start');
    } catch (err) {
      if (mine !== starts) return;
      stream = null;
      cover(WHY[err.name] ? err.name : 'other');
    }
  }
  $('start').addEventListener('click', () => start());
  async function stayAwake() {
    if (!navigator.wakeLock || !live() || document.hidden || (wake && !wake.released)) return;
    try { wake = await navigator.wakeLock.request('screen'); } catch (_) { /* low battery: the screen may turn off */ }
  }

  // ---- the picture on the screen: drawn here from the camera's frames, turned, with its middle over the whole screen. The code reader gets this
  // same picture, so what is seen, a code's outline and its panel can't disagree. The <video> plays on underneath, covered: iOS pauses one that
  // can't be seen

  const view = $('view'), ink = view.getContext('2d', { alpha: false });
  const drawn = { n: 0, at: 0, ms: 0, rate: 0 };
  const LONGEST = 1920;
  let armed = 0;
  const fill = () => { const [vw, vh] = frameSize(); return Math.max(innerWidth / vw, innerHeight / vh) * crop; }; // CSS pixels for one of the camera's
  function cut() { // what is drawn and read: the upright picture, past the screen's edges too, so that a code there is still read
    const [vw, vh] = frameSize(), s = fill(), part = [Math.min(1, Math.max((1.3 * innerWidth) / (vw * s), 1 / crop)), Math.min(1, Math.max((1.3 * innerHeight) / (vh * s), 1 / crop))];
    const less = Math.min(1, LONGEST / Math.max(vw * part[0], vh * part[1])), all = [Math.round(vw * less), Math.round(vh * less)];
    const [w, ht] = all.map((v, i) => Math.round(v * part[i])), at = [Math.floor((all[0] - w) / 2), Math.floor((all[1] - ht) / 2)];
    return { turn, w, h: ht, all, at, part: [at[0] / all[0], at[1] / all[1], w / all[0], ht / all[1]] };
  }
  function draw() {
    if (!video.videoWidth || video.readyState < 2) return false;
    const from = performance.now();
    settle();
    const c = cut(), [vw, vh] = frameSize(), s = fill(), p = c.part, wide = vw * s, high = vh * s;
    const css = [p[2] * wide, p[3] * high, innerWidth / 2 + (p[0] - 0.5) * wide, innerHeight / 2 + (p[1] - 0.5) * high].map((v) => `${v}px`);
    css.push(mirrored ? 'scaleX(-1)' : ''); // the front camera: only as it is shown, since a mirrored code can't be read
    if (view.width !== c.w || view.height !== c.h) Object.assign(view, { width: c.w, height: c.h });
    if (view.css !== css.join()) { view.css = css.join(); [view.style.width, view.style.height, view.style.left, view.style.top, view.style.transform] = css; }
    ink.setTransform(...[[1, 0, 0, 1, 0, 0], [0, -1, 1, 0, 0, c.all[1]], [-1, 0, 0, -1, ...c.all], [0, 1, -1, 0, c.all[0], 0]][turn].map((v, i) => (i > 3 ? v - c.at[i - 4] : v)));
    try { ink.drawImage(video, 0, 0, ...(turn % 2 ? [c.all[1], c.all[0]] : c.all)); } catch (_) { return false; }
    view.cut = c;
    const now = performance.now(), gap = now - drawn.at;
    if (drawn.at && gap < 1000) drawn.rate = drawn.rate ? drawn.rate * 0.95 + (1000 / gap) * 0.05 : 1000 / gap;
    drawn.ms = drawn.ms * 0.95 + (now - from) * 0.05;
    drawn.at = now;
    drawn.n += 1;
    return true;
  }
  function arm() { // every frame of the camera from here on; done at the first one, or after a second without
    const mine = armed += 1, v = video;
    let shown = null, time = -1;
    const wait = () => { if (v.requestVideoFrameCallback) v.requestVideoFrameCallback(go); else requestAnimationFrame(go); };
    const go = () => {
      if (mine !== armed) return;
      if (v.requestVideoFrameCallback || v.currentTime !== time) {
        time = v.currentTime;
        if (draw()) { shown?.(); frame(); }
      }
      wait();
    };
    wait();
    return new Promise((done) => { shown = done; setTimeout(done, 1000); });
  }
  setInterval(() => { // the phone paused it, or its frames stopped coming
    if (!live() || document.hidden || !drawn.at || performance.now() - drawn.at < 1500) return;
    video.play().catch(() => {});
    arm();
  }, 1000);

  // ---- which camera, and how far it is zoomed: with the camera's own zoom where it has one, and past that, or without one, by drawing (and so
  // reading) only the middle of its frames. The camera is remembered on this device, the zoom until the page closes

  const KINDS = [ // iOS's names, and Android's: in this order in the list
    [/triple/i, 'All lenses'], [/dual wide/i, 'Wide + ultra wide'], [/dual/i, 'Wide + telephoto'], [/front.*ultra/i, 'Front ultra wide'], [/front|facetime/i, 'Front'], [/ultra/i, 'Ultra wide'],
    [/tele/i, 'Telephoto'], [/desk view/i, 'Desk view'], [/facing back/i, 'Back'], [/back|rear/i, 'Wide'],
  ];
  const ORDER = ['All lenses', 'Wide + ultra wide', 'Wide + telephoto', 'Ultra wide', 'Wide', 'Telephoto', 'Back', 'Desk view'];
  let choice = (() => { try { const c = JSON.parse(localStorage.getItem('ar-camera')); return typeof c?.id === 'string' ? c : null; } catch (_) { return null; } })();
  let found = [], again1 = false; // found: [{id, label, name}]
  let zoom = 1, crop = 1, optics = null, mirrored = false; // optics: the track's own range {min, max}, if it can zoom
  const zooms = {}; // camera's name -> zoom
  const track = () => stream?.getVideoTracks()[0];
  const short = (label) => KINDS.find(([re]) => re.test(label))?.[1] || label.replace(/\(.*\)/, '').trim().slice(0, 28) || 'Camera';

  async function cameras(missing) {
    const mine = starts, all = (await navigator.mediaDevices.enumerateDevices?.().catch(() => [])) || [];
    if (mine !== starts) return;
    const now = track()?.getSettings?.().deviceId, seen1 = new Set(), list = [];
    const triple = all.some((d) => d.kind === 'videoinput' && /triple/i.test(d.label));
    for (const d of all) {
      if (d.kind !== 'videoinput' || !d.deviceId) continue;
      const same = d.groupId ? `${d.groupId} ${d.label}` : d.deviceId;
      // a depth camera has no picture, and the triple camera does all that the dual ones do
      if (d.deviceId !== now && (seen1.has(same) || /depth|lidar|infrared/i.test(d.label) || (triple && /dual/i.test(d.label)))) continue;
      seen1.add(same);
      list.push({ id: d.deviceId, label: d.label, name: short(d.label) });
    }
    const at = (c) => (ORDER.indexOf(c.name) + 1 || 99);
    list.sort((a, b) => at(a) - at(b));
    const count = {};
    for (const c of list) { count[c.name] = (count[c.name] || 0) + 1; if (count[c.name] > 1) c.name += ` ${count[c.name]}`; }
    found = list;
    if (missing) {
      const it = list.find((c) => c.label && c.label === choice.label); // the same camera under a new id
      if (it && !again1) { again1 = true; choose(it); return; }
      toast(`${short(choice.label)}: that camera didn’t start, so this is the rear one.`);
    }
    bar();
  }
  function choose(c) {
    choice = { id: c.id, label: c.label };
    try { localStorage.setItem('ar-camera', JSON.stringify(choice)); } catch (_) { /* for now only */ }
    tracks.forEach((t) => { t.last = -1e9; });
    start('camera chosen');
  }

  function lens() { // for a stream that has just started: what its camera can do
    const t = track(), z = t.getCapabilities?.().zoom, set = t.getSettings?.() || {};
    optics = z && z.max > z.min ? { min: z.min, max: z.max } : null;
    mirrored = set.facingMode ? set.facingMode === 'user' : /front/i.test(t.label);
    crop = 1;
    zoom = optics && set.zoom > 0 ? set.zoom : 1;
    if (zooms[t.label]) zoomTo(zooms[t.label]); else bar();
  }
  const range = () => (optics ? [optics.min, clamp(optics.max, 5, 10)] : [1, 5]);
  let applying = false, telling = 0;
  function zoomTo(z) {
    const t = track(), [least, most] = range();
    if (!t) return;
    zooms[t.label] = zoom = clamp(z, least, most);
    crop = optics ? zoom / clamp(zoom, optics.min, optics.max) : zoom;
    apply();
    draw();
    bar();
    clearTimeout(telling);
    telling = setTimeout(() => hooks.camera?.('zoomed'), 1500);
  }
  async function apply() { // the camera's own: one at a time, and the last one asked for in the end
    if (!optics || applying) return;
    applying = true;
    for (let done = null; optics && done !== zoom;) {
      const t = track();
      done = zoom;
      try { await t.applyConstraints({ advanced: [{ zoom: clamp(zoom, optics.min, optics.max) }] }); } catch (_) {
        if (t === track() && t?.readyState === 'live') { optics = null; zoom = crop = Math.max(1, zoom); bar(); } // it can't after all
      }
    }
    applying = false;
  }

  const steps = h('div', { class: 'steps', role: 'group', 'aria-label': 'Zoom' }), list = h('div', { class: 'menu cameras', role: 'group', 'aria-label': 'Cameras', hidden: true });
  const other = h('button', { type: 'button', class: 'round', 'aria-label': 'Choose the camera', 'aria-expanded': 'false', onclick: () => menu(list.hidden) }, icon('swap'));
  $('lens').append(list, h('div', { class: 'bar1' }, other, steps));
  function menu(on) { list.hidden = !on; other.setAttribute('aria-expanded', String(on)); }
  addEventListener('pointerdown', (ev) => { if (!list.hidden && !$('lens').contains(ev.target)) menu(false); }, true);
  let barred = '';
  function bar() {
    const [least, most] = range(), at = [...new Set([least < 1 ? Math.max(0.5, Math.ceil(least * 10) / 10) : 1, 1, 2, 3, ...(optics && optics.max >= 5 ? [5] : [])])].filter((v) => v >= least && v <= most);
    const on = at.findLast((v) => v <= zoom + 0.05) ?? at[0], now = track(), id = now?.getSettings?.().deviceId;
    const sig = JSON.stringify([at, on, zoom.toFixed(1), found, id, now?.label]);
    if (sig === barred) return;
    barred = sig;
    const say = (v) => `${String(Math.round(v * 10) / 10).replace(/^0/, '')}×`;
    if (steps.children.length !== at.length) steps.replaceChildren(...at.map(() => h('button', { type: 'button' })));
    at.forEach((v, i) => {
      const b = steps.children[i];
      b.textContent = say(v === on ? zoom : v);
      b.setAttribute('aria-pressed', String(v === on));
      b.setAttribute('aria-label', `Zoom ${say(v)}`);
      b.onclick = () => zoomTo(v);
    });
    other.hidden = found.length < 2;
    if (found.length < 2) menu(false);
    list.replaceChildren(...found.map((c) => { const is = id ? c.id === id : c.label === now?.label; return h('button', { type: 'button', 'aria-pressed': String(is), onclick: () => { menu(false); if (!is) { again1 = false; choose(c); } } }, c.name); }));
  }
  new ResizeObserver(() => document.documentElement.style.setProperty('--dock', `${$('dock').offsetHeight}px`)).observe($('dock'), { box: 'border-box' });

  // two fingers on the picture, not on a panel or a button. The page itself never zooms
  const fingers = new Map();
  let pinch = null;
  const spread = () => { const [a, b] = [...fingers.values()]; return Math.max(20, Math.hypot(a[0] - b[0], a[1] - b[1])); };
  addEventListener('pointerdown', (ev) => {
    if (ev.pointerType !== 'touch' || (ev.target !== view && ev.target !== video)) return;
    fingers.set(ev.pointerId, [ev.clientX, ev.clientY]);
    pinch = fingers.size === 2 ? { from: spread(), zoom } : null;
  });
  addEventListener('pointermove', (ev) => {
    if (!fingers.has(ev.pointerId)) return;
    fingers.set(ev.pointerId, [ev.clientX, ev.clientY]);
    if (pinch) zoomTo((pinch.zoom * spread()) / pinch.from);
  });
  for (const type of ['pointerup', 'pointercancel']) addEventListener(type, (ev) => { if (fingers.delete(ev.pointerId)) pinch = null; });
  document.addEventListener('gesturestart', (ev) => ev.preventDefault(), { passive: false }); // Safari's own
  addEventListener('wheel', (ev) => { if (ev.ctrlKey) { ev.preventDefault(); if (ev.target === view) zoomTo(zoom * Math.exp(-ev.deltaY / 200)); } }, { passive: false }); // on a trackpad

  // ---- which way up. The browser should turn the camera's frames to suit the screen, and doesn't always: Safari on an opened folding iPhone has
  // it wrong (webkit.org/b/329983, fixed in WebKit in November 2026). So the picture can be turned here, in quarters counter-clockwise. Codes are
  // stuck on upright, so how one lies in the camera's own frame says how far. The shape of the frames says nothing sure on that iPhone

  const phone = matchMedia('(pointer: coarse)').matches;
  let turn = 0, by = 'guess'; // by: guess, code (read from one) or chosen
  const shape = () => `${Math.min(innerWidth, innerHeight) >= 560 ? 'open' : 'closed'} ${innerWidth > innerHeight ? 'landscape' : 'upright'}`;
  const sideways = () => !!video.videoWidth && (video.videoWidth > video.videoHeight) !== (innerWidth > innerHeight); // the frames, against the screen
  const itself = () => /iPhone/.test(navigator.userAgent) && shape().startsWith('open'); // turned by itself there, and only offered elsewhere
  // kept for the screen as it is now, the camera, and the frames as they come, so that it no longer counts once iOS gives them the right way
  const kept = () => `${shape()} ${video.videoWidth > video.videoHeight ? 'wide' : 'tall'} ${stream?.getVideoTracks()[0]?.label || ''}`;
  const TURNS = 'ar-turns-2'; // ar-turn, before it, had choices made while the picture and the codes disagreed
  let turns = (() => { try { localStorage.removeItem('ar-turn'); return JSON.parse(localStorage.getItem(TURNS)) || {}; } catch (_) { return {}; } })();

  function settle() { // the turn for the screen and the frames as they are now
    if (!video.videoWidth) return;
    const it = turns[kept()], ok = it && [0, 1, 2, 3].includes(it.turn);
    turn = ok ? it.turn : 0;
    by = ok ? it.by : 'guess';
  }
  function keep(to, how, why) {
    const before = turn;
    turns[kept()] = { turn: to, by: how };
    try { localStorage.setItem(TURNS, JSON.stringify(turns)); } catch (_) { /* for now only */ }
    settle();
    if (turn !== before) turned();
    offer(0);
    hooks.camera?.(why);
  }
  const rotate = (more, why) => keep((turn + more) % 4, 'chosen', why);
  function turned() { // what is followed goes to its new place at once
    for (const t of tracks.values()) t.fresh = true;
    leaning = { way: 0, n: 0, from: 0 };
    draw();
  }
  function automatic() { // forget what was chosen and what codes said, for every screen
    turns = {};
    refused.clear();
    try { localStorage.removeItem(TURNS); } catch (_) { /* nothing kept */ }
    settle();
    turned();
    hooks.camera?.('automatic');
  }
  const upright = ([x, y], q) => [[x, y], [y, 1 - x], [1 - x, 1 - y], [1 - y, x]][q]; // a place in a frame -> the same in the upright picture
  const frameSize = () => (turn % 2 ? [video.videoHeight, video.videoWidth] : [video.videoWidth, video.videoHeight]);
  const toFrame = ([x, y], c) => upright([c.part[0] + x * c.part[2], c.part[1] + y * c.part[3]], (4 - c.turn) % 4); // a place in the drawn picture -> in the camera's frame
  // The screen was turned, or the phone opened or closed: the stream is started again, since some browsers fix its direction when it starts
  let was = shape(), turning = 0, tried = '';
  addEventListener('resize', () => {
    draw();
    clearTimeout(turning);
    turning = setTimeout(() => {
      if (shape() === was || !stream) return;
      was = shape();
      start('screen changed');
    }, 500);
  });
  function watch(why) { // a moment after a start, when the frames have their final size
    const mine = starts;
    was = shape();
    setTimeout(() => {
      if (mine !== starts || !live() || !video.videoWidth) return;
      hooks.camera?.(why);
      if (!phone || itself() || !sideways() || turn || by !== 'guess') return;
      if (tried !== was) { tried = was; start('frames sideways'); } else offer(1);
    }, 900);
  }

  // All codes of ours in view agree for a while on which way is up. On the opened iPhone the first time decides the turn, once for each screen, and
  // a tap on the arrow is over it. After that, and on other phones, a turn is only offered, as a code can be stuck on sideways too
  const refused = new Set();
  let leaning = { way: 0, n: 0, from: 0 }, offered = 0, lies = null;
  function lean(all, now) { // all: the corners in the camera's own frame of the codes of ours that were just found
    if (!phone || !all.length) return;
    const angles = all.map((at) => Math.atan2((at[1][1] - at[0][1]) * video.videoHeight, (at[1][0] - at[0][0]) * video.videoWidth) * 57.3);
    lies = Math.round(angles[0]);
    const needs = angles.map((a) => { const q = Math.round(a / 90); return Math.abs(a - q * 90) < 25 ? (q + 4) % 4 : null; }); // the turn that puts it upright
    const way = needs.every((w) => w === needs[0]) && needs[0] !== null ? (needs[0] - turn + 4) % 4 : null;
    if (way !== leaning.way || now - leaning.last > 400) leaning = { way, n: 0, from: now };
    leaning.n += 1;
    leaning.last = now;
    if (way === null) return;
    const agreed = now - leaning.from;
    if (itself() && by === 'guess') {
      if (leaning.n >= 5 && agreed >= 500) keep((turn + way) % 4, 'code', way ? 'turned by a code' : 'a code agrees');
    } else if (way && leaning.n >= 10 && agreed > 1000) offer(way);
    else if (!way && leaning.n >= 5 && offered) offer(0);
  }
  function offer(more) { // the quarters that would put it right; 0 takes the offer away
    if (more === offered || (more && refused.has(kept()))) return;
    offered = more;
    $('offer').hidden = !more;
    if (!more) return;
    $('offer').replaceChildren(h('span', {}, more === 2 ? 'Picture upside down?' : 'Picture sideways?'), h('button', { type: 'button', class: 'primary', onclick: () => rotate(more, 'offer taken') }, 'Rotate'),
      h('button', { type: 'button', onclick: () => { refused.add(kept()); offer(0); } }, 'No'));
    hooks.camera?.('offered');
  }

  function details() { // for finding out why, never a picture
    const t = track(), set = t?.getSettings?.() || {}, o = screen.orientation || {};
    return { agent: navigator.userAgent, installed: !!navigator.standalone || matchMedia('(display-mode: standalone)').matches, shape: shape(), screenW: screen.width, screenH: screen.height,
      innerW: innerWidth, innerH: innerHeight, angle: o.angle ?? null, orientation: o.type || '', windowAngle: window.orientation ?? null, videoW: video.videoWidth, videoH: video.videoHeight,
      bitmapW: stats.bitmap[0], bitmapH: stats.bitmap[1], setW: set.width ?? null, setH: set.height ?? null, rate: set.frameRate ?? null, facing: set.facingMode || '', camera: t?.label || '',
      cameras: found.map((c) => c.name).join(', '), mirrored, zoom: Math.round(zoom * 100) / 100, zoomMin: range()[0], zoomMax: range()[1], zoomBy: optics ? 'camera' : 'crop',
      turn, turnBy: by, codeLies: lies, shows: drawn.n ? 'canvas' : 'video', drawnRate: Math.round(drawn.rate), drawMs: Math.round(drawn.ms * 10) / 10, lookMs: Math.round(stats.ms * 10) / 10, lookSize: stats.size };
  }

  // ---- finding the codes: one frame at a time goes to the worker, as large as it can take at a good rate

  const SIZES = [1920, 1600, 1280, 960, 720]; // the frame's longer side
  const stats = window.arStats = { frames: 0, found: 0, ms: 0, size: 1280, shown: 0, bitmap: [0, 0] };
  let worker = null, ready = false, draws = false, busy = false, spare = null, looked = null, since = 0, looks = 0, grabbed = 0;
  function begin() {
    if (worker) return;
    const at = (f) => new URL(f, location.href).href;
    worker = new Worker(files.scan);
    worker.onmessage = ({ data }) => {
      if (data.ready) { ready = true; draws = data.draws; return; }
      if (data.broken) { toast('This browser can’t read codes.', 20e3); return; }
      busy = false;
      stats.frames += 1;
      stats.grabbed = grabbed;
      if (data.codes.length) stats.found += 1;
      stats.ms = stats.ms ? stats.ms * 0.9 + data.ms * 0.1 : data.ms;
      if (stats.frames - since > 25) { // too slow for it: smaller frames. With time to spare: larger ones, for codes further off
        const i = SIZES.indexOf(stats.size);
        if (stats.ms > 45 && i < SIZES.length - 1) { stats.size = SIZES[i + 1]; since = stats.frames; } else if (stats.ms < 14 && i > 0 && SIZES[i - 1] <= Math.max(view.width, view.height)) { stats.size = SIZES[i - 1]; since = stats.frames; }
      }
      if (video.videoWidth && looked.stream === stream) seen(data.codes.map((c) => ({ ...c, at: c.at.map((q) => toFrame(q, looked.cut)) }))); // none yet just after a new start
    };
    worker.onerror = () => toast('This browser can’t read codes.', 20e3);
    worker.postMessage({ reader: at(files.reader), wasm: at(files.wasm) });
    requestAnimationFrame(paint);
  }
  async function frame() { // right after a frame was drawn
    if (busy || !ready || document.hidden) return;
    busy = true;
    grabbed = performance.now();
    looked = { cut: view.cut, stream };
    // mostly the whole picture. In between, more often while nothing is found or a code was just lost, its middle half twice as large: for small codes
    const whole = [0, 0, 1, 1], ours = [...tracks.values()], missing = !ours.length || ours.some((t) => grabbed - t.last > 100);
    const part = (looks += 1) % (missing ? 2 : 6) ? whole : [0.25, 0.25, 0.5, 0.5];
    const long = Math.max(view.width, view.height), scale = Math.min(stats.size / long, part !== whole || crop > 1.2 ? 1.5 : 1);
    const w = Math.round(view.width * scale), ht = Math.round(view.height * scale);
    stats.bitmap = [view.width, view.height];
    try {
      if (draws) {
        const bitmap = await createImageBitmap(view);
        worker.postMessage({ bitmap, w, h: ht, part }, [bitmap]);
      } else {
        spare = spare || document.createElement('canvas');
        if (spare.width !== w || spare.height !== ht) Object.assign(spare, { width: w, height: ht });
        const ctx = spare.getContext('2d', { willReadFrequently: true });
        ctx.drawImage(view, part[0] * view.width, part[1] * view.height, part[2] * view.width, part[3] * view.height, 0, 0, w, ht);
        const image = ctx.getImageData(0, 0, w, ht);
        worker.postMessage({ image, w, h: ht, part }, [image.data.buffer]);
      }
    } catch (_) { busy = false; }
  }

  // ---- following a code: where its panel goes, from the four corners

  const LEAD = 15; // ms
  const HOLD = 1200, FADE = 400; // ms a panel stays after its code was last seen, and then fades
  const tracks = new Map(); // key -> {at: corners on screen, last, hits, x, y, size, yaw, pitch: filters}

  // One Euro filter: steady when the code is still, quick when it moves (Casiez et al., 2012)
  class Euro {
    constructor(min, beta) { this.min = min; this.beta = beta; this.v = null; this.d = 0; }
    to(x, dt) {
      if (this.v === null) { this.v = x; return x; }
      const a = (hz) => 1 / (1 + 1 / (2 * Math.PI * hz * dt));
      this.d += a(1) * ((x - this.v) / dt - this.d);
      this.v += a(this.min + this.beta * Math.abs(this.d)) * (x - this.v);
      return this.v;
    }
    ahead(ms) { return this.v + this.d * (ms / 1000) * clamp((Math.abs(this.d) - 50) / 100, 0, 1); } // where it will be, once it really moves
  }

  // Where its panel is now. A hand is never still, and a panel that follows each tremor can't be read: so it stays where it is while the code
  // moves less than SLACK, and is then pulled along by it, closer the faster it goes. Its size and its lean change only when they really do
  const SLACK = 7, LEAN = 5; // px, degrees
  function settleBy(t, g, dt) {
    const n = t.now, mid = (g.top + g.bottom) / 2, ease = (ms) => 1 - Math.exp(-dt / ms);
    const fast = clamp((Math.hypot(t.x.d, (t.top.d + t.bottom.d) / 2) - 50) / 120, 0, 1), slack = SLACK * (1 - fast);
    const dx = g.x - n.x, dy = mid - (n.top + n.bottom) / 2, far = Math.hypot(dx, dy), go = far > slack ? ((far - slack) / far) * ease(60 - 32 * fast) : 0;
    if (!t.big || Math.abs(g.size / t.big.size - 1) > 0.08 || Math.abs(g.wide - t.big.wide) > 0.12 * t.big.wide) t.big = { size: g.size, wide: g.wide, high: g.bottom - g.top };
    n.size += (t.big.size - n.size) * ease(120);
    n.wide += (t.big.wide - n.wide) * ease(120);
    const half = (n.bottom - n.top + (t.big.high - (n.bottom - n.top)) * ease(120)) / 2, y = (n.top + n.bottom) / 2 + dy * go;
    n.x += dx * go;
    n.top = y - half;
    n.bottom = y + half;
    for (const k of ['yaw', 'pitch']) {
      const by = g[k] - n[k];
      if (Math.abs(by) > LEAN) n[k] += (by - Math.sign(by) * LEAN) * ease(120);
    }
  }

  const onScreen = () => { // from parts of the camera's frame to CSS pixels, as the picture is drawn now
    const [vw, vh] = frameSize(), s = fill(), q = turn;
    return (at) => { const [x, y] = upright(at, q); return [(x - 0.5) * vw * s * (mirrored ? -1 : 1) + innerWidth / 2, (y - 0.5) * vh * s + innerHeight / 2]; };
  };

  // How the code is turned to the camera, in degrees, from the homography of its square: its normal, for a usual phone camera's focal length
  function tilt(at) {
    const [vw, vh] = frameSize(), f = 0.8 * Math.max(vw, vh) * fill() * (zoom / crop); // zoomed in, a longer lens
    const [a, b, c, d] = at.map(([x, y]) => [(x - innerWidth / 2) / f, (y - innerHeight / 2) / f]);
    const sx = a[0] - b[0] + c[0] - d[0], sy = a[1] - b[1] + c[1] - d[1];
    const dx1 = b[0] - c[0], dx2 = d[0] - c[0], dy1 = b[1] - c[1], dy2 = d[1] - c[1], det = dx1 * dy2 - dx2 * dy1;
    if (!det) return [0, 0];
    const g = (sx * dy2 - dx2 * sy) / det, k = (dx1 * sy - sx * dy1) / det;
    const r1 = [b[0] - a[0] + g * b[0], b[1] - a[1] + g * b[1], g], r2 = [d[0] - a[0] + k * d[0], d[1] - a[1] + k * d[1], k];
    const n = [r1[2] * r2[1] - r1[1] * r2[2], r1[0] * r2[2] - r1[2] * r2[0], r1[1] * r2[0] - r1[0] * r2[1]]; // -(r1 x r2): to the camera
    if (n[2] >= 0) return [0, 0];
    return [Math.atan2(n[0], -n[2]) * 57.3, Math.atan2(-n[1], -n[2]) * 57.3];
  }

  function seen(codes) {
    const now = performance.now(), to = onScreen(), had = new Set(), ours = [];
    for (const c of codes) {
      const id = idOf(c.text), key = id || `x:${c.text}`;
      if (had.has(key)) continue; // the same code twice in a picture: the first
      had.add(key);
      let t = tracks.get(key);
      if (t && (t.fresh || now - t.last > HOLD + FADE)) t = null;
      if (!t) tracks.set(key, t = { key, hits: 0, last: now, x: new Euro(1.2, 0.08), top: new Euro(1.2, 0.08), bottom: new Euro(1.2, 0.08), size: new Euro(0.8, 0.02), wide: new Euro(0.8, 0.02), yaw: new Euro(0.5, 0.01), pitch: new Euro(0.5, 0.01) });
      const at = (mirrored ? [1, 0, 3, 2].map((i) => c.at[i]) : c.at).map(to), dt = clamp((now - t.last) / 1000, 0.005, 0.25);
      const side = Math.sqrt(Math.abs(at.reduce((s, p, i) => s + p[0] * at[(i + 1) % 4][1] - at[(i + 1) % 4][0] * p[1], 0)) / 2);
      const [yaw, pitch] = tilt(at), sure = clamp((side - 30) / 50, 0, 1); // a small code says little about how it is turned
      t.x.to((Math.min(...at.map((p) => p[0])) + Math.max(...at.map((p) => p[0]))) / 2, dt);
      t.top.to(Math.min(...at.map((p) => p[1])), dt);
      t.bottom.to(Math.max(...at.map((p) => p[1])), dt);
      const lead = LEAD + stats.ms; // what finding it and drawing it take
      t.goal = {
        x: t.x.ahead(lead), top: t.top.ahead(lead), bottom: t.bottom.ahead(lead),
        size: t.size.to(side, dt), wide: t.wide.to(Math.max(...at.map((p) => p[0])) - Math.min(...at.map((p) => p[0])), dt),
        yaw: t.yaw.to(clamp(yaw * 0.8, -24, 24) * sure, dt), pitch: t.pitch.to(clamp(pitch * 0.8, -20, 20) * sure, dt),
      };
      t.at = at;
      if (id) ours.push(c.at);
      t.last = now;
      t.hits += 1;
      if (t.hits === (id ? 1 : 2)) { // a QR code checks itself, so one of ours shows at once
        const p = panel(key);
        p.track = t;
        if (p.waiting) unpin(p); // the scanned one: from the bottom of the screen to its code
        if (id) soon();
      }
    }
    lean(ours, now);
  }

  // ---- where the panels go. Each beside its own code, off the other codes and off each other. When there isn't room for all of them, the ones
  // furthest from the middle of the screen become chips, with their name and one line, on their own code. A tap opens a chip at the bottom

  const GAP = TILES ? 22 : 12;
  const over = (a, b) => Math.max(0, Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x)) * Math.max(0, Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y));
  const SIDES = { full: TILES ? ['right', 'left', 'above', 'below'] : ['above', 'below', 'right', 'left'], small: ['on', 'below', 'above'] };
  const area = () => { // the part of the screen for panels
    const wide = $('dock').firstChild && innerWidth > innerHeight && innerHeight <= 500; // the held one is beside them then
    return { x: 8, y: $('top').offsetHeight + 8, r: (wide ? innerWidth / 2 : innerWidth) - 8, b: innerHeight - ($('dock').firstChild && !wide ? $('dock').offsetHeight : 0) - ($('lens').offsetHeight ? $('lens').offsetHeight + 8 : 0) - 12 };
  };
  const codeBox = (at) => { const x = Math.min(...at.map((q) => q[0])), y = Math.min(...at.map((q) => q[1])); return { x, y, w: Math.max(...at.map((q) => q[0])) - x, h: Math.max(...at.map((q) => q[1])) - y }; };

  function placed(p, t, small, side, room) { // the panel's box on one side of its code, kept on the screen
    const g = t.now, [w0, h0] = p.sizes[small ? 'small' : 'full'];
    const scale = small ? clamp(g.size / 90, 0.85, 1.05)  : TILES ? 1 : clamp(g.size / 80, 0.78, 1.15), w = w0 * scale, ht = h0 * scale;
    const wide = g.wide / 2, mid = (g.top + g.bottom) / 2;
    const x = side === 'right' ? g.x + wide + GAP : side === 'left' ? g.x - wide - GAP - w : g.x - w / 2;
    const y = side === 'above' ? g.top - GAP - ht : side === 'below' ? g.bottom + GAP : side === 'on' ? mid - ht / 2 : mid - ht / 2;
    return { x: clamp(x, room.x, Math.max(room.x, room.r - w)), y: clamp(y, room.y, Math.max(room.y, room.b - ht)), w, h: ht, scale };
  }

  let arranged = 0, crowd = { want: '', since: 0 };
  function arrange(now) { // which panels are chips, and which side each is on: ten times a second, and in the frames between they only follow
    const all = [...tracks.values()].filter((t) => t.now && panels.get(t.key) && !panels.get(t.key).pinned).map((t) => ({ t, p: panels.get(t.key) })).sort((a, b) => a.t.born - b.t.born);
    if (!all.length) return;
    const room = area(), codes = [...tracks.values()].filter((t) => t.now && now - t.last < HOLD).map((t) => ({ key: t.key, ...codeBox(t.at) }));
    const middle = ({ t }) => Math.hypot(t.now.x - innerWidth / 2, (t.now.top + t.now.bottom) / 2 - innerHeight / 2) - (t.small === false ? 40 : 0);
    const slight = ({ p }) => p.key.startsWith('x:') || p.view === null;
    const solve = (full) => {
      const boxes = [], sides = new Map();
      let bad = 0;
      for (const one of [...all].sort((a, b) => full.has(b) - full.has(a) || (full.has(a) ? middle(a) - middle(b) : 0))) { // the large ones first
        const small = !full.has(one);
        let best = null;
        for (const [i, side] of SIDES[small ? 'small' : 'full'].entries()) {
          const box = placed(one.p, one.t, small, side, room), size = box.w * box.h;
          let hit = 0;
          for (const c of codes) if (c.key !== one.t.key) hit += over(box, c) / Math.min(size, c.w * c.h || 1);
          for (const o of boxes) hit += 1.5 * over(box, o) / Math.min(size, o.w * o.h);
          const own = codes.find((c) => c.key === one.t.key);
          if (!small && own) hit += 0.5 * over(box, own) / (own.w * own.h || 1);
          const cost = hit * 10 + i * 0.2 - (one.t.side === side && one.t.small === small && hit < 0.05 ? 1.2 : 0);
          if (!best || cost < best.cost) best = { cost, hit, side, box, small };
        }
        boxes.push(best.box);
        sides.set(one, best);
        bad = Math.max(bad, best.hit);
      }
      return { sides, bad };
    };
    const full = new Set(all.filter((one) => !slight(one)));
    let plan = solve(full);
    // large ones stay so with a little less room than it takes to become one
    const most = () => ([...full].some((o) => o.t.small) ? 0.03 : [...full].every((o) => o.t.small === false) ? 0.1 : 0.06);
    while (plan.bad > most() && full.size) {
      full.delete([...full].sort((a, b) => middle(b) - middle(a))[0]);
      plan = solve(full);
    }
    // a change of who is large waits until it has been so for a moment, longer for growing than for making room
    const want = [...full].map((o) => o.p.key).sort().join(' '), is = all.filter((o) => o.t.small === false).map((o) => o.p.key).sort().join(' ');
    if (crowd.want !== want) crowd = { want, since: now };
    const fresh = all.some((o) => o.t.small === undefined), growing = [...full].some((o) => o.t.small);
    const go = fresh || want === is || now - crowd.since > (growing ? 1200 : 300);
    if (!go) plan = solve(new Set(all.filter((o) => o.t.small === false)));
    if (all.some((o) => o.p.held > now)) return; // not under a finger
    for (const [{ t, p }, { side, small }] of plan.sides) {
      t.side = side;
      t.small = small;
      p.shrink(small);
    }
  }

  const marks = $('marks'), pen = marks.getContext('2d');
  let painted = 0;
  function paint(now) {
    requestAnimationFrame(paint);
    const dt = Math.min(100, now - painted);
    painted = now;
    const dpr = Math.min(2, devicePixelRatio || 1);
    if (marks.width !== Math.round(innerWidth * dpr) || marks.height !== Math.round(innerHeight * dpr)) Object.assign(marks, { width: Math.round(innerWidth * dpr), height: Math.round(innerHeight * dpr) });
    pen.setTransform(dpr, 0, 0, dpr, 0, 0);
    pen.clearRect(0, 0, innerWidth, innerHeight);
    const show = [];
    for (const [key, t] of tracks) {
      const p = panels.get(key), gone = now - t.last;
      if (gone > HOLD + FADE) {
        tracks.delete(key);
        if (p) { p.track = null; if (!p.pinned) remove(p); }
        continue;
      }
      if (!p || !t.goal) continue; // seen once, and not yet sure
      const see = gone > HOLD ? 1 - (gone - HOLD) / FADE : 1;
      const g = t.goal;
      if (!t.now) Object.assign(t, { now: { ...g }, born: now });
      if (!(p.held > now)) settleBy(t, g, dt);
      if (!TILES || p.pinned) mark(t, gone > 250 ? see * 0.4 : see, p.view === null || key.startsWith('x:'));
      if (p.pinned) continue;
      if (!p.el.isConnected) { $('stage').append(p.el); p.measure(); }
      show.push({ p, t, see });
    }
    if (now - arranged > 100 || show.some(({ t }) => !t.side)) { arranged = now; arrange(now); }
    const room = area();
    for (const { p, t, see } of show) {
      const s = p.el.style, to = placed(p, t, t.small, t.side || 'above', room);
      const mid = [to.x + to.w / 2 - t.now.x, to.y + to.h / 2 - (t.now.top + t.now.bottom) / 2];
      if (!t.off) t.off = mid;
      else if (!(p.held > now)) t.off = t.off.map((v, i) => v + (mid[i] - v) * (1 - Math.exp(-dt / 90))); // to its other side without a jump
      const [w, ht] = p.sizes[t.small ? 'small' : 'full'], turn = t.small || TILES ? 0 : 1;
      s.opacity = see;
      const x = clamp(t.now.x + t.off[0], room.x + to.w / 2, Math.max(room.x + to.w / 2, room.r - to.w / 2)); // never past the edge meanwhile
      const y = clamp((t.now.top + t.now.bottom) / 2 + t.off[1], room.y + to.h / 2, Math.max(room.y + to.h / 2, room.b - to.h / 2));
      s.transform = `translate(${(x - w / 2).toFixed(1)}px, ${(y - ht / 2).toFixed(1)}px) perspective(900px) rotateX(${(t.now.pitch * turn).toFixed(1)}deg) rotateY(${(t.now.yaw * turn).toFixed(1)}deg) scale(${to.scale.toFixed(3)})`;
      if (TILES && !t.small) tie(t, { x: x - to.w / 2, y: y - to.h / 2, w: to.w, h: to.h }, see);
      s.zIndex = p.held > now ? 50 : t.small ? 10 : 12;
    }
    stats.shown = show.length;
  }
  function tie(t, box, see) { // a line from the code to its tile, where there is a gap between them
    const n = t.now, l = n.x - n.wide / 2, r = n.x + n.wide / 2, mid = (n.top + n.bottom) / 2, y = clamp(mid, box.y + 20, box.y + box.h - 20), x = clamp(n.x, box.x + 20, box.x + box.w - 20);
    const line = box.x > r ? [r, y, box.x, y] : box.x + box.w < l ? [l, y, box.x + box.w, y] : box.y > n.bottom ? [x, n.bottom, x, box.y] : box.y + box.h < n.top ? [x, n.top, x, box.y + box.h] : null;
    if (!line) return;
    pen.globalAlpha = 0.85 * Math.max(0, see);
    pen.strokeStyle = '#fff';
    pen.lineWidth = 2;
    pen.beginPath();
    pen.moveTo(line[0], line[1]);
    pen.lineTo(line[2], line[3]);
    pen.stroke();
    pen.globalAlpha = 1;
  }
  function mark(t, see, dull) { // the code's corners
    pen.globalAlpha = Math.max(0, see);
    pen.strokeStyle = dull ? '#d3dbd7' : '#4fd1c5';
    pen.lineWidth = 3;
    pen.lineCap = pen.lineJoin = 'round';
    pen.beginPath();
    t.at.forEach((p, i) => {
      const a = t.at[(i + 3) % 4], b = t.at[(i + 1) % 4];
      pen.moveTo(p[0] + (a[0] - p[0]) * 0.22, p[1] + (a[1] - p[1]) * 0.22);
      pen.lineTo(p[0], p[1]);
      pen.lineTo(p[0] + (b[0] - p[0]) * 0.22, p[1] + (b[1] - p[1]) * 0.22);
    });
    pen.stroke();
    pen.globalAlpha = 1;
  }

  // ---- the page

  if (said.role === 'guest') {
    $('top').append(pastly, h('span', { class: 'gap' }));
    history();
    if (said.site) $('top').append(h('a', { class: 'pill', href: `${said.site}/ar/t/${said.tag}`, rel: 'noreferrer' }, 'Owner'));
  } else $('top').append(h('a', { class: 'pill', href: '/', 'aria-label': 'Back to Dispatch' }, '‹'), h('span', { class: 'gap' }));

  $('top').append(h('button', { type: 'button', class: 'pill round only-live', 'aria-label': 'Rotate the picture', onclick: () => rotate(1, 'rotated') }, icon('rotate')));
  window.AR = { said, ask, toast, h, icon, hooks, panels, look: soon, tracks, details, automatic, zoomTo, tiled: TILES, popups: (tiles) => { localStorage.setItem(LOOK, tiles ? 'tiles' : 'cards'); location.reload(); }, turned: () => turn };
  if (said.tag) { // the code that was scanned: its panel at once, at the bottom until the camera sees the code
    const p = panel(said.tag);
    pin(p);
    p.waiting = true;
  }
  if (!navigator.mediaDevices?.getUserMedia) cover('other');
})();
