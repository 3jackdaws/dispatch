/* The files the agents work on, as the pages show them: the paths in a reply that open one, its pictures as small previews
 * its audio as players and its web pages as cards (in a conversation and a worker's transcript), the Files tab's "From agents" list, and one such file's
 * page. Which files there are is the server's say (agent_files.py): it answers with the paths of a conversation that may be
 * opened, as they are written in it, and any other path stays plain text.
 *   #/agent-files                      the list
 *   #/agent-files/<enc path>[?line=n]  one of them (the path from the home folder)
 * app.js makes one (create) with what it needs of the app. Loads in a page (window.agentFiles) or in node for the tests.
 */
(function (exports) {
  'use strict';

  const enc = encodeURIComponent;
  const plainRef = (s) => { let t = String(s || ''); try { t = decodeURIComponent(t); } catch (_) { /* as written */ } return t; };

  // Where a file opens: a note as any note, another one on its own page
  const hrefOf = (e) => `${e.note != null ? `#/view/${enc(e.note)}` : `#/agent-files/${enc(e.path)}`}${e.line ? `?line=${e.line}` : ''}`;

  // A text in pieces: strings, and {text, entry} for a path in it that opens. links: a Map, as written -> its entry
  const WORD = /[^\s<>()[\]{}"'“”‘’«»,;|`—–]+/g;
  function pieces(text, links) {
    const out = [];
    let at = 0;
    for (const m of text.matchAll(WORD)) {
      const word = m[0].replace(/[.:!?…]+$/, '');
      const entry = links.get(word);
      if (!entry) continue;
      if (m.index > at) out.push(text.slice(at, m.index));
      out.push({ text: word, entry });
      at = m.index + word.length;
    }
    if (at < text.length) out.push(text.slice(at));
    return out;
  }

  // Whether a link or a picture in a reply points at a file, not at a site or at a place in the text
  const isFileRef = (s) => /^file:/i.test(s || '') || (!!s && !/^([a-z][a-z0-9+.-]*:|\/\/|#)/i.test(s));

  const LANGS = { md: 'markdown', markdown: 'markdown', mdx: 'markdown', zsh: 'bash', bash: 'bash', sh: 'bash', kts: 'kotlin', plist: 'xml',
    svg: 'xml', html: 'xml', htm: 'xml', h: 'c', patch: 'diff', mjs: 'javascript', cjs: 'javascript', jsonl: 'json', cfg: 'ini', conf: 'ini' };
  const PLAIN = ['txt', 'log', 'csv', 'tsv', ''];
  function langOf(name) {
    if (/^makefile$/i.test(name)) return 'makefile';
    const ext = /\.([^.]+)$/.exec(name) ? RegExp.$1.toLowerCase() : '';
    return PLAIN.includes(ext) ? null : LANGS[ext] || ext;
  }

  // Which of a Markdown text's blocks line n (from 1) is in: tokens as marked's lexer has them, the spaces between left out
  function blockAt(tokens, n) {
    let line = 1, i = -1;
    for (const t of tokens) {
      if (t.type !== 'space' && t.type !== 'def') i += 1;
      line += (t.raw.match(/\n/g) || []).length;
      if (line > n) break;
    }
    return Math.max(0, i);
  }

  const clock = (s) => (Number.isFinite(s) ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}` : '');

  // Which web pages' cards have a live thumbnail, at most LIVE: the ones nearest to the screen. One is loaded within NEAR of it
  // (px), and let go beyond FAR. cards: [{gap: px off the screen (0: on it), mid: px from its middle, live}] -> those to have one
  const LIVE = 6, NEAR = 300, FAR = 1200;
  const toShow = (cards) => cards.filter((c) => c.gap <= (c.live ? FAR : NEAR))
    .sort((a, b) => a.gap - b.gap || a.mid - b.mid).slice(0, LIVE);

  Object.assign(exports, { hrefOf, pieces, isFileRef, langOf, blockAt, clock, toShow });
  if (typeof document === 'undefined') return;

  // app: {api, h, icon, dirQuery, fmtSize, fmtWhen, wide, glass, setChrome, enter, arrived, goBack, cameFrom, isBack, listRow,
  // moreMenu, sandbox, app (the page's element), current(id)}
  exports.create = (app) => {
    const { h } = app;
    const query = (params) => {
      const q = new URLSearchParams(app.dirQuery().slice(1));
      for (const [k, v] of Object.entries(params)) if (v != null) q.set(k, v);
      const s = q.toString();
      return s ? `?${s}` : '';
    };
    const rawUrl = (e, download) => (e.note != null
      ? `/api/raw?path=${enc(e.note)}${download ? '&download=1' : ''}`
      : `/api/agent-files/raw${query({ path: e.path, download: download ? 1 : null, v: download ? null : Math.round(e.mtime * 1000) })}`);

    // ---- one player for the whole app: one sound at a time, and a conversation drawn again doesn't stop it --------------

    const sound = new Audio();
    sound.preload = 'none';
    let playing = ''; // the address of what it has
    let failed = '';

    function dress(row) {
      const mine = row.dataset.sound === playing;
      const on = mine && !sound.paused;
      const [button, seek, time] = ['button', 'input', '.time'].map((s) => row.querySelector(s));
      button.classList.toggle('on', on);
      button.replaceChildren(app.icon(on ? 'stop' : 'play'));
      button.setAttribute('aria-label', `${on ? 'Pause' : 'Play'} ${row.dataset.name}`);
      const long = mine && Number.isFinite(sound.duration) ? sound.duration : 0;
      seek.disabled = !long;
      seek.max = long || 1;
      if (document.activeElement !== seek || !seek.matches(':active')) seek.value = mine ? sound.currentTime : 0;
      seek.style.setProperty('--at', long ? `${100 * sound.currentTime / long}%` : '0%');
      seek.setAttribute('aria-valuetext', clock(mine ? sound.currentTime : 0));
      time.textContent = failed === row.dataset.sound ? 'Can’t be played here' : long ? `${clock(sound.currentTime)} / ${clock(long)}` : row.dataset.size;
    }
    const dressAll = () => document.querySelectorAll('[data-sound]').forEach(dress);
    for (const ev of ['play', 'pause', 'timeupdate', 'durationchange', 'ended', 'seeked']) sound.addEventListener(ev, dressAll);
    sound.addEventListener('error', () => { if (playing) { failed = playing; dressAll(); } });
    window.addEventListener('hashchange', () => sound.pause()); // its player is gone with the page

    function player(e) {
      const src = rawUrl(e);
      const row = h('div', { class: 'sound', 'data-sound': src, 'data-name': e.name, 'data-size': app.fmtSize(e.size) },
        h('button', { type: 'button', onclick: () => {
          if (playing === src && !sound.paused) { sound.pause(); return; }
          if (playing !== src || failed === src) { playing = src; failed = ''; sound.src = src; }
          sound.play().catch((err) => { if (err.name !== 'AbortError') { failed = src; dressAll(); } });
          dressAll();
        } }),
        h('div', { class: 'sound-main' }, h('a', { class: 'sound-name', href: hrefOf(e) }, e.name),
          h('input', { type: 'range', min: '0', max: '1', step: 'any', value: '0', 'aria-label': `Place in ${e.name}`,
            oninput: (ev) => { if (playing === src && sound.duration) sound.currentTime = Number(ev.target.value); } })),
        h('span', { class: 'time' }));
      dress(row);
      return row;
    }

    // ---- pictures ------------------------------------------------------------------------------------------------------

    function thumb(e, alt) {
      const img = h('img', { class: 'thumb', alt: alt || e.name, title: e.name, loading: 'lazy', width: e.width, height: e.height,
        'data-opens': true, role: 'button', tabindex: '0', 'aria-haspopup': 'dialog', src: rawUrl(e) });
      const open = () => window.viewer.open(img, [...img.closest('.md').querySelectorAll('[data-opens]')]);
      img.addEventListener('click', open);
      img.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); open(); } });
      img.addEventListener('error', () => img.replaceWith(h('a', { class: 'thumb none', href: hrefOf(e) }, app.icon('image'), e.name)), { once: true });
      return img;
    }

    // ---- web pages: a card with a thumbnail, the page itself in a small, scaled-down frame ---------------------------------

    // It is as it opens, but for what it may do (thumbs.py): no script runs and nothing comes from another site. Nothing in it
    // can be touched or focused, and the card is one link. Its room is there before the thumbnail is
    const PATIENCE = 10_000; // ms a thumbnail may take
    const thumbUrl = (e) => `/api/agent-files/thumb${query({ ...(e.note != null ? { note: e.note } : { path: e.path }), v: Math.round(e.mtime * 1000) })}`;

    function pageCard(e, said) {
      const title = e.title || e.name;
      const own = said && ![title, e.name].includes(said) && !isPath(said, e) ? said : ''; // what the agent called it, if it is neither
      const shot = e.thumb ? h('span', { class: 'shot', 'data-thumb': thumbUrl(e) }, app.icon('file')) : null;
      const card = h('a', { class: 'page-card', href: hrefOf(e), title: `${e.folder}/${e.name}`,
        'aria-label': `Open the page ${title}${own ? `, ${own}` : ''}, in ${e.folder}` },
      shot, h('span', { class: 'page-title' }, title), h('span', { class: 'page-where' }, own ? `${own} · ${e.folder}` : e.folder));
      if (shot) for (const w of watchers) w.observe(shot);
      return card;
    }
    const isPath = (said, e) => said.replace(/(:\d[\d:-]*|#L\d.*)$/, '').endsWith(e.name);

    // the gap changed for one of them: all are looked at. (A list that scrolls hides its rows from a margin, so the places count)
    const watchers = [0, NEAR, FAR].map((m) => new IntersectionObserver(() => plan(), { rootMargin: `${m}px`, scrollMargin: `${m}px` }));
    let planned = 0;
    function plan() {
      if (planned) return;
      planned = requestAnimationFrame(() => {
        planned = 0;
        const all = [...document.querySelectorAll('.shot[data-thumb]')].map((el) => {
          const r = el.getBoundingClientRect();
          const off = (from, to, size) => Math.max(0, -to, from - size);
          return { el, live: !!el.dataset.live, gap: r.width ? Math.max(off(r.top, r.bottom, innerHeight), off(r.left, r.right, innerWidth)) : Infinity,
            mid: Math.abs((r.top + r.bottom) / 2 - innerHeight / 2) };
        });
        const wanted = new Set(toShow(all).map((c) => c.el));
        for (const { el, live } of all) {
          if (live && !wanted.has(el)) letGo(el);
          else if (!live && wanted.has(el)) load(el);
        }
      });
    }
    function letGo(el) {
      delete el.dataset.live;
      el.classList.remove('ready');
      const frame = el.querySelector('iframe');
      if (frame) frame.remove();
    }
    async function load(el) {
      const turn = el.dataset.live = String(Math.random()); // let go and loaded again meanwhile, it is another one
      const mine = () => el.isConnected && el.dataset.live === turn;
      const none = () => { if (mine()) { letGo(el); delete el.dataset.thumb; } }; // the card stays, without one
      try {
        await app.api(el.dataset.thumb, { method: 'HEAD', cache: 'no-store' }); // a frame doesn't say that it was refused
      } catch (_) { none(); return; }
      if (!mine()) return;
      const frame = h('iframe', { src: el.dataset.thumb, sandbox: '', inert: true, tabindex: '-1', 'aria-hidden': 'true', scrolling: 'no' });
      const late = setTimeout(none, PATIENCE);
      frame.addEventListener('load', () => { clearTimeout(late); if (mine()) el.classList.add('ready'); });
      el.append(frame);
    }

    // The file links that stand alone in a reply: a paragraph's line with nothing else on it, or a list of nothing but links.
    // pages: the links to web pages (a Map). -> [{a, top, clear}]: a link, its block, and what takes the link away
    const bare = (nodes) => nodes.every((n) => (n.nodeType === 3 ? !/[^\s.,;:·•|–—-]/.test(n.data) : n.nodeName === 'BR' || isLink(n)));
    const isLink = (n) => n.nodeType === 1 && ((n.nodeName === 'A' && n.classList.contains('file-link'))
      || (/^(STRONG|EM)$/.test(n.nodeName) && n.childNodes.length === 1 && isLink(n.firstChild)));
    function alone(body, pages) {
      const found = [];
      const take = (nodes, top, clear) => {
        for (const n of nodes) if (n.nodeType === 1 && isLink(n)) found.push({ a: n.nodeName === 'A' ? n : n.querySelector('a'), top, clear: () => { n.remove(); clear(); } });
      };
      for (const top of [...body.children]) {
        if (top.nodeName === 'P') {
          const lines = [[]];
          for (const n of [...top.childNodes]) {
            if (n.nodeType === 3) {
              for (let t = n, at; ; t = t.splitText(at + 1)) {
                at = t.data.indexOf('\n');
                lines[lines.length - 1].push(t);
                if (at < 0) break;
                lines.push([]);
                if (at + 1 >= t.data.length) break;
              }
            } else if (n.nodeName === 'BR') lines.push([]);
            else lines[lines.length - 1].push(n);
          }
          let part = top; // the paragraph is cut after a line that becomes cards, so they stay between what is said around them
          lines.forEach((line, i) => {
            const here = part;
            if (!bare(line) || !line.some((n) => n.nodeType === 1 && pages.has(n.nodeName === 'A' ? n : n.querySelector('a')))) return;
            const rest = lines.slice(i + 1).flat();
            if (rest.some((n) => n.textContent.trim())) {
              part = document.createElement('p');
              part.append(...rest);
              here.after(part);
            }
            take(line, here, () => { if (!line.some((n) => n.nodeType === 1 && n.parentNode)) line.forEach((n) => n.remove()); if (!here.textContent.trim()) here.remove(); });
          });
        } else if (/^[UO]L$/.test(top.nodeName)) {
          const items = [...top.children].map((li) => {
            const inner = li.children.length === 1 && li.firstElementChild.nodeName === 'P' ? li.firstElementChild : li;
            return { li, nodes: [...inner.childNodes] };
          });
          if (!items.every(({ nodes }) => bare(nodes) || (nodes.some((n) => n.nodeName === 'A') && nodes.every((n) => n.nodeName === 'A' || (n.nodeType === 3 && !n.data.trim()))))) continue;
          for (const { li, nodes } of items) take(nodes, top, () => { if (!li.querySelector('a')) li.remove(); if (!top.children.length) top.remove(); });
        }
      }
      return found;
    }

    // Puts nodes in box as they are now, but leaves the cards that are the same in their place, with what is around them: a frame
    // that is taken out of the page and put back loads anew, and a conversation is drawn again each time something is said
    const drawnAs = new WeakMap(); // an element with a card in it (or a card) -> how it was drawn
    const hasCard = (n) => n.nodeType === 1 && (n.classList.contains('page-card') || !!n.querySelector('.page-card'));
    const note = (n) => { if (hasCard(n)) { drawnAs.set(n, n.outerHTML); for (const k of n.children) note(k); } };
    function redraw(box, nodes) {
      const old = [...box.children].filter((n) => drawnAs.has(n));
      const out = nodes.map((n) => {
        if (!hasCard(n)) return n;
        const html = n.outerHTML;
        let i = old.findIndex((o) => drawnAs.get(o) === html);
        if (i < 0 && !n.classList.contains('page-card')) { // more was said in it, say: the same first card, other things around it
          const first = n.querySelector('.page-card').outerHTML;
          i = old.findIndex((o) => o.className === n.className && o.nodeName === n.nodeName && !o.classList.contains('page-card')
            && drawnAs.get(o.querySelector('.page-card')) === first);
          if (i >= 0) { redraw(old[i], [...n.childNodes]); drawnAs.set(old[i], html); }
        }
        if (i < 0) { note(n); return n; }
        return old.splice(0, i + 1)[i];
      });
      const stay = new Set(out);
      for (const n of [...box.childNodes]) if (!stay.has(n)) n.remove();
      let at = box.firstChild;
      for (const n of out) { if (n === at) at = at.nextSibling; else box.insertBefore(n, at); }
      plan();
    }

    // ---- a reply -------------------------------------------------------------------------------------------------------

    const fileLink = (e, ...kids) => h('a', { class: 'file-link', href: hrefOf(e), title: e.name }, ...kids);

    // An agent's Markdown (and a Markdown file's from outside the notes folder, whose own links and pictures lead nowhere here):
    // the paths that open are links, the pictures and audio among them are shown after the paragraph (or
    // list) that names them, each once, and those of paragraphs in a row together. A web page whose link stands alone is a card
    // there instead of the link; one named in a sentence stays a link. A link to a site opens outside the app
    function markdown(text, links = new Map()) {
      const refs = []; // the files that links and pictures point at: DOMPurify would drop a file: address
      const html = DOMPurify.sanitize(marked.parse(text, { gfm: true, breaks: false, walkTokens: (t) => {
        if ((t.type === 'link' || t.type === 'image') && isFileRef(t.href)) t.href = `#agent-ref-${refs.push(t.href) - 1}`;
      } }));
      const inert = document.createElement('template'); // nothing in it loads
      inert.innerHTML = html;
      const body = inert.content;
      const entryOf = (at) => {
        const m = /^#agent-ref-(\d+)$/.exec(at || '');
        const ref = m && refs[Number(m[1])];
        return ref ? { ref, entry: links.get(plainRef(ref)) } : null;
      };
      const pages = new Map(); // a web page's link -> its entry
      const shown = new Set(), rows = new Map(); // a block of the reply -> what is shown after it
      const topOf = (el) => { let n = el; while (n.parentNode !== body) n = n.parentNode; return n; };
      const show = (el, e, alt) => {
        const key = e.note != null ? `n ${e.note}` : e.path;
        if (!['image', 'audio'].includes(e.kind) || shown.has(key)) return;
        shown.add(key);
        const top = topOf(el);
        rows.set(top, [...(rows.get(top) || []), { e, alt }]);
      };
      const noted = (a, e) => { if (e.kind === 'html') pages.set(a, e); return a; };
      const gone = []; // paragraphs that were a picture and nothing else
      const walk = (node) => {
        for (const el of [...node.childNodes]) {
          if (el.nodeType === 3) {
            const parts = pieces(el.data, links);
            if (!parts.some((p) => p.entry)) continue;
            for (const p of parts) if (p.entry) show(el, p.entry);
            el.replaceWith(...parts.map((p) => (p.entry ? noted(fileLink(p.entry, p.text), p.entry) : p)));
          } else if (el.nodeName === 'IMG') {
            const found = entryOf(el.getAttribute('src'));
            if (!found) continue;
            const { entry, ref } = found, holder = el.parentNode;
            if (entry && entry.kind === 'image') { show(el, entry, el.alt); el.remove(); gone.push(holder); }
            else el.replaceWith(entry ? fileLink(entry, el.alt || entry.name) : [el.alt, plainRef(ref)].filter(Boolean).join(': '));
          } else if (el.nodeName === 'A') {
            const found = entryOf(el.getAttribute('href'));
            if (!found && /^#(?!\/)/.test(el.getAttribute('href') || '')) { el.replaceWith(...el.childNodes); continue; } // a place in the text
            if (!found) { el.setAttribute('target', '_blank'); el.setAttribute('rel', 'noopener noreferrer'); walk1(el); continue; }
            if (!found.entry) { walk1(el); el.replaceWith(...el.childNodes); continue; }
            show(el, found.entry);
            walk1(el);
            el.setAttribute('href', hrefOf(found.entry));
            el.className = 'file-link';
            noted(el, found.entry);
          } else if (el.nodeName === 'CODE') {
            const entry = links.get(el.textContent.trim());
            if (!entry) continue;
            show(el, entry);
            const a = noted(fileLink(entry), entry);
            el.replaceWith(a);
            a.append(el);
          } else if (el.nodeName !== 'PRE') walk(el);
        }
      };
      const walk1 = (a) => { // in a link only its pictures count
        for (const img of a.querySelectorAll('img')) {
          const found = entryOf(img.getAttribute('src'));
          if (found) img.replaceWith(img.alt || plainRef(found.ref));
        }
      };
      walk(body);
      for (const { a, top, clear } of pages.size ? alone(body, pages) : []) {
        const e = pages.get(a), key = e && hrefOf({ ...e, line: null });
        if (!e || shown.has(key)) continue;
        shown.add(key);
        rows.set(top, [...(rows.get(top) || []), { e, card: pageCard(e, a.textContent.trim()), clear }]);
      }
      for (const [top, found] of rows) {
        const pics = found.filter((x) => x.e.kind === 'image').map((x) => thumb(x.e, x.alt));
        const box = h('div', { class: 'reply-media' }, pics.length ? h('div', { class: 'thumbs' }, pics) : null,
          found.some((x) => x.card) ? h('div', { class: 'cards' }, found.map((x) => x.card)) : null,
          found.filter((x) => x.e.kind === 'audio').map((x) => player(x.e)));
        top.after(box);
        for (const x of found) if (x.clear) x.clear();
      }
      for (const p of gone) if (p.parentNode && !p.textContent.trim() && !p.children.length) p.remove();
      for (const box of [...body.querySelectorAll('.reply-media')]) { // pictures (and cards) in paragraphs of their own are one row
        let to = box.previousSibling;
        while (to && to.nodeType === 3 && !to.data.trim()) to = to.previousSibling;
        if (!to || to.nodeType !== 1 || !to.classList.contains('reply-media')) continue;
        for (const kind of ['.cards', '.thumbs']) {
          const [mine, theirs] = [box, to].map((b) => b.querySelector(kind));
          if (mine && theirs) theirs.append(...mine.children);
          else if (mine) to.prepend(mine);
        }
        to.append(...box.querySelectorAll('.sound'));
        box.remove();
      }
      const md = h('div', { class: 'md' });
      md.append(body);
      for (const el of md.querySelectorAll('pre code')) { try { hljs.highlightElement(el); } catch (_) { /* plain */ } }
      return md;
    }

    // ---- the paths of a conversation that open, as the server last said ----------------------------------------------------

    const talks = new Map(); // the question -> {links, key, seen}
    function talk(params = {}) {
      const url = `/api/agent-files/links${query(params)}`;
      if (!talks.has(url)) talks.set(url, { links: new Map(), key: '{}', seen: null });
      const t = talks.get(url);
      return {
        markdown: (text) => markdown(text, t.links),
        // data: the conversation as it is now; asked only when it is another one -> whether other paths open than before
        async update(data) {
          if (!data || t.seen === data) return false;
          const late = new Promise((done) => { setTimeout(done, 1500, null); }); // the words don't wait for long
          const ask = app.api(url, { cache: 'no-store' }).then((r) => r.json()).then(({ links }) => {
            t.seen = data;
            const key = JSON.stringify(links);
            if (key === t.key) return false;
            t.key = key;
            t.links = new Map(Object.entries(links));
            return true;
          });
          ask.catch(() => { /* asked again with the next change */ });
          return !!await Promise.race([ask, late]).catch(() => false);
        },
      };
    }

    // ---- text and code, at a line ------------------------------------------------------------------------------------------

    const COLOUR_MAX = 300_000; // characters: a longer text is shown plain
    function codeView(text, name) {
      const lang = langOf(name);
      const pre = h('pre', { class: 'text-view' });
      if (lang && text.length < COLOUR_MAX && hljs.getLanguage(lang)) {
        try {
          pre.append(h('code', { class: 'hljs', html: hljs.highlight(text, { language: lang, ignoreIllegals: true }).value }));
          return pre;
        } catch (_) { /* plain */ }
      }
      pre.append(text);
      return pre;
    }

    // Brings line n of a text to the middle of the screen, and marks it
    function lineInCode(pre, text, n) {
      let from = 0;
      for (let i = 1; i < n; i++) {
        const next = text.indexOf('\n', from);
        if (next < 0) break; // the file is shorter now: its last line
        from = next + 1;
      }
      const end = text.indexOf('\n', from) < 0 ? text.length : text.indexOf('\n', from);
      const place = (at) => {
        const walk = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT);
        let left = at, node = null, last = null;
        while ((node = walk.nextNode())) { if (left <= node.length) return [node, left]; left -= node.length; last = node; }
        return last ? [last, last.length] : [pre, 0];
      };
      const range = document.createRange();
      range.setStart(...place(Math.min(from, text.length)));
      range.setEnd(...place(end));
      const mark = h('div', { class: 'line-mark', 'aria-hidden': 'true' });
      pre.append(mark);
      const put = () => {
        // the last of its boxes begins at the line's own row: a range that starts at a row's end has a box there too
        const boxes = [...range.getClientRects()], box = pre.getBoundingClientRect();
        const high = parseFloat(getComputedStyle(pre).lineHeight) || 20;
        const bottom = boxes.length ? Math.max(...boxes.map((r) => r.bottom)) : range.getBoundingClientRect().bottom;
        const full = boxes.filter((r) => r.width > 0);
        const top = full.length ? Math.min(...full.map((r) => r.top)) : bottom - high;
        mark.style.top = `${top - box.top - 2}px`;
        mark.style.height = `${Math.max(high, bottom - top + 4)}px`;
      };
      put();
      new ResizeObserver(put).observe(pre);
      mark.scrollIntoView({ block: 'center' });
    }

    // Shows line n of the file on screen: of a text, or the block of a Markdown page it is in
    function toLine(text, n) {
      const pre = app.app.querySelector('.text-view');
      if (pre) { lineInCode(pre, text, n); return; }
      const md = app.app.querySelector('.reader .md');
      if (!md) return;
      const el = md.children[Math.min(blockAt(marked.lexer(text), n), md.children.length - 1)];
      if (!el) return;
      el.classList.add('line-here');
      el.scrollIntoView({ block: 'center' });
    }

    // ---- the list -----------------------------------------------------------------------------------------------------------

    const LIST = '#/agent-files';
    let listed = null; // as last read, to draw at once

    // The way in, over the notes folder's own list
    const door = () => h('div', { class: 'list door' }, h('a', { class: 'row', href: LIST },
      h('span', { class: 'ftile agents' }, app.icon('agent')),
      h('span', { class: 'main' }, h('div', { class: 'name' }, 'From agents'),
        h('div', { class: 'meta' }, 'Files your agents made, changed or named')),
      h('span', { class: 'chev' }, '›')));

    const by = (e) => (e.from.kind === 'worker' ? `Worker: ${e.from.name}` : `Agent: ${e.from.name}`);
    const rowsOf = (files, open) => (files.length
      ? h('div', { class: 'list', 'data-agent-rows': true }, files.map((e) => app.listRow(e, {
        href: hrefOf(e), on: open != null && e.path === open, name: e.name, tip: by(e),
        lines: [`${e.folder} · ${app.fmtWhen(e.at)}`, by(e)] })))
      : h('p', { class: 'muted' }, 'Nothing here yet: files your agents and their workers make, change or name show here.'));
    const trail = (last) => h('nav', { class: 'crumbs', 'aria-label': 'Folders' }, h('a', { href: '#/files/' }, 'Notes'),
      h('span', { class: 'sep' }, app.icon('right')), h(last ? 'b' : 'a', last ? { 'aria-current': 'page' } : { href: LIST }, 'From agents'));
    const about = (data) => (data.outside ? null
      : h('p', { class: 'muted small lede' }, 'Only files in the notes folder: the others open only on the Mac itself, as set there.'));
    const column = (data, open) => h('aside', { class: 'fcol', 'data-dir': ' agents' }, trail(true), about(data), rowsOf(data.files, open));

    async function ask() {
      const url = `/api/agent-files${query({})}`;
      const data = await (await app.api(url, { cache: 'no-store' })).json();
      listed = { url, data };
      return data;
    }
    const kept = () => (listed && listed.url === `/api/agent-files${query({})}` ? listed.data : null);

    async function renderList(id) {
      app.setChrome({ title: 'From agents', back: '#/files/', tab: 'files' });
      let on = null;
      const show = (data) => {
        if (!app.current(id) || JSON.stringify(data) === on) return null;
        const first = !on;
        on = JSON.stringify(data);
        if (!first) { app.app.querySelector('.fcol, .column').replaceChildren(trail(true), ...[about(data), rowsOf(data.files)].filter(Boolean)); return null; }
        return app.enter(() => {
          app.app.replaceChildren(app.glass.on
            ? h('div', { class: 'split at-list' }, column(data), h('div', { class: 'preview none' }, h('p', null, 'Pick a file.')))
            : h('div', { class: 'column' }, trail(true), about(data), rowsOf(data.files)));
          app.arrived();
        });
      };
      if (kept()) await show(kept());
      await show(await ask());
    }

    // ---- one file ------------------------------------------------------------------------------------------------------------

    const TEXT_LIMIT = 2_000_000; // bytes shown as text, as for a note
    const mdPlace = (e) => h('div', { class: 'file-path' }, h('span', null, `${e.folder}/${e.name}`),
      h('span', null, `Edited ${app.fmtWhen(e.mtime)} · ${app.fmtSize(e.size)}`));

    async function renderFile(path, line, id) {
      const name = path.split('/').pop();
      const back = app.cameFrom() || LIST;
      app.setChrome({ title: name, back, tab: 'files' });
      const beside = app.glass.on || app.wide.matches;
      let e = null, text = null, said = '';
      const list = beside ? (kept() ? Promise.resolve(kept()) : ask()).catch(() => ({ files: [], outside: true })) : null;
      try {
        e = await (await app.api(`/api/agent-files/info${query({ path })}`, { cache: 'no-store' })).json();
        if (['markdown', 'text'].includes(e.kind) && e.size <= TEXT_LIMIT) text = await (await app.api(rawUrl(e))).text();
      } catch (err) {
        if (err.status === 401) throw err;
        said = err.message;
      }
      const data = await list;
      if (!app.current(id)) return;
      if (e) {
        const links = [h('a', { class: 'btn', href: rawUrl(e), target: '_blank', rel: 'noopener' }, 'Raw'),
          h('a', { class: 'btn', href: rawUrl(e, true) }, 'Download')];
        app.setChrome({ title: name, back, tab: 'files', actions: app.glass.on ? [app.moreMenu(links)] : links });
      }
      const full = !!e && !said && ['html', 'pdf'].includes(e.kind);
      const view = () => {
        if (said) return h('div', { class: 'center' }, h('p', null, said));
        if (e.kind === 'html') return h('iframe', { class: 'fill', src: rawUrl(e), title: name, sandbox: app.sandbox });
        if (e.kind === 'pdf') return h('iframe', { class: 'fill', src: rawUrl(e), title: name });
        if (e.kind === 'image') return h('div', { class: 'column' }, mdPlace(e), h('div', { class: 'md' }, bigPicture(e)));
        if (e.kind === 'audio') return h('div', { class: 'column' }, mdPlace(e), player(e));
        if (text === null) {
          return h('div', { class: 'center' }, h('p', null, 'This file is too large to show here.'),
            h('a', { class: 'btn primary', href: rawUrl(e, true) }, `Download ${app.fmtSize(e.size)}`));
        }
        if (e.kind === 'markdown') return h('div', { class: 'column reader' }, mdPlace(e), markdown(text));
        return h('div', { class: 'code-page' }, mdPlace(e), codeView(text, name));
      };
      await app.enter(() => {
        const shown = view();
        if (full || !beside) app.app.replaceChildren(shown);
        else if (app.glass.on) {
          app.app.replaceChildren(h('div', { class: 'split at-note' },
            h('div', { class: 'side-head in' }, h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Back', onclick: () => app.goBack(back) }, '‹'),
              h('h1', null, 'From agents')), column(data, path), h('div', { class: 'preview' }, shown)));
        } else app.app.replaceChildren(h('div', { class: 'split' }, column(data, path), h('div', { class: 'preview' }, shown)));
        app.arrived();
        const on = app.app.querySelector('.fcol .row.on');
        if (on) on.scrollIntoView({ block: 'nearest' });
        if (line && text !== null && !app.isBack()) toLine(text, line);
      }, full);
    }

    // A picture on its own page: a tap opens it full screen
    function bigPicture(e) {
      const img = thumb(e);
      img.className = 'image-view';
      return img;
    }

    return { talk, redraw, codeView, toLine, door, player,
      clear() { listed = null; talks.clear(); },
      render: (path, line, id) => (path ? renderFile(path, line, id) : renderList(id)) };
  };
})(typeof module !== 'undefined' ? module.exports : (window.agentFiles = {}));
