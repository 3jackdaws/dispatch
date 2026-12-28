"""The keyboard on a phone: app.js's fitViewport on the numbers iOS gives, in the orders its events come (in node on a
stand-in page; skipped without node), and what the viewport tag asks for.

Run with `make test`.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"
NODE = shutil.which("node")

SCRIPT = r"""
const all = require('fs').readFileSync(process.argv[1], 'utf8')
const src = all.slice(all.indexOf('  // Keyboard-safe: while'), all.indexOf('  // the composer floats over the page: the page leaves'))
const SIZES = { upright: [669, 951, 869], landscape: [951, 669, 587], closed: [466, 678, 678], phone: [390, 844, 844] }
function page (size, installed = true) {
  const [w, h, lay] = SIZES[size], on = {}, p = { scrolled: [] }
  let timers = [], now = 0
  const hear = (k, f) => { (on[k] ||= []).push(f) }, say = k => (on[k] || []).forEach(f => f({}))
  const vv = { height: h, offsetTop: 0, scale: 1, addEventListener: (k, f) => hear('vv' + k, f) }
  const window = { innerWidth: w, innerHeight: h, visualViewport: vv, scrollY: 0, addEventListener: hear, scrollTo: (x, y) => { p.scrolled.push(y); window.scrollY = y; vv.offsetTop = y } }
  const cls = new Set(), box = { matches: () => true, value: '' }, other = { matches: () => true }
  const document = { hidden: false, activeElement: null, addEventListener: hear, documentElement: { clientHeight: lay }, body: { style: {}, classList: { toggle: (k, v) => { v ? cls.add(k) : cls.delete(k) } } } }
  const env = { window, document, promptText: box, fitPrompt () {}, nearEnd: () => false, toEnd () {}, glass: { on: true, installed: () => installed, settle () {} }, requestAnimationFrame () {},
    setTimeout: (f, ms) => { const t = { f, at: now + ms }; timers.push(t); return t }, clearTimeout: t => { timers = timers.filter(x => x !== t) } }
  new Function(...Object.keys(env), src)(...Object.values(env))
  p.wait = ms => { const end = now + ms; for (;;) { const t = timers.filter(x => x.at <= end).sort((a, b) => a.at - b.at)[0]; if (!t) break; timers = timers.filter(x => x !== t); now = t.at; t.f() } now = end; return p }
  p.focus = (el = box) => { document.activeElement = el; say('focusin'); return p }
  p.blur = () => { document.activeElement = null; say('focusout'); return p }
  p.see = (height, top = 0, tell = true) => { vv.height = height; vv.offsetTop = top; window.scrollY = top; if (tell) say('vvresize'); return p }
  p.cut = height => { window.innerHeight = height; return p }
  p.back = () => { say('visibilitychange'); return p }
  p.left = () => timers.length
  p.say = () => [document.body.style.top || '', document.body.style.height || '', cls.has('kb')]
  p.up = () => p.focus().wait(100).see(h - 400, 60).wait(700)
  p.h = h; p.other = other
  return p
}
const out = {}
for (const size of Object.keys(SIZES)) {
  const o = out[size] = {}, go = f => { const p = page(size); p.up(); o.up = p.say(); f(p); return [p.say(), p.scrolled, p.left()] }
  o.want = ['60px', SIZES[size][1] - 400 + 'px', true]
  o.gone = {
    'focus, then the size': go(p => p.blur().wait(300).see(p.h).wait(2000)),
    'the size, then focus': go(p => p.see(p.h).wait(300).blur().wait(2000)),
    'the size, focus kept': go(p => p.see(p.h).wait(2000)),
    'the size without a word, focus kept': go(p => p.see(p.h, 0, false).wait(2000)),
    'focus, the size without a word': go(p => p.blur().wait(300).see(p.h, 0, false).wait(2000)),
    'left scrolled': go(p => p.blur().wait(300).see(p.h, 60).wait(2000)),
    'away and back': go(p => { p.blur().see(p.h, 0, false).back().wait(2000) }),
    'left short by the root': go(p => p.see(SIZES[size][2]).wait(2000)),
  }
}
let p = page('upright').focus(null); p = page('upright'); p.focus(p.other).wait(100).see(551).wait(100); out.search = p.say()
p = page('upright').focus().wait(100).cut(517).see(517, 434).wait(700); out.moved = p.say()
p = page('phone', false).focus().wait(100).cut(500).see(500).wait(700); p.blur().cut(844).see(844).wait(2000); out.android = [p.say(), p.scrolled]
console.log(JSON.stringify(out))
"""


class Tag(unittest.TestCase):
    def test_ios_is_not_asked_to_shorten_the_page(self):
        # Safari 27.3 left it 871 px high of 951 once the keyboard was gone: an empty bar under the page
        tag = next(line for line in (STATIC / "index.html").read_text().splitlines() if 'name="viewport"' in line)
        self.assertNotIn("interactive-widget", tag)
        self.assertIn("if (tag && navigator.standalone === undefined) tag.content += ', interactive-widget=resizes-content';",
                      (STATIC / "glass.js").read_text())


@unittest.skipUnless(NODE, "node is not installed")
class Keyboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", SCRIPT, str(STATIC / "app.js")], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def test_the_page_is_what_is_above_it(self):
        for size in ("upright", "landscape", "closed", "phone"):
            self.assertEqual(self.out[size]["up"], self.out[size]["want"], size)
        self.assertEqual(self.out["search"], ["0px", "551px", True])  # any text box, not only the prompt
        self.assertEqual(self.out["moved"], ["434px", "517px", True])  # innerHeight cut with it: the root says how much

    def test_the_page_is_whole_again_however_it_goes(self):
        for size in ("upright", "landscape", "closed", "phone"):
            for how, (page, scrolled, timers) in self.out[size]["gone"].items():
                with self.subTest(size=size, how=how):
                    self.assertEqual((page, timers), (["", "", False], 0))
                    self.assertEqual(scrolled, [0] if how == "left scrolled" else [])

    def test_where_the_page_shortens_itself_nothing_is_done(self):
        self.assertEqual(self.out["android"], [["", "", False], []])


if __name__ == "__main__":
    unittest.main()
