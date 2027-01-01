"""Where dictation goes: the app in front (AppTarget), a new Claude Code window (launch), a Claude Code session kept
running in screen (AgentTarget, agent.py), Home Assistant (HomeTarget) or a quick question (QuickTarget, quick.py)."""
import itertools
import queue
import secrets
import threading
import time

from .. import claude_options


def origin_tag(name):
    """The words that open a prompt sent to Claude, naming the endpoint (room) it was said on; "" when unknown."""
    return f"[from {name}] " if name else ""


class AppTarget:
    """Types into one app with CGEvents: the one in front when dictation started, or a new Claude Code window.
    Nothing is typed while another app is in front. Needs Accessibility permission for the app that runs
    this (Dispatch, or your terminal)."""

    def __init__(self, emit, terminal=None):
        from . import keys
        from . import launch
        self.keys, self.launch, self.emit = keys, launch, emit
        self.terminal = terminal  # where claude: wake phrases open Claude Code; None: the system's default
        self.app = None  # bundle ID of the app we type into
        self.opening = None  # the osascript opening a Claude Code window, until the window is up
        self.blocked = None
        self.launched = False  # True while dictation goes to a window opened for Claude Code

    def aim(self, action):
        """Type into the app the action names from now on: TYPE (or None) is the app in front, "claude:<dir>"
        a new Claude Code window there. True if that's somewhere new, so what was dictated stays behind."""
        if self.launch.is_launch(action or ""):
            options = claude_options.given(claude_options.split(action)[1])
            self.app = self.terminal or self.launch.system_terminal()
            self.launched = True
            try:
                self.opening = self.launch.open_session(self.launch.directory(action), self.app, *([options] if options else []))
            except OSError as e:
                self.emit({"event": "error", "message": f"can't open a terminal: {e}"})
                self.app = None
            return True
        app, self.opening, self.launched = self.keys.frontmost_app(), None, False
        new, self.app = app != self.app, app
        return new

    def ready(self):
        if self.opening:
            code = self.opening.poll()
            if code is None:
                return False  # the window isn't up yet: what's said meanwhile is typed once it is
            if code:
                error = self.opening.stderr.read().strip() if self.opening.stderr else code
                self.emit({"event": "error", "message": f"can't open Claude Code: {error}"})
                self.app = None
            self.opening = None
        app = self.keys.frontmost_app()
        ok = self.app is not None and app == self.app
        if not ok and app != self.blocked:
            self.emit({"event": "blocked", "app": app, "name": self.keys.app_name(app) if app else None,
                       "want": self.app, "want_name": self.keys.app_name(self.app) if self.app else None})
        self.blocked = None if ok else app
        return ok

    def type_text(self, text):
        self.keys.type_text(text)

    def backspace(self, n):
        for _ in range(n):
            self.keys.press("backspace")

    def enter(self):
        self.keys.press("enter")


