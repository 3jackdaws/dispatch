"""The Agent view (dispatch/notes_viewer/static/agent.js), run in node: what a worker's and a sub-agent's cards say, how
a worker's transcript groups its tool calls into runs, a worker's report read from a prompt, and the drawn turn of a
conversation with a Bash call that opens to its command and output (on a stand-in document). Skipped when node isn't
installed.

Run with `make test`.
"""
import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "dispatch", "notes_viewer", "static", "agent.js")
NODE = shutil.which("node")

SCRIPT = r"""
const av = require(process.argv[1])
const now = Date.parse('2026-12-24T12:00:00Z')
const worker = { id: 'w1', title: 'Count the errors', label: 'errors', status: 'running', prompt: 'Count the errors.',
  started: now / 1000 - 125, ended: null, doing: 'Bash grep -c ERROR log' }
const facts = {
  running: av.workerFacts(worker, now),
  done: av.workerFacts({ ...worker, status: 'done', ended: now / 1000 - 3600, started: now / 1000 - 3900 }, now),
  failed: av.workerFacts({ ...worker, status: 'failed', ended: now / 1000, error: 'Rate limited' }, now),
  bare: av.workerFacts({ id: '1226-1500-abcd', status: 'idle', started: now / 1000 - 60, ended: now / 1000 }, now),
  subagent: av.subagentFacts({ description: 'Find it', type: 'Explore', status: 'running', doing: 'Read /x',
    started: new Date(now - 30000).toISOString() }, now)
}
const msgs = [{ role: 'user', text: 'go' }, { role: 'tool', text: 'Read a' }, { role: 'tool', text: 'Bash ls', output: 'x' },
  { role: 'assistant', text: 'done' }, { role: 'tool', text: 'Edit b' }]
const grouped = av.grouped(msgs).map(m => m.run ? m.run.map(t => t.text) : m.role)
const report = av.workerReport('[from Office] [worker 1226-1219-7295 "Count" done] There are 3. (Task: x Full result: dispatch work show 1226-1219-7295)')
const running = av.runningCount([{ status: 'running' }, { status: 'completed' }], [{ status: 'running' }, { status: 'idle' }])
// drawn on a stand-in document: the turn's steps (its tool calls), then what it said
global.document = { createElement: tag => ({ tag, kids: [], attrs: {}, listeners: {}, setAttribute (k, v) { this.attrs[k] = v },
  addEventListener (k, f) { this.listeners[k] = f }, append (...k) { this.kids.push(...k) } }),
  createTextNode: t => t }
const shape = e => typeof e === 'string' ? e : { tag: e.tag, class: e.className, open: 'open' in e.attrs, kids: e.kids.map(shape) }
const opened = new Set(['run|t1|Read a'])
const turn = av.turnNode({ role: 'assistant', text: 'Hi', time: 't2', calls: [{ text: 'Read a', time: 't1' },
  { text: 'Bash ls', time: 't1', command: 'ls', output: null, error: false }] },
  { markdown: t => ({ tag: 'md', className: 'md', attrs: {}, kids: [t] }), clock: t => 'at ' + t, opened })
const five = ['Read a', 'Grep b', 'Glob c', 'Read d', 'Edit e'].map(text => ({ text, time: 't0' }))
const long = av.toolRun(five, new Set()), longOpen = av.toolRun(five, new Set(['run|t0|Read a']))
const steps = av.stepLine(five)
console.log(JSON.stringify({ facts, grouped, report, running, turn: shape(turn), long: shape(long), longOpen: shape(longOpen),
  steps: shape(steps) }))
"""


