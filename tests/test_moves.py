"""How a page of the companion site moves in (dispatch/notes_viewer/static/moves.js): which animation a step gets, and when there
is none. Runs in node (skipped without it).

Run with `make test`.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"
NODE = shutil.which("node")

KIND = r"""
const { kind } = require(process.argv[1])
console.log(JSON.stringify(JSON.parse(process.argv[2]).map(([a, b, o]) => kind(a, b, o || {}))))
"""

RUN = r"""
const src = require('fs').readFileSync(process.argv[1], 'utf8')
function page ({ support = true, calm = false, coarse = true, tells = true } = {}) {
  const p = { on: {}, now: 5000, started: [], skipped: 0, drawn: 0 }, classes = new Set()
  const root = { classList: { add: (...c) => c.forEach(x => classes.add(x)), remove: (...c) => c.forEach(x => classes.delete(x)) } }
  const listen = (k, f) => { p.on[k] = f }
  const document = { documentElement: root, hidden: false, body: {}, addEventListener: listen, startViewTransition: !support ? undefined : draw => {
    p.started.push([...classes].join(' '))
    const t = { skipTransition () { p.skipped++ }, ready: Promise.resolve(), updateCallbackDone: Promise.resolve().then(draw) }
    t.finished = new Promise(done => { t.end = done }); p.last = t; return t } }
  p.glass = { healing: false, onheal: f => { p.heal = f } }
  p.document = document; p.classes = classes
  const window = { glass: p.glass, addEventListener: listen }
  new Function('window', 'document', 'matchMedia', 'performance', 'setTimeout', 'clearTimeout', 'module', src)(window, document, q => ({ matches: q.includes('reduce') ? calm : coarse }), { now: () => p.now }, (f, ms) => { p.limit = { f, ms }; return p.limit }, t => { t.off = true }, undefined)
  p.moves = window.moves
  p.run = async (kind = 'tab') => { const n = p.started.length; await p.moves.run(kind, () => { p.drawn++ }); return p.started.length - n }
  p.step = (state, ua) => p.on.popstate(ua === undefined ? { state } : { state, hasUAVisualTransition: ua })
  return p
}
;(async () => {
  const out = {}
  let p = page(); out.runs = [await p.run('in cols'), p.started[0], p.drawn]
  p.last.end(); await 0; await 0; out.cleaned = [...p.classes]; out.limitOff = p.limit.off
  const q = page(); await q.run(); q.limit.f(); out.limit = [q.limit.ms, q.skipped]
  out.none = await p.run(null)
  p.document.hidden = true; out.hidden = await p.run(); p.document.hidden = false
  p.glass.healing = true; out.healing = await p.run(); p.glass.healing = false
  p.on.resize(); out.resized = await p.run(); p.now += 2000; out.after = await p.run(); out.all = p.drawn
  const n = p.skipped; p.on.resize(); p.heal('heal'); p.on.pointerdown({ target: {} }); out.ended = p.skipped - n
  out.noSupport = [await page({ support: false }).run(), await page({ calm: true }).run()]
  p = page()
  const shown = (...a) => { p.step(...a); return [p.moves.shown(), p.moves.shown()] }
  out.shown = { swipe: shown({ nv: 1 }, true), back: shown({ nv: 1 }, false), link: shown(null, false), silentStep: shown({ nv: 1 }), silentLink: shown(null) }
  p = page({ coarse: false }); out.shown.mouse = shown({ nv: 1 })
  console.log(JSON.stringify(out))
})()
"""


def node(script, *args):
    out = subprocess.run([NODE, "-e", script, str(STATIC / "moves.js"), *args], capture_output=True, text=True, timeout=20)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class Kinds(unittest.TestCase):
    def check(self, cases, **opts):
        got = node(KIND, json.dumps([[a, b, {**opts, **(more[0] if more else {})}] for a, b, _, *more in cases]))
        for (a, b, want, *_), kind in zip(cases, got):
            with self.subTest(a=a, b=b):
                self.assertEqual(kind, want)

    def test_sections_fade(self):
        self.check([("#/files/", "#/agent", "tab"), ("#/view/a.md", "#/voice", "tab"), ("#/schedule", "#/settings", "tab"),
                    ("#/voice", "#/files/a%2Fb", "tab"), ("#/view/a.md", "#/agent", "tab", {"beside": True})])

    def test_no_move_for_the_first_page_the_same_one_a_worker_or_a_search(self):
        self.check([("", "#/agent", None), ("#/agent", "#/agent", None), ("#/agent", "#/agent/worker/x", None),
                    ("#/files/", "#/search/a", None), ("#/search/a", "#/search/ab", None), ("#/search/a", "#/files/", None)])

    def test_one_column_slides_in_and_out(self):
        self.check([("#/files/", "#/files/a", None), ("#/files/a", "#/files/a%2Fb", "in"), ("#/files/a%2Fb", "#/files/", "out"),
                    ("#/files/a", "#/files/ab", None), ("#/files/a", "#/view/a%2Fn.md", "in"), ("#/view/a%2Fn.md", "#/files/a", "out"),
                    ("#/view/n.md", "#/view/m.md", "in"), ("#/view/m.md", "#/view/n.md", "out", {"back": True}),
                    ("#/search/x", "#/view/n.md", "in")])

    def test_the_filters_over_the_list_change_in_place(self):
        cases = [("#/files/", "#/files/a", None), ("#/files/a", "#/files/", None), ("#/files/a", "#/files/b", None), ("#/files/", "#/agent-files", None)]
        self.check(cases)
        self.check(cases, beside=True, cols=True)

    def test_a_group_of_the_settings_slides_in_from_their_list_unless_it_is_beside_it(self):
        cases = [("#/settings", "#/settings/voices", "in"), ("#/settings/voices", "#/settings", "out"),
                 ("#/settings/voices", "#/settings/notes", None)]
        self.check(cases)
        self.check([(a, b, None) for a, b, _ in cases], beside=True)
        self.check([("#/status", "#/settings/notes", "tab"), ("#/settings/listening", "#/status", "tab")])

    def test_beside_its_list_only_the_note_fades(self):
        cases = [("#/files/a", "#/view/a%2Fn.md", "note"), ("#/view/a%2Fn.md", "#/files/a", "note"),
                 ("#/view/a%2Fn.md", "#/view/a%2Fm.md", "note")]
        self.check([*cases, ("#/files/a", "#/files/a%2Fb", "in cols"), ("#/files/a%2Fb", "#/files/a", "out cols"),
                    ("#/view/a%2Fn.md", "#/files/", "note")], beside=True, cols=True)
        self.check([*cases, ("#/files/a", "#/files/a%2Fb", "in"), ("#/view/a%2Fn.md", "#/files/", "note")], beside=True)


@unittest.skipUnless(NODE, "node is not installed")
class Running(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = node(RUN)

    def test_it_draws_within_a_transition_and_leaves_no_names_behind(self):
        self.assertEqual(self.out["runs"], [1, "move move-in move-cols", 1])
        self.assertEqual(self.out["cleaned"], [])

    def test_one_that_does_not_end_is_ended(self):
        self.assertEqual(self.out["limit"], [1000, 1])
        self.assertTrue(self.out["limitOff"])

    def test_when_nothing_moves_the_page_is_still_drawn(self):
        self.assertEqual([self.out[k] for k in ("none", "hidden", "healing", "resized")], [0, 0, 0, 0])
        self.assertEqual(self.out["noSupport"], [0, 0])
        self.assertEqual((self.out["after"], self.out["all"]), (1, 6))

    def test_a_new_size_a_repair_and_a_touch_end_it(self):
        self.assertEqual(self.out["ended"], 3)

    def test_no_second_animation_after_the_browsers_own(self):
        self.assertEqual(self.out["shown"], {
            "swipe": [True, False], "back": [False, False], "link": [False, False],
            "silentStep": [True, False], "silentLink": [False, False], "mouse": [False, False]})


if __name__ == "__main__":
    unittest.main()
