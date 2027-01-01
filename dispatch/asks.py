#!/usr/bin/python3 -I
"""What a Claude Code session Dispatch started is asking for (a permission, or a multiple-choice question), and what waits
for the answer.

Claude Code runs the PermissionRequest hook (hook(), passed with --settings to the sessions Dispatch starts, agent.Agent.start,
and to no others) as it puts the question on its own screen. The hook gets the exact tool call, writes it to a file in ROOT
and waits. An answer (answer(), for the card on the Agent page and in the HUD) is a file beside it, which the hook hands to
Claude Code. Nothing is typed into the terminal. So:

  - An answer belongs to one question: the hook that wrote the question hands it on, to that very tool call.
  - Each question takes one answer (the file is made only if it isn't there).
  - The hook decides nothing by itself: when it dies, fails, runs out of time or finds something it can't read, it prints
    nothing, and the question stays on the terminal's screen, for the user to answer there.
  - Answered on the terminal's screen, the question is over. Claude Code stops the hook when it was refused there, but not when it
    was allowed, so the hook also watches the session's own file (SESSIONS): once it no longer says it waits, it's over.
  - A background sub-agent's question comes to the hook before it's on any screen. With no Dispatch to show it (ALIVE is
    old) the hook leaves, and Claude Code shows it on the terminal.

A question no hook tells of (whether to trust a folder, a sandboxed command's network access) is known only by the session
waiting: on_mac() makes one that says "Answer on the Mac".

The queue: a prompt for a session with a question open would be typed into the question. Agent.send takes a ticket (a file, in
the order they came) and waits until no question is open and its turn has come, across processes: the service and the workers'
supervisors all send. A ticket has the prompt in it, so one whose process is gone is still sent, by the next that sends or by
the service, except one that was being typed at that moment (its .sending file): typing it again could double it, so it is only
reported.

Stdlib only: Claude Code runs it with the system Python, and the service imports it.
"""
import fcntl
import glob
import json
import os
import re
import secrets
import signal
import sys
import time

ROOT = os.environ.get("DISPATCH_ASKS") or os.path.expanduser("~/.local/state/dispatch/asks")
SESSIONS = os.path.expanduser("~/.claude/sessions")  # <pid>.json: what each running Claude Code says of itself
HOOK_TIMEOUT = 7 * 24 * 3600  # seconds Claude Code lets the hook wait; its own default is ten minutes
POLL_SEC = 0.2
ALIVE_SEC = 30  # the service marks ALIVE each second; older than this, nobody shows a background sub-agent's question
ONSET_SEC = 3  # a session waits this soon after a sub-agent's hook started: the question is on its screen
TAKEN_SEC = 3  # an answer the hook hasn't taken in this long is withdrawn
DETAIL_MAX = 20000  # characters of a call shown; a longer one can't be read whole on the card, so it isn't allowed there
ID = re.compile(r"^[0-9a-f]{16}$")
NAME = re.compile(r"^[\w.-]{1,120}$")
QUESTIONS_MAX, OTHER_MAX = 4, 2000
DENIED = ("The user denied this. Don't try to do the same thing in another way: carry on without it, or say what you "
          "need and end the turn.")
STOPPED = "The user stopped this."


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        return False
    return True


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            got = json.load(f)
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def _write(path, data):
    tmp = f"{path}.{os.getpid()}.{secrets.token_hex(3)}.tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        json.dump(data, f)
    return tmp


def _put(path, data):
    os.replace(_write(path, data), path)


def _put_once(path, data):
    """Write path only if it isn't there -> whether it was written."""
    tmp = _write(path, data)
    try:
        os.link(tmp, path)
        return True
    except FileExistsError:
        return False
    finally:
        os.unlink(tmp)


def _gone(*paths):
    for p in paths:
        try:
            os.unlink(p)
        except OSError:
            pass


def _folder(root, *more):
    path = os.path.join(root or ROOT, *more)
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


# -- the sessions' side: the hook

