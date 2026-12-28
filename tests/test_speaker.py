"""Speaker recognition (dispatch/voice/speaker.py and its use in pipeline.py): once a prompt has started, speech in a
voice that isn't enrolled counts as silence and is left out of the prompt.

No model loads: a fake embedder tells the user's blocks from the TV's by their numbers (the TV's words are numbered
from TV_BASE up), and the pipelines are the ones test_wake_window builds. Run with `make test`.
"""
import json
import os
import queue
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dispatch import heard as heard_cli  # noqa: E402
from dispatch import transcripts  # noqa: E402
from dispatch import voices as voices_cli  # noqa: E402
from dispatch import web  # noqa: E402
from dispatch.voice import pipeline, speaker  # noqa: E402
from test_wake_window import BLOCK, Speech, make_vi  # noqa: E402

TV_BASE = 1000
TV_WORDS = "explosion boss level shield enemy reload".split()


def tv(text, blocks_per_word=5):
    """Blocks of the TV (a game, other people): words numbered from TV_BASE, so the fake embedder knows them."""
    out = []
    for w in text.split():
        n = Speech.numbers.setdefault(w, TV_BASE + len([v for v in Speech.numbers.values() if v >= TV_BASE]))
        out += [np.full(BLOCK, n, np.float32) for _ in range(blocks_per_word)]
    return out


class FakeEmbedder:
    """A 2-d "embedding": how much of the audio is the user's and how much the TV's. fail: raise, as a broken model."""

    def __init__(self):
        self.calls, self.fail = 0, False
        self.everyone_else = False  # every voice is the TV's

    def embed(self, audio):
        self.calls += 1
        if self.fail:
            raise RuntimeError("the model broke")
        if self.everyone_else:
            return np.array([0.0, 1.0])
        firsts = audio[::BLOCK]
        user, other = float(np.sum((firsts > 0) & (firsts < TV_BASE))), float(np.sum(firsts >= TV_BASE))
        v = np.array([user, other]) if user or other else np.ones(2)
        return v / np.linalg.norm(v)


def make_voices(*names):
    path = os.path.join(tempfile.mkdtemp(), "voices.json")
    v = speaker.Voices(path)
    for name in names:
        v.add(name, [np.array([1.0, 0.0])], 12)
    return v


def make_gated(voices=("Ian",), wake_check=False):
    vi = make_vi()
    vi.gate = speaker.Gate(FakeEmbedder(), make_voices(*voices), threshold=0.5)
    vi.speaker_wake = wake_check
    vi.records = []
    vi.keep = vi.records.append
    return vi


def feed(vi, blocks):
    for b in blocks:
        vi.process(b)


