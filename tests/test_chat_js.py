"""The HUD's state (dispatch/static/chat.js hudUpdate, hudThinking, hudLinger; following the session the Agent page
follows), the time order of schedule cards among messages (merge), and what a worker's and a sub-agent's cards say and
which of them the HUD shows (workerFacts, subagentFacts, hudEntries), run in node. Skipped when node isn't installed.
Nothing is drawn. The Agent page's own view is the notes viewer's (static/agent.js, test_agent_js.py).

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
console.log(JSON.stringify({ out, merged: merged.map(x => x.card ? 'card:' + x.card.event : x.text), facts, entries,
  reports, drawn }))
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
    """Workers and sub-agents as the HUD draws them (the same script)."""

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

    def test_only_a_worker_that_is_no_longer_working_takes_the_x(self):
        f = self.got["facts"]
        self.assertEqual({k: f[k]["dismissable"] for k in f}, {
            "running": False, "starting": False, "done": True, "failed": True, "untitled": False, "idle": True,
            "cancelled": True, "closed": True, "subagent": False})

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


# How the HUD draws its state (hud.js): the well's icon and the status row in each state, the tool calls as steps,
# the earlier exchange above the well, and the voice level
LOOK = r"""
const chat = require(process.argv[1])
const at = Date.parse('2026-12-24T10:00:00Z'), iso = s => new Date(at + s * 1000).toISOString()
let hud = null
for (const ev of [{ event: 'voice', state: 'listening', agent: '~/notes', endpoint: 'ep1' },
  { event: 'transcript', text: 'what', partial: 'time' }]) hud = chat.hudUpdate(hud, ev, null, at)
const counting = chat.hudUpdate(hud, { event: 'auto-submit', in: 2 }, null, at)
const stopped = chat.hudUpdate(counting, { event: 'auto-submit', in: null }, null, at)
const sent = { ...hud, state: 'sent', text: 'what time', partial: '', replies: [], picked: true, busy: true }
const heard = chat.hudUpdate({ ...sent, picked: false }, { event: 'agent-transcript', directory: '/Users/me/notes', busy: true,
  messages: [{ role: 'user', text: 'what time', time: iso(1) },
    { role: 'context', text: 'Dispatch: from Office · heard 4c26f5 · 96% agree', time: iso(1) },
    { role: 'context', text: 'Dispatch: from Kitchen', time: iso(2) }] }, null, at)
