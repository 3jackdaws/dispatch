"""Parakeet's second opinion on each phrase (dispatch/check.py, voice/parakeet.py): the agreement with Canary-Qwen,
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

from dispatch import check, transcripts  # noqa: E402
from dispatch.voice import parakeet  # noqa: E402
from dispatch.voice.parakeet import Checker  # noqa: E402
from test_wake_window import Speech, hear, make_vi  # noqa: E402


class FakeParakeet:
    """A model that answers with a fixed text, after the gate opens (if there is one)."""
    model_name = "fake-parakeet"

    def __init__(self, text, gate=None, words=None):
        self.text, self.gate, self.words, self.calls = text, gate, words, []

    def transcribe(self, clip):
        self.calls.append(len(clip))
        if self.gate is not None:
            self.gate.wait(5)
        return {"text": self.text, "mean_confidence": 0.9, "min_confidence": 0.4, "ms": 7.0,
                **({"words": self.words} if self.words is not None else {})}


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
        with self.assertLogs("dispatch.parakeet", "ERROR"):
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


class Token:
    """One of parakeet-mlx's AlignedTokens: its text (a leading space starts a word), times in seconds, confidence."""

    def __init__(self, text, start, duration, confidence=1.0):
        self.text, self.start, self.duration, self.confidence = text, start, duration, confidence
        self.end = start + duration


