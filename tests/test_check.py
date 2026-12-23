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
        self.assertAlmostEqual(check.agreement("turn on the lights", "turn off the lights"), 0.875)  # "on"/"off" half alike

    def test_a_near_miss_costs_less_than_a_whole_word(self):
        self.assertGreater(check.agreement("go to Peacock Lee", "go to Peacock Lane"), 0.8)
        self.assertGreater(check.agreement("list the pull requests", "list the poll request"), 0.85)
        self.assertAlmostEqual(check.agreement("okay", "ok"), 0.9)  # they sound the same: near, not the same word

    def test_nothing_in_common_is_zero_and_silence_against_words_is_zero(self):
        self.assertEqual(check.agreement("a b c d", "w x y z"), 0.0)
        self.assertEqual(check.agreement("thanks for watching", ""), 0.0)

    def test_two_silences_agree(self):
        self.assertEqual(check.agreement("", ""), 1.0)

    def test_it_is_over_the_longer_text(self):
        self.assertAlmostEqual(check.agreement("one", "one two three four five"), 0.2)

    def test_wer_counts_insertions_deletions_and_substitutions(self):
        self.assertEqual(check.wer(["a", "b", "c"], ["a", "c"]), 1 / 3)  # deletion
        self.assertEqual(check.wer(["a", "b"], ["a", "x", "b"]), 1 / 2)  # insertion
        self.assertEqual(check.wer(["a", "b"], ["a", "x"]), 1 / 2)  # substitution

    def test_the_normalised_words_are_lowercase_without_punctuation(self):
        self.assertEqual(check.normalise("Don't stop, Mr. Smith!"), ["don't", "stop", "mr", "smith"])


def statuses(canary, parakeet):
    return [c[3] for c in check.align(canary, parakeet)]


class Align(unittest.TestCase):
    def test_each_column_is_same_near_differ_or_one_models_only(self):
        self.assertEqual(statuses("turn on the lights now", "turn on the light now"),
                         ["same", "same", "same", "near", "same"])
        self.assertEqual(statuses("cat dog", "fish bird"), ["differ", "differ"])
        self.assertEqual(statuses("Transcript", ""), ["canary-only"])
        self.assertEqual(statuses("", "hi there"), ["parakeet-only", "parakeet-only"])

    def test_a_near_miss_column_carries_its_similarity_and_the_other_word(self):
        col = check.align("turn on the lights", "turn on the light")[3]
        self.assertEqual(col[:2], ("lights", "light"))
        self.assertAlmostEqual(col[2], 1 - 1 / 6, places=3)  # one letter of six
        self.assertEqual(col[3], "near")

    def test_the_words_are_kept_as_written_and_the_comparison_is_on_the_normalised_form(self):
        cols = check.align("Hello, World.", "hello world")
        self.assertEqual([(c[0], c[1], c[3]) for c in cols], [("Hello,", "hello", "same"), ("World.", "world", "same")])

    def test_a_word_of_only_punctuation_is_not_a_column(self):
        self.assertEqual(statuses("hi — there", "hi there"), ["same", "same"])
        self.assertEqual(check.agreement("...", ""), 1.0)

    def test_the_score_is_the_alignments_own_sum_over_its_columns(self):
        for a, b in [("turn on the lights", "turn off the lights"), ("go to Peacock Lee", "go to Peacock Lane"),
                     ("list the pull requests", "list the poll request"), ("one", "one two three four five"),
                     ("Thank you", "We're starting to.")]:
            cols = check.align(a, b)
            self.assertAlmostEqual(check.agreement(a, b), sum(c[2] for c in cols) / len(cols))

    def test_a_homophone_is_near_not_the_same_word(self):
        self.assertEqual(statuses("there", "their"), ["near"])
        self.assertAlmostEqual(check.agreement("there", "their"), check.HOMOPHONE_MAX)


class RealExamples(unittest.TestCase):
    """Pairs of Canary and Parakeet texts from the transcript history (and the ones the calibration was done on)."""

    def test_a_phrase_and_a_different_one_agree_nothing(self):
        self.assertEqual(check.agreement("Thank you", "We're starting to."), 0.0)
        self.assertEqual(statuses("Thank you", "We're starting to."), ["parakeet-only", "differ", "differ"])

    def test_the_same_phrase_agrees_whatever_the_punctuation(self):
        self.assertEqual(check.agreement("What are you talking about", "What are you talking about"), 1.0)
        self.assertEqual(check.agreement("What are you talking about?", "what are you talking about"), 1.0)

    def test_a_name_one_letter_out_is_near(self):
        self.assertEqual(statuses("Peacock Lee", "Peacock Lane"), ["same", "near"])
        self.assertAlmostEqual(check.agreement("Peacock Lee", "Peacock Lane"), 0.75)

    def test_a_short_word_is_credited_by_spelling_not_by_a_one_consonant_sound_key(self):
        # "see" and "some" share the sound key "s" (one consonant, not compared); spelling alone gives half
        self.assertEqual(statuses("see both", "some dog"), ["near", "differ"])
        self.assertAlmostEqual(check.agreement("see both", "some dog"), 0.25)

    def test_plurals_and_near_homophones_are_near(self):
        self.assertEqual(statuses("pull requests", "poll request"), ["near", "near"])
        self.assertAlmostEqual(check.agreement("pull requests", "poll request"), 0.8875, places=3)

    def test_okay_and_ok_are_near(self):
        self.assertEqual(statuses("okay", "ok"), ["near"])

    def test_noise_against_nothing_is_a_miss_and_nothing_against_nothing_agrees(self):
        self.assertEqual(check.agreement("Transcript", ""), 0.0)
        self.assertEqual(check.agreement("", ""), 1.0)


