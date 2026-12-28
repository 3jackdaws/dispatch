"""The false-wake rules (dispatch/rules.py) as the pipeline applies them (voice/pipeline.py, submit): a prompt whose wake
phrase doesn't start a sentence is sent with a mark, one the two models hardly agree on is dropped without a sound, and
phones, manual starts and unchecked prompts are left alone. The pipeline is test_wake_window's and Parakeet is
test_check's fake; every sentence is made up. Run with `make test`.
"""
import os
import sys
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dispatch import endpoints, prompt_meta, rules  # noqa: E402
from dispatch.config import DEFAULTS  # noqa: E402
from dispatch.service import Service  # noqa: E402
from dispatch.voice import pipeline  # noqa: E402
from dispatch.voice.dictation import AutoSubmit, Commands, Dictation, wake_phrase  # noqa: E402
from test_wake_window import FakeTarget, Speech, TaggedTarget, hear, make_vi, states  # noqa: E402

SPANS = Commands([wake_phrase("Computer"), wake_phrase("hey claude=home")]).wake_spans


def place(*texts):
    return rules.wake_place(texts, SPANS)


class Place(unittest.TestCase):
    def test_at_the_start_of_a_sentence(self):
        for text in ("Computer lights off", "Okay, computer, lights off", "um yeah computer lights off", "Hey Claude, lights off",
                     "That was the kettle. Computer lights off", "Is it on? Okay computer turn it off", "Good! \"Computer, stop"):
            self.assertEqual(place(text), "start", text)

    def test_inside_a_sentence_or_missing(self):
        for text in ("the computer is slow", "I bought a new computer", "Nice. My computer is slow", "it costs 3.5 computer"):
            self.assertEqual(place(text), "mid", text)
        self.assertEqual(place("lights off"), "missing")
        self.assertEqual(place(), "missing")

    def test_either_models_text_will_do(self):
        self.assertEqual(place("the kettle is on computer lights off", "The kettle is on. Computer, lights off."), "start")
        self.assertEqual(place("the kettle is on computer lights off", "the kettle is on, computer lights off"), "mid")


class Verdict(unittest.TestCase):
    def test_the_cutoffs(self):
        self.assertTrue(rules.verdict("start", 0.19)[0])
        self.assertEqual(rules.verdict("start", 0.20), (None, []))
        self.assertIn("no wake word", rules.verdict("missing", 0.69)[0])
        self.assertEqual(rules.verdict("missing", 0.70), (None, ["wake word missing"]))
        self.assertEqual(rules.verdict("mid", 0.30), (None, ["wake word mid-sentence"]))

    def test_without_a_score_nothing_is_dropped(self):
        self.assertEqual(rules.verdict("missing", None), (None, ["wake word missing"]))
        self.assertEqual(rules.verdict("start", None), (None, []))


class Checker:
    """Parakeet, answering at once with the next of its texts (the last one from then on); None: too busy."""

    def __init__(self, *texts):
        self.texts = list(texts)

    def submit(self, clip, text, done):
        said = self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]
        if said is None:
            return False
        done({"text": said})
        return True


