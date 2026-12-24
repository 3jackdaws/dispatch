"""The HUD's state (dispatch/static/chat.js hudUpdate, hudThinking, hudLinger) and the time order of schedule cards
among messages (merge), run in node. Skipped when node isn't installed. Nothing is drawn.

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
console.log(JSON.stringify({ out, merged: merged.map(x => x.card ? 'card:' + x.card.event : x.text) }))
"""

DIR = "/Users/ian/notes"
WAKE = {"channel": "voice", "event": "voice", "state": "listening", "agent": "~/notes"}
SAID = {"channel": "voice", "event": "submitted", "text": "what time is it"}
SENT = {"channel": "voice", "event": "agent", "did": "send"}


def transcript(*messages, busy=None):
    return {"channel": "voice", "event": "agent-transcript", "directory": DIR, "busy": busy,
            "messages": [{"role": r, "text": t, "time": "2026-12-24T10:00:00Z"} for r, t in messages]}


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
        ]
        got = subprocess.run([NODE, "-e", SCRIPT, CHAT, json.dumps(cases)], capture_output=True, text=True, check=True)
        cls.got = json.loads(got.stdout)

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


if __name__ == "__main__":
    unittest.main()
