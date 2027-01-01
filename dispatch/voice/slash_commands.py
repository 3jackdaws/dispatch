"""Slash commands typed in the Agent page's text box ("/clear", "/model sonnet", "/timer 10m tea"). OWN is the one list of
those Dispatch does itself; menu() gives the page what it offers, read() says what a typed text is.

- The ones for the session (/clear, /new, /model, /effort, /compact, /stop, /which-model) are session_commands.py's, so they
  are confirmed the same way and leave the defaults of other sessions alone. "/model sonnet" is never typed into Claude Code.
- /work, /workers and /timer are Dispatch's own and don't reach the session at all (service.Service.typed_slash).
- Skills and custom commands are the ones Claude Code lists for the agent's folder (claude_info.commands), and go to the
  session as typed. Of Claude Code's own commands only PROMPTS do: those that are a prompt to the model.
- Everything else is Refused, with the reason: the rest open a screen in the terminal, or could leave the session stuck, quit
  or logged out. So a new Claude Code command is refused until it is added here.

A text that starts with a path ("/Users/me/x has a typo", "/tmp is full") is an ordinary prompt.
"""
import os
import re
from collections import namedtuple

from .. import claude_options, schedule
from . import claude_info
from .session_commands import EFFORT_NAMES, EFFORTS, MODELS, Command

ABOUT_MAX = 110  # characters of a command's description in the menu

# kind: session_commands' kind, or work, workers, timer. choices: what can follow it. mac: only typed on the Mac itself
Own = namedtuple("Own", "name kind about hint choices mac aliases", defaults=("", (), False, ()))
OWN = [  # in the menu's order
    Own("clear", "clear", "Clear the conversation", aliases=("reset",)),
    Own("compact", "compact", "Summarise the conversation to free up context", "[what to keep]"),
    Own("model", "model", "Switch the model, for this session only", "<name>", (
        ("opus", "The newest Opus"), ("sonnet", "The newest Sonnet"), ("haiku", "The newest Haiku"),
        ("fable", "The newest Fable"), ("default", "The model new sessions start with"))),
    Own("effort", "effort", "Change the reasoning effort, for this session only", "<level>", (
        ("low", "Fastest"), ("medium", ""), ("high", ""), ("xhigh", "Extra high"), ("max", "Most thorough"))),
    Own("stop", "stop", "Stop what the agent is doing"),
    # A phone can't start a worker or add to the schedule by itself (docs/notes-viewer-security.md): mac
    Own("work", "work", "Start a worker in this folder, which reports back here", "<task>", mac=True),
    Own("workers", "workers", "Show the workers"),
    Own("timer", "timer", "Set a timer on this Mac's endpoint", "<time> [label]", mac=True),
    Own("new", "new", "Restart Claude Code with a new session"),
    Own("which-model", "which-model", "Say which model this session uses"),
]
BY_NAME = {name: o for o in OWN for name in (o.name, *o.aliases)}

# Claude Code's own commands that are a prompt to the model, like a skill (the others work the terminal)
PROMPTS = {"batch", "claude-api", "code-review", "dataviz", "debug", "fewer-permission-prompts", "init", "loop",
           "plugin-authoring", "run", "run-skill-generator", "schedule", "security-review", "simplify", "update-config", "verify"}
SOURCES = {"user", "project", "local", "plugin", "synced", "policy", "managed"}  # whose skills and commands are offered

# Claude Code's commands that it doesn't list, so that they get the right words (any other is unknown)
TERMINAL = set("""
add-dir agents allowed-tools app artifacts background bashes branch btw bug chrome config context copy cost desktop diff
doctor exit export extra-usage fast feedback fork help hooks ide install-github-app install-slack-app keybindings letter login
logout mcp memory mobile output-style passes permissions plan plugin plugins privacy-settings quit release-notes
remote-control remote-env rename resume continue rewind checkpoint sandbox settings skills stats status statusline stickers
tasks teleport terminal-setup theme tui upgrade usage vim voice web-setup
""".split())

NAME = re.compile(r"/([A-Za-z_][\w:.-]*)(?:\s+(.*))?", re.S)
MODEL = re.compile(r"(?:claude[- ])?(opus|sonnet|haiku|fable)(?:[- ]?(\d{1,2})(?:[.-](\d{1,2}))?)?(?:-\d{8})?", re.I)

# kind: one of OWN's, or "claude" (a skill or command for Claude Code: text is what to type). command: session_commands' own
Slash = namedtuple("Slash", "kind text command args", defaults=("", None, ()))


class Refused(ValueError):
    """It isn't run: str() says why, for the page, which keeps the text in the box."""


def _own_menu(o):
    return {"name": o.name, "about": o.about, "hint": o.hint, "aliases": list(o.aliases), "group": "dispatch",
            "choices": [{"name": n, "about": a} for n, a in o.choices]}


def _about(c):
    """A command's description for the menu: its short one, else the first sentence."""
    text = " ".join(str(c.get("menuDescription") or c.get("description") or "").split())
    text = text.removesuffix(str(c.get("descriptionEnding") or "")) if c.get("descriptionEnding") else text
    text = re.split(r"(?<=[a-z)][.!?])(?<!e\.g\.)(?<!i\.e\.) ", text, maxsplit=1)[0]
    return text if len(text) <= ABOUT_MAX else text[:ABOUT_MAX - 1].rstrip() + "…"


def _offered(c):
    """Whether a command of Claude Code's list is one to send: somebody's skill or command, or a prompt of its own."""
    if c["name"].lower() in BY_NAME or not NAME.fullmatch("/" + c["name"]):
        return False  # Dispatch's own goes first
    if c.get("builtin"):
        return c["name"] in PROMPTS
    return c.get("source") in SOURCES and c["name"].lower() not in TERMINAL


