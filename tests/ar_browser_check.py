"""The camera page in a headless browser, with a stand-in camera that films rendered codes, a stand-in Home Assistant and both sites on this
Mac. Not a part of `make test`: it needs Playwright's browsers and node.

  .venv/bin/python tests/ar_browser_check.py [folder for pictures] [sweep|guest|owner|webkit ...]
"""
import base64
import concurrent.futures as cf
import json
import math
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageFilter
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import ar_fakes as fake  # noqa: E402
from ar_fakes import DESK, LAMP, LOCK, UNKNOWN, VACUUM  # noqa: E402
from dispatch import places  # noqa: E402
from dispatch.notes_viewer import files, server  # noqa: E402
from dispatch.notes_viewer.ar import guest, routes, store  # noqa: E402
from test_notes_viewer_ar import certificate  # noqa: E402

TOKEN = "t" * 32
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp())
QR = "const q=eval(require('fs').readFileSync(process.argv[1],'utf8')+';qrcode');const o={};for(const t of JSON.parse(process.argv[2])){const c=q(0,'M');c.addData(t);c.make();const n=c.getModuleCount();o[t]=[...Array(n)].map((_,y)=>[...Array(n)].map((_,x)=>c.isDark(y,x)?1:0))}console.log(JSON.stringify(o))"


def free():
    with socket.create_server(("127.0.0.1", 0)) as s:
        return s.getsockname()[1]


def codes(texts):
    """{text: picture of the code with its white edge (4 modules), 8 px a module}"""
    out = json.loads(subprocess.run(["node", "-e", QR, str(ROOT / "dispatch/notes_viewer/static/vendor/qrcode.js"), json.dumps(texts)], check=True, capture_output=True, text=True).stdout)
    return {t: Image.fromarray(np.kron(np.pad(1 - np.array(m, np.uint8), 4, constant_values=1) * 215 + 25, np.ones((8, 8), np.uint8)).astype(np.uint8)) for t, m in out.items()}


def put(frame, code, x, y, side, yaw=0.0, pitch=0.0, roll=0.0):
    """Draws the code (its black part side px wide seen straight on) centred on x, y and turned so many degrees, as a camera sees it."""
    n = code.width / 8
    half = side * n / (n - 8) / 2
    f = 0.8 * max(frame.size)
    a, b, c = (math.radians(v) for v in (yaw, pitch, roll))
    at = []
    for u, v in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        px, py, pz = u * half, v * half, 0.0
        px, py = px * math.cos(c) - py * math.sin(c), px * math.sin(c) + py * math.cos(c)
        px, pz = px * math.cos(a), px * math.sin(a)
        py, pz = py * math.cos(b) - pz * math.sin(b), py * math.sin(b) + pz * math.cos(b)
        k = f / (f + pz)
        at.append((x + px * k, y + py * k))
    w = code.width
    rows = []
    for (X, Y), (u, v) in zip(at, ((0, 0), (w, 0), (w, w), (0, w))):
        rows += [[X, Y, 1, 0, 0, 0, -u * X, -u * Y, u], [0, 0, 0, X, Y, 1, -v * X, -v * Y, v]]
    m = np.array(rows, float)
    h = np.linalg.solve(m[:, :8], m[:, 8])
    big = code.resize((w, w))
    if side < w * 0.6:  # as a lens would: no finer than the camera's own pixels
        big = code.filter(ImageFilter.BoxBlur(max(0, w / (2 * half) / 2 - 0.5)))
    layer = big.transform(frame.size, Image.Transform.PERSPECTIVE, tuple(h), Image.Resampling.BICUBIC)
    mask = Image.new("L", code.size, 255).transform(frame.size, Image.Transform.PERSPECTIVE, tuple(h), Image.Resampling.BILINEAR)
    frame.paste(layer, (0, 0), mask)


