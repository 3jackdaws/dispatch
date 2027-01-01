// Finds QR codes in the camera's frames, off the page's own thread. In: {bitmap | image, w, h, part: [x, y, width, height] of the
// frame that is looked at, as parts of it}. Out: {codes: [{text, at: [[x, y] x 4]}], ms},
// the corners from the code's own top left, clockwise, as parts of the frame's width and height. Nothing goes anywhere else from here.
let ready = null, canvas = null, ctx = null;

self.onmessage = async (ev) => {
  const m = ev.data;
  if (m.reader) {
    importScripts(m.reader);
    ready = ZXingWASM.prepareZXingModule({ overrides: { locateFile: (name) => (name.endsWith('.wasm') ? m.wasm : name) }, fireImmediately: true })
      .then(() => self.postMessage({ ready: true, draws: typeof OffscreenCanvas !== 'undefined' && !!new OffscreenCanvas(1, 1).getContext('2d') }),
        (err) => self.postMessage({ broken: String(err) }));
    return;
  }
  const from = performance.now();
  let image = m.image, codes = [];
  try {
    if (m.bitmap) {
      if (!canvas || canvas.width !== m.w || canvas.height !== m.h) {
        canvas = new OffscreenCanvas(m.w, m.h);
        ctx = canvas.getContext('2d', { willReadFrequently: true });
      }
      const [x, y, w, h] = m.part, bw = m.bitmap.width, bh = m.bitmap.height;
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(m.bitmap, x * bw, y * bh, w * bw, h * bh, 0, 0, m.w, m.h);
      m.bitmap.close();
      image = ctx.getImageData(0, 0, m.w, m.h);
    }
    const found = await ZXingWASM.readBarcodes(image, {
      formats: ['QRCode'], maxNumberOfSymbols: 8, tryHarder: true, tryRotate: false, tryInvert: false, tryDownscale: true, textMode: 'Plain',
    });
    codes = found.filter((c) => c.isValid && c.text).map((c) => {
      const p = c.position;
      return { text: c.text.slice(0, 2000), at: [p.topLeft, p.topRight, p.bottomRight, p.bottomLeft].map((q) => [m.part[0] + (q.x / m.w) * m.part[2], m.part[1] + (q.y / m.h) * m.part[3]]) };
    });
  } catch (_) { /* a frame that couldn't be read: the next one */ }
  self.postMessage({ codes, ms: performance.now() - from });
};