class AgentTarget:
    """Dictation for a Claude Code session in screen (agent.py): kept here as it's said (the app shows it), then
    pasted into the session on submit. Sending can take seconds (starting Claude Code), so a thread does it, and the
    session commands (session_commands.py) in turn with the prompts."""

    def __init__(self, agent, emit):
        self.agent, self.emit, self.text = agent, emit, ""
        self.held = False  # a prompt waits for a question of the session's to be answered (agent.Agent.send)
        self.jobs, self.lock = queue.Queue(), threading.Lock()
        threading.Thread(target=self.work, daemon=True).start()

    def ready(self):
        return True

    def type_text(self, s):
        self.text += s

    def backspace(self, n):
        self.text = self.text[:len(self.text) - n]

    def enter(self):
        self.prompt(self.text)
        self.text = ""

    def prompt(self, text):
        """Send what the user said or typed. If it only names a choice of the question the session has open, it is that
        question's answer (asks.named: never a permission's); if it can't be answered so after all, it is a prompt."""
        from .. import asks, prompt_meta
        words, meta = prompt_meta.split(text)
        try:
            found = None if (meta or {}).get("check") else asks.named(self.agent.name, words, self.agent.asks)
        except Exception:  # noqa: BLE001 -- then it's a prompt
            found = None
        if not found:
            return self.queue(text)

        def choose():
            try:
                asks.answer(*found, root=self.agent.asks)
            except (LookupError, ValueError, OSError):
                return self.queue(text)
            self.emit({"event": "agent", "did": "answer", "session": self.agent.name, "text": words})
        threading.Thread(target=choose, daemon=True).start()

    def queue(self, text):
        """Queue a prompt. It takes its place among all of the session's prompts now (asks.ticket), not when those before it have
        gone: so it is in the list of held ones, in its order, and is still there after Dispatch was restarted."""
        from .. import asks
        with self.lock:
            try:
                mine = asks.ticket(self.agent.name, text, self.agent.path, self.agent.asks)
            except OSError:  # then it takes it when it is its turn here
                mine = None
            self.jobs.put(("send", text, mine))

    def flush(self):
        """Send the prompts that a process which is gone left waiting (asks.py)."""
        self.jobs.put(("flush", None, None))

    def command(self, cmd, said="", emit=None, say=None):
        """Do a session command (session_commands.Command), said as `said`, after what's queued for the session (at once
        when it's one of session_commands.NOW). Each step is a "command" event on emit (state "running", "waiting" for
        Claude's turn to end, then "done" or "failed"), and the outcome is spoken with say: both the ones of the endpoint
        it came from."""
        from . import session_commands
        emit, say = emit or self.emit, say or (lambda text: None)
        cid, spec = secrets.token_hex(4), session_commands.BY_KIND[cmd.kind]
        steps = itertools.count()

        def report(state, title=None, spoken=None, detail="", session=None):
            emit({"event": "command", "id": cid, "step": next(steps), "command": cmd.kind, "state": state,
                  "title": title or spec.doing, "detail": detail, "spoken": spoken or "", "said": said,
                  "directory": self.agent.place, "session": session, "at": time.time()})
            if spoken:
                say(spoken)

        def session():
            try:
                return (self.agent.info() or {}).get("sessionId")
            except Exception:  # noqa: BLE001 -- only says which conversation it belongs to
                return None

        def do():
            try:
                done = session_commands.run(self.agent, cmd, report)
            except session_commands.Failed as e:
                return report("failed", spec.failed, f"{spec.failed}. {e}", str(e), session())
            except Exception as e:  # noqa: BLE001 -- shown and said; the thread goes on with the next prompt
                return report("failed", spec.failed, f"{spec.failed}.", f"{type(e).__name__}: {e}", session())
            report("done", done.title, done.spoken, done.detail, session())
            if cmd.kind in ("clear", "new"):
                emit({"event": "agent", "did": cmd.kind, "session": self.agent.name, "text": None})
        now = cmd.kind in session_commands.NOW
        if not now and (self.held or session_commands.asked(self.agent)):
            if cmd.kind != "new":  # (a new session ends the question)
                return report("failed", spec.failed, f"{spec.failed}. {session_commands.ASKED}", session_commands.ASKED, session()) or cid
            now = True
        report("running")
        if now:
            threading.Thread(target=do, daemon=True).start()
        else:
            self.jobs.put(("command", do, None))
        return cid

    def work(self):
        while True:
            kind, text, mine = self.jobs.get()
            if kind == "command":
                text()  # it reports its own outcome
                continue
            try:
                if kind == "flush":
                    self.agent.flush()
                    continue
                self.agent.send(text, on_held=self.on_held, mine=mine)
            except Exception as e:  # noqa: BLE001 -- report it and keep the thread for the next prompt
                self.emit({"event": "error", "message": f"Claude Code agent: {e}"})
                continue
            finally:
                self.held = False
            self.emit({"event": "agent", "did": kind, "session": self.agent.name, "text": text})

    def on_held(self):
        self.held = True
        self.emit({"event": "agent", "did": "hold", "session": self.agent.name, "text": None})


class AgentRegistry:
    """The agent sessions dictation can go to: one AgentTarget per directory (or place, claude_options.py), shared by every endpoint, since a
    session is one conversation however many endpoints talk to it. options: see agent.Agent."""

    def __init__(self, options=None):
        self.options = options
        self.targets = {}  # directory -> AgentTarget, kept so each keeps its thread
        self.lock = threading.Lock()

    def get(self, path, window, emit):
        from . import agent
        with self.lock:
            if path not in self.targets:
                self.targets[path] = AgentTarget(agent.Agent(path, window, options=self.options), emit)
            self.targets[path].agent.window = window  # the setting may have changed since the session's first prompt
            return self.targets[path]


class HomeTarget:
    """Dictation to Home Assistant (a home wake phrase): kept as it's said, sent on submit, and the reply is spoken on
    the endpoint's speaker (say). ask(text) -> the reply (home.ask), in a thread: it can take a few seconds."""

    def __init__(self, emit, say, ask):
        self.emit, self.say, self.ask = emit, say, ask
        self.text = ""
        self.jobs = queue.Queue()
        threading.Thread(target=self.work, daemon=True).start()

    def ready(self):
        return True

    def type_text(self, s):
        self.text += s

    def backspace(self, n):
        self.text = self.text[:len(self.text) - n]

    def enter(self):
        self.jobs.put(self.text)
        self.text = ""

    def work(self):
        while True:
            text = self.jobs.get()
            if not text.strip():
                continue
            try:
                reply = self.ask(text)
            except Exception as e:  # noqa: BLE001 -- report it and keep the thread for the next request
                self.emit({"event": "error", "message": f"Home Assistant: {e}"})
                reply = "I couldn't reach Home Assistant."
            self.emit({"event": "home", "text": text, "reply": reply})
            self.say(reply)


