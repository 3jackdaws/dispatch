"""What Claude Code says about itself, asked without a prompt: the commands a user can run in a folder (its own, skills,
custom commands), the models it offers with their effort levels, and the size of a model's context window there.

All are control requests ("initialize", "get_context_usage") to a `claude -p` that is started in the folder for them and
gets no message, so no model runs, nothing is typed into any session, and no session is saved. Its API address is one where
nothing answers (NOWHERE), so it can't send anything either. Only the window of a model newer than this Claude Code knows is
asked for once more with the network (online), as it looks that up; it then also has the folder's prompt parts counted
(count_tokens requests: free, and no model runs). Written for Claude Code 2.1.352.

Stdlib plus agent.py: the service and the notes viewer both use it.
"""
import json
import os
import subprocess
import threading
import time

from . import agent as agents

NOWHERE = "http://127.0.0.1:9"  # the discard port: refused at once
ARGS = ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
        "--strict-mcp-config", "--settings"]
ANSWER_SEC = 10
COMMANDS_SEC = 60  # the commands are asked for again after this long (a skill may have been added)
MODELS_SEC = 10 * 60  # and the models after this long
RETRY_SEC = 5 * 60  # a window that couldn't be had is asked for again after this long
# How Claude Code knows a window's size: anything else ("unknown-model") is a guess, and isn't used
KNOWN_BY = ("settings", "auto", "model-default", "env")


