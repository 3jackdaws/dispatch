"""Dispatch's own voice, heard by a room's microphone: which words of a transcript are what it was saying at the time.

Stdlib only, so tests/ can import it. The text spoken around a phrase comes from the speech engine (Spoken, fed by
tts.TTS), and the phrase is lined up with it word by word. Words count as Dispatch's when they follow each other the way
they were spoken, with some room for misheard ones (check.similar): one shared word, or the same few words in another
order, is what a person says too.
"""
import threading
from collections import deque
from functools import lru_cache

from .check import normalise, similar

LAG_SEC = 1.2  # speech is still heard this long after it was written: the speaker's buffer (Bluetooth most), and the
#                half second kept from before a phrase
KEEP = 30  # spoken jobs remembered
RUN = 3  # this many words in a row, as spoken, are Dispatch's voice
QUOTE = 4  # in what is dictated, this many: people answer with a few words of the question ("yes, restart it")
PHRASE_WORDS, PHRASE_SHARE = 5, 0.8  # a dictated phrase this long, with this much of it as spoken, is all Dispatch's

_similar = lru_cache(maxsize=20000)(similar)


class Spoken:
    """The speech played lately, sentence by sentence. A job (tts.Job) has began (time.time() its first sample went out),
    sentences ((text, the sample it starts at)), samples (how many were written) and rate; all go on being updated while it
    plays."""

    def __init__(self):
        self.jobs, self.lock = deque(maxlen=KEEP), threading.Lock()

    def add(self, job):
        with self.lock:
            self.jobs.append(job)

    def since(self, at):
        """The sentences that could be heard from `at` (time.time()) on, oldest first."""
        with self.lock:
            jobs = list(self.jobs)
        out = []
        for job in jobs:
            sentences, written = list(job.sentences), job.samples
            for i, (text, start) in enumerate(sentences):
                end = min(written, sentences[i + 1][1]) if i + 1 < len(sentences) else written
                if start < written and job.began + end / job.rate + LAG_SEC >= at:
                    out.append(text)
        return out


def _pairs(heard, spoken):
    """The best way to line up two word lists: {index in heard: index in spoken}, in the same order in both. A skipped word
    costs a little, so words that were spoken together stay together."""
    n, m = len(heard), len(spoken)
    score = [[0.0] * (m + 1) for _ in range(n + 1)]
    step = [[""] * (m + 1) for _ in range(n + 1)]
    best, at = 0.0, (0, 0)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            s = _similar(heard[i - 1], spoken[j - 1])
            options = [(0.0, ""), (score[i - 1][j] - 0.3, "u"), (score[i][j - 1] - 0.1, "l")]
            if s:
                options.append((score[i - 1][j - 1] + 2 * s - 0.5, "d"))
            score[i][j], step[i][j] = max(options, key=lambda o: o[0])
            if score[i][j] > best:
                best, at = score[i][j], (i, j)
    out, (i, j) = {}, at
    while step[i][j]:
        if step[i][j] == "d":
            i, j = i - 1, j - 1
            out[i] = j
        elif step[i][j] == "u":
            i -= 1
        else:
            j -= 1
    return out


class Match:
    """A transcript against the sentences spoken around it. runs: for each word of it (check.normalise), how many words
    the run of Dispatch's words it is in has: 0, not one of them."""

    def __init__(self, text, sentences):
        self.words = normalise(text)
        self.runs = [0] * len(self.words)
        spoken = normalise(" ".join(sentences))
        if not self.words or not spoken:
            return
        pairs = sorted(_pairs(self.words, spoken).items())
        run = []
        for t, s in [*pairs, (None, None)]:
            if run and (t is None or t - run[-1][0] > 2 or s - run[-1][1] > 3):
                same = sum(self.words[a] == spoken[b] for a, b in run)
                for a, _ in run:
                    self.runs[a] = len(run) if same >= 2 or len(run) < RUN else 0  # not just words that sound alike
                run = []
            if t is not None:
                run.append((t, s))

    def wake(self, start, count, skip=()):
        """The wake phrase at words start..start+count: "own" (Dispatch said it), "unsure" (it did say that word, and
        there's too little around it to tell), or "" (someone else). skip: which of its words a pattern's "*" stood for,
        from 0. Those can be anything, so also a misheard word of Dispatch's, and the others decide."""
        runs = [r for i, r in enumerate(self.runs[start:start + count]) if i not in skip]
        if not runs or not all(runs):
            return ""
        if min(runs) >= RUN:
            return "own"
        return "unsure" if len(self.words) - count < 2 else ""

    def phrase(self, start=0):
        """The words from start on, as dictated: "own" (all Dispatch's), "some" (a stretch of them is), or ""."""
        runs = self.runs[start:]
        own = [r >= QUOTE for r in runs]
        if len(own) >= PHRASE_WORDS and own[0] and own[-1] and sum(own) >= PHRASE_SHARE * len(own):
            return "own"
        return "some" if any(own) else ""
