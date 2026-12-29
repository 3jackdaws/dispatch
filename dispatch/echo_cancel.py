"""Echo cancellation: what Dispatch plays on an endpoint's speaker, taken out of what the endpoint's microphone hears.

An endpoint's echo_cancel setting turns it on. (echo.py is something else: it finds Dispatch's words in a transcript, and
goes on working behind this.) WebRTC's canceller does the work, through the livekit package. It needs the sound that was
played (the reference) along with the microphone's, lined up in time: it copes with an echo that comes about 10 to 430 ms
after its reference, and not at all with one that comes before it (measured on recordings of the office).

  Played     what plays on one output device, on a timeline of 16 kHz samples counted on time.monotonic(). Each stream on
             the device (speech, a chime) has a Track, which says when its samples will be heard. Silence in between.
  Canceller  one microphone's: takes its blocks from PortAudio's callback, and hands them on cleaned from a thread of its own.

The play time of a sample is worked out from what the stream still has buffered (play_time), and doesn't have the delay
that a Bluetooth speaker adds without saying so (about 170 ms on the office's). That one is left to the canceller, which
follows it. LEAD_SEC is the margin for play times that come out too late: the reference is read that much ahead.

If the package is missing or the canceller fails, the microphone's audio is passed on as it is and the state says so.
"""
import math
import queue
import threading
import time
from collections import deque

import numpy as np

from .log import get

log = get("echo_cancel")

SR = 16000
FRAME = SR // 100  # the canceller takes 10 ms at a time
LEAD_SEC = 0.05
SLIP_SEC = 0.04  # a clock this far off is lined up again; under it, it is the jitter of the devices' buffers
SLIP_WRITES = 5  # ... for this many writes in a row: one late reading of the clock is not a gap in the sound
SETTLE_SEC = 0.004  # the microphone's clock is put right from this on while nothing plays, when it disturbs nothing
GAP_SEC = 0.1  # a microphone that was away this long was reopened: the canceller starts afresh
KEEP_SEC = 5.0  # what was played is kept this long
BEHIND = 60  # blocks waiting: more are dropped, as the pipeline's queue does
MIN_LOG_SEC = 1.0  # what was taken out is logged after sound at least this long
TAPS = 16  # the resampler's filter: this many zero crossings to each side (about 1 ms)


