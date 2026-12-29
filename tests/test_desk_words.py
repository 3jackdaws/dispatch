"""A transcript word's confidence and volume, and the Haiku check's line, on the Mac's Transcripts tab (desk.js trSignal), run in node: its opacity
from the worse of the two, floored so it stays readable, and both as percentages for its tooltip. Skipped when node
isn't installed.

Run with `make test`.
"""
import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DESK = os.path.join(ROOT, "dispatch", "notes_viewer", "static", "desk.js")
NODE = shutil.which("node")

SCRIPT = r"""
global.window = {}
require(process.argv[1])
const s = window.deskView.trSignal
console.log(JSON.stringify([s([0.62, 0.9, 0.35], 0), s([0.62, 0.9, 0.35], 1), s([1, 1, 1], 0), s([0, null, null], 0),
                            s([null, 0.5, 0.8], 1), s([null, 0.5, 0.8], 0), s([null, null, null], 0), s(undefined, 0)]))
"""


@unittest.skipUnless(NODE, "node is not installed")
class WordSignal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", SCRIPT, DESK], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def test_the_worse_of_confidence_and_volume_dims_the_word_and_both_are_in_its_tooltip(self):
        self.assertEqual(self.out[0], {"title": "confidence 62% · volume 35%", "style": ' style="--q:0.58"'})
        self.assertEqual(self.out[1], {"title": "confidence 90% · volume 35%", "style": ' style="--q:0.58"'})

    def test_a_sure_loud_word_is_not_dimmed(self):
        self.assertEqual(self.out[2], {"title": "confidence 100% · volume 100%", "style": ""})

    def test_a_word_parakeet_did_not_hear_is_at_the_floor(self):
        self.assertEqual(self.out[3], {"title": "confidence 0%", "style": ' style="--q:0.35"'})

    def test_a_word_with_only_one_signal_goes_by_that_one(self):
        self.assertEqual(self.out[4], {"title": "confidence 50% · volume 80%", "style": ' style="--q:0.68"'})
        self.assertEqual(self.out[5], {"title": "volume 80%", "style": ' style="--q:0.87"'})

    def test_a_word_without_signals_is_plain(self):
        self.assertEqual(self.out[6:], [None, None])


HAIKU = r"""
global.window = {}
require(process.argv[1])
const words = window.deskView.haikuWords
const haiku = { sentence: { verdict: "false", s: 0.41 }, full: { verdict: "false", s: 0.38 }, heard_by: "main", would_drop: true }
console.log(JSON.stringify([words({ outcome: "sent", haiku }), words({ outcome: "rejected", haiku }), words({ outcome: "sent" }),
  words({ outcome: "sent", haiku: { heard_by: "main", sentence: { verdict: "false", s: 1.4, late: true }, full: { verdict: null, s: 0, error: "gone" } } }),
  words({ outcome: "sent", haiku: { ...haiku, heard_by: undefined } })]))
"""


@unittest.skipUnless(NODE, "node is not installed")
class HaikuWords(unittest.TestCase):
    def test_both_verdicts_with_their_times_and_whether_it_would_have_dropped_the_prompt(self):
        out = subprocess.run([NODE, "-e", HAIKU, DESK], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        both = "Haiku: first sentence false (0.41 s), whole prompt false (0.38 s)"
        self.assertEqual(json.loads(out.stdout), [
            {"said": both, "would": True}, {"said": both, "would": False}, None,
            {"said": "Haiku: first sentence false (1.4 s, too late), whole prompt gone (0 s)", "would": False},
            {"said": both + " (with a second model's text)", "would": True}])  # a record from when it had that


if __name__ == "__main__":
    unittest.main()
