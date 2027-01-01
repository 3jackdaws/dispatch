"""Voice dictation logic without the ML stack (stdlib only, so tests/ can import it).

A Dictation keeps what has been typed into the prompt in step with the transcript, correcting live
partials in place with backspaces. Commands parses a finished phrase into what it means.
"""
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from . import wake_pattern
from .wake_pattern import SPELLINGS, phrase_regex, words  # noqa: F401 -- SPELLINGS: session_commands.py has it from here

NEAR_WAKE_RATIO = 0.7  # a word this similar to a wake word is logged when it doesn't wake (Commands.near_wake)


# Punctuation said out loud -> the character. The speech model adds its own commas and periods around
# the words ("tests, question mark."), so those go too. Closers attach to the word before, openers to
# the word after, dashes to both.
CLOSERS = [("?", r"question mark"), ("!", r"exclamation (?:mark|point)"), (".", r"period|full stop"),
           (",", r"comma"), (";", r"semi-?colon"), (":", r"colon"), ("…", r"ellipsis|dot dot dot"),
           (")", r"close (?:paren|parenthesis|bracket)")]
OPENERS = [("(", r"open (?:paren|parenthesis|bracket)")]
DASHES = [("—", r"(?:em|m)[\s-]?dash")]
SENTENCE_END = "\ue000"  # marks an inserted . ? ! so the next word gets a capital
W = r"(?<![\w-])(?:{})(?![\w-])"  # a whole word: not part of "dashboard" or "comma-separated"
SPOKEN = ([(re.compile(r"[\s,.]*" + W.format(w) + r"[.,]*", re.I), ch + (SENTENCE_END if ch in ".?!" else ""))
           for ch, w in CLOSERS]
          + [(re.compile(W.format(w) + r"[.,]*\s*", re.I), ch) for ch, w in OPENERS]
          + [(re.compile(r"[\s,.]*" + W.format(w) + r"[.,]*\s*", re.I), ch) for ch, w in DASHES])
ATTACH_LEFT = ".?!,;:…)—"  # no space before these


def punctuate(text):
    """Turn spoken punctuation into characters: "run the tests question mark" -> "run the tests?"."""
    for pattern, ch in SPOKEN:
        text = pattern.sub(ch, text)
    text = re.sub(SENTENCE_END + r"(\s*)([a-z])", lambda m: m[1] + m[2].upper(), text)
    return text.replace(SENTENCE_END, "")


def join(text, more):
    """Two pieces of dictation as one, spaced the way punctuation wants."""
    if not text or not more:
        return text or more
    if more[0] in ATTACH_LEFT or text[-1] in "(—":
        return text + more
    return f"{text} {more}"


TYPE = "type"  # the wake action that dictates into the app in front; "claude:<dir>" opens Claude Code there


def wake_phrase(spec):
    """"hey claude=claude:~/code" -> ("hey claude", "claude:~/code"); without "=", the action is TYPE."""
    phrase, _, action = spec.partition("=")
    return phrase.strip(), action.strip() or TYPE


class Found(tuple):
    """What Commands.match found: (action, the wake phrase as said, the text after it). any_words: where in the phrase as said
    the words start that a pattern's "*" stood for."""
    any_words = ()