def ask(directory, *requests, model=None, online=False, claude=None, timeout=ANSWER_SEC):
    """Claude Code's answers to these control requests, in directory. online: with the network. OSError when it doesn't
    answer."""
    claude = claude or agents.find_claude()
    if not claude:
        raise OSError("can't find the claude command")
    env = {k: v for k, v in os.environ.items() if k not in agents.SESSION_ENV}
    settings = {"disableAllHooks": True}
    if not online:
        env.update(ANTHROPIC_BASE_URL=NOWHERE, CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        settings["env"] = {"ANTHROPIC_BASE_URL": NOWHERE}  # over one in the user's settings
    # sh changes the folder, and close_fds=False: so subprocess uses posix_spawn, not a fork of the service (work.alive)
    p = subprocess.Popen(["/bin/sh", "-c", 'cd "$1" || exit 1; shift; exec "$@"', "sh", directory, claude, *ARGS, json.dumps(settings),
                          *(["--model", model] if model else [])],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, close_fds=False)
    late = threading.Timer(timeout, p.kill)
    late.start()
    try:
        out = []
        for n, subtype in enumerate(requests):
            line = {"type": "control_request", "request_id": str(n), "request": {"subtype": subtype}}
            p.stdin.write(json.dumps(line).encode() + b"\n")
            p.stdin.flush()
            out.append(_answer(p.stdout, str(n)))
        return out
    finally:
        late.cancel()
        p.kill()  # it has nothing to finish
        p.wait()
        p.stdout.close()
        try:
            p.stdin.close()
        except OSError:
            pass


def _answer(lines, rid):
    for line in lines:
        entry = agents._json(line) or {}
        r = entry.get("response")
        if entry.get("type") != "control_response" or not isinstance(r, dict) or r.get("request_id") != rid:
            continue
        if r.get("subtype") != "success" or not isinstance(r.get("response"), dict):
            raise OSError(f"Claude Code: {str(r.get('error') or 'no answer')[:200]}")
        return r["response"]
    raise OSError("Claude Code didn't answer")


class Commands:
    """The commands a user can run in a folder, as Claude Code lists them, kept for COMMANDS_SEC."""

    def __init__(self, ask=ask, clock=time.monotonic):
        self.ask, self.clock, self.kept, self.lock = ask, clock, {}, threading.Lock()

    def __call__(self, directory):
        """[{name, description, argumentHint, aliases?, builtin?, source?, menuDescription?, ...}]. The last list when
        it doesn't answer now, OSError when there never was one."""
        with self.lock:
            when, rows = self.kept.get(directory, (None, None))
            if when is not None and self.clock() - when < COMMANDS_SEC:
                return rows
            try:
                got = self.ask(directory, "initialize")[0].get("commands")
                if not isinstance(got, list):
                    raise OSError("Claude Code gave no list of commands")
                rows = [c for c in got if isinstance(c, dict) and isinstance(c.get("name"), str)]
            except OSError:
                if rows is None:
                    raise
            self.kept[directory] = (self.clock(), rows)
            return rows


class Models:
    """The models Claude Code offers this user, kept for MODELS_SEC: {"models": [{"value" (what --model takes), "name", "about",
    "efforts": the levels it has}], "default": the same of the one it uses by itself}."""

    def __init__(self, ask=ask, clock=time.monotonic):
        self.ask, self.clock, self.kept, self.lock = ask, clock, (None, None), threading.Lock()

    def known(self):
        """The last answer, without asking; None when there is none."""
        return self.kept[1]

    def __call__(self):
        """The answer; the last one when it doesn't answer now, OSError when there never was one."""
        from .session_commands import default_model
        with self.lock:
            when, found = self.kept
            if when is not None and self.clock() - when < MODELS_SEC:
                return found
            try:
                got = self.ask(os.path.expanduser("~"), "initialize")[0].get("models")
                rows = {m["value"]: {
                    "value": m["value"], "name": str(m.get("displayName") or m["value"]), "about": str(m.get("description") or ""),
                    "efforts": [e for e in m.get("supportedEffortLevels") or [] if isinstance(e, str)] if m.get("supportsEffort") else []}
                    for m in (got if isinstance(got, list) else []) if isinstance(m, dict) and isinstance(m.get("value"), str)}
                if "default" not in rows:
                    raise OSError("Claude Code gave no list of models")
                usual = rows.pop("default")
                usual["name"] = usual["about"].split(" · ")[0] or usual["name"]  # "Opus 5.5", not "Default (recommended)"
                found = {"models": list(rows.values()), "default": rows.get(default_model()) or usual}  # (the user's settings.json may name one)
            except OSError:
                if found is None:
                    raise
            self.kept = (self.clock(), found)
            return found


class Windows:
    """The size of a model's context window in a folder, as Claude Code has it there (its own figure for the model, or the
    user's setting). Asking takes 2 to 3 s, so it is done once per model, in a thread; again when a settings file or
    Claude Code itself changed."""

    def __init__(self, ask=ask, clock=time.monotonic, claude=agents.find_claude):
        self.ask, self.clock, self.claude = ask, clock, claude
        self.kept, self.asking, self.lock = {}, set(), threading.Lock()

    def signature(self, directory):
        def stamp(path):
            try:
                return os.stat(path).st_mtime_ns
            except (OSError, TypeError):
                return None
        claude = self.claude()
        return (claude and os.path.realpath(claude), *(stamp(p) for p in (
            os.path.expanduser("~/.claude/settings.json"), os.path.join(directory, ".claude", "settings.json"),
            os.path.join(directory, ".claude", "settings.local.json"))))

    def get(self, directory, model):
        """{"window": tokens, "compact_at": tokens or None}, or None: not known (yet)."""
        if not model:
            return None
        key, sig = (directory, model), self.signature(directory)
        with self.lock:
            was, when, found = self.kept.get(key, (None, None, None))
            if was == sig and (found or self.clock() - when < RETRY_SEC):
                return found
            if key not in self.asking:
                self.asking.add(key)
                threading.Thread(target=self._find, args=(key, sig), name="context-window", daemon=True).start()
        return None

    def _find(self, key, sig):
        found = None
        try:
            got = {}
            for online in (False, True):
                if got.get("autocompactSource") not in KNOWN_BY:
                    got = self.ask(key[0], "initialize", "get_context_usage", model=key[1], online=online)[1]
            size, compact = got.get("rawMaxTokens"), got.get("autoCompactThreshold")
            if isinstance(size, int) and size > 0 and got.get("autocompactSource") in KNOWN_BY and got.get("model") == key[1]:
                found = {"window": size, "compact_at": compact if got.get("isAutoCompactEnabled") and isinstance(compact, int) else None}
        except OSError:
            pass  # the page shows tokens
        finally:
            with self.lock:
                self.kept[key] = (sig, self.clock(), found)
                self.asking.discard(key)


commands = Commands()
models = Models()
windows = Windows()
