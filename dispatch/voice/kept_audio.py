"""The audio of the latest prompts, kept for a while so that the backup model can hear them too (speech.py). In memory only:
it is never written to disk, logged or sent anywhere, and no route gives it out, only the text a model on this Mac makes of it.

A prompt's audio is what the main model was given for each of its phrases, the one with the wake phrase included, under its
heard id. It goes after the setting's minutes (speech.keep_minutes; 0 keeps none), when PROMPTS newer ones came from the same
endpoint, when all of it is over MAX_BYTES (the oldest first), when the microphone is muted or voice input goes off, and with
the process. Why it went is remembered, for a clear answer. Stdlib only, so tests/ can import it.
"""
import threading
import time
from collections import OrderedDict

PROMPTS = 8  # per endpoint
MAX_BYTES = 64 << 20  # over all endpoints: about 17 minutes of speech (16 kHz float32)
REASONS_KEPT = 200


class Gone(RuntimeError):
    """There is no audio for this prompt; the message says why."""


class KeptAudio:
    def __init__(self, minutes=0, clock=time.monotonic, prompts=PROMPTS, max_bytes=MAX_BYTES):
        self.minutes, self.clock, self.prompts, self.max_bytes = minutes, clock, prompts, max_bytes
        self.lock = threading.RLock()
        self.kept = OrderedDict()  # heard id -> {endpoint, until, bytes, clips}, oldest first
        self.why = OrderedDict()  # heard id -> why its audio is gone
        self.timer = None

    def keep(self, endpoint, hid, clips):
        """Keep a prompt's clips, [(phrase id, audio)] -> whether they are kept."""
        with self.lock:
            size = sum(audio.nbytes for _, audio in clips)
            if not self.minutes or not clips or size > self.max_bytes:
                self._note(hid, "keeping audio is off (Settings, Voice input)" if not self.minutes else
                           "no audio was kept for it" if not clips else "it was too long to keep")
                return False
            self.kept[hid] = {"endpoint": endpoint, "until": self.clock() + self.minutes * 60, "bytes": size, "clips": list(clips)}
            mine = [h for h, k in self.kept.items() if k["endpoint"] == endpoint]
            for old in mine[:-self.prompts]:
                self._drop(old, f"only the last {self.prompts} prompts of an endpoint are kept")
            while sum(k["bytes"] for k in self.kept.values()) > self.max_bytes:
                self._drop(next(iter(self.kept)), "newer prompts took its place")
            self._expire()
            return True

    def get(self, hid):
        """The prompt's clips. Raises Gone with why there are none."""
        with self.lock:
            self._expire()
            if hid in self.kept:
                return self.kept[hid]["clips"]
            raise Gone(self.why.get(hid) or "it is only kept in memory, and Dispatch was restarted since")

    def missing(self, hid):
        """Why there is no audio of this prompt, or None when there is."""
        try:
            self.get(hid)
        except Gone as e:
            return str(e)
        return None

    def forget(self, hid):
        with self.lock:
            self.kept.pop(hid, None)

    def clear(self, why, endpoint=None):
        """Drop all of it, or one endpoint's."""
        with self.lock:
            for hid in [h for h, k in self.kept.items() if endpoint in (None, k["endpoint"])]:
                self._drop(hid, why)

    def set_minutes(self, minutes):
        """A shorter time holds for what is kept already; a longer one only for what comes."""
        with self.lock:
            self.minutes = minutes
            if not minutes:
                self.clear("keeping audio was switched off")
            for k in self.kept.values():
                k["until"] = min(k["until"], self.clock() + minutes * 60)
            self._expire()

    def usage(self):
        with self.lock:
            return {"prompts": len(self.kept), "bytes": sum(k["bytes"] for k in self.kept.values())}

    # -- under the lock

    def _note(self, hid, why):
        self.why[hid] = why
        while len(self.why) > REASONS_KEPT:
            self.why.popitem(last=False)

    def _drop(self, hid, why):
        del self.kept[hid]
        self._note(hid, why)

    def _expire(self):
        """Drop what is past its time, and see to it that the next goes at its own, whether or not anybody asks."""
        now = self.clock()
        for hid in [h for h, k in self.kept.items() if k["until"] <= now]:
            self._drop(hid, f"its audio has expired (kept for {self.minutes} minutes)")
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if self.kept:
            self.timer = threading.Timer(max(0.05, min(k["until"] for k in self.kept.values()) - now), self._on_time)
            self.timer.daemon = True
            self.timer.start()

    def _on_time(self):
        with self.lock:
            self._expire()
