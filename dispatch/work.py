#!/usr/bin/python3 -I
"""Worker agents: Claude Code sessions of their own that any agent starts with `dispatch work "task"`, so a long task
doesn't hold up the front agent. Each worker is an interactive Claude Code in a detached GNU screen
(dispatch-worker-<id>, agent.Agent with its own name and arguments), with the same permission setup as the front agent
and a normal transcript under ~/.claude/projects, so `screen -r` shows real Claude Code and the pages render it like any
session. The front agent's own transcript reader leaves workers' sessions out (agent.worker_sessions).

A supervisor (a detached process per worker, so it outlives the turn that started it) starts the session, pastes the
task in, and follows the transcript (agent.Transcript, pinned to the worker's session). Each time a turn ends with
nothing queued and no background task still out (Background: a Bash or Agent run in the background whose notification
hasn't come, or the count in Claude Code's footer), it pastes a report into the notes agent's session (`report_to`, default the notes folder's) with agent.Agent,
for <endpoint> when one was given (Claude gets it as hook context). The session then stays up for follow-ups (`dispatch work tell`), each
reported the same way, until it's closed: `dispatch work close`, or after `close_after` seconds idle (default 2 hours).

Claude Code compacting a session (by itself while idle, or in a turn) is neither a prompt nor a turn (agent.turn_start).
As a safety net, a worker recorded as running whose Claude Code has said "idle" for a while is idle (Workers.settled).

Statuses: running (in a turn), idle (done, waiting for follow-ups), failed (didn't start, or Claude Code exited in a
turn), cancelled (stopped with Escape; it can still be told more), closed (its screen session has ended). A worker
that isn't running can be dismissed (`dismissed` in its meta.json): it drops out of the lists, its session is closed if
it was still up, and its folder stays, so `dispatch work show` still has it.

Per worker, in ~/.local/state/dispatch/workers/<id>/: meta.json (prompt, title, dir, label, endpoint, status, the
Claude Code session id, its transcript and screen name, the supervisor's pid, start and end times, follow-ups, reports
sent and whether the last was delivered) and supervisor.log.

  dispatch work "task" [-d DIR] [-l label] [-t title] [-e endpoint] [--report-to DIR] [--close-after MIN] [-m MODEL] [--effort LEVEL]
  dispatch work list [--all] | show <id|label> | tell <id|label> "message" | cancel <id|label> | close <id|label>
  dispatch work dismiss <id|label> | dismiss --all-finished

Stdlib plus dispatch.voice.agent (for the screen session, claude's path and the transcript). bin/dispatch runs it with
the system Python from the repo, so no service restart is needed.
"""
import argparse
import fcntl
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from dispatch import agent_list, asks, claude_options, places  # noqa: E402
from dispatch.voice import agent as agents  # noqa: E402
from dispatch.voice.agent import SESSION_ENV, in_home  # noqa: E402

STATE = agents.WORKERS  # ~/.local/state/dispatch/workers, or $DISPATCH_WORKERS
SCRIPT = os.path.abspath(__file__)
RUNNING, IDLE, FAILED, CANCELLED, CLOSED = "running", "idle", "failed", "cancelled", "closed"
OPEN = (RUNNING, IDLE, CANCELLED)  # its session is up: it can be told more
TASK_CLIP = 300  # of the task, in a report
RESULT_CLIP = 1500  # of the result, in a report (the full one: dispatch work show)
TAIL_LINES = 12  # of progress, for show
STARTUP_SEC = 60  # a worker with no supervisor pid yet may still be starting this long
READY_SEC = 45  # Claude Code has this long to show its prompt (or the trust question) after starting
SETTLE_SEC = 3  # a turn that ended is the worker's answer when no new turn starts within this (a queued message)
POLL_SEC = 1.0  # how often the supervisor reads the transcript
SCREEN_EVERY = 5  # polls between checks that the screen session is still there
CLOSE_AFTER = 2 * 60 * 60  # an idle (or cancelled) worker's session is closed after this long
READY_MARK = "Claude Code v"  # in the window once Claude Code is up (its banner, with the version)
BACKGROUND_STALE = 30 * 60  # a background task the transcript says is out, with the footer showing none and the
# transcript quiet this long, is taken as lost: the turn is reported
STUCK_SEC = 120  # a running worker whose Claude Code has said "idle", with nothing new in its transcript, this long isn't
# in a turn (Workers.settled)
FOOTER_LINES = 4  # of the window's last lines, where Claude Code's footer counts the background tasks
# The footer's count of background tasks ("⏵⏵ auto mode on · 1 shell", "· 2 agents")
FOOTER_TASKS = re.compile(r"·\s*(\d+)\s+(?:background\s+|local\s+)?(?:shells?|agents?|tasks?|monitors?)\b")
TASK_ID = re.compile(r"<task-id>([^<]+)</task-id>")
TITLE_CLIP = 60  # characters of a title
TITLE_WORDS = 10  # a model's title longer than this is not a title
TITLE_SEC = 30  # the model's title, at most this long in coming
TITLE_ASK = ("Reply with a short title (3 to 7 words) for the task the user gives, in sentence case, with no quotes and "
             "no full stop. Only the title.")
LIST_MAX = 200  # workers looked at for the Agent tab and the HUD, newest first
ROWS_MAX = 30  # of them listed for one agent
ROW_KEYS = ("id", "title", "label", "status", "prompt", "dir", "endpoint", "report_to", "started", "ended", "delivered",
            "error", "session", "screen", "tells", "reports", "dismissed", "model")