class WordSignals(unittest.TestCase):
    """Each word's confidence and loudness: Parakeet's words from its tokens (parakeet.words), their levels from the
    clip (parakeet.levels), kept on the check, and laid on the alignment's columns for the page (check.signals)."""

    def test_tokens_become_words_with_their_span_and_the_geometric_mean_of_their_confidences(self):
        ws = parakeet.words([Token(" t", 0.1, 0.1, 0.9), Token("urn", 0.2, 0.2, 0.4), Token(" on", 0.5, 0.2, 1.0),
                             Token(".", 0.7, 0.1, 0.8)])
        self.assertEqual([(w["w"], w["s"], w["e"]) for w in ws], [("turn", 0.1, 0.4), ("on.", 0.5, 0.8)])
        self.assertAlmostEqual(ws[0]["c"], 0.6, places=3)  # sqrt(0.9 * 0.4)
        self.assertAlmostEqual(ws[1]["c"], 0.894, places=3)

    def test_volume_is_against_the_phrase_loudest_word_over_a_fixed_range_in_db(self):
        import numpy as np
        rate = parakeet.SAMPLE_RATE
        tone = np.sin(np.arange(rate // 2) * 2 * np.pi * 220 / rate).astype(np.float32)
        audio = np.concatenate([0.5 * tone, 0.05 * tone, 0.0005 * tone])  # 0, 20 and 60 dB down
        ws = parakeet.levels(audio, [{"w": "a", "s": 0.0, "e": 0.5}, {"w": "b", "s": 0.5, "e": 1.0},
                                     {"w": "c", "s": 1.0, "e": 1.5}])
        self.assertEqual([w["v"] for w in ws], [1.0, round(1 - 20 / parakeet.LEVEL_RANGE_DB, 3), 0.0])
        self.assertAlmostEqual(ws[0]["db"] - ws[1]["db"], 20.0, places=0)

    def test_a_word_is_measured_by_its_loud_part_not_the_pause_after_it(self):
        import numpy as np
        rate = parakeet.SAMPLE_RATE
        tone = 0.5 * np.sin(np.arange(rate // 2) * 2 * np.pi * 220 / rate).astype(np.float32)
        audio = np.concatenate([tone, tone[: rate // 4], np.zeros(rate // 4, np.float32)])
        ws = parakeet.levels(audio, [{"w": "a", "s": 0.0, "e": 0.5}, {"w": "b.", "s": 0.5, "e": 1.0}])
        self.assertEqual(ws[1]["v"], 1.0)

    def test_the_words_are_kept_on_the_check(self):
        words = [{"w": "the", "s": 0.0, "e": 0.2, "c": 0.9, "db": -20.0, "v": 1.0}]
        done, got = threading.Event(), []
        checker = Checker(lambda: FakeParakeet("the", words=words))
        checker.submit([0.0] * 10, "the", lambda c: (got.append(c), done.set()))
        self.assertTrue(done.wait(5))
        self.assertEqual(got[0]["words"], words)
        self.assertNotIn("words", check.summary("the", "the"))  # a model that gives none: no words at all

    def test_each_column_gets_canary_confidence_parakeet_confidence_and_volume(self):
        words = [{"w": "turn", "c": 0.9, "v": 1.0}, {"w": "off", "c": 0.5, "v": 0.4},
                 {"w": "the", "c": 0.8, "v": 0.9}, {"w": "light.", "c": 0.6, "v": 0.7}]
        sig = check.signals("turn on the lights now", "turn off the light.", words)
        cols = check.align("turn on the lights now", "turn off the light.")
        self.assertEqual(len(sig), len(cols))
        self.assertEqual(sig[0], [0.9, 0.9, 1.0])  # the same word: Parakeet's confidence
        self.assertEqual(sig[1], [round(0.5 * cols[1][2], 3), 0.5, 0.4])  # on/off: part of it
        self.assertEqual(sig[3], [round(0.6 * cols[3][2], 3), 0.6, 0.7])  # lights/light: a near-miss
        self.assertEqual(sig[4], [0.0, None, None])  # Canary alone heard "now"

    def test_a_word_parakeet_alone_heard_has_no_canary_confidence(self):
        sig = check.signals("the lights", "the red lights", [{"w": "the", "c": 1, "v": 1}, {"w": "red", "c": 0.3, "v": 0.2},
                                                             {"w": "lights", "c": 1, "v": 1}])
        self.assertEqual(sig[1], [None, 0.3, 0.2])

    def test_no_words_or_words_that_do_not_match_the_text_give_nothing(self):
        self.assertIsNone(check.signals("a b", "a b", None))
        self.assertIsNone(check.signals("a b", "a b", [{"w": "a", "c": 1, "v": 1}]))
        self.assertIsNone(check.signals("a b", "a b", [{"w": "a", "c": 1, "v": 1}, {"w": "x", "c": 1, "v": 1}]))
        sig = check.signals("a b", "a, b", [{"w": "a,", "c": 1, "v": 1}, {"w": ",", "c": 1, "v": 1},
                                             {"w": "b", "c": 1, "v": 1}])  # punctuation alone isn't a word
        self.assertEqual(len(sig), 2)

    def test_the_page_gets_the_signals_as_a_fifth_column_and_old_records_keep_four(self):
        with tempfile.TemporaryDirectory() as d:
            h = transcripts.History(path=d, clock=lambda: 40 * 86400.0)
            base = {"outcome": "dictated", "wake": "", "action": "type", "seconds": 1.0, "reason": "", "prompt": ""}
            words = [{"w": "the", "c": 0.9, "v": 1.0}, {"w": "lights", "c": 0.7, "v": 0.5}]
            h.add("office", "Office", {**base, "ts": 40 * 86400.0 - 2, "text": "the lights",
                                       "check": check.summary("the lights", "the lights", words=words)})
            h.add("office", "Office", {**base, "ts": 40 * 86400.0 - 1, "text": "the lights",
                                       "check": check.summary("the lights", "the lights")})
            new, old = sorted(h.query()["transcripts"], key=lambda r: r["ts"])
            self.assertEqual([list(c) for c in new["check"]["alignment"]],
                             [["the", "the", 1.0, "same", [0.9, 0.9, 1.0]],
                              ["lights", "lights", 1.0, "same", [0.7, 0.7, 0.5]]])
            self.assertEqual([len(c) for c in old["check"]["alignment"]], [4, 4])


if __name__ == "__main__":
    unittest.main()
