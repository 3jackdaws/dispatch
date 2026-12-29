"""A phone as an audio endpoint: the companion site's page in the phone's browser is the endpoint's microphone and speaker.

The page (notes_viewer/static/phone.js) opens a session with the service while it is open and in front. Through it:

- the page sends its microphone to the service as 16 kHz, 16-bit, mono audio (POST audio), while its talk button is held
  or continuous listening is on. The audio is fed to the endpoint's pipeline as a microphone's blocks (audio.WebMic);
- the service sends the endpoint's replies and chimes back on the same event stream as PCM16 (WebSink), and the page
  plays them. Speech is paced to play in real time, so a stop cuts only the little the page has been sent.

A web endpoint has one session at a time: a page that opens one takes over from the page that had it. The session ends
when its event stream closes (the page was backgrounded, or the connection dropped). Then continuous listening and any
hold end with it, so a phone that is put away is not still listening. The routes are in web.py. The companion site reaches
them through its token-checked relay (notes_viewer/voice_control.py), and nothing else can.

A web endpoint with no page can take a finished recording instead (recording: an iPhone Shortcut's): it is fed to the
pipeline as if the talk button were held while it played, and the caller is told what was sent. The text of what is
said on the endpoint is kept a while (spoke, spoken), so the caller can show the agent's spoken reply.
"""
import base64
import secrets
import threading
import time

import numpy as np

from . import endpoints
from .log import get
from .tts import SR as OUT_SR

log = get("browser")

MAX_POST = 16 * 1024  # bytes of audio in one POST: 0.5 s at 16 kHz (the page sends 320 ms at a time)
RATE = 48_000  # bytes a page may send per second: 1.5 times real time (16-bit mono at 16 kHz is 32 000)
BURST = 96_000  # bytes it may send at once after a pause (about 2 s)
LEAD_SEC = 0.4  # speech is sent at most this far ahead of when the page plays it, so a stop cuts little
CHUNK = int(0.1 * OUT_SR)  # speech goes to the page in pieces of about this many samples
HOLD_SEC = 600  # speech for a page that isn't open is kept this long, for when it comes back
HOLD_BYTES = 8 * 1024 * 1024  # and at most this much of it (about 3 minutes), the newest kept
RECORDING_MAX_SEC = 120  # a finished recording (recording) is at most this long
RECORDING_AHEAD = 30  # blocks of it queued for the pipeline at a time (its microphone keeps 60, then drops the oldest)
RECORDING_TAIL_SEC = 0.3  # of silence after it, as after a let-go talk button: the last word trails off
RECORDING_FEED_SEC = 90  # the pipeline takes a recording in this long, or it's given up on (it reads faster than real time)
RECORDING_SENT_SEC = 20  # and says what it sent within this long of the let-go (the last phrase's transcription)
SAID_SEC, SAID_MAX = 600, 20  # the text of speech on the endpoint is kept this long, and at most this many of them


