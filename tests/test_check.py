"""Parakeet's second opinion on each phrase (voice_agent/check.py, voice/parakeet.py): the agreement with Canary-Qwen,
the word diff, the check's storage, and that sending a phrase doesn't wait for it. Parakeet is a fake here: nothing is
loaded. Run with `make test`.
"""
import os
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from voice_agent import check, transcripts  # noqa: E402
from voice_agent.voice.parakeet import Checker  # noqa: E402
from test_wake_window import Speech, hear, make_vi  # noqa: E402


class FakeParakeet:
    """A model that answers with a fixed text, after the gate opens (if there is one)."""
    model_name = "fake-parakeet"

    def __init__(self, text, gate=None):
        self.text, self.gate, self.calls = text, gate, []

    def transcribe(self, clip):
        self.calls.append(len(clip))
        if self.gate is not None:
            self.gate.wait(5)
        return {"text": self.text, "mean_confidence": 0.9, "min_confidence": 0.4, "ms": 7.0}


class Agreement(unittest.TestCase):
    def test_the_same_words_agree_whatever_the_case_and_punctuation(self):
        self.assertEqual(check.agreement("Hello, world.", "hello world"), 1.0)

    def test_one_wrong_word_in_four_is_three_quarters(self):
        self.assertAlmostEqual(check.agreement("turn on the lights", "turn on the light"), 0.75)

    def test_nothing_in_common_is_zero_and_silence_against_words_is_zero(self):
        self.assertEqual(check.agreement("a b c d", "w x y z"), 0.0)
        self.assertEqual(check.agreement("thanks for watching", ""), 0.0)

    def test_two_silences_agree(self):
        self.assertEqual(check.agreement("", ""), 1.0)

    def test_more_words_than_the_reference_clamps_at_zero(self):
        self.assertEqual(check.agreement("one", "one two three four five"), 0.0)

    def test_wer_counts_insertions_deletions_and_substitutions(self):
        self.assertEqual(check.wer(["a", "b", "c"], ["a", "c"]), 1 / 3)  # deletion
        self.assertEqual(check.wer(["a", "b"], ["a", "x", "b"]), 1 / 2)  # insertion
        self.assertEqual(check.wer(["a", "b"], ["a", "x"]), 1 / 2)  # substitution

    def test_the_normalised_words_are_lowercase_without_punctuation(self):
        self.assertEqual(check.normalise("Don't stop, Mr. Smith!"), ["don't", "stop", "mr", "smith"])


class Diff(unittest.TestCase):
    def test_words_not_shared_are_marked_on_each_side(self):
        d = check.diff("turn on the lights now", "turn on the light now")
        self.assertEqual(d["canary"], [["turn", True], ["on", True], ["the", True], ["lights", False], ["now", True]])
        self.assertEqual(d["parakeet"], [["turn", True], ["on", True], ["the", True], ["light", False], ["now", True]])

    def test_case_and_punctuation_do_not_count_as_a_difference(self):
        d = check.diff("Hello, there.", "hello there")
        self.assertTrue(all(same for _, same in d["canary"] + d["parakeet"]))

    def test_an_empty_side_has_no_words(self):
        d = check.diff("thanks for watching", "")
        self.assertEqual(d["parakeet"], [])
        self.assertEqual([same for _, same in d["canary"]], [False, False, False])


class Summary(unittest.TestCase):
    def test_a_check_says_what_parakeet_heard_and_how_it_agrees(self):
        c = check.summary("the lights", "the lights", 0.93, 0.5, 42.4, "m")
        self.assertEqual(c, {"text": "the lights", "agreement": 1.0, "heard_nothing": False, "mean_confidence": 0.93,
                             "min_confidence": 0.5, "ms": 42, "model": "m"})

    def test_parakeet_hearing_nothing_is_flagged(self):
        c = check.summary("thanks for watching", "", None, None, 5, "m")
        self.assertTrue(c["heard_nothing"])
        self.assertEqual(c["agreement"], 0.0)
        self.assertIsNone(c["mean_confidence"])


