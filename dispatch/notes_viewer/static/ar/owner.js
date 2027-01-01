// The owner's side of the camera page: setting up codes and panels, what guests may do, and notes. The guest site doesn't serve this
// file, and the server refuses all of it there.
(() => {
  const { ask, toast, h, icon, hooks, look, details, automatic, tiled, popups } = window.AR;
  const $ = (id) => document.getElementById(id);
  const fail = (err) => toast(err.status ? err.message : 'The Mac can’t be reached. Try again.');
  const TYPES = { home: 'Home devices', printer: '3D printer', server: 'Server', mac: 'This Mac', note: 'A note' };
  const ACCESS = { hidden: 'Hidden', view: 'Can look', control: 'Can control' };
  const CONTROLS = { power: 'On and off', brightness: 'Brightness', tone: 'White tone', color: 'Color', start: 'Start', dock: 'Send to dock', play: 'Play and pause', volume: 'Volume' };
  const enc = encodeURIComponent;

  // ---- on a panel

  hooks.head.push((p, v) => h('button', { type: 'button', class: 'icon', 'aria-label': 'Set up this panel', onclick: () => edit({ id: v.panel }) }, icon('gear')));
  hooks.note = (note) => {
    const box = h('div', { class: 'note' });
    if (note.markdown) { // no links, pictures or styles: text with its headings and lists
      box.append(DOMPurify.sanitize(marked.parse(note.text), { ALLOWED_TAGS: ['h1', 'h2', 'h3', 'h4', 'p', 'ul', 'ol', 'li', 'b', 'strong', 'i', 'em', 'code', 'pre', 'blockquote', 'br', 'hr', 'del', 'table', 'thead', 'tbody', 'tr', 'th', 'td'], ALLOWED_ATTR: [], RETURN_DOM_FRAGMENT: true }));
    } else box.append(h('pre', {}, note.text));
    return h('div', {}, box, note.cut && h('p', { class: 'quiet' }, 'Only the start is shown.'), h('div', { class: 'row' }, h('a', { class: 'pill', href: `/#/view/${enc(note.path)}` }, 'Open the note')));
  };
  // A lock: locking is one tap, and unlocking a question and then a second tap, which the server asks for as well. What it says is the lock's own state
  // from Home Assistant, never what was asked for, and nothing is tried a second time
  const TAP = 600; // ms after the panel or the question came up in which a tap isn't meant for what is there now
  const TURNED = 20e3; // ms for the lock to say that it has turned
  const SAYS = { lock: 'locked', unlock: 'unlocked' };
  hooks.lock = (p, it) => {
    const now = performance.now(), mine = p.lock?.key === it.key && p.lock.at > p.opened ? p.lock : null, // opened anew, it starts anew
       name = `the ${(it.name || p.view.title).toLowerCase()}`, fresh = p.view.state === 'ok';
    const say = (lock) => { p.held = 0; p.lock = lock && { key: it.key, at: performance.now(), ...lock }; p.redraw(); };
    const later = (lock, ms) => setTimeout(() => { if (p.lock === lock) p.redraw(); }, ms + 50);
    const button = (text, go, props = {}) => {
      let from = null;
      return h('button', { type: 'button', ...props, onpointerdown: (ev) => { from = [ev.clientX, ev.clientY]; }, onclick: (ev) => {
        const keys = ev.detail === 0, still = from && Math.hypot(ev.clientX - from[0], ev.clientY - from[1]) < 10; // not the end of a drag
        from = null;
        if ((keys || still) && performance.now() - Math.max(p.opened || 0, p.lock?.since || 0) > TAP) go();
      } }, text);
    };
    const send = async (action, more = {}) => {
      say({ busy: action });
      try {
        await ask('/act', { tag: p.key, item: it.key, action, ...more });
        say({ sent: action, until: performance.now() + TURNED });
        later(p.lock, TURNED);
      } catch (err) { say({ bad: err.status ? err.message : `No answer about the ${action}. Look at the lock before you try again.` }); }
      look();
    };
    const first = async () => {
      say({ busy: 'ask' });
      const from = performance.now();
      try {
        const { confirm, seconds } = await ask('/unlock', { tag: p.key, item: it.key });
        say({ confirm, since: performance.now(), until: from + seconds * 1000 });
        later(p.lock, p.lock.until - performance.now());
      } catch (err) { say({ bad: err.status ? err.message : 'The Mac can’t be reached. Nothing was unlocked.' }); }
    };
    if (mine?.confirm && now < mine.until) { // what is under the finger that asked is Cancel
      return [h('p', { role: 'alert', class: 'ask' }, `Unlock ${name}?`), h('div', { class: 'row' }, button('Cancel', () => say(null)), button('Yes, unlock', () => send('unlock', { confirm: mine.confirm }), { class: 'danger' }))];
    }
    const done = mine?.sent && it.state === SAYS[mine.sent], waits = mine?.sent && !done && it.state !== 'jammed' && now < mine.until;
    const busy = !!mine?.busy || waits || it.state === 'locking' || it.state === 'unlocking';
    if (done) p.lock = null; // what becomes of it later is another matter
    const text = mine?.bad ? mine.bad : mine?.confirm ? 'Not confirmed in time. Nothing was unlocked.' : mine?.busy && mine.busy !== 'ask' ? `Asking Home Assistant to ${mine.busy}…`
      : mine?.sent && it.state === 'jammed' ? 'The lock says that it is jammed.' : mine?.sent && !done ? (waits ? 'Sent. Waiting for the lock…' : `The lock hasn’t said that it is ${SAYS[mine.sent]}. Look at it before you try again.`) : '';
    const wrong = mine?.bad || (mine?.sent && it.state === 'jammed') || (mine?.sent && !done && now >= mine.until);
    return [h('div', { class: 'row' }, button('Unlock', first, { disabled: busy || !fresh || !['locked', 'jammed'].includes(it.state) }), button('Lock', () => send('lock'), { class: 'primary', disabled: busy || !fresh || !['unlocked', 'jammed', 'open'].includes(it.state) })),
      text && h('p', { class: `said${wrong ? ' error' : ''}`, role: wrong ? 'alert' : 'status' }, text)];
  };
  hooks.unset = (p, v) => [
    h('p', { class: 'quiet' }, v.off ? 'This code is switched off, for guests too.' : 'Nothing is set up for this code yet.'),
    h('div', { class: 'row' }, h('button', { type: 'button', class: 'primary', onclick: () => (v.off ? change('/tag', { id: p.key, on: true }) : assign(p.key)) }, v.off ? 'Switch it on' : 'Set it up')),
  ];

  async function change(path, body) {
    try { const out = await ask(path, body); look(); return out; } catch (err) { fail(err); return null; }
  }

  // ---- how the camera's frames come, to the site's log when it starts or is turned: numbers and names, never a picture

  hooks.camera = (why) => { ask('/camera', { ...details(), why }).catch(() => {}); };

  // ---- dialogs

  const box = h('dialog', { id: 'sheet' });
  document.body.append(box);
  box.addEventListener('close', look);
  function show(title, ...kids) {
    box.replaceChildren(h('header', {}, h('h2', {}, title), h('button', { type: 'button', class: 'icon', 'aria-label': 'Close', onclick: () => box.close() }, '✕')), ...kids.flat().filter(Boolean));
    if (!box.open) box.showModal();
    box.scrollTop = 0;
  }
  async function setup() {
    try { return await ask('/setup'); } catch (err) { fail(err); return null; }
  }
  const toggle = (on, label, act) => {
    const b = h('button', { type: 'button', class: 'switch', role: 'switch', 'aria-checked': String(on), 'aria-label': label }, h('i'));
    b.addEventListener('click', async () => {
      b.disabled = true;
      if (await act(b.getAttribute('aria-checked') !== 'true')) b.setAttribute('aria-checked', String(b.getAttribute('aria-checked') !== 'true'));
      b.disabled = false;
    });
    return b;
  };

  async function manage() {
    const s = await setup();
    if (!s) return;
    const g = s.guest;
    const list = Object.entries(s.panels).map(([id, p]) => {
      const r = p.roles.guest;
      return h('section', { class: 'entry' },
        h('div', { class: 'line' }, h('b', {}, p.title), h('button', { type: 'button', onclick: () => edit({ id }) }, 'Change')),
        h('p', { class: 'quiet' }, `${TYPES[p.type]}. Guests: ${ACCESS[r.access].toLowerCase()}${r.controls.length ? ` (${r.controls.map((c) => CONTROLS[c].toLowerCase()).join(', ')})` : ''}`),
        Object.entries(s.tags).filter(([, t]) => t.panel === id).map(([tid, t]) => code(tid, t)),
        h('button', { type: 'button', class: 'small', onclick: async () => { if (await change('/tag/new', { panel: id })) manage(); } }, 'New code'));
    });
    const loose = Object.entries(s.tags).filter(([, t]) => !s.panels[t.panel]);
    show('Codes and panels',
      h('section', { class: 'entry' },
        h('div', { class: 'line' }, h('b', {}, 'Guest site'), toggle(g.on, 'Guest site', async (on) => { const out = await change('/guest', { on }); if (out) manage(); return !!out; })),
        g.warning && h('p', { class: 'said error' }, g.warning),
        h('p', { class: 'quiet' }, g.running ? `On, at ${g.address}, for phones on the home Wi-Fi.` : g.on ? `Not running. ${g.why}` : `Off. ${g.why || 'Anyone on the home Wi-Fi can use it when it is on.'}`)),
      list, loose.length ? h('section', { class: 'entry' }, h('b', {}, 'Codes with nothing on them'), loose.map(([tid, t]) => code(tid, t))) : null,
      h('div', { class: 'row' }, h('button', { type: 'button', class: 'primary', onclick: () => edit({}) }, 'New panel'), h('a', { class: 'pill', href: '/ar/tags' }, 'Print the codes')),
      h('section', { class: 'entry' }, h('div', { class: 'line' }, h('b', {}, 'New panels by the codes'), toggle(tiled, 'New panels by the codes', async (on) => { popups(on); return true; })), h('p', { class: 'quiet' }, 'On trial. Off: the cards from before, on this phone.')),
      h('details', { class: 'entry' }, h('summary', {}, 'Camera details'),
        h('div', { class: 'line' }, h('span', { class: 'name' }, `Picture’s turn: ${{ guess: 'automatic, no code read yet', code: 'automatic, read from a code', chosen: 'chosen with the arrow' }[details().turnBy]}`),
          h('button', { type: 'button', class: 'small', onclick: () => { automatic(); manage(); } }, 'Automatic')),
        ...Object.entries(details()).map(([k, v]) => h('div', { class: 'line fact' }, h('span', { class: 'name' }, k), h('span', { class: 'word' }, String(v))))));
  }
  function code(id, t) {
    const ask1 = h('button', { type: 'button', class: 'small', onclick: async () => {
      if (ask1.dataset.sure) { if (await change('/tag/replace', { id })) manage(); return; }
      ask1.dataset.sure = '1';
      ask1.textContent = 'The printed code stops working. Replace?';
    } }, 'Replace');
    return h('div', { class: 'line code' }, h('code', {}, id), h('a', { class: 'only', href: `/ar/tags?only=${id}` }, 'Print'), ask1, toggle(t.on === true, `Code ${id}`, (on) => change('/tag', { id, on })));
  }

  // a code with nothing on it: an existing panel, or a new one
  async function assign(tag) {
    const s = await setup();
    if (!s) return;
    show('What should this code show?',
      Object.entries(s.panels).map(([id, p]) => h('button', { type: 'button', class: 'choice', onclick: async () => { if (await change('/tag', { id: tag, panel: id, on: true })) box.close(); } }, p.title, h('small', {}, TYPES[p.type]))),
      h('div', { class: 'row' }, h('button', { type: 'button', class: 'primary', onclick: () => edit({ tag }) }, 'A new panel')));
  }

  async function edit({ id, tag }) {
    const [s, c] = await Promise.all([setup(), ask('/choices').catch(() => ({ entities: null, notes: [] }))]);
    if (!s) return;
    const old = id ? s.panels[id] : null;
    if (id && !old) { toast('That panel isn’t there any more.'); return; }
    const picked = new Set((old?.entities || []).map((e) => e.id));
    const known = new Map([...(old?.entities || []).map((e) => [e.id, { ...e, guests: false }]), ...(c.entities || []).map((e) => [e.id, e])]);
    const title = h('input', { type: 'text', maxLength: 60, value: old?.title || '', 'aria-label': 'Name' });
    const type = h('select', { 'aria-label': 'What it shows' }, Object.entries(TYPES).map(([k, v]) => h('option', { value: k, selected: k === (old?.type || 'home') }, v)));
    const note = h('select', { 'aria-label': 'Note' }, c.notes.map((n) => h('option', { value: n, selected: n === old?.note }, n)));
    const find = h('input', { type: 'search', placeholder: 'Find a device', 'aria-label': 'Find a device', oninput: () => devices() });
    const list = h('div', { class: 'devices' });
    const devices = () => list.replaceChildren(...[...known.values()].filter((e) => picked.has(e.id) || `${e.name} ${e.id}`.toLowerCase().includes(find.value.trim().toLowerCase()))
      .sort((a, b) => picked.has(b.id) - picked.has(a.id)).map((e) => h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: picked.has(e.id), onchange: (ev) => {
        picked[ev.target.checked ? 'add' : 'delete'](e.id);
        if (!title.value.trim() && ev.target.checked) title.value = e.name;
        roles();
      } }), h('span', {}, e.name, h('small', {}, `${e.id}${e.guests ? '' : ' (not for guests to control)'}`)))));
    const role = {};
    for (const r of ['guest', 'owner']) {
      const now = old?.roles[r] || { access: r === 'guest' ? 'hidden' : 'control', controls: Object.keys(CONTROLS) };
      role[r] = { access: h('select', { 'aria-label': `What ${r === 'guest' ? 'guests' : 'you'} may do`, onchange: (ev) => { role[r].want = ev.target.value; roles(); } }, Object.entries(ACCESS).map(([k, v]) => h('option', { value: k, selected: k === now.access }, v))),
        want: now.access, controls: new Set(now.access === 'control' ? now.controls : Object.keys(CONTROLS)), checks: h('div', { class: 'checks' }) };
    }
    const parts = { home: h('div', {}, find, list), note: h('label', { class: 'field' }, 'Note', note) };
    const guests = h('div', { class: 'field' }, 'Guests, on the home Wi-Fi without signing in', role.guest.access, role.guest.checks);
    const never = h('p', { class: 'quiet' });
    function roles() {
      const kind = type.value, able = kind === 'home' ? [...new Set([...picked].flatMap((e) => s.controls[e.split('.')[0]] || []))] : [];
      parts.home.hidden = kind !== 'home';
      parts.note.hidden = kind !== 'note';
      const no = kind === 'note' ? 'Guests never see notes.' : kind === 'mac' ? 'Guests never see this Mac.' : [...picked].some((e) => e.startsWith('lock.')) && kind === 'home' ? 'Guests never see a lock. You can lock and unlock only one that is named in the settings file on the Mac.' : '';
      never.textContent = no;
      never.hidden = !no;
      guests.hidden = !!no;
      for (const r of Object.values(role)) {
        r.access.querySelector('[value=control]').disabled = !able.length;
        r.access.value = no && r === role.guest ? 'hidden' : !able.length && r.want === 'control' ? 'view' : r.want; // what was chosen, as far as it goes for now
        r.checks.replaceChildren(...(r.access.value === 'control' ? able : []).map((k) => h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: r.controls.has(k), onchange: (ev) => r.controls[ev.target.checked ? 'add' : 'delete'](k) }), CONTROLS[k])));
      }
    }
    type.addEventListener('change', roles);
    const save = h('button', { type: 'button', class: 'primary', onclick: async () => {
      save.disabled = true;
      const out = await change('/panel', { ...(id ? { id } : {}), ...(tag ? { tag } : {}), title: title.value, type: type.value,
        ...(type.value === 'home' ? { entities: [...picked] } : {}), ...(type.value === 'note' ? { note: note.value } : {}),
        roles: Object.fromEntries(Object.entries(role).map(([k, r]) => [k, { access: r.access.value, controls: r.access.value === 'control' ? [...r.controls] : [] }])) });
      save.disabled = false;
      if (out) { toast('Saved.', 2000); box.close(); }
    } }, 'Save');
    const drop = old && h('button', { type: 'button', onclick: async () => {
      if (!drop.dataset.sure) { drop.dataset.sure = '1'; drop.textContent = 'Really delete?'; return; }
      if (await change('/panel/remove', { id })) box.close();
    } }, 'Delete');
    devices();
    roles();
    show(old ? old.title : 'New panel', h('label', { class: 'field' }, 'Name', title), h('label', { class: 'field' }, 'Shows', type),
      c.entities ? null : h('p', { class: 'said error' }, 'Home Assistant can’t be reached, so its devices aren’t listed.'), parts.home, parts.note,
      guests, never, h('div', { class: 'field' }, 'You', role.owner.access, role.owner.checks),
      h('div', { class: 'row' }, drop, save));
  }

  $('top').append(h('button', { type: 'button', class: 'pill', onclick: manage }, 'Set up'));
  ask('/setup').then(({ guest }) => { if (guest.warning) toast(guest.warning, 15e3); }).catch(() => {});
})();