class WebSink:
    """A web endpoint's speech and chimes: PCM16 events to its page (publish(event) sends one), paced to play in real
    time. It has the methods of audio.OutputSink, which the TTS writer calls (tts.py), so speech on the phone is written
    and drained the same way as speech on a speaker. Chimes are sent whole (clip), each at its own sample rate.

    While no page is open (connected() is false), speech is held instead (HOLD_SEC, HOLD_BYTES), unpaced, and the next
    page to open is sent it (replay), so a reply to a question asked on the phone still reaches the phone. Chimes aren't
    held."""

    def __init__(self, publish, connected=lambda: True):
        self.publish, self.connected = publish, connected
        self.parts, self.n = [], 0  # float32 samples written and not sent yet
        self.until = 0.0  # when the page will have played everything sent so far
        self.lock = threading.Lock()
        self.held, self.held_bytes = [], 0  # (time, audio event) for a page that isn't open

    def write(self, arr):
        self.parts.append(arr)
        self.n += arr.size
        if self.n >= CHUNK:
            self._send_pending()

    def cut(self, keep_held=False):
        """Stop: the page drops what it has scheduled, and nothing more is sent for it until the next write. Held speech is
        dropped too, unless keep_held (the page went away, which is no reason to lose its reply)."""
        self.parts.clear()
        self.n = 0
        self.until = 0.0
        if not keep_held:
            with self.lock:
                self.held, self.held_bytes = [], 0
        self.publish({"event": "cut"})

    def replay(self):
        """-> the held speech events, for a page that has just opened (and no longer held)."""
        with self.lock:
            held, self.held, self.held_bytes = self.held, [], 0
        now = time.time()
        return [ev for at, ev in held if now - at <= HOLD_SEC]

    def drain(self, seconds):
        """Returns once the page has played what was sent (the TTS writer waits here, so a job is done when it's heard)."""
        self._send_pending()
        wait = self.until - time.time()
        if wait > 0:
            time.sleep(wait)

    def idle(self):
        self._send_pending()

    def clip(self, arr, sr):
        """A whole sound (a chime), after anything already sent, at its own sample rate sr."""
        self._send_pending()
        self._send(arr, sr)

    def _send_pending(self):
        if self.parts:
            arr = np.concatenate(self.parts)
            self.parts.clear()
            self.n = 0
            self._send(arr, OUT_SR, hold=True)

    def _send(self, arr, sr, hold=False):
        if not self.connected():
            if hold:
                self._hold(arr, sr)
            return
        now = time.time()
        self.until = max(self.until, now)
        ahead = self.until - now
        if ahead > LEAD_SEC:
            time.sleep(ahead - LEAD_SEC)  # not more than LEAD_SEC ahead of what the page is playing
        self.publish(_audio_event(arr, sr))
        self.until += arr.size / sr

    def _hold(self, arr, sr):
        ev = _audio_event(arr, sr)
        now = time.time()
        with self.lock:
            self.held.append((now, ev))
            self.held_bytes += len(ev["pcm"])
            while self.held and (self.held_bytes > HOLD_BYTES or now - self.held[0][0] > HOLD_SEC):
                self.held_bytes -= len(self.held.pop(0)[1]["pcm"])


