"""The audio engine: the microphones and speakers of the audio endpoints, opened by name and watched.

Each endpoint has a microphone (a Mic) and a speaker. A device is opened once and shared: an input device has one
stream (an InputChannel) that every endpoint on it listens through, and an output device has one stream (an
OutputChannel) that every job for it plays through. An input stream is open while an endpoint on it listens (or its mic
test runs). A watchdog thread checks each every 0.2 s and closes and reopens it when the device goes away or changes ID,
when a callback stalls for 2 s, when the stream stops, when the callback reports errors (3 within 5 s), or when it has
delivered nothing but exact zeros for SILENCE_SEC. Reopening re-initialises PortAudio, which caches the device list, and
then looks the device up by name again. A chosen device that is missing is never replaced by another one: the state says
so and the retries continue until it is back.

Digital silence: a real microphone always has some noise (about 0.0006 RMS here), so a stream whose every sample is 0.0
is not hearing anything. A Bluetooth HFP microphone (the EMEET) does this when macOS restarts its IO under PortAudio
while switching the device from A2DP to HFP: the stream keeps running and calling back, with zeros, and no error. The
stream is closed and opened again after SILENCE_REOPEN_SEC, long enough for the Bluetooth stack to tear the link down
(it does 2 s after the last IO stops), so the reopen brings it up afresh, as a restart of the service did. A mic that is
really muted (its button) is silent too, so a reopen that changes nothing waits twice as long for the next, up to
SILENCE_MAX_SEC. Each reopen for silence or a stall is kept (recoveries) for the Status tab and the watchdog; REPEAT_LIMIT
of them within REPEAT_WINDOW_SEC is a mic that keeps failing (unstable).

Output: a stream is opened for the jobs on a device and closed when it has been idle for 2 s. Chimes play through
sounddevice on the device of the endpoint that heard the wake phrase (never afplay, which follows the system default).

Every PortAudio call happens under `pa` (an RLock), so a re-initialisation never pulls a stream out from under a write.
"""
import collections
import os
import queue
import threading
import time

import numpy as np
import sounddevice as sd

from . import devices
from .devices import SYSTEM_DEFAULT
from .echo_cancel import Canceller, Played, captured, play_time
from .endpoints import is_web
from .log import get

log = get("audio")

IN_SR = 16000
IN_BLOCK = 2560  # 160 ms, what the voice pipeline reads
STALL_SEC = 2.0
STATUS_LIMIT = 3  # callback errors within STATUS_WINDOW_SEC before the input is reopened
STATUS_WINDOW_SEC = 5.0
SILENCE_SEC = 3.0  # nothing but exact zeros this long: the stream is reopened
SILENCE_MAX_SEC = 300.0  # the wait doubles after each reopen that didn't bring sound back, up to this
SILENCE_REOPEN_SEC = 3.0  # closed this long before reopening: the Bluetooth stack drops the link 2 s after the IO stops
RECOVERY_KEEP_SEC = 3600.0  # recoveries are kept (and shown) this long
REPEAT_LIMIT = 3  # recoveries within REPEAT_WINDOW_SEC: the mic keeps failing (unstable)
REPEAT_WINDOW_SEC = 600.0
POLL_SEC = 2.0  # how often the device list is read
IDLE_SEC = 2.0  # an output stream idle this long is closed
SOUNDS_DIR = "/System/Library/Sounds"


class DeviceMissing(Exception):
    pass


class OutputUnavailable(Exception):
    pass


def _list_key(devs):
    return tuple(sorted((d.uid, d.name, d.inputs, d.outputs) for d in devs))