class Resampler:
    """Any rate to 16 kHz, a chunk at a time, with nothing lost or doubled at the seams. It is only about 1 ms behind its
    input, and its output isn't shifted: output sample n is the input at n / 16000 s."""

    def __init__(self, rate):
        g = math.gcd(int(rate), SR)
        self.up, self.down = SR // g, int(rate) // g  # output sample n is at input sample n * down / up
        cut = 0.9 * min(1.0, SR / rate)  # of the input's Nyquist frequency
        self.half = math.ceil(TAPS / cut)
        at = np.arange(1 - self.half, self.half + 1) - (np.arange(self.up) / self.up)[:, None]
        table = np.sinc(at * cut) * np.cos(np.pi / 2 * np.clip(at / self.half, -1, 1)) ** 2
        self.table = (table / table.sum(axis=1, keepdims=True)).astype(np.float32)
        self.tail = np.zeros(self.half, np.float32)  # the input still needed
        self.first = -self.half  # the input sample tail starts at
        self.n = 0  # output samples made

    def feed(self, samples):
        x = np.concatenate([self.tail, np.asarray(samples, np.float32).reshape(-1)])
        end = self.first + x.size - self.half  # an output needs `half` input samples after its place
        count = max(0, math.ceil(end * self.up / self.down) - self.n)
        k = (self.n + np.arange(count)) * self.down
        base, phase = k // self.up, k % self.up
        out = np.einsum("ij,ij->i", x[(base - self.first)[:, None] + np.arange(1 - self.half, self.half + 1)],
                        self.table[phase])
        self.n += count
        keep = max(0, (self.n * self.down) // self.up + 1 - self.half - self.first)
        self.tail, self.first = x[keep:].copy(), self.first + keep
        return out


class Track:
    """One output stream's part of what plays on a device. write() before each write to the stream."""

    def __init__(self, played, rate):
        self.played, self.rate = played, rate
        self.next = None  # when the next sample is heard, if the stream goes on without a gap
        self.off = 0  # writes in a row that said otherwise

    def write(self, samples, at):
        """samples are heard from `at` on (time.monotonic()). Written on without a gap, they follow the last ones to the
        sample, whatever the small differences in `at`."""
        self.off = self.off + 1 if self.next is not None and abs(at - self.next) > SLIP_SEC else 0
        if self.next is None or self.off >= SLIP_WRITES:
            self.next, self.off = at, 0
            self.start, self.resampler = round(at * SR), Resampler(self.rate)
        first = self.start + self.resampler.n
        self.played.add(self, first, self.resampler.feed(samples))
        self.next += np.size(samples) / self.rate

    def cut(self, now=None):
        """The stream was aborted: what it hadn't played by now is never heard."""
        self.played.cut(self, round((time.monotonic() if now is None else now) * SR))
        self.next = None


class Played:
    """What is heard from one output device: samples at 16 kHz, numbered from the start of time.monotonic()."""

    def __init__(self):
        self.lock = threading.Lock()  # never held for longer than a copy, and never by PortAudio's callback
        self.parts = deque()  # [track, number of the first sample, samples]

    def track(self, rate):
        return Track(self, rate)

    def add(self, track, first, samples):
        with self.lock:
            old = first - int(KEEP_SEC * SR)
            while self.parts and self.parts[0][1] + self.parts[0][2].size < old:
                self.parts.popleft()
            if samples.size:
                self.parts.append([track, first, samples])

    def cut(self, track, at):
        with self.lock:
            for part in self.parts:
                if part[0] is track:
                    part[2] = part[2][:max(0, at - part[1])]

    def read(self, first, count):
        """count samples from number first on: what the streams play then, added up, and silence where none does."""
        out = np.zeros(count, np.float32)
        with self.lock:
            for _, at, samples in self.parts:
                a, b = max(first, at), min(first + count, at + samples.size)
                if a < b:
                    out[a - first:b - first] += samples[a - at:b - at]
        return out


def play_time(stream, rate):
    """When (time.monotonic()) the next sample written to a sounddevice output stream is heard. PortAudio's latency for a
    stream that is written to counts its whole buffer, so what is free of it is taken off (a new stream's is full, of silence)."""
    return time.monotonic() + stream.latency - stream.write_available / rate


def captured(when, frames):
    """When (time.monotonic()) the first sample of a microphone block was recorded, from its callback's time info."""
    now, length = time.monotonic(), frames / SR
    try:
        age = when.currentTime - when.inputBufferAdcTime
    except AttributeError:
        age = length
    return now - (age if length <= age < length + 1.0 else length)


def webrtc():
    """WebRTC's canceller: a function that takes 10 ms of the reference and of the microphone (int16) and cleans the
    second in place."""
    from livekit import rtc
    apm = rtc.AudioProcessingModule(echo_cancellation=True, noise_suppression=False, high_pass_filter=False,
                                    auto_gain_control=False)

    def frame(samples):
        return rtc.AudioFrame(bytearray(samples.tobytes()), SR, 1, FRAME)

    def clean(ref, mic):
        apm.process_reverse_stream(frame(ref))
        apm.set_stream_delay_ms(0)  # it finds the delay itself: a hint made no difference
        out = frame(mic)
        apm.process_stream(out)
        mic[:] = np.frombuffer(out.data, np.int16)
    return clean


def _int16(x):
    return (np.clip(x, -1.0, 1.0) * 32767).astype(np.int16)


def _db(energy, count):
    return 10 * math.log10(energy / max(1, count) + 1e-12)


class Canceller:
    """Takes a microphone's blocks (put, from PortAudio's callback) and gives them on, cleaned, in the same order (give).
    make: what builds the canceller itself (webrtc)."""

    def __init__(self, name, played, give, make=webrtc):
        self.name, self.played, self.give, self.make = name, played, give, make
        self.state = {"state": "starting", "message": "starting"}
        self.blocks = queue.SimpleQueue()  # (block, when it was recorded); None: stop
        self.lock = threading.Lock()  # between put and the end of the thread, so no block is left behind
        self.done = False
        self.clean = None
        self.next = None  # the number (as in Played) of the reference's next sample
        self.stale = False  # the speaker changed: start afresh
        self.drift = 0.0  # how far the microphone's clock is from it, smoothed
        self.quiet = True  # nothing was playing in the last block
        self.heard = [0.0, 0.0, 0]  # energy before and after, and samples, while something plays: for the log
        threading.Thread(target=self._run, name=f"echo-cancel-{name}", daemon=True).start()

    def put(self, block, at):
        """A block, recorded from `at` on. False once this has stopped: the block is the caller's again."""
        with self.lock:
            if self.done:
                return False
            if self.blocks.qsize() < BEHIND:
                self.blocks.put((block, at))
            return True

    def stop(self):
        """Hand on what is waiting, then end."""
        self.blocks.put(None)

    def listen_to(self, played):
        """The speaker changed: another device's sound from now on, and nothing learnt about the last one is of use."""
        if played is not self.played:
            self.played, self.stale = played, True

    def _run(self):
        self._start()
        stopping = False
        while True:
            if stopping:
                with self.lock:
                    if self.blocks.empty():
                        self.done = True
                        return
            item = self.blocks.get()
            if item is None:
                stopping = True
                continue
            block, at = item
            if not stopping and self.clean is not None:
                # what is heard up to LEAD_SEC after the block has been written by then, however short the speaker's buffer
                time.sleep(min(LEAD_SEC, max(0.0, at + block.size / SR + LEAD_SEC - time.monotonic())))
                block = self.process(block, at)
            self.give(block)

    def _start(self):
        try:
            self.clean = self.make()
            self.state = {"state": "on", "message": "on"}
        except Exception as e:  # noqa: BLE001 -- a missing package, or a library that doesn't load
            self._failed("not available", e)

    def _failed(self, what, error):
        self.clean = None
        self.state = {"state": "error", "message": f"{what}, the microphone is used as it is ({error})"}
        log.error("echo cancellation for %s: %s: %r", self.name, what, error)

    def process(self, block, at):
        """A block, recorded from `at` on, without the echo of what was played. The block itself if that fails."""
        try:
            ref = self._reference(at, block.size)
            mic, far = _int16(block), _int16(ref)
            for i in range(0, block.size - FRAME + 1, FRAME):
                self.clean(far[i:i + FRAME], mic[i:i + FRAME])
            if not block.any():  # digital silence is a sign of trouble with the microphone: it stays what it is
                return block
            out = mic.astype(np.float32) / 32767
            self._account(ref, block, out)
            return out
        except Exception as e:  # noqa: BLE001 -- the microphone matters more
            self._failed("failed", e)
            return block

    def _reference(self, at, count):
        """What was heard from the speaker while the block was recorded, LEAD_SEC ahead. Block follows block without a seam;
        the clock is only set again after a gap, when it is far off, or while nothing plays."""
        want = round((at + LEAD_SEC) * SR)
        off = want - (want if self.next is None else self.next)
        if self.stale or abs(off) > GAP_SEC * SR:
            log.info("echo cancellation for %s: starting afresh (%s)", self.name,
                     "another speaker" if self.stale else f"a gap of {off / SR:.2f} s")
            self.stale, self.clean = False, self.make()
            self.next, self.drift = want, 0.0
        elif self.next is None:
            self.next = want
        elif abs(off) > SLIP_SEC * SR:
            self.next, self.drift = want, 0.0
        else:
            self.drift += 0.2 * (off - self.drift)
            if self.quiet and abs(self.drift) > SETTLE_SEC * SR:
                self.next, self.drift = self.next + round(self.drift), 0.0
        ref = self.played.read(self.next, count)
        self.next += count
        self.quiet = not ref.any()
        return ref

    def _account(self, ref, before, after):
        """Log how much quieter the microphone was while something played, once it is over (someone talking counts in both)."""
        if ref.any():
            self.heard[0] += float(np.square(before).sum())
            self.heard[1] += float(np.square(after).sum())
            self.heard[2] += before.size
        elif self.heard[2]:
            b, a, n = self.heard
            self.heard = [0.0, 0.0, 0]
            if n >= MIN_LOG_SEC * SR:
                log.info("echo cancellation for %s: %.1f s of sound, microphone %.1f dB before and %.1f dB after", self.name,
                         n / SR, _db(b, n), _db(a, n))
