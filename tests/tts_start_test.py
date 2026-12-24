"""Speech start (dispatch/audio.py): the idle check must not close the output stream a job has just opened.

Nothing plays: sounddevice's OutputStream is replaced by a fake that records what it is given, and the watchdog thread
is not started. The race is forced deterministically: the first write of a job holds the output lock, and the idle
check runs from another thread while that write is in progress, as the watchdog's does. Run by hand: .venv/bin/python tests/tts_start_test.py.
"""
import os
import sys
import threading
import time
import unittest
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import sounddevice as sd  # noqa: E402
from dispatch import audio  # noqa: E402


class FakeStream:
    opened = []
    on_write = None  # set by a test: runs inside write(), while the engine holds its output lock

    def __init__(self, samplerate, channels, dtype, latency=None, device=None, **kw):
        self.samplerate, self.written, self.closed = samplerate, [], False
        FakeStream.opened.append(self)

    def start(self):
        pass

    def write(self, data):
        if FakeStream.on_write:
            FakeStream.on_write()
        self.written.append(np.asarray(data, dtype=np.float32).reshape(-1).copy())
        return False

    def stop(self):
        pass

    def abort(self):
        pass

    def close(self):
        self.closed = True


class Config:
    def get(self):
        return {"endpoints": [{"id": "office", "name": "Office", "enabled": True, "input": "System default",
                               "output": "Fake speaker"}], "tts": {"voice": "bm_george", "speed": 1.0}}


def make_engine():
    with mock.patch.object(audio.AudioEngine, "_watchdog", lambda self: None):  # the test drives the checks itself
        return audio.AudioEngine(Config(), lambda channel, event: None)


class SpeechStartTest(unittest.TestCase):
    def setUp(self):
        FakeStream.opened = []
        patches = [mock.patch.object(audio.AudioEngine, "_resolve", lambda self, name, key: None),
                   mock.patch.object(sd, "OutputStream", FakeStream),
                   mock.patch.object(sd, "_terminate", lambda: None),
                   mock.patch.object(sd, "_initialize", lambda: None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.eng = make_engine()

    def test_idle_check_during_a_job_s_first_write_keeps_the_new_stream(self):
        """The previous job wrote long ago (stale out_last). The watchdog's check runs while the new job opens its stream
        and writes its first block. The stream must stay open, so the job's audio is not cut and restarted."""
        block = np.zeros(audio.OUT_BLOCK, np.float32)
        sink = self.eng.out_sink()
        self.eng._output("Fake speaker").last = time.monotonic() - 3600  # idle since the last job
        now = time.monotonic()  # the watchdog read the clock before it reached the lock

        checker = threading.Thread(target=self.eng._check_outputs, args=(now,))

        def check_while_writing():
            checker.start()
            time.sleep(0.2)  # the check gets to the lock and waits for this write to finish

        FakeStream.on_write = check_while_writing
        try:
            sink.write(block)  # the job's first write: opens the stream, and the check runs during it
        finally:
            FakeStream.on_write = None

        checker.join(5)
        self.assertFalse(checker.is_alive())
        stream = FakeStream.opened[0]
        self.assertFalse(stream.closed, "the idle check closed the stream the job had just opened")
        self.assertIs(self.eng._output("Fake speaker").stream, stream)
        self.assertEqual(len(FakeStream.opened), 1, "the stream was reopened mid-job")

    def test_idle_check_still_closes_a_stream_that_has_been_idle(self):
        block = np.zeros(audio.OUT_BLOCK, np.float32)
        sink = self.eng.out_sink()
        sink.write(block)
        stream = FakeStream.opened[0]
        self.eng._check_outputs(time.monotonic() + 10)  # 10 s on, the stream has been silent for that long
        self.assertTrue(stream.closed)
        self.assertIsNone(self.eng._output("Fake speaker").stream)


if __name__ == "__main__":
    unittest.main()
