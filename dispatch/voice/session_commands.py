"""Session commands: what is said to an agent's Claude Code session itself ("clear context", "switch to sonnet"), which
Dispatch does in the session's screen instead of sending it as a prompt.

match() says whether a prompt is one: only when it is the whole prompt, so a sentence with "clear" or "model" in it is
still a prompt. SPECS is the one list of them: the words, and what they do. run() does one on an agent.Agent and
returns a Result only once Claude Code has confirmed it (its transcript, or its own session file, Agent.info); anything
else raises Failed with the reason. A command waits for the turn under way to end, except "stop", which ends it, and
"which model", which only reads. While the session has a permission or a question open (asks.py) only those two and "new session" are
done: another is refused with ASKED, as its Enter would answer the question.

/model and /effort with a name on the line also save it as the default of every new Claude Code session, so a spoken
switch goes through their menus instead, with the "use this session only" key. Written for Claude Code 2.1.352.
"""
import json
import os
import re
from collections import namedtuple

from . import agent as agents
from .dictation import FILLERS, SPELLINGS, words

SETTINGS = os.path.expanduser("~/.claude/settings.json")
STEP_SEC = 0.25  # how often the screen or the transcript is read while waiting for something
MENU_SEC = 8  # for a menu to open, a key to move it
CONFIRM_SEC = 20  # for Claude Code to say it did it (not counting a turn that started meanwhile)
TURN_SEC = 10 * 60  # a command waits this long for the turn under way to end
COMPACT_SEC = 5 * 60
ANSWER_SEC = 10  # Claude Code waiting this long for an answer on its screen isn't going to be ready by itself
UP, DOWN, RIGHT, LEFT, ENTER, SESSION_ONLY = "\033[A", "\033[B", "\033[C", "\033[D", "\r", "s"
ASKED = "Claude has a question open. Answer it first, or say stop or new session."
CLEAR_LINE = "\025" * 20  # Ctrl-U: the text in the message box, a line each

Command = namedtuple("Command", "kind arg version", defaults=("", ""))  # arg: the model or effort; version: "5.5" or ""
Result = namedtuple("Result", "title spoken detail", defaults=("",))  # title: for the pages; spoken: said aloud


class Failed(Exception):
    """The command wasn't done, or nothing confirmed it: str() says why, in words that can be spoken."""


# -- the words

MODELS = {"opus": "opus|opis|opes", "sonnet": "sonnets?|sonet", "haiku": "haikus?|hai ku|hi ku|high ku",
          "fable": "fables?|fabel", "default": "default"}
EFFORTS = {"low": "low|lowest", "medium": "medium|normal", "high": "high", "xhigh": "extra high|x high|xhigh|very high",
           "max": "max|maximum|highest"}
DIGITS = {w: str(i) for i, w in enumerate("zero one two three four five six seven eight nine".split())}


def _names(table, group):
    return "(?:" + "|".join(f"(?P<{group}_{name}>{said})" for name, said in table.items()) + ")"


_DIGIT = r"\d|" + "|".join(DIGITS)
_CLAUDE = rf"(?:{SPELLINGS['claude']})"
_MODEL = (rf"(?:the |my |your )?(?:{_CLAUDE} )?{_names(MODELS, 'model')}"
          rf"(?: (?P<major>{_DIGIT})(?:(?: point| dot)? (?P<minor>{_DIGIT}))?)?(?: model)?")
_EFFORT = _names(EFFORTS, "effort")
_LEVEL = r"(?:the |your )?(?:reasoning |thinking )?effort(?: level)?"
_CONTEXT = r"(?:the |my |your |this )?(?:context|conversation|session|chat)(?: window| history)?"

