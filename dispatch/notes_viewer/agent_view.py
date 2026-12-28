"""An agent's current Claude Code session, reduced to the conversation: prompts and assistant text.

Only the session Dispatch's agent has now is read (the server asks Dispatch which one it is); there is no list of
sessions and no way to name another. That is the notes agent's, or, for a request from the Mac itself, the agent in a
directory Dispatch knows (server.py). Transcripts are JSONL files in ~/.claude/projects/<mangled cwd>/<session id>.jsonl.
An assistant turn has its tool calls as Dispatch's parser labels them (voice/agent.py messages), a Bash call with its
command and output. Parsed sessions are cached by (mtime, size), so polling is cheap. A session also lists its sub-agents
(the Agent tool's runs), read with Dispatch's parser (voice/agent.py) and cached by the same ETag.
"""
import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from .. import prompt_meta
from ..voice import agent as voice_runs  # the sub-agent reader (stdlib only)

PROJECTS_DIR = Path(os.environ.get(
    "NOTES_VIEWER_PROJECTS", os.path.expanduser("~/.claude/projects/-Users-ian-notes")))
PROJECTS_ROOT = Path(os.path.expanduser("~/.claude/projects"))
SESSION_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

_cache = {}
_lock = threading.Lock()

# user messages that are plumbing rather than something the user typed
_SKIP_PREFIXES = ("<system-reminder>", "Base directory for this skill", "<command-", "<local-command-",
                  "<task-notification>")


def _iso_to_epoch(ts):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _human_text(content):
    """The text of a user message if it was typed by the user, else None."""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        text = "\n\n".join(parts)
    else:
        return None
    text = text.strip()
    if not text or text.startswith(_SKIP_PREFIXES):
        return None
    return text


# a worker's report as the supervisor pastes it into the session (work.report_text):
# [from X] [worker <id> "<title>" done|failed[ (follow-up)]] <result> (Task: … Full result: dispatch work show <id>)
_REPORT = re.compile(r'^(?:\[from [^\]]*\]\s*)?\[worker ([\w-]+?)(?: "(.*)")? (done|failed)( \(follow-up\))?\]\s*(.*)$',
                     re.S)


def worker_report(text):
    """A user turn's text as a worker's report: {id, title, status ("done", "failed" or "follow-up"), result}; None for
    any other prompt. The card opens the worker's own view (/api/voice/workers/<id>), not its session."""
    m = _REPORT.match(text or "")
    if not m:
        return None
    wid, title, status, follow_up, rest = m.groups()
    tail = rest.rfind(" (Task: ")
    return {"id": wid, "title": title or "",
            "status": "failed" if status == "failed" else "follow-up" if follow_up else "done",
            "result": (rest[:tail] if tail >= 0 else rest).strip()}


def _parse(path):
    turns, title, count, active = [], None, 0, None
    calls = {}  # tool_use id -> its Bash call, until the result line gives it its output
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            # a prompt sent while Claude was busy (typed, or said, during a reply) is written as a queued command
            d = voice_runs.queued(d) or d
            # when the session was last active: its last timestamped line (the file's mtime also moves when a session
            # is only resumed or titled, and those lines have no timestamp)
            active = _iso_to_epoch(d.get("timestamp")) or active
            kind = d.get("type")
            ctx = voice_runs.hook_context(d)  # the endpoint Dispatch sent the prompt before it from (prompt_meta)
            if ctx and turns and turns[-1]["role"] == "user":
                turns[-1]["endpoint"] = prompt_meta.parse(ctx)["endpoint"]
                continue
            if kind == "ai-title" and d.get("aiTitle"):
                title = d["aiTitle"]
                continue
            if (kind not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta")
                    or d.get("isCompactSummary")):  # /compact's summary is Claude's own, not a prompt
                continue
            msg = d.get("message") or {}
            content = msg.get("content")
            when = _iso_to_epoch(d.get("timestamp"))
            if kind == "user":
                if isinstance(content, list):
                    voice_runs.messages(d, calls)  # a tool's result, paired with its call
                text = _human_text(content)
                if text:
                    _, meta = prompt_meta.split(text)  # an older prompt, with the tags typed in
                    turns.append({"role": "user", "text": text, "time": when, "tools": 0,
                                  **({"endpoint": meta["endpoint"]} if meta else {})})
                    count += 1
            else:
                if not isinstance(content, list):
                    continue
                if not turns or turns[-1]["role"] != "assistant":
                    turns.append({"role": "assistant", "texts": [], "time": when, "tools": 0, "calls": []})
                turn = turns[-1]
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text" and block.get("text", "").strip():
                        turn["texts"].append(block["text"].strip())
                    elif block.get("type") == "tool_use":
                        turn["tools"] += 1
                turn["calls"] += [m for m in voice_runs.messages(d, calls) if m["role"] == "tool"]  # filled in by results
                turn["time"] = when or turn["time"]
    out = []
    for t in turns:
        if t["role"] == "assistant":
            text = "\n\n".join(t.pop("texts"))
            if not text and not t["tools"]:
                continue
            t["text"] = text
        out.append(t)
    if not title:
        first = next((t["text"] for t in out if t["role"] == "user"), "Session")
        title = first.splitlines()[0][:80]
    return {"title": title, "turns": out, "active": active}


