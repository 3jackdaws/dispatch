"""The Send button for what another endpoint hears (static/heard-send.js): one tap ends that endpoint's listening and sends what it
heard, once, as its own prompt. The pipeline (fakes of test_wake_window), the service's route, the companion site's, and the
page's logic in node (skipped without it). No microphone is opened and nothing goes to an agent.

Run with `make test`.
"""
import json
import shutil
import subprocess
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

from dispatch import service
from dispatch.notes_viewer import files, voice_control
from dispatch.voice import pipeline
from dispatch.web import create_app

from test_endpoints import api_service
from test_notes_viewer import _Relay
from test_wake_window import FakeTarget, Speech, hear, make_vi

NODE = shutil.which("node")
STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"


class Agent(FakeTarget):
    def __init__(self, entered):
        super().__init__()
        self.entered = entered

    def agent_dir(self):
        return "/x/notes"

    def prefix(self):
        return "[from Kitchen] "

    def enter(self):
        self.entered.append(self.text)
        self.text = ""

    def command(self, cmd, **how):
        self.entered.append(cmd.kind)


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.vi, self.entered, self.kept, self.outcomes = make_vi(), [], [], []
        self.vi.keep = self.kept.append
        self.vi.target = self.vi.dictation.target = Agent(self.entered)

    def tap(self, listen):
        self.vi.command({"cmd": "send-heard", "listen": listen, "done": self.outcomes.append})

    def later(self):
        """The tail after the tap is over: what the loop does then."""
        if self.vi.sending is not None:
            self.vi.sending["at"] = 0
            self.vi.send_check()

    def sent(self):
        return [r["prompt"] for r in self.kept if r["outcome"] == "sent"]

    def test_it_sends_the_words_still_being_said_once_as_the_endpoints_own(self):
        hear(self.vi, Speech.blocks("Computer turn the heating") + Speech.silence() + Speech.blocks("down a"))
        listen = self.vi.listen
        self.tap(listen)
        self.assertEqual(self.outcomes, [], "the last word is still coming")
        self.vi.send_check()
        self.assertEqual(self.entered, [])
        hear(self.vi, Speech.blocks("bit"))
        self.later()
        self.assertEqual(self.outcomes, ["sent"])
        self.assertEqual(len(self.entered), 1)
        self.assertRegex(self.entered[0], r"^\[from Kitchen\] turn the heating down a bit \[heard [0-9a-f]{6}: unchecked\]$")
        self.assertEqual(self.sent(), ["turn the heating down a bit"])
        self.assertEqual((self.vi.listening, self.vi.listen, self.vi.sending), (False, None, None))
        self.assertEqual([e["listen"] for e in self.vi.events if e["event"] == "submitted"], [listen])
        self.tap(listen)  # again, late
        hear(self.vi, Speech.silence())
        self.assertEqual((self.outcomes, len(self.entered)), (["sent", "over"], 1))

    def test_two_taps_are_one_prompt(self):
        hear(self.vi, Speech.blocks("Computer hello there"))
        self.tap(self.vi.listen)
        self.tap(self.vi.listen)
        self.later()
        self.assertEqual((self.outcomes, len(self.entered)), (["sent", "sent"], 1))

    def test_an_ended_listening_leaves_the_next_one_alone(self):
        hear(self.vi, Speech.blocks("Computer first thing submit") + Speech.silence())
        old = next(e["listen"] for e in self.vi.events if e["event"] == "voice" and e.get("listen"))
        hear(self.vi, Speech.blocks("Computer second thing"))
        for listen in (old, "", None):
            self.tap(listen)
        self.assertEqual(self.outcomes, ["over"] * 3)
        self.assertEqual((self.vi.listening, len(self.entered), self.vi.sending), (True, 1, None))

    def test_one_that_ends_by_itself_in_the_tail_is_not_sent_again(self):
        hear(self.vi, Speech.blocks("Computer first thing submit"))
        self.tap(self.vi.listen)
        hear(self.vi, Speech.silence() + Speech.blocks("Computer second thing"))
        self.later()
        self.assertEqual((self.outcomes, self.sent(), self.vi.listening), (["over"], ["first thing"], True))

    def test_cancelled_in_the_tail_sends_nothing(self):
        hear(self.vi, Speech.blocks("Computer first thing"))
        self.tap(self.vi.listen)
        self.vi.cancel()
        self.later()
        self.assertEqual((self.outcomes, self.entered), (["over"], []))

    def test_it_waits_for_audio_not_read_yet(self):
        hear(self.vi, Speech.blocks("Computer hello"))
        self.tap(self.vi.listen)
        self.vi.sending["at"] = time.monotonic() - 0.01
        self.vi.audio.put(Speech.blocks("there")[0])
        self.vi.send_check()
        self.assertEqual(self.outcomes, [])
        self.vi.audio.get()
        self.vi.send_check()
        self.assertEqual(self.outcomes, ["sent"])

    def test_a_held_key_or_talk_button_let_go_later_sends_nothing_more(self):
        self.vi.muted, self.vi.enabled = False, True
        self.vi.key_down("agent:/x/notes", time.time())
        hear(self.vi, Speech.blocks("hello there"))
        self.tap(self.vi.listen)
        self.later()
        self.vi.command({"cmd": "key-up"})
        self.vi.command({"cmd": "hold-up"})
        self.assertEqual((self.outcomes, self.sent(), self.vi.key), (["sent"], ["hello there"], None))

    def test_sent_by_hand_no_false_wake_rule_drops_it(self):
        self.vi.false_wake_rules = True
        hear(self.vi, Speech.blocks("news weather Computer sports"))
        self.assertTrue(self.vi.by_voice)
        self.tap(self.vi.listen)
        self.later()
        self.assertEqual(self.outcomes, ["sent"])
        self.assertNotIn("check:", self.entered[0])

    def test_a_session_command_nothing_heard_and_a_failure(self):
        hear(self.vi, Speech.blocks("Computer clear context"))
        self.tap(self.vi.listen)
        self.later()
        self.vi.wake("dial")
        self.tap(self.vi.listen)
        self.later()
        hear(self.vi, Speech.blocks("Computer hello"))
        self.vi.target.ready = lambda: False
        self.tap(self.vi.listen)
        self.later()
        self.assertEqual(self.outcomes, ["command", "empty", "dropped"])
        self.assertEqual(self.entered, ["clear"])
        self.vi.submit = mock.Mock(side_effect=RuntimeError("no model"))
        self.tap(self.vi.listen)
        with self.assertRaises(RuntimeError):
            self.later()
        self.assertEqual(self.outcomes[-1], "dropped")

    def test_the_words_say_which_listening_and_agent_they_are_for(self):
        hear(self.vi, Speech.blocks("Computer hello there friend"))
        ev = [e for e in self.vi.events if e["event"] == "transcript"][-1]
        self.assertEqual((ev["listen"], ev["agent"]), (self.vi.listen, "/x/notes"))
        self.assertRegex(ev["listen"], voice_control.LISTEN_ID)


