"""The audio engine's safety net for a microphone that goes quiet without an error (audio.py): a stream that delivers
nothing but exact zeros, or stops calling back, is closed and reopened, its reopens are kept for the Status tab, and the
watchdog hears when it keeps happening. A fake stream and engine stand in for PortAudio: no audio device is opened.
"""
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

from dispatch import audio, status, watchdog
from dispatch.audio import InputChannel

ZEROS = np.zeros(audio.IN_BLOCK, np.float32)
NOISE = np.full(audio.IN_BLOCK, 0.0006, np.float32)  # a real mic's floor: small, never exactly 0.0


class FakeStream:
    active = True

    def stop(self):
        pass

    def close(self):
        pass


class Engine:
    def __init__(self):
        self.pa = threading.RLock()
        self.input_file = None
        self.events = []

    def emit(self, channel, ev):
        self.events.append((channel, ev))


def opened(t=0.0):
    """An InputChannel with an open (fake) stream on a named device, as open() leaves it at time t."""
    ch = InputChannel(Engine(), "EMEET OfficeCore M0 Plus")
    ch.stream, ch.dev_name, ch.dev_id, ch.last_cb = FakeStream(), ch.name, 7, t
    return ch


def feed(ch, block, start, seconds):
    """Callbacks every 160 ms from start for seconds, as PortAudio makes them; returns the time after the last."""
    t = start
    while t < start + seconds:
        ch.last_cb = t
        ch.heard(block, t)
        t += audio.IN_BLOCK / audio.IN_SR
    return t


@mock.patch("dispatch.audio.devices.find", lambda name, want: SimpleNamespace(id=7))
class DigitalSilence(unittest.TestCase):
    def test_a_quiet_room_is_not_silence(self):
        ch = opened()
        t = feed(ch, NOISE, 0.0, 10.0)
        ch.check(t)
        self.assertIsNotNone(ch.stream)
        self.assertEqual(list(ch.recoveries), [])

    def test_zeros_for_a_moment_are_left_alone(self):
        ch = opened()
        t = feed(ch, NOISE, 0.0, 1.0)
        t = feed(ch, ZEROS, t, audio.SILENCE_SEC - 0.5)
        ch.check(t)
        self.assertIsNotNone(ch.stream)

    def test_zeros_for_silence_sec_reopen_the_stream_after_a_pause(self):
        ch = opened()
        t = feed(ch, NOISE, 0.0, 1.0)
        t = feed(ch, ZEROS, t, audio.SILENCE_SEC + 0.2)
        ch.check(t)
        self.assertIsNone(ch.stream)
        self.assertEqual(ch.state["state"], "reconnecting")
        self.assertIn("digital silence", ch.state["message"])
        self.assertEqual(len(ch.recoveries), 1)
        self.assertAlmostEqual(ch.retry_at, t + audio.SILENCE_REOPEN_SEC)  # the Bluetooth link is let go first
        self.assertTrue(any(ev.get("event") == "error" and "digital silence" in ev["message"] for _, ev in ch.e.events))
        with mock.patch.object(ch, "open") as op:  # not before the pause
            ch.check(t + 1.0)
            op.assert_not_called()
            ch.check(t + audio.SILENCE_REOPEN_SEC)
            op.assert_called_once()

    def test_a_stream_that_was_silent_from_the_start_is_reopened(self):
        ch = opened()
        t = feed(ch, ZEROS, 0.0, audio.SILENCE_SEC + 0.2)
        ch.check(t)
        self.assertIsNone(ch.stream)

    def test_a_mic_that_stays_silent_is_reopened_less_and_less_often(self):
        ch = opened()
        t, waits = 0.0, []
        for _ in range(5):
            start = t
            while ch.stream is not None:  # zeros at every callback until the check closes it
                t += audio.IN_BLOCK / audio.IN_SR
                ch.last_cb = t
                ch.heard(ZEROS, t)
                ch.check(t)
            waits.append(t - start)
            t = ch.retry_at
            ch.stream, ch.dev_id, ch.last_cb = FakeStream(), 7, t  # reopened, and still nothing but zeros
        self.assertLess(waits[0], audio.SILENCE_SEC + 0.5)
        self.assertGreater(waits[2], waits[1] * 1.8)
        self.assertGreater(waits[4], waits[3] * 1.8)
        self.assertLessEqual(ch.silence_limit, audio.SILENCE_MAX_SEC)

    def test_sound_after_a_reopen_resets_the_wait(self):
        ch = opened()
        t = feed(ch, ZEROS, 0.0, audio.SILENCE_SEC + 0.2)
        ch.check(t)
        ch.silence_limit = audio.SILENCE_SEC * 4  # as after a few reopens that changed nothing
        ch.stream = FakeStream()
        feed(ch, NOISE, t, 0.5)
        self.assertEqual(ch.silence_limit, audio.SILENCE_SEC)
        self.assertIsNone(ch.zero_since)

    def test_open_starts_the_silence_clock_afresh(self):
        ch = opened()
        ch.zero_since = 0.0
        ch.stream = None
        with mock.patch("dispatch.audio.sd.InputStream") as stream, \
                mock.patch.object(ch.e, "_reinit_if_changed", create=True), \
                mock.patch.object(ch.e, "_resolve", create=True, return_value=3), \
                mock.patch("dispatch.audio.devices.default_ids", return_value=(1, 2)):
            ch.e.snap = [SimpleNamespace(name=ch.name, inputs=True, id=7)]
            stream.return_value = FakeStream()
            stream.return_value.start = lambda: None
            ch.open()
        self.assertIsNone(ch.zero_since)


