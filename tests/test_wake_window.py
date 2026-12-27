"""The wake phrase in continuous speech (dispatch/voice/pipeline.py): a TV or a room of talk that never pauses.

Nothing is loaded: the VAD and the transcriber are fakes, and blocks go through process() one at a time as the
microphone's do. Each word fills whole blocks with its own number, so the fake transcriber can tell what the audio
holds. Run with `make test`.
"""
import os
import queue
import sys
import time
import unittest
from types import SimpleNamespace

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dispatch.voice import pipeline  # noqa: E402
from dispatch.voice.dictation import AutoSubmit, Commands, Dictation, TalkButton, wake_phrase  # noqa: E402

BLOCK = pipeline.BLOCK
TV = ("news weather sports traffic radio music show host guest movie trailer review market cooking").split()


class Speech:
    """Blocks of speech: each word is blocks_per_word blocks of its own number (silence is zeros)."""
    numbers = {}

    @classmethod
    def blocks(cls, text, blocks_per_word=5):  # 5 blocks = 0.8 s a word
        out = []
        for w in text.split():
            n = cls.numbers.setdefault(w, len(cls.numbers) + 1)
            out += [np.full(BLOCK, n, np.float32) for _ in range(blocks_per_word)]
        return out

    @classmethod
    def silence(cls, blocks=6):  # more than end_silence (0.8 s)
        return [np.zeros(BLOCK, np.float32) for _ in range(blocks)]


class FakeAsr:
    """Says the words in the audio, and records how much audio each call was given."""

    def __init__(self):
        self.lengths = []

    def transcribe(self, audio):
        self.lengths.append(len(audio))
        inverse = {n: w for w, n in Speech.numbers.items()}
        words, last = [], 0
        for v in audio[::BLOCK]:  # the first sample of each block is its number
            v = int(v)
            if v and v != last:
                words.append(inverse[v])
            last = v
        return " ".join(words)


class FakeTarget:
    """Where dictation is typed: the text in the prompt, kept as a string."""

    def __init__(self):
        self.text = ""

    def aim(self, action):
        return False

    def agent_dir(self):
        return None

    def ready(self):
        return True

    def prefix(self):
        return ""

    def type_text(self, s):
        self.text += s

    def backspace(self, n):
        self.text = self.text[:len(self.text) - n] if n else self.text

    def enter(self):
        pass


class TaggedTarget(FakeTarget):
    """A target for a Claude Code session: the prompt opens with the endpoint's tag."""

    def prefix(self):
        return "[from Kitchen] "


def make_vi(wake_on=None):
    """A VoiceInput without its models: the parts process() uses, set up as __init__ would."""
    vi = pipeline.VoiceInput.__new__(pipeline.VoiceInput)
    vi.np = np
    vi.args = SimpleNamespace(partial_every=0.6, end_silence=0.8, vad_threshold=0.5, idle_timeout=20)
    vi.events = []
    vi.emit = vi.events.append
    vi.audio = queue.Queue()  # empty: never behind real time
    vi.chime = lambda name: None
    vi.permit = lambda action: (True, None)  # an endpoint that may do anything (the permissions are in test_endpoints)
    vi.name, vi.say = "test", (lambda text: None)
    vi.on_wake = ""
    vi.commands = Commands([wake_phrase("Computer")], "submit")
    vi.target = FakeTarget()
    vi.dictation = Dictation(vi.target)
    vi.asr = FakeAsr()
    vi.vad = SimpleNamespace(reset_states=lambda: None)
    vi.is_speech = lambda block: bool(block.any())  # silence is zeros, speech isn't
    vi.preroll = []
    vi.new_phrase()
    vi.listening = False
    vi.wake_on = wake_on
    vi.talk = TalkButton()
    vi.stop_at = None
    vi.last_activity = vi.last_speech = time.monotonic()
    vi.auto = AutoSubmit("off")
    vi.held = False
    vi.counting = False
    return vi


def hear(vi, blocks):
    """Feed blocks one at a time, checking after each that the buffer stays within the idle window."""
    for block in blocks:
        vi.process(block)
        if not vi.listening:
            assert len(vi.phrase) <= pipeline.WAKE_WINDOW_BLOCKS, len(vi.phrase)


