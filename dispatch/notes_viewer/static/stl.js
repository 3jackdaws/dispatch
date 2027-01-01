/* An STL model read as it arrives, binary or text: the corners of its triangles, and the box round them. In a worker of the page
 * (model.js starts one with an address), so a large file doesn't hold the page up, and never the file and the model in
 * memory both. Loads in node too, for the tests.
 */
(function (exports) {
  'use strict';

  const HEAD = 84, RECORD = 50; // a binary file: 80 bytes of anything, the number of triangles, then 50 bytes for each

  // Which of the two a file is. Many binary ones start with "solid" too, so the length its number of triangles gives goes first
  function kindOf(head, size) {
    const count = head.length >= HEAD ? new DataView(head.buffer, head.byteOffset).getUint32(80, true) : 0;
    if (head.length >= HEAD && size === HEAD + RECORD * count) return 'binary';
    const start = new TextDecoder().decode(head.subarray(0, 512));
    if (/^\uFEFF?\s*solid\b/i.test(start) && !start.includes('\0')) return 'text';
    return count ? 'binary' : null;
  }

  // Takes the file piece by piece (push), then says what is in it (end):
  // {positions: 9 numbers a triangle, triangles, min, max, short: the file ends before all it says it has}
  function reader(size) {
    let rest = new Uint8Array(0); // what has come and isn't read yet
    let kind = null, told = 0, seen = 0;
    let out = new Float32Array(0), n = 0;
    const min = [Infinity, Infinity, Infinity], max = [-Infinity, -Infinity, -Infinity];
    const v = new Float64Array(9);

    function triangle() { // v; one with a corner that is nowhere is left out
      for (let i = 0; i < 9; i++) if (!Number.isFinite(v[i])) return;
      if (n + 9 > out.length) { const more = new Float32Array(Math.max(9 * 4096, out.length * 2)); more.set(out); out = more; }
      for (let i = 0; i < 9; i++) {
        const a = i % 3, x = v[i];
        out[n++] = x;
        if (x < min[a]) min[a] = x;
        if (x > max[a]) max[a] = x;
      }
    }

    function binary(bytes) {
      const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
      let at = 0;
      for (; at + RECORD <= bytes.length && seen < told; at += RECORD, seen++) {
        for (let i = 0; i < 9; i++) v[i] = view.getFloat32(at + 12 + 4 * i, true); // after the normal
        triangle();
      }
      return bytes.subarray(at);
    }

    const decoder = new TextDecoder();
    const VERTEX = /vertex\s+(\S+)\s+(\S+)\s+(\S+)/gi;
    let words = '', corner = 0, closed = true; // closed: the last triangle's end was there
    function text(bytes, last) {
      words += decoder.decode(bytes, { stream: !last });
      // the last corner may not be all there: it waits for the next piece
      const cut = last ? words.length : Math.max(words.lastIndexOf('vertex'), words.lastIndexOf('VERTEX'), words.lastIndexOf('Vertex'));
      if (cut < 0) { words = words.slice(-16); return; }
      for (const m of words.slice(0, cut).matchAll(VERTEX)) {
        for (let i = 0; i < 3; i++) v[3 * corner + i] = Number(m[i + 1]);
        corner = (corner + 1) % 3;
        if (!corner) triangle();
      }
      if (last) closed = !corner && /endfacet/i.test(words.slice(words.toLowerCase().lastIndexOf('vertex')));
      words = words.slice(cut);
    }

    function join(a, b) {
      if (!a.length) return b;
      const both = new Uint8Array(a.length + b.length);
      both.set(a);
      both.set(b, a.length);
      return both;
    }

    function take(last) {
      if (!kind) {
        if (rest.length < 512 && !last) return;
        kind = kindOf(rest, size);
        if (!kind) throw new Error('This file isn’t an STL model.');
        if (kind === 'binary') {
          told = new DataView(rest.buffer, rest.byteOffset).getUint32(80, true);
          out = new Float32Array(9 * Math.min(told, Math.max(0, Math.floor((size - HEAD) / RECORD)))); // what it says, if the file has room for it
          rest = rest.subarray(HEAD);
        }
      }
      if (kind === 'binary') rest = binary(rest).slice();
      else { text(rest, last); rest = new Uint8Array(0); }
    }

    return {
      push(bytes) { rest = join(rest, bytes); take(false); },
      end() {
        take(true);
        if (!n) throw new Error('There are no triangles in this file.');
        return { positions: n === out.length ? out : out.slice(0, n), triangles: n / 9, min, max, short: kind === 'binary' ? seen < told : !closed };
      },
    };
  }

  Object.assign(exports, { kindOf, reader });
  if (typeof WorkerGlobalScope === 'undefined') return;

  // {url, size} -> {part: 0 to 1}..., then the model, or {error}
  self.onmessage = async (ev) => {
    const { url, size } = ev.data;
    try {
      const res = await fetch(url, { credentials: 'same-origin' });
      if (!res.ok) {
        let why = `Error ${res.status}`;
        try { why = (await res.json()).error || why; } catch (_) { /* not ours */ }
        throw new Error(why);
      }
      // the length as sent, unless that is the length compressed
      const total = (!res.headers.has('Content-Encoding') && Number(res.headers.get('Content-Length'))) || size;
      const model = reader(total), body = res.body.getReader();
      let got = 0, said = 0;
      for (;;) {
        const { done, value } = await body.read();
        if (done) break;
        model.push(value);
        got += value.length;
        if (total && got / total - said >= 0.01) self.postMessage({ part: Math.min(1, said = got / total) });
      }
      const all = model.end();
      self.postMessage({ model: all }, [all.positions.buffer]);
    } catch (e) {
      self.postMessage({ error: e instanceof RangeError ? 'This model is too large for this device’s memory.' : e.message || String(e) });
    }
  };
})(typeof module !== 'undefined' ? module.exports : (self.stl = {}));
