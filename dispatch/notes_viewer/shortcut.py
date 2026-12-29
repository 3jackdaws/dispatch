"""An iPhone Shortcut talking to the notes agent: POST /api/voice/shortcut (server.py) with a finished recording.

The Shortcut (Action button: Record Audio, then Get Contents of URL) sends what Record Audio made, as it is: an m4a
(AAC), or a CAF or WAV. Only those are taken (by their first bytes, not by what the request says they are). It is
decoded here with afconvert to 16 kHz 16-bit mono PCM, and at most RECORDING_MAX_SEC of it is passed to Dispatch, which
says it on the iPhone endpoint as if its talk button were held while it played (voice_control.recording,
browser.py's Browser.recording): the voice pipeline transcribes it as it does the phone's talk button (no voice gate),
and sends it to the endpoint's agent, the notes agent, from the iPhone endpoint (its hook context says so).

The answer is what the agent says aloud on the iPhone endpoint (`speak -e iPhone`; Dispatch keeps its text, and the
audio plays nowhere, since the endpoint has no page), then its written reply: the assistant's text after that prompt in
the notes agent's transcript (agent_view, as the Agent tab reads it). It is ready once the agent is no longer busy (or
at the first speech, when the prompt went to the house agent instead: "hey claude", and isn't in that transcript). The
request waits up to WAIT seconds for that, then answers with what is there and a note that the agent is still working
(the rest is on the Agent tab). With ?wait=0 it answers as soon as the prompt is sent ("Sent: …", HTTP 202), for a
Shortcut that opens the Agent page to watch the reply there.
"""
import os
import subprocess
import tempfile
import threading
import time
import wave
from collections import deque

from . import agent_view, voice_control

BODY_LIMIT = 8 * 1024 * 1024  # bytes of a recording (two minutes of AAC is about 1 MB; of 16-bit WAV at 32 kHz, 7.7 MB)
RECORDING_MAX_SEC = 120  # seconds of speech (browser.py's RECORDING_MAX_SEC)
DECODE_TIMEOUT = 30  # seconds afconvert may take
WAIT = float(os.environ.get("NOTES_VIEWER_SHORTCUT_WAIT", "55"))  # seconds a request waits for the reply, in all
POLL = 1.0  # seconds between reads of the transcript while waiting
RATE_COUNT, RATE_WINDOW = 20, 600  # at most this many recordings in this many seconds, and one at a time

# what the body may be, by its first bytes, and the extension afconvert reads it as
KINDS = (("m4a", lambda b: b[4:8] == b"ftyp"), ("caf", lambda b: b[:4] == b"caff"),
         ("wav", lambda b: b[:4] == b"RIFF" and b[8:12] == b"WAVE"))


class Refused(Exception):
    """A request that can't be done: its HTTP status and a message for the person."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def kind(data):
    """The recording's type ("m4a", "caf" or "wav") by its first bytes, or None for anything else."""
    return next((name for name, test in KINDS if test(data[:16])), None)


def decode(data):
    """A recording -> its speech as 16 kHz 16-bit mono PCM (bytes). Refused for another type, one afconvert can't read,
    or one longer than RECORDING_MAX_SEC."""
    ext = kind(data)
    if ext is None:
        raise Refused(415, "Send an m4a, caf or wav recording.")
    with tempfile.TemporaryDirectory(prefix="notes-shortcut-") as d:
        src, dst = os.path.join(d, f"in.{ext}"), os.path.join(d, "out.wav")
        with open(src, "wb") as f:
            f.write(data)
        try:
            r = subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", src, dst],
                               capture_output=True, timeout=DECODE_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise Refused(415, "The recording couldn't be decoded.") from None
        if r.returncode or not os.path.isfile(dst):
            raise Refused(415, "The recording couldn't be decoded.")
        try:
            with wave.open(dst, "rb") as w:
                if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
                    raise Refused(415, "The recording couldn't be decoded.")
                if w.getnframes() > RECORDING_MAX_SEC * 16000:
                    raise Refused(413, f"At most {RECORDING_MAX_SEC} seconds, please.")
                return w.readframes(w.getnframes())
        except (wave.Error, EOFError):
            raise Refused(415, "The recording couldn't be decoded.") from None


