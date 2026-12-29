"""Dispatch's own voice on a room's microphone (dispatch/echo.py): what the speech engine says it is saying (Spoken, tts.TTS),
the words of a transcript that are its (Match), and what the pipeline does with them: they neither wake it nor go in a
prompt, and somebody talking over them, or answering with the same words, still gets through. Every sentence is made up, and
nothing is loaded: the pipeline is test_wake_window's. Run with `make test`.
"""
import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dispatch import echo, prompt_meta, rules  # noqa: E402
from dispatch.tts import SR, TTS, Job  # noqa: E402
from dispatch.voice.dictation import Commands, Dictation, wake_phrase  # noqa: E402
from test_false_wake import Checker  # noqa: E402
from test_wake_window import Speech, TaggedTarget, hear, make_vi, states  # noqa: E402


def job(began, *sentences, samples=None, rate=100):
    """A job whose sentences last 2 s each, all played unless samples says how much was."""
    out = SimpleNamespace(began=began, rate=rate, sentences=[(s, i * 2 * rate) for i, s in enumerate(sentences)])
    out.samples = 2 * rate * len(sentences) if samples is None else samples
    return out


class WhatWasSaid(unittest.TestCase):
    def test_only_the_sentences_still_heard_since_then(self):
        s = echo.Spoken()
        s.add(job(1000, "one.", "two.", "three."))  # to 1006
        self.assertEqual(s.since(1000), ["one.", "two.", "three."])
        self.assertEqual(s.since(1004.5), ["two.", "three."])  # "two." ended at 1004, and the speaker lags
        self.assertEqual(s.since(1008), [])

    def test_not_what_was_never_played(self):
        s = echo.Spoken()
        s.add(job(1000, "one.", "two.", "three.", samples=250))  # stopped in the second
        self.assertEqual(s.since(1000), ["one.", "two."])
        self.assertEqual(s.since(1004), [])

    def test_the_speech_engine_keeps_it(self):
        tts = TTS(None, mute=True)
        j = Job("First one. Second one.", "bm_george", 1.0, capture=False, output="x")
        tts._synth(lambda text, **kw: [(None, None, np.ones(SR // 20, np.float32))], j,
                   lambda arr: tts.audio_q.put(("audio", j, arr)))
        self.assertEqual(j.sentences, [("First one.", 0), ("Second one.", SR // 20)])
        threading.Thread(target=tts._write_loop, daemon=True).start()
        tts.audio_q.put(("end", j, None))
        self.assertTrue(j.done.wait(5))
        self.assertEqual(tts.spoken.since(time.time() - 1), ["First one.", "Second one."])


class Words(unittest.TestCase):
    def wake(self, text, *spoken):
        m = echo.Match(text, spoken)
        i = m.words.index("computer")
        return m.wake(i, 1)

    def test_a_wake_word_dispatch_said(self):
        said = "The backup is on your other computer, and it finished at noon."
        self.assertEqual(self.wake("backup is on your other computer and", said), "own")
        self.assertEqual(self.wake("The back up as on your other computer an it finished", said), "own")  # misheard
        self.assertEqual(self.wake("words are computer-generated today", "Those words are computer generated today."), "own")

    def test_somebody_elses(self):
        said = "Shall I restart the server now?"
        self.assertEqual(self.wake("computer yes restart the server", said), "")
        self.assertEqual(self.wake("shall I restart the computer stop", said), "")
        # the word was said, but not with these around it
        self.assertEqual(self.wake("computer wake it up", "The computer is asleep. Shall I wake it?"), "")

    def test_the_word_alone_is_not_enough_to_tell(self):
        self.assertEqual(self.wake("computer", "The computer is asleep."), "unsure")

    def test_a_dictated_phrase(self):
        said = "I moved the photos to the new folder and deleted the old one."
        self.assertEqual(echo.Match("moved the photos to a new folder and deleted", [said]).phrase(), "own")
        self.assertEqual(echo.Match("yes moved the photos to the new folder again please", [said]).phrase(), "some")
        self.assertEqual(echo.Match("yes the photos", [said]).phrase(), "")


class Heard(unittest.TestCase):
    def setUp(self):
        self.kept, self.chimes, self.hooks, self.entered = [], [], [], []
        vi = self.vi = make_vi()
        vi.false_wake_rules = True
        vi.keep, vi.chime = self.kept.append, self.chimes.append
        vi.heard_wake = lambda: self.hooks.append(1)
        vi.target = TaggedTarget()
        vi.target.enter = lambda: self.entered.append(vi.target.text)
        vi.dictation = Dictation(vi.target)
        vi.checker = None
        self.saying = []
        vi.spoken = lambda at: self.saying

    def hear(self, text, said=None):
        if said is not None:
            self.saying = [said]
        self.vi.checker = Checker(text)
        hear(self.vi, Speech.blocks(text) + Speech.silence())

    def silent(self):
        self.assertEqual((self.entered, self.vi.target.text, self.vi.listening), ([], "", False))

    def test_its_own_wake_word_does_not_wake_it_and_is_on_record(self):
        self.hear("files are on the other computer and the tablet", "The files are on the other computer and the tablet.")
        self.silent()
        self.assertEqual((self.chimes, self.hooks, states(self.vi)), ([], [], []))  # nothing stopped the reply either
        [r] = self.kept
        self.assertEqual((r["outcome"], r["wake"], r["reason"]), ("rejected", "computer", rules.OWN_VOICE))
        self.assertIn("other computer", r["text"])
        self.assertIn("text", r["check"])  # Parakeet's text too

    def test_without_the_rules_it_woke(self):
        self.vi.false_wake_rules = False
        self.hear("files are on the other computer and the tablet", "The files are on the other computer and the tablet.")
        self.assertTrue(self.vi.listening)

    def test_somebody_talks_over_it(self):
        self.hear("files are on the other computer and Computer stop the music submit",
                  "The files are on the other computer and the tablet.")
        self.assertEqual(prompt_meta.split(self.entered[0])[0], "stop the music")
        self.assertEqual([r["outcome"] for r in self.kept], ["sent"])

    def test_an_answer_with_the_same_words(self):
        self.hear("Computer yes restart the big server submit", "Shall I restart the big server?")
        words, meta = prompt_meta.split(self.entered[0])
        self.assertEqual((words, meta["check"]), ("yes restart the big server", rules.MAYBE_OWN_VOICE))
        self.hear("Computer yes restart it submit", "Shall I restart it?")
        words, meta = prompt_meta.split(self.entered[1][len(self.entered[0]):])
        self.assertNotIn("check", meta)

    def test_the_reply_and_an_answer_in_one_phrase(self):
        self.hear("Shall I restart the big server Computer yes restart it submit", "Shall I restart the big server?")
        words, meta = prompt_meta.split(self.entered[0])
        self.assertEqual((words, meta["check"]), ("yes restart it", "wake word mid-sentence"))

    def test_the_wake_word_alone_over_a_reply_that_has_it_wakes(self):
        self.hear("Computer", "The computer is asleep.")
        self.assertTrue(self.vi.listening)
        self.saying = []
        self.hear("open the garage submit")
        self.assertEqual(prompt_meta.split(self.entered[0])[1]["check"], rules.MAYBE_OWN_VOICE)

    def test_a_partial_that_woke_too_soon_stands_down_in_silence(self):
        said = "It is on every computer and phone here today."
        self.hear("strange noise computer and phone here today", said)
        self.silent()
        self.assertEqual(self.chimes, ["wake"])
        self.assertEqual([r["outcome"] for r in self.kept], ["rejected"])
        self.assertEqual(states(self.vi), ["listening", "idle"])

    def test_a_reply_heard_while_dictating_is_left_out(self):
        self.hear("Computer add milk")
        self.hear("report on the garden shed is finished", "The report on the garden shed is finished.")
        self.hear("and eggs submit", "")
        words, meta = prompt_meta.split(self.entered[0])
        self.assertEqual(words, "add milk and eggs")
        self.assertEqual([r["outcome"] for r in self.kept], ["dictated", "own-voice", "sent"])

    def test_started_by_hand_it_is_left_alone(self):
        self.vi.command({"cmd": "listen"})
        self.hear("report on the garden shed is finished", "The report on the garden shed is finished.")
        self.assertEqual(self.vi.dictation.phrases, ["report on the garden shed is finished"])


if __name__ == "__main__":
    unittest.main()
