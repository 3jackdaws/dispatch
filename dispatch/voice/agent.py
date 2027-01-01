"""A Claude Code session kept running in a detached GNU screen, that voice input sends prompts to
(wake phrases like "agent:~/notes"). Nothing has to be in front: the text is pasted into the screen.

Claude Code runs in auto permission mode, so it can work without anyone at the keyboard, and is told (SPOKEN)
to speak a short summary with `~/.local/bin/speak` when it's done. Watch it, or take
over, with `screen -r <name>` (session_name() gives the name). The same session is kept while it's in use;
after `window` seconds without a prompt, the next one starts with /clear. What is said to the session itself ("clear
context", "switch to sonnet") is session_commands.py, on this Agent. The first time in a directory, Claude Code asks whether to trust it:
nothing is sent until the user has answered that themselves (screen -r).

The model, effort and prompt cache it starts with are its agent's (agent_list.py). A folder can have more than one agent, with a session
each: "/Users/me/notes [agent=haiku]" is a place like any folder here (claude_options.py).

Claude Code writes each session's transcript to ~/.claude/projects/<directory, - for /.>/<session>.jsonl
(/clear starts a new one); Transcript follows the one last active and turns it into messages for the app.
"""
import glob
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime

from .. import asks, claude_options, pasted, prompt_meta
from .launch import in_home

log = logging.getLogger("dispatch.agent")
PREFIX = "agent:"
# Nobody watches the screen, so the agent says what it did out loud.
SPOKEN = ("You are running headless: the user gave this request by voice and isn't watching the terminal. "
          "When you finish a request, or need the user's input, run `~/.local/bin/speak` with a short spoken summary, "
          "without waiting for it to finish (run it in the background): "
          "one or two plain sentences on what you did or what you need, no code, paths or markdown. "
          "Example: ~/.local/bin/speak \"Done. The tests pass and I committed the fix.\" "
          "Decide ordinary things yourself instead of asking. When an answer would really help, ask one short question "
          "aloud with speak and end your turn. Rarely, when a few clear choices help, use the AskUserQuestion tool "
          "instead: one very short question with two to four short suggested answers. Dispatch shows it as a card and "
          "says it aloud, so don't speak it yourself. This is only about ordinary choices: still ask before anything "
          "risky or hard to undo, and if a permission is refused, don't look for another way to do the same thing.")
COMMAND = ["claude", "--permission-mode", "auto", "--append-system-prompt", SPOKEN]
SCREENS = ["/opt/homebrew/bin/screen", "/usr/local/bin/screen", "/usr/bin/screen"]  # Homebrew's is newer
# The settings app may run without the shell's PATH: look here for claude too.
PATHS = ["~/.local/bin", "~/.claude/local", "/opt/homebrew/bin", "/usr/local/bin"]
STARTUP_SEC = 4  # Claude Code takes this long before it reads its input
ENTER_DELAY_SEC = 0.3  # Enter right after a paste would be part of the paste
COMMAND_TEXT = re.compile(r"/[\w:.-]+(?:\s|$)")  # a text that is a slash command: typed in pieces of
PIECE_CHARS, PIECE_GAP_SEC = 250, 0.2  # so many characters (at most 1000 bytes), so far apart
HELD_SEC = 1  # how often a prompt that is held looks whether it can go
# Set by a Claude Code session for what it runs; the agent is a session of its own (the app may have been
# started from Claude Code, e.g. make app there).
SESSION_ENV = {"CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION",
               "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_SSE_PORT", "CLAUDE_CODE_EXECPATH",
               "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN"}
WORKING = "esc to interrupt"  # on Claude Code's status line during a turn
TRUST_PROMPT = "trust this folder"  # Claude Code's first run in a directory: only the user may answer that
STAMPS = os.path.expanduser("~/Library/Caches/com.ian.dispatch")  # when each session last got a prompt
PROJECTS = os.path.expanduser("~/.claude/projects")
SESSIONS = os.path.expanduser("~/.claude/sessions")  # <pid>.json: what each running Claude Code says of itself (Agent.info)
WORKERS = os.environ.get("DISPATCH_WORKERS") or os.path.expanduser("~/.local/state/dispatch/workers")  # work.py's state
MAX_MESSAGES = 300  # of a transcript, kept for the app
TOOL_ARGS = ["description", "command", "file_path", "path", "pattern", "url", "query", "prompt"]  # what a tool call shows
OUTPUT_TOOLS = ("Bash",)  # tool calls shown with their command and output (the app opens one to show them)
OUTPUT_MAX = 4000  # characters of a command's output kept for the app


def is_agent(spec):
    return spec.strip().lower().startswith(PREFIX)


def directory(spec):
    """The directory an agent: spec runs Claude Code in (see launch.in_home), or the place of another agent's session in it (claude_options.py)."""
    return in_home(spec.strip()[len(PREFIX):])


