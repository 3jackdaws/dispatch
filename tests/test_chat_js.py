"""The HUD's state (dispatch/static/chat.js hudUpdate, hudThinking, hudLinger; following the session the Agent tab
follows), the time order of schedule cards among messages (merge), what a worker's and a sub-agent's cards say and
which of them the HUD shows (workerFacts, subagentFacts, hudEntries), which take the dismiss X, and the transcript viewer the Agent tab opens
from them (agentViewer), run in node. Skipped when node isn't installed. Nothing is drawn.

Run with `make test`.
"""
import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHAT = os.path.join(ROOT, "dispatch", "static", "chat.js")
NODE = shutil.which("node")

# Each case: a list of events from no HUD; the script prints {state, thinking, replies, cards, linger} after the last.
SCRIPT = r"""
const chat = require(process.argv[1])
const cases = JSON.parse(process.argv[2])
const out = cases.map(evs => {
  let hud = null
  for (const ev of evs) hud = chat.hudUpdate(hud, ev)
  return hud && { state: hud.state, thinking: chat.hudThinking(hud), replies: hud.replies.map(m => m.text),
    cards: (hud.cards || []).map(c => c.event), where: hud.where, text: hud.text, linger: chat.hudLinger(hud) }
})
const merged = chat.merge(
  [{ role: 'user', text: 'a', time: '2026-12-24T10:00:00Z' }, { role: 'assistant', text: 'b', time: '2026-12-24T10:00:10Z' }],
  [{ event: 'set', at: Date.parse('2026-12-24T10:00:05Z') / 1000 }, { event: 'rang', at: Date.parse('2026-12-24T11:00:00Z') / 1000 }])
const now = Date.parse('2026-12-24T12:00:00Z')
const worker = { id: 'w1', title: 'Count the errors', label: 'errors', status: 'running', prompt: 'Count the errors.',
  started: now / 1000 - 125, ended: null, doing: 'Bash grep -c ERROR log' }
const facts = {
  running: chat.workerFacts(worker, now),
  starting: chat.workerFacts({ ...worker, doing: '' }, now),
  done: chat.workerFacts({ ...worker, status: 'done', ended: now / 1000 - 3600, started: now / 1000 - 3900 }, now),
  failed: chat.workerFacts({ ...worker, status: 'failed', ended: now / 1000, error: 'Rate limited' }, now),
  untitled: chat.workerFacts({ ...worker, title: null, label: null }, now),
  idle: chat.workerFacts({ ...worker, status: 'idle', ended: now / 1000 - 60, started: now / 1000 - 360, tells: 2 }, now),
  cancelled: chat.workerFacts({ ...worker, status: 'cancelled', ended: now / 1000, error: 'cancelled' }, now),
  closed: chat.workerFacts({ ...worker, status: 'closed', ended: now / 1000 }, now),
  subagent: chat.subagentFacts({ description: 'Find it', type: 'Explore', status: 'running', doing: 'Read /x',
    started: new Date(now - 30000).toISOString() }, now)
}
// the HUD's lists: a prompt sent at 10:00 while the agent works
let sent = null
for (const ev of cases[0]) sent = chat.hudUpdate(sent, ev)
sent = { ...sent, at: '2026-12-24T10:00:00Z' }
const runs = [{ id: 's1', status: 'running' }, { id: 's2', status: 'completed' }]
const ws = [{ id: 'run', status: 'running' }, { id: 'new', status: 'done', ended: Date.parse('2026-12-24T10:05:00Z') / 1000 },
  { id: 'old', status: 'done', ended: Date.parse('2026-12-24T09:00:00Z') / 1000 }]
const ids = es => es.map(e => e.kind + ':' + e.entry.id)
const entries = {
  thinking: ids(chat.hudEntries(sent, runs, ws)),
  done: ids(chat.hudEntries({ ...sent, busy: false, picked: true }, runs, ws)),
  listening: ids(chat.hudEntries({ ...sent, state: 'listening' }, runs, ws)),
  panel: ids(chat.agentEntries(runs, ws))
}
// who the text box sends to
const say = {
  agent: chat.sayTarget(null),
  worker: chat.sayTarget(chat.entryView('worker', { ...worker, id: 'w 1', status: 'idle' }, '/Users/me/notes')),
  closed: chat.sayTarget(chat.entryView('worker', { ...worker, status: 'closed' }, '/Users/me/notes')),
  subagent: chat.sayTarget(chat.entryView('subagent', { id: 't1', description: 'Find it' }, '/Users/me/notes'))
}
// worker reports as the supervisor pastes them (work.report_text), and prompts that aren't
const TAIL = ' (Task: Count the errors. Full result: dispatch work show 1226-1219-7295)'
const reports = {
  done: chat.workerReport('[from Office] [worker 1226-1219-7295 "Count the "errors"" done] There are 3.' + TAIL),
  followUp: chat.workerReport('[worker 1226-1219-7295 "Errors" done (follow-up)] Now 4.' + TAIL),
  failed: chat.workerReport('[worker 1226-1219-7295 failed] Claude Code exited before it finished' + TAIL),
  said: chat.workerReport('[from Office] what did the worker say'),
  quoted: chat.workerReport('he wrote [worker 1 "x" done] y')
}
// drawn: a report as its card, any other prompt as a bubble (a stand-in document: no DOM in node)
global.document = { createElement: tag => ({ tag, kids: [], classList: { add () {} }, append (...k) { this.kids.push(...k) } }) }
const shape = e => typeof e === 'string' ? e
  : { tag: e.tag, className: e.className, ...(e.open !== undefined ? { open: e.open } : {}), kids: e.kids.map(shape) }
const opened = []
const card = chat.message({ role: 'user', text: '[worker 1226-1219-7295 "Errors" done] ' + 'There are 3. '.repeat(20) + TAIL },
  { openWorker: r => opened.push(r.id) })
const title = card.kids[0].kids[0].kids[1]
title.onclick({ preventDefault () {}, stopPropagation () {} })
const drawn = {
  card: shape(card), opened,
  hud: shape(chat.message({ role: 'user', text: '[worker 1 "Errors" failed] No.' })).kids[0].kids[0].kids[1].tag,
  bubble: shape(chat.message({ role: 'user', text: 'hello' })),
  reply: chat.message({ role: 'assistant', text: '[worker 1 "x" done] y' }).className,
  // a prompt's caption: from the hook's context after it, or the tags an older prompt was typed with
  captions: chat.conversation([
    { role: 'user', text: 'what time is it' }, { role: 'context', text: 'Dispatch: from Office · heard 4c26f5 · 96% agree' },
    { role: 'assistant', text: 'Ten.' },
    { role: 'user', text: 'and the date' }, { role: 'context', text: 'Dispatch: from Kitchen · unchecked' },
    { role: 'user', text: '[from Office] lights off [heard 3fa9c2: 64% agree]' },
    { role: 'user', text: '[from Phone] typed on the phone' },
    { role: 'user', text: 'typed at the Mac' }, { role: 'context', text: 'some other hook' },
    { role: 'user', text: '[from Office] [worker 1 "x" done] y' }
  ]).map(e => e.className === 'from' ? 'caption: ' + e.kids[0] : e.className === 'user' ? 'user: ' + e.kids[0] : e.className)
}
// tool calls: in the Agent tab (opened given) a run folds into one line, a Bash call opens to its command and output;
// on the HUD (no opened) each is its own line, as before
const toolMsgs = [{ role: 'user', text: 'go', time: 't0' },
  { role: 'tool', text: 'Bash List files', time: 't1', id: 'toolu_1', command: 'ls', output: 'a.txt', error: false },
  { role: 'tool', text: 'Read /x', time: 't2' },
  { role: 'tool', text: 'Bash false', time: 't3', id: 'toolu_2', command: 'false', output: 'Exit 1', error: true },
  { role: 'tool', text: 'Bash sleep 9', time: 't4', id: 'toolu_3', command: 'sleep 9', output: null, error: false },
  { role: 'assistant', text: 'Done.', time: 't5' }]
const openTools = new Set(['toolu_2'])
const tab = chat.conversation(toolMsgs, [], { opened: openTools })
const tabShape = tab.map(shape) // as drawn, before the clicks below
const runDetails = tab[1].kids[0]
runDetails.open = true // clicked open: kept for the next draw
runDetails.ontoggle()
const sleeping = runDetails.kids[1].kids[3].kids[0]
sleeping.open = true
sleeping.ontoggle()
const filled = chat.withOutputs(toolMsgs, [{ id: 'toolu_3', output: 'slept', error: false }])
drawn.tools = {
  tab: tabShape,
  opened: [...openTools].sort(),
  redrawn: shape(chat.conversation(filled, [], { opened: openTools })[1]),
  hud: chat.conversation(toolMsgs).map(e => e.className),
  filled: filled.map(m => m.output),
  same: chat.withOutputs(toolMsgs, undefined) === toolMsgs,
  keys: [chat.drawnKey(toolMsgs), chat.drawnKey(filled)]
}
delete global.document
// the viewer: open, a fetch, close; and one opened then closed before its answer
const views = []
const asked = []
const viewer = chat.agentViewer(async path => { asked.push(path); return { status: 'done', messages: [{ role: 'user', text: 'x' }] } },
  () => views.push(viewer.view && { kind: viewer.view.kind, status: viewer.view.status, loaded: !!viewer.view.data, key: viewer.key() }))
;(async () => {
  await viewer.open(chat.entryView('worker', worker, '/Users/me/notes'))
  viewer.close()
  const p = viewer.open(chat.entryView('subagent', { id: 't 1', description: 'Find it', status: 'running' }, '/Users/me/notes'))
  viewer.close()
  await p
  // a worker dismissed: from this page (dismissed(id)), or elsewhere (its answer says dismissed)
  const gone = []
  let answer = { status: 'idle', messages: [] }
  const shown = chat.agentViewer(async () => answer, () => {})
  await shown.open(chat.entryView('worker', worker, '/Users/me/notes'))
  shown.dismissed('another')
  gone.push(!!shown.view)
  shown.dismissed('w1')
  gone.push(!!shown.view)
  await shown.open(chat.entryView('worker', worker, '/Users/me/notes'))
  answer = { status: 'closed', dismissed: true, messages: [] }
  await shown.refresh()
  gone.push(!!shown.view)
  await shown.open(chat.entryView('worker', worker, '/Users/me/notes')) // already dismissed: opened from its report
  gone.push(!!shown.view)
  console.log(JSON.stringify({ out, merged: merged.map(x => x.card ? 'card:' + x.card.event : x.text), facts, entries,
    views, asked, say, gone, dismissPath: chat.dismissPath('w 1'), reports, drawn }))
})()
"""

