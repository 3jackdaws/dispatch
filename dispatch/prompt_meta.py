#!/usr/bin/python3 -I
"""Where a prompt to a Claude Code session came from, told to Claude as hook context instead of typed into the prompt.

Dispatch builds a prompt as `[from Office] what time is it [heard 3fa9c2: unchecked, second opinion on request]`
(targets.origin_tag, pipeline.heard_tail). Just before it
types one into a session (agent.Agent.send), split() takes the tags off and write() keeps them in PENDING, with the
prompt's own words and the session's directory. Only the words are typed, so the user's message is what they said.

Claude Code then runs the UserPromptSubmit hook (`dispatch hook prompt`, in ~/.claude/settings.json) with the prompt
as JSON on stdin. hook() finds the record for that prompt (the same words, whitespace aside, in the same directory or a folder in it,
written in the last MAX_AGE_SEC; each is used once) and prints its context, which reaches Claude next to the prompt:

  Dispatch: from Office · heard 4c26f5 · unchecked · second opinion: dispatch heard 4c26f5 --second
  Dispatch: from Office · heard 4c26f5 · unchecked · check: wake word mid-sentence · second opinion: ...  (look first: rules.py)
  Dispatch: from Phone      (typed there)

"unchecked": one model heard it, and nothing compared its text with another's. The second opinion part is there when the
prompt's audio is kept and a backup model is chosen. Prompts from before that was on request have "94% agree" in its place.

and which Claude Code keeps in the transcript as an attachment (hook_additional_context). Nothing matches a prompt
typed at the keyboard: it prints nothing. It never blocks or fails a prompt: any error, and it prints nothing.

Stdlib only: bin/dispatch runs it with the system Python, and the service imports it.
"""
import fcntl
import json
import os
import re
import sys
import time

PENDING = os.environ.get("DISPATCH_PROMPT_META") or os.path.expanduser("~/Library/Caches/com.ian.dispatch/prompt-meta.json")
MAX_AGE_SEC = 600  # a prompt typed while Claude is busy is queued, and only submitted when its turn ends
KEEP = 50  # records kept at most

FROM = re.compile(r"^\s*\[from ([^\]]+)\]\s*")
CAN_ASK = ", second opinion on request"  # in the tag, when an agent can have one
HEARD = re.compile(r"\s*\[heard (?:([0-9a-f]+): (?:(\d+)% agree|unchecked)(?:, check: ([^\]]+?))?(" + CAN_ASK + r")?|unchecked)\]\s*$")
# the context hook() prints, read back from a transcript (agent.messages, agent_view)
CONTEXT = re.compile(r"^Dispatch: from (.+?)(?: · (?:heard ([0-9a-f]+) · )?(?:(\d+)% agree|(unchecked))(?: · check: (.+?))?"
                     r"( · second opinion: .+)?)?$")


def split(text):
    """A prompt as Dispatch builds it -> (its words, meta or None). meta: {"endpoint", "heard" (the id, or None),
    "agree" (percent, or None), "spoken" (it had a heard tag, checked or not), and "check", what the agent should check before
    acting (rules.py), when it is marked, and "ask" when a second opinion can be asked for}."""
    text = str(text or "")
    f = FROM.match(text)
    if not f:
        return text, None
    rest = text[f.end():]
    h = HEARD.search(rest)
    words = rest[:h.start()] if h else rest
    return words.strip(), {"endpoint": f[1].strip(), "heard": h[1] if h else None,
                           "agree": int(h[2]) if h and h[2] else None, "spoken": bool(h),
                           **({"check": h[3]} if h and h[3] else {}), **({"ask": True} if h and h[4] else {})}


def context(meta):
    """meta -> the line Claude gets, e.g. "Dispatch: from Office · heard 4c26f5 · unchecked"."""
    parts = [f"from {meta['endpoint']}"]
    if meta.get("heard"):
        parts.append(f"heard {meta['heard']}")
    if meta.get("agree") is not None:
        parts.append(f"{meta['agree']}% agree")
    elif meta.get("spoken"):
        parts.append("unchecked")
    if meta.get("check"):
        parts.append(f"check: {meta['check']}")
    if meta.get("ask") and meta.get("heard"):
        parts.append(f"second opinion: dispatch heard {meta['heard']} --second")
    return "Dispatch: " + " · ".join(parts)


def parse(line):
    """A context line -> its meta, as split gives it; None for any other text."""
    m = CONTEXT.match(str(line or "").strip())
    if not m:
        return None
    return {"endpoint": m[1], "heard": m[2], "agree": int(m[3]) if m[3] else None, "spoken": bool(m[3] or m[4]),
            **({"check": m[5]} if m[5] else {}), **({"ask": True} if m[6] else {})}


def _norm(text):
    return " ".join(str(text or "").split())


def _in_dir(directory, cwd):
    """cwd is the session's directory or a folder in it: a `cd` in the session moves the cwd its hook is given."""
    if not directory or not cwd:
        return True
    top, here = (os.path.realpath(os.path.expanduser(d)) for d in (directory, cwd))
    return here == top or here.startswith(top.rstrip(os.sep) + os.sep)


class _Locked:
    """PENDING's records, read and written back under a lock (the service writes, each session's hook reads)."""

    def __init__(self, path):
        self.path = path

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.f = open(self.path, "a+", encoding="utf-8")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        self.f.seek(0)
        try:
            records = json.loads(self.f.read() or "[]")
        except ValueError:
            records = []
        self.records = [r for r in records if isinstance(r, dict)] if isinstance(records, list) else []
        return self

    def save(self):
        self.f.seek(0)
        self.f.truncate()
        self.f.write(json.dumps(self.records[-KEEP:]))
        self.f.flush()

    def __exit__(self, *exc):
        self.f.close()  # and the lock with it


def write(words, meta, directory=None, path=None, now=None):
    """Keep meta for the prompt words about to be typed into the session in directory."""
    now = time.time() if now is None else now
    with _Locked(path or PENDING) as p:
        p.records = [r for r in p.records if now - r.get("at", 0) < MAX_AGE_SEC]
        p.records.append({**meta, "prompt": _norm(words), "dir": directory, "at": now})
        p.save()


def take(prompt, cwd=None, path=None, now=None):
    """The meta written for this prompt in cwd, taken off the list so it's used once; None if there is none."""
    now = time.time() if now is None else now
    words = _norm(prompt)
    with _Locked(path or PENDING) as p:
        live = [r for r in p.records if now - r.get("at", 0) < MAX_AGE_SEC]
        hit = next((r for r in live if r.get("prompt") == words and _in_dir(r.get("dir"), cwd)), None)
        if hit is not None:
            live.remove(hit)
        if hit is not None or len(live) != len(p.records):
            p.records = live
            p.save()
    return hit


def hook(stdin=sys.stdin, stdout=sys.stdout, path=None):
    """The UserPromptSubmit hook: the context for the prompt on stdin, if Dispatch sent it. Always exits 0."""
    try:
        payload = json.load(stdin)
        meta = take(payload.get("prompt"), payload.get("cwd"), path) if isinstance(payload, dict) else None
        if meta and meta.get("endpoint"):
            stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                            "additionalContext": context(meta)}}))
    except Exception:  # noqa: BLE001 - a hook must never fail a prompt
        pass
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["hook"]:
        sys.exit(hook())
    print("usage: prompt_meta.py hook  (Claude Code's UserPromptSubmit hook; JSON on stdin)", file=sys.stderr)
    sys.exit(2)