class Mic:
    """One endpoint's microphone: the blocks of its input device while it listens. The voice pipeline reads blocks and
    says whether it wants them (set_want_input); the engine opens the device for that. device is the input device the
    endpoint chose, set by the engine from the settings each pass."""

    def __init__(self, endpoint):
        self.endpoint = endpoint  # the endpoint's id
        self.device = None
        self.blocks = queue.Queue(maxsize=60)
        self.want_input = False  # set by the voice pipeline: listening (not muted, voice enabled)
        self.level_until = 0.0  # the mic test keeps the input open until then
        self.level = {"rms": 0.0, "peak": 0.0, "at": 0.0}
        self.canceller = None  # echo cancellation (echo_cancel.py), while the endpoint has it on

    def read(self, timeout=0.1):
        try:
            return self.blocks.get(timeout=timeout)
        except queue.Empty:
            return None

    def set_want_input(self, wanted):
        self.want_input = bool(wanted)

    def request_level(self, seconds=8.0):
        self.level_until = time.monotonic() + seconds

    def wanted(self, now):
        return self.want_input or now < self.level_until

    def cancel_echo(self, played):
        """Take what plays on the endpoint's speaker (its Played) out of the blocks, or, with None, leave them as they are.
        The engine says so each pass; the audio goes on meanwhile."""
        c = self.canceller
        if c is not None and c.done:
            c = self.canceller = None
        if played is None:
            if c is not None:
                c.stop()
        elif c is None:
            self.canceller = Canceller(self.endpoint, played, self.give)
        else:
            c.listen_to(played)

    def push(self, block, at=None):
        """A block as the microphone gave it, recorded from `at` on. Its level is the raw audio's, whatever becomes of it."""
        rms = float(np.sqrt(np.mean(np.square(block)))) if block.size else 0.0
        self.level = {"rms": rms, "peak": float(np.max(np.abs(block))) if block.size else 0.0, "at": time.monotonic()}
        c = self.canceller
        if c is None or not c.put(block, at or time.monotonic() - block.size / IN_SR):
            self.give(block)

    def give(self, block):
        """A block for the voice pipeline."""
        try:
            self.blocks.put_nowait(block)
        except queue.Full:
            try:
                self.blocks.get_nowait()
            except queue.Empty:
                pass
            self.blocks.put_nowait(block)


class WebMic(Mic):
    """The microphone of a web endpoint (browser.py): there is no device here. The phone's page sends its audio, which
    is fed in as it arrives (feed), and the pipeline reads the 160 ms blocks like any other microphone's. The engine never
    opens a device for it (the watchdog skips web endpoints), so it is open only while the page is sending."""

    remote = True  # the pipeline words its "silent microphone" error for a phone, not for this Mac

    def __init__(self, endpoint):
        super().__init__(endpoint)
        self.rest = np.zeros(0, np.float32)  # the samples after the last whole block, kept for the next feed

    def feed(self, samples):
        """Samples from the page (float32, 16 kHz, mono) in the order they were sent. Whole blocks go to the queue (push),
        and what is left over waits for the next feed, so a POST need not hold a whole number of blocks."""
        arr = np.concatenate([self.rest, samples]) if self.rest.size else samples
        whole = arr.size - arr.size % IN_BLOCK
        for i in range(0, whole, IN_BLOCK):
            self.push(arr[i:i + IN_BLOCK].copy())
        self.rest = arr[whole:].copy()


