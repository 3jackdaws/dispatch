"""A second opinion on each phrase: what the non-LLM model (Parakeet, voice/parakeet.py) heard, compared with what
Canary-Qwen heard. Stdlib only, so tests/ can import it.

Parakeet only writes what it hears, so where the two disagree, Canary is the one to doubt (it can invent fluent text
from noise). The agreement is a word error rate between the two texts, both normalised (lowercase, no punctuation),
that gives part credit for a near-miss: a word spelled or sounding nearly the same ("Lee" and "Lane", "requests" and
"request", "okay" and "ok") costs less than a whole word. It's over the longer of the two, so 1.0 is the same words
and 0.0 is nothing in common.
"""
import re
import threading
import time


def normalise(text):
    """The words of a text, lowercase, without punctuation: what the comparison counts."""
    return re.findall(r"[a-z0-9']+", str(text or "").lower())


def wer(ref, hyp):
    """Word error rate of hyp against ref (word lists): the edits (substitutions, insertions, deletions) over the words
    in ref. 0.0 when they match; above 1.0 is possible (more words than ref), so agreement clamps it."""
    if not ref:
        return 0.0 if not hyp else float(len(hyp))
    prev = list(range(len(hyp) + 1))  # edit distance by rows
    for i, r in enumerate(ref, 1):
        cur = [i]
        for j, h in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h)))
        prev = cur
    return prev[-1] / len(ref)


_SOUNDS = (("tch", "ch"), ("ph", "f"), ("th", "0"), ("sh", "x"), ("ch", "x"), ("ck", "k"), ("gh", ""), ("wr", "r"),
           ("kn", "n"), ("wh", "w"), ("qu", "kw"), ("x", "ks"))
NEAR = 0.5  # a pair of words less alike than this gets no part credit: it's just a different word


def sounds(word):
    """A rough phonetic key for a word (a simplified metaphone): its consonant sounds after the first letter, so words
    that sound alike share a key ("there", "their"; "lights", "lites")."""
    w = re.sub(r"[^a-z]", "", word.lower())
    for a, b in _SOUNDS:
        w = w.replace(a, b)
    w = re.sub(r"c(?=[eiy])", "s", w).replace("c", "k").replace("z", "s").replace("q", "k")
    w = w[:1] + re.sub(r"[aeiouy]", "", w[1:])
    return re.sub(r"(.)\1+", r"\1", w)


def _edits(a, b):
    """Levenshtein distance between two strings."""
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def similar(a, b):
    """How alike two normalised words are, 0.0 to 1.0: by spelling or by sound, whichever is closer; under NEAR is 0."""
    if a == b:
        return 1.0
    sa, sb = sounds(a), sounds(b)
    s = 1 - _edits(a, b) / max(len(a), len(b))
    if min(len(sa), len(sb)) >= 2:  # a key of one consonant ("see" is "s") matches far too many words: spelling only
        s = max(s, 1 - _edits(sa, sb) / max(len(sa), len(sb)))
    return s if s >= NEAR else 0.0


HOMOPHONE_MAX = 0.9  # two different spellings that sound alike score at most this: "same" is only the identical word
_ENDS = re.compile(r"[.!?][\"')\]]*$")  # a word that ends a sentence


def _words(text):
    """(word as written, key) for each word with letters or digits. The key is its normalised letters, so "Hello," is
    "hello" and "well-known" is "wellknown". Words that are only punctuation aren't compared."""
    out = []
    for w in str(text or "").split():
        key = "".join(normalise(w))
        if key:
            out.append((w, key))
    return out


def align(canary, parakeet):
    """One alignment of the two texts, as columns (canary word or None, parakeet word or None, similarity, status):
    status is "same" (the identical word), "near" (a near-miss, see similar), "differ" (paired, nothing alike),
    "canary-only" or "parakeet-only" (a word the other model didn't write). It's the backtrace of the soft edit
    distance the score is summed from, so the columns are the score's own work."""
    a, b = _words(canary), _words(parakeet)
    n, m = len(a), len(b)
    cost = [[0.0] * (m + 1) for _ in range(n + 1)]  # the least cost of lining up a[:i] with b[:j]
    move = [[""] * (m + 1) for _ in range(n + 1)]  # the step that gave it: diagonal (pair), up (canary-only), left
    sim = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        cost[i][0], move[i][0] = float(i), "u"
    for j in range(1, m + 1):
        cost[0][j], move[0][j] = float(j), "l"
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            s = similar(a[i - 1][1], b[j - 1][1])
            if a[i - 1][1] != b[j - 1][1]:
                s = min(s, HOMOPHONE_MAX)
            sim[i][j] = s
            options = [(cost[i - 1][j - 1] + 1 - s, "d"), (cost[i - 1][j] + 1, "u"), (cost[i][j - 1] + 1, "l")]
            cost[i][j], move[i][j] = min(options, key=lambda o: o[0])  # ties: the earlier option, a pair first
    cols = []
    i, j = n, m
    while i or j:
        step = move[i][j]
        if step == "d":
            s = sim[i][j]
            status = "same" if a[i - 1][1] == b[j - 1][1] else "near" if s > 0 else "differ"
            cols.append((a[i - 1][0], b[j - 1][0], round(s, 3), status))
            i, j = i - 1, j - 1
        elif step == "u":
            cols.append((a[i - 1][0], None, 0.0, "canary-only"))
            i -= 1
        else:
            cols.append((None, b[j - 1][0], 0.0, "parakeet-only"))
            j -= 1
    cols.reverse()
    return cols


