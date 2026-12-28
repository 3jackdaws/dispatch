"""The touch layout (dispatch/notes_viewer/static/glass.js, glass.css): only on a finger's screen under 1000 px, never in
Dispatch.app's window or a desktop browser, and what its marks say. glass.js runs in node on a stand-in page (skipped when
node isn't installed).

Run with `make test`.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"
NODE = shutil.which("node")

SCRIPT = r"""
const fs = require('fs')
const src = fs.readFileSync(process.argv[1], 'utf8')
function run ({ width = 402, touch = true, mac = false, left = 0, right = 0, stored = null, more = false, blur = true, screenWidth = 402, height = 874, top = 0, installed = false, drift = 0, fixes = true, gaveUp = false, large = 0, late = null }) {
  const el = () => { const attrs = {}, classes = new Set(); return { attrs, dataset: {}, style: { setProperty () {} }, hidden: false,
    setAttribute (k, v) { attrs[k] = v }, removeAttribute (k) { delete attrs[k] }, hasAttribute: k => k in attrs, prepend () {}, addEventListener () {}, append () {},
    clientHeight: 800, offsetHeight: large, classList: { contains: c => classes.has(c), toggle: (c, on) => on ? classes.add(c) : classes.delete(c),
      add: c => classes.add(c), remove: (...c) => c.forEach(x => classes.delete(x)) } } }
  const root = el(), body = el(), kept = {}, wrote = [], timers = []
  root.clientHeight = height - drift
  const tag = { get content () { return wrote.at(-1) || 'viewport-fit=cover' }, set content (v) { wrote.push(v); if (fixes && v.includes('cover')) { root.clientHeight = height; window.visualViewport.pageTop = 0 } } }
  if (mac) root.dataset.macWindow = 'glass'
  if (gaveUp) kept['nv.repair'] = 'no'
  if (stored) kept['nv.look'] = JSON.stringify(stored)
  const document = { documentElement: root, body, createElement: el, getElementById: el, hidden: false, activeElement: null, querySelector: q => q.includes('viewport') ? tag : null, querySelectorAll: () => [], addEventListener () {} }
  const matchMedia = q => ({ addEventListener () {}, matches: q.includes('pointer: coarse') ? touch && width < 1000 : q.includes('min-width: 640px') ? width >= 640 : q.includes('contrast') ? more : false })
  const heard = {}, seen = []
  class Seen { constructor (f) { this.f = f } observe (e) { seen.push(this.f) } }
  const window = { ResizeObserver: Seen, innerWidth: width, innerHeight: height, outerWidth: width, outerHeight: height + drift, scrollY: 0, scrollTo () {}, visualViewport: { pageTop: -drift, addEventListener () {} }, addEventListener (k, f) { (heard[k] ||= []).push(f) } }
  const f = new Function('window', 'document', 'matchMedia', 'localStorage', 'getComputedStyle', 'CSS', 'MutationObserver', 'navigator', 'screen', 'setTimeout', 'clearTimeout', 'requestAnimationFrame', 'ResizeObserver', src + ';return window.glass')
  const glass = f(window, document, matchMedia, { getItem: k => kept[k] || null, setItem: (k, v) => { kept[k] = v } },
    () => ({ paddingLeft: left + 'px', paddingRight: right + 'px', paddingTop: top + 'px' }), { supports: () => blur }, class { observe () {} }, { standalone: installed }, { width: screenWidth, height: 874 }, f => timers.push(f), () => {}, () => {}, Seen)
  const marks = () => Object.keys(root.attrs).sort()
  const out = { on: glass.on, marks: marks(), strip: root.dataset.strip || '' }
  for (let i = 0; i < 40 && timers.length; i++) timers.shift()()
  out.wrote = wrote; out.heal = kept['nv.repair']; out.healed = marks()
  if (late) { // turned: the page is resized first, and its insets come after
    wrote.length = 0
    Object.assign(window, { innerWidth: late.width, innerHeight: late.height, outerWidth: late.width, outerHeight: late.height }); width = late.width; root.clientHeight = late.height
    heard.resize.forEach(f => f()); out.early = root.dataset.strip || ''
    left = 0; right = late.right; top = 0; seen.forEach(f => f()); out.late = root.dataset.strip || ''
    for (let i = 0; i < 40 && timers.length; i++) timers.shift()()
    out.turnWrote = [...wrote]; out.left = timers.length
  }
  glass.set('wash', false)
  return { ...out, after: marks(), kept: kept['nv.look'], tallest: glass.tallest() }
}
console.log(JSON.stringify({
  phone: run({}), desktop: run({ touch: false }), wideTouch: run({ width: 1180 }), mac: run({ mac: true }),
  strip: run({ width: 466, right: 84, screenWidth: 466 }), stripLeft: run({ width: 678, left: 84 }), sideways: run({ width: 874, left: 62, right: 62 }),
  solid: run({ stored: { solid: true } }), plain: run({ stored: { wash: false } }), contrast: run({ more: true }), noBlur: run({ blur: false }),
  cut: run({ installed: true, height: 812, top: 62 }), full: run({ installed: true, height: 874, top: 62 }), below: run({ installed: true, height: 812 }), tab: run({ height: 812, top: 62 }),
  adrift: run({ installed: true, height: 669, width: 867, drift: 82 }), stuck: run({ installed: true, height: 669, width: 867, drift: 82, fixes: false }), tabDrift: run({ height: 669, width: 867, drift: 82 }),
  'given up': run({ installed: true, height: 669, width: 867, drift: 82, fixes: false, gaveUp: true }), reserved: run({ installed: true, height: 869, width: 669, large: 951 }),
  upright: run({ installed: true, width: 669, height: 951, top: 82 }), ipad: run({ width: 744, height: 1133, top: 32 }),
  short: run({ width: 382, screenWidth: 466 }),
  turned: run({ installed: true, width: 669, height: 951, top: 82, late: { width: 951, height: 669, right: 84 } }),
  closed: run({ installed: true, width: 669, height: 951, top: 82, gaveUp: true, late: { width: 466, height: 678, right: 84 } }),
  tabTurned: run({ width: 669, height: 951, top: 82, late: { width: 951, height: 669, right: 84 } })
}))
"""


class Files(unittest.TestCase):
    def test_every_rule_is_under_the_mark(self):
        css = re.sub(r"/\*.*?\*/", "", (STATIC / "glass.css").read_text(), flags=re.S)
        depth, prelude, tops = 0, "", []
        for ch in css:
            if ch == "{":
                if depth == 0:
                    tops.append(prelude.strip())
                depth, prelude = depth + 1, ""
            elif ch == "}":
                depth, prelude = depth - 1, ""
            else:
                prelude += ch
        self.assertEqual(depth, 0)
        self.assertEqual(tops, [":root[data-glass]", "@media (prefers-reduced-motion: reduce)"])
        inner = css[css.index("@media (prefers-reduced-motion: reduce)"):]
        self.assertRegex(inner, r"^@media \(prefers-reduced-motion: reduce\) \{ :root\[data-glass\] [^{}]*\{[^{}]*\} \}\s*$")

    def test_the_page_and_its_service_worker_have_the_files(self):
        html, sw = (STATIC / "index.html").read_text(), (STATIC / "sw.js").read_text()
        self.assertLess(html.index("/static/app.css"), html.index("/static/glass.css"))
        self.assertLess(html.index("/static/glass.js"), html.index("/static/app.js"))  # app.js asks it
        for name in ("glass.css", "glass.js"):
            self.assertIn(f"'/static/{name}'", sw)

    def test_the_home_screen_app_asks_for_the_whole_screen(self):
        css = (STATIC / "app.css").read_text()
        block = css[css.index("@media (display-mode: standalone), (display-mode: fullscreen) {"):][:220]
        self.assertIn("html { height: 100vh; overflow: hidden; }", block)
        self.assertIn("body { bottom: auto; height: max(100%, 100dvh); }", block)

    def test_nothing_to_tap_is_in_ios_strip_over_the_page(self):
        css = re.sub(r"/\*.*?\*/", "", (STATIC / "glass.css").read_text(), flags=re.S)
        self.assertIn("--sat: env(safe-area-inset-top);", css)
        self.assertEqual(css.count("--sat:"), 1)  # no layout takes the strip for its own: no touch there reaches the page
        self.assertIn("top: calc(var(--sat) + 7px)", css)
        # open and upright the titles stand in the strip, and their buttons 55 px lower, under it: 82 - 53 + 55 = 84
        self.assertIn("&[data-high] :is(.topbar, .side-head, .panel-head) { top: calc(var(--sat) - 53px); }", css)
        for part in (":is(.topbar, .side-head) .icon-btn", ".topbar .overflow"):
            self.assertRegex(css, r"&\[data-high\] " + re.escape(part) + r" \{ position: absolute; [^}]*top: 55px; \}")
        self.assertIn("&[data-high] { --head: var(--sat); }", css)  # and the page starts there too: no row of its own for them

    def test_no_layout_goes_by_a_phones_name(self):
        for name in ("glass.js", "glass.css"):
            self.assertNotRegex((STATIC / name).read_text().split("numbers()")[0], r"userAgent|platform")


# An installed app on a phone that opens, step by step: the sizes are the ones the phone sent (make screen-log)
REPAIR = r"""
const src = require('fs').readFileSync(process.argv[1], 'utf8')
const UPRIGHT = { w: 669, h: 951, lay: 869, top: 82 }, SIDE = { w: 951, h: 669, lay: 669, right: 84 }, CLOSED = { w: 466, h: 678, lay: 678, right: 84 }
const LEFT = { ...SIDE, lay: 587, page: -82 } // turned from upright, 82 px still kept: the page starts that far down
const SHORT = { ...SIDE, lay: 587 } // the same turn with only the root short: the page stands at 0
function phone (at, { helpsNot = false, dead = false, kept = {}, session = {} } = {}) {
  const p = { log: [], reloads: 0, now: 0, kept, session, writes: 0 }
  let timers = [], v = at
  const on = {}, seen = [], attrs = {}, hear = (k, f) => { (on[k] ||= []).push(f) }
  const el = () => ({ attrs: {}, dataset: {}, style: { setProperty () {} }, setAttribute () {}, removeAttribute () {}, prepend () {}, addEventListener () {}, append () {}, clientHeight: 678, offsetHeight: 0, classList: { contains: () => false, toggle () {}, remove () {} } })
  const root = { ...el(), attrs, setAttribute (k) { attrs[k] = '' }, removeAttribute (k) { delete attrs[k] }, hasAttribute: k => k in attrs, get clientHeight () { return v.lay } }
  const tag = { c: 'viewport-fit=cover', get content () { return this.c }, set content (c) { this.c = c; p.writes++; if (c.includes('cover') && !helpsNot && v.page) p.size(SIDE, false) } }
  const document = { documentElement: root, body: el(), hidden: false, activeElement: null, createElement: el, getElementById: el, querySelector: q => q.includes('viewport') ? tag : null, querySelectorAll: () => [], addEventListener: hear }
  const window = { ResizeObserver: class { constructor (f) { this.f = f } observe () { seen.push(this.f) } }, get innerWidth () { return v.inW ?? v.w }, get innerHeight () { return v.h }, get outerWidth () { return v.w }, get outerHeight () { return v.out ?? v.h }, get scrollY () { return v.page || 0 }, visualViewport: { get pageTop () { return v.page || 0 } }, addEventListener: hear }
  const store = o => ({ getItem: k => o[k] ?? null, setItem: (k, x) => { o[k] = x } })
  const env = { window, document, matchMedia: q => ({ addEventListener () {}, matches: q.includes('coarse') ? true : q.includes('640px') ? v.w >= 640 : false }), localStorage: store(kept), sessionStorage: store(session),
    getComputedStyle: () => ({ paddingTop: (v.top || 0) + 'px', paddingRight: (v.right || 0) + 'px', paddingLeft: '0px' }), CSS: { supports: () => true }, MutationObserver: class { observe () {} }, navigator: { standalone: true }, screen: { width: 466, height: 678 },
    setTimeout: (f, ms) => { const t = { f, at: p.now + ms }; timers.push(t); return t }, clearTimeout: t => { timers = timers.filter(x => x !== t) }, requestAnimationFrame () {}, ResizeObserver: window.ResizeObserver, location: { reload () { p.reloads++ } }, Date: { now: () => 1e12 + p.now } }
  const glass = new Function(...Object.keys(env), src + ';return window.glass')(...Object.values(env))
  glass.onheal(w => p.log.push(w))
  p.wait = ms => { const end = p.now + ms; for (;;) { const t = timers.filter(x => x.at <= end).sort((a, b) => a.at - b.at)[0]; if (!t) break; timers = timers.filter(x => x !== t); p.now = t.at; t.f() } p.now = end; return p }
  p.size = (to, tell = true) => { v = to; if (tell) { on.resize.forEach(f => f()); seen.forEach(f => f()) } return p }
  p.touch = off => { on.touchstart.forEach(f => f({ touches: [{ screenY: 300 + off, clientY: 300 }] })); return p }
  p.lift = () => { on.touchend.forEach(f => f({ touches: [] })); return p }
  p.click = () => on.click.forEach(f => f({}))
  p.marks = () => Object.keys(attrs)
  p.left = () => timers.length
  p.say = () => ({ log: p.log.splice(0), reloads: p.reloads, tag: tag.c, writes: p.writes, left: timers.length })
  return p
}
const DEAD = { ...CLOSED, h: 0, out: 678 }, out = {}
out.uprightLaunch = phone(UPRIGHT).wait(9000).say()
let p = phone(SIDE).wait(5000); p.size(UPRIGHT).wait(9000); out.toUpright = { ...p.say(), adrift: p.marks().includes('data-adrift') }
p.size(LEFT).wait(9000); out.toItsSide = p.say()
p.size(CLOSED).wait(9000); out.toClosed = p.say(); p.size(SIDE).wait(9000); out.opened = p.say()
p.size(UPRIGHT).wait(5000).size(CLOSED).wait(9000); out.uprightToClosed = p.say()
p = phone(UPRIGHT).wait(5000).size({ w: 466, h: 678, lay: 596, top: 82 }).wait(9000); out.closedWithStrip = p.say()
p = phone(UPRIGHT).wait(5000).size(CLOSED).wait(100).size(UPRIGHT).wait(9000); out.awayAndBack = p.say()
p = phone(UPRIGHT).wait(5000).size(LEFT); for (let i = 1; i < 10; i++) p.wait(700).size({ ...LEFT, lay: 587 + i % 2 * 40, h: 669 - i % 2 }); out.inMotion = p.say()
p = phone(UPRIGHT, { helpsNot: true }).wait(5000).size(LEFT).wait(1250); p.wait(230).size(CLOSED); out.during = p.say(); p.size(DEAD, false).wait(1200); out.closedDuring = p.say(); p.wait(1210); out.found = p.say(); p.wait(9000); out.stuck = p.say()
const again = phone(DEAD, { session: p.session }).wait(9000); out.againAtOnce = again.say(); again.size(SIDE).wait(9000); out.back = again.say()
p = phone(DEAD).wait(1300); p.click(); out.clicked = p.wait(9000).say()
p = phone(UPRIGHT, { helpsNot: true }).wait(5000).size(LEFT).wait(1400).size(CLOSED).wait(9000); out.closedAndFine = p.say()
p = phone(SIDE).wait(5000); p.touch(0).wait(3000); const calm = p.say(); p.touch(82).wait(9000); out.finger = [calm.writes, p.say()]
p.touch(82).wait(9000); out.fingerAgain = p.say(); p.touch(82).wait(9000); out.fingerNoMore = p.say()
p = phone(SIDE).wait(5000).size(LEFT).touch(0).wait(3000); out.pulled = p.say(); p.lift().size(SIDE, false).wait(3000); out.letGo = p.say()
p = phone(UPRIGHT).wait(5000).size(SHORT).wait(200).touch(82).wait(9000); out.fingerInTurn = p.say()
p = phone({ ...SIDE, inW: 867 }).wait(9000); out.kept = p.say()
// the turns the phone logged (Dec 27 2026, 22:21:22 to 23:39:45): resized first, the insets 0.9 s after
p = phone(UPRIGHT).wait(5000); const seen = new Set()
for (let i = 0; i < 12; i++) { p.size({ ...SHORT, right: 0, top: 82 }).wait(302); p.marks().forEach(m => seen.add(m)); p.size({ ...SHORT, right: 0, top: 82 }).wait(600).size(SHORT); for (let k = 0; k < 9; k++) { p.wait(300); p.marks().forEach(m => seen.add(m)) } p.touch(0).wait(3000)
  if (i % 3 === 2) p.size(CLOSED).wait(4000).size(SHORT).wait(4000); p.size(UPRIGHT).wait(4000) }
