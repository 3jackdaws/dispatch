"""What is said while an endpoint's hold-to-talk keys are held (hold_key.py) is for that endpoint only. The other rooms'
microphones may hear it too: their pipelines ask here (Held.match) whether a wake phrase or a phrase of theirs is that speech,
and leave it out. Somebody else's in another room still counts, also while the keys are held.

It goes by the words: the held microphone's audio of the same moments is transcribed, only when another room has something to
compare, and lined up with what that room heard (echo.Match). Audio is kept in memory only, and not for long. Stdlib only, so
tests/ can import it.
"""
import math
import threading
import time
from collections import deque

from . import echo

KEEP_SEC = 45.0  # the longest phrase of a room, and more
LINGER_SEC = 35.0  # after the hold, a room may still be finishing a phrase that began in it
LAG_SEC = 1.0  # the two microphones, and what of each has been read, are this far apart at most
SHARE = 0.6  # with this much of its words in the held speech, a phrase is that speech


class Match:
    """A room's transcript against the held speech of the same moments, in the room named `room`."""

    def __init__(self, room, text, held):
        self.room, self.runs = room, echo.Match(text, [held]).runs

    def all(self):
        """Whether the transcript is the held speech."""
        return bool(self.runs) and sum(r > 0 for r in self.runs) >= SHARE * len(self.runs)

    def wake(self, start, count, skip=()):
        """Whether the wake phrase at words start..start+count is: the held microphone heard it too, or most of the rest.
        skip: as in echo.Match.wake."""
        runs = [r for i, r in enumerate(self.runs[start:start + count]) if i not in skip]
        return bool(runs) and all(runs) or self.all()


class Held:
    """The hold under way, or the last one: shared by the endpoints' pipelines, each in a thread of its own."""

    def __init__(self, block_sec, now=time.monotonic):
        self.block_sec, self.now, self.lock = block_sec, now, threading.Lock()
        self.pipe, self.blocks, self.ended = None, deque(maxlen=math.ceil(KEEP_SEC / block_sec)), None

    def begin(self, pipe, blocks):
        """pipe's keys are held; blocks: its audio since they were pressed."""
        with self.lock:
            self.pipe, self.ended = pipe, None
            self.blocks.clear()
            self.blocks.extend(blocks)

    def add(self, pipe, block):
        with self.lock:
            if self.pipe is pipe and self.ended is None:
                self.blocks.append(block)

    def end(self, pipe):
        with self.lock:
            if self.pipe is pipe and self.ended is None:
                self.ended = self.now()

    def elsewhere(self, pipe):
        """Whether another endpoint's keys are held now."""
        with self.lock:
            return self.pipe not in (None, pipe) and self.ended is None

    def audio(self, pipe, seconds):
        """(the room, its blocks) of another endpoint's hold in the last `seconds`, or None."""
        with self.lock:
            if self.pipe in (None, pipe):
                return None
            unread = []
            if self.ended is not None:
                ago = self.now() - self.ended
                if ago > LINGER_SEC:
                    self.pipe = None
                    self.blocks.clear()
                    return None
                seconds -= ago
            else:  # what its pipeline hasn't come to yet
                with self.pipe.audio.mutex:
                    unread = list(self.pipe.audio.queue)
            count = math.ceil((seconds + LAG_SEC) / self.block_sec)
            return (self.pipe.name, [*self.blocks, *unread][-count:]) if count > 0 else None

    def match(self, pipe, text, seconds, transcribe):
        """The Match of what pipe heard in the last `seconds`, or None: nothing was held elsewhere, or nothing said there.
        transcribe(blocks) -> text."""
        found = self.audio(pipe, seconds) if text else None
        if not found or not found[1]:
            return None
        held = transcribe(found[1])
        return Match(found[0], text, held) if held else None