class ServiceSide(unittest.TestCase):
    def setUp(self):
        self.svc = api_service()
        self.client = TestClient(create_app(self.svc))
        self.client.post("/v1/endpoints", json={"name": "Kitchen"})
        self.svc.models = object()
        self.cmds = []
        self.answer = "sent"

        def put(cmd):
            self.cmds.append(cmd)
            if self.answer and cmd["cmd"] == "send-heard":
                threading.Thread(target=cmd["done"], args=(self.answer,)).start()
        self.svc.pipes = {"kitchen": SimpleNamespace(cmds=SimpleNamespace(put=put)), "office": SimpleNamespace(cmds=SimpleNamespace(put=self.fail))}
        self.listening("office", "b" * 12, "/x/other")
        self.listening("kitchen", "a" * 12, "/x/notes")

    def listening(self, eid, listen, agent):
        self.svc._emit_voice({"event": "voice", "state": "listening", "listen": listen, "agent": agent, "endpoint": eid})

    def post(self, **over):
        r = self.client.post("/v1/voice/send-heard", json={"endpoint": "kitchen", "listen": "a" * 12, "expect": "/x/notes", **over})
        return r.status_code, r.json()

    def test_it_goes_to_the_endpoint_named_though_another_listens_too(self):
        self.assertEqual(self.post(), (200, {"outcome": "sent"}))
        self.assertEqual([(c["cmd"], c["listen"]) for c in self.cmds if c["cmd"] == "send-heard"], [("send-heard", "a" * 12)])

    def test_what_has_ended_or_is_another_agents_is_left_alone(self):
        self.assertEqual(self.post(listen="c" * 12), (200, {"outcome": "over"}))
        self.assertEqual(self.post(expect="/x/other")[0], 403)
        self.assertEqual(self.post(endpoint="attic")[0], 404)
        self.assertEqual(self.post(listen="")[0], 400)
        self.svc._emit_voice({"event": "voice", "state": "idle", "endpoint": "kitchen"})
        self.assertEqual(self.post(), (200, {"outcome": "over"}))
        self.assertEqual([c for c in self.cmds if c["cmd"] == "send-heard"], [])

    def test_no_answer_is_an_error(self):
        self.answer = None
        with mock.patch.object(service, "SEND_HEARD_SEC", 0.05):
            self.assertEqual(self.post()[0], 504)

    def test_a_voice_event_has_every_listening_under_way(self):
        ev = [e for e in self.svc.published if e["event"] == "voice"][-1]
        self.assertEqual(set(ev["listens"]), {"a" * 12, "b" * 12})
        self.svc._emit_voice({"event": "voice", "state": "idle", "endpoint": "office"})
        self.assertEqual(self.svc.published[-1]["listens"], ["a" * 12])
        self.svc._emit_voice({"event": "voice", "state": "idle", "endpoint": "kitchen"})
        self.assertNotIn("listens", self.svc.published[-1])


