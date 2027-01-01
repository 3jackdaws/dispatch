const sw = () => `<div class="switch"><button data-part="files" class="${S.part === 'files' ? 'on' : ''}">${ic('folder')}Files</button><button data-part="sched" class="${S.part === 'sched' ? 'on' : ''}">${ic('clock')}Schedule<i>${sched.length}</i></button></div>`;
topx = () => innerWidth >= 1000 ? sw() : '';
const fr = (f) => `<button class="fr ${wide() && f.id === S.sel ? 'on' : ''}" data-file="${f.id}">${th(f, 'mini')}<span><b class="cut">${f.t}</b><span class="meta cut">${f.f}</span></span><span class="meta">${f.ago}</span></button>`;
const sr = (e) => `<div class="sr ${e.kind}" data-e="${e.id}">${ring(e, 46, 3, ic(KIND[e.kind][1]))}<span class="m"><b class="cut">${e.t}</b><span class="meta cut">${e.ep}</span></span><span class="l num">${e.day === 'Today' ? left(e) : e.at}<span class="meta">${e.day === 'Today' ? e.at : 'Tomorrow'}</span></span>${kill(e)}</div>`;
draw = () => {
  document.body.className = `a-${S.part}`;
  if (S.part === 'files') return `<div class="two"><div class="list" data-keep>${sw()}<div class="fol"><button class="ag">${ic('agent')}From agents</button>${folders.map(([n, c]) => `<button>${ic('folder')}${n}<span class="meta">${c}</span></button>`).join('')}</div>
    ${['Today', 'Yesterday', 'Earlier'].map((d) => `<h2 class="sec">${d}</h2><div class="well">${files.filter((f) => f.day === d).map(fr).join('')}</div>`).join('')}</div><div class="pane" data-pane data-keep><div class="well">${reader(files.find((f) => f.id === S.sel))}</div></div></div>`;
  const [e, ...rest] = sched;
  const g = (d) => { const r = rest.filter((x) => x.day === d); return r.length ? `<h2 class="sec">${d}</h2><div class="well">${r.map(sr).join('')}</div>` : ''; };
  return `<div class="two"><div>${sw()}${e ? `<div class="well hero ${e.kind}" data-e="${e.id}">${ring(e, 212, 9, `<div>${ic(KIND[e.kind][1])}<br>${left(e)}</div>`)}<h2>${e.t}</h2><p class="meta">${e.ep} · rings at ${e.at}</p><button class="stop" data-cancel="${e.id}">Cancel timer</button></div>` : '<p class="meta">Nothing scheduled. Set it by voice.</p>'}</div><div>${g('Today')}${g('Tomorrow')}</div></div>`;
};
fixed = () => { const e = sched[0]; return S.part === 'files' && e ? `<div class="player glass ${e.kind}" data-e="${e.id}"><button class="go" data-part="sched">${ring(e, 44, 3.5, ic(KIND[e.kind][1]))}<span><b class="cut">${e.t}</b><span class="meta cut">${e.ep} · then ${sched[1] ? sched[1].t : 'nothing'}</span></span></button>${left(e)}${kill(e)}</div>` : ''; };
boot('a-files');
