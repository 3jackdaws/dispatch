"""The false-wake rule: a prompt that a wake phrase started on a room's microphone is sent with a mark, for the agent to check
first, when the wake phrase doesn't start a sentence in the finished text, or isn't there. It goes by the main model's text
alone, and drops nothing. Stdlib only, so tests/ can import it. The pipeline applies it as a prompt is submitted
(voice/pipeline.py, submit); phones, and anything started or sent by hand, are exempt there.

Until the backup model was only heard on request (speech_models.py), two more rules dropped a prompt that the two models
hardly agreed on. Records from then have those reasons.

What the microphone heard of Dispatch's own speech is left out before that (echo.py, pipeline.for_prompt and finish_phrase).
"""
import re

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


def marks(place):
    """The marks a prompt is sent with, for where its wake phrase is (wake_place)."""
    return [MARKS[place]] if place in MARKS else []