def agreement(canary, parakeet):
    """How far the two texts agree, from 0.0 to 1.0: the similarities of the alignment's columns over their number, so
    the score and the highlighting are the same work. The same words are 1.0; a near-miss counts for part; a word one
    model didn't write counts for nothing. Two texts with no words at all agree."""
    cols = align(canary, parakeet)
    if not cols:
        return 1.0
    return sum(c[2] for c in cols) / len(cols)


def sentences(canary, parakeet):
    """The texts split into sentences, each with its Canary text, its Parakeet text and its own agreement: the columns
    of the alignment, cut after a word that ends a sentence in Canary's text. Where Canary has no sentence punctuation
    at all, Parakeet's is used. "from" and "to" are the sentence's columns in align(). A sentence is never empty."""
    cols = align(canary, parakeet)
    canary_punct = any(_ENDS.search(w) for w in str(canary or "").split())
    out, cur = [], []
    for k, c in enumerate(cols):
        cur.append(k)
        ends = (c[0] is not None and _ENDS.search(c[0])) or (not canary_punct and c[1] is not None and _ENDS.search(c[1]))
        if ends:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    result = []
    for idx in out:
        group = [cols[k] for k in idx]
        result.append({"canary": " ".join(c[0] for c in group if c[0]),
                       "parakeet": " ".join(c[1] for c in group if c[1]),
                       "agreement": round(sum(c[2] for c in group) / len(group), 3),
                       "from": idx[0], "to": idx[-1] + 1})
    return result


def signals(canary, parakeet, words):
    """Each word's confidence and volume, for the alignment's columns (align(canary, parakeet)): one [canary confidence,
    parakeet confidence, volume] per column, None where the column has no such word. words: Parakeet's words as the
    check stores them ({w, c, v, ...}, parakeet.words and levels), in the order of its text.

    Parakeet's confidence and volume are its word's own. Canary-Qwen gives neither (it's an LLM: no timestamps, and
    its token scores would mean a slower generate on the voice path), so a Canary word's confidence is how sure Parakeet
    was of the word it heard there, times how alike the two are: the word Parakeet heard too is Parakeet's confidence, a
    near-miss part of it, and a word Parakeet heard differently or not at all is 0. Its volume is that of the Parakeet
    word it's paired with (None when there isn't one). None when there are no words, or they don't line up with the
    text (a record from before they were kept, or a text that isn't the words')."""
    if not words:
        return None
    ws = [w for w in words if isinstance(w, dict) and "".join(normalise(w.get("w")))]
    keys = [k for _, k in _words(parakeet)]
    if len(ws) != len(keys) or any("".join(normalise(w["w"])) != k for w, k in zip(ws, keys)):
        return None
    out, j = [], 0
    for a, b, sim, _ in align(canary, parakeet):
        pc = vol = None
        if b is not None:
            pc, vol = ws[j].get("c"), ws[j].get("v")
            j += 1
        cc = None if a is None else 0.0 if pc is None else round(pc * sim, 3)
        out.append([cc, pc, vol])
    return out


def summary(canary, parakeet_text, mean_confidence=None, min_confidence=None, ms=None, model=None, words=None):
    """The check stored on a transcript record: Parakeet's text, its token confidences (None if the model doesn't give
    them), the agreement with Canary, whether Parakeet heard nothing, how long it took, and when Parakeet gives them,
    its words, each with its time span, confidence and loudness (parakeet.words and levels; see signals)."""
    out = {"text": str(parakeet_text or ""),
           "agreement": round(agreement(canary, parakeet_text), 3),
           "heard_nothing": not normalise(parakeet_text),
           "mean_confidence": None if mean_confidence is None else round(float(mean_confidence), 3),
           "min_confidence": None if min_confidence is None else round(float(min_confidence), 3),
           "ms": None if ms is None else round(float(ms)),
           "model": model}
    if words is not None:
        out["words"] = list(words)
    return out


class Pending:
    """A phrase's check that may still be coming (Parakeet runs on its own thread): set(check) when it's in, wait() for
    it, and then(fn) to have fn(check) called once it's in (at once, if it already is). canary: what Canary-Qwen heard."""

    def __init__(self, canary):
        self.canary, self.check = str(canary or ""), None
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.fns = []

    def set(self, check):
        with self.lock:
            self.check, fns, self.fns = check, self.fns, None
        self.done.set()
        for fn in fns:
            fn(check)

    def then(self, fn):
        with self.lock:
            if self.fns is not None:
                self.fns.append(fn)
                return
        fn(self.check)

    def wait(self, timeout):
        return self.check if self.done.wait(timeout) else None


def prompt_agreement(pending, timeout=1.0):
    """The agreement over the phrases of one prompt (Pending checks), waiting up to timeout in all for the ones still
    coming. None when none of them has Parakeet's text in time (Parakeet busy, failed or slow)."""
    deadline = time.monotonic() + timeout
    checked = [(p.canary, c["text"]) for p in pending
               if isinstance(c := p.wait(max(0.0, deadline - time.monotonic())), dict) and "text" in c]
    if not checked:
        return None
    return round(agreement(" ".join(a for a, _ in checked), " ".join(b for _, b in checked)), 3)
