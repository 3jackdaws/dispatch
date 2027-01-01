const I = { layers: '<path d="m12 3 9 4.8-9 4.8-9-4.8z"/><path d="m3 12.2 9 4.8 9-4.8M3 16.4l9 4.8 9-4.8"/>',
  agent: '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M18 16l.7 1.8 1.8.7-1.8.7L18 21l-.7-1.8-1.8-.7 1.8-.7z"/>',
  mic: '<path d="M12 3a3 3 0 0 1 3 3v6a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3z"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
  cam: '<path d="M4 8V5.5A1.5 1.5 0 0 1 5.5 4H8M16 4h2.5A1.5 1.5 0 0 1 20 5.5V8M20 16v2.5a1.5 1.5 0 0 1-1.5 1.5H16M8 20H5.5A1.5 1.5 0 0 1 4 18.5V16"/><rect x="8.5" y="8.5" width="7" height="7" rx="1.5"/>',
  list: '<path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01"/>', bolt: '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>', pulse: '<path d="M3 12h4l3-7 4 14 3-7h4"/>',
  sliders: '<path d="M4 7h9M19 7h1M4 17h1M11 17h9"/><circle cx="16" cy="7" r="3"/><circle cx="8" cy="17" r="3"/>',
  lens: '<circle cx="11" cy="11" r="6"/><path d="m20 20-4.5-4.5"/>', folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>', alarm: '<circle cx="12" cy="13" r="7"/><path d="M12 10v3l2 1M5 4 3 6M19 4l2 2"/>',
  x: '<path d="M5 5l14 14M19 5 5 19"/>', back: '<path d="m14.5 5-7 7 7 7"/>', go: '<path d="m9 5 7 7-7 7"/>', file: '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/>',
  say: '<path class="b" d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z" fill="currentColor"/><path d="M15.5 9a4.2 4.2 0 0 1 0 6M18.2 6.3a8 8 0 0 1 0 11.4"/>' };