Spec = namedtuple("Spec", "kind doing failed says")  # doing, failed: titles; says: patterns the whole prompt must match
SPECS = [
    Spec("clear", "Clearing the session", "Session not cleared", [rf"(?:clear|reset|wipe)(?: out)? {_CONTEXT}"]),
    Spec("new", "Starting a new session", "No new session", [
        r"(?:(?:start|open|begin|make|create) )?(?:a |the )?(?:new|fresh) (?:session|conversation|chat)",
        rf"restart (?:the |this |your )?(?:session|{_CLAUDE}(?: code)?)"]),
    Spec("model", "Switching the model", "Model not changed", [
        rf"(?:switch|change|set|swap)(?: (?:the |your )?model)?(?: back| over)? to {_MODEL}",
        rf"use {_MODEL}(?: instead)?"]),
    Spec("which-model", "Checking the model", "Model not known", [
        r"(?:what|which) model (?:are you|is this|is this session|am i|are we)(?: (?:using|running|running on|on|talking to))?",
        r"(?:what|which) model is (?:in use|active|selected)", r"(?:what's|what is|which is) (?:the |your )(?:current )?model",
        r"current model"]),
    Spec("effort", "Changing the effort", "Effort not changed", [
        rf"(?:set|switch|change|turn) {_LEVEL} (?:to |up to |down to )?{_EFFORT}", rf"{_LEVEL} {_EFFORT}",
        rf"(?:use |switch to |set )?{_EFFORT} effort"]),
    Spec("compact", "Compacting the context", "Not compacted", [rf"compact(?: {_CONTEXT})?"]),
    Spec("stop", "Stopping", "Not stopped", [
        rf"stop(?: it| that| working| {_CLAUDE}| the agent| what you're doing)?", rf"interrupt(?: it| that| {_CLAUDE}| the agent)?"]),
]
BY_KIND = {s.kind: s for s in SPECS}
NOW = {"stop", "which-model"}  # done at once, whatever the session is doing and whatever is queued for it
_POLITE = re.compile(r"^(?:(?:please|ok|okay|now|(?:can|could|would|will) you) )+|(?: (?:please|now|for me|thanks|thank you))+$")


def match(text):
    """The Command a whole prompt is, or None: then it is an ordinary prompt."""
    said = " ".join(w for w in words(str(text or "").replace("’", "'")) if w not in FILLERS)
    said = _POLITE.sub("", said)
    for spec in SPECS:
        for pattern in spec.says:
            m = re.fullmatch(pattern, said)
            if m:
                got = {k: v for k, v in m.groupdict().items() if v}
                arg = next((k.split("_", 1)[1] for k in got if k.startswith(("model_", "effort_"))), "")
                if arg == "default" and "model" not in said.split():
                    return None  # "use the default"
                version = ".".join(DIGITS.get(got[k], got[k]) for k in ("major", "minor") if k in got)
                return Command(spec.kind, arg, version)
    return None


# -- names of models

def family(name):
    """"claude-opus-5-5", "Opus 5.5 (default)", "opus[1m]" -> "opus"; "" for a name with none of them."""
    m = re.search(r"opus|sonnet|haiku|fable", str(name or ""), re.I)
    return m[0].lower() if m else ""


def version(name):
    """"claude-opus-5-5-20260301", "Opus 5.5" -> "5.5"; "" for a name without one ("opus")."""
    m = re.search(r"(?:opus|sonnet|haiku|fable)[ -](\d{1,2})(?:[.-](\d{1,2})(?!\d))?", str(name or ""), re.I)
    return ".".join(filter(None, m.groups())) if m else ""


def _fits(name, asked):
    """Whether a model's name is of the version asked for ("5" is any 5.x, "" any)."""
    return not asked or f"{version(name)}.".startswith(f"{asked}.")


def model_name(name):
    """A model's name as it is shown and said: "claude-opus-5-5" -> "Opus 5.5"; one it doesn't know, as it is."""
    return f"{family(name).title()} {version(name)}".strip() or str(name or "").strip()


def default_model():
    """The model new Claude Code sessions start with, if the user has set one (their settings.json), else ""."""
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return str(json.load(f).get("model") or "")
    except (OSError, ValueError, AttributeError):
        return ""


# -- what Claude Code says: its transcript

_OUTPUT = re.compile(r"<local-command-(stdout|stderr)>(.*?)</local-command-\1>", re.S)


def _local(entry):
    """(the slash command's name or None, its output or None) of a transcript line written for one."""
    content = (entry.get("message") or {}).get("content") if entry.get("type") == "user" else (
        entry.get("content") if entry.get("subtype") == "local_command" else None)
    if not isinstance(content, str) or not content.lstrip().startswith("<"):
        return None, None
    name = re.match(r"\s*<command-name>(.*?)</command-name>", content)
    out = _OUTPUT.match(content.lstrip())
    text = " ".join(re.sub(r"\033\[[\d;]*m", "", out[2]).replace("`", "").split()) if out else None
    return name[1].strip() if name else None, text


