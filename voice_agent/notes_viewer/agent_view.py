"""Claude Code session transcripts for the notes folder, reduced to the conversation: prompts and assistant text.

Transcripts are JSONL files in ~/.claude/projects/<mangled cwd>/<session id>.jsonl. Tool calls and results are
counted, not shown. Parsed sessions are cached by (mtime, size), so polling is cheap. A session also lists its sub-agents
(the Agent tool's runs), read with the voice agent's parser (voice/agent.py) and cached by the same ETag.
"""
import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from .. import house  # where the house agent runs, and so where its transcripts are (stdlib only)
from ..voice import agent as voice_runs  # the sub-agent reader (stdlib only)

PROJECTS_DIR = Path(os.environ.get(
    "NOTES_VIEWER_PROJECTS", os.path.expanduser("~/.claude/projects/-Users-ian-notes")))
# the house agent's sessions (the "House" switch in the Agent tab): read-only, like the notes' sessions
HOUSE_PROJECTS_DIR = Path(os.environ.get("NOTES_VIEWER_HOUSE_PROJECTS") or house.projects_dir())
SESSION_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
CURRENT_WINDOW = 60 * 60  # a session touched in the last hour counts as "current"

_cache = {}
_lock = threading.Lock()

# user messages that are plumbing rather than something the user typed
_SKIP_PREFIXES = ("<system-reminder>", "Base directory for this skill", "<command-", "<task-notification>")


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


def _parse(path):
    turns, title, count = [], None, 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            kind = d.get("type")
            if kind == "ai-title" and d.get("aiTitle"):
                title = d["aiTitle"]
                continue
            if kind not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta"):
                continue
            msg = d.get("message") or {}
            content = msg.get("content")
            when = _iso_to_epoch(d.get("timestamp"))
            if kind == "user":
                text = _human_text(content)
                if text:
                    turns.append({"role": "user", "text": text, "time": when, "tools": 0})
                    count += 1
            else:
                if not isinstance(content, list):
                    continue
                if not turns or turns[-1]["role"] != "assistant":
                    turns.append({"role": "assistant", "texts": [], "time": when, "tools": 0})
                turn = turns[-1]
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text" and block.get("text", "").strip():
                        turn["texts"].append(block["text"].strip())
                    elif block.get("type") == "tool_use":
                        turn["tools"] += 1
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
    return {"title": title, "turns": out}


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


def projects(source="notes"):
    """The folder of transcripts for the notes folder ("notes", the default) or the house agent ("house")."""
    return HOUSE_PROJECTS_DIR if source == "house" else PROJECTS_DIR


def list_sessions(now=None, source="notes"):
    now = now or datetime.now(timezone.utc).timestamp()
    items = []
    folder = projects(source)
    if not folder.is_dir():
        return {"sessions": []}
    for path in folder.glob("*.jsonl"):
        sid = path.stem
        if not SESSION_ID.match(sid):
            continue
        try:
            st = path.stat()
            data = _load(path)
        except OSError:
            continue
        items.append({
            "id": sid,
            "title": data["title"],
            "updated": _iso(st.st_mtime),
            "turns": len(data["turns"]),
            "current": now - st.st_mtime < CURRENT_WINDOW,
            "_mtime": st.st_mtime,
        })
    items.sort(key=lambda s: s["_mtime"], reverse=True)
    for s in items:
        del s["_mtime"]
    return {"sessions": items}


def session_path(sid, source="notes"):
    """Path of a session's transcript, or None. The id must look like a UUID, so nothing else can be reached."""
    if not SESSION_ID.match(sid or ""):
        return None
    path = projects(source) / f"{sid}.jsonl"
    return path if path.is_file() else None


def session(sid, source="notes"):
    """(etag, body) for one session, or None when it does not exist."""
    path = session_path(sid, source)
    if path is None:
        return None
    st = path.stat()
    etag = _etag(path)
    data = _load(path)
    turns = [
        {"role": t["role"], "text": t["text"], "tools": t["tools"], "time": _iso(t["time"])}
        for t in data["turns"]
    ]
    body = {"id": sid, "title": data["title"], "updated": _iso(st.st_mtime), "turns": turns,
            "subagents": _subagents(path, etag)}
    return etag, body


_subs = {}  # transcript path -> (etag, its sub-agents), so a poll that finds no change reads nothing


def _subagents(path, etag):
    """The session's sub-agents, newest first, as the voice agent's panel has them (with each one's report once done)."""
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


def etag_for(sid, source="notes"):
    path = session_path(sid, source)
    return None if path is None else _etag(path)
