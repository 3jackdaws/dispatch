// Round two's shared parts, on top of round one's common.js. Later functions of the same name replace round one's.
const more = (o) => ({ by: 'Notes agent', k: 'md', done: 0, ...o });
files.splice(files.findIndex((f) => f.id === 'warr'), 0,
  more({ id: 'pack', t: 'Packing list', f: 'trips/packing.md', ago: 'Dec 30', day: 'Earlier', s: '0.9 KB', lines: ['Rain jacket', 'Walking shoes', 'Travel adapter', 'A good book'], done: 2 }),
  more({ id: 'flat', t: 'Flatbread', f: 'recipes/flatbread.md', ago: 'Dec 29', day: 'Earlier', s: '0.8 KB', lines: ['300 g flour', '180 g yoghurt', 'Salt, olive oil', 'Rest 20 minutes'] }));
files.splice(files.findIndex((f) => f.id === 'code'), 0, more({ id: 'seed', t: 'Seedling log', f: 'garden/seedling-log.md', ago: 'Yesterday', day: 'Yesterday', s: '1.2 KB', lines: ['Basil, two leaves', 'Chard, ready', 'Peppers, slow', 'Kale, thin out'], done: 2 }));
files.push(more({ id: 'paint', t: 'Paint colours', f: 'house/paint-colours.md', ago: 'Dec 27', day: 'Earlier', s: '0.6 KB', lines: ['Hall: warm white', 'Kitchen: sage', 'Door: dark green', 'Shelf: leave as is'], done: 1 }));
const INTRO = { beds: 'The south bed goes to the tomatoes, the north one to leaves that like shade, and the new one by the fence to beans and squash.', ragu: 'Serves four, and better the day after. Good with wide pasta or over polenta.', lis: 'Four nights in late March, slow mornings and one day out of town.', seed: 'Everything is on the kitchen sill, turned once a day.', pack: 'One small bag each, nothing checked in.', flat: 'Makes six, in a dry pan, two minutes a side.', paint: 'What is on which wall, for the next time it needs a touch-up.' };
const LAST = { beds: 'Two plants per metre was plenty last year. Leave a hand’s width along the edge, and keep the watering can by the door.', ragu: 'Brown the mushrooms in two rounds so they don’t steam. A spoon of miso at the end does more than salt.', lis: 'The train along the coast is nicer than the fast one. Keep one evening free.' };
I.rows = '<path d="M4 6h16M4 12h16M4 18h16"/>';
S.open = null; S.fol = 'all'; S.part = 'files';
const V = {}; // what each page says for itself: draw(), and maybe pane(), over(), go()
const mini = () => innerWidth < 640;
const byId = (id) => files.find((f) => f.id === id);
const within = (f, n) => n === 'all' || (n === 'agents' ? !!f.agent : f.f.startsWith(n + '/'));
const some = () => files.filter((f) => within(f, S.fol));
const FOL = ['agents', 'garden', 'recipes', 'trips', 'house'], folName = (n) => n === 'agents' ? 'From agents' : n === 'all' ? 'All' : n;