class Site(_Relay):
    BODY = {"endpoint": "kitchen", "listen": "a" * 12}

    def test_the_same_checks_as_the_other_controls_and_no_text_or_agent_from_the_request(self):
        with mock.patch.object(voice_control, "_call", return_value=(200, {"outcome": "sent", "more": 1})) as call:
            self.assertEqual(self.call("/api/voice/send-heard", body=self.BODY)[0], 401)
            self.assertEqual(self.call("/api/voice/send-heard", headers={"Cookie": f"nv_auth={self.token}"}, body=self.BODY)[0], 403)
            for bad in ({}, {"endpoint": "kitchen"}, {**self.BODY, "text": "x"}, {**self.BODY, "listen": "../x"}, {**self.BODY, "endpoint": "../x"}, {**self.BODY, "listen": 3}, [1]):
                self.assertEqual(self.call("/api/voice/send-heard", headers=self.ok_headers(), body=bad)[0], 400, bad)
            call.assert_not_called()
            status, body = self.call("/api/voice/send-heard", headers=self.ok_headers(), body=self.BODY)
            self.assertEqual((status, json.loads(body)), (200, {"outcome": "sent"}))
            self.assertEqual(call.call_args.args, ("POST", "/v1/voice/send-heard", {**self.BODY, "expect": str(files.NOTES_ROOT)}))
            self.assertEqual(self.call("/api/voice/send-heard?dir=/x/other", headers=self.ok_headers(), body=self.BODY)[0], 200)
            self.assertEqual(call.call_args.args[2]["expect"], "/x/other")  # from the Mac itself
            call.reset_mock()
            away = {**self.ok_headers(), "X-Forwarded-For": "192.168.1.9"}
            self.assertEqual(self.call("/api/voice/send-heard?dir=/x/other", headers=away, body=self.BODY)[0], 403)
            call.assert_not_called()

    def test_errors_cross_over(self):
        with mock.patch.object(voice_control, "_call", return_value=(504, {"error": "no answer"})):
            self.assertEqual(voice_control.send_heard(self.BODY), (504, {"error": "no answer"}))
        with mock.patch.object(voice_control, "_call", side_effect=OSError):
            self.assertEqual(voice_control.send_heard(self.BODY)[0], 503)

    def test_the_stream_says_whose_words_they_are(self):
        events = [{"event": "voice", "state": "listening", "endpoint": "kitchen", "agent": "/x", "listen": "a", "listens": ["a", "b"], "reason": "r"},
                  {"event": "transcript", "text": "t", "partial": "", "endpoint": "kitchen", "agent": "/x", "listen": "a"},
                  {"event": "submitted", "text": "t", "endpoint": "kitchen", "listen": "a"}]
        res = mock.MagicMock()
        res.__enter__.return_value = [f"data: {json.dumps(e)}\n".encode() for e in events]
        with mock.patch("urllib.request.urlopen", return_value=res):
            got = list(voice_control.transcripts())
        events[0].pop("reason")
        events[2].pop("endpoint")
        self.assertEqual(got, [*events, {"event": "offline"}])


