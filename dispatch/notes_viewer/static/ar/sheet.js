// The codes to print (/ar/tags, or ?only=<id> for a single one, to print or to save as a PDF): one card for each code, 5 cm wide with the white edge a reader needs, and a label that isn't in the code.
(async () => {
  const $ = (id) => document.getElementById(id);
  const res = await fetch('/api/ar/setup', { cache: 'no-store' });
  if (!res.ok) { $('about').textContent = 'The codes couldn’t be read.'; return; }
  const s = await res.json(), base = s.bases[0];
  if (!base) { $('about').textContent = 'There is no address for the codes yet: set the guest site’s host name first.'; return; }
  $('about').textContent = `They open ${base}/t/… and hold nothing but that address and a random id. Print at 100% (not “fit to page”); each code is 5 cm wide. Leave its white edge on.`;
  $('warn').hidden = s.guest.running;
  $('warn').textContent = `The guest site is off${s.guest.why ? ` (${s.guest.why})` : ''}: until it is on, a phone’s own camera app gets no answer from these.`;
  const only = new URLSearchParams(location.search).get('only');
  $('all').hidden = !only;
  for (const [id, t] of Object.entries(s.tags)) {
    if (only ? id !== only : t.on !== true) continue;
    const qr = qrcode(0, 'M');
    qr.addData(`${base}/t/${id}`);
    qr.make();
    const n = qr.getModuleCount(), svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg'), path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    let d = '';
    for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) if (qr.isDark(y, x)) d += `M${x},${y}h1v1h-1z`;
    svg.setAttribute('viewBox', `0 0 ${n} ${n}`);
    svg.setAttribute('shape-rendering', 'crispEdges');
    path.setAttribute('d', d);
    svg.append(path);
    const card = document.createElement('section'), name = document.createElement('b'), small = document.createElement('small');
    name.textContent = s.panels[t.panel]?.title || 'Spare';
    small.textContent = id;
    card.append(svg, name, small);
    if (!only) card.append(Object.assign(document.createElement('a'), { href: `?only=${id}`, textContent: 'Only this one' }));
    else document.title = `Code for ${name.textContent}`; // the PDF's name
    $('cards').append(card);
  }
  $('print').addEventListener('click', () => print());
})();