def states(vi):
    return [e["state"] for e in vi.events if e.get("event") == "voice"]


class PromptTag(unittest.TestCase):
    """The tag that names the endpoint opens a prompt to Claude, while it is being dictated, and goes with the words."""

    def test_the_tag_opens_the_prompt_and_is_kept_while_words_are_added(self):
        target = TaggedTarget()
        d = Dictation(target)
        d.phrases.append("turn on the lights")
        self.assertTrue(d.render())
        self.assertEqual(target.text, "[from Kitchen] turn on the lights")
        self.assertFalse(d.behind())

    def test_no_words_no_tag_and_clearing_takes_the_tag_back(self):
        target = TaggedTarget()
        d = Dictation(target)
        d.render()
        self.assertEqual(target.text, "")
        d.phrases.append("lights")
        d.render()
        d.clear()
        self.assertEqual(target.text, "")

    def test_typed_dictation_gets_no_tag(self):
        target = FakeTarget()
        d = Dictation(target)
        d.phrases.append("turn on the lights")
        d.render()
        self.assertEqual(target.text, "turn on the lights")

    def test_submit_sends_the_tagged_prompt(self):
        target = TaggedTarget()
        sent = []
        target.enter = lambda: sent.append(target.text)
        d = Dictation(target)
        d.phrases.append("turn on the lights")
        self.assertTrue(d.submit())
        self.assertEqual(sent, ["[from Kitchen] turn on the lights"])


class PromptEcho(unittest.TestCase):
    """Canary-Qwen says "Transcript" for a click or a breath (its prompt is "Transcribe the following"): not a word."""

    def test_a_lone_transcript_is_not_dictated(self):
        vi = make_vi()
        hear(vi, Speech.blocks("Computer turn on the lights") + Speech.silence() + Speech.blocks("Transcript")
             + Speech.silence())
        self.assertEqual(vi.target.text, "turn on the lights")

    def test_the_word_in_a_sentence_is_kept(self):
        self.assertEqual(pipeline.not_an_echo("Transcript."), "")
        self.assertEqual(pipeline.not_an_echo("save the transcript"), "save the transcript")


class WakeInSpeech(unittest.TestCase):
    def test_wake_phrase_at_the_start_still_works(self):
        vi = make_vi()
        hear(vi, Speech.blocks("Computer list the pull requests") + Speech.silence())
        self.assertTrue(vi.listening)
        self.assertEqual(vi.target.text, "list the pull requests")

    def test_wake_phrase_six_seconds_into_speech_is_heard(self):
        vi = make_vi()
        tv = " ".join(TV[:8])  # 6.4 s of talk with no pause, past the old 3 s check
        hear(vi, Speech.blocks(tv + " Computer list the pull requests") + Speech.silence())
        self.assertTrue(vi.listening)
        self.assertIn("listening", states(vi))
        self.assertEqual(vi.target.text, "list the pull requests")  # what came before the wake is dropped

    def test_wake_phrase_after_a_long_stretch_is_heard(self):
        vi = make_vi()
        tv = " ".join(TV * 3)  # about 30 s, so the utterance hits MAX_PHRASE_SEC on the way
        hear(vi, Speech.blocks(tv + " Computer take a note") + Speech.silence())
        self.assertEqual(vi.target.text, "take a note")

    def test_wake_phrase_is_found_wherever_it_falls_in_the_window(self):
        # The wake phrase at different offsets, so it lands in the middle, on the older edge and on the newer one.
        for blocks_before in (1, 3, 5, 7, 11, 16, 23, 31):
            with self.subTest(blocks_before=blocks_before):
                vi = make_vi()
                hear(vi, Speech.blocks("news", blocks_per_word=blocks_before) + Speech.blocks("Computer dictate this")
                     + Speech.silence())
                self.assertEqual(vi.target.text, "dictate this")


