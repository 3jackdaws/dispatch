"""What the notes site's page keeps in memory (dispatch/notes_viewer/static/memory.js), and what its service worker keeps
(static/sw.js). Both run in node (skipped without it).

Run with `make test`.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"
NODE = shutil.which("node")

MEMORY = r"""
const { create } = require(process.argv[1])
const file = (path, mtime = 1, size = 5) => ({ path, name: path.split('/').pop(), type: 'file', kind: 'markdown', mtime, size })
const list = (path, ...entries) => ({ path, parent: null, entries })
const out = {}
let m = create(), a = m.ask(), b = m.ask()
m.putList('', list('', file('new.md')), b); m.putList('', list('', file('old.md')), a)
out.lateAnswer = m.list('').entries[0].path
const same = m.list(''); m.putList('', list('', file('new.md')), m.ask()); out.unchangedIsTheSameObject = m.list('') === same
m.putList('', list('', file('new.md', 2)), m.ask()); out.changedIsAnother = m.list('') !== same

m = create(); m.putText('d/a.md', 'hello', file('d/a.md', 1), m.ask())
out.fresh = [m.fresh(file('d/a.md', 1)), m.fresh(file('d/a.md', 2)), m.fresh(file('d/a.md', 1, 6)), m.fresh(file('d/b.md'))]
m.putList('d', list('d', file('d/b.md')), m.ask()); out.deletedText = m.text('d/a.md')

m = create(10)
for (const n of ['a', 'b', 'c']) m.putText(n, n.repeat(4), file(n), m.ask())
out.bounded = ['a', 'b', 'c'].map(n => m.text(n))

m = create(); m.putList('gone', list('gone'), m.ask())
const tree = { complete: true, folders: { '': list('', file('a.md', 3)), d: list('d', file('d/x.md')) }, texts: { 'a.md': 'A' } }
a = m.ask(); m.putList('d', list('d', file('d/newer.md')), m.ask()); m.putTree(tree, a, '"t"')
out.tree = [m.text('a.md'), m.fresh(file('a.md', 3)), m.list('gone'), m.list('d').entries[0].path, m.treeTag]
m.putTree({ ...tree, folders: { '': list(''), e: list('e') }, texts: { 'a.md': 'older', 'e/n.md': 'N' } }, m.ask(), '"o"', true)
out.offlineTreeOnlyFillsGaps = [m.text('a.md'), m.list('').entries.length, m.text('e/n.md'), !!m.list('e'), m.treeTag]

m = create(); const c = m.conv('')
m.putConv('', '{"session":"s1"}', '"1"', m.ask()); const first = c.data; a = m.ask()
m.putConv('', '{"session":null}', null, m.ask()); out.newSession = [c.data.session, c.etag]
m.putConv('', '{"session":"s1"}', '"1"', a); out.lateConversation = c.data.session
c.opened.add('k'); m.putConv('', '{"session":"s2"}', '"2"', m.ask()); out.folds = [c.opened.has('k'), c.etag, m.conv('/other').data]

m.putJobs('', [{ id: 'w1' }, { id: 'w2' }], m.ask()); a = m.ask(); m.dropJob('', 'w1')
m.putJobs('', [{ id: 'w1' }, { id: 'w2' }], a); out.dismissed = m.jobs('').map(w => w.id)
m.putJobs('', [{ id: 'w2', status: 'running' }], m.ask()); out.statusShows = m.jobs('')[0].status

m.putList('', list('', file('a.md')), m.ask()); m.putText('a.md', 'A', file('a.md'), m.ask()); m.putAgents([1]); m.clear()
out.cleared = [m.list(''), m.text('a.md'), c.data, c.etag, m.jobs('').length, m.agents, m.treeTag]
console.log(JSON.stringify(out))
"""

WORKER = r"""
const src = require('fs').readFileSync(process.argv[1], 'utf8')
const on = {}, kept = new Map(), whole = 'body'.repeat(9)
let up = true, short = 0, asked = 0, held = []
const cache = { put: async (k, res) => { kept.set(k, res) }, match: async k => kept.get(k)?.clone(), add: async () => {} }
const self = { addEventListener: (k, f) => { on[k] = f }, location: { origin: 'https://n' } }
const fetch = async () => { asked++; if (!up) throw new Error('offline')
  const cut = short-- > 0
  return new Response(cut ? whole.slice(0, 9) : whole, { status: 200, headers: { ETag: '"1"', 'Content-Length': String(whole.length) } }) }
