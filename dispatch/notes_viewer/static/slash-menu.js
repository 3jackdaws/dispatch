/* The Agent page's text box: the menu of commands that "/" at its start opens, and the figure over it of how much of the
 * agent's context is used. The commands come from the server (/api/voice/slash: Dispatch's own, and the skills Claude Code
 * lists for the agent's folder); it also checks what is sent, so the menu only helps to type.
 * Picking a command writes it in the box and never sends it: a tap beside the one meant clears nothing. Loads in a page
 * (window.slashMenu) or in node for the tests (module.exports): what is offered needs no DOM.
 */
(function (exports) {
  'use strict';

  const KEEP_MS = 60_000; // the list is asked for again after this long

  // ---- what is offered ---------------------------------------------------------------------------------------

  // How well a command fits what is typed: its name, its start, another name's start, the start of a word in it; -1: not
  function fit(name, aliases, typed) {
    const n = name.toLowerCase();
    const t = typed.toLowerCase();
    if (n === t) return 0;
    if (n.startsWith(t)) return 1;
    if ((aliases || []).some((a) => a.toLowerCase().startsWith(t))) return 2;
    return n.split(/[-_:.]/).some((w) => w.startsWith(t)) ? 3 : -1;
  }

  // The rows for the text in the box: [{text (what picking it writes), label, hint, about, group, more (its choices come
  // next)}], best first in each group; null when the box has no command being typed (a path, a command with its text)
  function offers(commands, value) {
    const naming = /^\/([\w:.-]*)$/.exec(value);
    if (naming) {
      const found = commands.map((c, i) => ({ c, i, fit: fit(c.name, c.aliases, naming[1]) })).filter((x) => x.fit >= 0);
      const rank = (x) => (x.c.group === 'dispatch' ? 0 : 10) + (naming[1] ? x.fit : 0);
      return found.sort((a, b) => rank(a) - rank(b) || a.i - b.i).map(({ c }) => {
        const more = !!(c.choices && c.choices.length);
        return { text: `/${c.name}${more || c.hint || c.group !== 'dispatch' ? ' ' : ''}`, label: `/${c.name}`,
          hint: c.hint || '', about: c.about || '', group: c.group, more };
      });
    }
    const choosing = /^\/([\w:.-]+) +([\w.-]*)$/.exec(value);
    const c = choosing && commands.find((x) => x.name === choosing[1].toLowerCase());
    if (!c || !c.choices || !c.choices.length) return null;
    return c.choices.filter((x) => x.name.startsWith(choosing[2].toLowerCase()))
      .map((x) => ({ text: `/${c.name} ${x.name}`, label: x.name, hint: '', about: x.about || '', group: c.group, more: false }));
  }

  // Whether Enter sends the text as it is, rather than writing the row in: there is nothing left to pick
  const complete = (row, value) => !row || (!row.more && row.text.trim().toLowerCase() === value.trim().toLowerCase());

  // ---- the menu ----------------------------------------------------------------------------------------------

  // form has the text box, field; load(url) -> {commands, note}. on(url): there are commands here; off(): none.
  function attach(form, field, load) {
    const doc = form.ownerDocument;
    const el = (tag, cls, ...kids) => { const e = doc.createElement(tag); if (cls) e.className = cls; e.append(...kids); return e; };
    const list = el('div', 'slash-list');
    list.id = 'slash-list';
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', 'Commands');
    const word = el('p', 'slash-word'); // "Loading…", or why there is nothing to pick
    const box = el('div', 'slash-menu', list, word);
    box.hidden = true;
    const told = el('div', 'sr'); // read out: how many there are
    told.setAttribute('role', 'status');
    form.parentNode.append(box, told);
    field.setAttribute('aria-autocomplete', 'list');

    let url = null;
    let got = {}; // {url, at, commands, note, asking}
    let rows = [], at = 0;
    let shut = null; // the text it was closed on: it stays so until that changes (true, by Escape: until a new command is begun)

    function fetchList() {
      if (!url || (got.url === url && (got.asking || Date.now() - got.at < KEEP_MS))) return;
      const mine = got = { url, at: Date.now(), commands: got.url === url ? got.commands : null, note: null, asking: true };
      load(url).then((r) => { mine.commands = r.commands || []; mine.note = r.note || null; },
        (e) => { mine.note = `The commands can't be listed: ${e.message}`; mine.at = 0; })
        .then(() => { mine.asking = false; if (got === mine) sync(); });
    }

    function close() {
      box.hidden = true;
      rows = [];
      told.textContent = '';
      field.removeAttribute('aria-controls');
      field.removeAttribute('aria-activedescendant');
    }

    function mark(n, scroll = true) {
      at = n;
      [...list.querySelectorAll('[role="option"]')].forEach((o, i) => {
        o.setAttribute('aria-selected', String(i === at));
        if (i === at && scroll) o.scrollIntoView({ block: 'nearest' });
      });
      if (rows.length) field.setAttribute('aria-activedescendant', `slash-${at}`);
      else field.removeAttribute('aria-activedescendant');
    }

    // as high as there is room over the message box: the page is only what the keyboard leaves of it
    function place() {
      if (box.hidden) return;
      const top = window.visualViewport ? window.visualViewport.offsetTop : 0;
      box.style.maxHeight = `${Math.max(96, Math.min(380, form.parentNode.getBoundingClientRect().top - top - 16))}px`;
    }

    function sync() {
      const { value } = field;
      if (!value.startsWith('/') || value === '/' || (typeof shut === 'string' && shut !== value)) shut = null;
      const here = url && value.startsWith('/') && doc.activeElement === field && !field.disabled && !field.readOnly;
      if (!here || shut !== null) return close();
      fetchList();
      const found = offers(got.commands || [], value);
      if (!found || (!got.commands && !got.asking && !got.note)) return close();
      const before = rows[at] && rows[at].text;
      const same = JSON.stringify(found) === JSON.stringify(rows) && !box.hidden;
      rows = found;
      word.textContent = rows.length ? got.note || '' : got.commands ? (got.note || 'No command matches') : got.note || 'Loading the commands…';
      word.hidden = !word.textContent;
      if (!same) {
        const nodes = [];
        rows.forEach((r, i) => {
          if (!i || rows[i - 1].group !== r.group) {
            const name = r.group === 'dispatch' ? 'Dispatch' : 'Skills and commands';
            const group = el('div', 'slash-group');
            group.setAttribute('role', 'group');
            group.setAttribute('aria-label', name);
            const head = el('div', 'slash-head', name);
            head.setAttribute('aria-hidden', 'true');
            group.append(head);
            nodes.push(group);
          }
          const label = el('b', '', r.label);
          const o = el('div', 'slash-row', el('span', 'slash-name', label, ...(r.hint ? [' ', el('i', '', r.hint)] : [])), el('span', 'slash-about', r.about));
          o.id = `slash-${i}`;
          o.setAttribute('role', 'option');
          o.onclick = () => pick(i);
          o.onpointermove = (ev) => { if (ev.pointerType === 'mouse' && at !== i) mark(i, false); };
          nodes[nodes.length - 1].append(o);
        });
        list.replaceChildren(...nodes);
        list.hidden = !rows.length;
        told.textContent = rows.length ? `${rows.length} command${rows.length === 1 ? '' : 's'}` : word.textContent;
      }
      box.hidden = false;
      field.setAttribute('aria-controls', 'slash-list');
      place();
      mark(same ? Math.max(0, rows.findIndex((r) => r.text === before)) : 0, !same);
    }

    function pick(i) {
      const r = rows[i];
      if (!r) return;
      field.focus({ preventScroll: true });
      field.value = r.text;
      field.setSelectionRange(r.text.length, r.text.length);
      shut = r.more ? null : r.text;
      field.dispatchEvent(new Event('input', { bubbles: true })); // app.js fits the box and keeps the draft; sync, here
    }

    // before the text box's own keys (app.js), which send on Enter
    form.addEventListener('keydown', (ev) => {
      if (box.hidden || ev.target !== field || ev.isComposing || ev.ctrlKey || ev.metaKey || ev.altKey) return;
      const step = { ArrowDown: 1, ArrowUp: -1 }[ev.key];
      if (step && rows.length) mark((at + step + rows.length) % rows.length);
      else if (ev.key === 'Escape') { shut = true; close(); }
      else if (ev.key === 'Tab' && !ev.shiftKey && rows.length) pick(at);
      else if (ev.key === 'Enter' && !ev.shiftKey && !complete(rows[at], field.value)) pick(at);
      else return;
      ev.preventDefault();
      ev.stopPropagation();
    }, true);
    field.addEventListener('input', sync);
    field.addEventListener('focus', () => { fetchList(); sync(); }); // asked for ahead, so it is there with the first "/"
    field.addEventListener('blur', () => setTimeout(() => { if (doc.activeElement !== field) close(); }, 120));
    form.addEventListener('submit', () => { shut = field.value; close(); });
    box.addEventListener('mousedown', (ev) => ev.preventDefault()); // the text box keeps the focus, and the phone its keyboard
    window.addEventListener('resize', place);
    if (window.visualViewport) window.visualViewport.addEventListener('resize', place);

    return {
      on(to) { url = to; if (doc.activeElement === field) { fetchList(); sync(); } },
      off() { url = null; close(); },
    };
  }

  // ---- how much of the context is used ------------------------------------------------------------------------

  const count = (n) => (n < 1000 ? String(n) : n < 999_950 ? `${(n / 1000).toFixed(1).replace(/\.0$/, '')}k` : `${(n / 1e6).toFixed(2).replace(/\.?0+$/, '')}m`);
  const NEAR = 0.85; // of where Claude Code compacts by itself (or of the whole window)

  // {text, more (the numbers), near} of {tokens, model, window, compact_at} (agent_view.py, claude_info.py), or null: none
  function contextFacts(c) {
    if (!c) return null;
    if (c.tokens == null) return { text: 'Context compacted', more: 'counted again with the next reply', near: false };
    const { tokens, window: size } = c;
    if (!size) return { text: `Context ${count(tokens)}`, more: `${tokens.toLocaleString('en-US')} tokens`, near: false };
    const percent = (100 * tokens) / size;
    return {
      text: `Context ${percent > 0 && percent < 1 ? '<1' : Math.min(100, Math.round(percent))}%`,
      more: `${count(tokens)} of ${count(size)} tokens`,
      near: tokens >= NEAR * (c.compact_at || size),
    };
  }

  // the figure at the end of the status row: the numbers on hover, or in its place on a tap
  function contextUse(node) {
    let facts = null;
    let open = false;
    const draw = () => {
      node.hidden = !facts;
      if (!facts) { open = false; return; }
      node.textContent = open ? facts.more : facts.text;
      const said = `${facts.text}: ${facts.more}${facts.near ? '. Nearly full: /compact frees some' : ''}`;
      node.title = said;
      node.setAttribute('aria-label', said);
      node.classList.toggle('near', facts.near);
    };
    node.addEventListener('click', () => { open = !open; draw(); });
    return { show(c) { facts = contextFacts(c); draw(); } };
  }

  Object.assign(exports, { offers, complete, attach, contextFacts, contextUse });
})(typeof module !== 'undefined' ? module.exports : (window.slashMenu = {}));