DIR = "/Users/ian/notes"
WAKE = {"channel": "voice", "event": "voice", "state": "listening", "agent": "~/notes"}
SAID = {"channel": "voice", "event": "submitted", "text": "what time is it"}
SENT = {"channel": "voice", "event": "agent", "did": "send"}


def transcript(*messages, busy=None, session="s1", reset=False, time="2099-01-01T10:00:00Z"):
    return {"channel": "voice", "event": "agent-transcript", "directory": DIR, "busy": busy, "session": session,
            "reset": reset, "messages": [{"role": r, "text": t, "time": time} for r, t in messages]}


def card(state, **extra):
    return {"channel": "schedule", "event": state, "at": 1798106400,
            "entry": {"id": "abc123", "kind": "timer", "label": "tea", "next_due": 1798107000}, **extra}


@unittest.skipUnless(NODE, "node isn't installed")
class HudStateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cases = [
            # 0: the prompt, then the agent busy with tools and no reply yet: thinking
            [WAKE, SAID, SENT, transcript(("user", "[from Office] what time is it"), ("tool", "Bash ls"), busy=True)],
            # 1: then the turn ends on a tool call: done, not stuck thinking
            [WAKE, SAID, SENT, transcript(("user", "[from Office] what time is it"), ("tool", "Bash ls"), busy=True),
             transcript(busy=False)],
            # 2: the prompt as a queued one, with its reply: done, the prompt left out (the HUD shows it already)
            [WAKE, SAID, SENT, transcript(("user", "[from Office] what time is it"), ("assistant", "Ten."), busy=False)],
            # 3: a busy false from the turn before the prompt was taken up doesn't end it
            [WAKE, SAID, SENT, transcript(busy=False)],
            # 4: a timer rang with no HUD up: a HUD of its own, gone after the card's linger
            [card("rang")],
            # 5: a timer set while the HUD is up for an agent: a card on it
            [WAKE, SAID, SENT, card("set")],
            # 6: a scheduled request ran for an agent: that agent's conversation, waiting for the reply
            [card("ran", directory=DIR, entry={"id": "b", "kind": "action", "prompt": "summarise", "next_due": 0})],
            # 7: the agent's session changes (reset, from its start): what came from the old one goes, and of the new
            # one only what came since the prompt shows
            [WAKE, SAID, SENT, transcript(("assistant", "Old session reply"), busy=True),
             transcript(("user", "long ago"), ("assistant", "before the prompt"), session="s2", reset=True,
                        time="2000-01-01T00:00:00Z"),
             transcript(("user", "[from Office] what time is it"), ("assistant", "Noon."), session="s2", busy=False)],
            # 8: a reset of the same session keeps what the HUD had and takes only the messages since the prompt
            [WAKE, SAID, SENT, transcript(("assistant", "One."), busy=True),
             transcript(("assistant", "ancient"), reset=True, time="2000-01-01T00:00:00Z"),
             transcript(("assistant", "Two."), reset=True, busy=False)],
            # 9: the prompt as sent ends with Parakeet's [heard <id>: N% agree]: still the HUD's own, left out
            [WAKE, SAID, SENT, transcript(("user", "[from Office] what time is it [heard 3fa9c2: 64% agree]"),
                                          ("assistant", "Ten."), busy=False)],
            # 10: the prompt as typed now (its words only) and its hook context: the context is no reply
            [WAKE, SAID, SENT, transcript(("user", "what time is it"),
                                          ("context", "Dispatch: from Office · heard 3fa9c2 · 64% agree"),
                                          ("assistant", "Ten."), busy=False)],
            # 11: the context alone, in a later event than its prompt: still thinking
            [WAKE, SAID, SENT, transcript(("user", "what time is it"), busy=True),
             transcript(("context", "Dispatch: from Office · unchecked"), busy=True)],
        ]
        got = subprocess.run([NODE, "-e", SCRIPT, CHAT, json.dumps(cases)], capture_output=True, text=True, check=True)
        cls.got = json.loads(got.stdout)

    def test_the_heard_tail_on_the_prompt_does_not_make_it_a_reply(self):
        self.assertEqual(self.got["out"][9]["replies"], ["Ten."])

    def test_the_hook_context_is_neither_the_prompt_nor_a_reply(self):
        self.assertEqual(self.got["out"][10]["replies"], ["Ten."])
        self.assertFalse(self.got["out"][10]["thinking"])
        self.assertEqual(self.got["out"][11]["replies"], [])
        self.assertTrue(self.got["out"][11]["thinking"])

    def test_thinking_while_the_agent_works_without_a_reply(self):
        h = self.got["out"][0]
        self.assertTrue(h["thinking"])
        self.assertEqual(h["replies"], ["Bash ls"])
        self.assertEqual(h["linger"], 10 * 60 * 1000)  # the safety net, only while thinking

    def test_a_turn_that_ends_on_a_tool_call_is_done(self):
        self.assertFalse(self.got["out"][1]["thinking"])

    def test_the_reply_shows_and_the_prompt_is_not_repeated(self):
        h = self.got["out"][2]
        self.assertFalse(h["thinking"])
        self.assertEqual(h["replies"], ["Ten."])

    def test_not_done_before_the_prompt_is_taken_up(self):
        self.assertTrue(self.got["out"][3]["thinking"])

    def test_a_schedule_card_alone(self):
        h = self.got["out"][4]
        self.assertEqual((h["state"], h["where"], h["cards"]), ("notice", "Schedule", ["rang"]))
        self.assertEqual(h["linger"], 20000)

    def test_a_schedule_card_on_the_conversation_up(self):
        h = self.got["out"][5]
        self.assertEqual((h["state"], h["cards"]), ("sent", ["set"]))

    def test_a_request_that_ran_follows_the_agents_reply(self):
        h = self.got["out"][6]
        self.assertEqual((h["state"], h["where"], h["text"], h["cards"]), ("sent", "notes", "summarise", ["ran"]))
        self.assertTrue(h["thinking"])

    def test_cards_go_among_the_messages_by_time(self):
        self.assertEqual(self.got["merged"], ["a", "card:set", "b", "card:rang"])

    def test_a_new_session_is_followed_as_the_agent_tab_follows_it(self):
        h = self.got["out"][7]
        self.assertEqual(h["replies"], ["Noon."])
        self.assertFalse(h["thinking"])

    def test_a_reset_of_the_same_session_keeps_the_replies(self):
        self.assertEqual(self.got["out"][8]["replies"], ["One.", "Two."])


