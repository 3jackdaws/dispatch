/* A 3D model (.stl) on its page: turned with a drag, moved with two fingers or the right button, zoomed with a pinch or the
 * wheel. Loaded when a model is opened and not before (agent-files.js, model). Drawn with WebGL 2 as it is, no library: one
 * list of triangles, each lit by the side it shows. stl.js reads the file, in a worker. Drawn only when something changes.
 * Loads in a page (window.modelView) or in node for the tests (the arithmetic needs no page).
 */
(function (exports) {
  'use strict';

  // ---- the arithmetic. The model lies round 0, Z up, as printers have it. The camera looks at the point `at` from `far` away,
  // turned `yaw` round Z and lifted by `lift` (radians)

  const TAN = Math.tan(17 * Math.PI / 180); // half of what it sees up and down
  const START = { yaw: -0.6, lift: 0.5 }; // from the front, a little from its right and above
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];

  // Where right, up and back (to the camera) are on the model
  function axes({ yaw, lift }) {
    const s = Math.sin(yaw), c = Math.cos(yaw), u = Math.sin(lift), l = Math.cos(lift);
    return { right: [c, -s, 0], up: [s * u, c * u, l], back: [-s * l, -c * l, u] };
  }

  // As near as shows all of a box (its half sizes) with some room round it. aspect: width by height
  function fit(half, aspect, { yaw, lift } = START) {
    const { right, up, back } = axes({ yaw, lift });
    let far = 0;
    for (let i = 0; i < 8; i++) {
      const p = half.map((h, a) => (i >> a & 1 ? h : -h));
      far = Math.max(far, dot(p, back) + Math.max(Math.abs(dot(p, right)) / aspect, Math.abs(dot(p, up))) / TAN);
    }
    return { yaw, lift, far: far * 1.12, at: [0, 0, 0] };
  }

  const turn = (cam, dx, dy) => ({ ...cam, yaw: cam.yaw + dx, lift: Math.min(Math.PI / 2, Math.max(-Math.PI / 2, cam.lift + dy)) });

  // The model moved over the screen by a part of its height (dx to the right, dy down): what is held stays under the pointer
  function pan(cam, dx, dy) {
    const { right, up } = axes(cam), k = 2 * TAN * cam.far;
    return { ...cam, at: cam.at.map((x, i) => x - right[i] * dx * k + up[i] * dy * k) };
  }

  // k times nearer, the point under the pointer staying. x, y: how far that is from the middle, in parts of the height
  // (right, down). radius: the model's, for how near and far it goes
  function zoom(cam, k, x, y, radius) {
    const far = Math.min(radius * 40, Math.max(radius * 0.02, cam.far / k));
    const moved = pan(cam, -x, -y); // what is under the pointer is now looked at
    return { ...pan({ ...moved, far }, x, y), far };
  }

  // The camera as one matrix (columns first, as WebGL takes it)
  function matrix(cam, aspect, radius) {
    const { right, up, back } = axes(cam);
    const away = Math.hypot(...cam.at.map((x, i) => x + back[i] * cam.far));
    const far = away + radius * 1.01, near = Math.max(away - radius * 1.01, far / 5000);
    const sx = 1 / (TAN * aspect), sy = 1 / TAN, a = (far + near) / (near - far), b = 2 * far * near / (near - far);
    const m = [];
    for (let i = 0; i < 3; i++) m.push(right[i] * sx, up[i] * sy, back[i] * a, -back[i]);
    const [r, u, z] = [right, up, back].map((v) => -dot(v, cam.at)), d = z - cam.far; // where the model's middle is, from the camera
    m.push(r * sx, u * sy, d * a + b, -d);
    return m;
  }

  // 93 -> "93", 12.345 -> "12.35", 0.01234 -> "0.0123"
  const mm = (x) => String(Number(x >= 1 ? x.toFixed(2) : x.toPrecision(3)));
  const dimensions = (min, max) => `${max.map((x, i) => mm(x - min[i])).join(' × ')} mm`;

  Object.assign(exports, { axes, fit, turn, pan, zoom, matrix, dimensions });
  if (typeof document === 'undefined') return;

  // ---- on the page

  const ASK = 40 * 1024 * 1024; // bytes: a larger one is asked about before it is fetched, but on the Mac itself
  const MOST = matchMedia('(pointer: coarse)').matches ? 150 * 1024 * 1024 : 400 * 1024 * 1024; // more than this isn't shown
  const h = (tag, cls, ...kids) => { const e = Object.assign(document.createElement(tag), { className: cls }); e.append(...kids); return e; };
  const button = (text, onclick, cls = 'btn') => Object.assign(h('button', cls, text), { type: 'button', onclick });

  const VERTEX = `#version 300 es
    uniform mat4 camera; uniform vec3 middle; in vec3 corner; out highp vec3 place;
    void main() { place = corner - middle; gl_Position = camera * vec4(place, 1.0); }`;
  // the side a triangle shows, from how the place on it changes over the screen: the file's own normals are often wrong
  const FRAGMENT = `#version 300 es
    precision highp float;
    uniform vec3 colour, right, up, back; in highp vec3 place; out vec4 seen;
    void main() {
      vec3 n = normalize(cross(dFdx(place), dFdy(place)));
      vec3 side = vec3(dot(n, right), dot(n, up), dot(n, back));
      float key = max(dot(side, normalize(vec3(-0.45, 0.7, 0.65))), 0.0), fill = max(dot(side, normalize(vec3(0.8, -0.1, 0.45))), 0.0);
      seen = vec4(min(colour * (0.34 + 0.72 * key + 0.24 * fill), 1.0), 1.0);
    }`;

  function painter(canvas, model) {
    const gl = canvas.getContext('webgl2', { antialias: true, alpha: true });
    if (!gl) throw new Error('This browser can’t show 3D models (it has no WebGL 2).');
    const program = gl.createProgram();
    for (const [type, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]]) {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error('This device’s graphics can’t draw the model.');
    gl.useProgram(program);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, model.positions, gl.STATIC_DRAW);
    if (gl.getError() !== gl.NO_ERROR) throw new Error('This model is too large for this device’s graphics.');
    const corner = gl.getAttribLocation(program, 'corner'), at = (name) => gl.getUniformLocation(program, name);
    gl.enableVertexAttribArray(corner);
    gl.vertexAttribPointer(corner, 3, gl.FLOAT, false, 0, 0);
    gl.enable(gl.DEPTH_TEST);
    gl.uniform3fv(at('middle'), model.middle);
    const where = Object.fromEntries(['camera', 'colour', 'right', 'up', 'back'].map((n) => [n, at(n)]));
    return {
      draw(cam, colour) {
        gl.viewport(0, 0, canvas.width, canvas.height);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
        gl.uniformMatrix4fv(where.camera, false, matrix(cam, canvas.width / canvas.height, model.radius));
        for (const [name, v] of Object.entries(axes(cam))) gl.uniform3fv(where[name], v);
        gl.uniform3fv(where.colour, colour);
        gl.drawArrays(gl.TRIANGLES, 0, model.triangles * 3);
      },
      free() { const lose = gl.getExtension('WEBGL_lose_context'); if (lose) lose.loseContext(); },
    };
  }

  // Everything about one model on screen. Returns what ends it
  function stage(canvas, model, lost) {
    const paint = painter(canvas, model);
    const start = () => fit(model.half, canvas.clientWidth / canvas.clientHeight || 1);
    let cam = start(), moved = false, frame = 0, ended = false;

    const colour = () => getComputedStyle(canvas).color.match(/[\d.]+/g).slice(0, 3).map((x) => x / 255); // --model, as the theme has it
    const draw = () => {
      frame = 0;
      if (ended || !canvas.clientWidth) return;
      const k = Math.min(devicePixelRatio || 1, 2), w = Math.round(canvas.clientWidth * k), t = Math.round(canvas.clientHeight * k);
      if (canvas.width !== w || canvas.height !== t) { canvas.width = w; canvas.height = t; }
      paint.draw(cam, colour());
    };
    const redraw = () => { if (!frame && !ended) frame = requestAnimationFrame(draw); };
    const go = (next) => { cam = next; moved = true; redraw(); };
    const reset = () => { cam = start(); moved = false; redraw(); };

    // from the middle, in parts of the height
    const from = (x, y) => { const r = canvas.getBoundingClientRect(); return [(x - r.left - r.width / 2) / r.height, (y - r.top - r.height / 2) / r.height]; };
    const down = new Map(); // the fingers, or the mouse
    let grip = null, moving = false;
    const hold = () => {
      const [a, b] = [...down.values()];
      grip = !a ? null : b ? { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, gap: Math.hypot(a.x - b.x, a.y - b.y) } : { ...a, gap: 0 };
    };
    canvas.onpointerdown = (ev) => {
      if (down.size >= 2) return;
      if (!down.size) moving = ev.button > 0 || ev.shiftKey || ev.metaKey || ev.ctrlKey; // the right or the middle button, or a key held
      down.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
      canvas.setPointerCapture(ev.pointerId);
      canvas.classList.add('held');
      hold();
    };
    canvas.onpointermove = (ev) => {
      if (!down.has(ev.pointerId)) return;
      down.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
      const was = grip, tall = canvas.clientHeight;
      hold();
      const dx = (grip.x - was.x) / tall, dy = (grip.y - was.y) / tall;
      if (down.size === 2) {
        const near = was.gap && grip.gap ? zoom(cam, grip.gap / was.gap, ...from(was.x, was.y), model.radius) : cam;
        go(pan(near, dx, dy));
      } else go(moving ? pan(cam, dx, dy) : turn(cam, dx * Math.PI, dy * Math.PI));
    };
    const up = (ev) => { if (down.delete(ev.pointerId)) hold(); canvas.classList.toggle('held', down.size > 0); };
    canvas.onpointerup = up;
    canvas.onpointercancel = up;
    canvas.onlostpointercapture = up;
    canvas.oncontextmenu = (ev) => ev.preventDefault();
    canvas.ondblclick = reset;
    canvas.addEventListener('wheel', (ev) => { // a trackpad's pinch comes as one with ctrlKey, in smaller steps
      ev.preventDefault();
      const step = ev.deltaY * (ev.deltaMode ? 24 : 1);
      go(zoom(cam, Math.exp(-Math.max(-80, Math.min(80, step)) / (ev.ctrlKey ? 60 : 300)), ...from(ev.clientX, ev.clientY), model.radius));
    }, { passive: false });
    let pinched = 1;
    for (const type of ['gesturestart', 'gesturechange', 'gestureend']) { // Safari's own, for a trackpad; fingers are the pointers above
      canvas.addEventListener(type, (ev) => {
        ev.preventDefault();
        if (type === 'gesturechange' && !down.size) go(zoom(cam, ev.scale / pinched, ...from(ev.clientX, ev.clientY), model.radius));
        pinched = type === 'gesturechange' ? ev.scale : 1;
      }, { passive: false });
    }
    canvas.onkeydown = (ev) => {
      const way = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[ev.key];
      const k = { '+': 1.25, '=': 1.25, '-': 0.8 }[ev.key];
      if (ev.metaKey || ev.ctrlKey || ev.altKey || !(way || k || ev.key === '0')) return;
      ev.preventDefault();
      if (way) go(ev.shiftKey ? pan(cam, way[0] * 0.06, way[1] * 0.06) : turn(cam, way[0] * 0.15, way[1] * 0.15));
      else if (k) go(zoom(cam, k, 0, 0, model.radius));
      else reset();
    };
    canvas.addEventListener('webglcontextlost', (ev) => { // the phone took the graphics memory back
      ev.preventDefault();
      if (!ended) { end(); lost('The model was put away to save memory.'); }
    });

    const theme = matchMedia('(prefers-color-scheme: dark)');
    theme.addEventListener('change', redraw);
    const marks = new MutationObserver(redraw); // data-theme
    marks.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    const size = new ResizeObserver(() => { if (moved) redraw(); else reset(); });
    size.observe(canvas);
    function end() {
      if (ended) return;
      ended = true;
      cancelAnimationFrame(frame);
      theme.removeEventListener('change', redraw);
      marks.disconnect();
      size.disconnect();
      paint.free();
    }
    draw();
    return { end, reset };
  }

  // The model at url as an element for the page: {url, name, size (bytes), onMac, sized (words for the size), worker: stl.js's address}.
  // download: its link, which is there whether or not the model can be shown
  function show({ url, name, size, onMac, sized, worker, download }) {
    const note = h('div', 'model-note'), facts = h('p', 'model-facts');
    note.setAttribute('role', 'status');
    let live = null, reads = null;
    const whole = button('Reset view', () => live && live.reset());
    whole.hidden = true;
    const box = h('div', 'model-view', note);
    const all = h('div', 'model-page', box, h('div', 'model-foot', facts, h('div', 'model-buttons', whole, download)));

    const say = (text, ...more) => { note.replaceChildren(h('p', '', text), ...more); note.hidden = false; };
    const stop = () => { if (reads) reads.terminate(); reads = null; };
    const fail = (text) => { stop(); whole.hidden = true; facts.replaceChildren(); box.querySelectorAll('canvas').forEach((c) => c.remove()); say(text, button('Try again', load)); };

    function load() {
      stop();
      say('Loading the model…');
      reads = new Worker(worker);
      reads.onerror = (ev) => { ev.preventDefault(); fail('The model couldn’t be loaded.'); };
      reads.onmessage = ({ data }) => {
        if (data.part) { note.firstChild.textContent = data.part < 1 ? `Loading the model… ${Math.floor(100 * data.part)}%` : 'Drawing the model…'; return; }
        if (data.error) { fail(data.error); return; }
        stop();
        const { model } = data, { min, max } = model;
        model.half = max.map((x, i) => (x - min[i]) / 2);
        model.middle = max.map((x, i) => (x + min[i]) / 2);
        model.radius = Math.hypot(...model.half) || 1;
        const dims = dimensions(min, max), canvas = Object.assign(h('canvas', ''), { tabIndex: 0 }); // a new one each time: one that failed can't draw again
        canvas.setAttribute('role', 'img');
        canvas.setAttribute('aria-label', `${name}, ${dims}. Drag to turn it, or use the arrow keys; plus and minus zoom, 0 resets the view.`);
        box.prepend(canvas);
        try {
          live = stage(canvas, model, (why) => { live = null; fail(why); });
        } catch (e) { fail(e.message); return; }
        model.positions = null; // the graphics have it
        note.hidden = true;
        whole.hidden = false;
        const count = `${model.triangles.toLocaleString()} triangle${model.triangles === 1 ? '' : 's'}`;
        facts.replaceChildren(Object.assign(h('b', '', dims), { title: 'Width × depth × height (X × Y × Z). An STL file doesn’t say its unit: this takes it as millimetres, as printers do' }),
          h('span', '', count), ...(model.short ? [h('span', 'warn', 'The file ends early: part of the model is missing')] : []));
      };
      reads.postMessage({ url: new URL(url, location.href).href, size });
    }

    // gone from the page: the worker and the graphics memory go too
    let was = false;
    const gone = new ResizeObserver(() => {
      if (box.isConnected) { was = true; return; }
      if (!was) return;
      gone.disconnect();
      stop();
      if (live) live.end();
      live = null;
    });
    gone.observe(box);

    if (size > MOST) say(`This model is too large to show here (${sized}).`);
    else if (size > ASK && !onMac) say(`This is a large model (${sized}).`, button('Show it', load, 'btn primary'));
    else load();
    return all;
  }

  Object.assign(exports, { show });
})(typeof module !== 'undefined' ? module.exports : (window.modelView = {}));