class Commands:
    """The wake phrases (plain ones or patterns, wake_pattern.py), each with its action, and the commands said while
    dictating."""

    def __init__(self, wake_phrases=(("hey claude", TYPE),), submit_word="submit"):
        self.wakes = [(re.compile(wake_pattern.regex(phrase) + r"[\s,.!?]*", re.I), action)
                      for phrase, action in wake_phrases if words(phrase)]
        self.submit_re = re.compile(r"[\s,]*\b" + phrase_regex(submit_word) + r"\b[\s,.!?]*$", re.I)
        self.submit_words = words(submit_word)
        self.wake_words = {w for phrase, _ in wake_phrases for w in wake_pattern.fixed_words(phrase)}

    def match(self, text, anywhere=True):
        """(action, the wake phrase as said, the text after it) for the first wake phrase in text (Found), or None if
        there is none (with anywhere=False: none at the start)."""
        found = [(m, action) for regex, action in self.wakes for m in [regex.search(text)] if m]
        if not found:
            return None
        m, action = min(found, key=lambda f: f[0].start())
        if not anywhere and m.start() > 2:
            return None
        out = Found((action, m[0].strip(" ,.!?"), text[m.end():]))
        out.any_words = wake_pattern.any_words(m)
        return out

    def wake_spans(self, text):
        """(start, end) of every wake phrase in text, in order."""
        return sorted(m.span() for regex, _ in self.wakes for m in regex.finditer(text))

    def near_wake(self, text):
        """The words in text that look like a wake word, whether or not they woke: for the log, to see
        what the speech model heard when a wake was missed or a false one came."""
        return [w for w in words(text)
                if any(SequenceMatcher(None, w, x).ratio() >= NEAR_WAKE_RATIO for x in self.wake_words)]

    def parse(self, phrase):
        """A finished phrase -> (kind, text). kind: "cancel", "scratch", "hold", "submit" (text without the submit
        word) or "text"; spoken commands only count as a phrase of their own. (The ones for an agent's session, such as
        "clear context", are session_commands.py's.)"""
        ws = words(phrase)
        if ws == ["cancel"]:
            return "cancel", ""
        if ws == ["scratch", "that"]:
            return "scratch", ""
        if [w for w in ws if w not in FILLERS] in HOLD_PHRASES:  # "hmm, let me think"
            return "hold", ""
        if ws and all(w in FILLERS for w in ws):
            return "text", ""  # "um": not worth typing
        stripped = self.submit_re.sub("", phrase)
        if stripped != phrase or (ws and ws == self.submit_words):
            return "submit", stripped.strip()
        return "text", phrase


HOLD_PHRASES = [["hold", "on"], ["hang", "on"], ["wait"], ["one", "sec"], ["one", "second"],
                ["give", "me", "a", "second"], ["let", "me", "think"]]  # no auto-submit until the submit word
FILLERS = {"um", "umm", "uh", "uhh", "er", "erm", "hmm", "mm", "ah"}
# A phrase ending in one of these is a thought still under way: "run the tests and"
TRAILING = FILLERS | {"and", "or", "but", "so", "because", "like", "then", "also", "plus", "if", "that", "which",
                      "who", "the", "a", "an", "my", "your", "this", "these", "those", "to", "of", "with", "for",
                      "in", "on", "at", "from", "about", "into", "than", "as", "when", "while", "is", "are", "was"}


def first_question(text):
    """A quick question's text up to its first question or exclamation mark: what's said after it in the same breath
    ("what day is it? and turn the music down") isn't part of it."""
    m = re.search(r"[?!](?=\s|$)", text)
    return text[:m.end()] if m else text


class AutoSubmit:
    """When to press Enter by itself once the speaker goes quiet. mode: "off", "smart", or seconds of silence.
    Smart waits a little after a finished sentence and longer after one that trails off ("and", "um", a comma)."""

    FINISHED, UNSURE, TRAILING = 2.0, 4.0, 8.0  # smart's waits, in seconds
    COUNTDOWN = 1.0  # shown on the HUD this long before sending: talking stops it

    def __init__(self, mode="off"):
        self.set(mode)

    def set(self, mode):
        mode = str(mode).strip().lower()
        self.mode = mode if mode in ("off", "smart") else min(60.0, max(1.5, float(mode)))

    def wait(self, text):
        """Seconds of silence after text before it's sent, or None: not by itself."""
        text = text.strip()
        if self.mode == "off" or not text:
            return None
        if self.mode != "smart":
            return self.mode
        ws = words(text)
        if text[-1] in ",;:—-(" or (ws and ws[-1] in TRAILING):
            return self.TRAILING
        return self.FINISHED if text[-1] in ".?!…" else self.UNSURE

    ASK_UNSURE, ASK_TRAILING = 1.0, 3.0  # a quick question that doesn't end like a sentence waits this long

    def ask_wait(self, text):
        """The wait for a quick question (an ask wake phrase), whatever the mode: 0 once it ends a sentence (the phrase's
        own end silence was the wait), a little longer when it might go on, None when there's nothing yet."""
        text = text.strip()
        if not text:
            return None
        ws = words(text)
        if text[-1] in ",;:—-(" or (ws and ws[-1] in TRAILING):
            return self.ASK_TRAILING
        return 0 if text[-1] in ".?!…" else self.ASK_UNSURE