def session_name(path):
    """The screen session's name for a directory: readable, and unique per directory, and for each other agent in it."""
    folder, own = claude_options.split(claude_options.real(path))
    if own:  # (short: the name is part of a socket's path, which has a limit)
        base = re.sub(r"[^\w-]+", "-", "-".join([os.path.basename(folder)[:20], *own.values()])).strip("-")[:40]
        return f"dispatch-{base}-{hashlib.sha1(claude_options.join(folder, own).encode()).hexdigest()[:6]}"
    base = re.sub(r"[^\w-]+", "-", os.path.basename(os.path.normpath(path))).strip("-") or "home"
    return f"dispatch-{base}-{hashlib.sha1(os.path.normpath(path).encode()).hexdigest()[:6]}"


def find_screen():
    return next((s for s in SCREENS if os.access(s, os.X_OK)), shutil.which("screen"))


def find_claude():
    path = os.pathsep.join([os.environ.get("PATH", "")] + [os.path.expanduser(p) for p in PATHS])
    return shutil.which(COMMAND[0], path=path)


class Agent:
    """One directory's Claude Code session. run is subprocess.run's stand-in for tests. name and args are for a
    session that isn't the directory's own (a dispatch work worker: its own screen name, and claude's arguments
    instead of COMMAND's). asks: the folder of its open questions and of the prompts held for it (asks.py). path: a directory or a
    place (claude_options.py). options(place) -> the model, effort and cache to start with, asked each time it starts; without it, Claude Code's own."""

    def __init__(self, path, window=30 * 60, run=subprocess.run, sleep=time.sleep, clock=time.time,
                 screen=None, claude=None, stamps=STAMPS, name=None, args=None, asks=None, options=None):
        self.place, self.path, self.window = path, claude_options.folder(path), window
        self.options = options or (lambda place: {})
        self.run, self.sleep, self.clock = run, sleep, clock
        self.screen = screen or find_screen()
        self.claude = claude or find_claude()
        self.name = name or session_name(path)
        self.args = list(COMMAND[1:] if args is None else args)
        self.stamp = os.path.join(stamps, f"agent-{self.name}")
        self.asks = asks

    def screen_cmd(self, *args):
        return self.run([self.screen, "-S", self.name, "-p", "0", *args], capture_output=True, text=True)

    def screen_pid(self):
        """The process of the running screen session, or None. One that crashed leaves its socket, which screen goes on listing as
        "(Dead ???)", also beside a live one of the same name: that isn't running."""
        out = self.run([self.screen, "-ls", self.name], capture_output=True, text=True).stdout
        m = re.search(rf"^\s*(\d+)\.{re.escape(self.name)}\s(?!.*\bdead\b)", out, re.M | re.I)
        return int(m[1]) if m else None

    def running(self):
        return self.screen_pid() is not None

    def info(self):
        """What the Claude Code in the screen says of itself (its file in SESSIONS): {"sessionId", "status" ("idle",
        "busy", or "waiting" for an answer on its screen), ...}; None if it isn't running or doesn't say."""
        parent = self.screen_pid()
        if parent is None:
            return None
        out = self.run(["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout
        for line in out.splitlines():
            pid, _, ppid = line.strip().partition(" ")
            if ppid.strip() != str(parent):
                continue
            try:
                with open(os.path.join(SESSIONS, f"{pid}.json"), encoding="utf-8") as f:
                    info = json.load(f)
            except (OSError, ValueError):
                continue
            if isinstance(info, dict) and info.get("sessionId"):
                return info
        return None

    def status(self):
        """"idle", "busy" (in a turn), "waiting" (for an answer on its screen), or None when it isn't running."""
        info = self.info()
        if info and info.get("status"):
            return info["status"]
        if not self.running():
            return None
        return "busy" if WORKING in self.screen_text() else "idle"  # a Claude Code that keeps no such file

    def transcript(self):
        """The transcript of the session in the screen: exactly that one when Claude Code says which it is (None until it's
        written), else the folder's last active one."""
        info = self.info()
        return session_transcript(self.path, info["sessionId"], PROJECTS) if info else latest_transcript(self.place, PROJECTS)

    def start(self):
        if not self.screen:
            raise OSError("GNU screen isn't installed (brew install screen)")
        if not self.claude:
            raise OSError("can't find the claude command")
        if os.path.basename(self.path).startswith("@") and not os.path.isdir(self.path):
            raise OSError(f"there is no agent {os.path.basename(self.path)} any more: choose another one in Settings")
        env = {k: v for k, v in os.environ.items() if k not in SESSION_ENV}
        options, own = self.options(self.place), self.place != self.path
        if own:
            claude_options.keep(self.name, self.place)
        self.run([self.screen, "-wipe", self.name], capture_output=True, text=True)  # the sockets of ones that crashed
        self.run([self.screen, "-dmS", self.name, self.claude, *self.args, *claude_options.args(options), *asks.claude_args(
            self.name, settings=claude_options.settings(options), hooks=claude_options.hook_settings(self.name) if own else None)],
                 cwd=self.path, env=env, check=True)
        self.note_options(options)
        self.forget()
        self.sleep(STARTUP_SEC)

    def note_options(self, options):
        """Keep what the session was started with (no file: nothing of its own)."""
        path = f"{self.stamp}.options"
        if options:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(options, f)
        elif os.path.exists(path):
            os.unlink(path)

    def outdated(self):
        """Whether the settings changed since the session started."""
        try:
            with open(f"{self.stamp}.options", encoding="utf-8") as f:
                was = json.load(f)
        except (OSError, ValueError):
            was = {}
        return was != self.options(self.place)

    def renew(self):
        """Start the session anew, for settings that changed -> whether it was: not while it works, or has something running in the
        background."""
        from .. import work
        if self.status() != "idle" or work.footer_tasks(self.screen_text()):
            return False
        self.stop()
        for _ in range(40):
            if not self.running():
                self.start()
                return True
            self.sleep(0.2)
        return False

    def screen_text(self):
        """What the session's window shows now."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "screen.txt")
            self.screen_cmd("-X", "hardcopy", path)
            for _ in range(10):  # screen writes it a moment later
                if os.path.exists(path):
                    with open(path, encoding="utf-8", errors="replace") as f:
                        return f.read()
                self.sleep(0.05)
        return ""

    def trusting(self):
        """Whether Claude Code is asking whether to trust the folder (it waits for the user's answer)."""
        return TRUST_PROMPT in self.screen_text()

    def check_trusted(self):
        if self.trusting():
            raise OSError(f"Claude Code asks whether to trust {self.path}. Answer it yourself "
                          f"(screen -r {self.name}, then ctrl-a d to leave it running), then say it again")

    def stop(self):
        if self.running():
            self.screen_cmd("-X", "quit")

    def press(self, keys):
        """Press keys, given as the characters a terminal sends (e.g. "\\033[B", the down arrow)."""
        self.screen_cmd("-X", "stuff", keys)

    def interrupt(self):
        """Press Escape: Claude Code stops the turn under way (what the user does to stop it)."""
        self.press("\033")

    def type(self, text, before_enter=None):
        """Paste text literally (screen's stuff would read ^ and \\ as escapes), then press Enter. before_enter: called just
        before that; if it returns False, Enter isn't pressed -> whether it was. A long slash command goes in pieces: what comes
        in one go over about 1 KB is pasted content to Claude Code, which it doesn't read a command in."""
        size = PIECE_CHARS if COMMAND_TEXT.match(text) else max(1, len(text))
        for n in range(0, len(text), size):
            if n:
                self.sleep(PIECE_GAP_SEC)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as f:
                f.write(text[n:n + size])
            try:
                self.screen_cmd("-X", "readbuf", f.name)
                self.screen_cmd("-X", "paste", ".")
            finally:
                os.unlink(f.name)
        if text:
            self.sleep(ENTER_DELAY_SEC)
        if before_enter and not before_enter():
            return False
        self.screen_cmd("-X", "stuff", "\r")
        return True

    def last_prompt(self):
        try:
            return os.path.getmtime(self.stamp)
        except OSError:
            return None

    def forget(self):
        """A fresh conversation: the next prompt doesn't need a /clear first."""
        try:
            os.unlink(self.stamp)
        except OSError:
            pass

    # -- the hold: nothing is typed into the session while it has a question open (asks.py)

    def holding(self):
        """Whether the session has a question open: Enter would answer it."""
        if asks.opened(self.name, self.asks):
            return True
        pid = self.screen_pid()
        if pid is None:
            asks.trust_over(self.name, self.asks)
            return False
        info = self.info()
        if info is None and self.trusting():
            asks.note_trust(self.name, self.path, self.asks)
            return True
        asks.trust_over(self.name, self.asks)
        return bool(info) and info.get("status") == "waiting"

    def send(self, text, on_held=None, mine=None):
        """Send a prompt, starting Claude Code if it isn't running, or clearing it if it has been idle. Its [from X]
        and [heard ...] tags aren't typed: they go to the UserPromptSubmit hook (prompt_meta), which tells Claude.
        While the session has a question open it waits, and the prompts of every process go in the order they came (asks.ticket);
        on_held is called once if it has to. mine: the place it already has (AgentTarget)."""
        mine, held = mine or asks.ticket(self.name, text, self.path, self.asks), False
        try:
            while True:
                if self.flush(mine, held):
                    return
                if not held:
                    held = True
                    if on_held:
                        on_held()
                self.sleep(HELD_SEC)
        finally:
            mine.done()

    def flush(self, mine=None, held=True, owner=None):
        """Send what may go now, in order: the prompts of processes that are gone, those of the process owner, and mine ->
        whether mine went (without mine, whether nothing is left that this could send)."""
        while True:
            with asks.turn(self.name, self.asks):
                first, unsure = asks.head(self.name, self.asks)
                for text in unsure:
                    log.warning("%s: Dispatch stopped while it typed this prompt, so it isn't sent again: %r", self.name, text[:200])
                if first is None:
                    return True
                its = mine is not None and first.path == mine.path
                if not (its or first.orphan() or owner is not None and first.data.get("pid") == owner) or self.holding():
                    return False
                if not self._deliver(mine if its else first, held or not its):
                    continue
                if its:
                    return True

    def _deliver(self, ticket, held):
        """Type a ticket's prompt -> whether it went (a question came up first, or the session was replaced: not yet)."""
        data = ticket.data
        if not isinstance(data.get("text"), str):
            ticket.done()
            return True
        text, meta = (data["text"], None) if data.get("raw") else prompt_meta.split(data["text"])
        if not self.running():
            if data.get("raw"):  # a follow-up to a worker whose session has ended
                log.warning("%s has ended: a follow-up to it is dropped: %r", self.name, text[:200])
                ticket.done()
                return True
            self.start()
            if self.holding():
                return False
        elif not data.get("raw") and not held:  # (one that was held goes on in the conversation that asked)
            last = self.last_prompt()
            if last is not None and self.clock() - last > self.window:
                if not (self.outdated() and self.renew()):
                    self.type("/clear")
                elif self.holding():
                    return False
        if meta:
            try:
                prompt_meta.write(text, meta, self.path)
            except OSError:
                pass  # the prompt still goes, without its context
        ticket.sending()
        session = self.screen_pid()

        def clear_to_enter():
            """A question that came up as the text was pasted would get the Enter: wait until it is over."""
            while self.holding():
                self.sleep(HELD_SEC)
            return self.screen_pid() == session
        if not self.type(text, clear_to_enter):
            ticket.unsent()
            return False
        ticket.done()
        if not data.get("raw"):
            os.makedirs(os.path.dirname(self.stamp), exist_ok=True)
            with open(self.stamp, "w"):
                pass  # its mtime says when
        return True


def session_info(session):
    """What the running Claude Code with this session id says of itself (its file in SESSIONS; "status" is "idle", "busy" or
    "waiting", since "statusUpdatedAt" in ms), or None. Without the screen, so any process can ask cheaply."""
    for path in glob.glob(os.path.join(SESSIONS, "*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                info = json.load(f)
            if isinstance(info, dict) and info.get("sessionId") == session:
                os.kill(int(info["pid"]), 0)  # a file left by one that died says nothing
                return info
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def transcript_dirs(path, projects=PROJECTS):
    """Where Claude Code keeps the transcripts of sessions in path (as given, and with symlinks resolved)."""
    return [os.path.join(projects, re.sub(r"[^A-Za-z0-9]", "-", p)) 
            for p in dict.fromkeys([claude_options.folder(path), os.path.realpath(claude_options.folder(path))])]


def latest_transcript(path, projects=PROJECTS, workers=None):
    """The session transcript in path that was last active (last_active), leaving out dispatch work workers' sessions (they run in the same folders
    but are sessions of their own; workers: their session ids, default worker_sessions()), and those of the other agents in the
    folder. Of such an agent's place: its own latest session that has a transcript."""
    if claude_options.split(path)[1]:
        return next((t for s in claude_options.sessions(session_name(path)) if (t := session_transcript(path, s, projects))), None)
    skip = (worker_sessions() if workers is None else workers) | set(claude_options.sessions())
    files = [f for d in transcript_dirs(path, projects) for f in glob.glob(os.path.join(d, "*.jsonl"))
             if os.path.basename(f)[:-len(".jsonl")] not in skip]
    return max(files, key=last_active, default=None)


_active = {}  # transcript -> ((mtime, size), when it was last active)
TAIL_CHUNK = 65536


def last_active(path):
    """When a session transcript was last active: the time of its last timestamped line, else (none yet) the file's
    mtime. Not just the mtime: Claude Code also appends lines with no timestamp (permission mode, title, ...) to an old
    session, e.g. one left open in another screen, which would make a days-old session look like the newest. Read from
    the end, and again only when the file changed."""
    try:
        st = os.stat(path)
    except OSError:
        return 0
    sig = (st.st_mtime_ns, st.st_size)
    hit = _active.get(path)
    if hit and hit[0] == sig:
        return hit[1]
    when, size = None, TAIL_CHUNK
    try:
        with open(path, "rb") as f:
            while when is None:
                f.seek(max(0, st.st_size - size))
                lines = f.read().split(b"\n")
                whole = size >= st.st_size
                for line in reversed(lines if whole else lines[1:]):  # the first may be cut off
                    if b'"timestamp"' not in line:
                        continue
                    try:
                        when = _epoch(json.loads(line).get("timestamp"))
                    except (ValueError, AttributeError):
                        continue
                    if when is not None:
                        break
                if whole:
                    break
                size *= 4
    except OSError:
        pass
    when = st.st_mtime if when is None else when
    _active[path] = (sig, when)
    return when


def _epoch(ts):
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def session_transcript(path, session, projects=PROJECTS):
    """The transcript of one session in path (Claude Code writes it under the folder's resolved path), or None until
    it's there."""
    return next((f for d in transcript_dirs(path, projects) if os.path.exists(f := os.path.join(d, f"{session}.jsonl"))),
                None)


_worker_sessions = (None, frozenset())  # (the workers folder's mtime, their session ids)


def worker_sessions(root=None):
    """The session ids of dispatch work workers (work.py), from their meta.json; read again only when the workers
    folder changed (work.py touches it after recording a new worker)."""
    global _worker_sessions
    root = root or WORKERS
    try:
        mtime = os.stat(root).st_mtime_ns
    except OSError:
        return frozenset()
    if _worker_sessions[0] == (root, mtime):
        return _worker_sessions[1]
    ids = set()
    for name in os.listdir(root):
        try:
            with open(os.path.join(root, name, "meta.json"), encoding="utf-8") as f:
                sid = json.load(f).get("session")
        except (OSError, ValueError, AttributeError):
            continue
        if sid:
            ids.add(sid)
    _worker_sessions = ((root, mtime), frozenset(ids))
    return _worker_sessions[1]


def _clip(text, n=200):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1] + "…"


def tool_label(block):
    """A tool_use block -> what the call does, e.g. "Bash Check recent activity" (clipped)."""
    args = block.get("input") or {}
    arg = next((args[k] for k in TOOL_ARGS if isinstance(args.get(k), str) and args[k].strip()), "")
    return _clip(f"{block.get('name', 'tool')} {arg}".strip())


def _clip_block(text, n):
    """text with its line breaks, clipped to n characters."""
    text = str(text).strip()
    return text if len(text) <= n else text[:n - 1] + "…"


def hook_context(entry):
    """The Dispatch context the UserPromptSubmit hook gave a prompt (prompt_meta.hook), from its attachment line (it
    follows the prompt's user line): "Dispatch: from Office · heard 4c26f5 · 94% agree"; None for any other line."""
    a = entry.get("attachment") if entry.get("type") == "attachment" else None
    if not isinstance(a, dict) or a.get("type") != "hook_additional_context" or entry.get("isSidechain"):
        return None
    content = a.get("content")
    lines = content if isinstance(content, list) else [content]
    return next((x.strip() for x in lines if isinstance(x, str) and prompt_meta.parse(x)), None)


def messages(entry, calls=None):
    """One transcript line -> messages for the app: {"role": "user" | "assistant" | "tool" | "command" | "context",
    "text", "time"}. Leaves out thinking, tool results, and what Claude Code adds to the conversation itself.
    "context": the hook's Dispatch context for the user message before it (chat.js shows it under that one).
    A Bash call also has its tool_use "id", "command", "output" (None until its result is read) and "error"; calls (tool_use id -> its
    message) pairs a result read on a later line with the call, so pass the same dict for every line of a transcript."""
    kind, msg = entry.get("type"), entry.get("message") or {}
    ctx = hook_context(entry)
    if ctx:
        return [{"role": "context", "text": ctx, "time": entry.get("timestamp")}]
    if kind not in ("user", "assistant") or entry.get("isMeta") or entry.get("isSidechain") or entry.get("isCompactSummary"):
        return []
    content = msg.get("content")
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
    out = []
    for b in blocks:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text" and b.get("text", "").strip():
            text = b["text"].strip()
            if kind == "user" and text.startswith("<") and not text.startswith("<pasted_content "):  # a slash command, its output, a reminder…
                command = re.search(r"<command-name>(.*?)</command-name>", text)
                if command:
                    out.append({"role": "command", "text": command[1].strip()})
                continue
            # a prompt without the tags of what was pasted; a worker's report or a scheduled request sent together with
            # words of the user's is a message of its own
            out += [{"role": kind, "text": p["text"]} for p in pasted.split(text)] if kind == "user" else [
                {"role": kind, "text": text}]
        elif b.get("type") == "tool_use":
            out.append({"role": "tool", "text": tool_label(b)})
            if b.get("name") in OUTPUT_TOOLS:
                command = (b.get("input") or {}).get("command") or ""
                out[-1].update(id=b.get("id"), command=_clip_block(command, OUTPUT_MAX), output=None, error=False)
                if calls is not None and b.get("id"):
                    calls[b["id"]] = out[-1]
        elif b.get("type") == "tool_result" and calls is not None and b.get("tool_use_id") in calls:
            call = calls.pop(b["tool_use_id"])
            call["output"] = _clip_block(_result_text(b.get("content")), OUTPUT_MAX)
            call["error"] = bool(b.get("is_error"))
    for m in out:
        m["time"] = entry.get("timestamp")
    return out


INTERRUPTED = "[Request interrupted"  # what Claude Code writes as a user line when the user stops a turn


def queued(entry):
    """A prompt Claude Code got while it was busy, written as an attachment (queued_command) rather than a user line,
    as the user line it stands for; None for any other line. Claude takes it up within the turn under way, so without
    this the reply to a prompt said while it answered a task notification would be left out with that notice's."""
    a = entry.get("attachment") if entry.get("type") == "attachment" else None
    if not isinstance(a, dict) or a.get("type") != "queued_command" or not isinstance(a.get("prompt"), str):
        return None
    return {"type": "user", "message": {"role": "user", "content": a["prompt"]},
            "timestamp": a.get("timestamp") or entry.get("timestamp")}


def turn_end(entry):
    """True for the line that ends Claude's turn: its last reply (a stop reason other than tool_use) or the user
    stopping it."""
    msg = entry.get("message") or {}
    if entry.get("isSidechain"):
        return False
    if entry.get("type") == "assistant":
        return msg.get("stop_reason") not in (None, "tool_use")
    content = msg.get("content")
    text = content if isinstance(content, str) else next(
        (b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"), "")
    return entry.get("type") == "user" and text.lstrip().startswith(INTERRUPTED)


# a skill or custom command the user ran ("/greet Bob"): its name first in <command-message>. (Claude Code's own, such as
# /compact, start with <command-name>: they are no prompts.)
SKILL = re.compile(r"\s*<command-message>.*?</command-message>\s*<command-name>(/[^<]+)</command-name>"
                   r"(?:\s*<command-args>(.*)</command-args>)?", re.S)


def skill_text(content):
    """The skill or custom command that a user line's content is, as it was typed; None for any other."""
    m = SKILL.match(content) if isinstance(content, str) else None
    return f"{m[1].strip()} {(m[2] or '').strip()}".strip() if m else None


MODEL_SET = re.compile(r"\s*<local-command-stdout>\s*(?:Set model to|Kept model as) (opus|sonnet|haiku|fable) (\d+(?:\.\d+)?)\b", re.I)


def context_used(entry, was):
    """How much of a session's context is used, after this line of its transcript (was: before it): {"tokens", "model"}.
    tokens is what the last reply was made from, as Claude Code's /context counts it: its input, cached or not. None
    right after /compact, until the next reply says; the whole is None before the first reply."""
    if entry.get("isSidechain"):
        return was
    if entry.get("type") == "system" and entry.get("subtype") == "compact_boundary":
        return {**was, "tokens": None} if was else None
    msg = entry.get("message") or {}
    if entry.get("type") == "user" and was and isinstance(msg.get("content"), str):
        m = MODEL_SET.match(re.sub(r"\033\[[\d;]*m", "", msg["content"][:300]))
        return {**was, "model": f"claude-{m[1].lower()}-{m[2].replace('.', '-')}"} if m else was
    usage, model = msg.get("usage"), msg.get("model")
    if entry.get("type") != "assistant" or not isinstance(usage, dict) or not model or model == "<synthetic>":
        return was
    parts = [p for p in usage.get("iterations") or [] if isinstance(p, dict) and "input_tokens" in p]
    usage = parts[-1] if parts else usage  # a reply made in more than one go: the last has it all
    tokens = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    return {"tokens": tokens, "model": model} if tokens else was


class ContextUse:
    """Follows a session's transcript for context_used, reading only what was added."""
    SAYS = (b'"usage"', b"compact_boundary", b"Set model to", b"Kept model as")  # in the lines that change it

    def __init__(self):
        self.tail, self.now = [0, b""], None

    def poll(self, file):
        for line in _added_lines(file, self.tail):
            if any(s in line for s in self.SAYS):
                self.now = context_used(_json(line) or {}, self.now)
        return self.now


# Slash commands Claude Code runs itself (session_commands.py types them): their lines, and their output's, start no turn
LOCAL_COMMAND = re.compile(r"\s*<(?:local-command-\w+|command-name>/(?:clear|compact|model|effort|status)<)")


def turn_start(entry):
    """A transcript line that starts a turn -> "notice" (a background task finished, e.g. Claude's own `say`)
    or "prompt"; None for any other line."""
    content = (entry.get("message") or {}).get("content")
    if (entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain") or entry.get("isCompactSummary")
            or isinstance(content, str) and LOCAL_COMMAND.match(content)):
        return None
    texts = [content] if isinstance(content, str) else [
        b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]
    if not texts or texts[0].lstrip().startswith(INTERRUPTED):
        return None  # a tool result, or the turn being stopped
    return "notice" if texts[0].lstrip().startswith("<task-notification>") else "prompt"


class Transcript:
    """Follows the last active transcript of a directory's sessions (latest_transcript), reading only what was added since; or, given session,
    that one session's (a dispatch work worker's)."""

    def __init__(self, path, projects=PROJECTS, session=None):
        self.path, self.projects, self.pinned = path, projects, session
        self.file, self.offset, self.rest = False, 0, b""  # False: not looked yet (None: no transcript)
        self.notice = False  # in a turn a task notification started: Claude's reply to it is left out
        self.busy = False  # Claude is in a turn (a prompt or a notice started one, and it hasn't ended)
        self.calls = {}  # tool_use id -> the Bash call's message, until its result gives it its output
        self.filled = []  # the Bash calls of earlier polls whose output the last poll read (the app updates them)

    @property
    def session(self):
        return os.path.basename(self.file)[:-len(".jsonl")] if self.file else None

    def poll(self):
        """-> (reset, new messages), or None if nothing changed (busy included). reset: a different session (or the
        first look), whose messages these are from the start (the last MAX_MESSAGES)."""
        latest = (session_transcript(self.path, self.pinned, self.projects) if self.pinned
                  else latest_transcript(self.path, self.projects))
        reset = latest != self.file
        was_busy = self.busy
        if reset:
            self.file, self.offset, self.rest, self.notice, self.busy = latest, 0, b"", False, False
            self.calls = {}
        waiting, self.filled = dict(self.calls), []
        if not self.file:
            return (True, []) if reset else None
        try:
            with open(self.file, "rb") as f:
                f.seek(self.offset)
                data = f.read()
        except OSError:
            return (True, []) if reset else None
        self.offset += len(data)
        *lines, self.rest = (self.rest + data).split(b"\n")
        new = []
        for line in lines:
            try:
                entry = json.loads(line)
                entry = queued(entry) or entry
                turn, ended = turn_start(entry), turn_end(entry)
                if turn == "notice" and self.busy:
                    pass  # a notice that arrives during a turn is taken up in it: the reply to the prompt is shown
                elif turn:
                    self.notice, self.busy = turn == "notice", True
                elif ended:
                    self.busy = False
                if not (self.notice and entry.get("type") == "assistant"):
                    new += messages(entry, self.calls)
                if ended:
                    self.calls = {}  # the turn is over: an interrupted call's result never comes
            except (ValueError, AttributeError):
                continue
        self.filled = [] if reset else [m for m in waiting.values() if m["output"] is not None]
        if not reset and not new and not self.filled and self.busy == was_busy:
            return None
        return reset, new[-MAX_MESSAGES:]


SUBAGENT_TOOLS = ("Agent", "Task")  # the tool that runs a sub-agent (Task in older Claude Code)
SUBAGENT_KEEP = 8  # finished sub-agents kept for the panel
REPORT_MAX = 8000  # characters of a finished sub-agent's report that the pages get
ASYNC_LAUNCHED = "Async agent launched"  # a background run's result: it hasn't finished yet
RESUME_TOOL = "SendMessage"  # a message to a finished sub-agent resumes it, under its first run's tool_use id
RESUMED = re.compile(r'"resumedAgentId"\s*:\s*"([0-9a-f]+)"')  # in that call's result, when it did resume one


def _json(line):
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    return entry if isinstance(entry, dict) else None


def _added_lines(path, tail):
    """The whole lines a file gained since tail ([offset, partial line]) was last read; none if it isn't there yet."""
    try:
        with open(path, "rb") as f:
            f.seek(tail[0])
            data = f.read()
    except OSError:
        return []
    tail[0] += len(data)
    *lines, tail[1] = (tail[1] + data).split(b"\n")
    return lines


def _result_text(content):
    """A tool_result's content (a string, or text blocks) as one string."""
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict))


def _tag(body, name):
    m = re.search(rf"<{name}>(.*?)</{name}>", body, re.S)
    return m[1].strip() if m else ""


def _activity(run, entry):
    """A line of a sub-agent's own transcript: counts its tool calls and keeps what it's doing now."""
    content = (entry.get("message") or {}).get("content")
    if entry.get("type") != "assistant" or not isinstance(content, list):
        return
    for b in content:
        if isinstance(b, dict) and b.get("type") == "tool_use":
            run["doing"], run["calls"] = tool_label(b), run["calls"] + 1
        elif isinstance(b, dict) and b.get("type") == "text" and b.get("text", "").strip():
            run["doing"] = _clip(b["text"])
            run["report"] = b["text"].strip()  # the last text is the report, once the run has finished


class Subagents:
    """The sub-agents (the Agent tool's runs) of one Claude Code session: what each is for, whether it's running,
    completed or failed, when it started and ended, and what it's doing now: its latest tool call or text, from its
    own transcript in the session's subagents/ folder. Follows the session's transcript, reading only what was added."""

    def __init__(self):
        self.file = None  # the session's transcript, being followed
        self.tail = [0, b""]  # how far that has been read
        self.runs = {}  # tool_use id -> a run (see _parent); "agent" is its agentId, once it's known
        self.tails = {}  # tool_use id -> how far the run's own transcript has been read
        self.settled = set()  # finished runs whose own transcript has been read to the end
        self.messages = {}  # SendMessage tool_use id -> its summary, until its result says whether it resumed a run

    def poll(self, file):
        """The sub-agents of the session whose transcript is file, for the panel: the running ones, then the last
        SUBAGENT_KEEP finished, newest first. A different session (file) starts from nothing."""
        if file != self.file:
            self.__init__()
            self.file = file
        if not file:
            return []
        for line in _added_lines(file, self.tail):
            entry = _json(line)
            if entry:
                self._parent(entry)
        self._prune()
        folder = file[:-len(".jsonl")]
        for rid, run in self.runs.items():
            if not run["agent"] or rid in self.settled:
                continue
            path = os.path.join(folder, "subagents", f"agent-{run['agent']}.jsonl")
            for line in _added_lines(path, self.tails.setdefault(rid, [0, b""])):
                entry = _json(line)
                if entry:
                    _activity(run, entry)
            if run["status"] != "running":
                self.settled.add(rid)
        return [self._view(run) for run in self._ordered()]

    @staticmethod
    def _view(run):
        """A run as the pages get it: no agent ID, and the report (clipped) only once it has finished."""
        out = {k: v for k, v in run.items() if k not in ("agent", "report")}
        done = run["status"] != "running" and run.get("report")
        out["report"] = run["report"][:REPORT_MAX] if done else None
        return out

    def _parent(self, entry):
        """A line of the session's transcript: a sub-agent started, a run's result, or a task notification."""
        ts, kind = entry.get("timestamp"), entry.get("type")
        content = (entry.get("message") or {}).get("content")
        if kind == "assistant" and isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in SUBAGENT_TOOLS:
                    args = b.get("input") or {}
                    self.runs[b.get("id")] = {
                        "id": b.get("id"), "description": _clip(args.get("description") or args.get("prompt") or "", 200),
                        "type": args.get("subagent_type") or "general-purpose",
                        "background": args.get("run_in_background") in (True, "true"),
                        "status": "running", "started": ts, "ended": None, "doing": "", "calls": 0, "agent": None,
                        "report": None}
                elif isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == RESUME_TOOL:
                    args = b.get("input") or {}
                    self.messages[b.get("id")] = args.get("summary") or args.get("message") or ""
        elif kind == "user" and isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in self.messages:
                    self._resume(self.messages.pop(b["tool_use_id"]), _result_text(b.get("content")), ts)
                    continue
                run = self.runs.get(b.get("tool_use_id")) if isinstance(b, dict) and b.get("type") == "tool_result" else None
                if run:
                    text = _result_text(b.get("content"))
                    found = re.search(r"agentId: ([0-9a-f]+)", text)
                    run["agent"] = found[1] if found else run["agent"]
                    if ASYNC_LAUNCHED not in text:  # a run in the foreground: its result is its report
                        run["report"] = text.strip() or run["report"]
                        self._finish(run, "failed" if b.get("is_error") else "completed", ts)
        text = entry.get("content") if kind == "queue-operation" else content
        if isinstance(text, str) and "<task-notification>" in text:
            for body in re.findall(r"<task-notification>(.*?)</task-notification>", text, re.S):
                run = self.runs.get(_tag(body, "tool-use-id"))
                if run:
                    run["agent"] = run["agent"] or _tag(body, "task-id")
                    self._finish(run, "completed" if _tag(body, "status") == "completed" else "failed", ts)

    def _resume(self, summary, text, ts):
        """A SendMessage's result: if it resumed a finished sub-agent, that run is running again, from ts, on summary.
        Its own transcript carries on in the same file, and its next task notification finishes it as before."""
        found = RESUMED.search(text)
        run = next((r for r in self.runs.values() if found and r["agent"] == found[1]), None)
        if run:
            run.update(status="running", started=ts, ended=None, report=None, description=_clip(summary, 200) or run["description"])
            self.settled.discard(run["id"])

    @staticmethod
    def _finish(run, status, ts):
        run["status"], run["ended"] = status, ts

    def _prune(self):
        """Drops the finished runs beyond the last SUBAGENT_KEEP (the running ones are always kept)."""
        finished = sorted((r for r in self.runs.values() if r["status"] != "running"),
                          key=lambda r: r["ended"] or "", reverse=True)
        for run in finished[SUBAGENT_KEEP:]:
            del self.runs[run["id"]]
            self.tails.pop(run["id"], None)
            self.settled.discard(run["id"])

    def _ordered(self):
        runs = list(self.runs.values())
        running = sorted((r for r in runs if r["status"] == "running"), key=lambda r: r["started"] or "", reverse=True)
        finished = sorted((r for r in runs if r["status"] != "running"), key=lambda r: r["ended"] or "", reverse=True)
        return running + finished
