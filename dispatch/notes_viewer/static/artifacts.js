/* The Artifacts tab's own parts: what its list and its wall of previews hold (the notes folder's files, and the files the agents
 * work on from outside it), the switch between Files and Schedule with the next timer in it, the row of folders, and the
 * previews. app.js opens its pages and asks the server; agent-files.js has one file from outside the notes. A list is a
 * place ({href, path}, or {href, agents: true}):
 *   #/files/             everything, newest first
 *   #/files/<enc folder> what is in that folder and the ones in it
 *   #/agent-files        only the agents': what they made to be looked at (for_viewing.py), and the notes they worked on
 * A preview loads when it comes near the screen and runs nothing (previews.py, thumbs.py). Loads in a page (window.artifacts)
 * or in node for the tests (what needs no page comes first).
 */
(function (exports) {
  'use strict';

  const enc = encodeURIComponent;
  const ALL = { href: '#/files/', path: '' }, AGENTS = { href: '#/agent-files', agents: true };
  const folder = (path) => (path ? { href: `#/files/${enc(path)}`, path } : ALL);
  const parentOf = (p) => p.split('/').slice(0, -1).join('/');

  const midnight = (now, back = 0) => { const d = new Date(now); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() - back); return d.getTime(); };
  // The group a file is in by its time (unix s)
  const dayOf = (at, now = Date.now()) => (at * 1000 >= midnight(now) ? 'Today' : at * 1000 >= midnight(now, 1) ? 'Yesterday' : 'Earlier');
  // "12 min ago", "Yesterday", "Dec 28": short, as it stands at the end of a row
  function when(at, now = Date.now()) {
    const s = now / 1000 - at;
    if (s < 60) return 'just now';
    if (s < 3600) return `${Math.floor(s / 60)} min ago`;
    if (dayOf(at, now) === 'Today') return `${Math.floor(s / 3600)} h ago`;
    if (dayOf(at, now) === 'Yesterday') return 'Yesterday';
    const d = new Date(at * 1000);
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', ...(s < 300 * 86400 ? {} : { year: 'numeric' }) }); // in January, "Dec 30" is clear
  }

  // An entry of a listing (/api/list) or of the agents' files, as the list has it. key: which file it is
  const noteItem = (e) => ({ key: `n ${e.path}`, note: e.path, href: `#/view/${enc(e.path)}`, title: e.title || e.name, name: e.name, where: e.path,
    kind: e.kind, size: e.size, mtime: e.mtime, at: e.mtime });
  const agentItem = (e, by = false) => ({ key: `a ${e.path}`, path: e.path, href: `#/agent-files/${enc(e.path)}`, title: e.title || e.name, name: e.name, where: `${e.folder}/${e.name}`,
    kind: e.kind, size: e.size, mtime: e.mtime, at: by ? e.at : e.mtime });
  const byOf = (e) => (e.from ? `${e.from.kind === 'worker' ? 'Worker' : 'Agent'}: ${e.from.name}` : '');

  // Every file under a folder, from the listings there are. list(path): one, or null. A link to a folder above can't go round
  function under(path, list) {
    const out = [], seen = new Set(), queue = [path];
    while (queue.length) {
      const at = queue.shift();
      if (seen.has(at)) continue;
      seen.add(at);
      for (const e of (list(at) || { entries: [] }).entries) { if (e.type === 'dir') queue.push(e.path); else out.push(e); }
    }
    return out;
  }

  // What a place holds, newest first. agents: the agents' files as last read, or null
  function itemsOf(place, list, agents) {
    if (place.agents) {
      return (agents || []).map((e) => {
        if (e.note == null) return { ...agentItem(e, true), by: byOf(e) };
        const own = (list(parentOf(e.note)) || { entries: [] }).entries.find((x) => x.path === e.note);
        return { ...noteItem({ ...e, path: e.note, title: own && own.title }), at: e.at, by: byOf(e) };
      });
    }
    const notes = under(place.path, list).map(noteItem);
    const rest = place.path ? [] : (agents || []).filter((e) => e.note == null).map((e) => ({ ...agentItem(e), by: byOf(e) }));
    return [...notes, ...rest].sort((a, b) => b.at - a.at);
  }

  // The timer, alarm or request that is due next, when that is within a day (ms)
  const nextUp = (entries, now = Date.now()) => (entries || []).filter((e) => e.due > now && e.due - now < 86400_000).sort((a, b) => a.due - b.due)[0] || null;

  // A note's text without its front matter
  const bodyOf = (text) => text.replace(/^\ufeff?---[ \t]*\r?\n[\s\S]*?\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)/, '').trim();

  Object.assign(exports, { ALL, AGENTS, folder, dayOf, when, under, itemsOf, nextUp, bodyOf });
  if (typeof document === 'undefined') return;

  const FIRST = 60, MORE = 60; // rows drawn at once, and with each look past their end
  const CARDS = 24;
  const NEAR = 400; // px: a preview this near the screen is made
  const ASKS = 3; // previews asked for at once
  const START = 1500; // characters of a text drawn in a card, and in a row's tile
  const START_MINI = 260;
  const PLAIN = /\.(txt|log|csv|tsv)$/i;
  // what of a note's Markdown is drawn in its preview: no picture, link, field, address or style
  const SAFE = { ALLOWED_TAGS: ['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'ul', 'ol', 'li', 'strong', 'em', 'del', 'code', 'pre', 'blockquote', 'hr', 'br',
    'table', 'thead', 'tbody', 'tr', 'th', 'td', 'input'], ALLOWED_ATTR: ['type', 'checked', 'disabled'], ALLOW_DATA_ATTR: false, ALLOW_ARIA_ATTR: false };
  const LEFT = '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="m14.5 5-7 7 7 7"/></svg>';
  const WIDER = '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 7l-5 5 5 5M15 7l5 5-5 5M4 12h16"/></svg>';

  // app: {api, h, icon, icons: {kind: icon}, glass, fmtSize, textOf(note item) -> its text if it is in memory, list(path), agentFiles (agent-files.js's)}
  exports.create = (app) => {
    const { h } = app;

    // ---- previews ------------------------------------------------------------------------------------------------------

    const url = (e) => (e.note != null ? `/api/preview?path=${enc(e.note)}&v=${Math.round(e.mtime * 1000)}`
      : `/api/agent-files/preview${app.agentFiles.query({ path: e.path, v: Math.round(e.mtime * 1000) })}`);
    const facts = new Map(); // a preview's address -> what the server said: {text}, {title, thumb}, or null for none
    const waiting = []; // the newest first: it is where the reader is now
    let asking = 0;
    const items = new WeakMap(); // a preview's element -> its file
    const mini = (el) => el.classList.contains('mini');

    const near = new IntersectionObserver((list) => {
      for (const { target, isIntersecting } of list) if (isIntersecting) { near.unobserve(target); fill(target); }
    }, { rootMargin: `${NEAR}px`, scrollMargin: `${NEAR}px` });

    // A file's preview: its icon, until there is something of the file to show. What is known already is drawn at once
    function preview(e, small = false) {
      const el = h('span', { class: `pv ${e.kind}${small ? ' mini' : ''}`, 'aria-hidden': 'true' }, app.icon(app.icons[e.kind] || 'file'));
      if (!['image', 'pdf', 'markdown', 'text', 'html'].includes(e.kind) || (small && e.kind === 'html')) return el;
      items.set(el, e);
      const text = ['markdown', 'text'].includes(e.kind) ? textOf(e) : null;
      if (text !== null && facts.has(url(e))) words(el, e, text); else near.observe(el);
      return el;
    }
    const textOf = (e) => { const f = facts.get(url(e)); return f ? f.text : e.note != null ? app.textOf(e) : null; };

    function fill(el) {
      const e = items.get(el);
      if (['image', 'pdf'].includes(e.kind)) {
        const img = h('img', { alt: '', decoding: 'async', draggable: 'false' });
        img.addEventListener('load', () => el.classList.add('ready'));
        img.addEventListener('error', () => img.remove()); // its icon stays
        img.src = url(e);
        el.append(img);
        return;
      }
      const text = e.kind === 'html' ? null : textOf(e);
      if (text !== null) { facts.set(url(e), { text }); words(el, e, text); return; }
      if (facts.has(url(e))) { told(el, e); return; }
      waiting.unshift(el);
      ask();
    }
    async function ask() {
      while (asking < ASKS && waiting.length) {
        const el = waiting.shift(), e = items.get(el);
        if (!el.isConnected) continue;
        asking += 1;
        app.api(url(e)).then((r) => r.json()).then((f) => f, (err) => (err.status ? null : undefined)).then((f) => {
          asking -= 1;
          if (f !== undefined) { if (facts.size > 800) facts.clear(); facts.set(url(e), f); told(el, e); } // undefined: no network, asked again when it is drawn again
          ask();
        });
      }
    }
    function told(el, e) {
      const f = facts.get(url(e));
      if (!f || !el.isConnected) return;
      if (e.kind === 'html') { if (f.thumb) { sizes.observe(el); app.agentFiles.frame(el, e); } } else words(el, e, f.text);
    }
    // a web page's thumbnail is the page 1200 px wide, drawn smaller: how much is the card's width
    const sizes = new ResizeObserver((list) => { for (const { target, contentRect: r } of list) if (r.width) target.style.setProperty('--z', r.width / 1200); });

    function words(el, e, text) {
      const small = mini(el), box = h('span', { class: 'sheet', inert: true });
      if (e.kind === 'markdown') {
        box.classList.add('paper');
        box.innerHTML = DOMPurify.sanitize(marked.parse(bodyOf(text).slice(0, small ? START_MINI : START), { gfm: true, breaks: false }), SAFE);
      } else {
        const part = text.slice(0, small ? START_MINI : START), lang = app.agentFiles.langOf(e.name), code = !PLAIN.test(e.name);
        box.classList.add(code ? 'code' : 'paper', 'pre');
        if (code && !small && lang && hljs.getLanguage(lang)) {
          try { box.innerHTML = hljs.highlight(part, { language: lang, ignoreIllegals: true }).value; } catch (_) { box.textContent = part; }
        } else box.textContent = part;
      }
      if (!box.textContent.trim()) return; // an empty note: its icon
      el.append(box);
      el.classList.add('ready');
    }

    // ---- the list, and the wall of previews: a part at a time ------------------------------------------------------------

    const drawnTo = new Map(); // what -> how many of it were drawn, so a place come back to is there
    // Puts the first of all in box with add(item), and more as their end comes near
    function inParts(box, all, what, first, add, least = 0) {
      let n = 0;
      const end = h('span', { class: 'more-end', 'aria-hidden': 'true' });
      const to = (m) => { for (; n < Math.min(m, all.length); n += 1) add(all[n], n); drawnTo.set(what, n); if (n >= all.length) { eye.disconnect(); end.remove(); } };
      const eye = new IntersectionObserver((list) => {
        if (!list.some((x) => x.isIntersecting)) return;
        to(n + MORE);
        if (end.isConnected) { eye.unobserve(end); eye.observe(end); } // it may still be near
      }, { rootMargin: '800px', scrollMargin: '800px' });
      box.append(end);
      eye.observe(end);
      to(Math.max(first, drawnTo.get(what) || 0, least));
    }

    const tip = (e) => [e.where, e.by, e.size != null ? app.fmtSize(e.size) : ''].filter(Boolean).join(' · ');
    function row(e, open, place) {
      const on = e.key === open;
      return h('a', { class: `row file${on ? ' on' : ''}`, href: e.href, 'data-key': e.key, title: tip(e), 'aria-current': on ? 'page' : null }, preview(e, true),
        h('span', { class: 'main' }, h('span', { class: 'name' }, e.title), h('span', { class: 'meta' }, place && place.agents && e.by ? `${e.by.replace(/^\w+: /, '')} · ${e.where}` : e.where),
          e.match ? h('span', { class: 'found' }, e.match) : null),
        h('span', { class: 'when' }, when(e.at)));
    }
    // the first is twice as wide, when it is something to look at
    const card = (e, i) => h('a', { class: `pcard${i === 0 && !['audio', 'model', 'binary'].includes(e.kind) ? ' wide' : ''}`, href: e.href, title: tip(e) }, preview(e),
      h('span', { class: 'cap' }, h('span', { class: 'name' }, e.title), h('span', { class: 'when' }, when(e.at))));

    function wall(place, all) {
      const box = h('div', { class: 'wall' });
      inParts(box, all, `${place.href} cards`, CARDS, (e, i) => { const c = card(e, i); const end = box.querySelector(':scope > .more-end'); box.insertBefore(c, end); });
      return box;
    }

    // The list, a group for each of Today, Yesterday and Earlier. today: 'rows', 'cards', or 'both' (glass.css shows one, by the width)
    function rows(place, all, open = null, today = 'rows') {
      const box = h('div', { class: 'days' });
      let day = null, well = null, pics = null;
      inParts(box, all, `${place.href} rows`, FIRST, (e) => {
        const d = dayOf(e.at), end = box.querySelector(':scope > .more-end');
        if (d !== day) {
          day = d;
          const pictured = d === 'Today' && today !== 'rows';
          pics = pictured ? h('div', { class: `wall${today === 'both' ? ' one-only' : ''}` }) : null;
          well = pictured && today === 'cards' ? null : h('div', { class: `list${pictured ? ' two-only' : ''}` });
          for (const el of [h('h2', { class: 'day' }, d), pics, well]) if (el) box.insertBefore(el, end);
        }
        if (well) well.append(row(e, open, place));
        if (pics) pics.append(card(e, pics.children.length));
      }, all.findIndex((e) => e.key === open) + 11);
      return box;
    }

    // ---- over the list: the folders, and where one is among them -------------------------------------------------------------

    const dirsOf = (path) => (app.list(path) || { entries: [] }).entries.filter((e) => e.type === 'dir').sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }));
    let along = 0; // how far the row of folders was scrolled
    function chips(place) {
      const top = place.agents ? null : place.path.split('/')[0];
      const one = (to, name, on) => h('a', { class: 'chip', href: to.href, 'aria-current': on ? (place.href === to.href ? 'page' : 'true') : null }, name);
      const nav = h('nav', { class: 'chips', 'aria-label': 'Folders' }, one(ALL, 'All', top === ''), one(AGENTS, 'From agents', !!place.agents),
        dirsOf('').map((d) => one(folder(d.path), d.name, d.path === top)));
      nav.addEventListener('scroll', () => { if (nav.isConnected) along = nav.scrollLeft; }, { passive: true });
      nav.addEventListener('wheel', (ev) => { // a mouse has one wheel
        if (ev.deltaX || nav.scrollWidth <= nav.clientWidth) return;
        nav.scrollLeft += ev.deltaY;
        ev.preventDefault();
      }, { passive: false });
      return nav;
    }
    // as it was scrolled, but with the one chosen in sight. Needs the page
    function settle(root) {
      for (const nav of root.querySelectorAll('.chips')) {
        if (!nav.clientWidth) continue;
        nav.scrollLeft = along;
        const on = nav.querySelector('[aria-current]');
        if (!on) continue;
        const from = on.offsetLeft - nav.offsetLeft - 16, to = from + on.offsetWidth + 76; // the row fades out at its end
        if (from < nav.scrollLeft) nav.scrollLeft = from; else if (to > nav.scrollLeft + nav.clientWidth) nav.scrollLeft = to - nav.clientWidth;
      }
    }

    const subfolders = (place) => {
      const dirs = place.path ? dirsOf(place.path) : [];
      return dirs.length ? h('div', { class: 'list dirs' }, dirs.map((d) => {
        const n = under(d.path, app.list).length;
        return h('a', { class: 'row', href: folder(d.path).href }, h('span', { class: 'ftile folder' }, app.icon('folder')),
          h('span', { class: 'main' }, h('span', { class: 'name' }, d.name)), h('span', { class: 'when count' }, `${n} file${n === 1 ? '' : 's'}`), h('span', { class: 'chev', 'aria-hidden': 'true' }, '›'));
      })) : null;
    };

    // ---- the switch: Files and Schedule, the next timer counting down in it ----------------------------------------------------

    let files = ALL.href; // where Files goes: the page of it that was open last
    let side = 'files', entries = null;
    const sides = (cls = '') => dressSides(h('nav', { class: `sides ${cls}`, 'aria-label': 'Files or schedule' }, h('a', { 'data-side': 'files' }, 'Files'),
      h('a', { 'data-side': 'schedule' }, 'Schedule', h('span', { class: 'next', 'aria-hidden': 'true' }))));
    function dressSides(el) {
      const next = nextUp(entries);
      for (const a of el.querySelectorAll('a')) {
        const mine = a.dataset.side === side;
        a.setAttribute('href', a.dataset.side === 'files' ? files : '#/schedule');
        if (mine) a.setAttribute('aria-current', 'true'); else a.removeAttribute('aria-current');
        if (a.dataset.side !== 'schedule') continue;
        const box = a.querySelector('.next'), text = next ? app.leftText((next.due - Date.now()) / 1000) : '';
        if (box.textContent !== text) box.textContent = text;
        box.className = `next ${next ? next.kind : ''}`;
        const say = next ? `Schedule. Next: ${next.label || next.kind}, ${app.dueText(next.due)}` : 'Schedule';
        if (a.getAttribute('aria-label') !== say) a.setAttribute('aria-label', say);
      }
      return el;
    }
    const tick = () => document.querySelectorAll('.sides').forEach(dressSides);

    // ---- the top of the right panel while a file is open in it ------------------------------------------------------------------

    // back: {href, label}. name: for a file that doesn't say its own. wider: a page that can have the list's room too
    let whole = false;
    function paneBar(back, { name = '', wider = false } = {}) {
      const grow = wider ? h('button', { type: 'button', class: 'pane-btn', onclick: () => { whole = !whole; spread(); } }, h('span', { class: 'ico', html: WIDER })) : null;
      return h('div', { class: 'pane-bar' }, h('a', { class: 'backto', href: back.href }, h('span', { class: 'ico', html: LEFT }), back.label),
        name ? h('span', { class: 'pane-name' }, name) : null, grow);
    }
    function spread() {
      const split = document.querySelector('.app > .split'), btn = split && split.querySelector('.pane-btn');
      if (!split) return;
      split.classList.toggle('whole', whole && !!btn);
      if (btn) { btn.setAttribute('aria-pressed', String(whole)); btn.setAttribute('aria-label', 'Use the whole width'); btn.title = whole ? 'Show the list' : 'Use the whole width'; }
    }

    return { preview, row, rows, wall, chips, subfolders, settle, sides, tick, paneBar, spread,
      opened(now, href) { side = now; if (now === 'files' && href) files = href; tick(); },
      timers(list) { entries = list; tick(); },
      get next() { return nextUp(entries); },
      clear() { facts.clear(); drawnTo.clear(); files = ALL.href; } };
  };
})(typeof module !== 'undefined' ? module.exports : (window.artifacts = {}));