def claude_args(name, python="/usr/bin/python3", settings=None, hooks=None):
    """claude's arguments that give the session named name (its screen's) the hook. --settings adds to the user's own settings
    for that session only: nothing is installed in them. settings, hooks: more of them (claude_options.py), as claude takes --settings once."""
    import shlex
    command = " ".join(shlex.quote(a) for a in (python, "-I", os.path.abspath(__file__), "hook", name, os.path.abspath(ROOT)))
    return ["--settings", json.dumps({**(settings or {}), "hooks": {**(hooks or {}), "PermissionRequest": [
        {"hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT}]}]}})]


def _clean_questions(given):
    """AskUserQuestion's questions as the card needs them, or None if they aren't as expected (then it's for the terminal)."""
    if not isinstance(given, list) or not 1 <= len(given) <= QUESTIONS_MAX:
        return None
    out = []
    for q in given:
        if not isinstance(q, dict) or not isinstance(q.get("question"), str) or not isinstance(q.get("options"), list):
            return None
        options = [{"label": o["label"], "description": str(o.get("description") or "")}
                   for o in q["options"] if isinstance(o, dict) and isinstance(o.get("label"), str) and o["label"].strip()]
        labels = [o["label"] for o in options]
        if not options or len(options) != len(q["options"]) or len(set(labels)) != len(labels):
            return None
        out.append({"question": q["question"], "header": str(q.get("header") or ""), "options": options,
                    "multi": q.get("multiSelect") is True})
    return out if len({q["question"] for q in out}) == len(out) else None  # the answers go by the question's text


def describe(tool, args):
    """What a tool call asks for: (the card's title, all of what would be done, as text)."""
    args = args if isinstance(args, dict) else {}
    path = args.get("file_path") or args.get("notebook_path")
    if tool in ("Bash", "PowerShell", "Monitor") and isinstance(args.get("command"), str):
        more = {k: v for k, v in args.items() if k not in ("command", "description", "timeout", "run_in_background")}
        return "Allow a command?", args["command"] + (f"\n\n{json.dumps(more, indent=2, ensure_ascii=False)}" if more else "")
    if tool == "Write" and path:
        return "Allow writing a file?", f"{path}\n\n{args.get('content') or ''}"
    if tool == "Edit" and path:
        every = "\n(every place it is found)" if args.get("replace_all") else ""
        return "Allow changing a file?", f"{path}{every}\n\n- {args.get('old_string') or ''}\n\n+ {args.get('new_string') or ''}"
    if tool == "WebFetch" and args.get("url"):
        return "Allow opening a web page?", str(args["url"])
    name = str(tool or "a tool").split("__")[-1]
    return f"Allow {name}?", f"{tool}\n{json.dumps(args, indent=2, ensure_ascii=False)}"


def make(payload, name, pid, now):
    """The question in a PermissionRequest hook's input, or None for one that is better answered on the terminal's screen."""
    tool, args = payload.get("tool_name"), payload.get("tool_input")
    if not isinstance(tool, str) or not isinstance(args, dict) or tool == "ExitPlanMode":
        return None
    ask = {"id": secrets.token_hex(8), "name": name, "session": payload.get("session_id"), "at": now, "pid": pid,
           "agent": payload.get("agent_id"), "tool": tool, "input": args}
    if tool == "AskUserQuestion":
        questions = _clean_questions(args.get("questions"))
        return questions and {**ask, "kind": "question", "questions": questions}
    title, detail = describe(tool, args)
    return {**ask, "kind": "permission", "title": title, "detail": detail[:DETAIL_MAX], "whole": len(detail) <= DETAIL_MAX}


def decision(ask, given):
    """The hook's output for an answer already checked (check): Claude Code's PermissionRequest decision."""
    if ask["kind"] == "question":
        got = {"behavior": "allow", "updatedInput": {**ask["input"], "answers": given["answers"]}}
    elif given.get("allow") is True:
        got = {"behavior": "allow"}
    else:
        got = {"behavior": "deny", "message": STOPPED if given.get("stopped") else DENIED}
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": got}}


def _ancestors(pid):
    """The processes above pid, nearest first."""
    import subprocess
    out = subprocess.run(["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout
    parents = dict(line.split() for line in out.splitlines() if len(line.split()) == 2)
    pid, found = str(pid), []
    while parents.get(pid) not in (None, "0", "1") and len(found) < 20:
        pid = parents[pid]
        found.append(int(pid))
    return found


def session_file(session, sessions=None, pids=None):
    """The file in which the running Claude Code with this session id says how it is, or None."""
    folder = sessions or SESSIONS
    paths = [os.path.join(folder, f"{p}.json") for p in pids] if pids is not None else glob.glob(os.path.join(folder, "*.json"))
    return next((p for p in paths if (_read(p) or {}).get("sessionId") == session), None)


class Watch:
    """Whether a question is still on the session's screen, by what the session's file says. find gives that file, or None."""

    def __init__(self, ask, find):
        self.ask, self.find, self.path = ask, find, None
        self.since = None  # when the session began to wait for this answer (ms)

    def over(self):
        """True once the session waited for this answer and no longer does, or is gone."""
        self.path = self.path or self.find()
        info = _read(self.path) if self.path else None
        if info is None:
            return bool(self.path) and not os.path.exists(self.path)
        if not _pid_alive(info.get("pid", os.getpid())):
            return True
        at = info.get("statusUpdatedAt")
        waiting = info.get("status") == "waiting" and info.get("sessionId") == self.ask["session"]
        if self.since is not None:
            return not waiting or at != self.since
        # a sub-agent's question may not be on the screen, while the session waits for another answer
        if waiting and (not self.ask.get("agent") or isinstance(at, (int, float))
                        and -1 <= at / 1000 - self.ask["at"] <= ONSET_SEC):
            self.since = at
        return False


def hook(name, root, stdin=None, stdout=None, sessions=None, clock=time.time, sleep=time.sleep):
    """The PermissionRequest hook: keep the question where Dispatch finds it, and hand on its answer. Always exits 0, and prints
    nothing unless there is an answer: Claude Code then goes by its own screen."""
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    path = None
    try:
        payload = json.load(stdin)
        ask = make(payload, name, os.getpid(), clock()) if isinstance(payload, dict) and NAME.match(name) else None
        if not ask:
            return 0
        folder, parent = _folder(root), os.getppid()
        path = os.path.join(folder, ask["id"])
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):  # Claude Code stops it: refused on its screen, or interrupted
            signal.signal(s, lambda *_: sys.exit(0))
        _put(path + ".json", ask)
        above = _ancestors(os.getpid())
        watch = Watch(ask, lambda: session_file(ask["session"], sessions, above))
        while os.getppid() == parent:
            if watch.over():
                return 0
            try:
                os.rename(path + ".answer", path + ".got")  # from here on it can't be withdrawn
            except OSError:
                if ask["agent"] and not alive(root, clock()):
                    return 0
                sleep(POLL_SEC)
                continue
            given = check(ask, _read(path + ".got"))
            json.dump(decision(ask, given), stdout)
            stdout.flush()
            _put_once(path + ".taken", {})  # answer() is told so
            return 0
    except Exception:  # noqa: BLE001 -- a hook must never decide by failing
        pass
    finally:
        if path:
            _gone(path + ".json", path + ".answer", path + ".got", path + ".told")
    return 0


# -- Dispatch's side: the open questions and their answers

def mark_alive(root=None, now=None):
    """The service is there to show the questions."""
    path = os.path.join(_folder(root), "alive")
    with open(path, "a"):
        os.utime(path, None if now is None else (now, now))


def alive(root=None, now=None):
    try:
        return (time.time() if now is None else now) - os.path.getmtime(os.path.join(root or ROOT, "alive")) < ALIVE_SEC
    except OSError:
        return False


def _asked(path):
    """The question in a file, if its hook still waits; the file of one that was killed goes."""
    ask = _read(path)
    if not ask or not ID.match(str(ask.get("id"))) or os.path.basename(path) != f"{ask['id']}.json":
        return None
    if not _pid_alive(ask.get("pid")):
        _gone(*(path[:-5] + end for end in (".json", ".answer", ".got", ".told")))
        return None
    return ask


def opened(name=None, root=None):
    """The open questions (of the session named name), oldest first. A session shows its own one at a time, so of those only
    the newest is open: the ones before it were answered on its screen a moment ago."""
    found = [a for a in map(_asked, glob.glob(os.path.join(root or ROOT, "*.json"))) if a and name in (None, a["name"])]
    found.sort(key=lambda a: a["at"])
    newest = {a["name"]: a["id"] for a in found if not a.get("agent")}
    return [a for a in found if a.get("agent") or newest[a["name"]] == a["id"]]


def check(ask, given):
    """An answer to ask, as it is kept; ValueError for one that isn't clear. {"allow": true | false} for a permission; for a
    question {"answers": {question: a label | [labels] | {"other": text}}}, with every question answered."""
    if not isinstance(given, dict):
        raise ValueError("no answer")
    if ask["kind"] == "permission":
        if set(given) - {"stopped"} != {"allow"} or not isinstance(given["allow"], bool):
            raise ValueError("expected allow: true or false")
        if given["allow"] and not ask["whole"]:
            raise ValueError("It is too long to show whole: answer on the Mac")
        return given
    if given.get("allow") is False and given.get("stopped") is True:
        return given
    answers = given.get("answers")
    if set(given) != {"answers"} or not isinstance(answers, dict) or set(answers) != {q["question"] for q in ask["questions"]}:
        raise ValueError("answer every question")
    return {"answers": {q["question"]: _choice(q, answers[q["question"]]) for q in ask["questions"]}}


def _choice(q, given):
    """One question's answer as Claude Code takes it: a label, the labels joined with commas, or the user's own words."""
    labels = [o["label"] for o in q["options"]]
    if isinstance(given, dict) and set(given) == {"other"} and isinstance(given["other"], str):
        text = given["other"].strip()
        if not text or len(text) > OTHER_MAX:
            raise ValueError(f"an answer in your own words has 1 to {OTHER_MAX} characters")
        return text
    if q["multi"]:
        if not isinstance(given, list) or not given or any(g not in labels for g in given) or len(set(given)) != len(given):
            raise ValueError("choose from what was offered")
        return ", ".join(x for x in labels if x in given)
    if given not in labels:
        raise ValueError("choose one of what was offered")
    return given


def answer(aid, given, root=None, sleep=time.sleep):
    """Answer the question with this id, once -> the question. LookupError: it isn't open any more; ValueError: not a clear
    answer; FileExistsError: it has one already; TimeoutError: its session didn't take it, and it is withdrawn."""
    path = os.path.join(root or ROOT, str(aid))
    ask = next((a for a in opened(root=root) if a["id"] == aid), None) if ID.match(str(aid)) else None
    if ask is None:
        raise LookupError("That question is no longer open.")
    check(ask, given)
    if not _put_once(path + ".answer", given):
        raise FileExistsError("That question has an answer already.")
    try:
        for _ in range(round(TAKEN_SEC / POLL_SEC * 2)):
            if os.path.exists(path + ".taken"):
                return ask
            if not os.path.exists(path + ".json") or not _pid_alive(ask["pid"]):
                sleep(POLL_SEC / 2)
                if os.path.exists(path + ".taken"):
                    return ask
                raise LookupError("That question is no longer open.")
            sleep(POLL_SEC / 2)
        try:
            os.unlink(path + ".answer")
        except FileNotFoundError:  # it has it just now
            return ask
        raise TimeoutError("Claude Code didn't take the answer. Answer on the Mac.")
    finally:
        _gone(path + ".taken")


def stop(name, root=None):
    """Refuse what a stopped session's sub-agents still ask (Escape ends only what is on its screen)."""
    for a in opened(name, root):
        try:
            answer(a["id"], {"allow": False, "stopped": True}, root)
        except (LookupError, ValueError, OSError):
            pass


def tell_once(aid, root=None):
    """Whether this question is to be said aloud now: True once, also when the service started again since."""
    folder = _folder(root)
    for old in glob.glob(os.path.join(folder, "*.told")) + glob.glob(os.path.join(folder, "*.taken")):  # long over
        try:
            if time.time() - os.path.getmtime(old) > 24 * 3600 and not os.path.exists(os.path.splitext(old)[0] + ".json"):
                _gone(old)
        except OSError:
            pass
    return _put_once(os.path.join(folder, f"{aid}.told"), {})


def on_mac(name, session, since, why=""):
    """A question no hook told of: the session waits (since, epoch seconds) for an answer that only its own screen can take."""
    aid = "mac-" + re.sub(r"\W", "", f"{name}-{round(since * 1000)}")
    return {"id": aid, "name": name, "session": session, "at": since, "agent": None, "kind": "mac", "why": why}


def waiting(sessions=None):
    """The running Claude Code sessions that wait for an answer on their screen: {session id: since when (epoch seconds)}. Not one
    with a menu open ("dialog open"): the user, or a session command, opened that."""
    out = {}
    for path in glob.glob(os.path.join(sessions or SESSIONS, "*.json")):
        info = _read(path) or {}
        if info.get("status") == "waiting" and info.get("waitingFor") != "dialog open" and _pid_alive(info.get("pid")):
            out[info.get("sessionId")] = (info.get("statusUpdatedAt") or 0) / 1000
    return out


def note_trust(name, path, root=None):
    """The session asks whether to trust its folder, and a prompt waits for that: kept while the process that waits lives."""
    _put(os.path.join(_folder(root, "trust"), f"{name}.json"), {"name": name, "dir": path, "pid": os.getpid(), "at": time.time()})


def trust_over(name, root=None):
    _gone(os.path.join(root or ROOT, "trust", f"{name}.json"))


def trusting(name, root=None):
    """The question whether to trust a folder that note_trust kept, or None."""
    d = _read(os.path.join(root or ROOT, "trust", f"{name}.json"))
    if not d or not _pid_alive(d.get("pid")):
        return None
    return on_mac(name, None, d["at"], f"Claude Code asks whether to trust {d['dir']}.")


def public(ask):
    """What a page gets of a question."""
    keys = {"permission": ("title", "detail", "whole"), "question": ("questions",), "mac": ("why",)}[ask["kind"]]
    return {k: ask[k] for k in ("id", "kind", "at", *keys)}


# -- saying it

SAID_MAX = 140  # characters of a question said aloud with its choices


def worker_name(row):
    """What a worker is called on a card and aloud: its label ("settings-page" -> "settings page"), else its title."""
    return str(row.get("label") or "").replace("-", " ").replace("_", " ").strip() or str(row.get("title") or row.get("id"))


def _has_phrase(text, phrases):
    from .voice import wake_pattern  # here, as Claude Code runs this file by itself for its hook
    text = f" {_words(text)} "
    return any(re.search(wake_pattern.regex(p), text, re.I) if wake_pattern.is_pattern(p) else f" {_words(p)} " in text
               for p in phrases if _words(p))


def sentence(a, phrases=()):
    """What Dispatch says when this question (public()'s, with its worker) comes up. phrases: the wake phrases, never said."""
    name = (a.get("worker") or {}).get("title")
    who = None
    if name:
        who = f"The {re.sub(r'(?i)^the | worker$', '', name)} worker"
        if len(who) > 60 or _has_phrase(who, phrases):
            who = "A worker"
    if a["kind"] == "permission":
        return f"{who} needs your permission." if who else "I need your permission."
    if a["kind"] == "mac":
        return f"{who} needs an answer on the Mac." if who else "I need an answer on the Mac."
    if who:
        return f"{who} has a question for you."
    first = a["questions"][0]
    labels = [re.sub(r"(?i)\s*\(recommended\)", "", o["label"]) for o in first["options"]]
    text = f"{first['question'].strip()} {', '.join(labels[:-1])}{' or ' if labels[:-1] else ''}{labels[-1]}?"
    if len(a["questions"]) > 1 or len(text) > SAID_MAX or _has_phrase(text, phrases):
        return "I have a question for you."
    return text


# -- answering by voice: a prompt that only names a choice

LEAD = re.compile(r"^(?:(?:um|uh|okay|ok|the answer is|i choose|choose|i pick|pick|take|use|go with|lets go with|answer|option|the) )+")
APPROVAL = re.compile(r"^(?:yes|yep|yeah|ok|okay|sure|allow|approve|confirm|accept|agree|proceed|continue|go ahead|do it|run|delete|remove)\b")


def _words(text):
    return " ".join(re.sub(r"[^\w\s]", "", re.sub(r"\((?:recommended)\)", "", text.lower().replace("-", " "))).split())


def named(name, said, root=None):
    """(question id, answer) when what was said is just the name of one choice of the one question the session has open; else
    None. Never for a permission, nor for a question that is one in other words (a choice like "Yes" or "Delete them"): those take
    a tap. Nor for several questions, or one that takes several choices."""
    found = opened(name, root)
    if len(found) != 1 or found[0]["kind"] != "question" or len(found[0]["questions"]) != 1:
        return None
    q = found[0]["questions"][0]
    labels = {o["label"]: _words(o["label"]) for o in q["options"]}
    if q["multi"] or any(APPROVAL.match(w) for w in labels.values()):
        return None
    said = _words(said)
    hits = [label for label, w in labels.items() if w and w in (said, LEAD.sub("", said + " ").strip())]
    return (found[0]["id"], {"answers": {q["question"]: hits[0]}}) if len(hits) == 1 else None


# -- the queue of prompts for a session

class Ticket:
    """A prompt's place in the queue of the session named name."""

    def __init__(self, path):
        self.path = path

    @property
    def data(self):
        return _read(self.path) or {}

    def orphan(self):
        """Whether the process that was to send it is gone."""
        return not _pid_alive(self.data.get("pid"))

    def sending(self):
        """About to be typed: from here on it isn't sent again if this process dies."""
        path = self.path[:-5] + ".sending"
        os.replace(self.path, path)
        self.path = path

    def unsent(self):
        path = self.path[:-8] + ".json"
        os.replace(self.path, path)
        self.path = path

    def done(self):
        _gone(self.path)


def _queue_folder(name, root=None):
    return os.path.join(root or ROOT, "queue", name)


def queue(folder):
    """The tickets in a session's folder, in the order they came."""
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith((".json", ".sending")))
    except OSError:
        return []
    return [Ticket(os.path.join(folder, n)) for n in names]


def ticket(name, text, path=None, root=None, owner=None, raw=False):
    """Take the next place in the queue of the session named name. owner: the process that will send it (default: this one).
    raw: it is typed as it is (a follow-up to a worker)."""
    folder = _folder(root, "queue", name)
    t = Ticket(os.path.join(folder, f"{time.time_ns():020d}-{secrets.token_hex(3)}.json"))
    _put(t.path, {"text": text, "dir": path, "pid": os.getpid() if owner is None else owner, "raw": raw,
                  "at": time.time()})
    return t


def held(name, root=None):
    """The prompts that wait for the session named name: [{"text", "at"}], in order."""
    return [{"text": d["text"], "at": d["at"]} for d in (t.data for t in queue(_queue_folder(name, root)))
            if isinstance(d.get("text"), str)]


def turn(name, root=None):
    """A lock for typing into the session named name: one process, one thread at a time (with turn(name): ...)."""
    return _Turn(os.path.join(_folder(root, "queue", name), "lock"))


class _Turn:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        self.f = open(self.path, "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)

    def __exit__(self, *exc):
        self.f.close()


def head(name, root=None):
    """(the ticket whose turn it is or None, [the texts of prompts that may have been sent: their process went while it typed
    them]). Only within turn(name)."""
    unsure = []
    for t in queue(_queue_folder(name, root)):
        if not t.path.endswith(".sending"):
            return t, unsure
        unsure.append(str(t.data.get("text") or ""))  # nobody types now, so whoever did is gone
        t.done()
    return None, unsure


def orphans(name, root=None):
    """Whether prompts of processes that are gone wait for the session named name."""
    return any(t.orphan() for t in queue(_queue_folder(name, root)))


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "hook":
        sys.exit(hook(sys.argv[2], sys.argv[3]))
    print("usage: asks.py hook <session name> <folder>  (Claude Code's PermissionRequest hook; JSON on stdin)", file=sys.stderr)
    sys.exit(2)