out.turns = { ...p.say(), marks: [...seen] }
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(NODE, "node is not installed")
class Repair(unittest.TestCase):
    """Writing the viewport tag anew: only for something wrong, on a phone at rest, and never counted as done on a page
    without a size."""
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", REPAIR, str(STATIC / "glass.js")], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def test_open_and_upright_is_as_it_should_be(self):
        self.assertEqual(self.out["uprightLaunch"]["writes"], 0)
        self.assertEqual((self.out["toUpright"]["writes"], self.out["toUpright"]["adrift"]), (0, False))

    def test_away_and_back_to_upright_there_is_nothing_to_put_right(self):
        self.assertEqual((self.out["awayAndBack"]["log"], self.out["awayAndBack"]["writes"]), ([], 0))  # it made the page jump 82 px

    def test_turned_from_upright_it_is_put_right(self):
        self.assertEqual(self.out["toItsSide"]["log"], ["heal", "heal-ok"])

    def test_a_short_root_alone_is_no_fault(self):
        # every repair of the last launches was started by it, on a page that was right, and moved it: 951, 867, 951 wide
        self.assertEqual((self.out["turns"]["log"], self.out["turns"]["writes"], self.out["turns"]["left"]), ([], 0, 0))
        self.assertNotIn("data-adrift", self.out["turns"]["marks"])

    def test_closing_and_opening_with_nothing_wrong_writes_nothing(self):
        self.assertEqual(self.out["toClosed"]["log"], [])
        self.assertEqual(self.out["opened"]["log"], [])

    def test_a_closed_phone_is_never_repaired(self):  # it left the page 0 high, taking no taps
        self.assertEqual(self.out["uprightToClosed"]["log"], [])
        self.assertEqual(self.out["closedWithStrip"]["log"], [])

    def test_never_while_the_size_still_changes(self):
        self.assertEqual((self.out["inMotion"]["log"], self.out["inMotion"]["writes"]), ([], 0))

    def test_closed_during_one_with_no_height_after_is_no_success(self):
        self.assertEqual(self.out["during"]["log"], ["heal"])
        self.assertIn("cover", self.out["during"]["tag"])
        self.assertEqual(self.out["closedDuring"]["log"], ["heal-turned"])
        self.assertEqual(self.out["found"]["log"], ["stuck"])
        self.assertEqual(self.out["stuck"]["writes"], self.out["during"]["writes"])  # the tag is left alone then
        self.assertEqual(self.out["stuck"]["reloads"], 1)

    def test_it_is_loaded_again_once_and_not_round_and_round(self):
        self.assertEqual((self.out["againAtOnce"]["reloads"], self.out["againAtOnce"]["left"]), (0, 0))
        self.assertEqual(self.out["back"]["reloads"], 0)
        self.assertEqual((self.out["clicked"]["log"], self.out["clicked"]["reloads"]), (["stuck"], 0))  # it takes taps

    def test_closed_during_one_and_fine_after(self):
        self.assertEqual(self.out["closedAndFine"]["reloads"], 0)
        self.assertEqual(self.out["closedAndFine"]["log"], ["heal", "heal-turned"])

    def test_a_finger_beside_where_the_page_has_it(self):
        calm, finger = self.out["finger"]
        self.assertEqual(calm, 0)
        self.assertEqual(finger["log"], ["heal", "heal-ok"])
        self.assertEqual(self.out["fingerAgain"]["log"], ["heal-failed"])  # still beside it after a repair: that is no help
        self.assertEqual((self.out["fingerNoMore"]["log"], self.out["fingerNoMore"]["writes"]), ([], self.out["fingerAgain"]["writes"]))
        self.assertEqual(self.out["fingerInTurn"]["log"], [])  # while it turns the page can be anywhere
        self.assertEqual(self.out["pulled"]["log"] + self.out["letGo"]["log"], [])  # pulled down past its top
        self.assertEqual(self.out["kept"]["log"], [])  # the strip kept beside the page is a layout too