const sw = () => { const e = sched[0]; return `<div class="switch"><button data-part="files" class="${S.part === 'files' ? 'on' : ''}">Files</button><button data-part="sched" class="${S.part === 'sched' ? 'on' : ''}">Schedule${e ? `<i class="num ${e.kind}">${left(e)}</i>` : ''}</button></div>`; };
const chips = () => `<div class="chips" data-keep="chips">${['all', ...FOL].map((n) => `<button data-fol="${n}" aria-pressed="${S.fol === n}">${folName(n)}</button>`).join('')}</div>`;
const row = (f) => `<button class="fr ${S.open === f.id ? 'on' : ''}" data-file="${f.id}">${th(f, 'mini')}<span><b class="cut">${f.t}</b><span class="meta cut">${f.f}</span></span><span class="meta">${f.ago}</span></button>`;
const days = (list, body) => ['Today', 'Yesterday', 'Earlier'].map((d) => { const l = list.filter((f) => f.day === d); return l.length ? `<h2 class="sec">${d}</h2>${body(l, d)}` : ''; }).join('');
const rows = (l) => `<div class="well">${l.map(row).join('')}</div>`;
const list = () => days(some(), rows);
const broad = (f, i) => i === 0 && f.k !== 'audio' && (f.k !== 'md' || f.id === 'beds');
const card = (f, i) => `<button class="card ${broad(f, i) ? 'wide' : ''}" data-file="${f.id}">${th(f)}<span class="c"><b class="cut">${f.t}</b><span class="meta cut">${f.ago}</span></span></button>`;
const cards = (l) => `<div class="gal">${l.map(card).join('')}</div>`;
const backTo = (n) => `<button class="backto" data-back>${ic('back')}${n}</button>`;
const CODE = ['§from§ pathlib §import§ Path', '§from§ exif §import§ taken', '', '§for§ p §in§ Path(¤"in"¤).glob(¤"*.jpg"¤):', '    out = Path(¤"out"¤) / taken(p)', '    out.mkdir(exist_ok=§True§)', '    p.rename(out / p.name)'];
const pic = (f) => f.k === 'code' ? `<pre class="src">${esc(CODE.join('\n')).replace(/§(.*?)§/g, '<em>$1</em>').replace(/¤(.*?)¤/g, '<i>$1</i>')}</pre>` : f.k === 'pdf' ? `<div class="desk">${th(f)}</div>` : th(f, 'big');
const inside = (f, all = true) => f.k !== 'md' ? pic(f) : `<p>${INTRO[f.id]}</p><ul>${f.lines.map((l, i) => `<li class="${i < f.done ? 'd' : ''}">${l}</li>`).join('')}</ul>${LAST[f.id] && all ? `<h3>Notes</h3><p>${LAST[f.id]}</p>` : ''}`;
function reader(f) { return `<article class="reader"><h2>${f.t}</h2><p class="where meta cut">${f.f} · ${f.ago}</p>${inside(f)}</article>`; }

// the schedule: one calm list, the same in all four
const sr = (e) => `<div class="sr ${e.kind}" data-e="${e.id}"><span class="tile">${ic(KIND[e.kind][1])}</span><span class="m"><b class="cut">${e.t}</b><span class="meta cut">${e.ep}</span></span><span class="l num">${e.day === 'Today' ? left(e) : e.at}${e.day === 'Today' ? `<span class="meta">${e.at}</span>` : ''}</span>${kill(e)}</div>`;
const schedule = () => `<div class="one" data-keep="sched"><div>${mini() ? sw() : ''}${['Today', 'Tomorrow'].map((d) => { const l = sched.filter((e) => e.day === d); return l.length ? `<h2 class="sec">${d}</h2><div class="well">${l.map(sr).join('')}</div>` : ''; }).join('') || '<p class="none">Nothing scheduled</p>'}</div></div>`;
const two = (l, r, key) => `<div class="two"><div class="list" data-keep="list">${l}</div><div class="pane"><div class="scroll" data-keep="${key}" data-show="${key}">${r}</div>${V.strip ? V.strip() : ''}</div></div>`;