def scene(size, seed=1):
    """A dull, busy background: a gradient with soft blotches."""
    rng = np.random.default_rng(seed)
    small = Image.fromarray(rng.integers(40, 200, (size[1] // 60, size[0] // 60), np.uint8)).resize(size, Image.Resampling.BICUBIC)
    return small.filter(ImageFilter.GaussianBlur(6))


def film(path, size, frames, draw, noise=5):
    """A y4m film for Chromium's stand-in camera, which plays it round and round."""
    rng = np.random.default_rng(2)
    back = scene(size)
    grain = [rng.normal(0, noise, (size[1], size[0])) for _ in range(6)]
    with open(path, "wb") as f:
        f.write(f"YUV4MPEG2 W{size[0]} H{size[1]} F30:1 Ip A1:1 C420mpeg2\n".encode())
        grey = bytes([128]) * (size[0] * size[1] // 2)
        for i in range(frames):
            im = back.copy()
            draw(im, i)
            f.write(b"FRAME\n" + np.clip(np.asarray(im, float) + grain[i % 6], 16, 235).astype(np.uint8).tobytes() + grey)


class Stand:
    """Both sites and the house for one check."""

    def __init__(self):
        self.dir = Path(tempfile.mkdtemp())
        self.port = free()
        cert, key = certificate(self.dir)
        self.store, self.panels, self.house = fake.make(self.dir, {"port": self.port, "cert": str(cert), "key": str(key)})
        self.base = f"https://tags.test:{self.port}"
        self.guest = guest.Guest(self.store, self.panels)
        self.guest.look()
        assert self.guest.status()["running"], self.guest.status()


def browser(p, stand, video, role, size=(390, 844), engine="chromium"):
    args = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", f"--host-resolver-rules=MAP tags.test 127.0.0.1"]
    b = p.chromium.launch(args=args + ([f"--use-file-for-fake-video-capture={video}"] if video else []))
    c = b.new_context(viewport={"width": size[0], "height": size[1]}, device_scale_factor=2, has_touch=True, ignore_https_errors=True, permissions=["camera"] if video else [])
    page = c.new_page()
    page.problems = []
    page.on("console", lambda m: page.problems.append(m.text) if m.type == "error" and "401" not in m.text else None)
    page.on("pageerror", lambda e: page.problems.append(str(e)))
    return b, page


# ---- the checks


def check_sweep(p, stand):
    """The smallest code that is found, straight on and turned, sharp and blurred. Sizes: the code's black part in the frame that is looked at."""
    b, page = browser(p, stand, None, "guest")
    page.goto(f"{stand.base}/t/{LAMP}")
    text = f"https://tags.example.net/t/{LAMP}"  # as long as a real one
    code = codes([text])[text]
    page.evaluate("""() => new Promise((done, no) => { const s = document.querySelector('script[data-scan]').dataset; window.w = new Worker(s.scan);
        w.onmessage = (e) => (e.data.ready ? done() : no(e.data.broken)); w.postMessage({ reader: new URL(s.reader, location.href).href, wasm: new URL(s.wasm, location.href).href }); })""")
    look = """([b64, W, H]) => new Promise((done) => { const raw = atob(b64), d = new Uint8ClampedArray(W * H * 4);
        for (let i = 0; i < raw.length; i++) { d[4 * i] = d[4 * i + 1] = d[4 * i + 2] = raw.charCodeAt(i); d[4 * i + 3] = 255; }
        w.onmessage = (e) => done(e.data); w.postMessage({ image: new ImageData(d, W, H), w: W, h: H, part: [0, 0, 1, 1] }); })"""
    rng = np.random.default_rng(3)
    out, W, H, times = {}, 1280, 720, []
    for name, turn, blur in (("straight", (0, 0), 0), ("tilt 30", (30, 0), 0), ("tilt 45", (0, 45), 0), ("tilt 60", (60, 0), 0), ("rolled 30", (0, 0, 30), 0),
                             ("blur 1 px", (0, 0), 1), ("blur 2 px", (0, 0), 2)):
        for _ in (0,):
            best = None
            for side in (400, 200, 140, 110, 90, 80, 70, 64, 58, 52, 46, 40, 34):
                hits, off = 0, 0
                for k in range(5):
                    im = scene((W, H), k)
                    x, y = 500 + 40 * k + 0.3 * k, 360 + 0.4 * k
                    put(im, code, x, y, side, *turn)
                    if blur:
                        im = im.filter(ImageFilter.GaussianBlur(blur))
                    raw = np.clip(np.asarray(im, float) + rng.normal(0, 5, (H, W)), 0, 255).astype(np.uint8).tobytes()
                    got = page.evaluate(look, [base64.b64encode(raw).decode(), W, H])
                    times.append(got["ms"])
                    if got["codes"]:
                        hits += 1
                        xs, ys = zip(*got["codes"][0]["at"])
                        off = max(off, math.hypot(sum(xs) / 4 * W - x, sum(ys) / 4 * H - y) if turn == (0, 0) else 0)
                if hits < 5:
                    break
                best = (side, round(off, 1))
            out[name] = best
    b.close()
    return {"smallest side in px found 5 of 5 times, and how far off its middle was": out, "ms a frame": round(sum(times) / len(times), 1)}


def panel(page, key):
    return page.locator(f'.panel[data-key="{key}"]')


def check_guest(p, stand):
    """The scanned code's panel at once, then the camera: several codes, following, a hidden code, one that isn't ours, an action."""
    size = (720, 1280)
    t = [f"{stand.base}/t/{i}" for i in (LAMP, DESK, LOCK)] + ["https://evil.example/x"]
    q = codes(t)
    path = stand.dir / "guest.y4m"

    def draw(im, i):
        a = 2 * math.pi * i / 120
        put(im, q[t[0]], 250 + 110 * math.sin(a), 560 + 40 * math.sin(2 * a), 130 + 40 * math.cos(a), 35 * math.sin(a), 0, 8 * math.sin(a))
        put(im, q[t[1]], 500, 900, 150, 0, 25)
        put(im, q[t[2]], 150, 1100, 120)
        if i < 60:
            put(im, q[t[3]], 560, 300, 120)
    film(path, size, 120, draw)
    b, page = browser(p, stand, path, "guest")
    posts = []
    page.on("request", lambda r: posts.append((r.method, r.url.split(":", 2)[-1], len(r.post_data_buffer or b""))) if r.method != "GET" else None)
    from0 = time.monotonic()
    page.goto(f"{t[1]}")
    panel(page, DESK).get_by_text("Left").wait_for()
    out = {"scanned panel shown after (s)": round(time.monotonic() - from0, 2), "it is at the bottom": page.locator("#dock .panel").count() == 1}
    page.screenshot(path=OUT / "guest-start.png")
    page.locator("#start").click()
    page.wait_for_selector(f'#stage .panel[data-key="{DESK}"]')
    out["it moved to its code"] = page.locator("#dock .panel").count() == 0
    panel(page, LAMP).get_by_role("switch").wait_for()
    panel(page, LOCK).get_by_text("Not available").wait_for()
    page.locator(".brief", has_text="https://evil.example/x").wait_for()
    page.wait_for_timeout(500)
    page.screenshot(path=OUT / "guest-codes.png")
    out["links on the page"] = page.locator("a").evaluate_all("(a) => a.map((x) => x.href)")
    start = page.evaluate("({...arStats})")
    moves = page.evaluate("""(key) => new Promise((done) => { const el = document.querySelector(`.panel[data-key="${key}"]`), t = AR.tracks, out = []; let last = performance.now(), gaps = [];
        const from = last; const step = (now) => { gaps.push(now - last); last = now; const k = t.get(key); if (k && k.now) { const r = el.getBoundingClientRect(), mid = k.at.reduce((s, p) => s + p[0], 0) / 4;
        out.push([mid - k.now.x, r.width, Math.max(8 - r.left, r.right - innerWidth + 8)]); } if (now - from < 4000) requestAnimationFrame(step); else done({ out, gaps }); }; requestAnimationFrame(step); })""", LAMP)
    end = page.evaluate("({...arStats})")
    lag = [abs(m[0]) for m in moves["out"]]
    gaps = sorted(moves["gaps"][1:])
    out["codes looked for, times a second"] = round((end["frames"] - start["frames"]) / 4, 1)
    out["ms a look, at size"] = [round(end["ms"], 1), end["size"]]
    out["page's frame gap ms, middle and 99%"] = [round(gaps[len(gaps) // 2], 1), round(gaps[int(len(gaps) * 0.99)], 1)]
    out["panel behind its moving code, CSS px, mean and most"] = [round(sum(lag) / len(lag), 1), round(max(lag), 1)]
    out["panel past the screen's edge, most"] = round(max(m[2] for m in moves["out"]), 1)
    still = page.evaluate("""(key) => new Promise((done) => { const el = document.querySelector(`.panel[data-key="${key}"]`), xs = [], ys = []; const from = performance.now();
        const step = (now) => { const r = el.getBoundingClientRect(); xs.push(r.left); ys.push(r.top); if (now - from < 2000) requestAnimationFrame(step); else done([Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys)]); }; requestAnimationFrame(step); })""", DESK)
    out["shake of a still code's panel, CSS px"] = [round(v, 2) for v in still]
    stand.house.lag = 4  # a lamp that says for 4 s that it is still on
    at = panel(page, LAMP).get_by_role("switch").bounding_box()
    page.mouse.click(at["x"] + 50, at["y"] + 60)
    page.wait_for_function("(k) => document.querySelector(`#stage .panel[data-key=\"${k}\"] [role=switch]`).getAttribute('aria-checked') === 'false'", arg=LAMP)
    page.wait_for_timeout(2500)
    out["after 2.5 s it still says off"] = panel(page, LAMP).get_by_role("switch").get_attribute("aria-checked") == "false"
    out["it has brightness (it may not)"] = panel(page, LAMP).get_by_role("slider").count()
    page.screenshot(path=OUT / "guest-pinned.png")
    out["house was asked for"] = stand.house.calls
    out["sent"] = posts
    out["owner's things on the page"] = page.get_by_text("Identify").count() + page.get_by_text("Set up").count()
    out["problems"] = page.problems
    b.close()
    return out


SHELF = {  # codes close to each other, in a 720 x 1280 frame: (code, x, y, side)
    "two side by side": [(LAMP, 240, 640, 130), (DESK, 440, 640, 130)],
    "two above each other": [(LAMP, 340, 520, 130), (VACUUM, 340, 720, 130)],
    "four in a square": [(LAMP, 240, 540, 130), (DESK, 440, 540, 130), (VACUUM, 240, 740, 130), (fake.PRINTER, 440, 740, 130)],
    "the printed sheet": [(k, 180 + 180 * (i % 3), 400 + 210 * (i // 3), 125) for i, k in enumerate((LAMP, DESK, VACUUM, fake.PRINTER, LOCK, fake.HEAT, UNKNOWN))],
    "apart": [(LAMP, 330, 300, 120), (VACUUM, 380, 980, 120)],
}


def check_follow(p, stand):
    """How well a panel keeps to its code: against the frame on the screen at that moment, moving and still; and how small a code is found by the page."""
    out = {}
    text = f"{stand.base}/t/{LAMP}"
    q = codes([text])[text]
    record = """(ms) => new Promise((done) => { const from = performance.now(), now = [], frames = []; let n = -1;
        const step = (t) => { const k = [...AR.tracks.values()].find((x) => x.now); if (k) { now.push([t, k.now.x, k.now.top]); if (arStats.frames !== n && k.last > performance.now() - 40) { n = arStats.frames; frames.push([arStats.grabbed, k.at.reduce((s, q) => s + q[0], 0) / 4, Math.min(...k.at.map((q) => q[1]))]); } }
          if (t - from < ms) requestAnimationFrame(step); else done({ now, frames, stats: { ...arStats } }); }; requestAnimationFrame(step); })"""
    for name, frames, where in (("slow, 100 px a second", 120, lambda i: (360 + 90 * math.sin(2 * math.pi * i / 120), 640)),
                                ("fast, 500 px a second", 60, lambda i: (360 + 230 * math.sin(2 * math.pi * i / 60), 640)),
                                ("a hand's tremble", 60, lambda i: (360 + 2 * math.sin(2 * math.pi * i / 6), 640 + 1.5 * math.sin(2 * math.pi * i / 5))),
                                ("still", 12, lambda i: (360, 640))):
        path = stand.dir / "follow.y4m"
        film(path, (720, 1280), frames, lambda im, i, where=where: put(im, q, *where(i), 120))
        b, page = browser(p, stand, path, "guest")
        page.goto(f"{stand.base}/t/{DESK}")
        page.locator("#start").click()
        page.wait_for_selector(f'#stage .panel[data-key="{LAMP}"]')
        page.wait_for_timeout(1200)
        got = page.evaluate(record, 4000)
        seen, now = np.array(got["frames"]), np.array(got["now"])
        at = np.searchsorted(seen[:, 0], now[:, 0], "right") - 1  # the frame that was on the screen then
        ok = at >= 0
        off = np.hypot(now[ok, 1] - seen[at[ok], 1], (now[ok, 2] - seen[at[ok], 2]))
        out[name] = {"off its code, CSS px, mean and 95%": [round(float(off.mean()), 1), round(float(np.percentile(off, 95)), 1)],
                     "step between frames, 95%": round(float(np.percentile(np.hypot(np.diff(now[:, 1]), np.diff(now[:, 2])), 95)), 2), "looks a second": round(len(seen) / 4, 1)}
        b.close()
    best = None
    for side in (80, 70, 62, 54, 47, 41, 36, 31, 27, 24):  # the page itself, with its zoomed look: in the middle of a 720 x 1280 frame
        path = stand.dir / "small.y4m"
        film(path, (720, 1280), 12, lambda im, i, side=side: put(im, q, 360.4, 640.3, side))
        b, page = browser(p, stand, path, "guest")
        page.goto(f"{stand.base}/t/{DESK}")
        page.locator("#start").click()
        try:
            page.wait_for_selector(f'#stage .panel[data-key="{LAMP}"]', timeout=4000)
            page.wait_for_timeout(2500)
            steady = page.locator(f'#stage .panel[data-key="{LAMP}"]').count() == 1
        except Exception:  # noqa: BLE001
            steady = False
        b.close()
        if not steady:
            break
        best = side
    out["smallest code found and held in the middle, px of its black part"] = best
    return out


def check_crowd(p, stand, only=None):
    """Codes close together, in a hand that shakes a little: how much of any panel's code is under another code's panel, and what flickers."""
    out = {}
    for name, put_at in SHELF.items():
        texts = [f"{stand.base}/t/{k}" for k, *_ in put_at]
        q = codes(texts)
        path = stand.dir / "crowd.y4m"

        def draw(im, i):
            a = 2 * math.pi * i / 60
            for text, (_, x, y, side) in zip(texts, put_at):
                put(im, q[text], x + 5 * math.sin(a), y + 4 * math.cos(2 * a), side)
        film(path, (720, 1280), 60, draw)
        b, page = browser(p, stand, path, "guest")
        page.goto(f"{stand.base}/t/{put_at[0][0]}")
        page.locator("#start").click()
        page.wait_for_function("(n) => document.querySelectorAll('#stage .panel').length === n", arg=len(put_at))
        page.wait_for_timeout(1800)
        got = page.evaluate("""() => new Promise((done) => { const from = performance.now(); let code = 0, pair = 0, changes = 0, was = null, leap = 0, at = new Map();
            const over = (a, b) => Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) * Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
            const step = (now) => { const all = [...document.querySelectorAll('#stage .panel')].map((e) => ({ key: e.dataset.key, small: e.classList.contains('small'), box: e.getBoundingClientRect() }));
              for (const a of all) { for (const [k, t] of AR.tracks) if (k !== a.key) { const xs = t.at.map((q) => q[0]), ys = t.at.map((q) => q[1]), c = { left: Math.min(...xs), right: Math.max(...xs), top: Math.min(...ys), bottom: Math.max(...ys) };
                  code = Math.max(code, over(a.box, c) / ((c.right - c.left) * (c.bottom - c.top))); }
                for (const b of all) if (b !== a) pair = Math.max(pair, over(a.box, b.box) / Math.min(a.box.width * a.box.height, b.box.width * b.box.height));
                const p = at.get(a.key); if (p) leap = Math.max(leap, Math.hypot(a.box.left - p.left, a.box.top - p.top)); at.set(a.key, a.box); }
              const now1 = all.map((a) => a.key + a.small).sort().join(); if (was !== null && was !== now1) changes += 1; was = now1;
              if (now - from < 3000) requestAnimationFrame(step); else done({ large: all.filter((a) => !a.small).length, chips: all.filter((a) => a.small).length, 'most of a code under another panel': +code.toFixed(2), 'panels over each other': +pair.toFixed(2), changes, 'most px in a frame': +leap.toFixed(1) }); };
            requestAnimationFrame(step); })""")
        page.screenshot(path=OUT / f"crowd-{name.replace(' ', '-')}.png")
        if name == "the printed sheet":
            chip = page.locator("#stage .panel.small").first
            key, box = chip.get_attribute("data-key"), chip.bounding_box()
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            page.wait_for_selector(f'#dock .panel[data-key="{key}"]')
            page.wait_for_timeout(900)
            page.screenshot(path=OUT / "crowd-chip-tapped.png")
        out[name] = {**got, **({"problems": page.problems} if page.problems else {})}
        b.close()
    return out


IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.3 Mobile/15E148 Safari/604.1"
TURNS = {  # name: (screen, the frames as they come, quarters clockwise the camera has turned the picture, user agent)
    "upright": ((390, 844), (720, 1280), 0, None), "a quarter": ((390, 844), (1280, 720), 1, None), "half": ((390, 844), (720, 1280), 2, None), "three quarters": ((390, 844), (1280, 720), 3, None),
    "landscape": ((844, 390), (1280, 720), 0, None), "landscape, a quarter": ((844, 390), (720, 1280), 1, None), "landscape, half": ((844, 390), (1280, 720), 2, None),
    "landscape, three quarters": ((844, 390), (720, 1280), 3, None),
    **{f"open iPhone, {n}": ((669, 869), (720, 1280) if n % 2 == 0 else (1280, 720), n, IPHONE) for n in range(4)},
    "open iPhone, landscape": ((951, 669), (720, 1280), 3, IPHONE),
    "open iPhone, drawn other than shown": ((669, 869), (720, 1280), 2, IPHONE),  # the frames come upright, and a canvas gets them upside down
}


def check_turned(p, stand, only=lambda n: "open" not in n and "landscape" not in n):
    """A camera whose frames come on their side or upside down: after the turn, each panel's code is where the picture has it."""
    out = {}
    text = f"{stand.base}/t/{LAMP}"
    q = codes([text])[text]
    for name, (screen, size, quarters, agent) in TURNS.items():
        if not only(name):
            continue
        real = size if quarters % 2 == 0 else size[::-1]  # the picture as it should be
        where = (round(real[0] * 0.42), round(real[1] * 0.56))
        path = stand.dir / "turned.mjpeg"
        frames = []
        for i in range(8):
            im = scene(real, 3)
            put(im, q, *where, 130, 25, 0)
            frames.append(im.rotate(-90 * (0 if "drawn other" in name else quarters), expand=True))
        with open(path, "wb") as f:  # as Motion JPEG: Chromium gives it as it is
            for im in frames:
                im.convert("RGB").save(f, "JPEG", quality=92)
        b = p.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--host-resolver-rules=MAP tags.test 127.0.0.1", f"--use-file-for-fake-video-capture={path}"])
        c = b.new_context(viewport={"width": screen[0], "height": screen[1]}, device_scale_factor=2, has_touch=True, is_mobile=True, ignore_https_errors=True, permissions=["camera"], **({"user_agent": agent} if agent else {}))
        page = c.new_page()
        page.add_init_script(f"const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices); let n = 0; navigator.mediaDevices.getUserMedia = (o) => {{ window.starts = ++n; return real({{ video: {{ width: {size[0]}, height: {size[1]} }} }}); }};")
        page.add_init_script("if (!sessionStorage.old) { sessionStorage.old = 1; for (const s of ['open', 'closed']) for (const w of ['upright', 'landscape']) for (const f of ['wide', 'tall']) localStorage.setItem('ar-turn', JSON.stringify({ [`${s} ${w} ${f}`]: 3 })); }")
        if "drawn other" in name:
            page.add_init_script("""const d = CanvasRenderingContext2D.prototype.drawImage; CanvasRenderingContext2D.prototype.drawImage = function (s, ...a) { if (!(s instanceof HTMLVideoElement)) return d.call(this, s, ...a);
                this.save(); this.translate(a[2], a[3]); this.rotate(Math.PI); d.call(this, s, ...a); this.restore(); };""")
        problems = []
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.goto(f"{stand.base}/t/{DESK}")
        page.locator("#start").click()
        page.wait_for_selector("body.live")
        first = page.evaluate("AR.turned()")
        page.wait_for_selector(f'#stage .panel[data-key="{LAMP}"]')
        page.wait_for_timeout(2600)
        got = {"at first": first, "by itself": page.evaluate("[AR.turned(), AR.details().turnBy, AR.details().codeLies]"), "offered": page.locator("#offer").is_visible(), "starts": page.evaluate("starts"), "frames": page.evaluate("[AR.details().videoW, AR.details().videoH]")}
        if got["offered"]:
            page.screenshot(path=OUT / f"turned-offer-{quarters}.png")
            page.locator("#offer").get_by_role("button", name="Rotate").click()
        while page.evaluate("AR.turned()") != quarters:
            page.get_by_role("button", name="Rotate the picture").click()
            got["taps"] = got.get("taps", 0) + 1
        page.wait_for_timeout(900)
        k = max(screen[0] / real[0], screen[1] / real[1])
        want = [where[0] * k + (screen[0] - real[0] * k) / 2, where[1] * k + (screen[1] - real[1] * k) / 2]
        at, now, box, lean, shown = page.evaluate("""(key) => { const t = AR.tracks.get(key), r = document.querySelector(`.panel[data-key="${key}"]`).getBoundingClientRect(), v = document.querySelector('#view').getBoundingClientRect();
            return [t.at, t.now, [r.left, r.top, r.right, r.bottom], Math.atan2(t.at[1][1] - t.at[0][1], t.at[1][0] - t.at[0][0]) * 57.3, [v.left, v.top, v.width, v.height]]; }""", LAMP)
        mid = [sum(a[i] for a in at) / 4 for i in (0, 1)]
        got["code is off its place, px"] = round(math.hypot(mid[0] - want[0], mid[1] - want[1]), 1)
        got["code leans, degrees"] = round(lean)
        got["panel's yaw (0 to 24, to the right)"] = round(now["yaw"])
        got["picture fills the screen"] = shown[0] <= 0 and shown[1] <= 0 and shown[0] + shown[2] >= screen[0] - 0.01 and shown[1] + shown[3] >= screen[1] - 0.01
        got["panel touches the code's column or row"] = box[0] <= mid[0] <= box[2] or box[1] <= mid[1] <= box[3]
        import io
        shot = np.asarray(Image.open(io.BytesIO(page.screenshot(path=OUT / f"turned-{name.replace(' ', '-').replace(',', '')}.png"))).convert("L").resize(screen), float)
        im = frames[0].rotate(90 * (0 if "drawn other" in name else quarters), expand=True).resize((round(real[0] * k), round(real[1] * k)))
        dx, dy = (im.width - screen[0]) // 2, (im.height - screen[1]) // 2
        true = np.asarray(im.crop((dx, dy, dx + screen[0], dy + screen[1])), float)
        x, y = (int(v) for v in mid)
        r = 30
        got["screen at the code against the true picture"] = round(float(np.corrcoef(shot[y - r:y + r, x - r:x + r].ravel(), true[y - r:y + r, x - r:x + r].ravel())[0, 1]), 2)
        page.reload()
        page.locator("#start").click()
        page.wait_for_selector(f'#stage .panel[data-key="{LAMP}"]')
        got["remembered"] = page.evaluate("AR.turned()") == quarters
        got["drawn a second, ms each"] = page.evaluate("[AR.details().drawnRate, AR.details().drawMs]")
        if name == "open iPhone, 1":
            page.get_by_role("button", name="Rotate the picture").click()
            page.wait_for_timeout(2000)
            got["2 s after the arrow (2, chosen, and it is offered)"] = [*page.evaluate("[AR.turned(), AR.details().turnBy]"), page.locator("#offer").is_visible()]
            page.evaluate("AR.automatic()")
            got["after Automatic"] = page.evaluate("[AR.turned(), AR.details().turnBy]")
            page.wait_for_timeout(1500)
            got["and then"] = page.evaluate("[AR.turned(), AR.details().turnBy]")
            # turned to landscape: another screen, so its own turn, and the stream is started again
            before = page.evaluate("starts")
            page.set_viewport_size({"width": 951, "height": 669})
            page.wait_for_timeout(2500)
            got["started again after the screen turned"] = page.evaluate("starts") > before
            page.evaluate("""() => { window.given = []; const f = navigator.mediaDevices.getUserMedia; navigator.mediaDevices.getUserMedia = async (o) => { const s = await f(o); await new Promise((r) => setTimeout(r, 900)); given.push(s); return s; }; }""")
            for w, h in ((669, 869), (951, 669), (669, 869), (951, 669)):  # turned to and fro faster than the camera starts
                page.set_viewport_size({"width": w, "height": h})
                page.wait_for_timeout(700)
            page.wait_for_timeout(3000)
            got["cameras running after it was turned to and fro"] = page.evaluate("given.filter((s) => s.getTracks().some((t) => t.readyState === 'live')).length")
            got["and still finds the code"] = page.evaluate("performance.now() - AR.tracks.get('%s').last < 300" % LAMP)
        if problems:
            got["problems"] = problems
        out[name] = got
        b.close()
    return out


def check_leaning(p, stand):
    """Frames of the right shape with the picture in them on its side: only the codes can tell. Offered once, not again after No, and not for an upright code."""
    out = {}
    text = f"{stand.base}/t/{LAMP}"
    q = codes([text])[text]
    for name, roll in (("clockwise", 90), ("counter-clockwise", -90), ("upright", 0), ("a little", 30), ("upside down", 180)):
        path = stand.dir / "lean.y4m"
        film(path, (720, 1280), 30, lambda im, i, roll=roll: put(im, q, 360, 640, 140, 0, 0, roll))
        b = p.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--host-resolver-rules=MAP tags.test 127.0.0.1", f"--use-file-for-fake-video-capture={path}"])
        page = b.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True, ignore_https_errors=True, permissions=["camera"]).new_page()
        page.add_init_script("const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices); navigator.mediaDevices.getUserMedia = () => real({ video: { width: 720, height: 1280 } });")
        page.goto(f"{stand.base}/t/{DESK}")
        page.locator("#start").click()
        page.wait_for_selector(f'#stage .panel[data-key="{LAMP}"]')
        page.wait_for_timeout(2500)
        got = {"offered": page.locator("#offer").is_visible()}
        if got["offered"]:
            page.screenshot(path=OUT / f"lean-{name}.png")
            page.locator("#offer").get_by_role("button", name="No").click()
            page.wait_for_timeout(1800)
            got["again after No"] = page.locator("#offer").is_visible()
            page.reload()
            page.locator("#start").click()
            page.locator("#offer").get_by_role("button", name="Rotate").click()
            page.wait_for_timeout(1500)
            got["leans after Rotate"] = page.evaluate("(k) => { const a = AR.tracks.get(k).at; return Math.round(Math.atan2(a[1][1] - a[0][1], a[1][0] - a[0][0]) * 57.3); }", LAMP)
            got["offered again"] = page.locator("#offer").is_visible()
        out[name] = got
        b.close()
    return out


def check_refused(p, stand):
    """The camera refused: the scanned panel still works."""
    b, page = browser(p, stand, None, "guest")
    page.add_init_script("navigator.mediaDevices.getUserMedia = () => Promise.reject(new DOMException('no', 'NotAllowedError'))")
    page.goto(f"{stand.base}/t/{VACUUM}")
    page.locator("#start").click()
    page.get_by_text("isn’t allowed").wait_for()
    page.get_by_role("button", name="Start", exact=True).click()
    page.wait_for_timeout(600)
    page.screenshot(path=OUT / "guest-refused.png")
    page.set_viewport_size({"width": 844, "height": 390})
    page.wait_for_timeout(100)
    page.screenshot(path=OUT / "guest-landscape.png")
    out = {"house was asked for": stand.house.calls, "problems": page.problems}
    b.close()
    return out


def check_owner(p, stand):
    """The owner: notes, a new code set up, what guests may do."""
    size = (720, 1280)
    t = [f"{stand.base}/t/{i}" for i in (fake.NOTE, UNKNOWN)]
    q = codes(t)
    path = stand.dir / "owner.y4m"

    def draw(im, i):
        put(im, q[t[0]], 220, 640, 130)
        put(im, q[t[1]], 440, 1000, 130)
    film(path, size, 30, draw)
    notes = (stand.dir / "notes").resolve()
    notes.mkdir()
    (notes / "todo.md").write_text("# To do\n- buy *paint* <img src=x onerror=alert(1)>\n- [link](https://evil.example)\n" + "- more\n" * 30)
    httpd = server.build("127.0.0.1", 0, TOKEN)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    with mock.patch.object(files, "NOTES_ROOT", notes), mock.patch.object(store, "shared", stand.store), \
            mock.patch.object(routes, "shared", routes.Owner(stand.panels, stand.guest)):
        b, page = browser(p, stand, path, "owner")
        page.goto(f"http://localhost:{httpd.server_address[1]}/ar?token={TOKEN}")
        page.locator("#start").click()
        panel(page, fake.NOTE).locator(".tile").click()
        panel(page, fake.NOTE).get_by_text("paint").wait_for()
        out = {"pictures or links from the note": panel(page, fake.NOTE).locator(".note :is(img, a)").count()}
        try:
            panel(page, UNKNOWN).locator(".tile, .brief").locator("visible=true").first.wait_for(timeout=5000)
        except Exception:
            page.screenshot(path=OUT / "failed.png")
            raise RuntimeError(json.dumps([page.problems, page.evaluate("[...AR.panels.values()].map((p) => [p.key, p.view, p.el.innerText])")])) from None
        page.wait_for_timeout(300)
        page.screenshot(path=OUT / "owner-codes.png")
        if panel(page, UNKNOWN).get_by_role("button", name="Set it up").is_visible() is False:
            panel(page, UNKNOWN).click()  # it opens at the bottom
        panel(page, UNKNOWN).get_by_role("button", name="Set it up").click()
        page.get_by_role("button", name="A new panel").click()
        page.get_by_label("Pendant").check()
        page.get_by_label("What guests may do").select_option("control")
        page.wait_for_timeout(200)
        page.screenshot(path=OUT / "owner-edit.png")
        page.get_by_role("button", name="Save").click()
        try:
            panel(page, UNKNOWN).get_by_role("switch").wait_for(timeout=5000)
        except Exception:
            page.screenshot(path=OUT / "failed.png")
            raise RuntimeError(json.dumps([stand.store.read()["tags"], page.evaluate("[...AR.panels.values()].map((p) => [p.key, String(p.held), p.late, p.quiet, p.sig, p.el.innerText])")])) from None
        out["set up"] = stand.store.read()["panels"].get("pendant")
        page.get_by_role("button", name="Set up", exact=True).click()
        page.get_by_text("Guest site").first.wait_for()
        page.screenshot(path=OUT / "owner-manage.png")
        page.get_by_role("switch", name="Guest site").click()
        page.get_by_text("Off.").first.wait_for()
        out["guest site after its switch"] = stand.guest.status()["running"]
        page.goto(f"http://localhost:{httpd.server_address[1]}/ar/tags")
        page.wait_for_selector("#cards section")
        out["code's width in mm"] = round(page.locator("svg").first.evaluate("(e) => e.getBoundingClientRect().width") / 96 * 25.4, 1)
        page.set_viewport_size({"width": 900, "height": 1100})
        page.screenshot(path=OUT / "sheet.png")
        page.pdf(path=OUT / "sheet.pdf", prefer_css_page_size=True)
        out["problems"] = page.problems
        b.close()
    httpd.shutdown()
    return out


def check_webkit(p, stand):
    """Safari's engine: its camera is replaced by a canvas that shows a moving code."""
    text = f"{stand.base}/t/{LAMP}"
    code = codes([text])[text]
    code.save(stand.dir / "code.png")
    url = "data:image/png;base64," + base64.b64encode((stand.dir / "code.png").read_bytes()).decode()
    b = p.webkit.launch()
    # WebKit has no way to give a name an address, so the site is asked for by 127.0.0.1 with its own name's Host check met by the settings
    stand.store.change(lambda d: d["guest"].update(host="localhost", old_hosts=[f"tags.test:{stand.port}"]))
    c = b.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=3, has_touch=True, is_mobile=True, ignore_https_errors=True)
    page = c.new_page()
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.add_init_script("""navigator.mediaDevices.getUserMedia = async () => { const c = document.createElement('canvas'), x = c.getContext('2d'), i = new Image(); c.width = 720; c.height = 1280;
        i.src = '%s'; await i.decode(); let n = 0; setInterval(() => { n += 1; x.fillStyle = '#687'; x.fillRect(0, 0, 720, 1280); x.drawImage(i, 250 + 100 * Math.sin(n / 20), 600, 200, 200); }, 33); return c.captureStream(30); }""" % url)
    page.goto(f"https://localhost:{stand.port}/t/{DESK}")
    panel(page, DESK).get_by_text("Left").wait_for()
    page.locator("#start").click()
    panel(page, LAMP).get_by_role("switch").wait_for(timeout=15000)
    one = page.evaluate("({...arStats})")
    page.wait_for_timeout(3000)
    two = page.evaluate("({...arStats})")
    page.screenshot(path=OUT / "webkit.png")
    out = {"looks a second": round((two["frames"] - one["frames"]) / 3, 1), "ms": round(two["ms"], 1), "size": two["size"], "problems": problems}
    b.close()
    return out


PHONE = """(() => { const [url, zooms, cams] = %s; let id = 0; const rear = cams.find((c) => /Back/.test(c[1])) || cams[0]; window.asked = []; window.md = navigator.mediaDevices; /* or WebKit forgets what is put on it */
  const make = ([dev, label, off, turned]) => { const c = document.createElement('canvas'), x = c.getContext('2d'), i = new Image(); c.width = 720; c.height = 1280; i.src = url; let z = 1; const mine = ++id;
    const film = () => { x.setTransform(1, 0, 0, 1, 0, 0); x.fillStyle = '#687'; x.fillRect(0, 0, 720, 1280); x.translate(360, 640); if (turned) x.rotate(turned * Math.PI / 2); x.scale(z, z); if (i.complete) x.drawImage(i, off - 70, -70, 140, 140); };
    film(); const t = setInterval(film, 33), s = c.captureStream(30), v = s.getVideoTracks()[0];
    Object.defineProperty(v, 'label', { value: label });
    v.getSettings = () => ({ deviceId: dev, width: 720, height: 1280, facingMode: /Front/.test(label) ? 'user' : 'environment', ...(zooms ? { zoom: z } : {}) });
    v.getCapabilities = () => (zooms ? { zoom: { min: 0.5, max: 10, step: 0.1 } } : {});
    v.applyConstraints = async (o) => { await new Promise((r) => setTimeout(r, 60)); z = o.advanced[0].zoom; asked.push(['zoom', z]); };
    const stop = v.stop.bind(v); v.stop = () => { clearInterval(t); stop(); }; return s; };
  navigator.mediaDevices.enumerateDevices = async () => cams.map(([deviceId, label]) => ({ kind: 'videoinput', deviceId, label, groupId: '' })).concat([{ kind: 'audioinput', deviceId: 'm', label: 'Mic', groupId: '' }]);
  navigator.mediaDevices.getUserMedia = async (o) => { const want = o.video.deviceId?.exact; asked.push(['camera', want || 'rear']); const c = want ? cams.find((d) => d[0] === want) : rear;
    if (!c) throw new DOMException('no', 'OverconstrainedError'); await new Promise((r) => setTimeout(r, 80)); return make(c); }; })()"""


def check_lenses(p, stand, engine="chromium"):
    """The choice of a camera and the zoom, with a camera that can zoom and with ones that can't: the code's outline stays where the picture has it."""
    import io
    text = f"{stand.base}/t/{LAMP}"
    codes([text])[text].save(stand.dir / "code.png")
    url = "data:image/png;base64," + base64.b64encode((stand.dir / "code.png").read_bytes()).decode()
    if engine == "webkit":
        stand.store.change(lambda d: d["guest"].update(host="localhost", old_hosts=[f"tags.test:{stand.port}"]))
    base = f"https://localhost:{stand.port}" if engine == "webkit" else stand.base
    cams = [["f", "Front Camera", 90, 0], ["dw", "Back Dual Wide Camera", 60, 0], ["t", "Back Triple Camera", 60, 0], ["u", "Back Ultra Wide Camera", 40, 1], ["w", "Back Camera", 60, 0], ["l", "Back LiDAR Depth Camera", 0, 0]]
    out = {}
    b = p.webkit.launch() if engine == "webkit" else p.chromium.launch(args=["--host-resolver-rules=MAP tags.test 127.0.0.1"])
    for zooms in (True, False):
        for w, ht in ((390, 844), (669, 869), (951, 669), (844, 390)):
            if (w, ht) in ((951, 669), (844, 390)) and (zooms or engine == "webkit"):
                continue
            c = b.new_context(viewport={"width": w, "height": ht}, device_scale_factor=2, has_touch=True, is_mobile=True, ignore_https_errors=True, user_agent=IPHONE)
            page = c.new_page()
            problems = []
            page.on("pageerror", lambda e, problems=problems: problems.append(str(e)))
            page.add_init_script(PHONE % json.dumps([url, zooms, cams]))
            page.goto(f"{base}/t/{DESK}")
            page.locator("#start").click()
            page.wait_for_selector(f'#stage .panel[data-key="{LAMP}"]')

            def off(note, x, zoom, mirror=1, turned=0):
                """How far the outline is from where the code's picture must be, and whether the pixels there are the code."""
                page.wait_for_timeout(900)
                k = max(w / 720, ht / 1280) if (w, ht) else 0
                want = (w / 2 + mirror * x * k * zoom, ht / 2)
                at = page.evaluate("(k) => { const t = AR.tracks.get(k); return t && performance.now() - t.last < 300 ? t.at : null; }", LAMP)
                if not at:
                    return f"{note}: not found"
                mid = [sum(a[i] for a in at) / 4 for i in (0, 1)]
                page.evaluate("document.querySelector('#stage').style.opacity = 0")
                im = np.asarray(Image.open(io.BytesIO(page.screenshot())).convert("L").resize((w, ht)), float)
                r = int(140 * k * zoom * 0.42)
                xs, ys = int(want[0]), int(want[1])
                spot = im[max(0, ys - r):ys + r, max(0, xs - r):xs + r]
                return [round(math.hypot(mid[0] - want[0], mid[1] - want[1]), 1), round(float(spot.std()))]
            page.wait_for_timeout(1500)
            got = {"steps": page.locator(".steps button").all_inner_texts(), "at 1x: px off, and contrast there": off("1x", 60, 1)}
            page.screenshot(path=OUT / f"lens-{engine}-{w}-{zooms}.png")
            box = page.locator("#lens").bounding_box()
            got["bar on the screen"] = box["x"] >= 0 and box["x"] + box["width"] <= w and box["y"] + box["height"] <= ht
            page.get_by_role("button", name="Zoom 2×").click()
            got["at 2x"] = off("2x", 60, 2)
            got["report"] = page.evaluate("(({ zoom, zoomMin, zoomMax, zoomBy, camera, cameras }) => [zoom, zoomMin, zoomMax, zoomBy, camera, cameras])(AR.details())")
            page.get_by_role("button", name="Choose the camera").click()
            page.wait_for_timeout(150)
            page.screenshot(path=OUT / f"lens-menu-{engine}-{w}-{zooms}.png")
            page.get_by_role("button", name="Front", exact=True).click()
            page.wait_for_timeout(700)
            got["start screen again"] = page.locator("#cover").is_visible()
            got["front, mirrored"] = off("front", 90, 1, -1)
            page.get_by_role("button", name="Choose the camera").click()
            page.get_by_role("button", name="Ultra wide", exact=True).click()
            page.wait_for_timeout(1500)
            got["ultra wide's own turn"] = page.evaluate("[AR.turned(), AR.details().turnBy]")
            page.get_by_role("button", name="Choose the camera").click()
            page.get_by_role("button", name="All lenses").click()
            page.wait_for_timeout(1200)
            got["back on the first, its zoom and turn"] = page.evaluate("[AR.details().camera, AR.details().zoom, AR.turned()]")
            if engine == "chromium":
                cdp = c.new_cdp_session(page)

                def touch(kind, *pts):
                    cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [{"x": x, "y": y, "id": i} for i, (x, y) in enumerate(pts)]})
                y = ht * 0.2 if ht > 500 else 90
                touch("touchStart", (w / 2 - 80, y))
                touch("touchStart", (w / 2 - 80, y), (w / 2 + 80, y))
                for i in range(1, 9):
                    touch("touchMove", (w / 2 - 80 + 5 * i, y), (w / 2 + 80 - 5 * i, y))
                    page.wait_for_timeout(16)
                touch("touchEnd")
                got["pinched to half: zoom, the page's own"] = page.evaluate("[AR.details().zoom, visualViewport.scale]")
                got["its place then"] = off("pinched", 60, page.evaluate("AR.details().zoom"))
                s = page.locator("#dock [role=slider]").last
                if s.count():
                    r, was = s.bounding_box(), page.evaluate("AR.details().zoom")
                    a, sy = r["x"] + r["width"] - 12, r["y"] + r["height"] / 2
                    touch("touchStart", (a, sy))
                    touch("touchStart", (a, sy), (60, y))
                    for i in range(1, 11):
                        touch("touchMove", (a - 10 * i, sy), (60, y))
                        page.wait_for_timeout(16)
                    touch("touchEnd")
                    got["a slider dragged with another finger on the picture: its value, zoom before and after"] = [s.get_attribute("aria-valuenow"), was, page.evaluate("AR.details().zoom")]
            page.reload()
            page.locator("#start").click()
            page.wait_for_timeout(1200)
            got["after a reload: camera, zoom"] = page.evaluate("[AR.details().camera, AR.details().zoom]")
            page.evaluate("localStorage.setItem('ar-camera', JSON.stringify({ id: 'gone', label: 'Back Camera' }))")
            page.reload()
            page.locator("#start").click()
            page.wait_for_timeout(1500)
            got["its id has changed"] = page.evaluate("[AR.details().camera, asked]")
            page.evaluate("localStorage.setItem('ar-camera', JSON.stringify({ id: 'gone', label: 'Back Telephoto Camera' }))")
            page.reload()
            page.locator("#start").click()
            page.wait_for_timeout(1200)
            got["it is gone"] = [page.evaluate("AR.details().camera"), page.locator("#toast").inner_text()]
            if problems:
                got["problems"] = problems
            out[f"{w} x {ht}, {'its own zoom' if zooms else 'no zoom'}"] = got
            c.close()
    b.close()
    return out


def check_colors(p, stand):
    """A light's tone and color on the panel: what is sent, how often while a slider is dragged, and what is shown."""
    out = {}
    for w, ht in ((390, 844), (669, 869), (844, 390)):
        b, page = browser(p, stand, None, "guest", (w, ht))
        page.goto(f"{stand.base}/t/{fake.COLOR}")
        page.wait_for_selector("#dock .tint")
        stand.house.calls.clear()
        got = {"camera controls before the camera runs": page.locator("#lens").is_visible(), "color buttons (not the one that only dims)": page.locator(".tint").count()}
        page.get_by_role("button", name="Color of Reading").click()
        page.wait_for_timeout(200)
        page.screenshot(path=OUT / f"colors-{w}.png")
        got["on the screen"] = page.locator("#dock .panel").evaluate("(e) => { const r = e.getBoundingClientRect(); return [r.top >= 0, r.right <= innerWidth, e.scrollHeight - e.clientHeight, e.scrollWidth - e.clientWidth]; }")
        page.get_by_role("button", name="Blue of Reading").click()
        page.wait_for_timeout(500)
        got["blue"] = stand.house.calls[-1]
        got["marked"] = page.get_by_role("button", name="Blue of Reading").get_attribute("aria-pressed")
        stand.house.calls.clear()
        page.get_by_label("White tone of Reading").scroll_into_view_if_needed()
        box = page.get_by_label("White tone of Reading").bounding_box()
        y = box["y"] + box["height"] / 2
        page.mouse.move(box["x"] + 30, y)
        page.mouse.down()
        for i in range(100):
            page.mouse.move(box["x"] + 30 + i * (box["width"] - 60) / 100, y)
            page.wait_for_timeout(28)
        page.mouse.up()
        page.wait_for_timeout(900)
        got["dragged for 3 s: sent, the last one, shown"] = [len(stand.house.calls), stand.house.calls[-1][1].get("color_temp_kelvin"), page.get_by_label("White tone of Reading").input_value()]
        page.wait_for_timeout(2500)
        got["still so"] = page.get_by_label("White tone of Reading").input_value()
        stand.house.calls.clear()
        page.get_by_label("Hue of Reading").fill("300")
        page.get_by_label("Saturation of Reading").fill("40")
        page.wait_for_timeout(1200)
        got["hue, then saturation"] = [c[1].get("hs_color") for c in stand.house.calls]
        page.get_by_role("button", name="Color of Strip").click()
        page.get_by_role("button", name="White of Strip").click()
        page.wait_for_timeout(500)
        got["the strip"] = [stand.house.calls[-1], page.locator("input[aria-label='White tone of Strip']").count(), page.locator(".tints").count()]
        page.wait_for_timeout(600)
        page.screenshot(path=OUT / f"colors-strip-{w}.png")
        got["problems"] = page.problems
        out[f"{w} x {ht}"] = got
        b.close()
    return out


def hand(i, n=120, amount=1.0):
    """Where a hand that means to hold the phone still has it at frame i of n: x, y in px, size, yaw, pitch, roll in degrees."""
    def wave(*parts):
        return amount * sum(a * math.sin(2 * math.pi * (k * i / n + p)) for a, k, p in parts)
    return (wave((9, 1, 0), (3.5, 7, .2), (1.4, 31, .1)), wave((7, 1, .3), (3, 9, .5), (1.4, 29, .7)), 1 + wave((.02, 1, .1), (.008, 11, .4)),
            wave((2.5, 2, 0), (1.2, 13, .3)), wave((2.5, 1, .4), (1.2, 17, .6)), wave((1.2, 2, .2), (.5, 15, .1)))


STEADY = {  # name: (frames, where codes are and how large, the movement at frame i: dx, dy, and whether the codes can be read)
    "held in a hand": (120, [(LAMP, 330, 700, 120)], lambda i: (0, 0, True)),
    "small and far": (120, [(LAMP, 330, 700, 62)], lambda i: (0, 0, True)),
    "lost now and then": (120, [(LAMP, 330, 700, 120)], lambda i: (0, 0, not (20 <= i < 24 or 50 <= i < 62 or 90 <= i < 92 or 94 <= i < 97))),
    "by the screen's top": (120, [(LAMP, 250, 330, 120)], lambda i: (0, 0, True)),
    "three near each other": (120, [(LAMP, 220, 560, 110), (VACUUM, 480, 560, 110), (DESK, 340, 800, 110)], lambda i: (0, 0, True)),
    "turned to and fro": (120, [(LAMP, 360, 700, 120)], lambda i: (140 * math.sin(2 * math.pi * i / 120), 0, True)),
    "turned, then still": (120, [(LAMP, 360, 700, 120)], lambda i: (150 * (min(1, i / 12) if i < 60 else max(0, 1 - (i - 60) / 12)), 0, True)),
}


def check_steady(p, stand, only=None):
    """How much a panel bounces while a hand holds the phone: against the code itself, which does move that much. And how far it is behind when the phone is turned."""
    out = {}
    record = """(ms) => new Promise((done) => { const from = performance.now(), rows = [], flips = [0, 0]; let was = '', gone = 0; const changes = [];
        const step = (t) => { const k = [...AR.tracks.values()].find((x) => x.now && x.key === '%s'), e = document.querySelector('.panel[data-key="%s"]');
          if (k && e && e.isConnected) { const m = /translate\\(([-.0-9]+)px, ([-.0-9]+)px\\).*rotateX\\(([-.0-9]+)deg\\) rotateY\\(([-.0-9]+)deg\\) scale\\(([-.0-9]+)\\)/.exec(e.style.transform);
            if (m) rows.push([t, Number(m[1]) + e.offsetWidth / 2, Number(m[2]) + e.offsetHeight / 2, Number(m[3]), Number(m[4]), Number(m[5]), k.at.reduce((s, q) => s + q[0], 0) / 4, k.at.reduce((s, q) => s + q[1], 0) / 4, e.offsetWidth]); } else gone += 1;
          const now = [...AR.tracks.values()].map((x) => x.key + x.side + x.small).sort().join(); if (was && now !== was) { flips[0] += 1; changes.push([Math.round(t - from), now]); } was = now;
          if (t - from < ms) requestAnimationFrame(step); else done({ rows, flips: flips[0], gone, changes }); }; requestAnimationFrame(step); })""" % (LAMP, LAMP)
    for name, (n, where, move) in STEADY.items():
        if only and name not in only:
            continue
        q = codes([f"{stand.base}/t/{k}" for k, *_ in where])
        path = stand.dir / "steady.y4m"

        def draw(im, i):
            x, y, big, yaw, pitch, roll = hand(i, n)
            dx, dy, seen = move(i)
            for k, cx, cy, side in where:
                if seen:
                    put(im, q[f"{stand.base}/t/{k}"], cx + x + dx, cy + y + dy, side * big, yaw, pitch, roll)
        film(path, (720, 1280), n, draw, noise=7)
        b, page = browser(p, stand, path, "guest", (669, 869) if "turned" in name else (390, 844))  # there is room beside the panel on the larger one
        page.goto(f"{stand.base}/t/{fake.PRINTER}")
        page.locator("#start").click()
        page.locator("#dock [aria-label=Close]").click()
        page.wait_for_selector(f'#stage .panel[data-key="{LAMP}"]')
        page.wait_for_timeout(1500)
        got = page.evaluate(record, 8000)
        r = np.array(got["rows"], float)
        xy, code = r[:, 1:3], r[:, 6:8]

        def shake(v):  # what is left of a path without its slow part: px, as a mean
            k = np.ones(31) / 31
            return float(np.sqrt(np.mean(sum((v[15:-15, c] - np.convolve(v[:, c], k, "valid")) ** 2 for c in range(2)))))

        def turns(v):  # times a second that it changes its direction, by more than a quarter of a px
            s = np.sign(np.where(np.abs(np.diff(v)) > 0.25, np.diff(v), 0))
            s = s[s != 0]
            return int((np.diff(s) != 0).sum())
        off = xy - code
        out[name] = {"shake px, code and panel": [round(shake(code), 2), round(shake(xy), 2)], "path px a second, code and panel": [round(float(np.hypot(*np.diff(v, axis=0).T).sum() / 8)) for v in (code, xy)],
                     "turnarounds a second": round(turns(xy[:, 0]) / 8, 1), "tilt changes, degrees a second": round(float(np.abs(np.diff(r[:, 3:5], axis=0)).sum() / 8), 1),
                     "size changes, % a second": round(float(np.abs(np.diff(r[:, 5])).sum() / 8 * 100), 1), "most px in a frame": round(float(np.hypot(*np.diff(xy, axis=0).T).max()), 1),
                     "off its usual place by the code, 95%": round(float(np.percentile(np.hypot(*(off - np.median(off, axis=0)).T), 95)), 1), "side or size flips": [got["flips"], *got["changes"][:4]], "frames without it": got["gone"]}
        b.close()
    return out


def check_tiles(p, stand):
    """Every type of panel by its code, as a guest and as the owner, at phone size; what a tap and a drag on a tile do; the size of what is tapped; and the old look."""
    out = {}
    both = [("lamp", LAMP), ("desk", DESK), ("one color", "p" * 12), ("three", fake.COLOR), ("vacuum", VACUUM), ("printer", fake.PRINTER), ("heat", fake.HEAT), ("tv", fake.TV), ("tv off", fake.TV)]
    stand.store.change(lambda d: (d["panels"].update(one={"title": "Office Lamp", "type": "home", "entities": ["light.reading"], "roles": {"guest": {"access": "control", "controls": ["power", "brightness", "tone", "color"]}}}),
                                  d["tags"].update({"p" * 12: {"panel": "one", "on": True}})))
    notes = (stand.dir / "notes").resolve()
    notes.mkdir()
    (notes / "todo.md").write_text("# To do\n- buy paint\n")
    httpd = server.build("127.0.0.1", 0, TOKEN)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    b = p.chromium.launch(args=["--host-resolver-rules=MAP tags.test 127.0.0.1"])
    with mock.patch.object(files, "NOTES_ROOT", notes), mock.patch.object(store, "shared", stand.store), mock.patch.object(routes, "shared", routes.Owner(stand.panels, stand.guest)):
        for role, all_ in (("guest", both), ("owner", [*both, ("server", fake.SERVER), ("note", fake.NOTE), ("lock", LOCK), ("new", UNKNOWN), ("off", fake.OFF)])):
            for name, key in all_:
                text = f"{stand.base}/t/{key}"
                codes([text])[text].save(stand.dir / "code.png")
                if key == fake.TV:
                    stand.house.states["media_player.tv"].update(state="off" if name == "tv off" else "playing")
                    stand.house.states["media_player.tv"]["attributes"].update(volume_level=0.07)
                url = "data:image/png;base64," + base64.b64encode((stand.dir / "code.png").read_bytes()).decode()
                c = b.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, has_touch=True, is_mobile=True, ignore_https_errors=True, user_agent=IPHONE)
                page = c.new_page()
                problems = []
                page.on("pageerror", lambda e, problems=problems: problems.append(str(e)))
                page.add_init_script(PHONE % json.dumps([url, False, [["w", "Back Camera", -110, 0]]]))
                page.goto(f"{stand.base}/t/{DESK if key != DESK else LAMP}" if role == "guest" else f"http://localhost:{httpd.server_address[1]}/ar?token={TOKEN}")
                page.locator("#start").click()
                if role == "guest":
                    page.locator("#dock [aria-label=Close]").click()
                el = panel(page, key)
                el.locator(".say b").first.wait_for()
                page.wait_for_function("(k) => document.querySelector(`.panel[data-key=\"${k}\"] .say b`)?.textContent.trim().length > 1", arg=key)
                page.wait_for_timeout(900)
                page.screenshot(path=OUT / f"tile-{role}-{name.replace(' ', '-')}.png")
                got = {"says": [f"{a} / {n}" for a, n in zip(el.locator(".say b").all_inner_texts(), el.locator(".say span").all_inner_texts())], "buttons": el.locator(".side button").evaluate_all("(a) => a.map((e) => e.ariaLabel)"),
                       "smallest to tap": el.locator("button, [role=slider]").evaluate_all("(a) => Math.min(...a.map((e) => e.getBoundingClientRect()).filter((r) => r.width).map((r) => Math.min(r.width, r.height)))"),
                       "on the screen": el.evaluate("(e) => { const r = e.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight; }")}
                if name == "one color":
                    stand.house.calls.clear()
                    cdp, r = c.new_cdp_session(page), el.get_by_role("slider").bounding_box()
                    x, y = r["x"] + 60, r["y"] + 60

                    def touch(kind, *pts, cdp=cdp):
                        cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [{"x": x, "y": y} for x, y in pts]})
                    touch("touchStart", (x, y))
                    for i in range(1, 16):
                        touch("touchMove", (x + i % 3, y + 4 * i))
                        page.wait_for_timeout(20)
                    touch("touchEnd")
                    page.wait_for_timeout(1000)
                    got["dragged 60 px down from 78%"] = [el.locator(".say b").inner_text(), stand.house.calls[-1], len(stand.house.calls)]
                    touch("touchStart", (x, y))
                    touch("touchMove", (x + 3, y + 4))
                    touch("touchEnd")
                    page.wait_for_timeout(900)
                    got["a tap that isn't quite still"] = [el.locator(".say b").inner_text(), stand.house.calls[-1]]
                    el.get_by_role("slider").focus()
                    page.keyboard.press("Enter")
                    page.wait_for_timeout(900)
                    page.keyboard.press("ArrowUp")
                    page.wait_for_timeout(900)
                    got["Enter, then up"] = el.locator(".say b").inner_text()
                    el.get_by_role("button", name="Color").click()
                elif name == "vacuum":
                    el.get_by_role("button", name="Start Vacuum").click()
                    page.wait_for_timeout(700)
                    got["started"] = [stand.house.calls[-1], el.locator(".say b").inner_text()]
                    stand.house.states["vacuum.robot"]["state"] = "docked"
                    el.locator(".tile").click()
                elif name == "tv":
                    stand.house.calls.clear()
                    r = el.get_by_role("slider", name="Volume of TV").bounding_box()
                    page.mouse.move(r["x"] + 60, r["y"] + 150)
                    page.mouse.down()
                    page.mouse.move(r["x"] + 60, r["y"] + 88, steps=8)
                    page.wait_for_timeout(100)
                    got["dragged 62 px up from 7%"] = el.locator(".say b").inner_text()
                    page.mouse.up()
                    page.wait_for_timeout(1200)
                    got["the house was asked for"] = stand.house.calls[-1]
                    el.get_by_role("button", name="Pause TV").click()
                    page.wait_for_timeout(900)
                    got["paused"] = [stand.house.calls[-1], el.locator(".say b").inner_text(), el.locator(".side button").evaluate_all("(a) => a.map((e) => e.ariaLabel)")]
                    el.get_by_role("slider").click()
                    page.locator("#dock").get_by_role("button", name="Play", exact=True).click()
                    page.wait_for_timeout(900)
                    got["played"] = stand.house.calls[-1]
                    page.locator("#dock").get_by_role("slider").focus()
                    page.keyboard.press("ArrowRight")
                    page.wait_for_timeout(900)
                    got["a step louder"] = stand.house.calls[-1]
                    page.screenshot(path=OUT / f"tile-{role}-tv-on-open.png")
                    page.locator("#dock").get_by_role("button", name="Turn off").click()
                elif name == "desk":
                    el.get_by_role("slider", name="Left").click()
                    page.wait_for_timeout(600)
                    got["left tapped"] = stand.house.calls[-1]
                elif role == "owner" and name == "lamp":
                    el.get_by_role("button", name="More about Lamp").click()
                elif el.locator("button.tile").count():
                    el.locator("button.tile").first.click()
                page.wait_for_timeout(900)
                dock = page.locator("#dock .panel")
                if dock.count():
                    got["opened"] = dock.inner_text().replace("\n", " | ")[:200]
                    page.screenshot(path=OUT / f"tile-{role}-{name.replace(' ', '-')}-open.png")
                if problems:
                    got["problems"] = problems
                out[f"{role}: {name}"] = got
                c.close()
        c = b.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
        page = c.new_page()
        page.goto(f"http://localhost:{httpd.server_address[1]}/ar?token={TOKEN}")
        page.get_by_role("button", name="Set up", exact=True).click()
        page.get_by_role("switch", name="New panels by the codes").click()
        page.wait_for_function("() => !document.body.classList.contains('tiled')")
        out["the old look, chosen under Set up"] = page.evaluate("localStorage.getItem('ar-popups')")
    b.close()
    httpd.shutdown()
    return out


def check_seen(p, stand):
    """The guests' list of codes seen before: what is kept, opened, dropped and removed, and a browser whose storage is broken, full or not there."""
    out = {}
    t = [f"{stand.base}/t/{i}" for i in (LAMP, LOCK)] + ["https://evil.example/x"]
    q = codes(t)
    path = stand.dir / "seen.y4m"
    film(path, (720, 1280), 12, lambda im, i: [put(im, q[x], 360, y, 130) for x, y in zip(t, (420, 700, 980))])
    b, page = browser(p, stand, path, "guest")
    asked = []
    page.on("request", lambda r: asked.append(r.url.split("/api/")[1]) if "/api/" in r.url else None)
    kept = "JSON.parse(localStorage.getItem('ar-seen'))"
    button = page.get_by_role("button", name="Seen before")
    rows = page.locator(".was .open span")
    page.goto(f"{stand.base}/t/{VACUUM}")
    button.wait_for()
    page.locator("#start").click()
    page.wait_for_function("() => localStorage.getItem('ar-seen').includes('aaaa')")
    panel(page, LOCK).get_by_text("Not available").wait_for()
    page.wait_for_timeout(2500)
    out["kept: only ours that show something, newest first"] = [[e["id"][0], e["title"], sorted(e)] for e in page.evaluate(kept)]
    button.click()
    page.screenshot(path=OUT / "seen-list.png")
    page.get_by_role("button", name="Remove Lamp").click()
    page.wait_for_timeout(2500)
    out["a code in view, taken off, stays off"] = rows.all_inner_texts()
    page.keyboard.press("Escape")
    out["closed with Escape"] = page.locator(".past").is_hidden()
    b.close()

    b, page = browser(p, stand, None, "guest")  # without a camera
    page.on("request", lambda r: asked.append(r.url.split("/api/")[1]) if "/api/" in r.url else None)
    button, rows = page.get_by_role("button", name="Seen before"), page.locator(".was .open span")
    store_it = "(v) => localStorage.setItem('ar-seen', typeof v === 'string' ? v : JSON.stringify(v))"
    page.goto(f"{stand.base}/t/{VACUUM}")
    now = time.time() * 1000
    page.evaluate(store_it, [{"id": LAMP, "title": "Old name", "at": now - 3 * 3600e3}, {"id": fake.DESK, "title": "Desk", "at": now - 60e3 * 9}, {"id": LOCK, "title": "Door", "at": now - 26 * 3600e3},
                             {"id": UNKNOWN, "title": "<img src=x onerror=alert(1)>", "at": now - 9 * 86400e3}, {"id": "x:evil", "title": "no", "at": now}, {"id": LAMP, "title": "twice", "at": 5},
                             {"id": fake.SERVER, "title": 7, "at": now}, {"id": fake.SERVER, "title": "S", "at": "now"}, None, 5])
    page.reload()
    panel(page, VACUUM).get_by_role("button", name="Start", exact=True).wait_for()
    asked.clear()
    button.click()
    page.wait_for_timeout(2300)
    out["the list"] = [r.replace("\n", " | ") for r in page.locator(".was .open").all_inner_texts()]
    out["asked while it is open: only the panel that is shown"] = sorted(set(asked))
    rows.filter(has_text="Old name").click()
    panel(page, LAMP).get_by_role("switch").click()
    page.wait_for_timeout(700)
    out["opened without its code: the house was asked for, its new title is kept"] = [stand.house.calls[-1:], [e["title"] for e in page.evaluate(kept) if e["id"] == LAMP]]
    page.screenshot(path=OUT / "seen-open.png")
    for title, key in (("Door", LOCK), ("<img", UNKNOWN)):
        button.click()
        rows.filter(has_text=title).click()
        page.locator("#toast", has_text=title).wait_for()
        out[f"nothing there for {title}"] = {"panels": page.locator(f'.panel[data-key="{key}"]').count(), "still listed": any(e["id"] == key for e in page.evaluate(kept))}
    button.click()
    rows.filter(has_text="Lamp").click()
    panel(page, LAMP).get_by_role("switch").wait_for()
    stand.store.change(lambda d: d["panels"]["lamp"]["roles"]["guest"].update(access="hidden"))
    page.wait_for_function("() => !document.querySelector('.panel')")
    out["hidden while it was open"] = [page.locator(".panel").count(), [e["title"] for e in page.evaluate(kept)]]
    stand.house.down = True
    button.click()
    rows.filter(has_text="Desk").click()
    page.wait_for_timeout(4500)
    out["the house can't be reached: kept"] = [any(e["id"] == DESK for e in page.evaluate(kept)), panel(page, DESK).inner_text().replace("\n", " | ")]
    stand.house.down = False
    button.click()
    page.get_by_role("button", name="Clear the list").click()
    page.wait_for_timeout(2300)
    out["cleared"] = [page.evaluate("localStorage.getItem('ar-seen')"), button.is_visible()]
    page.evaluate(store_it, [{"id": "".join("abcdefghjk"[int(c)] for c in f"{i:012d}"), "title": f"Panel {i}", "at": now - i * 1000} for i in range(80)])
    page.goto(f"{stand.base}/t/{DESK}")
    page.wait_for_function("() => JSON.parse(localStorage.getItem('ar-seen')).length === 30")
    button.click()
    out["80 stored, and one new"] = [rows.count(), rows.first.inner_text()]
    page.screenshot(path=OUT / "seen-long.png")
    for bad in ("{", "5", "null", '{"id": 1}', '"text"', "[[]]"):
        page.evaluate("(v) => localStorage.setItem('ar-seen', v)", bad)
        page.goto(f"{stand.base}/t/{VACUUM}")
        page.wait_for_function("() => document.querySelector('.panel .row')")
        page.wait_for_function("() => JSON.parse(localStorage.getItem('ar-seen')).length === 1")
    out["bad data"] = "starts anew"
    b.close()
    for name, script in (("full", "Storage.prototype.setItem = () => { throw new DOMException('no', 'QuotaExceededError'); };"),
                         ("missing", "Object.defineProperty(window, 'localStorage', { get() { throw new DOMException('no', 'SecurityError'); } });")):
        b, page = browser(p, stand, None, "guest")
        page.add_init_script(script)
        page.goto(f"{stand.base}/t/{VACUUM}")
        page.get_by_role("button", name="Seen before").click()
        out[f"storage {name}"] = [page.locator(".was .open span").all_inner_texts(), page.problems]
        b.close()
    return out


def check_lock(p, stand):
    """The front door, for the owner: nothing by opening it or by a drag, one tap to lock, two to unlock, and what it says then. And for a guest: nothing."""
    out, front = {}, fake.FRONT
    httpd = server.build("127.0.0.1", 0, TOKEN)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    calls, door = stand.house.calls, stand.house.states["lock.front_door"]
    with mock.patch.object(store, "shared", stand.store), mock.patch.object(routes, "shared", routes.Owner(stand.panels, stand.guest)):
        b, page = browser(p, stand, None, "owner")
        page.goto(f"http://localhost:{httpd.server_address[1]}/ar/t/{front}?token={TOKEN}")
        el = panel(page, front)
        unlock, lock, yes = (el.get_by_role("button", name=n, exact=True) for n in ("Unlock", "Lock", "Yes, unlock"))
        unlock.wait_for()
        page.wait_for_timeout(1000)
        said = lambda: el.inner_text().replace("\n", " | ")  # noqa: E731
        out["opened"] = [said(), lock.is_disabled(), len(calls)]
        page.screenshot(path=OUT / "lock-locked.png")
        r = unlock.bounding_box()
        page.mouse.move(r["x"] + 20, r["y"] + 20)
        page.mouse.down()
        page.mouse.move(r["x"] + 80, r["y"] + 22, steps=5)
        page.mouse.up()
        page.wait_for_timeout(500)
        out["a drag on Unlock asks"] = yes.count()
        unlock.dblclick()
        yes.wait_for()
        page.wait_for_timeout(400)
        out["a double tap only asks"] = [said(), len(calls)]
        page.screenshot(path=OUT / "lock-ask.png")
        page.wait_for_timeout(8300)
        out["not confirmed in time"] = [said(), yes.count(), len(calls)]
        unlock.click()
        yes.wait_for()
        el.get_by_role("button", name="Close").click()
        page.goto(f"http://localhost:{httpd.server_address[1]}/ar/t/{front}")
        unlock.wait_for()
        page.wait_for_timeout(900)
        out["closed and opened again: asks"] = yes.count()
        stand.house.lag = 3  # the lock says for 3 s that it is still locked
        unlock.click()
        yes.wait_for()
        page.wait_for_timeout(800)
        yes.click()
        page.wait_for_timeout(1200)
        out["confirmed, before the lock says so"] = [said(), calls[:]]
        page.wait_for_timeout(5000)
        out["and after"] = said()
        page.screenshot(path=OUT / "lock-unlocked.png")
        stand.house.lag = 0
        page.wait_for_timeout(700)
        lock.click()
        page.wait_for_timeout(2500)
        out["locked with one tap"] = [said(), calls[1:]]
        for state in ("locking", "unlocking", "jammed", "unavailable"):
            door["state"] = state
            page.wait_for_timeout(4200)
            out[state] = [said(), [e.get_attribute("disabled") is not None for e in (unlock, lock) if e.count()]]
        door["state"] = "locked"
        page.wait_for_timeout(4200)
        unlock.click()
        yes.wait_for()
        page.wait_for_timeout(800)
        page.route("**/api/ar/act", lambda r: (time.sleep(0.1), setattr(stand.house, "down", True), r.continue_()))
        before = len(calls)
        yes.click()
        page.wait_for_timeout(3000)
        out["it fails"] = [said(), len(calls) - before]
        page.screenshot(path=OUT / "lock-failed.png")
        stand.house.down = False
        out["problems"] = page.problems
        b.close()
        b, page = browser(p, stand, None, "guest")
        page.goto(f"{stand.base}/t/{front}")
        panel(page, front).get_by_text("Not available").wait_for()
        out["a guest"] = panel(page, front).inner_text().replace("\n", " | ")
        b.close()
    httpd.shutdown()
    return out


CHECKS = {"lock": check_lock, "seen": check_seen, "tiles": check_tiles, "steady": check_steady, "colors": check_colors, "lenses": check_lenses, "lenses-webkit": lambda p, s: check_lenses(p, s, "webkit"), "sweep": check_sweep, "crowd": check_crowd, "follow": check_follow, "turned": check_turned, "turned-landscape": lambda p, s: check_turned(p, s, lambda n: n.startswith("landscape")), "turned-open": lambda p, s: check_turned(p, s, lambda n: "open" in n), "leaning": check_leaning, "guest": check_guest, "refused": check_refused, "owner": check_owner, "webkit": check_webkit}


def run(name):
    guest.log.setLevel("ERROR")
    with mock.patch.object(places, "site_on", lambda *_: True), sync_playwright() as p:
        stand = Stand()
        return name, CHECKS[name](p, stand)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    names = sys.argv[2:] or list(CHECKS)
    with cf.ProcessPoolExecutor(5) as pool:
        for f in [pool.submit(run, n) for n in names]:
            try:
                name, got = f.result()
                print(f"== {name}\n{json.dumps(got, indent=1, ensure_ascii=False)}")
            except Exception as e:  # noqa: BLE001
                print("== FAILED", str(e)[:1500])
    print("pictures in", OUT)