@unittest.skipUnless(NODE, "node is not installed")
class AgentView(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", SCRIPT, AGENT], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def test_a_workers_card(self):
        f = self.out["facts"]
        self.assertEqual((f["running"]["dot"], f["running"]["title"], f["running"]["doing"]),
                         ("warn", "Count the errors", "Bash grep -c ERROR log"))
        self.assertEqual(f["running"]["meta"], "errors · running 2m 5s")
        self.assertEqual(f["done"]["meta"], "errors · done after 5m 0s · started 1h 5m ago")
        self.assertEqual((f["failed"]["dot"], f["failed"]["doing"], f["failed"]["dismissable"]), ("bad", "Rate limited", True))
        self.assertEqual((f["bare"]["title"], f["bare"]["dot"]), ("1226-1500-abcd", "ok"))  # the phone's rows: no prompt

    def test_a_subagents_card(self):
        s = self.out["facts"]["subagent"]
        self.assertEqual((s["kind"], s["dot"], s["title"], s["doing"]), ("subagent", "warn", "Find it", "Read /x"))
        self.assertTrue(s["meta"].startswith("Explore · ") and s["meta"].endswith(" · running 30s"), s["meta"])

    def test_tool_calls_in_a_row_are_one_run(self):
        self.assertEqual(self.out["grouped"], ["user", ["Read a", "Bash ls"], "assistant", ["Edit b"]])
        self.assertEqual(self.out["running"], 2)

    def test_a_workers_report(self):
        r = self.out["report"]
        self.assertEqual((r["id"], r["title"], r["status"], r["from"], r["result"]),
                         ("1226-1219-7295", "Count", "done", "Office", "There are 3."))

    def test_a_turn_is_its_steps_then_what_it_said_and_a_bash_call_opens_to_its_command_and_output(self):
        turn = self.out["turn"]
        self.assertEqual((turn["tag"], turn["class"]), ("div", "turn assistant"))
        steps, answer, stamp = turn["kids"]
        self.assertEqual((steps["tag"], steps["class"]), ("div", "steps tool-run"))
        self.assertEqual(answer["kids"][0]["kids"], ["Hi"])
        read, bash = steps["kids"]
        self.assertEqual(read["class"], "step")  # not a Bash call: its tile, then the tool and what it read
        self.assertEqual([(k["tag"], k["kids"]) for k in read["kids"][1]["kids"]], [("b", ["Read"]), ("span", ["a"])])
        self.assertEqual((bash["tag"], bash["class"], bash["open"]), ("details", "step tool-call on", False))  # no output yet
        box = bash["kids"][1]
        self.assertEqual([k["class"] for k in box["kids"]], ["tool-command", "tool-pending"])
        self.assertEqual(box["kids"][0]["kids"], ["$ ls"])
        self.assertEqual(stamp["kids"], ["at t2 · 2 steps"])

    def test_a_long_run_folds_all_but_its_last_steps_until_opened(self):
        folded, opened = self.out["long"], self.out["longOpen"]
        self.assertEqual([k["class"] for k in folded["kids"]], ["step fold", "step", "step"])
        self.assertEqual(folded["kids"][0]["kids"][1]["kids"][0], "3 more steps")
        self.assertEqual(len(opened["kids"]), 5)

    def test_the_step_line_folds_the_earlier_steps_into_a_count_and_a_short_one_for_a_phone(self):
        line = self.out["steps"]
        self.assertEqual(line["class"], "step-line")
        fold = line["kids"][0]
        self.assertEqual(fold["class"], "fold-mini")
        tiles, long, short = fold["kids"]
        self.assertEqual(len(tiles["kids"]), 3)  # the last three of the four before it
        self.assertEqual((long["class"], long["kids"]), ("long", ["4 earlier"]))
        self.assertEqual((short["class"], short["kids"]), ("short", ["+4"]))
        with open(os.path.join(ROOT, "dispatch", "notes_viewer", "static", "app.css")) as f:
            css = f.read()
        phone = css[css.index("@media (max-width: 599px) {\n  .fold-mini"):]
        self.assertIn(".fold-mini .short { display: inline;", phone)  # shown small on a phone, not hidden

SENT = r"""
const { sentNow, stillWaiting } = require(process.argv[1])
const T = Date.parse('2026-12-27T23:24:00Z'), user = (text, s) => ({ role: 'user', text, time: new Date(T + s * 1000).toISOString() })
const conv = (session, turns, busy = false) => ({ session, turns, busy })
const long = conv('old', Array.from({ length: 40 }, (_, i) => user('question ' + i, i - 900)))
const run = (sent, from, ...then) => { let w = sent.map(t => sentNow(t, from, T)); const used = new Map(); return then.map(([data, s]) => (w = stillWaiting(w, used, data, T + s * 1000)).map(p => p.text)) }
const out = {
  cleared: run(['hi there'], long, [long, 1], [conv('new', [user('hi there', 2)]), 3]),
  normal: run(['hi there'], long, [conv('old', [...long.turns, user('hi  there', 2)]), 3]),
  saidBefore: run(['question 3'], long, [long, 3], [conv('old', [...long.turns, user('question 3', 4)]), 5]),
  busy: run(['later'], long, [{ ...long, busy: true }, 900], [long, 901], [long, 1000], [long, 1022]),
  twice: run(['go', 'go'], long, [conv('new', [user('go', 2)]), 3], [conv('new', [user('go', 2)]), 4], [conv('new', [user('go', 2), user('go', 5)]), 6]),
  together: run(['go', 'go', 'stop'], long, [conv('old', [...long.turns, user('go\n\ngo\n\nstop', 2)]), 3]),
  part: run(['ok'], long, [conv('old', [...long.turns, user('look at it', 2)]), 3]),
  untimed: run(['more'], conv('w', [{ role: 'user', text: 'more' }]), [conv('w', [{ role: 'user', text: 'more' }]), 1], [conv('w', [{ role: 'user', text: 'more' }, { role: 'user', text: 'more' }]), 2]),
  nothingSeen: run(['hi'], null, [conv('new', [user('hi', 1)]), 2])
}
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(NODE, "node is not installed")
class SentMessages(unittest.TestCase):
    """A message sent stays greyed under the conversation until its turn is in the transcript, and no longer."""

    @classmethod
    def setUpClass(cls):
        done = subprocess.run([NODE, "-e", SENT, AGENT], capture_output=True, text=True, timeout=30)
        if done.returncode:
            raise AssertionError(done.stderr)
        cls.out = json.loads(done.stdout)

    def test_the_first_message_after_a_clear_is_found_in_the_new_session(self):
        # its turns are counted from nothing: skipping as many as the old session had left a ghost over the text box
        self.assertEqual(self.out["cleared"], [["hi there"], []])

    def test_a_normal_one_and_the_same_words_said_earlier(self):
        self.assertEqual(self.out["normal"], [[]])
        self.assertEqual(self.out["saidBefore"], [["question 3"], []])
        self.assertEqual(self.out["nothingSeen"], [[]])

    def test_while_the_agent_is_busy_it_waits_as_long_as_it_takes(self):
        self.assertEqual(self.out["busy"], [["later"], ["later"], ["later"], []])  # idle for two minutes and still not there: lost

    def test_the_same_text_twice_is_two_messages(self):
        self.assertEqual(self.out["twice"], [["go"], ["go"], []])
        self.assertEqual(self.out["together"], [[]])  # taken up as one prompt

    def test_a_word_in_another_message_is_not_it(self):
        self.assertEqual(self.out["part"], [["ok"]])

    def test_turns_without_a_time_are_told_apart_by_their_number(self):
        self.assertEqual(self.out["untimed"], [["more"], []])


if __name__ == "__main__":
    unittest.main()
