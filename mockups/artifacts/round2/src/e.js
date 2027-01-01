// E: a file is always open, with its neighbours as a strip of pictures under it. On a phone the strip comes with the file.
const film = () => `<div class="strip glass" data-keep="strip">${some().map((f) => `<button data-file="${f.id}" ${f.id === S.open ? 'aria-current="true"' : ''}>${th(f)}<span class="cut">${f.t}</span></button>`).join('')}</div>`;
V.draw = () => { if (mini()) return sw() + chips() + list(); S.open ||= some()[0].id; return two(chips() + list(), reader(byId(S.open)), 'f-' + S.open); };
V.strip = film;
V.over = () => S.open ? reading(byId(S.open), film()) : '';
V.pick = (n) => { S.fol = n; S.open = mini() ? null : some()[0].id; forget('list', 'strip'); paint(); };
V.after = () => { const s = document.querySelector('.strip'), c = s?.querySelector('[aria-current]'); if (c) s.scrollTo({ left: c.offsetLeft - (s.clientWidth - c.offsetWidth) / 2, behavior: calm ? 'auto' : 'smooth' }); };
// a swipe across an open file goes to its neighbour
let x0 = null, y0 = 0;
addEventListener('touchstart', (e) => { x0 = S.part === 'files' && e.touches.length === 1 && e.target.closest('.reader') && !e.target.closest('.src') ? e.touches[0].clientX : null; y0 = e.touches[0].clientY; }, { passive: true });
addEventListener('touchend', (e) => { if (x0 === null) return; const t = e.changedTouches[0], dx = t.clientX - x0, l = some(), to = l[l.findIndex((f) => f.id === S.open) + (dx < 0 ? 1 : -1)]; if (Math.abs(dx) > 60 && Math.abs(dx) > 2 * Math.abs(t.clientY - y0) && to) V.go(to.id); });
boot('e');