new Function('self', 'caches', 'fetch', src)(self, { open: async () => cache }, fetch)
const ask = async (path, mode = 'cors') => { let got = null; on.fetch({ request: { method: 'GET', url: 'https://n' + path, mode }, respondWith: p => { got = p }, waitUntil: p => held.push(p) }); return got && await got }
const pic = '/api/raw?path=a.png'
;(async () => {
  const out = { live: [] }
  for (const p of ['/api/voice/workers', '/api/voice/status', '/api/desk/status', '/api/desk/events', pic + '&download=1']) out.live.push(await ask(p))
  out.online = (await ask('/api/tree')).headers.get('X-From-Cache'); out.held = held.length; await Promise.all(held)
  asked = 0; short = 1; out.shortOnce = [(await (await ask(pic)).text()).length, asked]; await Promise.all(held)
  const good = kept.get('https://n/api/raw?path=a.png'); out.keptLength = (await good.clone().text()).length
  short = 9; const b = await ask(pic + '&again=1'); out.shortAlways = [(await b.text()).length, b.headers.get('X-From-Cache')] // the whole one from before
  out.shortNew = await ask('/api/raw?path=b.png').then(() => 'answered', () => 'failed'); out.shortKept = kept.has('https://n/api/raw?path=b.png'); short = 0
  up = false
  const old = await ask('/api/tree'); out.offline = [old.headers.get('X-From-Cache'), old.headers.get('ETag'), (await old.text()).length]
  out.offlinePicture = (await (await ask(pic + '&again=2')).text()).length
  kept.set('https://n/api/raw?path=c.png', new Response('bo', { headers: { 'Content-Length': '36' } }))
  out.oldPart = await ask('/api/raw?path=c.png').then(() => 'answered', () => 'failed')
  out.keys = [...kept.keys()].sort()
  console.log(JSON.stringify(out))
})()
"""


def node(script, name):
    out = subprocess.run([NODE, "-e", script, str(STATIC / name)], capture_output=True, text=True, timeout=20)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class Memory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = node(MEMORY, "memory.js")

    def test_a_late_answer_never_replaces_a_newer_one(self):
        self.assertEqual(self.out["lateAnswer"], "new.md")
        self.assertIsNone(self.out["lateConversation"])

    def test_only_a_change_gives_another_object(self):
        self.assertTrue(self.out["unchangedIsTheSameObject"])
        self.assertTrue(self.out["changedIsAnother"])

    def test_a_note_is_fresh_while_its_time_and_size_are_the_listings(self):
        self.assertEqual(self.out["fresh"], [True, False, False, False])

    def test_a_deleted_note_is_forgotten_and_the_texts_are_bounded(self):
        self.assertIsNone(self.out["deletedText"])
        self.assertEqual(self.out["bounded"], [None, "bbbb", "cccc"])

    def test_the_tree_fills_it_drops_deleted_folders_and_leaves_newer_listings(self):
        self.assertEqual(self.out["tree"], ["A", True, None, "d/newer.md", '"t"'])

    def test_the_service_workers_old_tree_only_fills_gaps(self):
        self.assertEqual(self.out["offlineTreeOnlyFillsGaps"], ["A", 1, "N", True, '"t"'])

    def test_a_new_session_without_an_etag_is_asked_for_in_full(self):
        self.assertEqual(self.out["newSession"], [None, None])
        self.assertEqual(self.out["folds"], [True, '"2"', None])

    def test_a_dismissed_worker_stays_gone_and_a_status_shows(self):
        self.assertEqual(self.out["dismissed"], ["w2"])
        self.assertEqual(self.out["statusShows"], "running")

    def test_nothing_stays_when_the_device_is_refused(self):
        self.assertEqual(self.out["cleared"], [None, None, None, None, 0, None, None])


@unittest.skipUnless(NODE, "node is not installed")
class ServiceWorker(unittest.TestCase):
    def test_the_voice_and_desk_answers_are_never_kept_and_an_old_copy_says_so(self):
        out = node(WORKER, "sw.js")
        self.assertEqual(out["live"], [None] * 5)  # left to the browser: not answered from here
        self.assertEqual(out["keys"], [f"https://n/api/{p}" for p in ("raw?path=a.png", "raw?path=c.png", "tree")])
        self.assertIsNone(out["online"])
        self.assertEqual(out["held"], 1)  # the worker stays until the copy is kept
        self.assertEqual(out["offline"], ["1", '"1"', 36])

    def test_a_picture_is_answered_and_kept_whole_or_not_at_all(self):
        out = node(WORKER, "sw.js")
        self.assertEqual(out["shortOnce"], [36, 2])  # asked for again
        self.assertEqual(out["keptLength"], 36)
        self.assertEqual(out["shortAlways"], [36, "1"])
        self.assertEqual((out["shortNew"], out["shortKept"]), ("failed", False))
        self.assertEqual(out["offlinePicture"], 36)
        self.assertEqual(out["oldPart"], "failed")


class Page(unittest.TestCase):
    def test_it_loads_before_the_app_and_is_in_the_shell(self):
        html = (STATIC / "index.html").read_text()
        self.assertLess(html.index("/static/memory.js"), html.index("/static/app.js"))
        self.assertIn("'/static/memory.js'", (STATIC / "sw.js").read_text())


if __name__ == "__main__":
    unittest.main()