TAIL_BYTES = 64 * 1024  # of a transcript, read from the end for a worker's latest activity and reply (more if needed)
# Written before the task: the worker is unattended, and only the agent that started it may speak.
BACKGROUND = ("You are a background worker that Dispatch started for another agent. Nobody is watching this terminal "
              "and nobody can answer questions, so decide and keep going. Never run `say`, `speak` or `afplay`: only "
              "the agent that started you speaks. Do the task below fully. End with a short plain-language summary of "
              "the result (a few sentences; code only if the result is code).\n\nTask:\n")
# In place of the front agent's SPOKEN (which tells it to speak): the same for every turn, follow-ups included.
RULES = ("You are a Dispatch background worker: another agent started you, nobody watches this terminal, and your last "
         "reply in each turn is sent back to that agent as your report. Never run `say`, `speak` or `afplay`. Don't "
         "ask questions: decide and keep going. You may get follow-up messages later: handle each the same way, ending "
         "with a short plain-language summary.")


def clip(text, n):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def fallback_title(prompt):
    """A title when none was given or made: the task's first sentence, clipped at a word."""
    text = " ".join(str(prompt or "").split())
    first = re.split(r"(?<=[.!?:;])\s", text, maxsplit=1)[0].rstrip(".:;") or text
    if len(first) <= TITLE_CLIP:
        return first
    return first[:TITLE_CLIP - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def clean_title(text):
    """A model's reply as a title: one line, no quotes or full stop; None if it doesn't look like one."""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if not lines:
        return None
    title = lines[0].strip().strip("\"'`*#").strip().rstrip(".")
    if title.lower().startswith("title:"):
        title = title[6:].strip()
    if not title or len(title.split()) > TITLE_WORDS:
        return None
    return clip(title, TITLE_CLIP)


def title_command(claude, prompt):
    """A one-shot haiku run that names the task: no tools, MCP servers, settings or session."""
    return [claude, "-p", "--model", "haiku", "--no-session-persistence", "--strict-mcp-config", "--tools", "",
            "--disable-slash-commands", "--setting-sources", "", "--system-prompt", TITLE_ASK, "--", prompt[:2000]]


def new_id():
    return f"{time.strftime('%m%d-%H%M')}-{secrets.token_hex(2)}"


def screen_name(wid):
    """The worker's screen session: its own, even when another worker or the front agent shares its folder."""
    return f"dispatch-worker-{wid}"


# A worker runs straight through, so it has no use for an hour's prompt cache, which costs more to write.
WORKER_OPTIONS = {"cache": "5m"}


def worker_options(meta):
    """What a worker's session starts with: the 5-minute cache always, and the model and effort it was started with
    (--model, --effort) when they were asked for. A model is taken as it is written: any one Claude Code's --model takes."""
    options = dict(WORKER_OPTIONS)
    options.update({k: meta[k] for k in ("model", "effort") if meta.get(k)})
    return options


def worker_args(session):
    """claude's arguments for a worker: the front agent's (agent.COMMAND: auto permission mode), with the worker's rules
    in place of the speaking ones, and the session id chosen up front so its transcript is known."""
    return [RULES if a == agents.SPOKEN else a for a in agents.COMMAND[1:]] + ["--session-id", session]


def sentence(text):
    """text clipped for a report, ending in one full stop (or its own ? or !)."""
    text = clip(text, TASK_CLIP)
    return text if text.endswith((".", "?", "!", "…")) else text + "."


def report_text(meta, status, result, follow_up=False):
    """What the supervisor pastes into the notes session: the status, the result (clipped), the task (and the last
    follow-up), and where the full result is, on one line. The [from X] tag comes first when an endpoint was given, as
    for voice prompts: Agent.send passes it to Claude as hook context (prompt_meta), not in the text."""
    wid, name = meta["id"], meta.get("title") or meta.get("label")
    what = f"{status} (follow-up)" if follow_up else status
    head = f'[worker {wid} "{name}" {what}]' if name else f"[worker {wid} {what}]"
    tag = f"[from {meta['endpoint']}] " if meta.get("endpoint") else ""
    asked = f" Follow-up: {sentence(meta['last_tell'])}" if follow_up and meta.get("last_tell") else ""
    return (f"{tag}{head} {clip(result, RESULT_CLIP) or '(no result text)'} (Task: {sentence(meta['prompt'])}"
            f"{asked} Full result: dispatch work show {wid})")


def _assistant_blocks(lines):
    """The content blocks of the assistant lines of a transcript (Claude Code's own; side chains left out)."""
    for raw in lines:
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain"):
            continue
        content = (entry.get("message") or {}).get("content")
        if entry.get("type") != "assistant" or not isinstance(content, list):
            continue
        yield from (b for b in content if isinstance(b, dict))


def progress(lines):
    """The last few things a worker did, from its transcript lines: tool calls (labelled as the Agent tab labels them)
    and text."""
    items = []
    for b in _assistant_blocks(lines):
        if b.get("type") == "tool_use":
            items.append(agents.tool_label(b))
        elif b.get("type") == "text" and b.get("text", "").strip():
            items.append(clip(b["text"], 200))
    return items[-TAIL_LINES:]


def last_reply(lines):
    """The last thing a worker said (its last text, whole): what a finished turn reports."""
    texts = [b["text"].strip() for b in _assistant_blocks(lines) if b.get("type") == "text" and b.get("text", "").strip()]
    return texts[-1] if texts else ""


def same_dir(a, b):
    return claude_options.real(a) == claude_options.real(b)


def _from_tail(path, pick):
    """pick(lines) of the end of a transcript, reading further back until it finds something; "" when there's none."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            n = TAIL_BYTES
            while True:
                f.seek(max(0, size - n))
                lines = f.read().decode("utf-8", "replace").splitlines()
                got = pick(lines[1:] if n < size else lines)
                if got or n >= size:
                    return got
                n *= 4
    except (OSError, TypeError):
        return ""


def latest(path):
    """A worker's latest activity, the same idea as a sub-agent's "doing": its last tool call (labelled as the Agent
    tab labels them) or text, from the end of its transcript. "" when there is none yet."""
    return _from_tail(path, lambda lines: (progress(lines) or [""])[-1])


def replied(path):
    """When a worker last said something (the time of its last text), or None."""
    def pick(lines):
        for raw in reversed(lines):
            if '"assistant"' in raw and last_reply([raw]):
                return agents._epoch(json.loads(raw).get("timestamp"))
        return None
    return _from_tail(path, pick) or None


def reply(path):
    """A worker's last reply (its last text), from the end of its transcript."""
    return _from_tail(path, last_reply)


def footer_tasks(text):
    """How many background tasks Claude Code's footer (the window's last lines) counts; 0 when it shows none."""
    lines = [line for line in str(text or "").splitlines() if line.strip()][-FOOTER_LINES:]
    return sum(int(n) for line in lines for n in FOOTER_TASKS.findall(line))


def _texts(entry):
    """The strings of a transcript entry that a notification comes in: a queue-operation's content, or a user
    message's (a string, or its text blocks)."""
    if isinstance(entry.get("content"), str):
        yield entry["content"]
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        yield from (b.get("text") for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))