class InputChannel:
    """One input device's stream, shared by the endpoints that listen on it (the engine sets mics each pass)."""

    def __init__(self, engine, name):
        self.e, self.name = engine, name
        self.mics = []  # the microphones this stream feeds
        self.stream = None  # sounddevice's InputStream, or the stop event of the test input
        self.dev_name = None  # the device the stream is on (the one macOS uses, for System default)
        self.dev_id = None
        self.last_cb = 0.0
        self.errors = collections.deque(maxlen=STATUS_LIMIT)
        self.state = {"state": "idle", "message": "not listening", "device": None}
        self.retry_at = 0.0
        self.backoff = 0.5
        self.missing_reported = False
        self.zero_since = None  # when the stream started delivering nothing but zeros (None: it has sound)
        self.silence_limit = SILENCE_SEC  # how long zeros are let run before a reopen (doubles while it changes nothing)
        self.silence_reopened = False  # the last reopen was for silence: sound coming back resets silence_limit
        self.recoveries = collections.deque(maxlen=50)  # (monotonic time, reason) of each reopen for silence or a stall

    def _set(self, state, message, device=None):
        new = {"state": state, "message": message, "device": device}
        if new != self.state:
            self.state = new
            self.e.emit("audio", {"event": "input", **new})

    def callback(self, indata, frames, when, status):
        self.last_cb = time.monotonic()
        if status:
            self.errors.append(self.last_cb)
            log.warning("input callback status: %s", status)
        block = indata[:, 0].copy()
        self.heard(block, self.last_cb)
        at = captured(when, frames)
        for mic in self.mics:
            mic.push(block, at)

    def heard(self, block, now):
        """Track digital silence: when the stream's blocks became all zeros, or that they have sound again."""
        if block.any():
            if self.zero_since is not None and now - self.zero_since >= SILENCE_SEC:
                log.info("input %r has sound again after %.1f s of digital silence", self.dev_name, now - self.zero_since)
            self.zero_since = None
            if self.silence_reopened:
                self.silence_reopened, self.silence_limit = False, SILENCE_SEC
        elif self.zero_since is None:
            self.zero_since = now

    def recent(self, now, window=RECOVERY_KEEP_SEC):
        """The recoveries (time, reason) within window seconds of now, oldest first."""
        return [r for r in self.recoveries if now - r[0] < window]

    def recovery_status(self, now):
        """For status(): how often this stream was reopened for silence or a stall in the last hour, the last time and
        why, and whether it keeps happening (unstable). None when it hasn't been."""
        hour = self.recent(now)
        if not hour:
            return None
        t, reason = hour[-1]
        return {"count": len(hour), "last_ago": round(now - t, 1), "last_reason": reason,
                "unstable": len(self.recent(now, REPEAT_WINDOW_SEC)) >= REPEAT_LIMIT}

    def open(self):
        """Open the stream on this channel's device. Raises DeviceMissing (or a PortAudio error)."""
        e = self.e
        if e.input_file:
            self._start_file_source()
            self.dev_name, self.dev_id = f"file {os.path.basename(e.input_file)}", None
            self._set("ok", f"test input: {self.dev_name}", self.dev_name)
            log.info("input open: %s", self.dev_name)
            return
        with e.pa:
            e._reinit_if_changed()
            idx = e._resolve(self.name, "max_input_channels")  # raises DeviceMissing
            stream = sd.InputStream(samplerate=IN_SR, channels=1, dtype="float32", blocksize=IN_BLOCK,
                                    device=idx, callback=self.callback)
            stream.start()
            self.stream = stream
            self.dev_name = self.name if self.name != SYSTEM_DEFAULT else e._device_name(devices.default_ids()[0])
            self.dev_id = devices.default_ids()[0] if self.name == SYSTEM_DEFAULT else next(
                (d.id for d in e.snap if d.name == self.name and d.inputs), None)
            self.last_cb = time.monotonic()
            self.errors.clear()
            self.zero_since = None
        log.info("input stream open on %r (%s, PortAudio index %s), %d Hz", self.dev_name,
                 "System default" if self.name == SYSTEM_DEFAULT else "chosen by name", idx, IN_SR)
        self._set("ok", f"listening on {self.dev_name}", self.dev_name)

    def _start_file_source(self):
        import soundfile as sf
        data, sr = sf.read(self.e.input_file, dtype="float32")
        if data.ndim > 1:
            data = data.mean(axis=1)
        if sr != IN_SR:
            raise ValueError(f"test input must be {IN_SR} Hz, got {sr}")
        data = np.concatenate([data, np.zeros(3 * IN_SR, np.float32)])  # silence after it, so the last phrase ends
        stop = threading.Event()
        self.stream = stop  # a stop event stands in for the stream

        def feed():
            for i in range(0, data.size, IN_BLOCK):
                if stop.is_set():
                    return
                self.last_cb = time.monotonic()
                part = data[i:i + IN_BLOCK]
                if part.size < IN_BLOCK:  # the last block, padded with silence like a full microphone block
                    part = np.concatenate([part, np.zeros(IN_BLOCK - part.size, np.float32)])
                for mic in self.mics:
                    mic.push(part.copy())
                time.sleep(IN_BLOCK / IN_SR)
            log.info("test input finished")
        threading.Thread(target=feed, name="test-input", daemon=True).start()

    def close(self, why=None):
        e = self.e
        with e.pa:
            if self.stream is None:
                return
            try:
                if e.input_file:
                    self.stream.set()  # the test source's stop event
                else:
                    self.stream.stop()
                    self.stream.close()
            except Exception as err:  # noqa: BLE001
                log.warning("closing input failed: %r", err)
            log.info("input closed on %r (%s)", self.dev_name, why or "done")
            self.stream = None
            self.dev_name = self.dev_id = None

    def check(self, now):
        """Called each pass while an endpoint wants this device: open it, or check the open stream is still right."""
        e = self.e
        if self.stream is None:
            if now < self.retry_at:
                return
            try:
                self.open()
                self.backoff = 0.5
            except (DeviceMissing, sd.PortAudioError, OSError, ValueError) as err:
                self._set("reconnecting", f"{self.name}: {err}. Retrying.", None)
                if not self.missing_reported:  # say it once, not on every retry
                    self.missing_reported = True
                    e.emit("voice", {"event": "error", "message": f"microphone: {err}"})
                    log.error("input not available: %s", err)
                self.retry_at = now + (2.0 if isinstance(err, DeviceMissing) else self.backoff)
                self.backoff = min(5.0, self.backoff * 2)
            else:
                if self.missing_reported:
                    self.missing_reported = False
                    log.info("input back: %s", self.dev_name)
                    e.emit("voice", {"event": "error", "message": f"microphone back: {self.dev_name}"})
            return
        if e.input_file:
            return
        # the open stream: is it still the device the user chose, and is it still delivering?
        reason, recovery = None, False
        zero_since = self.zero_since  # set by the callback thread
        if not self.stream.active:
            reason = "stream stopped"
        elif now - self.last_cb > STALL_SEC:
            reason, recovery = f"no audio callback for {now - self.last_cb:.1f} s", True
        elif zero_since is not None and now - zero_since >= self.silence_limit:
            reason, recovery = f"digital silence (every sample 0.0) for {now - zero_since:.1f} s", True
        elif len([t for t in self.errors if now - t < STATUS_WINDOW_SEC]) >= STATUS_LIMIT:
            reason = "repeated callback errors"
        elif self.name != SYSTEM_DEFAULT:
            cur = devices.find(self.name, "inputs")
            if cur is None:
                reason = f"{self.name} disconnected"
            elif cur.id != self.dev_id:
                reason = f"{self.name} came back with a new ID"
        elif devices.default_ids()[0] != self.dev_id:
            reason = "system default input changed"
        if reason:
            log.warning("input reconnecting: %s", reason)
            self.close(reason)
            self.errors.clear()
            self._set("reconnecting", f"{reason}: reconnecting", None)
            self.retry_at = now  # reopen straight away; a missing device is handled on the next pass
            if recovery:
                self._recovered(now, reason, silence=zero_since is not None and "silence" in reason)

    def _recovered(self, now, reason, silence):
        """A reopen for silence or a stall: kept for the status, told to the voice apps, and for silence the reopen waits
        SILENCE_REOPEN_SEC and the next one twice as long as this one (a muted mic is silent until it is unmuted)."""
        self.recoveries.append((now, reason))
        self.zero_since = None
        if silence:
            self.retry_at = now + SILENCE_REOPEN_SEC
            if self.silence_reopened:  # the last reopen brought no sound back
                self.silence_limit = min(SILENCE_MAX_SEC, self.silence_limit * 2)
            self.silence_reopened = True
        n = len(self.recent(now, REPEAT_WINDOW_SEC))
        if n >= REPEAT_LIMIT:
            log.error("input %s keeps failing: %d reopens in %d min (last: %s)", self.name, n, REPEAT_WINDOW_SEC // 60,
                      reason)
        self.e.emit("voice", {"event": "error", "message": f"microphone {self.name}: {reason}; reopening it"})


