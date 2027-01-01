// G: the pictures are folders. Choose one and the list narrows to it, with its files as pictures beside it.
const cover = (n) => { const l = files.filter((f) => within(f, n)), few = l.slice(0, n === 'agents' ? 3 : 2); return `<button class="fo n${few.length}" data-fol="${n}"><span class="cov">${few.map((f) => th(f)).join('')}</span><span class="c"><b class="cut">${folName(n)}</b><span class="meta">${l.length} files</span></span></button>`; };
const covers = () => `<div class="fos" data-keep="fos">${FOL.map(cover).join('')}</div>`;
const folder = (h) => `${h}<h2 class="ft">${folName(S.fol)}</h2>${cards(some())}`;
V.draw = () => { const all = S.fol === 'all'; if (mini()) return sw() + covers() + days(files, rows);
  return two(all ? list() : `<h2 class="sec">${folName(S.fol)}</h2>${rows(some())}`, S.open ? `<div class="g-open">${backTo(all ? 'Folders' : folName(S.fol))}${reader(byId(S.open))}</div>` : all ? covers() : folder(backTo('Folders')), S.open ? 'f-' + S.open : 'g-' + S.fol); };
V.over = () => S.open ? reading(byId(S.open)) : S.fol !== 'all' ? `<div class="scroll" data-keep="g-${S.fol}" data-show="g-${S.fol}">${folder('')}</div><div class="edge"></div><button class="round back" data-back aria-label="Back">${ic('back')}</button>` : '';
V.pick = (n) => { S.fol = n; S.open = null; forget('list', 'g-' + n); paint(); };
V.back = () => { if (S.open) S.open = null; else S.fol = 'all'; paint(); };
boot('g');
