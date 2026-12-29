"""The house agent: a home request (a home wake phrase) goes to a Claude Code session that can do nothing but control Home
Assistant. It runs `claude -p` in its own folder (~/.dispatch/house, so no notes CLAUDE.md applies), with the Home
Assistant MCP server from ~/.claude.json and Dispatch's schedule tools (schedule.py run as an MCP server, fixed to the
endpoint the request came from, so it can set timers, alarms and later home requests there), and no other tool. The
reply is returned to the caller, which speaks it.

Layers, each enough on its own to stop anything else:
  1. --tools "" and --disallowedTools: the built-in tools are off or refused by name.
  2. --strict-mcp-config with only those two servers, from a config this module writes (0600, in ~/.dispatch).
  3. --allowedTools for those two servers, with --permission-mode dontAsk: anything not allowed is refused, not asked.
  4. A PreToolUse hook (house_guard.py), passed in --settings, denies every tool that is not one of theirs.
  5. --setting-sources "": no user or project settings, so nothing there can add hooks or allow rules.

The session is kept for SESSION_WINDOW_SEC after the last request (as an agent's is), so follow-up requests have context.
Its transcript is in ~/.claude/projects/<mangled folder>, which the companion site lists as the House sessions.
"""
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import time
import uuid

from . import house_guard, schedule
from .voice import agent
from .voice.targets import origin_tag

HOUSE_DIR = os.path.expanduser(os.environ.get("DISPATCH_HOUSE_DIR") or "~/.dispatch/house")
CLAUDE_JSON = os.path.expanduser("~/.claude.json")  # where Claude Code keeps its MCP servers (the home-assistant entry)
SERVER = "home-assistant"
HA_MCP = r"https?://[^/]+/(api/mcp|mcp_server/)"  # Home Assistant's own MCP server, by its path
SCHEDULE_SERVER = "dispatch-schedule"
ALLOWED = f"mcp__{SERVER}__*,mcp__{SCHEDULE_SERVER}__*"
TIMEOUT_SEC = 90  # a request that takes longer than this falls back to Assist
SESSION_WINDOW_SEC = 30 * 60
BUILTIN_DISALLOWED = ",".join([
    "Bash", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "NotebookRead", "Glob", "Grep", "LS",
    "WebFetch", "WebSearch", "Agent", "Task", "Skill", "TodoWrite", "ExitPlanMode", "KillShell", "BashOutput",
])
SYSTEM_PROMPT = (
    "You are the house controller for Dispatch, the voice assistant in Ian's home. You control the house only through "
    "the Home Assistant tools you have, and you have no other abilities: you cannot run commands, read or write files, "
    "browse the web, or run speak. Do what the request asks and nothing else. Your reply is spoken aloud on a speaker, so "
    "answer in one or two plain sentences: no code, no lists, no markdown, no entity IDs. If you can't do what is asked, "
    "say so in one sentence. For timers, alarms, reminders and anything to do later or on a schedule (\"at 7 turn on "
    "the porch light\", \"every weekday at 6:30\"), use the schedule tools: they act in the room the request came "
    "from. Give them explicit times (HH:MM in local time, tomorrow HH:MM, a weekday and HH:MM, or a duration like 10m)."
)

class HouseError(Exception):
    """The house agent can't answer: no claude, no Home Assistant server configured, a failed or timed-out run."""


def project_dir_name(path):
    """The folder Claude Code keeps a directory's transcripts in: every character that isn't a letter or digit is -."""
    return re.sub(r"[^A-Za-z0-9]", "-", os.path.abspath(path))


def projects_dir():
    return os.path.join(os.path.expanduser("~/.claude/projects"), project_dir_name(HOUSE_DIR))


def _python():
    """The system Python, for the stdlib-only scripts claude runs: in the app bundle sys.executable is the app's C host,
    which can't run a script."""
    return "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable


