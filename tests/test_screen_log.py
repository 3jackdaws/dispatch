"""The phone's screen log: what the page records at a transition and how it is sent (static/screen-log.js, in node on a
stand-in page; skipped without node), what the notes site takes (POST /api/voice/screens), and the timeline.

Run with `make test`.
"""
import copy
import http.client
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from dispatch.notes_viewer import auth, screen_log, server

STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"
NODE = shutil.which("node")

SCRIPT = r"""
const src = require('fs').readFileSync(process.argv[1], 'utf8')
function page ({ installed = true, touch = true, kept = {}, width = 466, height = 678, up = true, status = 200 } = {}) {
  const p = { kept, posts: [], on: {}, up, status, now: 1000 }
  let timers = []
  const window = { innerWidth: width, innerHeight: height, addEventListener: (k, f) => { p.on[k] = f },
    glass: { installed: () => installed, readings: () => ({ innerW: window.innerWidth, innerH: window.innerHeight, fingerTop: p.finger || -999 }), onheal: f => { p.heal = f } } }
  const element = (kinds, box) => ({ closest: q => kinds.some(k => q.includes(k)), getClientRects: () => [1], getBoundingClientRect: () => ({ left: box[0], top: box[1], right: box[2], bottom: box[3] }) })
  p.bar = element(['#tabbar'], [390, 300, 460, 560]); p.tab = element(['#tabbar a', '#tabbar'], [395, 300, 455, 354]); p.app = element(['#app'], [0, 0, 466, 678]); p.found = p.tab
  const location = { hash: '#/view/secret.md' }; p.location = location
  const document = { hidden: false, activeElement: null, elementFromPoint: () => p.found, querySelectorAll: q => q.includes('#back') ? [p.tab] : [p.bar], documentElement: { dataset: { glass: '', strip: 'right' } }, querySelector: q => q.includes('dialog') ? null : ({ src: '/static/screen-log.js?v=1798431655' }), addEventListener: (k, f) => { p.on[k] = f } }
  const fetch = async (url, o) => { if (!p.up) throw new Error('offline'); p.posts.push({ url, ...o }); return { ok: p.status === 200, status: p.status } }
  const env = { window, document, matchMedia: () => ({ matches: touch }), localStorage: { getItem: k => kept[k] || null, setItem: (k, v) => { kept[k] = v } },
    navigator: { userAgent: 'iPhone OS 27_1 Version/27.1' }, crypto: { getRandomValues: a => a.fill(171) }, performance: { now: () => p.now, getEntriesByType: () => [{ type: 'navigate' }] },
    Date: { now: () => 1.8e12 + p.now }, setTimeout: (f, ms) => { const t = { f, at: p.now + ms }; timers.push(t); return t }, clearTimeout: t => { timers = timers.filter(x => x !== t) }, fetch, location }
  p.touch = (x, y, target, off = 0) => p.on.touchstart({ target, touches: [{ clientX: x, clientY: y, screenX: x, screenY: y + off }] })
  p.w = window; p.d = document
  p.log = new Function(...Object.keys(env), src + ';return window.screenLog')(...Object.values(env))
  p.wait = async ms => { const end = p.now + ms
    for (;;) { const t = timers.filter(x => x.at <= end).sort((a, b) => a.at - b.at)[0]; if (!t) break; timers = timers.filter(x => x !== t); p.now = t.at; t.f(); await new Promise(r => setImmediate(r)) }
    p.now = end; for (let i = 0; i < 9; i++) await new Promise(r => setImmediate(r)) }
  p.size = (w, h) => { window.innerWidth = w; window.innerHeight = h; p.on.resize() }
  p.hide = h => { document.hidden = h; p.on.visibilitychange() }
  p.type = () => { document.activeElement = { matches: () => true } }
  p.timers = () => timers.length
  p.queue = () => JSON.parse(kept['nv.screenLog'] || '[]')
  p.sent = () => p.posts.flatMap(x => JSON.parse(x.body).entries)
  p.line = e => [e.event, e.after, e.before, e.state]
  return p
}
;(async () => {
  const out = {}
  out.notHere = [page({ installed: false }).log, page({ touch: false }).log]
  let p = page()
  await p.wait(5000)
  out.launch = p.sent().map(p.line); out.entries = p.sent(); out.post = { url: p.posts[0].url, headers: p.posts[0].headers }; out.idle = [p.timers(), p.queue().length]
  await p.wait(600000); out.quiet = p.posts.length
  p.posts.length = 0; p.size(500, 700); await p.wait(100); p.size(669, 951); await p.wait(5000); out.opened = p.sent().map(p.line)
  p.posts.length = 0; p.size(951, 669); await p.wait(5000); p.size(669, 951); await p.wait(5000); out.turned = p.sent().map(p.line)
  p.posts.length = 0; p.size(466, 678); await p.wait(1000); p.heal('heal'); p.size(466, 679); p.heal('heal-ok'); await p.wait(5000); out.closed = p.sent().map(p.line)
  p.posts.length = 0; p.hide(true); await p.wait(0); out.background = [p.sent().map(p.line), p.posts[0].keepalive]
  p.posts.length = 0; p.hide(false); await p.wait(5000); out.returned = p.sent().map(p.line)
  p.posts.length = 0; p.type(); p.size(466, 400); await p.wait(5000); out.keyboard = p.posts.length
  p = page(); await p.wait(5000); p.posts.length = 0
  { const q = page({ width: 669, height: 951 }), box = { id: 'prompt-text', type: 'textarea', value: 'typed words', matches: () => true }; q.w.outerWidth = 669; q.w.outerHeight = 951
    await q.wait(5000); q.posts.length = 0
    q.d.activeElement = box; q.on.focusin({ target: box }); await q.wait(300); q.w.innerHeight = 517; await q.wait(5000)
    q.d.activeElement = null; q.on.focusout({ target: box }); await q.wait(300); q.w.innerHeight = 871; await q.wait(5000)
    out.keys = q.sent().map(e => [...q.line(e), e.marks.filter(m => m.startsWith('in-')), e.numbers.innerH]); out.keysSent = q.sent() }
  p.touch(100, 100, p.app, 82); await p.wait(5000); out.finger = p.sent(); p.touch(100, 100, p.app, 82); await p.wait(5000); out.fingers = p.sent().length; p.posts.length = 0
  p.touch(420, 330, p.tab); p.on.touchend(); p.location.hash = '#/agent'; p.on.click(); await p.wait(5000); out.goodTap = [p.posts.length, p.queue().map(e => [e.event, e.tap, e.numbers.click, e.numbers.went])]
  p.found = null; p.touch(420, 330, p.app, 82); p.on.touchend(); await p.wait(5000); out.deadTap = p.sent().at(-1); out.taps = p.sent()
  p.posts.length = 0; p.touch(100, 500, p.app); p.on.touchend(); p.touch(420, 330, p.tab); p.on.touchmove({ touches: [{ clientX: 420, clientY: 360 }] }); p.on.touchend(); await p.wait(5000); out.elsewhere = [p.posts.length, p.queue().length]
  p = page(); await p.wait(5000); p.posts.length = 0; Object.assign(p.w, { innerHeight: 0, outerWidth: 466, outerHeight: 678 }); p.heal('stuck'); await p.wait(0); await p.wait(5000); out.noHeight = p.sent().map(p.line)
  p = page({ up: false }); await p.wait(5000); out.offline = p.queue().length
  for (let i = 0; i < 60; i++) { p.size(669 + i % 2, 951); await p.wait(4000) } out.bounded = p.queue().length
  p.up = true; p.on.online(); await p.wait(0); out.online = [p.queue().length, p.posts.length, Math.max(...p.posts.map(x => JSON.parse(x.body).entries.length))]
  p = page({ status: 400 }); await p.wait(5000); out.refused = p.queue().length
  p = page({ status: 429 }); await p.wait(5000); out.later = p.queue().length
  console.log(JSON.stringify(out))
})()
"""