const tool = (text, s) => ({ role: 'tool', text, time: iso(s) })
const reply = { role: 'assistant', text: 'Ten.', time: iso(48) }
const card = (event, entry) => ({ event, at: at / 1000 + 300, entry })
const bar = (h, opts = {}) => { const b = chat.hudBar(h, { now: at + 31000, place: 'Office', ...opts }); return [b.icon, b.tone, b.live, b.lead, ...b.parts] }
const steps = xs => chat.hudSteps(xs).map(x => x.fold ? 'fold:' + x.fold.length : x.card ? 'card' : x.role)
console.log(JSON.stringify({
  endpoint: hud.endpoint,
  sendAt: [counting.sendAt - at, stopped.sendAt],
  from: heard.from, replies: heard.replies.length,
  bar: {
    listening: bar(hud), counting: bar(counting), stopped: bar(stopped), nowhere: bar(hud, { place: '' }),
    sending: bar({ ...hud, state: 'sending' }),
    working: bar({ ...sent, replies: [tool('Bash ls', 1)] }),
    heard: bar({ ...heard, replies: [tool('Bash ls', 1)] }),
    done: bar({ ...sent, busy: false, replies: [tool('Bash ls', 1), tool('Read a', 2), reply] }, { workers: 1 }),
    failed: bar({ ...hud, state: 'failed', message: 'no' }),
    notice: bar({ state: 'notice', where: 'Schedule', replies: [], cards: [card('missed', { kind: 'alarm' })] })
  },
  cards: ['rang', 'ran', 'missed', 'refused', 'cancelled', 'set'].map(e => chat.cardTone({ event: e })),
  icons: [{ kind: 'timer' }, { kind: 'alarm' }, { kind: 'action' }, {}].map(entry => chat.cardIcon({ entry })),
  tools: ['Read a', 'Grep x', 'Edit a', 'Bash ls', 'WebSearch q', 'Task go', 'mcp__schedule__timer_set 8m', 'Bash'].map(chat.toolIcon),
  steps: {
    answered: steps([{ role: 'user' }, tool('a', 1), tool('b', 2), tool('c', 3), reply]),
    running: steps([{ role: 'user' }, tool('a', 1), tool('b', 2)]),
    one: steps([tool('a', 1), reply]),
    card: steps([tool('a', 1), tool('b', 2), { card: {} }])
  },
  earlier: chat.hudEarlier([{ role: 'user', text: '[from Office] what **time**' }, tool('Bash ls', 1), reply,
    { role: 'user', text: '[worker w1 "Count" done] 3 (Task: x Full result: y)' }, { role: 'command', text: '/clear' }], 'notes'),
  last: chat.hudEarlier([1, 2, 3, 4, 5, 6].map(n => ({ role: 'user', text: String(n) })), 'notes').map(x => x.text),
  levels: [0, 0.0025, 0.01, 0.0158, 0.158, 1].map(r => Math.round(chat.meterLevel(r) * 100) / 100)
}))
"""


@unittest.skipUnless(NODE, "node isn't installed")
class HudLookTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", LOOK, CHAT], capture_output=True, text=True, check=True).stdout
        cls.got = json.loads(out)

    def test_the_hud_keeps_the_endpoint_and_when_it_sends(self):
        self.assertEqual(self.got["endpoint"], "ep1")
        self.assertEqual(self.got["sendAt"], [2000, None])

    def test_where_the_prompt_came_from_is_its_own_context_line(self):
        # the context right after the HUD's prompt, not a later one; neither is a reply
        self.assertEqual(self.got["from"], {"endpoint": "Office", "agree": 96, "spoken": True})
        self.assertEqual(self.got["replies"], 0)

    def test_the_status_row_in_each_state(self):
        b = self.got["bar"]
        self.assertEqual(b["listening"], ["mic", "", "wave", "Listening", "to notes", "Office mic"])
        self.assertEqual(b["nowhere"], ["mic", "", "wave", "Listening", "to notes"])
        # the countdown at 31 s: long gone, so it says 0
        self.assertEqual(b["counting"], ["mic", "", "", "Sending in 0.0s", "to notes", "keep talking to add more"])
        self.assertEqual(b["stopped"], b["listening"])
        self.assertEqual(b["sending"], ["go", "", "spin", "Sending", "to notes", "Office"])
        self.assertEqual(b["working"], ["go", "", "spin", "notes is working", "Office", "0:31"])
        self.assertEqual(b["heard"], ["go", "", "spin", "notes is working", "Office · 96% agree", "0:31"])
        self.assertEqual(b["done"], ["go", "ok", "ok", "Done", "Office", "2 steps · 1 worker", "48s"])
        self.assertEqual(b["failed"], ["x", "bad", "", "Not sent", "no"])
        self.assertEqual(b["notice"], ["alarm", "bad", "", None])  # no row: its cards say it

    def test_a_cards_icon_and_tone(self):
        self.assertEqual(self.got["cards"], ["ok", "ok", "bad", "bad", "off", ""])
        self.assertEqual(self.got["icons"], ["timer", "alarm", "repeat", "timer"])

    def test_a_tool_calls_icon(self):
        self.assertEqual(self.got["tools"], ["doc", "find", "pen", "term", "globe", "agent", "tool", "term"])

    def test_tool_calls_the_agent_moved_on_from_fold(self):
        s = self.got["steps"]
        self.assertEqual(s["answered"], ["user", "fold:3", "assistant"])
        self.assertEqual(s["running"], ["user", "tool", "tool"])
        self.assertEqual(s["one"], ["tool", "assistant"])
        self.assertEqual(s["card"], ["tool", "tool", "card"])  # a card isn't the agent moving on

    def test_the_earlier_exchange_a_line_each(self):
        self.assertEqual(self.got["earlier"], [{"who": "You", "text": "what time"}, {"who": "notes", "text": "Ten."},
                                               {"who": "worker", "text": "Count done"}])
        self.assertEqual(self.got["last"], ["3", "4", "5", "6"])

    def test_the_voice_level(self):
        self.assertEqual(self.got["levels"], [0, 0, 0.33, 0.44, 1, 1])


if __name__ == "__main__":
    unittest.main()
