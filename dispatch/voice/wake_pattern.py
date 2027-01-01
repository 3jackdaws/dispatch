"""Wake phrases as patterns: one entry that hears several wordings (stdlib only, so tests/ can import it).

  (hey|okay) claude     one of these
  [hey] claude          may be left out; [hey|okay] is one of these or nothing
  hey * claude          any one word

A phrase with none of ( ) [ ] | * in it is a plain one, matched word by word as it always was. A pattern is spelled out into its
wordings, at most MAX_WORDINGS of up to MAX_WORDS words, and each is matched as a plain phrase is, misheard spellings too. So a
pattern costs no more than that many plain phrases, whatever it nests: nothing in it repeats, so nothing can backtrack for long.
"""
import re
from functools import lru_cache

# How the speech model tends to spell words that matter for wake and command phrases.
SPELLINGS = {"claude": r"claude|claud|clawed|clawd|cloud|clod|klaud|klod|clyde"}
ANY = "*"
ANY_WORD = r"((?>\w+(?:['’]\w+)*))"  # a whole word ("it's"), in a group of its own (see any_words)
SYNTAX = re.compile(r"[()\[\]|*]")
TOKEN = re.compile(r"[()\[\]|*]|[a-z0-9'-]+")
STRANGE = re.compile(r"[^a-z0-9\s,'()\[\]|*-]")
TOUCHING = re.compile(r"[a-z0-9'*-][(\[*]|[)\]*][a-z0-9'(\[-]")  # comput*, claude(s): only whole words are matched
MAX_CHARS, MAX_WORDS, MAX_WORDINGS = 200, 8, 100  # (8 words are about the 3 s in which an idle microphone looks for one)


def words(text):
    return re.findall(r"[a-z0-9']+", text.lower())


def is_pattern(phrase):
    return bool(SYNTAX.search(phrase))


def _joined(starts, ends):
    """Every wording of starts followed by every one of ends."""
    out = list(dict.fromkeys(a + b for a in starts for b in ends))
    if len(out) > MAX_WORDINGS:
        raise ValueError(f"it has more than {MAX_WORDINGS} wordings: make it shorter, or use two wake phrases")
    if any(len(w) > MAX_WORDS for w in out):
        raise ValueError(f"a wake phrase can be {MAX_WORDS} words long at most")
    return out


def _choices(tokens, closer=None):
    """The wordings up to closer (None: the end), taking tokens (last one first) as it goes."""
    out, now, empty = [], [()], True
    while True:
        tok = tokens.pop() if tokens else None
        if tok in (None, "|", ")", "]"):
            if tok != "|" and tok != closer:
                raise ValueError(f"“{'(' if closer == ')' else '['}” is never closed" if closer else f"“{tok}” closes nothing")
            if empty:
                raise ValueError("there is nothing on one side of a “|”, or between brackets: put optional words in [ ]")
            out += now
            if tok != "|":
                return list(dict.fromkeys(out))
            now, empty = [()], True
            continue
        if tok == "(":
            now = _joined(now, _choices(tokens, ")"))
        elif tok == "[":
            now = _joined(now, [*_choices(tokens, "]"), ()])
        elif tok == ANY:
            now = _joined(now, [(ANY,)])
        else:
            now = _joined(now, [tuple(words(tok))])
        empty = False


@lru_cache(maxsize=256)
def wordings(phrase):
    """A pattern's wordings, each a tuple of words and ANY, as written from left to right. ValueError, in words for the
    Settings page, when it can't be read, or could match nothing or anything."""
    text = phrase.lower()
    if len(text) > MAX_CHARS:
        raise ValueError(f"it is longer than {MAX_CHARS} characters")
    if m := STRANGE.search(text):
        raise ValueError(f"“{m[0]}” can't be used with ( ) [ ] | *: only letters a to z, numbers, spaces, commas, ' and -")
    if TOUCHING.search(text):
        raise ValueError("put a space around ( ), [ ] and *: they stand for whole words, not parts of one")
    found = _choices([t for t in TOKEN.findall(text) if t in "()[]|*" or re.search(r"[a-z0-9]", t)][::-1])
    if () in found:
        raise ValueError("everything in it is optional, so it could match nothing: leave one word outside the [ ]")
    if any(set(w) == {ANY} for w in found):
        raise ValueError("it could match any word at all: “*” needs a word of your own before it")
    if any(w[0] == ANY for w in found):
        raise ValueError("it could start with “*”, so it would be heard in the middle of a sentence: start it with a word of your own")
    if any(w[:n] in found for w in found for n in range(len(w)) if set(w[n:]) == {ANY}):
        raise ValueError("an optional “*” at the end would take the first word of what you say next: leave it out")
    return found


def problem(phrase):
    """Why a wake phrase can't be used, in words, or None if it can."""
    if not is_pattern(phrase):
        return None if re.search(r"[a-z0-9]", phrase.lower()) else "it has no word to listen for (letters a to z, or numbers)"
    try:
        wordings(phrase)
    except ValueError as e:
        return str(e)
    return None


def _wordings(phrase):
    """wordings, with a plain phrase as its only one, and so is one from a hand-edited config that can't be read."""
    return [tuple(words(phrase))] if not is_pattern(phrase) or problem(phrase) else wordings(phrase)


def phrase_regex(phrase):
    """A plain phrase's words, with anything but words between them."""
    return _regex(words(phrase))


def _regex(ws):
    return r"\W+".join(ANY_WORD if w == ANY else f"(?:{SPELLINGS.get(w, re.escape(w))})" for w in ws)


def regex(phrase):
    """The regex of a wake phrase, plain or a pattern, to use with re.I. The longest wording that fits is the one taken."""
    longest = sorted(_wordings(phrase), key=lambda w: (-len(w), w.count(ANY)))
    return r"\b(?:" + "|".join(map(_regex, longest)) + r")\b"


def any_words(m):
    """Where the words that a “*” matched start, in a match of a regex(): offsets from the start of the match."""
    return [m.start(i) - m.start() for i in range(1, m.re.groups + 1) if m.start(i) >= 0]


def fixed_words(phrase):
    """The words written in a wake phrase, without its “*”s."""
    return {w for ws in _wordings(phrase) for w in ws if w != ANY}


def spoken(phrase, any_word="…"):
    """What can be said for a wake phrase: a plain one as it is written, a pattern's wordings, with any_word for a “*”."""
    if not is_pattern(phrase):
        return [phrase]
    return [" ".join(any_word if w == ANY else w for w in ws) for ws in _wordings(phrase)]


def example(phrase):
    """One wording to tell somebody to say: the first without a “*”, if there is one."""
    said = spoken(phrase)
    return next((s for s in said if "…" not in s), said[0])