@unittest.skipUnless(NODE, "node is not installed")
class Recorder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", SCRIPT, str(STATIC / "screen-log.js")], capture_output=True, text=True, timeout=30)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def test_only_in_an_installed_app_on_a_touch_screen(self):
        self.assertEqual(self.out["notHere"], [None, None])

    def test_a_launch_is_sampled_sent_and_then_quiet(self):
        self.assertEqual(self.out["launch"], [["launch", 0, "", "closed upright"]])  # the later samples were the same
        self.assertEqual(self.out["post"], {"url": "/api/voice/screens",
                                            "headers": {"Content-Type": "application/json", "X-Notes-Viewer": "1"}})
        self.assertEqual(self.out["idle"], [0, 0])
        self.assertEqual(self.out["quiet"], 1)

    def test_what_it_sends_is_what_the_server_takes(self):
        self.assertIsNotNone(screen_log.check({"entries": self.out["entries"]}, now=1.8e9))
        self.assertEqual(self.out["entries"][0]["marks"], ["glass", "strip-right"])

    def test_opening_closing_and_turning_with_the_states_around_them(self):
        self.assertEqual(self.out["opened"], [["resize", 0, "closed upright", "closed upright"],
                                              ["open", 100, "closed upright", "open upright"]])
        self.assertEqual(self.out["turned"], [["turn", 0, "open upright", "open landscape"],
                                              ["turn", 0, "open landscape", "open upright"]])
        self.assertEqual(self.out["closed"][0], ["close", 0, "open upright", "closed upright"])

    def test_a_repair_and_its_result(self):
        self.assertEqual([e[0] for e in self.out["closed"]], ["close", "heal", "close", "heal-ok"])

    def test_the_background_and_back(self):
        self.assertEqual(self.out["background"], [[["background", 0, "closed upright", "closed upright"]], True])
        self.assertEqual(self.out["returned"], [["return", 0, "closed upright", "closed upright"]])

    def test_a_keyboard_is_no_transition(self):
        self.assertEqual(self.out["keyboard"], 0)

    def test_a_tap_near_the_bars_says_what_was_there_and_whether_a_click_came(self):
        self.assertEqual(self.out["goodTap"], [0, [["tap", {"want": "tab", "target": "tab", "hit": "tab"}, 1, 1]]])  # waits
        dead = self.out["deadTap"]
        self.assertEqual(dead["tap"], {"want": "tab", "target": "page", "hit": "none"})
        self.assertEqual([dead["numbers"][k] for k in ("tapX", "tapY", "offY", "click", "went")], [420, 330, 82, 0, 0])
        self.assertIsNotNone(screen_log.check({"entries": self.out["taps"]}, now=1.8e9))
        self.assertNotIn("secret", json.dumps(self.out["taps"]))
        self.assertEqual(self.out["elsewhere"], [0, 0])  # not near a bar, or a scroll

    def test_the_keyboard_up_and_down_and_never_what_is_typed(self):
        self.assertEqual([(e[0], e[3], e[4], e[5]) for e in self.out["keys"]],
                         [("keys-up", "open upright", ["in-prompt"], 951), ("keys-up", "open upright", ["in-prompt"], 517),
                          ("keys-down", "open upright", [], 517), ("keys-down", "open upright", [], 871)])
        self.assertIsNotNone(screen_log.check({"entries": self.out["keysSent"]}, now=1.8e9))
        self.assertNotIn("typed words", json.dumps(self.out["keysSent"]))

    def test_the_first_finger_after_a_change_says_how_far_off_the_page_is(self):
        finger = self.out["finger"][-1]
        self.assertEqual((finger["event"], finger["numbers"]["offX"], finger["numbers"]["offY"]), ("finger", 0, 82))
        self.assertNotIn("tapX", finger["numbers"])
        self.assertEqual(self.out["fingers"], len(self.out["finger"]))  # only the first
        self.assertIsNotNone(screen_log.check({"entries": [finger]}, now=1.8e9))

    def test_no_height_is_not_called_landscape(self):
        self.assertEqual(self.out["noHeight"], [["stuck", 0, "closed upright", "closed upright"]])

    def test_entries_wait_for_the_network_and_are_bounded(self):
        self.assertEqual(self.out["offline"], 1)
        self.assertGreater(self.out["bounded"], 50)
        self.assertLessEqual(self.out["bounded"], 80)
        left, posts, most = self.out["online"]
        self.assertEqual(left, 0)
        self.assertGreater(posts, 1)
        self.assertLessEqual(most, 15)

    def test_a_refused_batch_is_dropped_and_a_busy_server_is_asked_again(self):
        self.assertEqual((self.out["refused"], self.out["later"]), (0, 1))


