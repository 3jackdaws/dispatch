"""The Haiku check of prompts that look like false wakes (dispatch/judge.py), with a fake claude: which prompts are judged,
that log mode never holds, changes or drops one, what counts as a drop, and that no process outlives its prompt. The
pipeline is test_wake_window's; every sentence is made up. Run with `make test`.
"""
import json
import os
import queue
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dispatch import check, endpoints, heard, judge, quick, transcripts, web  # noqa: E402
from dispatch.config import DEFAULTS  # noqa: E402
from dispatch.service import Service  # noqa: E402
from dispatch.voice import pipeline  # noqa: E402
from dispatch.voice.dictation import Commands, Dictation, wake_phrase  # noqa: E402
from test_false_wake import Checker  # noqa: E402
from test_wake_window import FakeTarget, Speech, TaggedTarget, hear, make_vi  # noqa: E402

SPANS = Commands([wake_phrase("Computer")]).wake_spans
MID = "my old computer needs a new fan"


class FakeClaude:
    """A claude process that answers each question with the next of its replies, after `delay` seconds. A reply of None
    ends it without one."""

    def __init__(self, replies, delay=0.0):
        self.replies, self.delay = list(replies), delay
        self.asked, self.out, self.code = [], queue.Queue(), None
        self.stdin = self
        self.closed = False
        self.gone = threading.Event()

    def write(self, line):
        if self.code is not None:
            raise BrokenPipeError("gone")
        self.asked.append(json.loads(line)["message"]["content"])
        reply = self.replies.pop(0)
        if self.delay:
            threading.Timer(self.delay, self.answer, [reply]).start()
        else:
            self.answer(reply)

    def answer(self, reply):
        if reply is None:
            self.kill()
        else:
            self.out.put(json.dumps({"type": "system"}) + "\n")
            self.out.put(json.dumps({"type": "result", "result": reply, "is_error": reply == "Overloaded"}) + "\n")

    def flush(self):
        pass

    def close(self):
        self.closed = True

    @property
    def stdout(self):
        return iter(self.out.get, "")

    def poll(self):
        return self.code

    def kill(self):
        self.code = -9
        self.out.put("")
        self.gone.set()

    def wait(self, timeout=None):
        return self.code


class Texts(unittest.TestCase):
    def test_the_first_sentence_ends_at_its_mark_or_with_its_phrase(self):
        self.assertEqual(judge.texts("", ["My computer is slow. It needs a fan", "or two"], SPANS),
                         ("My computer is slow.", "My computer is slow. It needs a fan or two"))
        self.assertEqual(judge.texts("", ["My computer is slow", "it needs a fan"], SPANS)[0], "My computer is slow")
        self.assertEqual(judge.texts("", ["My computer", "is", "slow today"], SPANS)[0], "My computer is slow today")

    def test_too_little_said_has_no_first_sentence(self):
        self.assertEqual(judge.texts("", ["My computer."], SPANS), (None, "My computer."))

    def test_the_transcript_that_woke_stands_for_a_lost_wake_phrase(self):
        self.assertEqual(judge.texts("on my computer", ["we will be right back"], SPANS)[1],
                         "on my computer we will be right back")

    def test_only_the_last_words_before_the_wake_phrase_are_kept(self):
        text = " ".join(f"w{i}" for i in range(30)) + " computer lights off now"
        self.assertEqual(judge.texts("", [text], SPANS)[1].split()[0], "w18")


class Command(unittest.TestCase):
    def test_it_has_no_tools_and_reads_no_settings(self):
        argv = judge.command("claude", ["Computer", "hey claude"])
        for flag, value in (("--model", "claude-haiku-5-5"), ("--tools", ""), ("--setting-sources", ""), ("--permission-mode", "dontAsk")):
            self.assertEqual(argv[argv.index(flag) + 1], value)
        for flag in ("--strict-mcp-config", "--no-session-persistence"):
            self.assertIn(flag, argv)
        self.assertNotIn("--mcp-config", argv)
        self.assertIn('A wake word ("Computer", "hey claude") was', argv[-1])