class Prompts(unittest.TestCase):
    def setUp(self):
        self.make(TaggedTarget())

    def make(self, target):
        self.kept, self.chimes, self.entered = [], [], []
        vi = self.vi = make_vi()
        vi.false_wake_rules = True
        vi.keep, vi.chime = self.kept.append, self.chimes.append
        vi.target = target
        target.enter = lambda: self.entered.append(target.text)
        vi.dictation = Dictation(target)
        return vi

    def say(self, text, *parakeet):
        """Say one phrase, which the finished text of may end with "submit"."""
        self.vi.checker = Checker(*(parakeet or (text,)))
        hear(self.vi, Speech.blocks(text) + Speech.silence())

    def dropped(self):
        self.assertEqual(self.entered, [])
        self.assertEqual(self.vi.target.text, "")  # what was typed is taken back out
        self.assertEqual(self.chimes, ["wake"])  # and no sound
        self.assertFalse(self.vi.listening)
        self.assertEqual(states(self.vi)[-1], "idle")
        self.assertEqual([e for e in self.vi.events if e["event"] == "submitted"], [])
        self.assertEqual([r for r in self.kept if r["outcome"] == "sent"], [])
        self.assertEqual(self.vi.dictation.phrases, [])
        r = self.kept[-1]
        self.assertEqual(r["outcome"], "rejected")
        self.assertTrue(r["heard"])
        return r

    def test_a_normal_prompt_is_sent_as_ever(self):
        self.say("Computer turn off the lights submit")
        self.assertRegex(self.entered[0], r"^\[from Kitchen\] turn off the lights \[heard [0-9a-f]{6}: 100% agree\]$")
        self.assertEqual(self.chimes, ["wake", "submit"])

    def test_a_wake_phrase_inside_a_sentence_is_sent_with_a_mark(self):
        self.say("my old computer needs a new fan submit")
        words, meta = prompt_meta.split(self.entered[0])
        self.assertEqual((words, meta["agree"], meta["check"]), ("needs a new fan", 100, "wake word mid-sentence"))
        self.assertEqual(self.kept[-1]["heard"], meta["heard"])
        self.assertEqual(self.chimes, ["wake", "submit"])

    def test_hardly_any_agreement_is_dropped_in_silence(self):
        with self.assertLogs("dispatch.pipeline", "INFO") as logs:
            self.say("Computer turn off the lights submit", "mm")
        r = self.dropped()
        self.assertEqual(r["prompt"], "turn off the lights")
        self.assertIn("agree only 0% (under 20%)", r["reason"])
        self.assertEqual(r["check"]["text"], "mm")
        self.assertTrue(any("dropped" in x and "under 20%" in x and r["heard"] in x for x in logs.output))

    def lost_wake(self, parakeet):
        """Woken by a partial, whose finished text has no wake phrase; then a phrase of its own."""
        self.vi.wake(pipeline.HEARD_WAKE, None)
        self.chimes[:] = ["wake"]
        self.say("some birds are singing outside today submit", parakeet)

    def test_a_missing_wake_phrase_with_poor_agreement_is_dropped(self):
        self.lost_wake("some birds were swimming inside")
        self.assertIn("no wake word in the finished text", self.dropped()["reason"])

    def test_a_missing_wake_phrase_with_good_agreement_is_marked(self):
        self.lost_wake("some birds are singing outside today submit")
        self.assertIn("agree, check: wake word missing]", self.entered[0])

    def test_dropped_by_the_auto_submit_too(self):
        self.vi.auto = AutoSubmit("2")
        self.say("Computer turn off the lights", "mm")
        self.vi.last_speech -= 10
        hear(self.vi, Speech.silence(1))
        self.dropped()
        self.say("Computer turn off the lights submit")  # the next one is judged on its own
        self.assertIn("100% agree]", self.entered[0])

    def test_unchecked_is_never_dropped_and_a_mark_has_an_id_to_check(self):
        self.say("Computer turn off the lights submit", None)
        self.assertEqual(self.entered[0], "[from Kitchen] turn off the lights [heard unchecked]")
        self.make(TaggedTarget())
        self.say("my old computer needs a new fan submit", None)
        meta = prompt_meta.split(self.entered[0])[1]
        self.assertEqual((meta["agree"], meta["check"], meta["heard"]), (None, "wake word mid-sentence", self.kept[-1]["heard"]))

    def test_partly_checked_is_not_dropped_for_its_score(self):
        self.say("Computer turn off the", "mm")
        self.say("lights in here submit", None)
        self.assertIn(": 0% agree]", self.entered[0])

    def test_typing_into_an_app_is_taken_back_and_gets_no_mark(self):
        self.make(FakeTarget())
        self.say("Computer some words", "mm")
        self.assertEqual(self.vi.target.text, "some words")
        self.say("submit", "mm")
        self.dropped()
        self.make(FakeTarget())
        self.say("my old computer needs a new fan submit")
        self.assertEqual(self.entered, ["needs a new fan"])

    def test_phones_are_exempt(self):
        self.vi.false_wake_rules = False
        self.say("my old computer needs a new fan submit", "mm")
        self.assertRegex(self.entered[0], r": \d% agree\]$")

    def test_the_dial_and_the_talk_button_are_exempt(self):
        for cmd in ("listen", "press", "hold-down"):
            with self.subTest(cmd):
                self.make(TaggedTarget())
                self.vi.command({"cmd": cmd})
                self.vi.talk.pressed_at = None
                self.vi.hold_active = False
                self.say("some words submit", "mm")
                self.assertRegex(self.entered[0], r": 0% agree\]$")

    def test_sent_with_the_dial_is_meant(self):
        self.say("Computer turn off the lights", "mm")
        self.vi.command({"cmd": "submit"})
        self.assertRegex(self.entered[0], r": 0% agree\]$")

    def test_a_late_check_holds_the_send_no_longer_than_before(self):
        class Slow:
            def submit(self, clip, text, done):
                threading.Timer(0.05, done, [{"text": text}]).start()
                return True
        self.vi.checker = Slow()
        hear(self.vi, Speech.blocks("Computer turn off the lights submit") + Speech.silence())
        self.assertIn("100% agree]", self.entered[0])


class Settings(unittest.TestCase):
    def test_on_for_a_rooms_microphone_and_never_for_a_phone(self):
        svc = Service.__new__(Service)
        voice = dict(DEFAULTS["voice"])
        svc.config = type("C", (), {"get": staticmethod(lambda: {"voice": voice})})
        room = endpoints.new("Office", "Mic", "Speaker", "private", id="office")
        phone = {**room, "id": "phone", "kind": "web", "input": "browser:phone", "output": "browser:phone"}
        self.assertTrue(svc.voice_for(room)["false_wake_rules"])
        self.assertFalse(svc.voice_for(phone)["false_wake_rules"])
        voice["false_wake_rules"] = False
        self.assertFalse(svc.voice_for(room)["false_wake_rules"])


if __name__ == "__main__":
    unittest.main()