class Added:
    """What a session's transcript gains from now on: the output of the slash commands run in it, and whether a turn was
    interrupted."""

    def __init__(self, agent):
        self.agent, self.file = agent, agent.transcript()
        self.tail = [os.path.getsize(self.file) if self.file else 0, b""]
        self.name, self.outputs, self.interrupted = None, [], False

    def read(self):
        if self.file is None:
            self.file = self.agent.transcript()  # a new session writes one with its first command or prompt
        for line in agents._added_lines(self.file, self.tail) if self.file else []:
            entry = agents._json(line)
            if entry is None:
                continue
            name, out = _local(entry)
            self.name = name or self.name
            if out is not None:
                self.outputs.append((self.name, out))
            if entry.get("type") == "user" and agents.INTERRUPTED in str((entry.get("message") or {}).get("content")):
                self.interrupted = True
        return self

    def output(self, name):
        """What the slash command said (None: nothing yet)."""
        return next((out for n, out in self.read().outputs if n == name), None)


def current_model(agent):
    """The name of the model the session in the screen uses: the later of its last reply's and its last /model, else (a
    session with neither) what its banner says. "" when none of them is there."""
    try:
        with open(agent.transcript() or "", "rb") as f:
            lines = f.read().split(b"\n")
    except OSError:
        lines = []
    for line in reversed(lines):
        if b'"assistant"' not in line and b"Set model to" not in line:
            continue
        entry = agents._json(line) or {}
        if entry.get("isSidechain"):
            continue
        said = str((entry.get("message") or {}).get("model") or "") if entry.get("type") == "assistant" else ""
        m = re.match(r"Set model to (.+?)(?: \(default\))?(?: and saved| for this|$)", _local(entry)[1] or "")
        if m or said and said != "<synthetic>":
            return model_name(m[1] if m else said)
    m = re.search(r"^\s*▝▜\S*\s+(.+?)(?: with \w+ effort)? · ", agent.screen_text(), re.M)
    return model_name(m[1]) if m else ""


# -- the menus on its screen

Row = namedtuple("Row", "n label about")


def menu(text):
    """The rows of the model menu on a screen, and the number of the one the cursor is on (None: no menu)."""
    _, found, below = text.rpartition("Select model")
    rows, cursor = [], None
    for m in re.finditer(r"^\s*(❯)?\s*(\d+)\.\s+(\S.*?)\s*$", below, re.M) if found else ():
        label, _, about = re.sub(r"\s*✔", "  ", m[3]).partition("  ")
        rows.append(Row(int(m[2]), label.strip(), about.strip()))
        cursor = int(m[2]) if m[1] else cursor
    return rows, cursor


def pick(rows, cmd):
    """The row for the model asked for: its version when one was said, else the newest of its family; None: not there. A newer one the
    menu says this Claude Code doesn't support can't be chosen."""
    rows = [r for r in rows if "not supported" not in r.about.lower()]
    if cmd.arg == "default":
        return next((r for r in rows if r.label.lower().startswith("default")), None)
    found = [(version(r.label) or version(r.about), r) for r in rows if family(r.label) == cmd.arg]
    found = [(v, r) for v, r in found if _fits(f"{cmd.arg} {v}", cmd.version)]
    return max(found, key=lambda f: ([int(x) for x in f[0].split(".") if x], -len(f[1].label)), default=(None, None))[1]


def slider(text):
    """The levels on the effort menu's slider, and the one it's on (None: no slider)."""
    levels, at = {}, None
    for line in text.rpartition("Effort")[2].splitlines():
        if "▲" in line:
            at = line.index("▲")
        found = {m[0]: (m.start() + m.end() - 1) / 2 for m in re.finditer(r"\b(?:low|medium|high|xhigh|max)\b", line)}
        if len(found) > 1:
            levels = found
    if at is None or not levels:
        return [], None
    return list(levels), min(levels, key=lambda n: abs(levels[n] - at))


# -- doing them

def _until(agent, check, seconds, step=STEP_SEC):
    """check()'s first true value within seconds, else its last."""
    for _ in range(max(1, round(seconds / step))):
        got = check()
        if got:
            return got
        agent.sleep(step)
    return check()


def asked(agent):
    """Whether the session, or a sub-agent in it, has a permission or a question open that its hook told of."""
    from .. import asks
    return bool(asks.opened(agent.name, agent.asks))


def _type(agent, text):
    """Type a command. A question that comes up just before the Enter would get it: then the Enter waits until it is over."""
    def clear_to_enter():
        while agent.holding():
            agent.sleep(STEP_SEC)
        return True
    agent.type(text, clear_to_enter)