def _load(path):
    """Parsed session for a transcript file, re-read only when the file changed."""
    st = path.stat()
    key = str(path)
    with _lock:
        hit = _cache.get(key)
        if hit and hit["sig"] == (st.st_mtime_ns, st.st_size):
            return hit["data"]
    data = _parse(path)
    with _lock:
        _cache[key] = {"sig": (st.st_mtime_ns, st.st_size), "data": data}
    return data


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z") if epoch else None


def projects_dir(directory=None):
    """The folder Claude Code keeps the transcripts of an agent's directory in (every character that isn't a letter or
    digit is -); the notes agent's is PROJECTS_DIR."""
    if directory is None:
        return PROJECTS_DIR
    return PROJECTS_ROOT / re.sub(r"[^A-Za-z0-9]", "-", os.path.abspath(directory))


def current(sid, directory=None):
    """(etag, body) for the agent's current session sid (Dispatch names it), or None when it has no transcript here or
    is a worker's. The id must look like a UUID, so nothing else can be reached."""
    if not SESSION_ID.match(sid or "") or sid in voice_runs.worker_sessions():
        return None
    path = projects_dir(directory) / f"{sid}.jsonl"
    if not path.is_file():
        return None
    st = path.stat()
    etag = _etag(path)
    data = _load(path)
    turns = [
        {"role": t["role"], "text": t["text"], "tools": t["tools"], "time": _iso(t["time"]),
         **({"endpoint": t["endpoint"]} if t.get("endpoint") else {}),  # endpoint: where Dispatch sent it from
         # its tool calls: {text, time, and a Bash one's command, output and error}
         **({"calls": [{k: v for k, v in c.items() if k not in ("role", "id")} for c in t["calls"]]}
            if t.get("calls") else {})}
        for t in data["turns"]
    ]
    for t in turns:  # a worker's report: drawn as its collapsed card
        report = t["role"] == "user" and worker_report(t["text"])
        if report:
            t["report"] = report
    body = {"session": sid, "title": data["title"], "updated": _iso(st.st_mtime), "active": data["active"], "turns": turns,
            "subagents": _subagents(path, etag)}
    return etag, body


_subs = {}  # transcript path -> (etag, its sub-agents), so a poll that finds no change reads nothing


def _subagents(path, etag):
    """The session's sub-agents, newest first, as Dispatch's panel has them (with each one's report once done)."""
    key = str(path)
    with _lock:
        hit = _subs.get(key)
        if hit and hit[0] == etag:
            return hit[1]
    runs = voice_runs.Subagents().poll(key)  # a fresh reader: it reads the whole transcript once per change
    with _lock:
        _subs[key] = (etag, runs)
    return runs


def _etag(path):
    """The session's ETag: its transcript, and the sub-agents' transcripts (they change while a sub-agent runs)."""
    st = path.stat()
    parts = [st.st_mtime_ns, st.st_size]
    folder = path.with_suffix("") / "subagents"
    if folder.is_dir():
        for f in sorted(folder.glob("agent-*.jsonl")):
            try:
                s = f.stat()
            except OSError:
                continue
            parts += [s.st_mtime_ns, s.st_size]
    return '"' + hashlib.sha1(repr(parts).encode()).hexdigest()[:20] + '"'
