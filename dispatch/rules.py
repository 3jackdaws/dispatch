"""The false-wake rules: whether a prompt that a wake phrase started on a room's microphone is sent, sent with a mark for the
agent to check first, or dropped. Stdlib only, so tests/ can import it. The pipeline applies them as a prompt is submitted
(voice/pipeline.py, submit); phones, and anything started or sent by hand, are exempt there.

  1. The wake phrase must start a sentence in either model's finished text. If not, the prompt is marked.
  2. The wake phrase is missing from the finished text, and the models agree less than MISSING_DROP: dropped.
  3. The models agree less than DROP: dropped.

What the microphone heard of Dispatch's own speech is left out before that (echo.py, pipeline.for_prompt and finish_phrase).
"""
import re

DROP = 20  # percent of agreement, rounded as it is shown
MISSING_DROP = 70
OPENERS = {"hey", "hi", "hello", "ok", "okay", "yeah", "yes", "yep", "um", "umm", "uh", "uhh", "er", "erm", "hmm", "mm", "ah",
           "oh", "so", "well", "alright", "no", "wait"}  # said before a wake phrase by someone who means it
OPENERS_MAX = 3
SENTENCE_END = re.compile(r"[.?!…][\"')\]”’]*(?:\s+|$)")
OWN_VOICE = "Dispatch's own voice: it was saying this at the time"
MAYBE_OWN_VOICE = "may be Dispatch's own voice"  # the mark of a prompt with some of it in it (echo.py)
MARKS = {"mid": "wake word mid-sentence", "missing": "wake word missing"}


def starts_sentence(before):
    """Whether what comes after `before` starts a sentence: nothing since the last one ended but a few openers."""
    words = re.findall(r"[\w']+", SENTENCE_END.split(before)[-1].lower())
    return len(words) <= OPENERS_MAX and all(w in OPENERS for w in words)


def wake_place(texts, spans):
    """Where the wake phrase is in the texts of the phrases that woke: "start" (of a sentence, in any of them), "mid" or
    "missing". spans(text) -> its wake phrases, as (start, end) (dictation.Commands.wake_spans)."""
    found = [(text, start) for text in texts for start, _ in spans(text)]
    if not found:
        return "missing"
    return "start" if any(starts_sentence(text[:start]) for text, start in found) else "mid"


def verdict(place, score):
    """(why the prompt is dropped, or None; the marks it is sent with). score: the agreement, 0.0 to 1.0, or None when a
    phrase of it wasn't checked: then nothing is dropped."""
    pct = None if score is None else round(score * 100)
    if pct is not None and pct < DROP:
        return f"the two models agree only {pct}% (under {DROP}%)", []
    if pct is not None and place == "missing" and pct < MISSING_DROP:
        return f"no wake word in the finished text, and the two models agree only {pct}% (under {MISSING_DROP}%)", []
    return None, [MARKS[place]] if place in MARKS else []