class OutputChannel:
    """One output device's stream: opened for the jobs on it, and closed when it has been idle for IDLE_SEC."""

    def __init__(self, engine, name):
        self.e, self.name = engine, name
        self.stream = None
        self.dev_name = None
        self.last = 0.0  # when the last block was written
        self.track = None  # what it plays, for echo cancellation (None: no endpoint on it has that on)
        self.state = {"state": "idle", "message": "", "device": None}

    def _set(self, state, message, device=None):
        new = {"state": state, "message": message, "device": device}
        if new != self.state:
            self.state = new
            self.e.emit("audio", {"event": "output", **new})

    def open(self):
        """Open the stream for a job. Raises OutputUnavailable."""
        e = self.e
        with e.pa:
            try:
                e._reinit_if_changed()
                idx = e._resolve(self.name, "max_output_channels")
                stream = sd.OutputStream(samplerate=24000, channels=1, dtype="float32", latency="low", device=idx)
                stream.start()
            except (DeviceMissing, sd.PortAudioError, OSError) as err:
                self._set("error", f"{self.name}: {err}", None)
                e.emit("voice", {"event": "error", "message": f"speaker: {err}"})
                raise OutputUnavailable(f"output {self.name!r}: {err}") from err
            self.stream = stream
            self.dev_name = self.name if self.name != SYSTEM_DEFAULT else e._device_name(devices.default_ids()[1])
            self._set("ok", f"playing on {self.dev_name}", self.dev_name)
        log.info("output stream open on %r (%s)", self.dev_name, "System default" if self.name == SYSTEM_DEFAULT else "by name")

    def write(self, arr):
        with self.e.pa:
            if self.stream is None:
                self.open()
            self.track = self.e.note_playing(self.dev_name, self.track, self.stream, arr, 24000)
            try:
                self.stream.write(arr.reshape(-1, 1))
                self.last = time.monotonic()
            except (sd.PortAudioError, OSError) as err:
                self.cut_track()
                self.close("write failed")
                self._set("error", f"write failed: {err}", None)
                self.e.emit("voice", {"event": "error", "message": f"speaker: write failed ({err})"})
                raise OutputUnavailable(str(err)) from err

    def cut_track(self):
        """What was written and hasn't played yet never will."""
        if self.track is not None:
            self.track.cut()

    def close(self, why=None):
        with self.e.pa:
            if self.stream is None:
                return
            try:
                self.stream.stop()
                self.stream.close()
            except Exception as err:  # noqa: BLE001
                log.warning("closing output failed: %r", err)
            log.info("output closed on %r (%s)", self.dev_name, why or "idle")
            self.stream = self.track = None
            self.dev_name = None