def mcp_config(endpoint=None, url=""):
    """The MCP config for the house agent, written at each request: the home-assistant entry as Claude Code has it, and
    the schedule tools fixed to endpoint (the id of the one the request came from). It holds the Home Assistant token,
    so the file is private (0600) and lives in ~/.dispatch, never in the repository. url: Home Assistant's address if the
    user has set one ("home" in the settings). It takes the place of the entry's, when that is Home Assistant's own MCP
    server and not some other one in between."""
    try:
        with open(CLAUDE_JSON) as f:
            entry = json.load(f)["mcpServers"][SERVER]
    except (OSError, ValueError, KeyError, TypeError):
        raise HouseError(f"no {SERVER} MCP server in ~/.claude.json")
    if url and re.match(HA_MCP, str(entry.get("url") or "")):
        entry = {**entry, "url": re.sub(r"^https?://[^/]+", url, entry["url"])}
    sched = {"type": "stdio", "command": _python(), "args": ["-I", os.path.abspath(schedule.__file__), "mcp"],
             "env": {"DISPATCH_ENDPOINT": endpoint or "", "DISPATCH_PORT": os.environ.get("DISPATCH_PORT", "8881")}}
    os.makedirs(HOUSE_DIR, exist_ok=True)
    path = os.path.join(HOUSE_DIR, "mcp.json")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"mcpServers": {SERVER: entry, SCHEDULE_SERVER: sched}}, f)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


def settings():
    """--settings: the PreToolUse hook that denies everything but the house agent's own tools. The hook is stdlib only,
    so the system Python runs it (_python)."""
    guard = os.path.abspath(house_guard.__file__)
    command = f"{shlex.quote(_python())} -I {shlex.quote(guard)}"
    return {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": command}]}]}}


def command(claude, mcp_path, session, text):
    """The claude command for one request. session is (id, resume): a new session with that id, or the one to resume."""
    sid, resume = session
    session_args = ["--resume", sid] if resume else ["--session-id", sid]
    return [
        claude, "-p",
        "--output-format", "json",
        "--mcp-config", mcp_path, "--strict-mcp-config",
        "--tools", "",
        "--disallowedTools", BUILTIN_DISALLOWED,
        "--allowedTools", ALLOWED,
        "--permission-mode", "dontAsk",
        "--setting-sources", "",
        "--settings", json.dumps(settings()),
        "--system-prompt", SYSTEM_PROMPT,
        *session_args,
        "--", text,
    ]


def _session_state():
    try:
        with open(os.path.join(HOUSE_DIR, "session.json")) as f:
            state = json.load(f)
        if time.time() - float(state["used"]) < SESSION_WINDOW_SEC and state.get("id"):
            return state["id"], True
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return str(uuid.uuid4()), False


def _remember(sid):
    os.makedirs(HOUSE_DIR, exist_ok=True)
    with open(os.path.join(HOUSE_DIR, "session.json"), "w") as f:
        json.dump({"id": sid, "used": time.time()}, f)


def _forget():
    try:
        os.remove(os.path.join(HOUSE_DIR, "session.json"))
    except OSError:
        pass


LAST = {"at": None, "ok": None, "detail": ""}  # the last request: when, whether it was answered, and what went wrong (status)


def ask(text, run=subprocess.run, claude=None, origin=None, endpoint=None, url=""):
    """What the house agent says in reply to text (_ask), and the outcome kept in LAST for the Status tab. origin is the
    endpoint (room) the request was said on, which the agent is told; endpoint is its id, where its schedule tools act; url as for mcp_config."""
    try:
        reply = _ask(origin_tag(origin) + text, run=run, claude=claude, endpoint=endpoint, url=url)
    except HouseError as e:
        LAST.update(at=time.time(), ok=False, detail=str(e)[:200])
        raise
    LAST.update(at=time.time(), ok=True, detail="answered")
    return reply


def _ask(text, run=subprocess.run, claude=None, endpoint=None, url=""):
    """What the house agent says in reply to text, after it has acted on it. Raises HouseError when it can't answer; the
    caller then falls back to Home Assistant's Assist."""
    claude = claude or agent.find_claude()
    if not claude:
        raise HouseError("can't find the claude command")
    mcp_path = mcp_config(endpoint, url)
    sid, resume = _session_state()
    argv = command(claude, mcp_path, (sid, resume), text)
    env = {k: v for k, v in os.environ.items() if k not in agent.SESSION_ENV}  # a Claude Code session's variables
    try:
        res = run(argv, cwd=HOUSE_DIR, env=env, capture_output=True, text=True, timeout=TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        _forget()
        raise HouseError(f"no answer in {TIMEOUT_SEC} s")
    except OSError as e:
        raise HouseError(f"can't run claude: {e}")
    try:
        out = json.loads(res.stdout or "{}")
    except ValueError:
        out = {}
    if not isinstance(out, dict):
        out = {}
    reply = out.get("result")
    if res.returncode != 0 or out.get("is_error") or not isinstance(reply, str) or not reply.strip():
        _forget()  # the next request starts a fresh session rather than resuming a broken one
        raise HouseError(f"claude failed (exit {res.returncode}): {(res.stderr or reply or '').strip()[:200]}")
    _remember(sid)
    return reply.strip()