def entry(**changes):
    return {"event": "launch", "launch": "0123abcd", "n": 0, "t": time.time() * 1000, "after": 0, "before": "",
            "state": "closed upright", "marks": ["glass", "short"], "numbers": {"innerW": 466, "innerH": 596, "dpr": 3},
            **changes}


class Check(unittest.TestCase):
    def test_a_good_one(self):
        self.assertEqual(len(screen_log.check({"entries": [entry(), entry(n=1, numbers={"build": 1798431655})]})), 2)

    def test_anything_else_refuses_it_all(self):
        bad = [{"event": "note.md"}, {"launch": "x"}, {"launch": "0123ABCD\n"}, {"n": -1}, {"n": True}, {"t": 5}, {"after": "1"}, {"before": "notes"},
               {"state": ""}, {"marks": ["secret"]}, {"marks": [[]]}, {"marks": "glass"}, {"numbers": {}}, {"numbers": {"note": 1}},
               {"numbers": {"innerW": "466"}}, {"numbers": {"innerW": True}}, {"numbers": {"innerW": 1e9}},
               {"numbers": {"innerW": float("nan")}}, {"event": []}, {"text": "typed"}, {"event": "tap"},
               {"event": "tap", "tap": {"want": "tab", "target": "tab", "hit": "note.md"}}, {"numbers": {"tapX": 5}},
               {"tap": {"want": "tab", "target": "tab", "hit": "tab"}}]
        for change in bad:
            with self.subTest(change=change):
                self.assertIsNone(screen_log.check({"entries": [entry(), entry(**change)]}))
        for body in (None, [], {}, {"entries": []}, {"entries": [entry()], "x": 1}, {"entries": [entry()] * 21}, {"entries": [5]}):
            self.assertIsNone(screen_log.check(body))