class Prompts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(quick, "QUICK_DIR", folder.name)
        patch.start()
        self.addCleanup(patch.stop)
        self.make("FALSE", "FALSE")

    def make(self, *replies, mode="log", delay=0.0, target=None, popen=None):
        self.claudes, self.kept, self.notes, self.entered, self.chimes = [], [], queue.Queue(), [], []

        def start(argv, **kw):
            self.claudes.append(FakeClaude(replies, delay))
            return self.claudes[-1]
        self.judge = judge.Judge(claude="claude", popen=popen or start)
        vi = self.vi = make_vi()
        vi.false_wake_rules, vi.haiku, vi.haiku_check = True, self.judge, mode
        vi.keep, vi.chime = self.kept.append, self.chimes.append
        vi.note_check = lambda hid, found: self.notes.put((hid, found))
        vi.target = target or TaggedTarget()
        vi.target.enter = lambda: self.entered.append(vi.target.text)
        vi.dictation = Dictation(vi.target)

    def say(self, text, *parakeet):
        self.vi.checker = Checker(*(parakeet or (text,)))
        hear(self.vi, Speech.blocks(text) + Speech.silence())

    def note(self):
        return self.notes.get(timeout=5)

    def none_left(self):
        """Every claude is stopped, every trial is over, and nothing was noted."""
        deadline = time.monotonic() + 5
        while self.judge.live and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(self.judge.live, 0)
        for c in self.claudes:
            self.assertTrue(c.closed and c.gone.is_set())

    def test_a_flagged_prompt_is_sent_as_ever_and_both_verdicts_are_noted(self):
        self.say(MID, MID + " today")
        self.say("submit")
        hid, found = self.note()
        self.assertRegex(self.entered[0], r"^\[from Kitchen\] needs a new fan \[heard [0-9a-f]{6}: \d+% agree, check: wake word mid-sentence\]$")
        self.assertEqual(self.chimes, ["wake", "submit"])
        self.assertEqual((self.kept[-1]["outcome"], self.kept[-1]["heard"]), ("sent", hid))
        self.assertEqual((found["place"], found["sentence"]["verdict"], found["full"]["verdict"], found["would_drop"]),
                         ("mid", "false", "false", True))
        first, whole = self.claudes[0].asked
        self.assertEqual(first, f"State: finished sentence or pause\n<transcript>{MID}</transcript>")
        self.assertIn(f"State: finished\n<transcript>{MID} submit</transcript>", whole)
        self.assertIn(f"A second speech model heard: <transcript>{MID} today", whole)
        self.none_left()

    def test_said_in_one_breath_both_are_asked_at_the_end(self):
        self.say(MID + " submit")
        self.assertTrue(self.note()[1]["would_drop"])
        self.assertEqual(len(self.claudes[0].asked), 2)

    def test_only_two_falses_would_drop(self):
        for replies in (("FALSE", "REAL"), ("REAL", "FALSE"), ("FALSE", "MORE"), ("MORE", "FALSE"), ("FALSE", "Overloaded"),
                        ("FALSE", "I think it is false"), ("FALSE", None), (None, "FALSE")):
            for mode in ("log", "drop"):
                with self.subTest(replies, mode=mode):
                    self.make(*replies, mode=mode)
                    self.say(MID + " submit")
                    self.assertFalse(self.note()[1]["would_drop"])
                    self.assertEqual(len(self.entered), 1)
                    self.none_left()

    def test_a_prompt_that_starts_with_the_wake_phrase_is_never_judged(self):
        for text in ("Computer turn off the lights submit", "okay computer turn off the lights submit"):
            self.make("FALSE", "FALSE", mode="drop")
            self.say(text)
            self.none_left()
            self.assertEqual(self.claudes[0].asked, [])
            self.assertTrue(self.notes.empty())
            self.assertEqual(len(self.entered), 1)

    def test_nothing_starts_for_a_phone_by_hand_or_switched_off(self):
        self.make(mode="off")
        self.say(MID + " submit")
        self.make()
        self.vi.false_wake_rules = False  # as a phone's (service.voice_for)
        self.say(MID + " submit")
        self.assertEqual(self.claudes, [])
        for cmd in ("listen", "press"):
            self.make()
            self.vi.command({"cmd": cmd})
            self.vi.talk.pressed_at = None
            self.say("some words submit")
            self.assertEqual((self.claudes, len(self.entered)), ([], 1))

    def test_sent_with_the_dial_is_not_judged_to_the_end(self):
        self.make("FALSE", "FALSE", mode="drop")
        self.say(MID)
        self.vi.command({"cmd": "submit"})
        self.none_left()
        self.assertTrue(self.notes.empty())
        self.assertEqual(len(self.entered), 1)

    def test_cancelling_stops_it(self):
        self.say(MID)
        self.say("cancel")
        self.none_left()
        self.assertTrue(self.notes.empty())

    def test_log_mode_never_waits(self):
        self.make("FALSE", "FALSE", delay=0.3)
        with mock.patch.object(judge.Trial, "wait", side_effect=AssertionError("waited")):
            self.say(MID + " submit")
        self.assertEqual(len(self.entered), 1)
        self.assertTrue(self.notes.empty())  # sent before the first answer
        self.assertTrue(self.note()[1]["would_drop"])

    def test_a_late_answer_does_not_count(self):
        with mock.patch.object(judge, "LIMIT_SEC", 0.05):
            self.make("FALSE", "FALSE", delay=0.1)
            self.say(MID + " submit")
            found = self.note()[1]
        self.assertFalse(found["would_drop"])
        self.assertTrue(found["sentence"]["late"] and found["full"]["late"])

    def test_one_that_hangs_is_killed(self):
        with mock.patch.object(judge, "ASK_SEC", 0.05):
            self.make("FALSE", "FALSE", delay=0.5)
            self.say(MID + " submit")
            found = self.note()[1]
        self.assertIn("no answer in", found["sentence"]["error"])
        self.assertIsNone(found["full"]["verdict"])
        self.assertFalse(found["would_drop"])
        self.none_left()

    def test_no_claude_is_only_noted(self):
        def broken(*a, **kw):
            raise FileNotFoundError("no claude")
        for mode in ("log", "drop"):
            self.make(mode=mode, popen=broken)
            self.say(MID + " submit")
            found = self.note()[1]
            self.assertIn("no claude", found["sentence"]["error"])
            self.assertFalse(found["would_drop"])
            self.assertEqual(len(self.entered), 1)
            self.none_left()

    def test_an_unexpected_failure_reaches_nobody(self):
        with mock.patch.object(judge, "texts", side_effect=RuntimeError("bug")), self.assertLogs("dispatch.judge", "ERROR"):
            self.say(MID + " submit")
            self.none_left()
        self.assertEqual(len(self.entered), 1)

    def test_drop_mode_drops_without_a_sound_and_notes_why(self):
        self.make("FALSE", "FALSE", mode="drop")
        self.say(MID + " submit")
        hid, found = self.note()
        self.assertEqual((self.entered, self.vi.target.text, self.chimes), ([], "", ["wake"]))
        self.assertFalse(self.vi.listening)
        r = self.kept[-1]
        self.assertEqual((r["outcome"], r["heard"], r["prompt"]), ("rejected", hid, "needs a new fan"))
        self.assertIn("Haiku says twice", r["reason"])
        self.assertTrue(found["would_drop"])

    def test_drop_mode_waits_no_longer_than_its_limit(self):
        with mock.patch.object(judge.Trial.wait, "__defaults__", (0.05,)):
            self.make("FALSE", "FALSE", mode="drop", delay=0.15)
            self.say(MID + " submit")
        self.assertEqual(len(self.entered), 1)
        self.assertFalse(self.note()[1]["would_drop"])  # the prompt was already sent

    def test_one_the_rules_drop_has_its_verdicts_too(self):
        self.say(MID + " submit", "mm")
        self.assertEqual(self.kept[-1]["outcome"], "rejected")
        self.assertEqual(self.note()[0], self.kept[-1]["heard"])

    def test_typing_into_an_app_gets_an_id_on_its_record_only(self):
        self.make("REAL", "REAL", target=FakeTarget())
        self.say(MID + " submit")
        self.assertEqual(self.entered, ["needs a new fan"])
        self.assertEqual(self.note()[0], self.kept[-1]["heard"])

    def test_the_verdict_comes_after_the_record(self):
        order = []

        class Slow:
            def submit(self, clip, text, done):
                threading.Timer(0.1, done, [{"text": text}]).start()
                return True
        self.vi.keep = lambda r: order.append(r["outcome"])
        self.vi.note_check = lambda hid, found: (order.append("haiku"), self.notes.put(1))
        self.vi.checker = Slow()
        with mock.patch.object(pipeline, "CHECK_WAIT_SEC", 0):
            hear(self.vi, Speech.blocks(MID + " submit") + Speech.silence())
        self.note()
        self.assertEqual(order, ["sent", "haiku"])

    def test_only_so_many_at_once(self):
        with mock.patch.object(judge, "MAX_LIVE", 1):
            first = self.judge.start(MID, SPANS)
            self.assertIsNone(self.judge.start(MID, SPANS))
            first.end()
            self.none_left()
            second = self.judge.start(MID, SPANS)
            self.assertIsNotNone(second)
            second.end()
            self.none_left()

    def test_one_that_hears_nothing_more_is_stopped(self):
        with mock.patch.object(judge, "STANDBY_SEC", 0.02):
            self.assertIsNone(self.judge.start(MID, SPANS).wait(5))
            self.none_left()

    def test_place_waits_for_parakeets_text(self):
        pending = check.Pending(MID)
        threading.Timer(0.05, pending.set, [{"text": "Computer needs a new fan"}]).start()
        self.assertEqual(judge.place([(MID, pending)], SPANS, 1.0), "start")
        self.assertEqual(judge.place([(MID, check.Pending(MID))], SPANS), "mid")


