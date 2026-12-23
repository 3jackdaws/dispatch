"""A second opinion on each phrase: what the non-LLM model (Parakeet, voice/parakeet.py) heard, compared with what
Canary-Qwen heard. Stdlib only, so tests/ can import it.

Parakeet only writes what it hears, so where the two disagree, Canary is the one to doubt (it can invent fluent text
from noise). The agreement is 1 minus the word error rate between the two texts, both normalised (lowercase, no
punctuation), so 1.0 is the same words and 0.0 is nothing in common.
"""
import difflib
import re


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


def agreement(canary, parakeet):
    """1 minus the word error rate between the two texts, from 0.0 to 1.0 (see the module)."""
    ref, hyp = normalise(canary), normalise(parakeet)
    if not ref and not hyp:
        return 1.0
    return max(0.0, 1.0 - wer(ref, hyp))


def diff(canary, parakeet):
    """The two texts word by word, with the words they don't share marked: {"canary": [[word, same], ...],
    "parakeet": [[word, same], ...]}. The words are as written (case and punctuation kept); "same" is about the
    normalised word, so "Hello," and "hello" agree."""
    a_words = str(canary or "").split()
    b_words = str(parakeet or "").split()
    a_norm = ["".join(normalise(w)) for w in a_words]  # a word's key: its normalised letters ("" for a lone mark)
    b_norm = ["".join(normalise(w)) for w in b_words]
    a_same, b_same = [False] * len(a_words), [False] * len(b_words)
    for block in difflib.SequenceMatcher(None, a_norm, b_norm, autojunk=False).get_matching_blocks():
        for k in range(block.size):
            a_same[block.a + k] = True
            b_same[block.b + k] = True
    return {"canary": [[w, s] for w, s in zip(a_words, a_same)],
            "parakeet": [[w, s] for w, s in zip(b_words, b_same)]}


def summary(canary, parakeet_text, mean_confidence=None, min_confidence=None, ms=None, model=None):
    """The check stored on a transcript record: Parakeet's text, its token confidences (None if the model doesn't give
    them), the agreement with Canary, whether Parakeet heard nothing, and how long it took."""
    return {"text": str(parakeet_text or ""),
            "agreement": round(agreement(canary, parakeet_text), 3),
            "heard_nothing": not normalise(parakeet_text),
            "mean_confidence": None if mean_confidence is None else round(float(mean_confidence), 3),
            "min_confidence": None if min_confidence is None else round(float(min_confidence), 3),
            "ms": None if ms is None else round(float(ms)),
            "model": model}