class NoWake(unittest.TestCase):
    def test_long_speech_without_the_wake_phrase_does_nothing(self):
        vi = make_vi()
        tv = " ".join(TV * 5)  # about 60 s with no pause and no wake phrase
        hear(vi, Speech.blocks(tv) + Speech.silence())
        self.assertFalse(vi.listening)
        self.assertEqual(vi.target.text, "")
        self.assertEqual([e for e in vi.events if e.get("event") == "transcript"], [])
        self.assertNotIn("listening", states(vi))
        # The checks went on the whole time, each over at most the recent window.
        self.assertGreater(len(vi.asr.lengths), 50)
        self.assertLessEqual(max(vi.asr.lengths), pipeline.WAKE_WINDOW_BLOCKS * BLOCK)

    def test_the_buffer_stays_bounded_while_idle(self):
        vi = make_vi()
        sizes = []
        for block in Speech.blocks(" ".join(TV * 2)):
            vi.process(block)
            sizes.append(len(vi.phrase))
        self.assertLessEqual(max(sizes), pipeline.WAKE_WINDOW_BLOCKS)
        self.assertGreater(vi.total, 20 * pipeline.SAMPLE_RATE)  # the utterance itself is still counted


class WakeLog(unittest.TestCase):
    def test_a_wake_is_logged_with_its_transcript_and_position(self):
        vi = make_vi()
        with self.assertLogs("dispatch.pipeline", "INFO") as logs:
            hear(vi, Speech.blocks("Computer list the pull requests") + Speech.silence())
        wake = [line for line in logs.output if "wake on" in line]
        self.assertEqual(len(wake), 1)  # once per phrase, though partials repeat it
        self.assertIn("'Computer' as 'type'", wake[0])
        self.assertIn("phrase ends at character 9 of 13", wake[0])  # "Computer " (with its space), of "Computer list"

    def test_a_near_miss_is_logged_when_it_does_not_wake(self):
        vi = make_vi()
        with self.assertLogs("dispatch.pipeline", "INFO") as logs:
            hear(vi, Speech.blocks("Computers") + Speech.silence())  # a word close to the wake word, no wake
        self.assertFalse(vi.listening)
        self.assertTrue(any("not a wake" in line and "'computers'" in line for line in logs.output), logs.output)


class MatchingAtStart(unittest.TestCase):
    def test_wake_phrase_at_the_start_wakes(self):
        commands = Commands([wake_phrase("Computer=agent:~/notes")], "submit")
        self.assertEqual(commands.after_wake("Computer, open my notes", anywhere=False),
                         ("agent:~/notes", "open my notes"))

    def test_the_wake_phrase_said_mid_sentence_is_not_a_start(self):
        commands = Commands([wake_phrase("Computer")], "submit")
        self.assertIsNone(commands.after_wake("the computer is slow", anywhere=False))
        self.assertIsNone(commands.after_wake("turn on the computer", anywhere=False))

    def test_match_gives_the_phrase_as_said(self):
        commands = Commands([wake_phrase("Computer=agent:~/notes")], "submit")
        self.assertEqual(commands.match("Computer, list the pull requests"),
                         ("agent:~/notes", "Computer", "list the pull requests"))

    def test_near_wake_finds_words_that_sound_like_the_wake_word(self):
        commands = Commands([wake_phrase("Computer")], "submit")
        self.assertEqual(commands.near_wake("the computer is slow"), ["computer"])
        self.assertEqual(commands.near_wake("compute the average"), ["compute"])  # close enough to be worth a look
        self.assertEqual(commands.near_wake("open my notes"), [])


class WakeOff(unittest.TestCase):
    def test_wake_off_ignores_the_wake_phrase(self):
        vi = make_vi(wake_on=False)
        hear(vi, Speech.blocks("Computer list the pull requests") + Speech.silence())
        self.assertFalse(vi.listening)
        self.assertEqual(vi.target.text, "")
        self.assertEqual(vi.asr.lengths, [])  # not even transcribed

    def test_wake_off_ignores_it_further_into_speech(self):
        vi = make_vi(wake_on=False)
        hear(vi, Speech.blocks(" ".join(TV[:8]) + " Computer list the pull requests") + Speech.silence())
        self.assertFalse(vi.listening)
        self.assertEqual(vi.target.text, "")
        self.assertEqual(vi.asr.lengths, [])


if __name__ == "__main__":
    unittest.main()