class CheckerWorker(unittest.TestCase):
    def test_a_submitted_clip_is_checked_on_its_own_thread(self):
        done = threading.Event()
        got = []
        checker = Checker(lambda: FakeParakeet("the lights"))
        self.assertTrue(checker.submit([0.0] * 10, "the lights", lambda c: (got.append(c), done.set())))
        self.assertTrue(done.wait(5))
        self.assertEqual(got[0]["agreement"], 1.0)
        self.assertEqual(got[0]["model"], "fake-parakeet")

    def test_a_queue_that_is_full_refuses_instead_of_waiting(self):
        gate = threading.Event()
        fake = FakeParakeet("x", gate)
        checker = Checker(lambda: fake, depth=1)
        self.assertTrue(checker.submit([0.0], "x", lambda c: None))
        while not fake.calls:  # the worker has taken the first clip
            pass
        self.assertTrue(checker.submit([0.0], "x", lambda c: None))  # waits in the queue
        self.assertFalse(checker.submit([0.0], "x", lambda c: None))  # no room: refused at once
        gate.set()

    def test_a_model_that_fails_reports_an_error_on_the_phrase(self):
        class Broken:
            def transcribe(self, clip):
                raise RuntimeError("out of memory")
        done = threading.Event()
        got = []
        with self.assertLogs("voice_agent.parakeet", "ERROR"):
            Checker(Broken).submit([0.0], "x", lambda c: (got.append(c), done.set()))
            self.assertTrue(done.wait(5))
        self.assertEqual(got, [{"error": "out of memory"}])


class PhraseCheck(unittest.TestCase):
    """A finished phrase is sent at once; its record gets Parakeet's check when Parakeet is done with it."""

    def setUp(self):
        self.kept, self.arrived = [], threading.Event()
        self.vi = make_vi()
        self.vi.keep = lambda e: (self.kept.append(e), self.arrived.set())
        self.vi.permit = lambda action: (True, None)
        self.vi.name = "test"

    def test_sending_does_not_wait_for_parakeet_and_the_check_follows(self):
        gate = threading.Event()
        self.vi.checker = Checker(lambda: FakeParakeet("Computer list the pull requests", gate))
        hear(self.vi, Speech.blocks("Computer list the pull requests") + Speech.silence())
        self.assertEqual(self.vi.target.text, "list the pull requests")  # typed while Parakeet is still on the clip
        self.assertEqual(self.kept, [])
        gate.set()
        self.assertTrue(self.arrived.wait(5))
        self.assertEqual(self.kept[0]["check"]["agreement"], 1.0)
        self.assertEqual(self.kept[0]["outcome"], "dictated")
        self.assertNotIn("clip", self.kept[0])  # the audio is never in the record

    def test_a_phrase_parakeet_heard_nothing_of_is_flagged(self):
        self.vi.checker = Checker(lambda: FakeParakeet(""))
        hear(self.vi, Speech.blocks("Computer list the pull requests") + Speech.silence())
        self.assertTrue(self.arrived.wait(5))
        self.assertTrue(self.kept[0]["check"]["heard_nothing"])

    def test_without_a_checker_the_record_has_no_check(self):
        hear(self.vi, Speech.blocks("Computer list the pull requests") + Speech.silence())
        self.assertEqual(len(self.kept), 1)
        self.assertNotIn("check", self.kept[0])


class StoredCheck(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.now = 40 * 86400 + 5000.0
        self.h = transcripts.History(path=self.dir.name, clock=lambda: self.now)

    def record(self, ts, text, parakeet, outcome="dictated"):
        c = check.summary(text, parakeet, 0.9, 0.4, 10, "m")
        self.h.add("office", "Office", {"ts": self.now + ts, "outcome": outcome, "text": text, "wake": "",
                                        "action": "type", "seconds": 1.0, "reason": "", "prompt": "",
                                        "check": c})

    def test_the_check_round_trips_with_its_word_diff(self):
        self.record(0, "turn on the lights", "turn on the light")
        r = self.h.query()["transcripts"][0]
        self.assertEqual(r["check"]["text"], "turn on the light")
        self.assertAlmostEqual(r["check"]["agreement"], 0.75)
        self.assertEqual(r["check"]["diff"]["canary"][3], ["lights", False])

    def test_a_group_shows_its_worst_agreement_and_how_often_parakeet_heard_nothing(self):
        self.record(0, "turn on the lights", "turn on the lights")  # 1.0
        self.record(3, "thanks for watching", "")  # heard nothing
        self.record(6, "turn on the lights", "turn off the lights")  # 0.75
        g = self.h.query(grouped=True)["transcripts"][0]
        self.assertEqual(len(g["parts"]), 3)
        self.assertAlmostEqual(g["agreement"], 0.0)  # the heard-nothing part is the worst
        self.assertEqual(g["silent"], 1)

    def test_a_skipped_check_has_nothing_to_show(self):
        self.h.add("office", "Office", {"ts": self.now, "outcome": "dictated", "text": "hi", "wake": "",
                                        "action": "type", "seconds": 1.0, "reason": "", "prompt": "",
                                        "check": {"skipped": "busy"}})
        g = self.h.query(grouped=True)["transcripts"][0]
        self.assertIsNone(g["agreement"])
        self.assertEqual(g["silent"], 0)


if __name__ == "__main__":
    unittest.main()