SCRIPT = r"""
const { tracker, button } = require(process.argv[1])
const tick = (ms = 0) => new Promise(r => setTimeout(r, ms))
const later = [], real = setTimeout
global.setTimeout = (f, ms) => { if (ms < 100) return real(f, ms); later.push({ f, ms }); return later.length }
global.clearTimeout = n => { if (later[n - 1]) later[n - 1].f = () => {} }
const run = ms => later.filter(t => t.ms === ms).forEach(t => { const f = t.f; t.f = () => {}; f() })
let watch
global.MutationObserver = class { constructor (f) { watch = f } observe () {} }
const on = (endpoint, listen, listens, agent = 'notes') => ({ event: 'voice', state: 'listening', endpoint, listen, listens: listens || [listen], agent })
const says = (endpoint, listen, text, partial = '', agent = 'notes') => ({ event: 'transcript', endpoint, listen, agent, text, partial })
const idle = (...listens) => ({ event: 'voice', state: listens.length ? 'listening' : 'idle', listens, listen: listens[0], agent: 'notes' })

function page (own = 'phone') {
  const p = { posts: [], notes: [], submitted: [] }, attrs = {}, hear = {}, classes = new Set()
  const el = { hidden: true, setAttribute: (k, v) => { attrs[k] = v }, addEventListener: (k, f) => { hear[k] = f } }
  const form = { classList: { add: c => classes.add(c), remove: c => classes.delete(c), toggle: (c, on) => on ? classes.add(c) : classes.delete(c) } }
  p.mic = { dataset: { state: 'off' } }
  const live = tracker(d => d === 'notes', own)
  const draw = () => p.b.show(live.shown(), id => { live.drop(id); draw() })
  p.b = button({ el, form, mic: p.mic, own, name: e => ({ kitchen: 'Kitchen', office: 'Office' })[e] || e, note: (t, e) => p.notes.push([t, !!e]),
    send: at => { p.posts.push([at.endpoint, at.listen]); return new Promise((ok, no) => { p.answer = o => ok({ outcome: o }); p.fail = m => no(new Error(m)) }) } })
  p.ev = (...evs) => { for (const e of evs) { const r = live.take(e); if (r && r.submitted) p.submitted.push(r.submitted); if (r) draw() } return p.state() }
  p.state = () => el.hidden ? 'mic' : attrs['aria-label'] + (attrs['aria-busy'] === 'true' ? ' (busy)' : '')
  p.tap = () => { hear.pointerdown(); hear.click(); return p.state() }
  p.hear = hear; p.classes = classes; p.live = live
  return p
}
;(async () => {
  const out = {}
  let p = page()
  out.waiting = p.ev(on('kitchen', 'k1')); out.listening = p.live.endpoint()
  out.words = p.ev(says('kitchen', 'k1', '', 'turn the')); out.guard = p.classes.has('swapping'); run(400); out.unguard = p.classes.has('swapping')
  out.tap = p.tap(); p.tap(); p.hear.click(); out.posts = p.posts
  p.answer('sent'); await tick(); out.answered = p.state()
  out.after = p.ev({ event: 'submitted', text: 'turn the heat up', listen: 'k1' }, idle()); out.submitted = p.submitted; out.notes = p.notes.filter(n => n[0])
  out.stale = p.ev(says('kitchen', 'k1', 'turn the heat up'))

  p = page(); p.ev(on('kitchen', 'k1'), says('kitchen', 'k1', 'hi')); p.tap(); p.answer('sent'); await tick(); run(3000)
  out.quiet = p.state(); out.quietStale = p.ev(on('kitchen', 'k1'), says('kitchen', 'k1', 'hi'))

  p = page(); p.ev(on('kitchen', 'k1'), says('kitchen', 'k1', 'hi')); p.tap(); p.fail('Dispatch is not answering'); await tick()
  out.failed = [p.state(), p.notes.at(-1)]; p.tap(); out.again = p.posts.length
  p.answer('dropped'); await tick(); out.dropped = [p.state(), p.notes.at(-1)]

  p = page(); p.ev(on('kitchen', 'k1'), says('kitchen', 'k1', 'hi')); p.tap(); p.ev(idle(), on('kitchen', 'k2'), says('kitchen', 'k2', 'new one')); out.newer = p.state()
  p.answer('over'); await tick(); out.newerAfter = [p.state(), p.posts, p.notes.at(-1)]

  p = page(); p.ev(on('kitchen', 'k1'), says('kitchen', 'k1', 'hi')); p.hear.pointerdown(); p.ev(idle(), on('kitchen', 'k2'), says('kitchen', 'k2', 'new')); p.hear.click(); out.between = p.posts

  p = page(); out.two = p.ev(on('office', 'o1', ['o1'], 'other'), on('office', 'o1', ['o1', 'k1'], 'other'), says('office', 'o1', 'for another agent', '', 'other'), says('kitchen', 'k1', 'hi'))
  out.steady = [p.ev(on('phone2', 'p1', ['o1', 'k1', 'p1']), says('phone2', 'p1', 'me too')), p.live.shown().text]; p.tap(); out.twoPosts = p.posts; out.next = p.ev(idle('p1'))

  p = page(); out.own = p.ev(on('phone', 'p1'), says('phone', 'p1', 'mine')); out.mac = page('').ev(on('phone', 'p1'), says('phone', 'p1', 'mine'))
  p = page(); p.mic.dataset.state = 'holding'; out.holding = p.ev(on('kitchen', 'k1'), says('kitchen', 'k1', 'hi')); p.mic.dataset.state = 'listening'; watch(); out.letGo = p.state()

  p = page(); p.ev(on('kitchen', 'k1'), says('kitchen', 'k1', 'hi')); p.tap(); out.offline = p.ev({ event: 'offline' }); out.back = p.ev(on('kitchen', 'k1'), says('kitchen', 'k1', 'hi'))
  p.b.reset(); p.fail('late'); await tick(); out.left = p.notes.filter(n => n[0])
  p = page(); out.cancelled = [p.ev(on('kitchen', 'k1'), says('kitchen', 'k1', 'hi')), p.ev(says('kitchen', 'k1', '')), p.ev(idle())]
  p = page(); const old = { event: 'voice', state: 'listening', endpoint: 'kitchen', agent: 'notes' }
  p.ev(old, { event: 'transcript', text: 'hi', partial: '' }); out.old = [p.state(), p.live.shown().text, p.ev({ event: 'error' }), p.live.shown()]
  console.log(JSON.stringify(out)); process.exit(0)
})()
"""