def _idle(agent, report, cmd, answer=True):
    """Wait for the turn under way to end. answer: a session that waits for an answer on its screen is a failure (one that
    asks during that turn, on the card, is waited for)."""
    told, waiting = False, 0
    for n in range(round(TURN_SEC / STEP_SEC)):
        if asked(agent):
            if not answer:
                return
            if n == 0:
                raise Failed(ASKED)
            agent.sleep(STEP_SEC)
            continue
        status = agent.status()
        if status in ("idle", None):
            return
        waiting = waiting + 1 if status == "waiting" else 0
        if waiting * STEP_SEC >= ANSWER_SEC:
            if not answer:
                return
            raise Failed("Claude is waiting for an answer on its screen.")
        if status == "busy" and not told:
            told = True
            report("waiting", BY_KIND[cmd.kind].doing + " when Claude finishes", "Claude is still working. I'll do that when it finishes.")
        agent.sleep(STEP_SEC)
    raise Failed("Claude is still working.")


def _ready(agent, report, cmd):
    """The session running and between turns, started if it wasn't."""
    if not agent.running():
        agent.start()
    agent.check_trusted()
    _idle(agent, report, cmd)
    report("running")


def _confirmed(agent, check, seconds=CONFIRM_SEC):
    """check()'s first true value; time in a turn doesn't count (a queued command runs when it ends). Failed if none."""
    left, turns = seconds, TURN_SEC
    while left > 0 and turns > 0:
        got = check()
        if got:
            return got
        if agent.status() == "busy":
            turns -= STEP_SEC
        else:
            left -= STEP_SEC
        agent.sleep(STEP_SEC)
    raise Failed("Claude Code didn't confirm it.")


def _clear(agent, cmd, report):
    if not agent.running():
        agent.forget()
        return Result("Session cleared", "Session cleared.", "Claude Code wasn't running: the next prompt starts afresh")
    _ready(agent, report, cmd)
    before, file = agent.info(), agent.transcript()
    _type(agent, "/clear")

    def cleared():
        now = agent.info()
        if before and now:
            return now["sessionId"] != before["sessionId"]
        return agent.transcript() not in (None, file)
    _confirmed(agent, cleared)
    agent.forget()
    return Result("Session cleared", "Session cleared.")


def _new(agent, cmd, report):
    before = None
    if agent.running():
        _idle(agent, report, cmd, answer=False)  # one stuck on a question is what a new session is for
        report("running")
        before = agent.info()
        agent.stop()
        if _until(agent, lambda: not agent.running(), MENU_SEC) is False:
            raise Failed("The old session didn't close.")
    agent.start()
    agent.check_trusted()

    def up():
        now = agent.info()
        if now:
            return now.get("status") == "idle" and (not before or now["sessionId"] != before["sessionId"])
        return agent.running() and "Claude Code" in agent.screen_text()
    if not _until(agent, up, CONFIRM_SEC):
        raise Failed("Claude Code didn't start.")
    return Result("New session", "New session started.")


def _open(agent, command, seen):
    """Type a slash command that opens a menu, and wait until the menu shows."""
    _type(agent, command)
    if not _until(agent, lambda: seen(agent.screen_text()), MENU_SEC):
        raise Failed(f"Claude Code's {command[1:]} menu didn't open.")


def _close(agent, seen):
    if seen(agent.screen_text()):  # (Escape with no menu up would stop a turn)
        agent.interrupt()


def _choose_model(agent, cmd):
    def seen(text):
        return "session only" in text.rpartition("Select model")[2] and menu(text)[1] is not None
    _open(agent, "/model", seen)
    passed = set()
    for _ in range(40):
        rows, cursor = menu(agent.screen_text())
        row = pick(rows, cmd)
        if row and row.n == cursor:
            return agent.press(SESSION_ONLY)
        if cursor is None or row is None and cursor in passed:  # been through all of them (a long menu scrolls)
            break
        passed.add(cursor)
        agent.press(UP if row and row.n < cursor else DOWN)
        _until(agent, lambda: menu(agent.screen_text())[1] != cursor, 1.5, 0.1)
    _close(agent, seen)
    raise Failed(f"{' '.join(filter(None, [cmd.arg.title(), cmd.version]))} isn't in Claude Code's model menu.")


def _model(agent, cmd, report):
    _ready(agent, report, cmd)
    added, default = Added(agent), default_model()
    if default and (cmd.arg == "default" or family(default) == cmd.arg and _fits(default, cmd.version)):
        _type(agent, f"/model {default}")  # already the default for new sessions, so saving it as that changes nothing
    else:
        _choose_model(agent, cmd)
    agreed = []

    def said():
        out = added.output("/model")
        if out is None and len(agreed) < 2 and re.search(r"Switch model\?[\s\S]*❯ 1\. Yes", agent.screen_text()):
            agreed.append(agent.press(ENTER))  # it asks first when the conversation is cached for the other model
        return out
    out = _confirmed(agent, said)
    m = re.match(r"(?:Set model to|Kept model as) (.+?)(?: \(default\))?(?: and saved| for this|$)", out)
    if not m or cmd.arg != "default" and family(m[1]) != cmd.arg:
        raise Failed(f"Claude Code says: {out[:160]}")
    name = model_name(m[1])
    return Result(f"Model: {name}", f"Now using {name}.")