@unittest.skipUnless(NODE, "node is not installed")
class Marks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", SCRIPT, str(STATIC / "glass.js")], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def test_on_a_phone_only(self):
        self.assertTrue(self.out["phone"]["on"])
        self.assertEqual(self.out["phone"]["marks"], ["data-glass", "data-wash"])
        for name in ("desktop", "wideTouch", "mac"):
            self.assertFalse(self.out[name]["on"], name)
            self.assertEqual(self.out[name]["marks"], [], name)
            self.assertEqual(self.out[name]["tallest"], 132, name)

    def test_the_camera_strip_is_a_wide_inset_at_one_side(self):
        self.assertEqual(self.out["strip"]["strip"], "right")
        self.assertEqual(self.out["stripLeft"]["strip"], "left")
        self.assertEqual(self.out["sideways"]["strip"], "")

    def test_a_page_narrower_than_the_screen(self):
        self.assertIn("data-inset", self.out["short"]["marks"])

    def test_a_home_screen_app_that_ios_left_short(self):
        self.assertIn("data-short", self.out["cut"]["marks"])
        for name in ("full", "below", "tab"):  # the whole screen; a page that starts under the status bar; Safari
            self.assertNotIn("data-short", self.out[name]["marks"], name)

    def test_an_open_phone_held_upright_is_marked(self):
        self.assertIn("data-high", self.out["upright"]["marks"])
        for name in ("full", "phone", "ipad", "strip", "mac"):
            self.assertNotIn("data-high", self.out[name]["marks"], name)

    def test_a_home_screen_app_that_ios_laid_out_wrong_is_laid_out_again(self):
        self.assertEqual(self.out["adrift"]["wrote"], ["viewport-fit=auto", "viewport-fit=cover"])
        self.assertNotIn("data-adrift", self.out["adrift"]["healed"])
        self.assertEqual(len(self.out["stuck"]["wrote"]), 2)  # once; it didn't help, so never again on this device
        self.assertEqual(self.out["stuck"]["heal"], "no")
        self.assertEqual(self.out["given up"]["wrote"], [])
        self.assertEqual(self.out["reserved"]["wrote"], [])  # the strip is iOS's own: nothing to repair
        for name in ("full", "tabDrift", "phone", "desktop", "mac"):
            self.assertEqual(self.out[name]["wrote"], [], name)

    def test_a_turn_or_a_fold_is_looked_at_again_when_the_insets_come(self):
        for name in ("turned", "closed", "tabTurned"):
            self.assertEqual((self.out[name]["early"], self.out[name]["late"]), ("", "right"), name)
        for name in ("turned", "closed"):  # and nothing is written where nothing is seen to be wrong
            self.assertEqual(self.out[name]["turnWrote"], [], name)
            self.assertEqual(self.out[name]["left"], 0, name)
        self.assertEqual(self.out["tabTurned"]["turnWrote"], [])  # Safari's own page: left alone

    def test_the_colour_behind_can_be_switched_off_and_stays_off(self):
        self.assertEqual(self.out["phone"]["after"], ["data-glass"])
        self.assertEqual(json.loads(self.out["phone"]["kept"]), {"wash": False, "solid": False})
        self.assertEqual(self.out["plain"]["marks"], ["data-glass"])

    def test_solid_when_asked_or_when_the_browser_cannot_blur(self):
        self.assertIn("data-solid", self.out["solid"]["marks"])
        self.assertIn("data-solid", self.out["noBlur"]["marks"])
        self.assertIn("data-more", self.out["contrast"]["marks"])


if __name__ == "__main__":
    unittest.main()
