"""Echo cancellation (echo_cancel.py) through the audio engine's own code: a simulated speaker, room and microphone stand in
for PortAudio, on a clock of their own, with made-up speech. No audio device is opened and nothing is played."""
import os
import queue
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

from dispatch import audio, devices, echo_cancel, endpoints, status
from dispatch.config import Config
from dispatch.echo_cancel import SR, Canceller, Played, Resampler
from dispatch.web import create_app

from test_endpoints import api_service, office

OUT_SR = 24000
MIC, SPEAKER = "Desk mic", "Bluetooth speaker"


def speech(seconds, rate=OUT_SR, pitch=120, seed=1, level=0.1):
    """Something like speech: a gliding voice of many harmonics and some breath, in syllables."""
    rng, t = np.random.default_rng(seed), np.arange(int(seconds * rate)) / rate
    knots = np.arange(0, seconds + 0.3, 0.2)
    f0 = pitch * np.interp(t, knots, rng.uniform(0.8, 1.25, knots.size))
    phase = 2 * np.pi * np.cumsum(f0) / rate
    x = sum(np.interp(t, knots, rng.uniform(0, 1, knots.size)) * np.sin(k * phase) / k ** 0.7 for k in range(1, 24))
    x = x + 0.6 * rng.standard_normal(t.size)
    x = x * np.interp(t, knots, rng.choice([0.05, 0.5, 1.0], knots.size))
    return (x * level / np.sqrt(np.mean(x ** 2))).astype(np.float32)


