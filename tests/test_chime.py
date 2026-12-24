"""Chimes: the padding that a Bluetooth output needs is not put on a wired or USB one, and a chime is sent before the
prompt is. No device is opened: the output stream is a recorder, and nothing is played."""
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dispatch import audio, devices  # noqa: E402
from dispatch.config import Config  # noqa: E402
from test_wake_window import FakeTarget, make_vi  # noqa: E402

RATE = 48000


class Recorder:
    """Stands in for sounddevice.OutputStream: what it is given to write, and nothing else."""
    written = []

    def __init__(self, **kw):
        self.kw = kw

    def start(self):
        pass

    def write(self, data):
        Recorder.written.append(len(data))
        return False

    def stop(self):
        pass

    def close(self):
        pass


class ChimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "tone.wav")
        sf.write(self.path, np.zeros(RATE // 10, np.float32), RATE)  # a tenth of a second
        self.config = Config(os.path.join(self.tmp.name, "config.json"))
        self.engine = audio.AudioEngine(self.config, lambda ch, ev: None)
        self.engine._resolve = lambda name, key: 0  # no PortAudio device list in a test
        Recorder.written.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def play(self, bluetooth):
        found = devices.Device(7, "uid", "Some output", False, True)
        with mock.patch.object(audio.sd, "OutputStream", Recorder), \
                mock.patch.object(devices, "find", return_value=found), \
                mock.patch.object(devices, "is_bluetooth", return_value=bluetooth):
            self.engine._play_file(self.path, "Some output", 0.0)
        self.assertEqual(len(Recorder.written), 1)
        return Recorder.written[0]

    def test_a_wired_output_gets_no_padding(self):
        self.assertEqual(self.play(bluetooth=False), RATE // 10)

    def test_a_bluetooth_output_keeps_the_padding_on_both_ends(self):
        pad = int(0.15 * RATE)
        self.assertEqual(self.play(bluetooth=True), RATE // 10 + 2 * pad)

    def test_an_output_that_cannot_be_found_keeps_the_padding(self):
        with mock.patch.object(audio.sd, "OutputStream", Recorder), \
                mock.patch.object(devices, "find", return_value=None):
            self.engine._play_file(self.path, "Gone", 0.0)
        self.assertEqual(Recorder.written, [RATE // 10 + 2 * int(0.15 * RATE)])


class OrderTarget(FakeTarget):
    """A target that is ready, and records when the prompt is sent."""

    def __init__(self, order):
        super().__init__()
        self.order = order

    def ready(self):
        return True

    def enter(self):
        self.order.append("sent")


class SubmitChimeFirst(unittest.TestCase):
    def test_the_submit_chime_is_started_before_the_prompt_is_sent(self):
        order = []
        vi = make_vi()
        vi.target = OrderTarget(order)
        vi.dictation.target = vi.target
        vi.chime = lambda name: order.append(("chime", name))
        vi.dictation.phrases.append("turn on the lights")
        vi.submit()
        self.assertEqual(order, [("chime", "submit"), "sent"])

    def test_nothing_is_chimed_when_the_prompt_is_not_ready(self):
        order = []
        vi = make_vi()
        target = OrderTarget(order)
        target.ready = lambda: False
        vi.target = target
        vi.dictation.target = target
        vi.chime = lambda name: order.append(("chime", name))
        vi.dictation.phrases.append("turn on the lights")
        vi.submit()
        self.assertEqual(order, [], "not sent, so no tone either")


if __name__ == "__main__":
    unittest.main()