@unittest.skipUnless(NODE, "node isn't installed")
class AgentListTest(unittest.TestCase):
    """Workers and sub-agents as the Agent tab and the HUD draw them, and the transcript viewer (the same script)."""

    @classmethod
    def setUpClass(cls):
        cases = [[WAKE, SAID, SENT, transcript(("user", "[from Office] what time is it"), busy=True)]]
        got = subprocess.run([NODE, "-e", SCRIPT, CHAT, json.dumps(cases)], capture_output=True, text=True, check=True)
        cls.got = json.loads(got.stdout)

    def test_a_running_workers_card(self):
        f = self.got["facts"]["running"]
        self.assertEqual((f["kind"], f["title"], f["dot"], f["running"]), ("worker", "Count the errors", "warn", True))
        self.assertEqual(f["meta"], "errors · running 2m 5s")
        self.assertEqual(f["doing"], "Bash grep -c ERROR log")
        self.assertEqual(self.got["facts"]["starting"]["doing"], "starting…")

    def test_a_finished_workers_card(self):
        f = self.got["facts"]["done"]
        self.assertEqual((f["dot"], f["running"], f["meta"]), ("ok", False, "errors · done after 5m 0s · started 1h 5m ago"))
        f = self.got["facts"]["failed"]
        self.assertEqual((f["dot"], f["doing"]), ("bad", "Rate limited"))

    def test_an_idle_worker_is_done_and_waits_for_follow_ups(self):
        f = self.got["facts"]["idle"]
        self.assertEqual((f["dot"], f["running"]), ("ok", False))
        self.assertEqual(f["meta"], "errors · idle, done after 5m 0s · started 6m 0s ago · 2 follow-ups")
        self.assertEqual(f["doing"], "Bash grep -c ERROR log")
        self.assertEqual(self.got["facts"]["cancelled"]["dot"], "bad")

    def test_the_text_box_sends_to_the_agent_or_the_open_worker(self):
        say = self.got["say"]
        self.assertEqual(say["agent"]["to"], "agent")
        self.assertEqual((say["worker"]["to"], say["worker"]["path"], say["worker"]["label"]),
                         ("worker", "/v1/workers/w%201/tell", "To the worker:"))
        self.assertIn("Follow-up to worker “Count the errors”", say["worker"]["placeholder"])
        self.assertIsNone(say["closed"]["to"])
        self.assertIn("is closed", say["closed"]["placeholder"])
        self.assertIsNone(say["subagent"]["to"])

    def test_only_a_worker_that_is_no_longer_working_takes_the_x(self):
        f = self.got["facts"]
        self.assertEqual({k: f[k]["dismissable"] for k in f}, {
            "running": False, "starting": False, "done": True, "failed": True, "untitled": False, "idle": True,
            "cancelled": True, "closed": True, "subagent": False})
        self.assertEqual(self.got["dismissPath"], "/v1/workers/w%201/dismiss")

    def test_a_dismissed_workers_transcript_gives_way_to_the_conversation(self):
        # another's: stays; its own: closed; elsewhere: closed; one already dismissed (from its report): stays
        self.assertEqual(self.got["gone"], [True, False, False, True])

    def test_a_worker_report_is_recognised(self):
        r = self.got["reports"]
        self.assertEqual({k: r["done"][k] for k in ("id", "title", "status", "failed", "from", "result")},
                         {"id": "1226-1219-7295", "title": 'Count the "errors"', "status": "done", "failed": False,
                          "from": "Office", "result": "There are 3."})
        self.assertEqual((r["followUp"]["status"], r["followUp"]["result"]), ("follow-up", "Now 4."))
        self.assertEqual((r["failed"]["status"], r["failed"]["failed"], r["failed"]["title"]), ("failed", True, ""))
        self.assertIsNone(r["said"])
        self.assertIsNone(r["quoted"])  # only at the start

    def test_a_worker_report_is_a_collapsed_card(self):
        d = self.got["drawn"]
        card = d["card"]
        self.assertEqual((card["tag"], card["className"]), ("li", "report"))
        details = card["kids"][0]
        self.assertEqual(details["tag"], "details")  # collapsed until clicked
        summary, full = details["kids"]
        self.assertEqual([k["className"] for k in summary["kids"]], ["tag", "title", "status ok", "clip"])
        self.assertEqual(summary["kids"][1]["tag"], "button")  # the title opens the worker
        self.assertEqual(summary["kids"][2]["kids"], ["done"])
        clip = summary["kids"][3]["kids"][0]
        self.assertTrue(clip.startswith("There are 3. There are 3.") and clip.endswith("…") and len(clip) == 160)
        self.assertIn("Full result: dispatch work show", full["kids"][0])  # all of it, expanded
        self.assertEqual(d["opened"], ["1226-1219-7295"])
        self.assertEqual(d["hud"], "span")  # no openWorker (the HUD): the title is only text
        self.assertEqual((d["bubble"]["className"], d["bubble"]["kids"]), ("user", ["hello"]))
        self.assertEqual(d["reply"], "assistant")  # the agent's reply after it stays as it is

    def test_tool_calls_fold_into_a_run_and_a_bash_call_opens_to_its_output(self):
        t = self.got["drawn"]["tools"]
        user, run, reply = t["tab"]
        self.assertEqual((user["className"], run["className"], reply["className"]), ("user", "tool-run", "assistant"))
        details = run["kids"][0]
        self.assertEqual((details["tag"], details["open"]), ("details", False))  # closed until clicked
        summary, calls = details["kids"]
        self.assertEqual(summary["kids"][0], "⚙ 4 tool calls")
        self.assertEqual(summary["kids"][1]["kids"], [" · Bash sleep 9"])
        listed, read, failed, running = calls["kids"]
        self.assertEqual(read["kids"], ["⚙ Read /x"])  # not Bash: a plain line
        call = listed["kids"][0]
        self.assertEqual((call["tag"], call["className"], call["open"]), ("details", "tool-call", False))
        self.assertEqual(call["kids"][0]["kids"], ["⚙ Bash List files"])
        box = call["kids"][1]
        self.assertEqual([(k["className"], k["kids"]) for k in box["kids"]],
                         [("tool-command", ["$ ls"]), ("tool-output", ["a.txt"])])
        self.assertTrue(failed["kids"][0]["open"])  # opened before: still open
        self.assertEqual(failed["kids"][0]["kids"][1]["kids"][1]["className"], "tool-output bad")
        self.assertEqual(running["kids"][0]["kids"][1]["kids"][1]["kids"], ["No output yet."])

    def test_what_is_open_stays_open_and_a_later_output_fills_in(self):
        t = self.got["drawn"]["tools"]
        self.assertEqual(t["opened"], ["run|t1|Bash List files", "toolu_2", "toolu_3"])
        details = t["redrawn"]["kids"][0]
        self.assertTrue(details["open"])
        running = details["kids"][1]["kids"][3]["kids"][0]
        self.assertTrue(running["open"])
        self.assertEqual(running["kids"][1]["kids"][1]["kids"], ["slept"])
        self.assertEqual(t["filled"], [None, "a.txt", None, "Exit 1", "slept", None])
        self.assertTrue(t["same"])
        self.assertEqual(t["keys"], ["6:2", "6:3"])  # the Agent tab draws again when an output comes

    def test_the_hud_keeps_one_line_per_tool_call(self):
        self.assertEqual(self.got["drawn"]["tools"]["hud"], ["user", "tool", "tool", "tool", "tool", "assistant"])

    def test_a_prompt_dispatch_sent_has_a_caption_saying_where_from(self):
        self.assertEqual(self.got["drawn"]["captions"], [
            "user: what time is it", "caption: Office · 96% agree",
            "assistant",
            "user: and the date", "caption: Kitchen · unchecked",
            "user: lights off", "caption: Office · 64% agree",  # an older prompt: its tags off the bubble
            "user: typed on the phone", "caption: Phone",  # typed on an endpoint's page: no agreement
            "user: typed at the Mac",  # typed at the keyboard: no caption
            "report",  # a worker's report is its card, with none
        ])

    def test_a_worker_from_before_titles_shows_its_task(self):
        self.assertEqual(self.got["facts"]["untitled"]["title"], "Count the errors.")

    def test_a_sub_agents_card_is_the_same_shape(self):
        f = self.got["facts"]["subagent"]
        self.assertEqual(sorted(f), sorted(self.got["facts"]["running"]))
        self.assertEqual((f["kind"], f["title"], f["doing"]), ("subagent", "Find it", "Read /x"))

    def test_what_the_hud_shows(self):
        e = self.got["entries"]
        # while the agent works: its running sub-agents; and the workers running or finished since the prompt
        self.assertEqual(e["thinking"], ["subagent:s1", "worker:run", "worker:new"])
        self.assertEqual(e["done"], ["worker:run", "worker:new"])
        self.assertEqual(e["listening"], [])
        self.assertEqual(e["panel"], ["subagent:s1", "subagent:s2", "worker:run", "worker:new", "worker:old"])

    def test_the_viewer_opens_fetches_and_closes(self):
        v = self.got["views"]
        self.assertEqual(v[0], {"kind": "worker", "status": "running", "loaded": False,
                                "key": "view:worker:w1:0:0:running:loading:"})
        self.assertEqual(v[1]["status"], "done")
        self.assertTrue(v[1]["loaded"])
        self.assertIsNone(v[2])  # closed
        self.assertEqual([x and x["kind"] for x in v[3:]], ["subagent", None])  # the late answer draws nothing
        self.assertEqual(self.got["asked"], ["/v1/workers/w1", "/v1/subagents/t%201/messages?directory=%2FUsers%2Fme%2Fnotes"])


if __name__ == "__main__":
    unittest.main()