class File(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = str(Path(self.dir.name) / "logs" / "screen.jsonl")

    def test_it_is_capped_and_rotated(self):
        log = screen_log.Log(self.path)
        self.addCleanup(log.close)
        with mock.patch.object(screen_log, "MAX_BYTES", 2000):
            for n in range(60):
                log.write([entry(n=n)])
        files = sorted(Path(self.path).parent.iterdir())
        self.assertEqual([f.name for f in files], ["screen.jsonl", "screen.jsonl.1", "screen.jsonl.2"])
        self.assertTrue(all(f.stat().st_size <= 2000 for f in files))
        self.assertEqual(screen_log.read(self.path)[-1]["n"], 59)

    def test_a_tap_in_the_timeline(self):
        tap = entry(event="tap", tap={"want": "tab", "target": "page", "hit": "none"},
                    numbers={"innerW": 466, "innerH": 0, "tapX": 420, "tapY": 330, "offX": 0, "offY": 82, "click": 0,
                             "cancelled": 0, "went": 0})
        self.assertIsNotNone(screen_log.check({"entries": [tap]}))
        self.assertIn("tap at 420,330 (screen +0,+82) on tab: went to page, test finds none, NO CLICK",
                      screen_log.timeline([tap]))

    def test_the_keyboard_and_an_empty_bar_in_the_timeline(self):
        page = {"outerW": 669, "outerH": 951, "innerW": 669, "innerH": 871, "layoutH": 869, "bodyH": 871, "bodyTop": 0}
        up = entry(event="keys-up", marks=["glass", "in-prompt", "kb"], numbers={**page, "bodyH": 517})
        down = entry(event="keys-down", numbers=page)
        self.assertIsNotNone(screen_log.check({"entries": [up, down]}))
        self.assertNotIn("EMPTY", screen_log.timeline([up]))
        self.assertIn("keys-down", screen_log.timeline([down]))
        self.assertIn("80 EMPTY UNDER THE PAGE", screen_log.timeline([down]))

    def test_the_first_finger_and_a_short_root_in_the_timeline(self):
        turn = {"innerW": 951, "innerH": 669, "layoutH": 587, "pageTop": 0, "scrollY": 0}
        right = entry(event="finger", numbers={**turn, "offX": 0, "offY": 0})
        wrong = entry(event="finger", numbers={**turn, "pageTop": -82, "offX": 0, "offY": 82})
        self.assertIsNotNone(screen_log.check({"entries": [right, wrong]}))
        out = screen_log.timeline([right])
        self.assertIn("where it is drawn  ROOT 82 SHORT", out)
        self.assertNotIn("OFF ITS PLACE", out)
        self.assertRegex(screen_log.timeline([wrong]), r"BESIDE IT by 0,82  ROOT 82 SHORT  PAGE OFF ITS PLACE by -82")

    def test_the_rate(self):
        now = [0.0]
        log = screen_log.Log(self.path, clock=lambda: now[0])
        self.assertTrue(all(log.allowed() for _ in range(screen_log.POSTS)))
        self.assertFalse(log.allowed())
        now[0] = screen_log.WINDOW_S + 1
        self.assertTrue(log.allowed())

    def test_the_timeline(self):
        log = screen_log.Log(self.path)
        self.addCleanup(log.close)
        t = time.time() * 1000
        opened = entry(n=1, t=t + 5000, event="open", before="closed upright", state="open upright")
        log.write([entry(t=t), opened, copy.deepcopy(opened)])  # sent twice
        text = screen_log.timeline(screen_log.read(self.path))
        self.assertIn("launch 0123abcd  closed upright", text)
        self.assertEqual(text.count("open: closed upright -> open upright"), 1)
        self.assertIn("inner 466x596", text)
        self.assertIn("marks glass short", text)
        self.assertIn("Nothing yet", screen_log.timeline([]))


class Route(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "screen.jsonl"
        for patch in (mock.patch.object(screen_log, "PATH", str(self.path)), mock.patch.object(screen_log, "POSTS", 3)):
            patch.start()
            self.addCleanup(patch.stop)
        self.httpd = server.build("127.0.0.1", 0, "tok")
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def post(self, body, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        try:
            c.request("POST", "/api/voice/screens", body if isinstance(body, (bytes, str)) else json.dumps(body),
                      {"Cookie": f"{auth.COOKIE}=tok", "X-Notes-Viewer": "1"} if headers is None else headers)
            return c.getresponse().status
        finally:
            c.close()

    def test_the_token_the_header_the_shape_the_size_and_the_rate(self):
        good = {"entries": [entry()]}
        self.assertEqual(self.post(good, {"X-Notes-Viewer": "1"}), 401)
        self.assertEqual(self.post(good, {"Cookie": f"{auth.COOKIE}=tok"}), 403)
        self.assertEqual(self.post("{"), 400)
        self.assertEqual(self.post({"entries": [entry(note="a.md")]}), 400)
        self.assertEqual(self.post({"entries": "x" * screen_log.BODY_LIMIT}), 413)
        self.assertFalse(self.path.exists())
        self.assertEqual([self.post(good) for _ in range(4)], [200, 200, 200, 429])
        self.assertEqual(json.loads(self.path.read_text().splitlines()[0])["event"], "launch")


class Page(unittest.TestCase):
    def test_it_is_loaded_after_the_layout_it_reads(self):
        html = (STATIC / "index.html").read_text()
        self.assertLess(html.index("/static/glass.js"), html.index("/static/screen-log.js"))
        self.assertIn("'/static/screen-log.js'", (STATIC / "sw.js").read_text())


if __name__ == "__main__":
    unittest.main()