def _which_model(agent, cmd, report):
    if not agent.running():
        raise Failed("Claude Code isn't running.")
    name = current_model(agent)
    if not name:
        raise Failed("Claude Code doesn't say which model it's using.")
    return Result(f"Model: {name}", f"This session is using {name}.")


def _effort(agent, cmd, report):
    _ready(agent, report, cmd)
    added = Added(agent)

    def seen(text):
        return "session only" in text.rpartition("Effort")[2] and slider(text)[1] is not None

    _type(agent, "/effort")
    _until(agent, lambda: seen(agent.screen_text()) or added.output("/effort"), MENU_SEC)
    if added.output("/effort"):  # no menu: e.g. a model without effort levels
        raise Failed(f"Claude Code says: {added.output('/effort')[:160]}")
    for _ in range(12):
        levels, on = slider(agent.screen_text())
        if on == cmd.arg:
            agent.press(SESSION_ONLY)
            break
        if cmd.arg not in levels:
            _close(agent, seen)
            raise Failed(f"This model has no {EFFORT_NAMES[cmd.arg]} effort." if levels else "Claude Code's effort menu didn't open.")
        agent.press(RIGHT if levels.index(cmd.arg) > levels.index(on) else LEFT)
        _until(agent, lambda: slider(agent.screen_text())[1] != on, 1.5, 0.1)
    else:
        _close(agent, seen)
        raise Failed("Claude Code's effort menu didn't move.")
    out = _confirmed(agent, lambda: added.output("/effort"))
    if not re.match(rf"Set effort level to {cmd.arg}\b", out):
        raise Failed(f"Claude Code says: {out[:160]}")
    return Result(f"Effort: {EFFORT_NAMES[cmd.arg]}", f"Effort is now {EFFORT_NAMES[cmd.arg]}.")


EFFORT_NAMES = {"low": "low", "medium": "medium", "high": "high", "xhigh": "extra high", "max": "max"}


def _compact(agent, cmd, report):
    if not agent.running():
        raise Failed("Claude Code isn't running, so there's nothing to compact.")
    _ready(agent, report, cmd)
    added = Added(agent)
    _type(agent, f"/compact {cmd.arg}".strip())  # arg: what to keep, when it was typed (slash_commands.py)
    out = _confirmed(agent, lambda: added.output("/compact"), COMPACT_SEC)
    if not out.startswith("Compacted"):
        raise Failed("There's nothing to compact yet." if "o messages to compact" in out.replace("enough ", "")
                     else f"Claude Code says: {out[:160]}")
    return Result("Context compacted", "Context compacted.")


def _box(text):
    """What's in Claude Code's message box: the last line that starts with its ❯."""
    return next((line.strip()[1:].strip() for line in reversed(text.splitlines()) if line.strip().startswith("❯")), "")


def _stop(agent, cmd, report):
    from .. import asks
    if agent.status() not in ("busy", "waiting"):
        if asked(agent):  # sub-agents' questions
            asks.stop(agent.name, agent.asks)
            return Result("Stopped", "Stopped.")
        return Result("Nothing to stop", "Claude isn't working on anything.")
    added, empty = Added(agent), not _box(agent.screen_text())

    def stopped():
        return added.read().interrupted or agent.status() in ("idle", None)
    for _ in range(2):
        agent.interrupt()
        if _until(agent, stopped, 5):
            break
    else:
        raise Failed("Claude is still working.")
    asks.stop(agent.name, agent.asks)
    agent.sleep(STEP_SEC)
    if empty and not added.read().interrupted and _box(agent.screen_text()):
        agent.press(CLEAR_LINE)  # stopped before it began, the prompt is put back in the box: the next would join it
    return Result("Stopped", "Stopped.")


DO = {"clear": _clear, "new": _new, "model": _model, "which-model": _which_model, "effort": _effort, "compact": _compact,
      "stop": _stop}


def run(agent, cmd, report=lambda state, title=None, spoken=None: None):
    """Do cmd on agent -> its Result, once confirmed. Failed says why not. report(state, title, spoken) is told when it
    has to wait for Claude ("waiting") and when it is under way ("running")."""
    try:
        return DO[cmd.kind](agent, cmd, report)
    except OSError as e:
        raise Failed(str(e)) from e
