#!/usr/bin/python3 -I
"""What a Claude Code session of an agent is started with (its model, reasoning effort and prompt cache lifetime), and the places of
agents.

A place is where an agent's session is: a folder, whose own session it is, or a folder with the agent's id in brackets,
"/Users/me/notes [agent=sonnet]", for one of the other agents in that folder (agent_list.py). It is used wherever a folder names an agent (the
events, the pages, a worker's report_to); folder() gives the folder in it. The action of a new window has its options written the
same way, "claude:/Users/me/code [model=sonnet cache=1h]" (agent_list.settle).

A session that isn't the folder's own is told apart from the folder's other transcripts by the session ids it had: Claude Code runs
started() as its SessionStart hook (also after /clear), given to these sessions only, with --settings. They are kept in ROOT/<screen
name>/, with the place in "place".

Stdlib only: Claude Code runs it with the system Python, and work.py imports it.
"""
import json
import os
import re
import sys

KEYS = ("model", "effort", "cache")
EFFORTS = ("low", "medium", "high", "xhigh", "max")  # what claude --effort takes
EFFORT_NAMES = {"xhigh": "extra high"}
CACHES = {"5m": "5 minutes", "1h": "1 hour"}  # what Claude Code's promptCacheTtl takes
MODEL = re.compile(r"[A-Za-z][\w.:-]*(?:\[1m\])?")
SUFFIX = re.compile(r"\s+\[((?:(?:agent|model|effort|cache)=[^\s=]+\s*)+)\]\s*$")
ROOT = os.environ.get("DISPATCH_SESSIONS") or os.path.expanduser("~/.local/state/dispatch/sessions")
SESSION_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


# -- actions and places, as text

def split(text):
    """An action or a place -> (it without what is in the brackets, that as a dict)."""
    m = SUFFIX.search(text or "")
    if not m:
        return text, {}
    return text[:m.start()], dict(pair.split("=", 1) for pair in m[1].split())


def join(text, options):
    said = " ".join(f"{k}={options[k]}" for k in ("agent", *KEYS) if options.get(k))
    return f"{text} [{said}]" if said else text


def folder(place):
    return split(place)[0]


def real(place):
    """A place with its folder's ~ and symlinks resolved, to compare it with others."""
    path, own = split(str(place or ""))
    return join(os.path.realpath(os.path.expanduser(path)), own)


def given(options):
    """The options that are set, of a dict that may come from a file edited by hand. An empty one is Claude Code's own."""
    options = options if isinstance(options, dict) else {}
    return {k: options[k].strip() for k in KEYS if isinstance(options.get(k), str) and options[k].strip()}


# -- what claude is started with

def args(options):
    """claude's arguments for the model and the effort."""
    return [a for k in ("model", "effort") if options.get(k) for a in (f"--{k}", options[k])]


def settings(options):
    """The rest, for claude's --settings (for that session only). promptCacheTtl is the main conversation's: sub-agents have a setting
    of their own, which stays as it is."""
    return {"promptCacheTtl": options["cache"]} if options.get("cache") else {}


# -- checking them

def _or(names):
    return " or ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


def problem(options, models=None):
    """What is wrong with these options, in words, or None. models: claude_info.Models' answer; None when it isn't known: then a model
    is taken as it is written."""
    if any(not isinstance(options.get(k), (str, type(None))) for k in KEYS):
        return "the model, effort and cache are text"
    options = given(options)
    model, effort, cache = (options.get(k) for k in KEYS)
    rows = {m["value"]: m for m in models["models"]} if models else {}
    if model and (not MODEL.fullmatch(model) or rows and model not in rows and not model.startswith("claude-")):
        return f"there is no model {model!r}: choose " + (_or(list(rows)) if rows else "one Claude Code has, such as sonnet")
    if effort and effort not in EFFORTS:
        return f"there is no effort {effort!r}: choose {_or(EFFORTS)}"
    if cache and cache not in CACHES:
        return f"the prompt cache is kept 5m or 1h, not {cache!r}"
    row = (rows.get(model) if model else models["default"]) if models else None
    if row and effort and effort not in row["efforts"]:
        if not row["efforts"]:
            return f"{row['name']} has no effort levels: leave the effort at Claude Code's default"
        return f"{row['name']} has no {EFFORT_NAMES.get(effort, effort)} effort: choose {_or(row['efforts'])}"
    return None


# -- the sessions of a place with options

def hook_settings(name, python="/usr/bin/python3"):
    """The SessionStart hook for the session in the screen named name, as claude's settings have it."""
    import shlex
    command = " ".join(shlex.quote(a) for a in (python, "-I", os.path.abspath(__file__), "started", name, os.path.abspath(ROOT)))
    return {"SessionStart": [{"hooks": [{"type": "command", "command": command, "timeout": 10}]}]}


def keep(name, place):
    """Say which place the screen named name is, before it starts."""
    path = os.path.join(ROOT, name)
    os.makedirs(path, mode=0o700, exist_ok=True)
    with open(os.path.join(path, "place"), "w", encoding="utf-8") as f:
        f.write(place)


def place_of(name):
    """The place of the screen named name, or None for one that isn't a place with options."""
    try:
        with open(os.path.join(ROOT, name, "place"), encoding="utf-8") as f:
            return f.read().strip() or None
    except (OSError, ValueError):
        return None


def started(name, root, stdin=None):
    """The SessionStart hook. Says nothing and never fails: it only keeps the session's id."""
    try:
        sid = json.load(stdin or sys.stdin).get("session_id")
        if SESSION_ID.fullmatch(str(sid)) and re.fullmatch(r"[\w-]+", name):
            os.makedirs(os.path.join(root, name), mode=0o700, exist_ok=True)
            path = os.path.join(root, name, sid)
            with open(path, "a"):
                os.utime(path)
    except Exception:  # noqa: BLE001 -- a hook must not get in the session's way
        pass
    return 0


def sessions(name=None):
    """The session ids that the screen named name had, newest first; without a name, those of every place with options."""
    found = []
    try:
        for n in os.listdir(ROOT) if name is None else [name]:
            with os.scandir(os.path.join(ROOT, n)) as files:
                found += [(f.stat().st_mtime_ns, f.name) for f in files if SESSION_ID.fullmatch(f.name)]
    except OSError:
        pass
    return [sid for _, sid in sorted(found, reverse=True)]


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "started":
        sys.exit(started(sys.argv[2], sys.argv[3]))
    print("usage: claude_options.py started <screen name> <folder>  (Claude Code's SessionStart hook; JSON on stdin)", file=sys.stderr)
    sys.exit(2)