def likeness(a, b):
    """How alike two recordings' spectra are over time, whatever their phases: 1 is the same."""
    def spectrum(x):
        frames = x[:len(x) // 640 * 640].reshape(-1, 640) * np.hanning(640)
        return np.abs(np.fft.rfft(frames))
    n = min(len(a), len(b))
    return float(np.corrcoef(spectrum(a[:n]).ravel(), spectrum(b[:n]).ravel())[0, 1])


def db(x):
    return 10 * np.log10(np.mean(np.square(x)) + 1e-12)


class Room:
    """The time, and what is in the air: a speaker plays into it, and a microphone records it. delay: what the speaker adds
    without saying so. drift: how much faster its clock runs than the microphone's."""

    def __init__(self, delay=0.17, drift=0.0, seconds=80):
        self.now, self.start, self.delay, self.drift = 1000.0, 1000.0, delay, drift
        self.air = np.zeros(int(seconds * SR))
        rng = np.random.default_rng(3)
        self.echo_path = np.concatenate([[0.3], 0.12 * rng.standard_normal(500) * np.exp(-np.arange(500) / 90)])
        self.noise = 0.0006 * rng.standard_normal(self.air.size)
        self.talk = np.zeros(self.air.size)  # someone in the room
        self.mic_stream, self.mic_at = None, None
        self.outs = []

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def sleep(self, seconds):
        """The canceller waits for the speaker's side, which is always ahead here. Another test's engine may still have its
        watchdog running, on this module's clock: it sleeps as ever."""
        if not threading.current_thread().name.startswith("echo-cancel"):
            time.sleep(seconds)

    def index(self, t):
        return int(round((t - self.start) * SR))

    def played(self, samples, at):
        """samples (24 kHz) come out of the speaker, from `at` on by its own account."""
        out = np.interp(np.arange(int(samples.size * SR / OUT_SR / (1 + self.drift))) * OUT_SR * (1 + self.drift) / SR,
                        np.arange(samples.size), samples)
        i, heard = self.index(at + self.delay), np.convolve(out, self.echo_path)
        self.air[i:i + heard.size] += heard

    def advance(self, seconds):
        """Time goes by. The microphone calls back every 160 ms, a little after the last sample of the block."""
        end = self.now + seconds
        while self.mic_stream is not None and self.mic_at + 0.16 + 0.012 <= end:
            self.now = max(self.now, self.mic_at + 0.16 + 0.012)
            at, self.mic_at = self.mic_at, self.mic_at + 0.16
            for out in self.outs:
                out.flush()
            i = self.index(at)
            block = (self.air + self.noise + self.talk)[i:i + audio.IN_BLOCK].astype(np.float32)
            self.block_at = at
            jitter = 0.004 * np.sin(at * 7)
            self.mic_stream.callback(block.reshape(-1, 1), audio.IN_BLOCK,
                                     SimpleNamespace(currentTime=self.now, inputBufferAdcTime=at + jitter), None)
        self.now = end


class Out:
    """sounddevice.OutputStream, as PortAudio does blocking writes on macOS: a buffer that starts full of silence, which
    the device empties 10 ms at a time."""
    RING, HARDWARE, STEP = 0.2, 0.02, 0.01

    def __init__(self, room, **kw):
        self.room, self.latency, self.active = room, self.RING + self.HARDWARE, True
        self.waiting = np.zeros(int(self.RING * OUT_SR), np.float32)
        self.ends = room.now + self.RING  # when the buffer runs dry
        self.unheard = []  # (samples, when they come out), not in the air yet
        room.outs.append(self)

    def start(self):
        pass

    @property
    def write_available(self):
        left = max(0.0, self.ends - self.room.now)
        left = np.ceil(left / self.STEP - 1e-6) * self.STEP  # emptied a device buffer at a time
        return int(max(0.0, self.RING - left) * OUT_SR)

    def write(self, data):
        data = np.asarray(data).reshape(-1)
        length = data.size / OUT_SR / (1 + self.room.drift)
        wait = self.ends + length - self.RING - self.room.now
        begins = max(self.ends, self.room.now)
        self.unheard.append((data.copy(), begins + self.HARDWARE))
        self.ends = begins + length
        if wait > 0:
            self.room.advance(wait)
        return False

    def flush(self, everything=False):
        """Into the air: what has come out by now."""
        while self.unheard and (everything or self.unheard[0][1] <= self.room.now):
            self.room.played(*self.unheard.pop(0))

    def abort(self):
        self.flush()
        self.unheard.clear()  # never heard
        self.active = False

    def stop(self):
        if self.active and self.ends > self.room.now:
            self.room.advance(self.ends - self.room.now)
        self.flush(everything=True)
        self.active = False

    def close(self):
        if self in self.room.outs:
            self.room.outs.remove(self)


class In:
    def __init__(self, room, callback=None, **kw):
        self.room, self.callback, self.active = room, callback, True

    def start(self):
        self.room.mic_stream, self.room.mic_at = self, self.room.now

    def stop(self):
        self.active, self.room.mic_stream = False, None

    def close(self):
        pass


class Rig(unittest.TestCase):
    """The engine with an endpoint on the simulated devices, whose passes are made by hand."""

    def rig(self, eps, **room):
        self.room = Room(**room)
        for p in (mock.patch.object(audio, "time", self.room), mock.patch.object(echo_cancel, "time", self.room),
                  mock.patch.object(audio.AudioEngine, "_watchdog", lambda self: None),
                  mock.patch.object(audio.AudioEngine, "_resolve", lambda self, name, key: 1),
                  mock.patch.object(audio.AudioEngine, "_reinit_if_changed", lambda self: None),
                  mock.patch.object(audio.sd, "InputStream", lambda **k: In(self.room, **k)),
                  mock.patch.object(audio.sd, "OutputStream", lambda **k: Out(self.room, **k)),
                  mock.patch.object(devices, "devices", lambda: [SimpleNamespace(id=7, uid="m", name=MIC, inputs=True, outputs=False)]),
                  mock.patch.object(devices, "find", lambda name, want: SimpleNamespace(id=7))):
            p.start()
            self.addCleanup(p.stop)
        self.cfg = Config(os.path.join(tempfile.mkdtemp(), "c.json"))
        self.cfg.update({"endpoints": eps})
        self.eng = audio.AudioEngine(self.cfg, lambda *a: None)
        self.addCleanup(lambda: [m.cancel_echo(None) for m in self.eng.mics.values()])
        self.got = {ep["id"]: [] for ep in eps}
        for ep in eps:
            self.eng.mic(ep["id"]).set_want_input(True)
        self.tick()
        whole = audio.InputChannel.callback

        def collect(ch, *a):  # as the pipelines would: a block read for each one that came in
            whole(ch, *a)
            for mic in ch.mics:
                block = mic.blocks.get(timeout=10)
                self.got[mic.endpoint].append((self.room.block_at, block))
        p = mock.patch.object(audio.InputChannel, "callback", collect)
        p.start()
        self.addCleanup(p.stop)
        for ch in self.eng.inputs.values():
            ch.stream.callback = ch.callback

    def tick(self):
        self.eng._check_inputs(self.room.now)
        self.eng._check_cancellers()
        self.eng._check_outputs(self.room.now)
        for mic in self.eng.mics.values():
            until = time.time() + 10
            while mic.canceller is not None and mic.canceller.state["state"] == "starting" and time.time() < until:
                time.sleep(0.005)

    def say(self, samples, sink=None):
        """As tts.TTS writes it: 10 ms at a time."""
        sink = sink or self.eng.out_sink(SPEAKER)
        for i in range(0, samples.size, 240):
            sink.write(samples[i:i + 240])
        return sink

    def heard(self, eid, start, end):
        """What the endpoint's pipeline got between two times: the samples recorded then."""
        parts = [(at, b) for at, b in self.got[eid] if start - 0.16 < at < end]
        skip = round((start - parts[0][0]) * SR)
        return np.concatenate([b for _, b in parts])[max(0, skip):][:round((end - start) * SR)]

    def raw(self, start, end):
        i = self.room.index(start)
        return (self.room.air + self.room.noise + self.room.talk)[i:i + int((end - start) * SR)]

    def reduction(self, eid, start, end):
        return db(self.raw(start, end)) - db(self.heard(eid, start, end))


def desk(**over):
    return office(**{"id": "desk", "name": "Desk", "input": MIC, "output": SPEAKER, "echo_cancel": True, **over})


class LivePath(Rig):
    def test_speech_is_taken_out_through_a_delay_drift_a_cut_and_a_reopen(self):
        self.rig([desk()], delay=0.17, drift=0.0002)  # a fifth of a second a quarter of an hour: worse than real ones
        t0 = self.room.now
        sink = self.say(speech(12))
        self.assertGreater(self.reduction("desk", t0 + 3, t0 + 12), 12)

        # a stop: what is in the speaker's buffer is never heard, and the next reply is a new stream
        self.say(speech(1.05, seed=2), sink)
        stopped = self.room.now
        sink.cut()
        self.room.advance(1.0)
        track_ends = self.eng.played[SPEAKER].read(round((stopped + 0.02) * SR), SR)
        self.assertFalse(track_ends.any(), "the reference goes on after the stop")
        t1 = self.room.now
        self.say(speech(6, seed=3))
        self.assertGreater(self.reduction("desk", t1 + 1.5, t1 + 6), 12)

        # the microphone goes away and comes back, and the speaker's delay is another one, as after a reconnection
        ch = self.eng.inputs[MIC]
        self.room.advance(2.5)
        ch.close("test")
        self.room.advance(3.0)
        self.room.delay = 0.21
        with self.assertLogs("dispatch.echo_cancel", "INFO") as logs:
            self.tick()
            self.assertIsNotNone(ch.stream)
            t2 = self.room.now
            self.say(speech(8, seed=4))
        self.assertTrue(any("starting afresh" in line for line in logs.output), logs.output)
        self.assertGreater(self.reduction("desk", t2 + 3, t2 + 8), 12)

    def test_no_block_is_lost_or_out_of_place(self):
        self.rig([desk()])
        self.room.talk[:] = speech(80, SR, pitch=200, seed=9, level=0.05)
        self.room.advance(4.0)
        out, raw = self.heard("desk", self.room.start, self.room.now + 1), self.raw(self.room.start, self.room.now)
        self.assertEqual(out.size, audio.IN_BLOCK * len(self.got["desk"]))
        n = 2 ** 17
        lag = int(np.fft.irfft(np.fft.rfft(out, n) * np.conj(np.fft.rfft(raw[:out.size], n))).argmax())
        self.assertLess(lag, SR // 50, "the canceller itself holds the audio back a few ms")
        self.assertAlmostEqual(db(out), db(raw[:out.size]), delta=1.5)

    def test_someone_talking_over_a_reply_is_still_heard(self):
        self.rig([desk()])
        self.say(speech(5))
        t = self.room.now
        i, voice = self.room.index(t), speech(4, SR, pitch=210, seed=7)  # a little louder than the echo
        self.room.talk[i:i + voice.size] = voice
        self.say(speech(4, seed=5))
        got, raw = self.heard("desk", t, t + 4), self.raw(t, t + 4)
        echo = raw - voice[:raw.size]
        self.assertGreater(likeness(raw, echo), 0.4)
        self.assertLess(likeness(got, echo), 0.1)
        self.assertGreater(likeness(got, voice), 0.6)  # it costs the voice something too
        self.assertAlmostEqual(db(got), db(voice), delta=5)

    def test_endpoints_on_one_microphone_each_have_their_own(self):
        self.rig([desk(), desk(id="raw", name="Raw", echo_cancel=False)])
        t = self.room.now
        self.say(speech(6))
        self.assertEqual(len(self.room.outs), 1)
        self.assertGreater(self.reduction("desk", t + 2, t + 6), 12)
        first = self.got["raw"][0][1]
        i = self.room.index(t)
        np.testing.assert_array_equal(first, (self.room.air + self.room.noise)[i:i + first.size].astype(np.float32))
        self.assertIsNone(self.eng.mic("raw").canceller)

    def test_only_the_endpoints_own_speaker_counts(self):
        self.rig([desk(output="Another speaker")])
        self.say(speech(1))
        self.assertIsNone(self.eng.outputs[SPEAKER].track)
        self.assertEqual(set(self.eng.played), {"Another speaker"})

    def test_a_chime_is_in_the_reference_too(self):
        self.rig([desk()])
        import soundfile as sf
        path = os.path.join(tempfile.mkdtemp(), "tone.wav")
        sf.write(path, speech(0.5), OUT_SR)
        t = self.room.now
        with mock.patch.object(devices, "is_bluetooth", return_value=False):
            self.eng._play_file(path, SPEAKER, t)
        ref = self.eng.played[SPEAKER].read(round(t * SR), SR)
        self.assertAlmostEqual(np.flatnonzero(np.abs(ref) > 1e-4)[0] / SR, Out.RING + Out.HARDWARE, delta=0.02)
        self.assertAlmostEqual(np.count_nonzero(np.abs(ref) > 1e-4) / SR, 0.5, delta=0.05)


class Switching(Rig):
    def test_it_goes_on_and_off_with_the_setting_and_the_microphone_stays_open(self):
        self.rig([desk(echo_cancel=False)])
        mic, stream = self.eng.mic("desk"), self.eng.inputs[MIC].stream
        self.assertIsNone(mic.canceller)
        self.assertEqual(self.eng.played, {})
        self.cfg.update({"endpoints": [desk()]})
        self.tick()
        self.assertEqual(self.eng.status()["endpoints"][0]["echo"]["state"], "on")
        self.room.advance(1.0)
        self.cfg.update({"endpoints": [desk(echo_cancel=False)]})
        self.tick()
        until = time.time() + 5
        while not mic.canceller.done and time.time() < until:
            time.sleep(0.005)
        self.room.advance(1.0)
        self.tick()
        self.assertIsNone(mic.canceller)
        self.assertEqual(self.eng.status()["endpoints"][0]["echo"]["state"], "off")
        self.assertIs(self.eng.inputs[MIC].stream, stream)
        self.assertEqual(len(self.got["desk"]), int((self.room.now - self.room.start - 0.012) / 0.16))

    def test_off_a_block_is_handed_on_untouched(self):
        self.rig([desk(echo_cancel=False)])
        mic, block = audio.Mic("x"), np.ones(audio.IN_BLOCK, np.float32)
        mic.push(block)
        self.assertIs(mic.read(timeout=0), block)

    def test_the_level_is_the_raw_audios(self):
        self.rig([desk()])
        self.say(speech(4))
        raw = self.raw(self.room.mic_at - 0.16, self.room.mic_at)
        self.assertAlmostEqual(self.eng.mic("desk").level["rms"], float(np.sqrt(np.mean(raw ** 2))), places=4)


class Trouble(unittest.TestCase):
    def run_one(self, make, block):
        got = queue.Queue()
        c = Canceller("desk", Played(), got.put, make=make)
        self.addCleanup(c.stop)
        c.put(block, time.monotonic() - 1)
        return c, got.get(timeout=5)

    def test_without_the_package_the_audio_is_passed_on_and_the_state_says_so(self):
        def missing():
            raise ImportError("No module named 'livekit'")
        block = np.ones(audio.IN_BLOCK, np.float32)
        with self.assertLogs("dispatch.echo_cancel", "ERROR"):
            c, out = self.run_one(missing, block)
        self.assertIs(out, block)
        self.assertEqual(c.state["state"], "error")
        self.assertIn("livekit", c.state["message"])

    def test_a_canceller_that_fails_on_the_way_too(self):
        def broken():
            def clean(ref, mic):
                raise RuntimeError("boom")
            return clean
        block = np.ones(audio.IN_BLOCK, np.float32)
        with self.assertLogs("dispatch.echo_cancel", "ERROR"):
            c, out = self.run_one(broken, block)
        self.assertIs(out, block)
        self.assertEqual(c.state["state"], "error")

    def test_digital_silence_stays_exactly_that(self):
        def hiss():
            def clean(ref, mic):
                mic[:] = 3
            return clean
        _, out = self.run_one(hiss, np.zeros(audio.IN_BLOCK, np.float32))
        self.assertFalse(out.any())

    def test_stopping_hands_on_what_is_waiting_and_then_refuses(self):
        got, go = queue.Queue(), threading.Event()
        c = Canceller("desk", Played(), got.put, make=lambda: go.wait(5) and (lambda ref, mic: None))
        blocks = [np.full(audio.IN_BLOCK, i / 10, np.float32) for i in range(1, 4)]
        for b in blocks:
            self.assertTrue(c.put(b, time.monotonic()))
        c.stop()
        go.set()
        self.assertEqual([round(float(got.get(timeout=5)[0]), 2) for _ in blocks], [0.1, 0.2, 0.3])
        until = time.time() + 5
        while not c.done and time.time() < until:
            time.sleep(0.005)
        self.assertFalse(c.put(blocks[0], time.monotonic()))

    def test_the_status_page_warns(self):
        echo = {"state": "error", "message": "not available, the microphone is used as it is (x)"}
        svc = SimpleNamespace(
            audio=SimpleNamespace(status=lambda: {"endpoints": [{"id": "desk", "input": {}, "output": {}, "echo": echo}]}),
            config=SimpleNamespace(get=lambda: {"endpoints": [desk()]}), pipe_trouble=lambda eid: None)
        it = status.endpoint_checks(svc)[0]
        self.assertEqual(it["status"], status.WARN)
        self.assertIn("echo cancellation: not available", it["detail"])


class Resampling(unittest.TestCase):
    def test_chunks_make_the_same_as_the_whole_and_a_tone_stays_a_tone(self):
        for rate in (24000, 44100, 48000, 16000, 8000):
            with self.subTest(rate=rate):
                x = np.sin(2 * np.pi * 1000 * np.arange(rate) / rate).astype(np.float32)
                whole = Resampler(rate).feed(x)
                r, parts, i = Resampler(rate), [], 0
                for size in [1, 7, 240, 33, 1000] * 100:
                    parts.append(r.feed(x[i:i + size]))
                    i += size
                np.testing.assert_allclose(np.concatenate(parts), whole[:sum(p.size for p in parts)], atol=1e-5)
                self.assertGreater(whole.size, SR - SR // 200)
                want = np.sin(2 * np.pi * 1000 * np.arange(whole.size) / SR)
                self.assertLess(np.abs(whole - want)[100:].max(), 0.01)

    def test_what_16_khz_cannot_hold_is_filtered_out(self):
        x = np.sin(2 * np.pi * 10500 * np.arange(24000) / 24000)
        self.assertLess(db(Resampler(24000).feed(x)[100:]), -50)


class TheSetting(unittest.TestCase):
    def test_it_is_off_until_turned_on_and_never_on_for_a_phone(self):
        self.assertIs(endpoints.normalise({"name": "Den"})["echo_cancel"], False)
        self.assertIs(endpoints.normalise({"name": "Den", "echo_cancel": True})["echo_cancel"], True)
        self.assertIs(endpoints.normalise({"name": "Phone", "kind": "web", "echo_cancel": True})["echo_cancel"], False)

    def test_it_is_saved_through_the_api(self):
        svc = api_service()
        client = TestClient(create_app(svc))
        r = client.post("/v1/endpoints/office", json={"echo_cancel": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIs(Config(svc.config.path).get()["endpoints"][0]["echo_cancel"], True)
        self.assertIn("echo", client.get("/v1/endpoints").json()["endpoints"][0]["state"])
        client.post("/v1/endpoints", json={"name": "Phone", "kind": "web"})
        self.assertEqual(client.post("/v1/endpoints/phone", json={"echo_cancel": True}).status_code, 400)
        r = client.post("/v1/endpoints", json={"name": "Den", "echo_cancel": True})
        self.assertIs(r.json()["endpoints"][2]["echo_cancel"], True)


if __name__ == "__main__":
    unittest.main()