def menu(directory, mac=False, listing=None):
    """What the page offers for the agent in directory: {"commands": [{name, about, hint, aliases, choices, group
    ("dispatch" or "claude")}], "note": why the skills are missing, or None}."""
    rows, note = [_own_menu(o) for o in OWN if mac or not o.mac], None
    try:
        found = [c for c in (listing or claude_info.commands)(claude_options.folder(directory)) if _offered(c)]
        # the user's and the folder's first, then Claude Code's own and the ones from claude.ai
        order = {"project": 0, "local": 0, "user": 1, "plugin": 2}
        for c in sorted(found, key=lambda c: (order.get(c.get("source"), 3 if c.get("builtin") else 4), c["name"])):
            rows.append({"name": c["name"], "about": _about(c), "hint": str(c.get("argumentHint") or "")[:60],
                         "aliases": [a for a in c.get("aliases") or [] if isinstance(a, str)], "choices": [], "group": "claude"})
    except OSError as e:
        note = f"Skills can't be listed now: {e}"
    return {"commands": rows, "note": note}


def read(text, directory, mac=False, listing=None, exists=os.path.exists):
    """What a text typed to the agent in directory is: a Slash, or None for an ordinary prompt. Refused: a command that
    can't be run from here, or that doesn't exist. mac: typed on the Mac itself."""
    m = NAME.fullmatch(str(text or "").strip())
    if not m:
        return None  # not a command's name: a path, a date, "/ and"
    name, args = m[1], (m[2] or "").strip()
    own = BY_NAME.get(name.lower())
    if own:
        if own.mac and not mac:
            raise Refused(f"/{own.name} works on the Mac only.")
        return _own(own, args)
    if name.lower() in TERMINAL:
        raise Refused(_terminal(name))
    try:
        rows, failed = (listing or claude_info.commands)(claude_options.folder(directory)), None
    except OSError as e:
        rows, failed = [], e
    for same in (lambda a: a == name, lambda a: a.lower() == name.lower()):  # a phone may write "/Greet"
        c = next((c for c in rows if any(same(a) for a in (c["name"], *(c.get("aliases") or [])) if isinstance(a, str))), None)
        if c:
            break
    if c:
        if not _offered(c):
            raise Refused(_terminal(name))
        if c["name"] == "code-review" and re.search(r"\bultra\b", args):
            raise Refused("/code-review ultra asks for a confirmation on its screen, so it has to be run in the terminal.")
        typed = name if name in (c["name"], *(c.get("aliases") or [])) else c["name"]
        return Slash("claude", f"/{typed} {args}".strip())
    if exists("/" + name):
        return None  # "/tmp is full"
    if failed:
        raise Refused(f"/{name} can't be checked now: {failed}.")
    raise Refused(f"There is no command /{name} here. Type / to see the commands.")


def _terminal(name):
    return f"/{name} has to be run in the terminal, in the agent's own session."


def _own(own, args):
    line = " ".join(args.split())
    if own.kind == "model":
        return Slash("model", command=_model(line) if line else Command("which-model"))
    if own.kind == "effort":
        return Slash("effort", command=Command("effort", _effort(line)))
    if own.kind == "compact":
        return Slash("compact", command=Command("compact", line))
    if own.kind == "work":
        if not args:
            raise Refused("Say what the worker should do, such as /work find the notes with no title.")
        return Slash("work", args)
    if own.kind == "timer":
        return Slash("timer", args=_timer(line))
    if args:
        raise Refused(f"/{own.name} takes nothing after it.")
    return Slash(own.kind, command=None if own.kind == "workers" else Command(own.kind))


def _model(said):
    if said.lower() == "default":
        return Command("model", "default")
    m = MODEL.fullmatch(said)
    if not m:
        raise Refused(f"There is no model “{said[:40]}”: choose {', '.join(list(MODELS)[:-1])} or default.")
    return Command("model", m[1].lower(), ".".join(filter(None, m.groups()[1:])))


def _effort(said):
    level = next((name for name, words in EFFORTS.items() if re.fullmatch(words, said.lower())), None)
    if level:
        return level
    names = ", ".join(EFFORT_NAMES)
    raise Refused(f"There is no effort “{said[:40]}”: choose {names}." if said else f"Add a level: {names}.")


def _timer(said):
    """"10m tea", "1 hour 15 minutes for the oven", "5 eggs" (minutes) -> (seconds, label or None)."""
    words = said.split()
    low = [w.lower().rstrip(",") for w in words]
    n = 0
    while n < len(low) and re.fullmatch(r"(?:\d+[dhms])+|\d+:\d\d(?::\d\d)?", low[n]):  # "1h 30m"
        n += 1
    if n:
        seconds = sum(schedule.parse_duration(w) or 0 for w in low[:n])
    else:
        span = schedule._duration_span(low)
        if span and span[0] == 0:
            n = span[1]
        elif low and re.fullmatch(r"\d+(?:\.\d+)?", low[0]):
            n = 1
        seconds = schedule.parse_duration(" ".join(low[:n])) if n else None
    if not seconds:
        raise Refused("Give the time first, such as /timer 10m tea.")
    if seconds > schedule.MAX_TIMER_SEC:
        raise Refused("A timer is at most 24 hours.")
    rest = words[n + 1:] if n < len(low) and low[n] in ("for", "called") else words[n:]
    return seconds, " ".join(rest) or None