@unittest.skipUnless(NODE, "node is not installed")
class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", SCRIPT, str(STATIC / "heard-send.js")], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def check(self, **want):
        self.assertEqual({k: self.out[k] for k in want}, want)

    def test_the_button_is_there_while_the_words_are_and_sends_once(self):
        self.check(waiting="mic", listening="kitchen", words="Send what Kitchen heard", tap="Sending what Kitchen heard (busy)",
                   posts=[["kitchen", "k1"]], answered="Sending what Kitchen heard (busy)", after="mic", submitted=["turn the heat up"], notes=[], stale="mic")

    def test_a_tap_meant_for_the_button_before_does_nothing(self):
        self.check(guard=True, unguard=False, between=[])

    def test_it_gives_up_waiting_for_a_stream_that_says_nothing(self):
        self.check(quiet="mic", quietStale="mic")

    def test_a_failure_is_said_and_can_be_tried_again(self):
        self.check(failed=["Send what Kitchen heard", ["Couldn't send what Kitchen heard: Dispatch is not answering", True]], again=2,
                   dropped=["Send what Kitchen heard", ["Couldn't send what Kitchen heard", True]])

    def test_a_newer_listening_is_never_the_one_tapped(self):
        self.check(newer="Send what Kitchen heard", newerAfter=["Send what Kitchen heard", [["kitchen", "k1"]], ["Kitchen had already finished listening", False]])

    def test_with_several_listening_it_is_the_one_shown(self):
        self.check(two="Send what Kitchen heard", steady=["Send what Kitchen heard", "hi"], twoPosts=[["kitchen", "k1"]], next="Send what phone2 heard")

    def test_the_phones_own_microphone_keeps_its_button(self):
        self.check(own="mic", mac="Send what phone heard", holding="mic", letGo="Send what Kitchen heard")

    def test_the_microphone_is_back_when_it_ends_or_the_connection_drops(self):
        self.check(offline="mic", back="Send what Kitchen heard", left=[], cancelled=["Send what Kitchen heard", "mic", "mic"])

    def test_a_service_that_gives_no_ids_still_shows_the_words(self):
        self.check(old=["mic", "hi", "mic", None])

    def test_the_page_loads_it_before_the_app(self):
        page = (STATIC / "index.html").read_text()
        self.assertLess(page.index("/static/heard-send.js"), page.index("/static/app.js"))
        self.assertIn("'/static/heard-send.js'", (STATIC / "sw.js").read_text())


del _Relay  # (its own tests, if any, run in test_notes_viewer)

if __name__ == "__main__":
    unittest.main()