const kept = new Map(); let shown = '';
const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
function paint() {
  const keep = () => document.querySelectorAll('[data-keep]'), $ = (i) => document.getElementById(i), had = document.activeElement?.dataset || {}, pg = $('page');
  keep().forEach((n) => kept.set(n.dataset.keep, [n.scrollTop, n.scrollLeft])); kept.set('page' + (pg.dataset.at || ''), [pg.scrollTop, 0]);
  const filesOn = S.part === 'files', over = filesOn && mini() && V.over ? V.over() : '';
  document.body.className = `${V.name} ${S.part}${over ? ' reading' : ''}`;
  pg.dataset.at = S.part;
  $('topx').innerHTML = (mini() ? '' : sw()) + (filesOn && V.top ? V.top() : '');
  pg.innerHTML = filesOn ? V.draw() : schedule();
  $('over').hidden = !over; $('over').innerHTML = over && `<div class="scene"></div>${over}`; $('sheet').innerHTML = filesOn && mini() && V.sheet ? V.sheet() : '';
  pg.scrollTop = (kept.get('page' + S.part) || [0])[0];
  keep().forEach((n) => { const p = kept.get(n.dataset.keep); if (p) { n.scrollTop = p[0]; n.scrollLeft = p[1]; } });
  const s = [...document.querySelectorAll('[data-show]')].map((n) => n.dataset.show).join() + S.part; // only what is new comes in softly
  if (s !== shown && shown && !calm) document.querySelectorAll('[data-show]').forEach((n) => n.classList.add('in')); shown = s;
  for (const k of ['file', 'fol', 'part']) if (had[k]) { document.querySelector(`button[data-${k}="${had[k]}"]`)?.focus({ preventScroll: true }); break; }
  V.after?.(); tick();
}
const fresh = (...k) => k.forEach((x) => kept.delete(x));
function forget(...k) { k.forEach((x) => document.querySelectorAll(`[data-keep="${x}"]`).forEach((n) => { n.scrollTop = 0; })); fresh(...k); }
const reading = (f, extra = '') => `<div class="scroll" data-keep="f-${f.id}" data-show="f-${f.id}">${reader(f)}</div><div class="edge"></div><button class="round back" data-back aria-label="Back">${ic('back')}</button>${extra}`;
V.go = (id) => { S.open = id; paint(); };
V.pick = (n) => { S.fol = n; S.open = null; forget('list', 'board'); paint(); };
V.back = () => { S.open = null; paint(); };
function boot(name) {
  V.name = name; const D = document, root = D.documentElement, q = new URLSearchParams(location.search), ask = (k) => q.get(k) || root.dataset[k];
  const tabs = [['layers', 'Artifacts'], ['agent', 'Agent'], ['mic', 'Voice'], ['cam', 'Camera']], t = ([i, n], k) => `<span class="${k ? '' : 'on'}">${ic(i)}<span style="all:unset">${n}</span></span>`;
  D.body.insertAdjacentHTML('afterbegin', `<div class="scene"></div><div class="sys">3:42<i></i></div><main id="page"></main><div class="edge"></div>
    <header class="top"><h1>Artifacts</h1><div id="topx" style="display:contents"></div><div class="find glass">${ic('lens')}Search<kbd>⌘K</kbd></div><button class="round lens" aria-label="Search">${ic('lens')}</button><button class="round" aria-label="Pause speaking output">${ic('say')}</button></header>
    <nav class="tabs glass">${tabs.map(t).join('')}</nav>
    <nav class="side"><p><b>${ic('agent')}</b>Dispatch</p>${tabs.map(t).join('')}<small>On this Mac</small>${[['list', 'Transcripts'], ['bolt', 'Activity'], ['pulse', 'Status']].map((x) => t(x, 1)).join('')}<span class="end">${ic('sliders')}Settings</span><span class="foot">Answering · 3 endpoints</span></nav>
    <div id="over" hidden></div><div id="sheet"></div><div id="toast" hidden></div>`);
  D.addEventListener('click', (ev) => {
    if (ev.target.classList.contains('scrim')) { S.sheet = false; paint(); return; }
    const b = ev.target.closest('button'); if (!b) return; const d = b.dataset;
    if (d.part) { S.part = d.part; S.sheet = false; paint(); }
    if (d.fol) V.pick(d.fol);
    if (d.file) V.go(d.file);
    if ('back' in d) V.back();
    if ('sheet' in d) { S.sheet = !S.sheet; paint(); }
    if (d.cancel) { const was = sched, e = sched.find((x) => x.id === d.cancel), o = D.getElementById('toast'); sched = sched.filter((x) => x !== e); paint(); o.innerHTML = `${e.t} cancelled<button>Undo</button>`; o.hidden = false; clearTimeout(o.t); o.t = setTimeout(() => { o.hidden = true; }, 5000); o.lastChild.onclick = () => { sched = was; o.hidden = true; paint(); }; }
  });
  addEventListener('keydown', (e) => { if (e.key === 'Escape') { if (S.sheet) { S.sheet = false; paint(); } else V.back(); } });
  const set = (m) => { if (m.theme) root.dataset.theme = m.theme; if (m.part) { S.part = m.part; paint(); } if ('open' in m) { S.fol = 'all'; S.sheet = false; if (m.open) V.go(m.open); else { V.back(); V.home?.(); } } };
  addEventListener('message', (m) => set(m.data || {}));
  if (ask('frame')) root.dataset.frame = 1;
  V.start?.(); paint();
  set({ theme: ask('theme'), part: ask('part'), ...(ask('open') ? { open: ask('open') } : {}) }); if (ask('fol')) V.pick(ask('fol')); if (ask('sheet')) { S.sheet = true; paint(); }
  let w = innerWidth; addEventListener('resize', () => { if (w !== innerWidth) { w = innerWidth; paint(); } }); setInterval(tick, 1000);
}
