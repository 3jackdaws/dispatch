// F: every file in one long scroll; the list shows where you are and takes you there. On a phone the scroll is the page and the list slides up.
S.all = new Set();
const piece = (f) => `<section class="well st" data-st="${f.id}"><h2>${f.t}</h2><p class="meta cut">${f.ago}</p>${inside(f, S.all.has(f.id))}${f.k === 'md' && LAST[f.id] && !S.all.has(f.id) ? `<button class="all" data-all="${f.id}">Show all</button>` : ''}</section>`;
const stream = () => `<div class="stream">${some().map(piece).join('')}</div>`;
V.draw = () => { if (!S.open || !within(byId(S.open), S.fol)) S.open = some()[0].id; return mini() ? sw() + stream() : two(chips() + list(), stream(), 'stream'); };
V.top = () => mini() ? `<button class="round" data-sheet aria-label="List of files">${ic('rows')}</button>` : '';
V.sheet = () => S.sheet ? `<div class="scrim"></div><div class="sheet" role="dialog" aria-label="List of files"><div class="grab"></div>${chips()}<div class="in-sheet" data-keep="list">${list()}</div></div>` : '';
const box = () => mini() ? document.getElementById('page') : document.querySelector('.pane > .scroll'), head = () => mini() ? (document.documentElement.dataset.frame ? 120 : 72) : 72;
const mark = (id) => { S.open = id; document.querySelectorAll('.fr').forEach((n) => { const on = n.dataset.file === id; n.classList.toggle('on', on); const l = n.closest('.list'); if (on && l) { const a = n.getBoundingClientRect(), b = l.getBoundingClientRect(); if (a.top < b.top + 110) l.scrollTop -= b.top + 110 - a.top; else if (a.bottom > b.bottom - 96) l.scrollTop += a.bottom - b.bottom + 96; } }); };
let hold = 0;
V.go = (id) => { S.sheet = false; if (S.part !== 'files') S.part = 'files'; paint(); hold = Date.now() + 900; mark(id); const b = box(), n = b.querySelector(`[data-st="${id}"]`); b.scrollTo({ top: b.scrollTop + n.getBoundingClientRect().top - b.getBoundingClientRect().top - head(), behavior: calm || V.fast ? 'auto' : 'smooth' }); };
V.back = () => {}; V.home = () => { if (S.part === 'files') { const b = box(); b.scrollTop = 0; mark(some()[0].id); } };
V.pick = (n) => { S.fol = n; S.open = some()[0].id; forget('list', 'stream'); if (mini()) document.getElementById('page').scrollTop = 0; paint(); };
addEventListener('scroll', (e) => { const b = e.target; if (S.part !== 'files' || Date.now() < hold || b !== box()) return; const top = b.getBoundingClientRect().top + head() + b.clientHeight * .25; let at = null; b.querySelectorAll('[data-st]').forEach((n) => { if (!at || n.getBoundingClientRect().top <= top) at = n.dataset.st; }); if (at && at !== S.open) mark(at); }, true);
addEventListener('click', (e) => { const b = e.target.closest('[data-all]'); if (b) { S.all.add(b.dataset.all); paint(); } });
V.fast = new URLSearchParams(location.search).has('fast');
boot('f');