class Limiter:
    """One recording at a time, and at most count in window seconds."""

    def __init__(self, count=RATE_COUNT, window=RATE_WINDOW, clock=time.monotonic):
        self.count, self.window, self.clock = count, window, clock
        self.lock = threading.Lock()
        self.busy = False
        self.times = deque()

    def take(self):
        """Start one, or Refused(429)."""
        with self.lock:
            now = self.clock()
            while self.times and now - self.times[0] > self.window:
                self.times.popleft()
            if self.busy:
                raise Refused(429, "Dispatch is still on the last recording.")
            if len(self.times) >= self.count:
                raise Refused(429, "Too many recordings just now; try again in a few minutes.")
            self.busy = True
            self.times.append(now)

    def done(self):
        with self.lock:
            self.busy = False


def find_reply(turns, start, name):
    """(whether the prompt is there, the reply so far): the last user turn from start on sent from the endpoint name
    (its endpoint, agent_view), and the assistant's text after it, up to the next prompt."""
    at = next((i for i in range(len(turns) - 1, start - 1, -1)
               if turns[i]["role"] == "user" and turns[i].get("endpoint") == name), None)
    if at is None:
        return False, ""
    texts = []
    for t in turns[at + 1:]:
        if t["role"] == "user":
            break
        if t.get("text"):
            texts.append(t["text"])
    return True, "\n\n".join(texts)


def _turns(sid):
    found = agent_view.current(sid) if sid else None
    return found[1]["turns"] if found else []


def answer(spoken, reply):
    """What the agent said aloud, then its written reply, as one Markdown text."""
    said = "\n\n".join(t.strip() for t in spoken if t.strip())
    return f"{said}\n\n---\n\n{reply}" if said and reply else said or reply


def wait_for(query):
    """The seconds a request waits for the reply: ?wait=<seconds> (0 to WAIT), else WAIT."""
    try:
        return min(max(float(query.get("wait", [WAIT])[0]), 0.0), WAIT)
    except ValueError:
        return WAIT


def ask(pcm, wait=WAIT, poll=POLL, clock=time.monotonic, sleep=time.sleep):
    """Say a recording (16 kHz PCM16) to the notes agent through the iPhone endpoint and wait up to wait seconds for the
    reply (0: none, the answer is "Sent: …"). -> (what was heard, the answer as Markdown text). Refused when Dispatch
    refuses it."""
    deadline = clock() + wait
    sid0, _, _ = voice_control.agent()
    start = len(_turns(sid0))
    _, seq = voice_control.said()
    status, out = voice_control.recording(pcm)
    if status != 200:
        raise Refused(status if status in (403, 404, 409, 413) else 503,
                      f"Dispatch: {out.get('error') or f'HTTP {status}'}")
    heard = (out.get("sent") or "").strip()
    if not heard:
        return "", "Nothing was heard."
    if wait <= 0:
        return heard, f"Sent: “{heard}”"
    name = out.get("name") or "iPhone"
    spoken = []
    while True:
        texts, seq = voice_control.said(seq)
        spoken += texts
        sid, busy, _ = voice_control.agent()
        seen, reply = find_reply(_turns(sid), start if sid == sid0 else 0, name)
        if (seen and (reply or spoken) and not busy) or (spoken and not seen):  # (not seen: the house agent answered)
            return heard, answer(spoken, reply)
        if clock() >= deadline:
            break
        sleep(poll)
    so_far = answer(spoken, reply)
    still = "_Still working: the rest will be on the companion site's Agent tab._"
    return heard, f"{so_far}\n\n{still}" if so_far else f"Sent: “{heard}”\n\n{still}"