class QuickTarget:
    """A quick question (an ask wake phrase, quick.py): kept as it's said, sent on submit, and the answer is spoken on
    the endpoint's speaker (say), as HomeTarget's reply is. asker has prepare() (start answering ahead, at the wake
    phrase) and ask(text, on_search) -> {"kind", "text", "ms", "searches"}, in a thread. A question it hands back
    (kind "home" or "agent") goes to handoff(kind, text), which sends it on and returns what to say (None: nothing, the
    agent it went to answers)."""

    LOOKUP = "Let me look that up."
    FAILED = "Sorry, I couldn't answer that just now."

    def __init__(self, emit, say, asker, handoff=None):
        self.emit, self.say, self.asker = emit, say, asker
        self.handoff = handoff or (lambda kind, text: "That needs more than a quick answer.")
        self.text = ""
        self.jobs = queue.Queue()
        threading.Thread(target=self.work, daemon=True).start()

    def prepare(self):
        self.asker.prepare()

    def ready(self):
        return True

    def type_text(self, s):
        self.text += s

    def backspace(self, n):
        self.text = self.text[:len(self.text) - n]

    def enter(self):
        self.jobs.put(self.text)
        self.text = ""

    def work(self):
        while True:
            text = self.jobs.get()
            if text.strip():
                self.answer(text)

    def answer(self, text):
        try:
            got = self.asker.ask(text, on_search=lambda: self.say(self.LOOKUP))
        except Exception as e:  # noqa: BLE001 -- report it and keep the thread for the next question
            self.emit({"event": "error", "message": f"Quick question: {e}"})
            got = {"kind": "answer", "text": self.FAILED, "ms": None, "searches": 0}
        kind, reply = got["kind"], got["text"]
        if kind != "answer":
            try:
                reply = self.handoff(kind, text)
            except Exception as e:  # noqa: BLE001
                self.emit({"event": "error", "message": f"Quick question, handing on to {kind}: {e}"})
                reply = self.FAILED
        self.emit({"event": "ask", "text": text, "reply": reply or "", "handoff": None if kind == "answer" else kind,
                   "ms": got.get("ms"), "searches": got.get("searches", 0)})
        if reply:
            self.say(reply)


class Targets:
    """Where dictation goes, as the wake phrase's action says: an app (AppTarget), an agent session, Home Assistant, or
    a quick question."""

    def __init__(self, emit, terminal=None, agent_window=30 * 60, registry=None, home=None, origin=None, quick=None):
        from . import agent
        from ..home import ask
        self.agent, self.emit, self.window = agent, emit, agent_window
        self.app = AppTarget(emit, terminal)
        self.registry = registry or AgentRegistry()
        self.home = home or HomeTarget(emit, lambda text: None, ask)
        if quick is None:
            from ..quick import Asker
            quick = QuickTarget(emit, lambda text: None, Asker())
        self.quick = quick
        self.origin = origin or (lambda: None)  # the endpoint's name, for the tag on prompts to Claude
        self.current = self.app

    def aim(self, action):
        if self.agent.is_agent(action or ""):
            target = self.registry.get(self.agent.directory(action), self.window, self.emit)
            new, self.current = self.current is not target, target
            return new
        if (action or "").strip().lower() == "home":
            new, self.current = self.current is not self.home, self.home
            return new
        if (action or "").strip().lower() == "ask":
            new, self.current = self.current is not self.quick, self.quick
            self.quick.prepare()  # claude starts while the question is said
            return new
        new = self.current is not self.app
        self.current = self.app
        return self.app.aim(action) or new

    def prefix(self):
        """What opens the prompt in the dictation: the origin tag when it goes to a Claude Code session (an agent, or a
        window opened for Claude Code). Typed dictation, Home Assistant and quick questions get none."""
        to_claude = self.current not in (self.home, self.quick) and (self.current is not self.app or self.app.launched)
        return origin_tag(self.origin()) if to_claude else ""

    def asking(self):
        """True while dictation is a quick question: one sentence, sent as soon as it ends (the pipeline)."""
        return self.current is self.quick

    def agent_dir(self):
        """The directory (place) of the agent session dictation goes to, or None."""
        target = getattr(self.current, "agent", None)
        return target.place if target is not None else None

    def command(self, cmd, **how):
        """Do a session command on the agent dictation goes to (AgentTarget.command)."""
        return self.current.command(cmd, **how)

    def ready(self):
        return self.current.ready()

    def type_text(self, s):
        self.current.type_text(s)

    def backspace(self, n):
        self.current.backspace(n)

    def enter(self):
        self.current.enter()


