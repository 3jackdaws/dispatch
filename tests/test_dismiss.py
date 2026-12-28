"""Taking a finished sub-agent or worker off the list on a phone (dispatch/notes_viewer/static/dismiss.js): when a drag is a
swipe, what stays hidden, and that a worker is closed only when its Undo is over. Runs in node (skipped without it).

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
const src = require('fs').readFileSync(process.argv[1], 'utf8')
function page (kept = {}) {
  const timers = new Map(), on = {}; let n = 0
  const el = () => ({ setAttribute () {}, append () {}, remove () {} })
  const document = { hidden: false, createElement: el, body: el(), addEventListener: (k, f) => { on[k] = f } }
  const window = { addEventListener: (k, f) => { on[k] = f } }
  const d = new Function('window', 'document', 'localStorage', 'matchMedia', 'setTimeout', 'clearTimeout', src + ';return window.dismissing')(
    window, document, { getItem: k => kept[k] || null, setItem: (k, v) => { kept[k] = v } }, () => ({ matches: false }),
    f => { timers.set(++n, f); return n }, i => timers.delete(i))
  return { d, kept, document, on, run: () => { const all = [...timers.values()]; timers.clear(); all.forEach(f => f()) } }
}
const swipe = (points, rest = 0) => { const { d } = page(); const t = d.track(100, 100, 300, 0); let at, time = 0
  for (const [x, y, ms] of points) at = t.move(100 + x, 100 + y, time += ms); return { ...at, go: t.end(time + rest) } }
const out = { far: swipe([[-60, 2, 200], [-130, 4, 200]]), short: swipe([[40, 2, 200], [70, 2, 200]]), flick: swipe([[-20, 0, 16], [-70, 0, 16]]),
  rested: swipe([[-20, 0, 16], [-70, 0, 16]], 300), back: swipe([[-130, 0, 100], [-20, 0, 100]]), down: swipe([[4, 40, 50], [200, 60, 50]]), slanted: swipe([[20, 18, 50], [200, 20, 50]]) }
const go = (p, kind, id, send) => p.d.start({ kind, id, title: 'T', verb: 'V', send })
;(async () => {
  let p = page(), sent = []
  const send = l => { sent.push(l); return Promise.resolve() }
  go(p, 'worker', 'w', send)
  out.atOnce = [p.d.hides('worker', { id: 'w' }, false), sent.length]
  p.d.undo(); p.run(); out.undone = [p.d.hides('worker', { id: 'w' }, false), sent.length]
  go(p, 'worker', 'w', send); p.run(); out.later = [p.d.hides('worker', { id: 'w' }, false), sent.length]
  sent = []; p = page(); go(p, 'worker', 'w', send); out.again = p.d.hides('worker', { id: 'w' }, true); p.run(); out.againSent = sent.length
  p = page(); go(p, 'worker', 'w', send); p.document.hidden = true; p.on.visibilitychange(); out.leaving = sent
  p = page(); go(p, 'worker', 'w', () => Promise.reject(new Error('no'))); p.run(); await 0; await 0; await 0; out.refused = p.d.hides('worker', { id: 'w' }, false)
  p = page(); go(p, 'subagent', 's'); p.run(); const q = page(p.kept)
  out.reload = [q.d.hides('subagent', { id: 's' }, false), q.d.hides('subagent', { id: 's' }, true), q.d.hides('subagent', { id: 's' }, false)]
  console.log(JSON.stringify(out))
})()
"""


@unittest.skipUnless(NODE, "node is not installed")
class Dismissing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", SCRIPT, str(STATIC / "dismiss.js")], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def test_a_swipe_goes_far_enough_or_is_a_flick(self):
        self.assertEqual({k: self.out[k]["go"] for k in ("far", "short", "flick", "rested", "back")},
                         {"far": True, "short": False, "flick": True, "rested": False, "back": False})

    def test_scrolling_is_never_a_swipe(self):
        for name in ("down", "slanted"):
            self.assertEqual((self.out[name]["way"], self.out[name]["go"]), ("scroll", False), name)

    def test_a_worker_is_closed_only_when_the_undo_is_over(self):
        self.assertEqual(self.out["atOnce"], [True, 0])
        self.assertEqual(self.out["undone"], [False, 0])
        self.assertEqual(self.out["later"], [True, 1])
        self.assertEqual(self.out["leaving"], [True])  # the page is left: now, or never

    def test_one_that_runs_again_or_is_refused_is_back(self):
        self.assertEqual((self.out["again"], self.out["againSent"]), (False, 0))
        self.assertFalse(self.out["refused"])

    def test_a_hidden_sub_agent_stays_hidden_after_a_reload_until_it_runs_again(self):
        self.assertEqual(self.out["reload"], [True, False, False])

    def test_the_page_has_it_before_app_js(self):
        html = (STATIC / "index.html").read_text()
        self.assertLess(html.index("/static/dismiss.js"), html.index("/static/app.js"))
        self.assertIn("'/static/dismiss.js'", (STATIC / "sw.js").read_text())