const ic = (n) => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${I[n]}</svg>`;
const KIND = { timer: ['Timer', 'clock'], alarm: ['Alarm', 'alarm'], action: ['Request', 'bolt'] };
// everything here is made up. left and of: seconds to go, and of how many; at: when, for the eye
let sched = [
  { id: 'pasta', kind: 'timer', t: 'Pasta', ep: 'Kitchen', left: 161, of: 540, at: '3:44 PM', day: 'Today' },
  { id: 'wash', kind: 'timer', t: 'Laundry', ep: 'Hallway', left: 2052, of: 3600, at: '4:16 PM', day: 'Today' },
  { id: 'call', kind: 'alarm', t: 'Call the dentist', ep: 'Office', left: 2880, of: 14400, at: '4:30 PM', day: 'Today' },
  { id: 'seed', kind: 'action', t: 'Check the seedling log', ep: 'to Notes agent', left: 8280, of: 28800, at: '6:00 PM', day: 'Today', about: 'Compare this week with last week and say what needs water.' },
  { id: 'wake', kind: 'alarm', t: 'Wake up', ep: 'Bedroom · weekdays', left: 54180, of: 86400, at: '6:45 AM', day: 'Tomorrow' },
  { id: 'brief', kind: 'action', t: 'Morning weather brief', ep: 'to Notes agent · daily', left: 55680, of: 86400, at: '7:10 AM', day: 'Tomorrow', about: 'Today\u2019s weather, and whether the beds need covering tonight.' }];
const files = [
  { id: 'beds', k: 'md', t: 'Garden bed plan', f: 'garden/bed-plan.md', by: 'Notes agent', ago: '12 min ago', at: '3:30 PM', day: 'Today', s: '2.1 KB', lines: ['Order compost', 'Move the beans', 'Label the rows', 'Mulch the south bed'], done: 2 },
  { id: 'power', k: 'html', t: 'Electricity, last 30 days', f: '~/reports/electricity.html', by: 'Report worker', agent: 1, ago: '40 min ago', at: '3:02 PM', day: 'Today', s: '18 KB' },
  { id: 'brack', k: 'stl', t: 'Shelf bracket', f: '~/models/shelf-bracket.stl', by: 'Design worker', agent: 1, ago: '1 h ago', at: '2:35 PM', day: 'Today', s: '640 KB' },
  { id: 'photo', k: 'img', t: 'Balcony sketch', f: '~/sketches/balcony.png', by: 'Design worker', agent: 1, ago: '3 h ago', at: '12:48 PM', day: 'Today', s: '310 KB' },
  { id: 'ragu', k: 'md', t: 'Mushroom ragu', f: 'recipes/mushroom-ragu.md', by: 'Notes agent', ago: '4 h ago', at: '11:20 AM', day: 'Today', s: '1.4 KB', lines: ['500 g mushrooms', '1 onion, 2 carrots', 'Red wine, a glass', 'Simmer 40 minutes'], done: 0 },
  { id: 'lis', k: 'md', t: 'Lisbon trip ideas', f: 'trips/lisbon.md', by: 'Notes agent', ago: 'Yesterday', at: '8:14 PM', day: 'Yesterday', s: '3.0 KB', lines: ['Book the train', 'Apartment in Graça', 'Sintra on Saturday', 'Pastéis, obviously'], done: 1 },
  { id: 'code', k: 'code', t: 'sort_photos.py', f: '~/scripts/sort_photos.py', by: 'Code worker', agent: 1, ago: 'Yesterday', at: '5:40 PM', day: 'Yesterday', s: '2.8 KB' },
  { id: 'memo', k: 'audio', t: 'Bird song, morning', f: '~/recordings/bird-song.m4a', by: 'Notes agent', agent: 1, ago: 'Yesterday', at: '7:05 AM', day: 'Yesterday', s: '1.1 MB' },
  { id: 'warr', k: 'pdf', t: 'Dishwasher manual', f: 'house/dishwasher.pdf', by: 'You', ago: 'Dec 28', at: 'Dec 28', day: 'Earlier', s: '4.2 MB' }];
const folders = [['garden', 6], ['recipes', 14], ['trips', 9], ['house', 11], ['ideas', 5]];
const PLAN = '<svg class="plan" viewBox="0 0 150 110" aria-hidden="true"><rect x="1" y="1" width="148" height="108" rx="8" fill="light-dark(#eaf3ea,#1d2b25)"/><g fill="#b98a63"><rect x="12" y="12" width="78" height="26" rx="4"/><rect x="12" y="70" width="78" height="28" rx="4"/><rect x="108" y="12" width="28" height="86" rx="4"/></g><g fill="#5fa777"><circle cx="24" cy="25" r="7"/><circle cx="42" cy="25" r="7"/><circle cx="60" cy="25" r="7"/><circle cx="78" cy="25" r="7"/></g><g fill="#d9574a"><circle cx="26" cy="84" r="6"/><circle cx="51" cy="84" r="6"/><circle cx="76" cy="84" r="6"/></g><g fill="#e0b04c"><circle cx="122" cy="26" r="6"/><circle cx="122" cy="46" r="6"/><circle cx="122" cy="66" r="6"/><circle cx="122" cy="86" r="6"/></g></svg>';
const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;');
function th(f, cls = '') {
  let b = '';
  if (f.k === 'md') b = `<b>${f.t}</b>${f.lines.map((l, i) => `<u class="${i < f.done ? 'd' : ''}">${l}</u>`).join('')}`;
  if (f.k === 'pdf') b = `<b>${f.t}</b>${[92, 80, 88, 60, 90, 74, 84, 50].map((w) => `<s style="width:${w}%"></s>`).join('')}`;
  if (f.k === 'code') b = esc('§from§ pathlib §import§ Path\n\n§for§ p §in§ Path(¤"in"¤).glob(¤"*.jpg"¤):\n    day = taken(p)\n    out = Path(¤"out"¤) / day\n    out.mkdir(exist_ok=§True§)\n    p.rename(out / p.name)').replace(/§(.*?)§/g, '<em>$1</em>').replace(/¤(.*?)¤/g, '<i>$1</i>');
  const sv = (x, bg, fit = 'slice') => `<svg viewBox="0 0 160 120" preserveAspectRatio="xMidYMid ${fit}" style="background:${bg}" aria-hidden="true">${x}</svg>`;
  if (f.k === 'html') b = sv(`<g fill="light-dark(#0d7f7a,#4fd1c5)">${[34, 46, 40, 58, 52, 70, 62, 48, 56, 38, 44, 30].map((v, i) => `<rect x="${22 + i * 10}" y="${98 - v}" width="6.5" height="${v}" rx="2" opacity="${i === 5 ? 1 : .42}"/>`).join('')}</g><path d="M18 98.5h124" stroke="light-dark(#98a29d,#5f6a65)"/><rect x="18" y="12" width="44" height="5" rx="2.5" fill="light-dark(#2b3531,#dbe2de)"/>`, 'light-dark(#f3faf8,#1a2422)', 'meet');
  if (f.k === 'stl') b = sv('<ellipse cx="82" cy="99" rx="46" ry="8" fill="#000" opacity=".12"/><path d="M50 30 66 22v54l38 18-16 8-38-18z" fill="#6f93d6"/><path d="M50 30v54l38 18V92L60 79V35z" fill="#4a6fb5"/><path d="M60 35v20l20 34 8 3L60 79z" fill="#3b5c9c"/><path d="M60 52 82 89" stroke="#8fb0ea" stroke-width="4"/><ellipse cx="58" cy="42" rx="2" ry="3.4" fill="#1e3257"/>', 'light-dark(#e9eef8,#1c2230)');
  if (f.k === 'img') b = sv('<circle cx="118" cy="34" r="13" fill="#ffd08a"/><path d="M0 74q30-26 62-10t98-12v68H0z" fill="#8fbfa6"/><path d="M0 88h160v32H0z" fill="#c98a5f"/><g stroke="#4a3a30" stroke-width="2.4"><path d="M0 66h160M12 66v30M34 66v30M56 66v30M78 66v30M100 66v30M122 66v30M144 66v30"/></g><path d="M98 96h22l-3 17h-16z" fill="#a14f34"/><g stroke="#2f6b4c" stroke-width="3" fill="none" stroke-linecap="round"><path d="M109 96V70M109 84q-12-2-14-13M109 80q11-2 14-14"/></g>', '#f6dcc5');
  if (f.k === 'audio') b = sv(`<g stroke="light-dark(#a8577e,#e39cbf)" stroke-width="4" stroke-linecap="round">${[6, 14, 24, 12, 30, 40, 22, 10, 28, 46, 34, 16, 8, 20, 12].map((v, i) => `<path d="M${24 + i * 8} ${60 - v / 2}v${v}"/>`).join('')}</g>`, 'light-dark(#f8eaf1,#2b1f26)');
  return `<span class="th ${f.k} ${cls}">${b.startsWith('<svg') ? b : `<span>${b}</span>`}${f.id === 'beds' ? PLAN : ''}</span>`;
}
const T0 = Date.now(); let skip = 0;
const leftOf = (e) => { const s = e.left - Math.floor((Date.now() - T0) / 1000) - (e.id === 'pasta' ? skip : 0); return e.id === 'pasta' && s < -20 ? ((s % 540) + 540) % 540 : s; };
const txt = (s) => s <= 0 ? 'Ringing' : s >= 3600 ? `${Math.floor(s / 3600)}h ${String(Math.floor(s % 3600 / 60)).padStart(2, '0')}m` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
const left = (e) => `<span class="num" data-left="${e.id}">${txt(leftOf(e))}</span>`;
const off = (e) => 100 - Math.max(0, Math.min(100, leftOf(e) / e.of * 100));
const ring = (e, d, w, inner) => `<span class="ring" style="--d:${d}px;--w:${w}"><svg class="r" viewBox="0 0 ${d} ${d}" aria-hidden="true"><circle cx="${d / 2}" cy="${d / 2}" r="${d / 2 - w / 2}"/><circle cx="${d / 2}" cy="${d / 2}" r="${d / 2 - w / 2}" pathLength="100" stroke-dasharray="100" data-ring="${e.id}" stroke-dashoffset="${off(e)}"/></svg>${inner}</span>`;
const kill = (e) => `<button class="x" data-cancel="${e.id}" aria-label="Cancel ${e.t}">${ic('x')}</button>`;
function reader(f) {
  const where = `<div class="where meta"><span class="cut">${f.f}</span><span class="cut">${f.by} · ${f.ago}</span></div>`;
  if (f.k === 'md') return `<article class="reader">${where}<h2>${f.t}</h2><p>${{ beds: 'The south bed goes to the tomatoes, the north one to leaves that like shade, and the new one by the fence to beans and squash.', ragu: 'Serves four, and better the day after. Good with wide pasta or over polenta.', lis: 'Four nights in late March, slow mornings and one day out of town.' }[f.id]}</p><h3>To do</h3><ul>${f.lines.map((l, i) => `<li class="${i < f.done ? 'd' : ''}">${l}</li>`).join('')}</ul><h3>Notes</h3><p>Two plants per metre was plenty last year. Leave a hand’s width along the edge, and keep the watering can by the door.</p></article>`;
  return `<article class="reader">${where}<h2>${f.t}</h2>${th(f, 'big')}<p class="meta">${f.s}</p></article>`;
}
const S = { sel: 'beds', part: 'files', filter: 'all' };
const wide = () => innerWidth >= 640;
let draw = () => '', fixed = () => '', topx = () => '';
function paint() {
  const p = document.getElementById('page'), at = [...document.querySelectorAll('[data-keep]')].map((n) => n.scrollTop), y = p.scrollTop;
  document.getElementById('topx').innerHTML = topx(); p.innerHTML = draw(); document.getElementById('fixed').innerHTML = fixed();
  p.scrollTop = y; document.querySelectorAll('[data-keep]').forEach((n, i) => { n.scrollTop = at[i] || 0; }); tick();
}
function tick() {
  for (const e of sched) { const s = leftOf(e);
    document.querySelectorAll(`[data-left="${e.id}"]`).forEach((n) => { n.textContent = txt(s); });
    document.querySelectorAll(`[data-ring="${e.id}"]`).forEach((n) => n.setAttribute('stroke-dashoffset', s <= 0 ? 0 : off(e)));
    document.querySelectorAll(`[data-e="${e.id}"]`).forEach((n) => n.classList.toggle('ringing', s <= 0)); }
}
function boot(name) {
  const tabs = [['layers', 'Artifacts'], ['agent', 'Agent'], ['mic', 'Voice'], ['cam', 'Camera']];
  const row = ([i, n], k) => `<span class="${k ? '' : 'on'}">${ic(i)}<span style="all:unset">${n}</span></span>`;
  document.body.insertAdjacentHTML('afterbegin', `<div class="scene"></div><div class="sys">3:42<i></i></div><main id="page"></main><div class="edge"></div>
    <header class="top"><h1>Artifacts</h1><div id="topx" style="display:contents"></div><div class="find glass">${ic('lens')}Search<kbd>⌘K</kbd></div><button class="round lens" aria-label="Search">${ic('lens')}</button><button class="round" aria-label="Pause speaking output">${ic('say')}</button></header>
    <nav class="tabs glass">${tabs.map(row).join('')}</nav>
    <nav class="side"><p><b>${ic('agent')}</b>Dispatch</p>${tabs.map(row).join('')}<small>On this Mac</small>${[['list', 'Transcripts'], ['bolt', 'Activity'], ['pulse', 'Status']].map((t) => row(t, 1)).join('')}<span class="end">${ic('sliders')}Settings</span><span class="foot">Answering · 3 endpoints</span></nav>
    <div id="fixed"></div><div id="over" hidden></div><div id="toast" hidden></div>`);
  document.body.className = name;
  document.addEventListener('click', (ev) => {
    const b = ev.target.closest('button'); if (!b) return; const d = b.dataset;
    if (d.part) { S.part = d.part; paint(); document.getElementById('page').scrollTop = 0; }
    if (d.more) { S.more = !S.more; paint(); }
    if ('down' in d) document.getElementById('folders').scrollIntoView({ block: 'center' });
    if (d.filter) { S.filter = d.filter; paint(); document.getElementById('page').scrollTop = 0; }
    if (d.file) { S.sel = d.file; if (document.querySelector('[data-pane]') && wide()) paint(); else { const o = document.getElementById('over'); o.innerHTML = `<button class="round back" data-back aria-label="Back">${ic('back')}</button><div class="well">${reader(files.find((f) => f.id === d.file))}</div>`; o.hidden = false; document.querySelector('.top h1').style.visibility = 'hidden'; } }
    if ('back' in d) { document.getElementById('over').hidden = true; document.querySelector('.top h1').style.visibility = ''; }
    if (d.cancel) { const was = sched, e = sched.find((x) => x.id === d.cancel), t = document.getElementById('toast'); sched = sched.filter((x) => x !== e); paint(); t.innerHTML = `${e.t} cancelled<button>Undo</button>`; t.hidden = false; clearTimeout(t.t); t.t = setTimeout(() => { t.hidden = true; }, 5000); t.lastChild.onclick = () => { sched = was; t.hidden = true; paint(); }; }
  });
  addEventListener('message', (m) => { if (m.data.theme) document.documentElement.dataset.theme = m.data.theme; if (m.data.part) { S.part = m.data.part; paint(); } if (m.data.ring) { const e = sched.find((x) => x.id === 'pasta'); if (e) { skip += leftOf(e); tick(); } } });
  const q = new URLSearchParams(location.search); if (q.get('theme')) document.documentElement.dataset.theme = q.get('theme'); if (q.get('part')) S.part = q.get('part'); if (q.get('filter')) S.filter = q.get('filter');
  let w = innerWidth; addEventListener('resize', () => { if (w !== innerWidth) { w = innerWidth; paint(); } });
  paint(); setInterval(tick, 1000);
}