class GateAlone(unittest.TestCase):
    def setUp(self):
        self.gate = speaker.Gate(FakeEmbedder(), make_voices("Ian"), threshold=0.5)

    def test_not_judged_before_enough_speech(self):
        for b in Speech.blocks("hello", blocks_per_word=speaker.MIN_BLOCKS - 1):
            self.assertIsNone(self.gate.step(b, True))
        self.assertEqual(self.gate.embedder.calls, 0)

    def test_judged_every_step_once_there_is_enough(self):
        verdicts = [self.gate.step(b, True) for b in Speech.blocks("hello there", blocks_per_word=5)]
        self.assertTrue(verdicts[-1])
        self.assertEqual(self.gate.who, "Ian")
        self.assertEqual(self.gate.embedder.calls, 1 + (10 - speaker.MIN_BLOCKS) // speaker.STEP_BLOCKS)

    def test_another_voice_is_not_enrolled(self):
        verdicts = [self.gate.step(b, True) for b in tv("explosion boss")]
        self.assertIs(verdicts[-1], False)

    def test_a_pause_starts_a_new_run(self):
        for b in tv("explosion boss"):
            self.gate.step(b, True)
        for _ in range(speaker.GAP_BLOCKS):
            self.gate.step(np.zeros(BLOCK, np.float32), False)
        self.assertIsNone(self.gate.verdict)
        self.assertEqual(self.gate.voiced, 0)

    def test_idle_keeps_the_run_but_judges_nothing(self):
        for b in tv("explosion boss"):
            self.assertIsNone(self.gate.step(b, True, judge=False))
        self.assertEqual(self.gate.embedder.calls, 0)

    def test_off_without_voices_or_model_or_setting(self):
        self.assertFalse(speaker.Gate(FakeEmbedder(), make_voices()).on())
        self.assertFalse(speaker.Gate(None, make_voices("Ian")).on())
        self.assertFalse(speaker.Gate(FakeEmbedder(), None).on())
        self.assertFalse(speaker.Gate(FakeEmbedder(), make_voices("Ian"), enabled=False).on())
        self.assertTrue(speaker.Gate(FakeEmbedder(), make_voices("Ian")).on())

    def test_a_failing_model_never_counts_as_another_voice(self):
        self.gate.embedder.fail = True
        with self.assertLogs("dispatch", "ERROR"):
            verdicts = [self.gate.step(b, True) for b in tv("explosion boss")]
        self.assertEqual(set(verdicts), {None})


class VoicesStore(unittest.TestCase):
    def test_add_more_remove_and_reload(self):
        v = make_voices()
        v.add("Ian", [np.array([1.0, 0.0])], 12)
        v.add("ian", [np.array([0.8, 0.6])], 6)  # the same voice, more samples
        v.add("Sam", [np.array([0.0, 1.0])], 12)
        self.assertEqual([(x["name"], x["samples"], x["seconds"]) for x in v.list()], [("Ian", 2, 18.0), ("Sam", 1, 12.0)])
        again = speaker.Voices(v.path)
        who, score = again.best(np.array([0.0, 1.0]))
        self.assertEqual(who, "Sam")
        self.assertAlmostEqual(score, 1.0, places=4)
        self.assertTrue(again.remove("SAM"))
        self.assertFalse(again.remove("nobody"))
        self.assertEqual(len(speaker.Voices(v.path)), 1)

    def test_each_recording_is_kept_apart_and_the_closest_counts(self):
        # two recordings of one voice on two mics: speech like either matches fully, not the blur of their mean
        v = make_voices()
        v.add("Ian", [np.array([1.0, 0.0])], 12, endpoint="Kitchen", mic="EMEET", text="one two")
        v.add("Ian", [np.array([0.0, 1.0])], 12, endpoint="Office", mic="USB", text="three four")
        self.assertAlmostEqual(v.best(np.array([0.0, 1.0]))[1], 1.0, places=4)
        x = v.list()[0]
        self.assertEqual((x["samples"], x["seconds"], len(x["enrollments"])), (2, 24.0, 2))
        e = x["enrollments"][1]
        self.assertEqual((e["id"], e["endpoint"], e["mic"], e["text"], e["fit"]), ("2", "Office", "USB", "three four", 0.0))
        self.assertTrue(v.remove("ian", "1"))
        self.assertFalse(v.remove("Ian", "1"))
        self.assertEqual([e["id"] for e in speaker.Voices(v.path).list()[0]["enrollments"]], ["2"])
        self.assertTrue(v.remove("Ian", "2"))  # the last recording goes, and the voice with it
        self.assertEqual(len(v), 0)

    def test_a_file_from_before_reads_as_one_recording(self):
        path = os.path.join(tempfile.mkdtemp(), "voices.json")
        with open(path, "w") as f:
            json.dump({"voices": [{"name": "Ian", "samples": [[1.0, 0.0], [0.8, 0.6]], "seconds": 12.0, "added": 5}]}, f)
        x = speaker.Voices(path).list()[0]
        self.assertEqual((x["name"], x["samples"], x["seconds"], x["added"]), ("Ian", 2, 12.0, 5))
        self.assertEqual(x["enrollments"][0]["fit"], None)

    def test_no_voices_no_match(self):
        self.assertEqual(make_voices().best(np.array([1.0, 0.0])), (None, None))

    def test_samples_are_cut_by_length_and_a_short_tail_joins_the_last(self):
        e = mock.Mock(embed=lambda a: len(a))
        sr = speaker.SAMPLE_RATE
        self.assertEqual(speaker.samples(e, np.zeros(int(7 * sr))), [3 * sr, 4 * sr])
        self.assertEqual(speaker.samples(e, np.zeros(int(8 * sr))), [3 * sr, 3 * sr, 2 * sr])
        self.assertEqual(speaker.samples(e, np.zeros(int(1 * sr))), [sr])


class PromptAndBackgroundVoices(unittest.TestCase):
    def test_without_an_enrolled_voice_the_game_is_appended_as_before(self):
        vi = make_gated(voices=())
        feed(vi, Speech.blocks("Computer turn on the lights") + tv("explosion boss level shield") + Speech.silence())
        self.assertIn("explosion", vi.target.text)

    def test_the_game_after_the_prompt_ends_it_and_is_left_out(self):
        vi = make_gated()
        game = tv("explosion boss level shield enemy reload " * 3)  # 14 s of game, no pause
        feed(vi, Speech.blocks("Computer turn on the lights") + game)
        # the phrase ended while the game went on: on the usual silence, not after MAX_PHRASE_SEC
        self.assertFalse(vi.in_speech)
        # Judged on windows, the change of voice is found to within about half a second: the start of the game's first
        # word may stay, the rest is left out.
        self.assertTrue(vi.target.text.startswith("turn on the lights"))
        self.assertEqual([w for w in TV_WORDS[1:] if w in vi.target.text], [])
        rec = next(r for r in vi.records if r["outcome"] == "dictated" or r["outcome"] == "woke")
        self.assertTrue(rec["text"].startswith("Computer turn on the lights"))
        self.assertNotIn("boss", rec["text"])
        self.assertEqual(rec["speaker"]["voice"], "Ian")
        self.assertTrue(rec["speaker"]["enrolled"])
        self.assertGreater(rec["speaker"]["cut"], 0)

    def test_speech_in_another_voice_while_listening_is_dropped(self):
        vi = make_gated()
        feed(vi, Speech.blocks("Computer turn on the lights") + Speech.silence())
        feed(vi, tv("explosion boss level") + Speech.silence())
        self.assertTrue(vi.listening)
        self.assertEqual(vi.target.text, "turn on the lights")
        other = [r for r in vi.records if r["outcome"] == "other-voice"]
        self.assertEqual(len(other), 1)
        self.assertEqual(other[0]["reason"], "not an enrolled voice")
        self.assertIn("explosion", other[0]["text"])

    def test_the_enrolled_voice_still_adds_to_the_prompt(self):
        vi = make_gated()
        feed(vi, Speech.blocks("Computer turn on the lights") + Speech.silence())
        feed(vi, Speech.blocks("in the kitchen") + Speech.silence())
        self.assertEqual(vi.target.text, "turn on the lights in the kitchen")

    def test_the_game_does_not_hold_off_the_timeout_or_auto_submit(self):
        vi = make_gated()
        feed(vi, Speech.blocks("Computer turn on the lights") + Speech.silence())
        before = vi.last_speech
        feed(vi, tv("explosion boss level shield enemy reload " * 2))
        self.assertLess(vi.last_speech - before, 1.5)  # only the first, unjudged part of the run counted

    def test_a_failing_model_fails_open(self):
        vi = make_gated()
        vi.gate.embedder.fail = True
        with self.assertLogs("dispatch", "ERROR"):
            feed(vi, Speech.blocks("Computer turn on the lights") + tv("explosion boss") + Speech.silence())
        self.assertIn("explosion", vi.target.text)

    def test_the_check_switched_off(self):
        vi = make_gated()
        vi.gate.enabled = False
        feed(vi, Speech.blocks("Computer turn on the lights") + tv("explosion boss") + Speech.silence())
        self.assertIn("explosion", vi.target.text)

    def test_a_held_talk_button_keeps_every_voice(self):
        # the phone's mic: its owner's speech can score as another voice, and holding the button already says it's theirs
        vi = make_gated()
        vi.talk_action = vi.action
        vi.hold_down()
        feed(vi, tv("explosion boss level") + Speech.silence())
        self.assertEqual([r for r in vi.records if r["outcome"] == "other-voice"], [])
        self.assertIn("explosion", vi.target.text)
        vi.hold_up()
        self.assertTrue(vi.gate_on())  # let go: the check is back for what the room hears

    def test_idle_speech_is_not_judged(self):
        vi = make_gated()
        feed(vi, tv("explosion boss level shield") + Speech.silence())
        self.assertEqual(vi.gate.embedder.calls, 0)

    def test_wake_word_samples_are_kept_apart_from_speech(self):
        v = make_voices("Ian")
        self.assertFalse(v.has_wake())
        self.assertEqual(v.best(np.array([1.0, 0.0]), wake=True), (None, None))
        v.add("Sam", [np.array([0.0, 1.0]), np.array([0.6, 0.8])], 2.4, kind="wake")
        self.assertTrue(speaker.Voices(v.path).has_wake())
        self.assertEqual(v.best(np.array([0.0, 1.0]))[0], "Ian")  # speech matches speech recordings only
        who, score = v.best(np.array([0.6, 0.8]), wake=True)  # each saying on its own: the closest one counts
        self.assertEqual(who, "Sam")
        self.assertAlmostEqual(score, 1.0, places=4)
        self.assertEqual(v.list()[1]["enrollments"][0]["kind"], "wake")


class JudgeWake(unittest.TestCase):
    def gate(self, wake_samples):
        v = make_voices("Ian")
        if wake_samples:
            v.add("Ian", [np.array([1.0, 0.0])], 1.6, kind="wake")
        g = speaker.Gate(FakeEmbedder(), v, threshold=0.99, wake_threshold=0.6)
        for b in Speech.blocks("Computer", blocks_per_word=3):
            g.step(b, True, judge=False)
        return g

    def test_against_the_wake_word_samples_with_their_own_threshold(self):
        self.assertEqual(self.gate(True).judge_wake(), (True, "Ian", 1.0, "wake"))
        g = self.gate(True)
        g.embedder.everyone_else = True
        self.assertEqual(g.judge_wake()[0], False)

    def test_without_them_the_phrase_is_judged_as_speech(self):
        audio = np.concatenate(Speech.blocks("Computer", blocks_per_word=6))
        self.assertEqual(self.gate(False).judge_wake(audio), (True, "Ian", 1.0, "speech"))
        self.assertEqual(self.gate(False).judge_wake(), (None, None, None, None))



class WakeVoice(unittest.TestCase):
    def test_off_by_default_any_voice_wakes(self):
        vi = make_gated()
        feed(vi, tv("explosion") + Speech.blocks("Computer turn on the lights", blocks_per_word=5) + Speech.silence())
        self.assertTrue(vi.listening)

    def test_a_wake_phrase_in_another_voice_wakes_nothing(self):
        vi = make_gated(wake_check=True)
        vi.gate.embedder.everyone_else = True  # the game says the wake phrase
        feed(vi, Speech.blocks("Computer turn on the lights") + Speech.silence())
        self.assertFalse(vi.listening)
        self.assertEqual(vi.target.text, "")
        self.assertTrue(any(r["outcome"] == "ignored" and "enrolled" in r["reason"] for r in vi.records))

    def test_an_enrolled_voice_wakes(self):
        vi = make_gated(wake_check=True)
        feed(vi, Speech.blocks("Computer turn on the lights") + Speech.silence())
        self.assertTrue(vi.listening)
        self.assertEqual(vi.target.text, "turn on the lights")

    def test_a_wake_phrase_alone_has_its_voice_on_its_record(self):
        vi = make_gated()
        feed(vi, Speech.blocks("Computer", blocks_per_word=6) + Speech.silence())
        woke = [r for r in vi.records if r["outcome"] == "woke"]
        wake = {"voice": "Ian", "score": 1.0, "enrolled": True, "by": "speech"}
        self.assertEqual(woke[0]["speaker"], {"voice": "Ian", "score": 1.0, "enrolled": True, "wake": wake})

    def test_by_the_wake_word_samples_a_wake_in_another_voice_wakes_nothing(self):
        vi = make_gated(wake_check=True)
        vi.gate.voices.add("Ian", [np.array([1.0, 0.0])], 1.6, kind="wake")
        vi.gate.embedder.everyone_else = True
        feed(vi, Speech.blocks("Computer turn on the lights") + Speech.silence())
        self.assertFalse(vi.listening)
        ignored = [r for r in vi.records if r["outcome"] == "ignored"][0]
        self.assertEqual(ignored["speaker"]["wake"]["by"], "wake")

    def test_with_the_check_off_the_wakes_judgement_is_still_recorded(self):
        vi = make_gated()
        vi.gate.voices.add("Ian", [np.array([1.0, 0.0])], 1.6, kind="wake")
        vi.gate.embedder.everyone_else = True
        feed(vi, Speech.blocks("Computer", blocks_per_word=6) + Speech.silence())
        woke = [r for r in vi.records if r["outcome"] == "woke"][0]
        self.assertEqual(woke["speaker"]["wake"], {"voice": "Ian", "score": 0.0, "enrolled": False, "by": "wake"})

    def test_no_voice_on_the_record_without_anyone_enrolled(self):
        vi = make_gated(voices=())
        feed(vi, Speech.blocks("Computer", blocks_per_word=6) + Speech.silence())
        self.assertNotIn("speaker", [r for r in vi.records if r["outcome"] == "woke"][0])


class HeardVoices(unittest.TestCase):
    def test_dispatch_heard_lists_each_phrases_voice(self):
        parts = [{"outcome": "woke", "text": "Computer", "speaker": {"voice": "Ian", "score": 0.52, "enrolled": True}},
                 {"outcome": "other-voice", "text": "reload", "speaker": {"voice": "Ian", "score": 0.1, "enrolled": False}},
                 {"outcome": "sent", "text": "Submit", "prompt": "lights on",
                  "speaker": {"voice": "Ian", "score": 0.48, "enrolled": True, "cut": 1.2}}]
        h = transcripts.heard({"parts": parts, "end": 0, "endpoint": "kitchen", "endpoint_name": "Kitchen",
                               "text": "Computer Submit", "agreement": None, "silent": 0})
        self.assertEqual(len(h["voices"]), 3)
        self.assertIn("  voices:   Ian 0.52, other voice (closest Ian) 0.1, Ian 0.48 (1.2 s cut)",
                      heard_cli.describe(h).splitlines())


class Enrolling(unittest.TestCase):
    def test_enrolls_after_enough_speech_and_ignores_silence(self):
        vi = make_gated(voices=())
        got = []
        vi.command({"cmd": "enroll", "name": "Sam", "seconds": 1.6, "done": got.append})
        feed(vi, Speech.silence(20) + Speech.blocks("Computer one two"))
        self.assertEqual(got[0]["ok"], True)
        self.assertEqual(got[0]["name"], "Sam")
        self.assertEqual([v["name"] for v in vi.gate.voices.list()], ["Sam"])
        self.assertFalse(vi.listening)  # the wake phrase said while enrolling woke nothing

    def test_the_recording_keeps_where_and_what_was_said(self):
        vi = make_gated(voices=())
        got = []
        vi.command({"cmd": "enroll", "name": "Sam", "seconds": 1.6, "done": got.append})
        feed(vi, Speech.blocks("one two"))
        e = vi.gate.voices.list()[0]["enrollments"][0]
        self.assertEqual(e["endpoint"], vi.name)
        self.assertEqual(e["text"], got[0]["text"])
        self.assertTrue(e["text"])

    def test_trying_a_voice_judges_it_and_enrolls_nothing(self):
        vi = make_gated()
        got = []
        vi.command({"cmd": "enroll", "test": True, "seconds": 1.6, "done": got.append})
        feed(vi, tv("explosion boss"))
        self.assertEqual((got[0]["voice"], got[0]["enrolled"], got[0]["test"]), ("Ian", False, True))
        vi.command({"cmd": "enroll", "test": True, "seconds": 1.6, "done": got.append})
        feed(vi, Speech.blocks("one two"))
        self.assertEqual((got[1]["voice"], got[1]["score"], got[1]["enrolled"]), ("Ian", 1.0, True))
        self.assertEqual(len(vi.gate.voices.list()[0]["enrollments"]), 1)

    def test_the_wake_word_is_kept_once_for_each_saying(self):
        vi = make_gated(voices=())
        got, progress = [], []
        vi.command({"cmd": "enroll", "name": "Sam", "kind": "wake", "count": 3, "done": got.append,
                    "progress": progress.append})
        feed(vi, Speech.blocks("Computer", blocks_per_word=4) + Speech.silence()
             + Speech.blocks("blah", blocks_per_word=speaker.WAKE_MAX_BLOCKS + 1) + Speech.silence()  # too long
             + Speech.blocks("Computer", blocks_per_word=1) + Speech.silence()  # too short
             + Speech.blocks("Computer", blocks_per_word=4) + Speech.silence()
             + Speech.blocks("Computer", blocks_per_word=5) + Speech.silence())
        self.assertTrue(got[0]["ok"])
        self.assertEqual(progress, [1, 2, 3])
        e = vi.gate.voices.list()[0]["enrollments"][0]
        self.assertEqual((e["kind"], e["samples"]), ("wake", 3))
        self.assertTrue(vi.gate.voices.has_wake())
        self.assertFalse(vi.listening)

    def test_trying_the_wake_word_judges_it_against_the_wake_word_samples(self):
        vi = make_gated()
        vi.gate.voices.add("Ian", [np.array([1.0, 0.0])], 1.6, kind="wake")
        got = []
        vi.command({"cmd": "enroll", "test": True, "kind": "wake", "done": got.append})
        feed(vi, Speech.blocks("Computer", blocks_per_word=4) + Speech.silence())
        self.assertEqual((got[0]["kind"], got[0]["voice"], got[0]["score"], got[0]["enrolled"]),
                         ("wake", "Ian", 1.0, True))
        self.assertEqual(got[0]["threshold"], vi.gate.wake_threshold)

    def test_without_the_model_it_fails(self):
        vi = make_gated()
        vi.gate.embedder = None
        got = []
        vi.command({"cmd": "enroll", "name": "Sam", "seconds": 5, "done": got.append})
        self.assertFalse(got[0]["ok"])
        self.assertIsNone(vi.enrolling)

    def test_cancel(self):
        vi = make_gated()
        got = []
        vi.command({"cmd": "enroll", "name": "Sam", "seconds": 5, "done": got.append})
        vi.command({"cmd": "enroll-cancel"})
        self.assertEqual(got, [{"ok": False, "error": "cancelled"}])
        self.assertEqual([v["name"] for v in vi.gate.voices.list()], ["Ian"])

    def test_the_endpoint_muted_or_removed_ends_it(self):
        vi = make_gated()
        got = []
        vi.command({"cmd": "enroll", "name": "Sam", "seconds": 5, "done": got.append})
        vi.mic = mock.Mock()
        vi.cmds = queue.Queue()
        vi.cmds.put(None)  # Service.sync_pipelines stops the pipeline
        vi.run()
        self.assertEqual(got, [{"ok": False, "error": "the endpoint was muted or removed"}])


class Settings(unittest.TestCase):
    def test_the_settings_are_checked(self):
        out, errors = web.check_voice({"speaker_check": 0, "speaker_wake": 1, "speaker_threshold": "1.5"})
        self.assertEqual(out, {"speaker_check": False, "speaker_wake": True, "speaker_threshold": 0.9})
        self.assertEqual(errors, [])
        _, errors = web.check_voice({"speaker_threshold": "high"})
        self.assertTrue(errors)
        out, errors = web.check_voice({"speaker_wake_threshold": "0.99"})
        self.assertEqual((out, errors), ({"speaker_wake_threshold": 0.95}, []))

    def test_apply_sets_the_gate(self):
        vi = make_gated()
        vi.sounds = dict(pipeline.SOUNDS)
        vi.enabled = True
        vi.target.window = 0
        vi.target.app = mock.Mock()
        vi.apply({"speaker_check": False, "speaker_threshold": 0.4, "speaker_wake": True, "speaker_wake_threshold": 0.7})
        self.assertFalse(vi.gate.enabled)
        self.assertEqual((vi.gate.threshold, vi.gate.wake_threshold), (0.4, 0.7))
        self.assertTrue(vi.speaker_wake)


class ServiceEnroll(unittest.TestCase):
    """Service.enroll's checks, on a stand-in for the service: what reaches the endpoint's pipeline."""

    def svc(self, voices=("Ian",)):
        import queue
        from types import SimpleNamespace

        from dispatch.service import Service
        ep = {"id": "office", "name": "Office"}
        s = SimpleNamespace(models=SimpleNamespace(speaker=object(), voices=make_voices(*voices)), enrollment=None,
                            pipes={"office": SimpleNamespace(cmds=queue.Queue())}, primary=lambda: ep,
                            _endpoint_named=lambda n: ep, settings_changed=lambda: None)
        s.enroll = lambda *a, **k: Service.enroll(s, *a, **k)
        return s

    def test_a_try_needs_no_name_but_a_voice_to_try_against(self):
        s = self.svc()
        self.assertTrue(s.enroll(None, None, 4, test=True)["test"])
        cmd = s.pipes["office"].cmds.get_nowait()
        self.assertEqual((cmd["test"], cmd["seconds"]), (True, 4.0))
        cmd["done"]({"ok": True, "test": True, "voice": "Ian", "score": 0.5, "enrolled": True, "text": "hi", "seconds": 4})
        self.assertEqual((s.enrollment["state"], s.enrollment["score"], s.enrollment["text"]), ("done", 0.5, "hi"))
        with self.assertRaises(RuntimeError):
            self.svc(voices=()).enroll(None, None, 4, test=True)

    def test_an_enrollment_needs_a_name_and_enough_speech(self):
        s = self.svc()
        with self.assertRaises(ValueError):
            s.enroll("", None, 12)
        with self.assertRaises(ValueError):
            s.enroll("Ian", None, 4)
        s.enroll("Ian", None, 12)
        with self.assertRaises(RuntimeError):  # one at a time
            s.enroll("Ian", None, 12)

    def test_a_wake_word_enrollment_is_said_three_to_ten_times(self):
        s = self.svc()
        for n in (2, 11):
            with self.assertRaises(ValueError):
                s.enroll("Ian", None, 12, kind="wake", count=n)
        with self.assertRaises(ValueError):
            s.enroll("Ian", None, 12, kind="song")
        s.enroll("Ian", None, 12, kind="wake", count=4)
        cmd = s.pipes["office"].cmds.get_nowait()
        self.assertEqual((cmd["kind"], cmd["count"]), ("wake", 4))
        cmd["progress"](2)
        self.assertEqual(s.enrollment["clips"], 2)


class Cli(unittest.TestCase):
    def test_enroll_waits_for_the_result(self):
        answers = iter([(200, {"enrollment": {"state": "recording", "name": "Sam", "endpoint": "Office"}}),
                        (200, {"enrollment": {"state": "recording"}}),
                        (200, {"enrollment": {"state": "done", "name": "Sam", "heard": 12.0, "samples": 4}})])
        said = []
        with mock.patch.object(voices_cli, "call", side_effect=lambda *a: next(answers)):
            self.assertEqual(voices_cli.enroll("Sam", "Office", 12, poll=0, out=said.append), 0)
        self.assertIn("Enrolled Sam: 12.0 s of speech, 4 sample(s).", said)

    def test_enrolling_the_wake_word(self):
        calls = []
        answers = iter([(200, {"enrollment": {"state": "recording", "name": "Sam", "endpoint": "Office"}}),
                        (200, {"enrollment": {"state": "done", "name": "Sam", "heard": 4.0, "samples": 5}})])
        said = []
        with mock.patch.object(voices_cli, "call", side_effect=lambda *a: calls.append(a) or next(answers)):
            voices_cli.enroll("Sam", None, 12, poll=0, out=said.append, wake=5)
        self.assertEqual((calls[0][2]["kind"], calls[0][2]["count"]), ("wake", 5))
        self.assertIn("Enrolled Sam’s wake word: 4.0 s of speech, 5 sample(s).", said)

    def test_a_failed_enrollment_exits(self):
        answers = iter([(200, {"enrollment": {"state": "recording", "name": "Sam", "endpoint": "Office"}}),
                        (200, {"enrollment": {"state": "failed", "error": "heard only 2 s of speech in 60 s"}})])
        with mock.patch.object(voices_cli, "call", side_effect=lambda *a: next(answers)), \
                self.assertRaises(SystemExit) as e:
            voices_cli.enroll("Sam", None, 12, poll=0, out=lambda s: None)
        self.assertIn("heard only 2 s", str(e.exception))

    def test_trying_a_voice_says_what_it_matched(self):
        answers = iter([(200, {"enrollment": {"state": "recording", "endpoint": "Office", "test": True}}),
                        (200, {"enrollment": {"state": "done", "test": True, "voice": "Ian", "score": 0.21,
                                              "enrolled": False, "text": "hello there"}})])
        said = []
        with mock.patch.object(voices_cli, "call", side_effect=lambda *a: next(answers)):
            self.assertEqual(voices_cli.test("Office", 4, poll=0, out=said.append), 0)
        self.assertIn("Closest: Ian, similarity 0.21: not an enrolled voice", said[-1])
        self.assertIn('"hello there"', said[-1])

    def test_the_list_shows_each_recording(self):
        v = {"check": True, "threshold": 0.3, "wake": False, "ready": True, "loaded": True, "latency": None,
             "voices": [{"name": "Ian", "seconds": 24.0, "samples": 8, "enrollments": [
                 {"id": "1", "added": None, "endpoint": "Kitchen", "mic": "EMEET", "seconds": 12.0, "samples": 4,
                  "text": "one two", "fit": 0.57}]}]}
        lines = voices_cli.describe(v).splitlines()
        self.assertIn("    1. ? on Kitchen / EMEET: 12.0 s, 4 sample(s), matches the others 0.57", lines)
        self.assertIn('       "one two"', lines)

    def test_remove_one_recording(self):
        calls = []
        with mock.patch.object(voices_cli, "call", side_effect=lambda *a: calls.append(a) or (200, {"ok": True})):
            voices_cli.cli(["remove", "Ian", "2"])
        self.assertEqual(calls[0][:2], ("DELETE", "/v1/voices/Ian/enrollments/2"))


if __name__ == "__main__":
    unittest.main()