class Sentences(unittest.TestCase):
    def test_canaries_punctuation_splits_the_sentences(self):
        s = check.sentences("Thank you. What are you talking about?", "Thank you, what are you talking about")
        self.assertEqual([(x["canary"], x["parakeet"], x["agreement"]) for x in s],
                         [("Thank you.", "Thank you,", 1.0), ("What are you talking about?", "what are you talking about", 1.0)])
        self.assertEqual([(x["from"], x["to"]) for x in s], [(0, 2), (2, 7)])

    def test_with_no_punctuation_in_canary_the_parakeet_punctuation_splits(self):
        s = check.sentences("Testing testing one two three", "Testing, testing, one, two, three. ABC.")
        self.assertEqual([x["canary"] for x in s], ["Testing testing one two three", ""])
        self.assertEqual(s[1]["parakeet"], "ABC.")
        self.assertEqual(s[1]["agreement"], 0.0)  # a sentence only Parakeet wrote

    def test_canaries_punctuation_wins_over_parakeets(self):
        s = check.sentences("Yes it is. Thanks", "yes it is thanks.")
        self.assertEqual(len(s), 2)

    def test_a_text_with_no_sentence_end_is_one_sentence(self):
        s = check.sentences("Thank you", "We're starting to.")
        self.assertEqual(len(s), 1)
        self.assertEqual(s[0]["parakeet"], "We're starting to.")

    def test_the_sentences_cover_every_column_once(self):
        a, b = "one two. three four five", "one too three four five six."
        s = check.sentences(a, b)
        self.assertEqual(s[0]["from"], 0)
        self.assertEqual(s[-1]["to"], len(check.align(a, b)))
        self.assertEqual(sum(x["to"] - x["from"] for x in s), len(check.align(a, b)))

    def test_no_words_no_sentences(self):
        self.assertEqual(check.sentences("", ""), [])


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

    def test_the_check_round_trips_with_its_alignment_and_sentences(self):
        self.record(0, "turn on the lights", "turn on the light")
        r = self.h.query()["transcripts"][0]
        self.assertEqual(r["check"]["text"], "turn on the light")
        self.assertAlmostEqual(r["check"]["agreement"], round(check.agreement("turn on the lights", "turn on the light"), 3))
        self.assertEqual(r["check"]["alignment"][3][3], "near")
        self.assertEqual(len(r["check"]["sentences"]), 1)

    def test_a_group_is_scored_over_its_whole_text_and_counts_its_weak_parts(self):
        self.record(0, "Thank you", "We're starting to.")  # nothing alike on its own
        self.record(3, "What are you talking about", "What are you talking about?")
        g = self.h.query(grouped=True)["transcripts"][0]
        self.assertEqual(len(g["parts"]), 2)
        self.assertAlmostEqual(g["agreement"], round(check.agreement("Thank you What are you talking about",
                                                                     "We're starting to. What are you talking about?"), 3))
        self.assertGreater(g["agreement"], 0.5)  # not 0, as the worst part alone would make it
        self.assertEqual((g["weak"], g["silent"]), (1, 0))

    def test_a_group_counts_the_parts_parakeet_heard_nothing_in(self):
        self.record(0, "turn on the lights", "turn on the lights")
        self.record(3, "thanks for watching", "")
        g = self.h.query(grouped=True)["transcripts"][0]
        self.assertEqual((g["silent"], g["weak"]), (1, 0))  # heard nothing is counted on its own, not as weak

    def test_a_skipped_check_has_nothing_to_show(self):
        self.h.add("office", "Office", {"ts": self.now, "outcome": "dictated", "text": "hi", "wake": "",
                                        "action": "type", "seconds": 1.0, "reason": "", "prompt": "",
                                        "check": {"skipped": "busy"}})
        g = self.h.query(grouped=True)["transcripts"][0]
        self.assertIsNone(g["agreement"])
        self.assertEqual(g["silent"], 0)


if __name__ == "__main__":
    unittest.main()