def _audio_event(arr, sr):
    pcm = (np.clip(arr, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    return {"event": "audio", "sr": int(sr), "pcm": base64.b64encode(pcm).decode("ascii")}


class Browser:
    """One web endpoint's page: its session, the hold and continuous listening the page asks for, the voice state its
    pipeline reports, and the audio both ways. svc is the Service (its pipelines, microphones, bus and config)."""

    def __init__(self, svc, eid):
        self.svc, self.eid = svc, eid
        self.lock = threading.Lock()
        self.session = None  # the id of the page that holds the session, or None
        self.holding = False  # the talk button is down (the page is sending audio)
        self.continuous = False  # continuous listening is on (the page is sending audio)
        self.state = {"state": "loading", "reason": "starting"}  # the endpoint's voice state, as the page shows it
        self.tokens, self.tokens_at = float(BURST), time.monotonic()  # the audio rate limit: a token bucket, in bytes
        self.done = None  # while a recording goes in: set when the pipeline has sent it, or stopped after the let-go
        self.let_go = False  # the recording's hold-up has been sent (before it, a stop isn't its outcome)
        self.sent = ""  # what the pipeline sent for that recording
        self.said, self.said_seq = [], 0  # [(seq, time, text)]: what was said on the endpoint lately, oldest first

    # -- events

    def _publish(self, ev):
        self.svc.bus.publish("web", {"endpoint": self.eid, **ev})

    def _web_state(self):
        return {"event": "web", "session": self.session is not None, "continuous": self.continuous,
                "holding": self.holding}

    def snapshot(self):
        """What a new page is told at once: the endpoint's voice state, and whether it is listening."""
        with self.lock:
            return [{"event": "state", **self.state}, self._web_state()]

    def _shown(self, ev):
        cfg = self.svc.config.get()
        if not cfg["voice"]["enabled"] or cfg["muted"]:
            return {"state": "off", "reason": "muted" if cfg["muted"] else "voice input off"}
        return {"state": ev.get("state"), "reason": ev.get("reason") or ""}

    def voice(self, ev):
        """The endpoint's voice state, as its pipeline reports it (Service._emit_voice). The page shows it as the others do:
        off while voice input is switched off or the microphone is muted."""
        state = self._shown(ev)
        with self.lock:
            self.state = state
            if self.done is not None and self.let_go and ev.get("state") != "listening":  # a recording's outcome is in
                self.done.set()
        self._publish({"event": "state", **self.state})

    def catch_up(self, last):
        """Start from the state the endpoint's pipeline last reported (Service.ep_voice; None: nothing yet). It reports
        changes only, so a page first opened after the models have loaded would otherwise say they are still loading."""
        if not last:
            return
        state = self._shown(last)
        with self.lock:
            if self.state["state"] == "loading":  # else a newer one has come in meanwhile
                self.state = state

    def submitted(self, text):
        """The endpoint's pipeline sent a prompt (Service._emit_voice): the outcome of a recording, if one waits."""
        with self.lock:
            if self.done is not None:
                self.sent = text
                self.done.set()

    def spoke(self, text):
        """Speech is being said on this endpoint (web.py's /v1/audio/play): its text is kept for spoken."""
        now = time.time()
        with self.lock:
            self.said_seq += 1
            self.said.append((self.said_seq, now, text))
            self.said = [x for x in self.said if now - x[1] <= SAID_SEC][-SAID_MAX:]

    def spoken(self, since=0):
        """{said: [{seq, text}] after seq since, next: the latest seq (since for the next call)}."""
        with self.lock:
            return {"said": [{"seq": n, "text": t} for n, _, t in self.said if n > since], "next": self.said_seq}

    def _pipe(self, cmd):
        """Send a command to the endpoint's pipeline, if it is running. -> whether it was."""
        pipe = self.svc.pipes.get(self.eid)
        if pipe is not None:
            pipe.cmds.put(cmd)
        return pipe is not None

    # -- the session

    def open(self):
        """A session for a new page, which takes over from the page that had one. -> the session id."""
        with self.lock:
            if self.session is not None:
                self._end_locked("another page took over")
            self.session = secrets.token_urlsafe(16)
            self._publish(self._web_state())
            log.info("%s: page connected", self.eid)
            return self.session

    def alive(self, sid):
        """Whether sid is still the session (it isn't once another page has taken over, or it has ended)."""
        return self.session == sid

    def close(self, sid, reason="the page went away"):
        with self.lock:
            if self.session == sid:
                self._end_locked(reason)

    def end(self, reason):
        """The session ends and listening stops, whoever holds it: the endpoint is muted or deleted."""
        with self.lock:
            self._end_locked(reason)

    def _end_locked(self, reason):
        if self.session is None and not self.holding and not self.continuous:
            return
        ended, self.session = self.session, None
        self.holding = self.continuous = False
        self._pipe({"cmd": "wake", "on": False})  # continuous listening is the page's switch: off when it goes
        self._pipe({"cmd": "stop-input", "reason": reason})
        self.svc.web_sink(endpoints.web_device(self.eid)).cut(keep_held=True)
        log.info("%s: listening ends: %s", self.eid, reason)
        # "ended" names the session that ended, so each page knows whether it was the one (every page sees this event)
        self._publish({"event": "web", "session": False, "ended": ended, "continuous": False, "holding": False,
                       "reason": reason})

    # -- what the page sends

    def audio(self, sid, data):
        """Audio from the page: 16 kHz, 16-bit, mono, little-endian. It is fed to the endpoint's microphone while the talk
        button is held or continuous listening is on, and dropped otherwise. Rate-limited (RATE, BURST) and size-limited
        (MAX_POST). -> (HTTP status, reply)."""
        with self.lock:
            if self.session is None or self.session != sid:
                return 409, {"error": "no session"}
            if len(data) > MAX_POST:
                return 413, {"error": f"at most {MAX_POST} bytes of audio at a time"}
            if len(data) % 2:
                return 400, {"error": "audio is 16-bit samples"}
            now = time.monotonic()
            self.tokens = min(float(BURST), self.tokens + (now - self.tokens_at) * RATE)
            self.tokens_at = now
            if len(data) > self.tokens:
                return 429, {"error": "audio too fast"}
            self.tokens -= len(data)
            wanted = self.holding or self.continuous
        if not wanted:
            return 200, {"ok": True, "fed": False}
        mic = self.svc.audio.mic(self.eid)
        if not hasattr(mic, "feed"):  # the endpoint is not a web endpoint (its microphone is a device's)
            return 409, {"error": "not a browser endpoint"}
        mic.feed(np.frombuffer(data, "<i2").astype(np.float32) / 32768.0)
        return 200, {"ok": True, "fed": True}

    def control(self, sid, body):
        """The page's talk button and listening. {"action": "down"}: the button went down, so listen on the talk action
        (as a wake phrase would). {"action": "up", "tap": bool}: let go. A tap (a short press) toggles continuous
        listening; a hold sends what was said. {"action": "off"}: stop listening. -> (HTTP status, reply)."""
        action = body.get("action")
        if action not in ("down", "up", "off"):
            return 400, {"error": "action is down, up or off"}
        with self.lock:
            if self.session is None or self.session != sid:
                return 409, {"error": "no session"}
            if action == "down":
                if self.eid not in self.svc.pipes:
                    return 503, {"error": "voice input is not running for this endpoint"}
                if not self.holding:
                    self.holding = True
                    self._pipe({"cmd": "hold-down"})
            elif action == "up":
                was, self.holding = self.holding, False
                if body.get("tap"):
                    self._pipe({"cmd": "hold-cancel"})
                    self._set_continuous_locked(not self.continuous)
                elif was:
                    self._pipe({"cmd": "hold-up"})
            else:
                self.holding = False
                self._set_continuous_locked(False)
            self._publish(self._web_state())
        return 200, {"ok": True}

    def _set_continuous_locked(self, on):
        self.continuous = bool(on)
        self._pipe({"cmd": "wake", "on": self.continuous})  # the wake phrases are heard while this is on
        if not self.continuous:
            self._pipe({"cmd": "stop-input", "reason": "continuous listening is off"})
        log.info("%s: continuous listening %s", self.eid, "on" if self.continuous else "off")

    # -- a finished recording

    def recording(self, samples):
        """A finished recording (float32 samples at 16 kHz), e.g. an iPhone Shortcut's: said on this endpoint as if its
        talk button were held while it played. The pipeline is sent hold-down, then the recording's blocks as fast as it
        reads them, then hold-up, so it goes through the voice pipeline as a held prompt does (the voice gate is off
        while held). Refused while a page has the session or another recording is going in. -> (HTTP status,
        {sent}): sent is the prompt as sent, or "" when nothing was heard."""
        if samples.size > RECORDING_MAX_SEC * 16000:
            return 413, {"error": f"at most {RECORDING_MAX_SEC} s of audio"}
        with self.lock:
            if self.session is not None or self.holding or self.continuous:
                return 409, {"error": "the endpoint is busy (a page has it, or a recording is going in)"}
            pipe = self.svc.pipes.get(self.eid)
            if pipe is None:
                return 503, {"error": "voice input is not running for this endpoint"}
            mic = self.svc.audio.mic(self.eid)
            if not hasattr(mic, "feed"):
                return 409, {"error": "not a browser endpoint"}
            self.holding = True
            self.done, self.sent, self.let_go = threading.Event(), "", False
        try:
            pipe.cmds.put({"cmd": "hold-down"})
            fed = self._feed(pipe, mic, samples)
            with self.lock:
                self.let_go = True
            pipe.cmds.put({"cmd": "hold-up"})
            if not fed:
                return 503, {"error": "the voice pipeline didn't take the recording"}
            if not self.done.wait(RECORDING_SENT_SEC):
                return 504, {"error": "the voice pipeline didn't say what it sent"}
            return 200, {"sent": self.sent}
        finally:
            with self.lock:
                self.holding, self.done, self.let_go = False, None, False

    def _feed(self, pipe, mic, samples):
        """The recording's blocks to the microphone, a few at a time, once hold-down has been taken (so the first block is
        heard as held). -> whether the pipeline read them all in time."""
        deadline = time.monotonic() + RECORDING_FEED_SEC

        def wait(until):
            while not until():
                if time.monotonic() > deadline:
                    return False
                time.sleep(0.01)
            return True

        if not wait(pipe.cmds.empty):
            return False
        tail = np.zeros(int(RECORDING_TAIL_SEC * 16000) + 2560, np.float32)  # (and a whole last block)
        audio = np.concatenate([samples.astype(np.float32), tail])
        step = 2560
        for i in range(0, audio.size - audio.size % step, step):
            if not wait(lambda: mic.blocks.qsize() < RECORDING_AHEAD):
                return False
            mic.feed(audio[i:i + step])
        mic.rest = np.zeros(0, np.float32)
        # every block read; the last one is being heard, and hold-up is taken only after it (the loop's next pass)
        return wait(mic.blocks.empty)