class TalkButton:
    """A dial button for talking: hold it to dictate while it's down, or tap it to start or stop listening."""

    HOLD_SEC = 0.5  # pressed at least this long: a hold, so letting go stops listening

    def __init__(self):
        self.pressed_at = None  # when a press started listening

    def press(self, listening, now):
        """-> "listen" or "stop"."""
        if listening:
            self.pressed_at = None
            return "stop"
        self.pressed_at = now
        return "listen"

    def release(self, now):
        """True if this ends a hold, so listening should stop."""
        held = self.pressed_at is not None and now - self.pressed_at >= self.HOLD_SEC
        self.pressed_at = None
        return held


@dataclass
class Dictation:
    """What we've typed into the prompt. target needs type_text(s), backspace(n), enter(), prefix() and
    ready() -> bool (False while typing would go to the wrong app; nothing is typed then)."""

    target: object  # also prefix() -> the text that opens the prompt (targets.Targets)
    phrases: list = field(default_factory=list)  # finished phrases
    shown: str = ""  # exactly what we have typed into the prompt
    tail: str = ""  # what closes the prompt as it's sent (submit's tail), after the dictated text

    def committed(self):
        out = ""
        for p in filter(None, map(punctuate, self.phrases)):
            if out and out[-1] not in ATTACH_LEFT + "(" and p[0].isupper():
                out += "."  # the model often drops a phrase's final period
            elif out and out[-1] in ".?!":
                p = p[0].upper() + p[1:]  # e.g. after "question mark" said on its own
            out = join(out, p)
        return out

    def wanted(self, partial=""):
        """What the prompt should show: the committed phrases plus partial, opened by the target's prefix (nothing when
        there's no text)."""
        body = join(self.committed(), punctuate(partial))
        return self.target.prefix() + body + self.tail if body else ""

    def render(self, partial=""):
        """Make the prompt show the committed phrases plus partial. False if the target isn't ready."""
        want = self.wanted(partial)
        if want == self.shown:
            return True
        if not self.target.ready():
            return False
        common = 0
        for a, b in zip(self.shown, want):
            if a != b:
                break
            common += 1
        self.target.backspace(len(self.shown) - common)
        self.target.type_text(want[common:])
        self.shown = want
        return True

    def behind(self):
        """True if the prompt doesn't show everything dictated yet (the target wasn't ready)."""
        return self.wanted() != self.shown

    def forget(self):
        """Start afresh, leaving what was typed where it is (dictation moves to another app)."""
        self.phrases.clear()
        self.shown = ""

    def scratch(self):
        """Drop the last phrase; returns it."""
        dropped = self.phrases.pop() if self.phrases else None
        self.render()
        return dropped

    def clear(self):
        self.phrases.clear()
        return self.render()

    def submit(self, tail=""):
        """Press Enter on what's dictated, with tail added after it (e.g. the heard tag). False (and nothing changes)
        if the target isn't ready."""
        self.tail = tail
        ok = self.render() and self.target.ready()
        self.tail = ""
        if not ok:
            self.render()  # take the tail back off
            return False
        if self.shown:
            self.target.enter()
        self.phrases.clear()
        self.shown = ""
        return True