class Kept(unittest.TestCase):
    FOUND = {"place": "mid", "sentence": {"verdict": "false", "s": 0.41}, "full": {"verdict": "false", "s": 0.38},
             "after": 0.4, "would_drop": True}

    def test_it_goes_on_the_record_beside_what_the_agent_did(self):
        with tempfile.TemporaryDirectory() as d:
            h = transcripts.History(d)
            h.add("kitchen", "Kitchen", {"ts": time.time(), "outcome": "sent", "text": MID, "prompt": "needs a new fan",
                                         "wake": "computer", "action": "agent:~/notes", "heard": "3fa9c2", "reason": ""})
            self.assertIsNone(h.heard()[0]["haiku"])
            self.assertEqual(h.mark("3fa9c2", "haiku", self.FOUND), "kitchen")
            self.assertIsNone(h.mark("000000", "haiku", self.FOUND))
            h.ignore("3fa9c2", "a video")
            (found,) = h.heard(hid="3fa9c2")
        self.assertEqual((found["haiku"], found["ignored"]["reason"]), (self.FOUND, "a video"))
        self.assertIn("Haiku:    first sentence false (0.41 s), whole prompt false (0.38 s) -> would have dropped it", heard.describe(found))
        self.assertNotIn("would have", heard.describe({**found, "dropped": "Haiku says so"}))

    def test_late_answers_and_errors_in_words(self):
        said = heard.haiku({"sentence": {"verdict": "false", "s": 1.4, "late": True}, "full": {"verdict": None, "s": 5.0, "error": "no answer in 5 s"}})
        self.assertEqual(said, "first sentence false (1.4 s, too late), whole prompt no answer in 5 s (5.0 s)")

    def test_the_service_notes_it_and_the_tab_reloads(self):
        svc, events = Service.__new__(Service), []
        svc.history = mock.Mock(mark=mock.Mock(return_value="kitchen"))
        svc._emit_voice = events.append
        svc.note_check("3fa9c2", self.FOUND)
        svc.history.mark.assert_called_once_with("3fa9c2", "haiku", self.FOUND)
        self.assertEqual([e["event"] for e in events], ["history"])


