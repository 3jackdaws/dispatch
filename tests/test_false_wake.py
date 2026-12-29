"""The false-wake rule (dispatch/rules.py): a prompt that a wake phrase started on a room's microphone and whose wake phrase
doesn't start a sentence is sent with a mark, by the main model's text alone. Nothing is dropped, and phones and manual starts
are left alone. The pipeline is test_wake_window's. Run with `make test`.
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
from test_wake_window import FakeTarget, Speech, TaggedTarget, hear, make_vi  # noqa: E402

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


class Marks(unittest.TestCase):
    def test_what_the_agent_is_told(self):
        self.assertEqual([rules.marks(p) for p in ("start", "mid", "missing")], [[], ["wake word mid-sentence"], ["wake word missing"]])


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

    def say(self, text):
        """Say one phrase, which the finished text of may end with "submit"."""
        hear(self.vi, Speech.blocks(text) + Speech.silence())

    def test_a_normal_prompt_is_sent_as_ever(self):
        self.say("Computer turn off the lights submit")
        self.assertRegex(self.entered[0], r"^\[from Kitchen\] turn off the lights \[heard [0-9a-f]{6}: unchecked\]$")
        self.assertEqual(self.chimes, ["wake", "submit"])

    def test_a_wake_phrase_inside_a_sentence_is_sent_with_a_mark(self):
        self.say("my old computer needs a new fan submit")
        words, meta = prompt_meta.split(self.entered[0])
        self.assertEqual((words, meta["agree"], meta["check"]), ("needs a new fan", None, "wake word mid-sentence"))
        self.assertEqual(self.kept[-1]["heard"], meta["heard"])
        self.assertEqual(self.chimes, ["wake", "submit"])

    def test_a_missing_wake_phrase_is_marked(self):
        """Woken by a partial, whose finished text has no wake phrase; then a phrase of its own."""
        self.vi.wake(pipeline.HEARD_WAKE, None)
        self.say("some birds are singing outside today submit")
        self.assertIn("unchecked, check: wake word missing]", self.entered[0])
        self.assertEqual(self.kept[-1]["outcome"], "sent")

    def test_by_the_auto_submit_too(self):
        self.vi.auto = AutoSubmit("2")
        self.say("my old computer needs a new fan")
        self.vi.last_speech -= 10
        hear(self.vi, Speech.silence(1))
        self.assertIn("check: wake word mid-sentence]", self.entered[0])
        self.vi.target.text = ""
        self.say("Computer turn off the lights submit")  # the next one is judged on its own
        self.assertNotIn("check:", self.entered[1])

    def test_typing_into_an_app_gets_no_mark(self):
        self.make(FakeTarget())
        self.say("my old computer needs a new fan submit")
        self.assertEqual(self.entered, ["needs a new fan"])

    def test_phones_the_dial_and_the_talk_button_are_exempt(self):
        self.vi.false_wake_rules = False  # as a phone's
        self.say("my old computer needs a new fan submit")
        self.assertNotIn("check:", self.entered[0])
        for cmd in ("listen", "press", "hold-down"):
            with self.subTest(cmd):
                self.make(TaggedTarget())
                self.vi.command({"cmd": cmd})
                self.vi.talk.pressed_at = None
                self.vi.hold_active = False
                self.say("some words submit")
                self.assertNotIn("check:", self.entered[0])

    def test_sent_with_the_dial_is_meant(self):
        self.say("my old computer needs a new fan")
        self.vi.command({"cmd": "submit"})
        self.assertNotIn("check:", self.entered[0])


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