class AudioEngine:
    def __init__(self, config, emit, input_file=None):
        """emit(channel, event): channel "voice" for the events the voice apps show, "audio" for device status."""
        self.config, self.emit = config, emit
        self.pa = threading.RLock()
        self.input_file = input_file  # test input: a WAV file played at real-time pace in place of the mic
        self.mics = {}  # endpoint id -> Mic (WebMic for a web endpoint)
        self.inputs = {}  # input device name -> InputChannel, while something listens on it
        self.stopped = {}  # input device name -> its InputChannel after nothing listens on it: its recoveries are kept
        self.outputs = {}  # output device name -> OutputChannel
        self.played = {}  # output device's own name -> Played, for the endpoints with echo cancellation on
        self.web_sink = None  # device name of a web endpoint -> its WebSink (browser.py), set by the service
        self.pa_key = None  # the device list PortAudio was last initialised with
        self.snap = devices.devices()
        self.snap_key = _list_key(self.snap)
        self.snap_at = 0.0
        self.restart_requested = False
        log.info("audio engine: %d devices (%s)", len(self.snap), ", ".join(d.name for d in self.snap))
        threading.Thread(target=self._watchdog, name="audio-watchdog", daemon=True).start()
        if input_file:
            log.warning("TEST INPUT: reading %s in place of the microphone", input_file)

    # -- endpoints

    def mic(self, endpoint_id):
        """The microphone of an endpoint (made on first use). The voice pipeline reads its blocks. A web endpoint's is a
        WebMic, fed by its page (browser.py)."""
        if endpoint_id not in self.mics:
            ep = next((e for e in self.config.get()["endpoints"] if e["id"] == endpoint_id), None)
            self.mics[endpoint_id] = WebMic(endpoint_id) if ep and is_web(ep) else Mic(endpoint_id)
        return self.mics[endpoint_id]

    def drop_mic(self, endpoint_id):
        mic = self.mics.pop(endpoint_id, None)
        if mic is not None:
            mic.cancel_echo(None)

    def primary_output(self):
        """The first endpoint's speaker: what speech without an endpoint plays on."""
        eps = self.config.get()["endpoints"]
        return eps[0]["output"] if eps else SYSTEM_DEFAULT

    def out_sink(self, name=None):
        return OutputSink(self._output(name or self.primary_output()))

    def output_state(self, name):
        """The state of an output device's stream (for a speech request that failed on it)."""
        with self.pa:
            return dict(self._output(name or self.primary_output()).state)

    def _output(self, name):
        if name not in self.outputs:
            self.outputs[name] = OutputChannel(self, name)
        return self.outputs[name]

    def request_level(self, endpoint_id, seconds=8.0):
        self.mic(endpoint_id).request_level(seconds)

    def poke(self):
        """The settings changed: try the devices now rather than after the retry delay."""
        for ch in self.inputs.values():
            ch.retry_at, ch.backoff = 0.0, 0.5

    def restart(self):
        """Close every stream and re-initialise PortAudio (done by the watchdog, so it is quick to ask for)."""
        self.restart_requested = True
        log.info("audio engine restart requested")

    # -- echo cancellation (echo_cancel.py)

    def _output_name(self, name):
        """An output device's own name: the one macOS has as default now, for System default."""
        return self._device_name(devices.default_ids()[1]) if name == SYSTEM_DEFAULT else name

    def _check_cancellers(self):
        """Each pass: the microphones whose endpoint has echo cancellation on get what plays on its own speaker, wherever in
        the settings it is chosen. Another endpoint's speaker isn't in it: rooms rarely hear each other's."""
        on = {ep["id"]: self._output_name(ep["output"]) for ep in self.config.get()["endpoints"]
              if ep["echo_cancel"] and ep["enabled"] and not is_web(ep)}
        self.played = {name: self.played.get(name) or Played() for name in on.values()}
        for eid, mic in list(self.mics.items()):
            mic.cancel_echo(self.played[on[eid]] if eid in on else None)

    def note_playing(self, device, track, stream, samples, rate):
        """samples are about to be written to an output stream: -> its Track, or None when nobody needs it. Trouble here never
        stops the sound."""
        played = self.played.get(device)
        if played is None:
            return None
        try:
            if track is None or track.played is not played:
                track = played.track(rate)
            track.write(samples, play_time(stream, rate))
        except Exception as e:  # noqa: BLE001
            log.warning("echo cancellation doesn't know what plays on %r: %r", device, e)
        return track

    def _echo_state(self, ep):
        """For status(): off, starting, on, or error with what is wrong."""
        c = self.mics[ep["id"]].canceller if ep["id"] in self.mics else None
        return dict(c.state) if ep["echo_cancel"] and c is not None and not c.done else {"state": "off", "message": "off"}

    # -- status

    def _device_name(self, dev_id):
        return next((d.name for d in self.snap if d.id == dev_id), None)

    def _level(self, endpoint_id, now):
        lv = self.mics[endpoint_id].level if endpoint_id in self.mics else {"rms": 0.0, "peak": 0.0, "at": 0.0}
        return {"rms": round(lv["rms"], 4), "peak": round(lv["peak"], 4),
                "age": round(now - lv["at"], 2) if lv["at"] else None}

    def levels(self):
        """Each endpoint's microphone level as it last was, {id: {rms, peak, age}}: read only, so no microphone is opened
        for it (a closed one's age keeps growing)."""
        now = time.monotonic()
        return {ep["id"]: self._level(ep["id"], now) for ep in self.config.get()["endpoints"]}

    def status(self):
        now = time.monotonic()
        with self.pa:  # the watchdog may be changing these
            per = []
            for ep in self.config.get()["endpoints"]:
                inp = dict(self.inputs[ep["input"]].state) if ep["input"] in self.inputs else \
                    {"state": "idle", "message": "not listening", "device": None}
                out = dict(self.outputs[ep["output"]].state) if ep["output"] in self.outputs else \
                    {"state": "idle", "message": "", "device": None}
                ch = self.inputs.get(ep["input"]) or self.stopped.get(ep["input"])
                rec = ch.recovery_status(now) if ch is not None else None
                if rec:
                    inp["recovered"] = rec
                per.append({"id": ep["id"], "input": {"selected": ep["input"], **inp},
                            "output": {"selected": ep["output"], **out}, "echo": self._echo_state(ep),
                            "level": self._level(ep["id"], now)})
        ins = sorted({d.name for d in self.snap if d.inputs})
        outs = sorted({d.name for d in self.snap if d.outputs})
        d_in, d_out = devices.default_ids()
        first = per[0] if per else {"input": {"selected": SYSTEM_DEFAULT, "state": "idle", "message": "", "device": None},
                                    "output": {"selected": SYSTEM_DEFAULT, "state": "idle", "message": "", "device": None},
                                    "level": self._level("", now)}
        return {
            "input": first["input"],
            "output": first["output"],
            "level": first["level"],
            "endpoints": per,
            "devices": {"inputs": ins, "outputs": outs},
            "default": {"input": self._device_name(d_in), "output": self._device_name(d_out)},
            "test_input": self.input_file,
        }

    # -- PortAudio helpers (call with self.pa held)

    def _resolve(self, name, channels_key):
        """PortAudio index of the device called name. Raises DeviceMissing."""
        if name == SYSTEM_DEFAULT:
            # PortAudio's default is whatever macOS had when PortAudio was last initialised, which happens only when
            # the device list changes, so a new choice of default in macOS would go unnoticed. Use the device macOS
            # has as default now, by name.
            name = self._device_name(devices.default_ids()[0 if channels_key == "max_input_channels" else 1])
            if name is None:
                raise DeviceMissing("no default device")
        for i, d in enumerate(sd.query_devices()):
            if d["name"] == name and d[channels_key] > 0:
                return i
        raise DeviceMissing(f"{name} not connected")

    def _reinit_if_changed(self):
        """Re-initialise PortAudio when the device list changed since it was last read (closes the streams)."""
        key = self.snap_key
        if key == self.pa_key:
            return
        for ch in self.outputs.values():
            ch.close("device list changed")
        for ch in self.inputs.values():
            ch.close("device list changed")
        sd._terminate()
        sd._initialize()
        self.pa_key = key
        log.info("PortAudio re-initialised for the new device list")

    # -- watchdog

    def _watchdog(self):
        while True:
            time.sleep(0.2)
            try:
                now = time.monotonic()
                if now - self.snap_at >= POLL_SEC:
                    self._poll_devices(now)
                if self.restart_requested:
                    self.restart_requested = False
                    with self.pa:
                        for ch in self.outputs.values():
                            ch.close("restart")
                        for ch in self.inputs.values():
                            ch.close("restart")
                            ch._set("reconnecting", "audio engine restarting", None)
                            ch.retry_at = now
                        self.pa_key = None
                self._check_inputs(now)
                self._check_cancellers()
                self._check_outputs(now)
            except Exception:  # noqa: BLE001 -- the watchdog must never die
                log.exception("audio watchdog error")
                time.sleep(1)

    def _check_inputs(self, now):
        """Each endpoint's device is open while its microphone wants it; a device nobody wants is closed."""
        endpoints = self.config.get()["endpoints"]
        wanted = {}
        for ep in endpoints:
            mic = self.mic(ep["id"])
            # a web endpoint's input is its page, not a device: nothing is opened for it here
            mic.device = ep["input"] if ep["enabled"] and not is_web(ep) else None
            if mic.device and mic.wanted(now):
                wanted.setdefault(mic.device, []).append(mic)
        for mid in [m for m in self.mics if m not in {ep["id"] for ep in endpoints}]:
            self.drop_mic(mid)
        for name in [n for n in self.inputs if n not in wanted]:
            ch = self.inputs.pop(name)
            ch.close("not listening")
            ch._set("idle", "not listening")
            self.stopped[name] = ch
        for name, mics in wanted.items():
            if name not in self.inputs:
                self.inputs[name] = self.stopped.pop(name, None) or InputChannel(self, name)
            ch = self.inputs[name]
            ch.mics = mics
            ch.check(now)

    def _check_outputs(self, now):
        # Read the stream and its last write under pa. A job opens its stream and writes its first block under pa, so a
        # check made outside the lock could see the new stream with the previous job's timestamp and close it at the
        # start of speech (the log shows open, idle close, open within the same second at the start of 14 jobs).
        with self.pa:
            for ch in self.outputs.values():
                if ch.stream is not None and now - ch.last > IDLE_SEC:
                    ch.close("idle")

    def _poll_devices(self, now):
        self.snap_at = now
        try:
            snap = devices.devices()
        except Exception:  # noqa: BLE001
            log.exception("reading the device list failed")
            return
        key = _list_key(snap)
        if key != self.snap_key:
            old = {d.uid: d for d in self.snap}
            new = {d.uid: d for d in snap}
            for uid in old.keys() - new.keys():
                log.info("device gone: %s", old[uid].name)
            for uid in new.keys() - old.keys():
                log.info("device connected: %s", new[uid].name)
            self.snap, self.snap_key = snap, key
            self.emit("audio", {"event": "devices"})

    # -- chimes

    def chime(self, sound, output=None):
        """Play a macOS system sound on an output device (the endpoint's, or the primary one), in the background."""
        if not sound or sound == "none":
            return
        path = os.path.join(SOUNDS_DIR, f"{sound}.aiff")
        name = output or self.primary_output()
        threading.Thread(target=self._play_file, args=(path, name, time.monotonic()), name="chime", daemon=True).start()

    def _bluetooth(self, name):
        """Whether the output called name is Bluetooth (or can't be found: the padding stays, the safe side)."""
        if name == devices.SYSTEM_DEFAULT:
            dev = devices.default_ids()[1]
        else:
            found = devices.find(name, "outputs")
            dev = found.id if found else None
        return dev is None or devices.is_bluetooth(dev)

    def _play_file(self, path, name, asked):
        import soundfile as sf
        try:
            data, sr = sf.read(path, dtype="float32")
        except (OSError, RuntimeError) as e:
            log.warning("chime %s unreadable: %r", path, e)
            return
        t_read = time.monotonic()
        if data.ndim > 1:
            data = data.mean(axis=1)
        if is_web(name):  # a phone: its page plays the sound, at the sound's own rate (no device is opened here)
            if self.web_sink is not None:
                self.web_sink(name).clip(data.astype(np.float32), sr)
            return
        # Silence on both ends of a Bluetooth output only: a Bluetooth HFP link takes a moment to start carrying audio and
        # drops the last buffer when the stream stops, which clipped or garbled the chime. A wired or USB output starts at
        # once, so its chime is not held back by 0.15 s.
        pad = np.zeros(int(0.15 * sr) if self._bluetooth(name) else 0, np.float32)
        data = np.concatenate([pad, data.astype(np.float32), pad]).reshape(-1, 1)
        try:
            with self.pa:
                idx = self._resolve(name, "max_output_channels")
                stream = sd.OutputStream(samplerate=sr, channels=1, dtype="float32", device=idx, latency="high")
                stream.start()
        except (DeviceMissing, sd.PortAudioError, OSError) as e:
            log.warning("chime skipped, output %r not available: %s", name, e)
            return
        t_open = time.monotonic()
        try:
            # One blocking write: the C call runs without the GIL, so it keeps the device fed while speech recognition
            # (which starts at the same moment as the end-of-listening chime) saturates Python. Writing 10 ms slices from
            # Python starved the device and garbled the chime. The lock is held throughout (about a second) so the
            # watchdog can't re-initialise PortAudio under the stream.
            with self.pa:
                log.info("chime %s on %r: %.0f ms from the request to the first write (read %.0f, open %.0f ms)",
                         os.path.basename(path), name, (time.monotonic() - asked) * 1000,
                         (t_read - asked) * 1000, (t_open - t_read) * 1000)
                self.note_playing(self._output_name(name), None, stream, data, sr)
                underflow = stream.write(data)
                stream.stop()  # returns once the buffered audio has played
                stream.close()
            if underflow:
                log.warning("chime %s: output underflowed", os.path.basename(path))
        except Exception as e:  # noqa: BLE001
            log.warning("chime failed: %r", e)


class OutputSink:
    """Writes TTS audio to one output device. The engine opens its stream for a job and idles it when the queue empties."""

    def __init__(self, channel):
        self.ch = channel

    def write(self, arr):
        self.ch.write(arr)

    def cut(self):
        with self.ch.e.pa:
            if self.ch.stream is not None:
                try:
                    self.ch.stream.abort()
                except Exception as err:  # noqa: BLE001
                    log.warning("cut failed: %r", err)
                self.ch.cut_track()
                self.ch.close("stopped")

    def drain(self, seconds):
        time.sleep(seconds)

    def idle(self):
        self.ch.close("idle")