class Settings(unittest.TestCase):
    def test_log_is_the_default_and_a_phone_has_no_rules_to_flag_one(self):
        self.assertEqual(DEFAULTS["voice"]["haiku_check"], "log")
        svc = Service.__new__(Service)
        svc.config = mock.Mock(get=lambda: {"voice": DEFAULTS["voice"]})
        room = endpoints.new("Office", "Mic", "Speaker", "private", id="office")
        self.assertEqual(svc.voice_for(room)["haiku_check"], "log")
        self.assertFalse(svc.voice_for({**room, "kind": "web", "input": "browser:phone"})["false_wake_rules"])

    def test_the_api_takes_the_three_modes(self):
        for mode in ("off", "log", "drop", "DROP"):
            self.assertEqual(web.check_voice({"haiku_check": mode}), ({"haiku_check": mode.lower()}, []))
        self.assertTrue(web.check_voice({"haiku_check": "maybe"})[1])

    def test_a_mode_it_does_not_know_is_off(self):
        vi = make_vi()
        vi.args = mock.Mock()
        vi.target = mock.Mock()
        vi.sounds, vi.enabled = {}, True
        for given, used in (("drop", "drop"), ("log", "log"), ("yes", "off"), (None, "off")):
            vi.apply({"haiku_check": given})
            self.assertEqual(vi.haiku_check, used)


if __name__ == "__main__":
    unittest.main()