@mock.patch("dispatch.audio.devices.find", lambda name, want: SimpleNamespace(id=7))
class Stalls(unittest.TestCase):
    def test_no_callbacks_reopen_the_stream_at_once_and_count_as_a_recovery(self):
        ch = opened(0.0)
        ch.check(audio.STALL_SEC + 0.5)
        self.assertIsNone(ch.stream)
        self.assertIn("no audio callback", ch.state["message"])
        self.assertEqual(len(ch.recoveries), 1)
        self.assertLessEqual(ch.retry_at, audio.STALL_SEC + 0.5)


class RecoveryStatus(unittest.TestCase):
    def test_none_when_it_never_happened(self):
        self.assertIsNone(opened().recovery_status(100.0))

    def test_counts_the_last_hour_and_flags_a_mic_that_keeps_failing(self):
        ch = opened()
        ch.recoveries.extend([(0.0, "old"), (5000.0, "a"), (5100.0, "b")])
        rec = ch.recovery_status(5200.0)
        self.assertEqual((rec["count"], rec["last_reason"], rec["last_ago"], rec["unstable"]), (2, "b", 100.0, False))
        ch.recoveries.append((5150.0, "c"))
        self.assertTrue(ch.recovery_status(5200.0)["unstable"])
        self.assertFalse(ch.recovery_status(5100.0 + audio.REPEAT_WINDOW_SEC + 60)["unstable"])

    def test_a_channel_that_stops_listening_keeps_its_recoveries(self):
        e = SimpleNamespace(config=SimpleNamespace(get=lambda: {"endpoints": [
            {"id": "kitchen", "enabled": True, "input": "EMEET", "output": "EMEET", "kind": "local"}]}),
            mics={}, inputs={}, stopped={}, pa=threading.RLock(), input_file=None, emit=lambda *a: None)
        e.mic = lambda eid: audio.AudioEngine.mic(e, eid)
        e.drop_mic = lambda eid: audio.AudioEngine.drop_mic(e, eid)
        e.mic("kitchen").set_want_input(True)
        with mock.patch.object(InputChannel, "check"):
            audio.AudioEngine._check_inputs(e, 0.0)
            ch = e.inputs["EMEET"]
            ch.recoveries.append((0.0, "digital silence"))
            e.mic("kitchen").set_want_input(False)
            audio.AudioEngine._check_inputs(e, 1.0)
            self.assertNotIn("EMEET", e.inputs)
            e.mic("kitchen").set_want_input(True)
            audio.AudioEngine._check_inputs(e, 2.0)
        self.assertIs(e.inputs["EMEET"], ch)


def svc_with(recovered):
    inp = {"state": "ok", "message": "listening on EMEET", "selected": "EMEET"}
    if recovered:
        inp["recovered"] = recovered
    audio_status = {"endpoints": [{"id": "kitchen", "input": inp, "output": {"state": "idle", "message": ""}}]}
    return SimpleNamespace(audio=SimpleNamespace(status=lambda: audio_status),
                           config=SimpleNamespace(get=lambda: {"endpoints": [
                               {"id": "kitchen", "name": "Kitchen", "enabled": True, "kind": "local"}]}),
                           pipe_trouble=lambda eid: None), audio_status


class StatusTab(unittest.TestCase):
    def test_a_reopen_is_shown_and_a_mic_that_keeps_failing_is_warn(self):
        svc, _ = svc_with({"count": 1, "last_ago": 30.0, "last_reason": "digital silence (every sample 0.0) for 3.1 s",
                           "unstable": False})
        it = status.endpoint_checks(svc)[0]
        self.assertEqual(it["status"], status.OK)
        self.assertIn("mic reopened 1× in the last hour", it["detail"])
        svc, _ = svc_with({"count": 3, "last_ago": 30.0, "last_reason": "digital silence", "unstable": True})
        it = status.endpoint_checks(svc)[0]
        self.assertEqual(it["status"], status.WARN)
        self.assertIn("keeps failing", it["detail"])

    def test_nothing_extra_without_reopens(self):
        svc, _ = svc_with(None)
        self.assertNotIn("reopened", status.endpoint_checks(svc)[0]["detail"])


class WatchdogHearsIt(unittest.TestCase):
    def test_an_unstable_mic_is_logged_once_and_its_recovery_too(self):
        st = watchdog.JobState()
        _, aud = svc_with({"count": 3, "last_ago": 5.0, "last_reason": "digital silence", "unstable": True})
        logs = []
        self.assertEqual(watchdog.audio_judge(st, {"audio": aud}, 0.0, logs), [])  # the service reopens it itself
        self.assertEqual(len(logs), 1)
        self.assertIn("keeps failing", logs[0][2])
        logs = []
        watchdog.audio_judge(st, {"audio": aud}, 15.0, logs)
        self.assertEqual(logs, [])
        _, aud = svc_with({"count": 3, "last_ago": 900.0, "last_reason": "digital silence", "unstable": False})
        watchdog.audio_judge(st, {"audio": aud}, 30.0, logs)
        self.assertEqual(len(logs), 1)
        self.assertIn("steady again", logs[0][2])


if __name__ == "__main__":
    unittest.main()
