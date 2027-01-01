const ev = (e, soon) => `<div class="ev ${e.kind} ${soon ? 'soon' : ''}"><span class="w num">${e.at}</span><span class="dot"></span><div class="bub" data-e="${e.id}"><span class="m"><b class="cut">${e.t}</b><span class="meta cut">${KIND[e.kind][0]} · ${e.ep}</span></span>${e.day === 'Today' ? `<span class="n">${left(e)}</span>` : ''}${kill(e)}</div></div>`;
const fv = (f) => { const pic = ['html', 'img'].includes(f.k); return `<button class="ev file ${pic ? 'pic' : ''} ${wide() && f.id === S.sel ? 'on' : ''}" data-file="${f.id}"><span class="w num">${f.at}</span><span class="dot"></span><span class="bub">${th(f, pic ? '' : 'mini')}<span class="m"><b class="cut">${f.t}</b><span class="meta cut">${f.by} · ${pic ? f.s : f.f}</span></span></span></button>`; };
draw = () => {
  const q = S.filter, chips = `<div class="chips">${[['all', 'Everything'], ['next', 'Coming up'], ['agents', 'From agents'], ['folders', 'Folders']].map(([k, n]) => `<button data-filter="${k}" class="${q === k ? 'on' : ''}">${n}</button>`).join('')}</div>`;
  const up = [...sched].reverse(), tm = up.filter((e) => e.day !== 'Today'), td = up.filter((e) => e.day === 'Today');
  const coming = `${tm.length ? `<h2 class="day">Tomorrow</h2>${S.more || q === 'next' ? tm.map((e) => ev(e)).join('') : `<button class="ev later" data-more="1"><span class="w num">${[...tm].reverse()[0].at}</span><span class="dot ${[...tm].reverse()[0].kind}"></span><span class="bub"><span class="m"><b class="cut">${[...tm].reverse().map((e) => e.t).join(', ')}</b></span>${ic('go')}</span></button>`}` : ''}<h2 class="day">Later today</h2>${td.map((e) => ev(e, e === sched[0])).join('')}`;
  const fs = files.filter((f) => q !== 'agents' || f.agent);
  const past = ['Today', 'Yesterday', 'Earlier'].map((d) => { const r = fs.filter((f) => f.day === d); return r.length ? `<h2 class="day">${d === 'Today' ? 'Made today' : d}</h2>${r.map(fv).join('')}` : ''; }).join('');
  const body = q === 'folders' ? `<div class="fo">${folders.map(([n, c]) => `<button>${ic('folder')}<span><b>${n}</b><span class="meta">${c} notes</span></span></button>`).join('')}</div>`
    : `<div class="line">${q === 'agents' ? '' : coming}<div class="now"><span class="num">3:42 PM</span></div>${q === 'next' ? '' : past}</div>`;
  return `<div class="tl"><div data-keep>${chips}${body}</div><div class="pane" data-pane data-keep><div class="well">${reader(files.find((f) => f.id === S.sel))}</div></div></div>`;
};
// the day as a ribbon, 9 AM to 10 AM the next day, on a wide window
fixed = () => {
  const x = (h) => (h - 9) / 25 * 100, hs = { pasta: 15.73, wash: 16.27, call: 16.5, seed: 18, wake: 30.75, brief: 31.17 }, hh = { pasta: 61, wash: 4, call: 32, seed: 61, wake: 4, brief: 32 }, fh = { beds: 15.5, power: 15.03, brack: 14.58, photo: 12.8, ragu: 11.33 };
  return `<div class="rib"><div class="well"><div class="past" style="width:${x(15.7)}%"></div><div class="base"></div>${[10, 12, 14, 18, 20, 22, 24, 26, 28, 30, 32].map((h) => `<i class="t" style="left:${x(h)}%"></i><span class="h" style="left:${x(h)}%">${(h % 12) || 12} ${h % 24 < 12 ? 'AM' : 'PM'}</span>`).join('')}
    ${files.filter((f) => fh[f.id]).map((f, i) => `<div class="p" style="left:${x(fh[f.id])}%;--k:var(--ink-3);--h:${i % 2 ? 4 : 46}px"><button data-file="${f.id}" aria-label="${f.t}">${th(f, 'mini')}</button></div>`).join('')}
    <div class="nw" style="left:${x(15.7)}%"></div>${sched.map((e) => `<div class="p ${e.kind} ${hs[e.id] > 31 ? 'end' : ''}" style="left:${x(hs[e.id])}%;--h:${hh[e.id]}px"><span data-e="${e.id}">${ic(KIND[e.kind][1])}${e.t}</span></div>`).join('')}</div></div>`;
};
boot('c');