class Background:
    """The background tasks a worker's session has out, from its transcript: started by a Bash command run (or moved)
    into the background (its result's backgroundTaskId), an Agent run in the background (async_launched, its agentId)
    or another tool's taskId; done when its <task-notification> with a status comes, a background agent's hand-back,
    or TaskStop stops it. A turn that ends with one out isn't the worker's answer: the notification starts another turn.
    Read a little more each poll (only the lines added since)."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.file, self.offset, self.rest = None, 0, b""
        self.out = set()
        self.grew = None  # when the transcript last grew

    def poll(self, file):
        """Read what the transcript gained; the tasks still out."""
        if not file:
            return self.out
        try:
            size = os.path.getsize(file)
            if file != self.file or size < self.offset:  # another file, or one that started again
                self.file, self.offset, self.rest, self.out = file, 0, b"", set()
            if size == self.offset:
                return self.out
            with open(file, "rb") as f:
                f.seek(self.offset)
                data = self.rest + f.read()
                self.offset = f.tell()
        except OSError:
            return self.out
        self.grew = self.clock()
        *lines, self.rest = data.split(b"\n")
        for raw in lines:
            self.see(raw.decode("utf-8", "replace"))
        return self.out

    def see(self, raw):
        try:
            entry = json.loads(raw)
        except ValueError:
            return
        if not isinstance(entry, dict) or entry.get("isSidechain"):
            return
        result = entry.get("toolUseResult")
        if entry.get("type") == "user" and isinstance(result, dict):
            started = result.get("backgroundTaskId") or result.get("taskId") or (
                result.get("agentId") if result.get("status") == "async_launched" else None)
            if started:
                self.out.add(str(started))
            if result.get("task_id") and "message" in result:  # TaskStop
                self.out.discard(str(result["task_id"]))
        origin = entry.get("origin")
        if isinstance(origin, dict) and origin.get("handback") and origin.get("senderTaskId"):
            self.out.discard(str(origin["senderTaskId"]))
        if entry.get("type") not in ("user", "queue-operation"):
            return
        for text in _texts(entry):
            if text.lstrip().startswith("<task-notification>") and "<status>" in text:
                for tid in TASK_ID.findall(text):
                    self.out.discard(tid.strip())


class Store:
    """The worker folders: one per worker, each with meta.json written atomically. The CLI and the supervisor both
    change a worker's meta.json, so changes go through update, under a lock."""

    def __init__(self, root=None):
        self.root = root or STATE

    def folder(self, wid):
        return os.path.join(self.root, wid)

    def save(self, meta):
        new = not os.path.isdir(self.folder(meta["id"]))
        os.makedirs(self.folder(meta["id"]), exist_ok=True)
        path = os.path.join(self.folder(meta["id"]), "meta.json")
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)
        os.replace(path + ".tmp", path)
        if new:  # the folder of workers changes again now that its meta.json is there (agent.worker_sessions)
            os.utime(self.root)

    def update(self, wid, **changes):
        """Change some of a worker's fields (the rest as they are on disk now) and return it. A callable value is
        given the old value."""
        with open(os.path.join(self.folder(wid), ".lock"), "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            meta = self.load(wid)
            meta.update({k: v(meta.get(k)) if callable(v) else v for k, v in changes.items()})
            self.save(meta)
            return meta

    def load(self, wid):
        with open(os.path.join(self.folder(wid), "meta.json"), encoding="utf-8") as f:
            return json.load(f)

    def all(self):
        """Every worker, newest first."""
        try:
            ids = os.listdir(self.root)
        except OSError:
            return []
        metas = []
        for wid in ids:
            try:
                metas.append(self.load(wid))
            except (OSError, ValueError):
                continue
        return sorted(metas, key=lambda m: m.get("started") or 0, reverse=True)

    def find(self, ref):
        """A worker by id, a unique id prefix, or its label (the most recent one with it)."""
        ref = (ref or "").strip()
        metas = self.all()
        exact = [m for m in metas if m["id"] == ref]
        if exact:
            return exact[0]
        prefix = [m for m in metas if ref and m["id"].startswith(ref)]
        if len(prefix) == 1:
            return prefix[0]
        labelled = [m for m in metas if m.get("label") == ref]
        if labelled:
            return labelled[0]
        raise LookupError(f"no worker {ref!r}" + (" (more than one starts with it)" if len(prefix) > 1 else ""))

    def read(self, wid, name):
        try:
            with open(os.path.join(self.folder(wid), name), encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""


def alive(pid):
    """Whether pid is still one of ours (pids get reused, so the command has to be a dispatch worker). The full path and
    close_fds=False make subprocess use posix_spawn: a fork copies the page tables of the service, which has gigabytes of
    models loaded, and took 170 ms a worker with everything else in it stopped meanwhile."""
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    out = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True,
                         close_fds=False).stdout
    return "work.py" in out


def spawn_supervisor(wid, folder):
    """Start the supervisor detached: its own session, so the turn that started it can end."""
    with open(os.path.join(folder, "supervisor.log"), "ab") as log:
        return subprocess.Popen([sys.executable, "-I", SCRIPT, "_run", wid], start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True)


def worker_agent(meta):
    """The worker's Claude Code session (agent.Agent under the worker's own screen name and arguments)."""
    return agents.Agent(meta["dir"], name=meta.get("screen") or screen_name(meta["id"]),
                        args=worker_args(meta["session"]), options=lambda place: worker_options(meta))


def launch(prompt, directory, endpoint=None, run=subprocess.run, model=None, effort=None):
    """Start a worker from the service, as `dispatch work` from a shell: in directory, reporting to the agent there, for the
    endpoint (its name), on model and effort when asked for -> its meta. ValueError with the reason when it didn't start.
    Through the command, so that the supervisor runs in the system's Python and not as a copy of the service."""
    out = run(["/usr/bin/python3", "-I", SCRIPT, "--dir", claude_options.folder(directory), "--report-to", directory,
               *(["--endpoint", endpoint] if endpoint else []),
               *(["--model", model] if model else []), *(["--effort", effort] if effort else []), "--", prompt],
              capture_output=True, text=True, timeout=30, close_fds=False)
    m = re.search(r"started worker (\S+)", out.stdout)
    if out.returncode or not m:
        said = (out.stderr or out.stdout).strip().splitlines()
        raise ValueError(f"the worker didn't start: {said[-1].removeprefix('dispatch work: ') if said else 'no reason given'}")
    return Store().load(m[1])


class Workers:
    """Starts, supervises, lists, shows, tells, cancels and closes workers. The collaborators are injected for tests:
    spawn (the detached supervisor), make_worker (a worker's session, from its meta), make_agent (the notes session),
    titler (the model's title), sleep and clock, the claude path, and projects (where Claude Code keeps transcripts)."""

    def __init__(self, store=None, spawn=spawn_supervisor, make_worker=None, make_agent=None, claude=None,
                 clock=time.time, sleep=time.sleep, environ=None, titler=None, projects=None):
        self.store = store or Store()
        self.spawn, self.clock, self.sleep = spawn, clock, sleep
        self.make_worker = make_worker or worker_agent
        self.make_agent = make_agent or (lambda path: agents.Agent(path, options=agent_list.saved))
        self.projects = projects or agents.PROJECTS
        self.claude = claude
        self.environ = os.environ if environ is None else environ
        self.titler = titler or self.model_title
        self._doing = {}  # transcript path -> (its size, latest()), for row
        self._tasks = {}  # worker id -> its Background, for status
        self._settled = {}  # worker id -> (what it was judged on, when it finished), for status

    # -- the calling agent's side

    def start(self, prompt, directory, label=None, endpoint=None, report_to=None, title=None,
              close_after=CLOSE_AFTER, model=None, effort=None):
        """Record the worker and start its supervisor. With no title, the task's first sentence stands in until the
        supervisor has a model's (title_auto). model and effort: what its Claude Code runs on (--model, --effort),
        Claude Code's own when not asked for."""
        if not prompt.strip():
            raise ValueError("the task is empty")
        if not os.path.isdir(directory):
            raise ValueError(f"{directory} is not a folder")
        model, effort = (model or "").strip() or None, (effort or "").strip() or None
        said = claude_options.problem({"model": model, "effort": effort})
        if said:
            raise ValueError(said)
        wid = new_id()
        title = clip(title, TITLE_CLIP) if title and title.strip() else None
        meta = {"id": wid, "prompt": prompt, "title": title or fallback_title(prompt), "title_auto": not title,
                "dir": directory, "label": label or None, "endpoint": endpoint or None, "model": model, "effort": effort,
                "report_to": in_home(report_to or self.own_place() or places.folder()), "status": RUNNING, "pid": None,
                "session": str(uuid.uuid4()), "transcript": None, "screen": screen_name(wid),
                "close_after": close_after, "started": self.clock(), "ended": None, "error": None,
                "tells": 0, "last_tell": None, "reports": 0, "delivered": None}
        self.store.save(meta)
        self.spawn(wid, self.store.folder(wid))
        return meta

    def own_place(self):
        """The place of the session this runs in (screen says so in STY: <pid>.<name>) when it isn't a folder's own: its workers
        report to it, not to the folder's session."""
        return claude_options.place_of(self.environ.get("STY", "").partition(".")[2] or "-")

    def status(self, meta):
        """The status as it is now: a worker whose supervisor is gone (the Mac restarted) has failed if it was in a
        turn, and is closed otherwise. One that has no supervisor pid yet is given a minute to get one. One recorded
        as running that has settled is idle: only shown so, not written, as its supervisor owns that (one still running
        the code from before settled() would write "running" again)."""
        starting = meta.get("pid") is None and self.clock() - (meta.get("started") or 0) < STARTUP_SEC
        if meta["status"] in OPEN and not starting and not alive(meta.get("pid")):
            running = meta["status"] == RUNNING
            meta = self.store.update(
                meta["id"], status=FAILED if running else CLOSED, ended=meta.get("ended") or self.clock(),
                error="its supervisor stopped before it finished" if running else meta.get("error"),
                closed=None if running else "its supervisor stopped")
        elif meta["status"] == RUNNING and not starting:
            ended = self.settled(meta)
            if ended:
                return {**meta, "status": IDLE, "ended": ended, "background": None}
        return meta

    def settled(self, meta, background=None, session=None):
        """When a worker recorded as running really finished, if it isn't in a turn after all: its Claude Code has said
        "idle" for STUCK_SEC, its transcript and its follow-ups are as old, and no background task is out. None
        otherwise, and for one that has never replied (its task wasn't taken up: not done). A safety net for a turn that
        never started (a slash command told to it, say) or whose end wasn't seen. background and session: the
        supervisor's own."""
        path, now, told = self.transcript_of(meta), self.clock(), meta.get("told") or 0
        if not path or now - max(agents.last_active(path), told) < STUCK_SEC:
            return None
        info = agents.session_info(meta["session"])
        since = (info or {}).get("statusUpdatedAt")
        if not since or info.get("status") != "idle" or now - since / 1000 < STUCK_SEC:
            return None
        key = (os.path.getsize(path), since, told)
        if self._settled.get(meta["id"], (None,))[0] == key:
            return self._settled[meta["id"]][1]
        last = replied(path)
        if not last:
            return None
        if background is None:
            background = self._tasks.setdefault(meta["id"], Background(self.clock))
            background.poll(path)
            background.grew = agents.last_active(path)  # not when this reader first looked
        if self.waiting(background, session or self.make_worker(meta), agents.last_active(path)):
            return None
        self._settled[meta["id"]] = (key, max(last, told))
        return self._settled[meta["id"]][1]

    def tell(self, ref, text):
        """Paste a follow-up into a worker's session. Claude Code queues it if the worker is in a turn, and starts a
        new turn if it's idle; the supervisor reports that turn when it ends."""
        text = (text or "").strip()
        if not text:
            raise ValueError("the message is empty")
        meta = self.status(self.store.find(ref))
        if meta["status"] not in OPEN:
            raise ValueError(f"worker {meta['id']} is {meta['status']}: start a new one")
        session = self.make_worker(meta)
        if not session.running():
            raise ValueError(f"worker {meta['id']}'s session has ended: start a new one")
        name, root = getattr(session, "name", None), getattr(session, "asks", None)
        if meta.get("holds") and name and (session.holding() or asks.held(name, root)):  # it has a question open: its supervisor sends it after
            asks.ticket(name, text, meta["dir"], root, owner=meta["pid"], raw=True)
        else:
            session.type(text)
        return self.store.update(meta["id"], status=RUNNING, ended=None, error=None, tells=lambda n: (n or 0) + 1,
                                 last_tell=text, told=self.clock())

    def cancel(self, ref):
        """Interrupt the turn under way (Escape, as the user would). It's not reported, and the session stays up
        for follow-ups until it's closed."""
        meta = self.status(self.store.find(ref))
        if meta["status"] != RUNNING:
            return meta
        session = self.make_worker(meta)
        if session.running():
            session.interrupt()
            asks.stop(getattr(session, "name", None) or screen_name(meta["id"]), getattr(session, "asks", None))
        return self.store.update(meta["id"], status=CANCELLED, ended=self.clock(), error="cancelled")

    def dismiss(self, ref):
        """Take a worker that isn't running out of the lists (dismissed), closing its session first if it's still up
        (idle or cancelled). Its folder stays, so show still has it. ValueError for a running worker."""
        meta = self.status(self.store.find(ref))
        if meta["status"] == RUNNING:
            raise ValueError(f"worker {meta['id']} is running: cancel it first, or wait until it's done")
        if meta.get("dismissed"):
            return meta
        stray = meta["status"] == FAILED and meta.get("session") and self.make_worker(meta).running()
        if meta["status"] in OPEN or stray:
            meta = self.close(meta["id"], why="dismissed")
        return self.store.update(meta["id"], dismissed=True, dismissed_at=self.clock())

    def dismiss_finished(self):
        """Dismiss every worker that isn't running; the ones dismissed now."""
        return [self.dismiss(m["id"]) for m in self.listing(limit=None) if m["status"] != RUNNING]

    def close(self, ref, why="closed"):
        """Quit a worker's screen session (Claude Code with it)."""
        meta = self.store.find(ref)
        if meta["status"] == CLOSED:
            return meta
        self.make_worker(meta).stop()
        status = FAILED if meta["status"] == FAILED else CLOSED
        return self.store.update(meta["id"], status=status, ended=meta.get("ended") or self.clock(), closed=why)

    # -- the supervisor (dispatch work _run <id>)

    def run(self, wid):
        meta = self.store.update(wid, pid=os.getpid(), status=RUNNING, holds=True)  # holds: follow() sends what tell() held
        session = self.make_worker(meta)
        try:
            claude = self.claude or agents.find_claude()
            if not claude:
                raise OSError("can't find the claude command")
            if meta.get("title_auto"):
                env = {k: v for k, v in self.environ.items() if k not in SESSION_ENV}
                meta = self.name(meta, claude, env)
            session.start()
            self.ready(session, meta["dir"])
            session.type(BACKGROUND + meta["prompt"])
        except Exception as e:  # noqa: BLE001 -- a worker that can't start is a failed worker, reported as such
            try:
                session.stop()
            except Exception:  # noqa: BLE001
                pass
            meta = self.store.update(wid, status=FAILED, ended=self.clock(), error=str(e))
            return self.report(meta, FAILED, str(e))
        return self.follow(wid, session)

    def ready(self, session, directory):
        """Wait for Claude Code to be up. A folder it hasn't been told to trust fails the worker: only the user may
        answer that."""
        for _ in range(int(READY_SEC / 0.5)):
            if not session.running():
                raise OSError("Claude Code exited as it started")
            text = session.screen_text()
            if agents.TRUST_PROMPT in text:
                raise OSError(f"Claude Code asks whether to trust {directory}, and only you may answer that: run claude "
                              f"there once and trust it, then start the worker again")
            if READY_MARK in text:
                return
            self.sleep(0.5)
        raise OSError(f"Claude Code didn't start within {READY_SEC} s")

    def follow(self, wid, session, polls=None):
        """Follow the worker's transcript until its session ends: report each turn that ends with nothing queued,
        close the session once it has been idle close_after seconds. polls: at most this many (tests)."""
        meta = self.store.load(wid)
        transcript, background = self.transcript(meta), Background(self.clock)
        pending, quiet, n = False, None, 0  # a turn to report; since when the transcript has been quiet after it
        while polls is None or n < polls:
            n += 1
            got = transcript.poll()
            background.poll(transcript.file)
            if transcript.file and meta.get("transcript") != transcript.file:
                meta = self.store.update(wid, transcript=transcript.file)
            if got and any(m["role"] == "user" for m in got[1]):
                pending = True  # a prompt (the task, or a follow-up) started a turn, even if it ended in this poll
            meta = self.store.load(wid)
            if transcript.busy:
                pending, quiet = True, None
                if meta["status"] == IDLE:  # a turn of its own (a follow-up told just as the last one was reported)
                    meta = self.store.update(wid, status=RUNNING, ended=None)
                if meta.get("background"):  # back in a turn (a background task's notification started it)
                    meta = self.store.update(wid, background=None)
            elif pending:
                # quiet since the transcript last grew: a background task's notification is queued (a line of its own)
                # a moment before the turn it starts
                quiet = max(quiet or self.clock(), background.grew or 0)
                if self.clock() - quiet >= SETTLE_SEC:
                    out = self.waiting(background, session, quiet)
                    if out:  # still working in the background: its notification starts the next turn
                        if meta.get("background") != out:
                            meta = self.store.update(wid, background=out)
                    else:
                        pending, quiet = False, None
                        if meta.get("background"):
                            meta = self.store.update(wid, background=None)
                        meta = self.finished(meta, transcript.file)
            if n % SCREEN_EVERY == 1 and not session.running():
                return self.ended(meta)
            self.send_held(session)
            if n % SCREEN_EVERY == 1 and meta["status"] == RUNNING:
                ended = self.settled(meta, background, session)
                if ended:
                    transcript.busy, pending, quiet = False, False, None
                    said = replied(transcript.file)
                    if said > (meta.get("reported") or 0) and said >= (meta.get("told") or 0):  # its end wasn't seen
                        meta = self.finished(meta, transcript.file, ended)
                    else:  # reported already: just idle again, since then
                        meta = self.store.update(wid, status=IDLE, ended=ended, error=None, background=None)
            if meta["status"] == CLOSED:
                return meta
            idle_since = meta.get("ended") if meta["status"] in (IDLE, CANCELLED) and not pending else None
            if idle_since and self.clock() - idle_since >= meta.get("close_after", CLOSE_AFTER):
                session.stop()
                return self.store.update(wid, status=CLOSED, closed=f"idle for {round(meta['close_after'] / 60)} min")
            self.sleep(POLL_SEC)
        return self.store.load(wid)

    def waiting(self, background, session, since):
        """How many background tasks a turn that ended (and stayed ended since then) is still waiting on: the ones its
        transcript has out, or else the count in Claude Code's footer. Ones the transcript has out but the footer doesn't
        show, with the transcript quiet BACKGROUND_STALE, are taken as lost."""
        fresh = self.clock() - max(since, background.grew or since) < BACKGROUND_STALE
        if background.out and fresh:
            return len(background.out)
        try:
            shown = footer_tasks(session.screen_text())
        except Exception:  # noqa: BLE001 -- no window to read: the transcript alone
            shown = 0
        return shown or (len(background.out) if fresh else 0)

    def finished(self, meta, file, ended=None):
        """A turn ended (at ended, default now) and nothing more came: the worker is idle, and reports its last reply. A
        cancelled turn isn't reported."""
        if meta["status"] == CANCELLED:
            return meta
        follow_up = (meta.get("reports") or 0) > 0
        meta = self.store.update(meta["id"], status=IDLE, ended=ended or self.clock(), error=None,
                                 background=None, reported=replied(file), reports=lambda n: (n or 0) + 1)
        return self.report(meta, "done", reply(file), follow_up)

    def ended(self, meta):
        """The screen session went away (closed, or Claude Code quit): failed if it was in a turn."""
        if meta["status"] == RUNNING:
            meta = self.store.update(meta["id"], status=FAILED, ended=self.clock(),
                                     error="Claude Code exited before it finished")
            return self.report(meta, FAILED, meta["error"])
        if meta["status"] != CLOSED:
            meta = self.store.update(meta["id"], status=CLOSED, closed=meta.get("closed") or "its session ended")
        return meta

    def report(self, meta, status, text, follow_up=False):
        delivered, error = self.deliver(meta, report_text(meta, status, text, follow_up))
        if delivered is None:
            return self.store.load(meta["id"])
        return self.store.update(meta["id"], **self.delivery(meta, delivered, error))

    def name(self, meta, claude, env):
        """Give a worker with no title of its own a model's (a few seconds); the first sentence stays if that fails."""
        try:
            title = clean_title(self.titler(claude, meta["prompt"], meta["dir"], env))
        except Exception:  # noqa: BLE001 -- the fallback title is already there
            title = None
        return self.store.update(meta["id"], title=title) if title else meta

    @staticmethod
    def model_title(claude, prompt, directory, env):
        out = subprocess.run(title_command(claude, prompt), cwd=directory, env=env, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=TITLE_SEC)
        return out.stdout if out.returncode == 0 else None

    def send_held(self, session):
        """Type the follow-ups tell() held into the worker's session, once its question is answered."""
        name, root = getattr(session, "name", None), getattr(session, "asks", None)
        try:
            if name and asks.held(name, root):
                session.flush(owner=os.getpid())
        except Exception as e:  # noqa: BLE001 -- the next poll tries again
            print(f"sending a held follow-up: {e}", file=sys.stderr)

    def deliver(self, meta, text):
        """Paste a report into the notes session -> (sent, error). Agent.send takes turns with everything else that is sent there
        (two pastes would mix), and holds the report while that session has a question open: then this goes on in a thread, so
        the worker's own session is still followed, and sent is None until it went."""
        done = threading.Event()
        held = threading.Event()
        out = [False, None]

        def send():
            try:
                self.make_agent(meta["report_to"]).send(text, on_held=held.set)
                out[0] = True
            except Exception as e:  # noqa: BLE001 -- recorded on the worker; the result is still in show
                out[1] = str(e)
            done.set()
            if held.is_set():
                self.store.update(meta["id"], **self.delivery(meta, *out))
        threading.Thread(target=send, name="report").start()  # not a daemon: the supervisor stays until it went
        while not done.wait(0.05):
            if held.is_set():
                return None, None
        return tuple(out)

    @staticmethod
    def delivery(meta, delivered, error):
        """The worker's fields that say whether its report was delivered."""
        changes = {"delivered": delivered}
        if error:
            changes["error"] = (meta.get("error") or "") + f" (report not delivered: {error})"
        return changes

    # -- reading

    def listing(self, limit=20, dismissed=False):
        """The workers, newest first, without the dismissed ones unless dismissed is true."""
        return [self.status(m) for m in self.store.all() if dismissed or not m.get("dismissed")][:limit]

    def transcript(self, meta):
        """A reader of the worker's session, as the front agent's is read (agent.Transcript, pinned to it)."""
        return agents.Transcript(meta["dir"], self.projects, session=meta["session"])

    def transcript_of(self, meta):
        """The worker's transcript file, or None (not written yet, or a worker from before sessions)."""
        if meta.get("transcript") and os.path.exists(meta["transcript"]):
            return meta["transcript"]
        return agents.session_transcript(meta["dir"], meta["session"], self.projects) if meta.get("session") else None

    def doing(self, meta):
        """What the worker did last (latest). Read again only when its transcript grew."""
        path = self.transcript_of(meta)
        try:
            size = os.path.getsize(path)
        except (OSError, TypeError):
            return ""
        if self._doing.get(path, (None,))[0] != size:
            self._doing[path] = (size, latest(path))
        return self._doing[path][1]

    def row(self, meta):
        """A worker as the Agent tab and the HUD list it (chat.js worker): no output, with its title (the first sentence
        of its task for one from before titles) and its latest activity."""
        out = {k: meta.get(k) for k in ROW_KEYS}
        out["title"] = out["title"] or fallback_title(meta.get("prompt"))
        out["doing"] = self.doing(meta)
        return out

    def reporting_to(self, directory, limit=LIST_MAX):
        """The workers whose report goes to the agent in directory, newest first."""
        return [m for m in self.listing(limit=limit) if same_dir(m.get("report_to"), directory)]

    def show(self, ref):
        """A worker with what it did last (progress), its latest activity (doing) and its last reply (result)."""
        meta = self.status(self.store.find(ref))
        path = self.transcript_of(meta)
        if path:
            meta["progress"] = _from_tail(path, progress) or []
            meta["doing"] = (meta["progress"] or [""])[-1]
            meta["result"] = reply(path)
        else:  # not started yet, or a worker from before sessions (its result.txt)
            meta["progress"], meta["doing"] = [], ""
            meta["result"] = self.store.read(meta["id"], "result.txt")
        meta["transcript"] = path
        return meta

    def conversation(self, meta):
        """A worker's session as the Agent tab shows the front agent's: (messages, busy), read the same way
        (agent.Transcript, pinned to its session). Only a running worker is busy (see settled)."""
        if not meta.get("session"):
            return [{"role": "user", "text": meta["prompt"].strip(), "time": None}], False
        t = self.transcript(meta)
        got = t.poll()
        return (got[1] if got else []), t.busy and meta["status"] == RUNNING


def _when(t):
    return time.strftime("%a %H:%M", time.localtime(t)) if t else "-"


def format_show(m):
    lines = [f"{m['id']}  {m['status']}" + (f"  {m['label']}" if m.get("label") else ""),
             f"title: {m.get('title') or fallback_title(m['prompt'])}", f"task: {m['prompt'].strip()}",
             f"dir: {m['dir']}", f"started: {_when(m.get('started'))}"]
    if m.get("model"):
        lines.append(f"model: {m['model']}" + (f"  ({claude_options.EFFORT_NAMES.get(m['effort'], m['effort'])} effort)"
                                               if m.get("effort") else ""))
    if m.get("ended") and m["status"] != RUNNING:
        lines.append(f"{'last turn ended' if m['status'] == IDLE else 'ended'}: {_when(m['ended'])}")
    if m.get("endpoint"):
        lines.append(f"endpoint: {m['endpoint']}")
    if m.get("screen") and m["status"] in OPEN:
        lines.append(f"watch: screen -r {m['screen']}  (ctrl-a d leaves it running)")
    if m.get("session"):
        lines.append(f"session: {m['session']}" + (f"  ({m['transcript']})" if m.get("transcript") else ""))
    if m.get("tells"):
        lines.append(f"follow-ups: {m['tells']}, the last: {clip(m.get('last_tell'), 200)}")
    if m.get("closed") and m["status"] == CLOSED:
        lines.append(f"closed: {m['closed']}")
    if m.get("dismissed"):
        lines.append(f"dismissed: {_when(m.get('dismissed_at'))}")
    if m.get("error") and m["status"] in (FAILED, CANCELLED):
        lines.append(f"error: {m['error']}")
    if m.get("background") and m["status"] == RUNNING:
        lines.append(f"waiting on {m['background']} background task{'' if m['background'] == 1 else 's'}")
    if m.get("doing"):
        lines.append(f"latest activity: {m['doing']}")
    if m["status"] == RUNNING:
        lines += ["progress:"] + [f"  {p}" for p in m.get("progress") or ["(nothing yet)"]]
    lines += ["latest reply:" if m["status"] == RUNNING else "result:", m.get("result") or "(none)"]
    if m.get("delivered") is False:
        lines.append("(the last report to the notes agent was not delivered)")
    return "\n".join(lines)


def cli(argv=None, workers=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["_run"]:  # the supervisor, detached by spawn_supervisor
        (workers or Workers()).run(argv[1])
        return 0
    w = workers or Workers()
    if argv[:1] in (["list"], ["ls"]):
        if argv[1:] not in ([], ["--all"]):
            sys.exit("usage: dispatch work list [--all]")
        rows = w.listing(dismissed=argv[1:] == ["--all"])
        print("\n".join(f"{m['id']}  {m['status']:<9} {clip(m.get('label') or m.get('title') or m['prompt'], 40):<40} "
                        f"{_when(m.get('started'))}  {m['dir']}" + ("  (dismissed)" if m.get("dismissed") else "")
                        for m in rows) or "no workers")
        return 0
    if argv[:1] == ["dismiss"]:
        if len(argv) != 2:
            sys.exit("usage: dispatch work dismiss <id|label> | --all-finished")
        if argv[1] == "--all-finished":
            gone = w.dismiss_finished()
            print(f"dismissed {len(gone)} worker{'' if len(gone) == 1 else 's'}" +
                  (": " + ", ".join(m["id"] for m in gone) if gone else ""))
            return 0
        try:
            m = w.dismiss(argv[1])
        except (LookupError, ValueError) as e:
            sys.exit(f"dispatch work: {e}")
        print(f"{m['id']} {m['status']}, dismissed")
        return 0
    if argv[:1] == ["tell"]:
        if len(argv) < 3:
            sys.exit('usage: dispatch work tell <id|label> "message"')
        try:
            m = w.tell(argv[1], " ".join(argv[2:]))
        except (LookupError, ValueError) as e:
            sys.exit(f"dispatch work: {e}")
        print(f"told worker {m['id']}; it reports to {m['report_to']} when it's done")
        return 0
    if argv[:1] in (["show"], ["cancel"], ["close"]):
        if len(argv) != 2:
            sys.exit(f"usage: dispatch work {argv[0]} <id|label>")
        try:
            if argv[0] == "show":
                print(format_show(w.show(argv[1])))
                return 0
            m = w.cancel(argv[1]) if argv[0] == "cancel" else w.close(argv[1])
        except LookupError as e:
            sys.exit(f"dispatch work: {e}")
        print(f"{m['id']} {m['status']}")
        return 0 if m["status"] != RUNNING else 1
    p = argparse.ArgumentParser(prog="dispatch work", description="Start a worker: a Claude Code session in the "
                                "background (screen) that reports back to the notes agent each time it's done. Also: "
                                "work list | show | tell | cancel | close | dismiss.")
    p.add_argument("task", help="what the worker should do (as a prompt)")
    p.add_argument("-d", "--dir", default=os.getcwd(), help="the folder it works in (default: this one)")
    p.add_argument("-l", "--label", help="a short name for it")
    p.add_argument("-t", "--title", help="a human-readable title (3 to 7 words) for the Agent tab and the HUD; "
                   "default: one a model makes from the task")
    p.add_argument("-e", "--endpoint", help="the endpoint (room) the report is for, so the agent knows where to speak")
    p.add_argument("--report-to", help="the agent session the report goes to (default: the notes folder's, or the one that "
                   "starts it, when that is another agent in a folder)")
    p.add_argument("--close-after", type=float, default=CLOSE_AFTER / 60, metavar="MIN",
                   help="close its session after this many minutes idle (default: 120)")
    p.add_argument("-m", "--model", metavar="MODEL",
                   help="the model it runs on, as claude --model takes it (sonnet, opus, haiku, or a full name); "
                        "default: Claude Code's own. Pick by the task: a quick, cheap one for routine work, a bigger "
                        "one for hard work")
    p.add_argument("--effort", choices=claude_options.EFFORTS, metavar="LEVEL",
                   help="the reasoning effort for its model (default: the model's own)")
    a = p.parse_args(argv)
    try:
        meta = w.start(a.task, os.path.abspath(os.path.expanduser(a.dir)), a.label, a.endpoint, a.report_to, a.title,
                       close_after=max(60, round(a.close_after * 60)), model=a.model, effort=a.effort)
    except ValueError as e:
        sys.exit(f"dispatch work: {e}")
    where = f" ({meta['label']})" if meta["label"] else ""
    print(f"started worker {meta['id']}{where} in {meta['dir']} (screen -r {meta['screen']}); "
          f"it reports to {meta['report_to']}")
    return 0


if __name__ == "__main__":
    sys.exit(cli())
