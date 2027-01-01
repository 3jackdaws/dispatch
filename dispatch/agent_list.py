"""The agents: Claude Code sessions that prompts go to, each with a name, a folder, a model, a reasoning effort and a prompt cache
lifetime (claude_options.py). They are defined in Settings, Agents and home:

  "agents": {"list": [{"id": "sonnet", "name": "Sonnet", "folder": "~/notes", "model": "sonnet", "effort": "high", "cache": "1h",
                       "main": false}], "default": "agent:@sonnet"}

An action names one: "agent:@sonnet" sends to its session, "claude:@sonnet" opens a new window like it; "agent:@" and "claude:@" are the
default agent. "agent:<folder>" and "claude:<folder>" work as they always did. settle() turns any of them into what is done.

A folder has one session of its own, which agent:<folder>, the companion site and workers' reports go to. The agent with "main" has it. The
other agents in that folder have a session each (the places of claude_options.py).

A folder that an agent:<folder> action names, with no "main" agent in it, is listed too, as an agent nobody defined ("found"): named after
the folder, with Claude Code's own settings. It is written to the settings only when it is edited.

An endpoint can pick an agent ("agent" on it, an action): the wake phrases it shares with the others go to that one there, if they go to
an agent at all. A phrase with a target of its own on the endpoint keeps it, and so do new windows (claude:).

Stdlib only but for add_routes: work.py imports it.
"""
import hashlib
import json
import os

from . import claude_options, config, endpoints
from .log import get

log = get("agents")
NAME_MAX = 40
FIELDS = {"name", "folder", *claude_options.KEYS, "default"}


# -- actions

def parse(action):
    """An action -> (kind, what it names): ("agent", "@sonnet"), ("claude", "~/code"), ("type", "")."""
    kind, _, what = str(action or "").strip().partition(":")
    kind = kind.lower()
    return (kind, what.strip()) if kind in ("agent", "claude") else (kind, "")


def _dir(text):
    from .voice.launch import in_home
    return claude_options.real(in_home(text))


def _group(cfg):
    group = cfg.get("agents")
    return group if isinstance(group, dict) else {}


def refs(cfg):
    """Everything in the settings that names an agent or a folder: [(where, in words, the action)]."""
    out = [(f"“{w['phrase']}”", w["action"]) for w in cfg["voice"]["wake_phrases"]]
    for ep in cfg["endpoints"]:
        out += [(f"“{w['phrase']}” on {ep['name']}", w["action"]) for w in map(endpoints.wake_entry, ep.get("wake_phrases") or []) if w["action"]]
        out += [(where, action) for where, action in (
            (ep["name"], ep.get("agent")), (f"the talk button of {ep['name']}", ep.get("talk_action")),
            (f"hold to talk on {ep['name']}", (ep.get("hold_key") or {}).get("action"))) if action]
    return out


# -- the list

def stored(cfg):
    """The defined agents, whatever a file edited by hand has."""
    out = []
    for a in _group(cfg).get("list") or []:
        if isinstance(a, dict) and all(isinstance(a.get(k), str) and a[k].strip() for k in ("id", "name", "folder")):
            out.append({"id": a["id"].strip(), "name": a["name"].strip(), "folder": a["folder"].strip(), "model": "", "effort": "", "cache": "",
                        **claude_options.given(a), "main": a.get("main") is True, "found": False})
    return out


def rows(cfg):
    """All agents: the ones found in the wake phrases, then the defined ones."""
    defined, found = stored(cfg), []
    taken, names = {_dir(a["folder"]) for a in defined if a["main"]}, {a["name"].lower() for a in defined}
    for _, action in refs(cfg):
        kind, what = parse(action)
        if kind != "agent" or what.startswith("@") or claude_options.split(what)[1]:
            continue
        what = what or "~"
        path = _dir(what)
        if path in taken:
            continue
        taken.add(path)
        name = os.path.basename(path) or path
        if name.lower() in names:
            name = what
        names.add(name.lower())
        found.append({"id": f"folder-{hashlib.sha1(path.encode()).hexdigest()[:8]}", "name": name, "folder": what, "model": "", "effort": "",
                      "cache": "", "main": True, "found": True})
    return found + defined


def target(row):
    """The action that sends to an agent."""
    return f"agent:{row['folder']}" if row["found"] else f"agent:@{row['id']}"


def _named(what, all_rows):
    if what.startswith("@"):
        return next((r for r in all_rows if r["id"] == what[1:] and not r["found"]), None)
    path = _dir(what)
    return next((r for r in all_rows if r["main"] and _dir(r["folder"]) == path), None)


def default(cfg, all_rows=None):
    """The default agent: the one marked, else the first; None when there are none."""
    all_rows = rows(cfg) if all_rows is None else all_rows
    kind, what = parse(_group(cfg).get("default"))
    return (_named(what, all_rows) if kind == "agent" and what not in ("", "@") else None) or next(iter(all_rows), None)


def find(cfg, action, all_rows=None):
    """The agent an action names, or None: a folder's new window (claude:<folder>) is no agent's, and other actions name none."""
    kind, what = parse(action)
    if kind not in ("agent", "claude") or kind == "claude" and not what.startswith("@"):
        return None
    all_rows = rows(cfg) if all_rows is None else all_rows
    return default(cfg, all_rows) if what == "@" else _named(what, all_rows)


# -- what is done

def settle(cfg, action):
    """An action as it is done: "agent:<place>" for one that names an agent, "claude:<folder> [its options]" for a new window like it. Any
    other, and a name nobody has any more, as it is."""
    kind, what = parse(action)
    if not what.startswith("@"):
        return action
    row = find(cfg, action)
    if row is None:
        return action
    if kind == "claude":
        return claude_options.join(f"claude:{row['folder']}", claude_options.given(row))
    return claude_options.join(f"agent:{row['folder']}", {} if row["main"] else {"agent": row["id"]})


def written(action):
    """A settled agent: action as it is kept in the settings and the schedule."""
    own = claude_options.split(action)[1]
    return f"agent:@{own['agent']}" if own.get("agent") else action


def phrases_for(cfg, ep):
    """The wake phrases an endpoint responds to, each with its action as it is done there."""
    own = {w["phrase"].lower() for w in map(endpoints.wake_entry, ep.get("wake_phrases") or []) if w["action"]}
    return [{**w, "action": settle(cfg, w["action"] if w["phrase"].lower() in own else _picked(cfg, ep, w["action"]))}
            for w in endpoints.wake_phrases_for(ep, cfg["voice"]["wake_phrases"])]


def _picked(cfg, ep, action):
    """A shared action on an endpoint: the endpoint's agent takes the place of another one."""
    return ep["agent"] if parse(action)[0] == "agent" and ep.get("agent") and find(cfg, ep["agent"]) else action


def talk_target(cfg, ep):
    """endpoints.talk_target as it is done: a phone's hold to talk."""
    phrases = cfg["voice"]["wake_phrases"]
    if not endpoints.is_web(ep):
        return None
    if ep.get("talk_action"):
        return settle(cfg, _picked(cfg, ep, ep["talk_action"]))
    return endpoints.talk_target({**ep, "wake_phrases": None}, phrases_for(cfg, ep)) if phrases else None


def for_place(cfg, place):
    """The options a place's session starts with."""
    path, own = claude_options.split(place)
    if own.get("agent"):
        row = _named(f"@{own['agent']}", stored(cfg))
    else:
        row = _named(path, stored(cfg))
    return claude_options.given(row) if row else {}


def saved(place):
    """for_place by the settings as they are saved now, for a process that isn't the service."""
    try:
        with open(config.PATH, encoding="utf-8") as f:
            return for_place(json.load(f), place)
    except (OSError, ValueError, AttributeError):
        return {}


# -- the page

def used(cfg, scheduled=(), all_rows=None):
    """{an agent's id: [where it is used, in words]}."""
    all_rows, out = rows(cfg) if all_rows is None else all_rows, {}
    for where, action in [*refs(cfg), *((f"the scheduled request {e.get('label') or e['id']}", e.get("target")) for e in scheduled)]:
        row = find(cfg, action, all_rows)
        if row:
            out.setdefault(row["id"], []).append(where)
    return out


def info(cfg, scheduled=()):
    """For the pages: {"agents": the rows with "target" (the action that sends to it), "place", "default" and "used", "targets": {each action
    in the settings that names one: its id}}."""
    from .voice.agent import directory
    all_rows = rows(cfg)
    uses, usual = used(cfg, scheduled, all_rows), default(cfg, all_rows)
    return {"agents": [{**r, "target": target(r), "place": claude_options.real(directory(settle(cfg, target(r)))), "default": r is usual,
                        "used": uses.get(r["id"], [])} for r in all_rows],
            "targets": {a: row["id"] for _, a in refs(cfg) if (row := find(cfg, a, all_rows))}}


# -- changing them: ValueError says what is wrong, in words for the page

def _get(all_rows, aid):
    row = next((r for r in all_rows if r["id"] == aid), None)
    if row is None:
        raise LookupError("that agent is gone")
    return row


def _uses(where):
    return ", ".join(where[:3]) + (f" and {len(where) - 3} more" if len(where) > 3 else "")


def _group_with(all_rows, usual):
    """The setting for these rows, with the default named, so that it stays when others come and go."""
    return {"list": [{k: v for k, v in r.items() if k != "found"} for r in all_rows if not r["found"]],
            "default": target(usual) if usual else ""}


def change(cfg, aid, body, models=None):
    """The agents with one changed (aid) or added (None), from {name, folder, model, effort, cache, default}, all optional for a change ->
    (the "agents" setting, that agent)."""
    if not isinstance(body, dict) or set(body) - FIELDS:
        raise ValueError("an agent has a name, folder, model, effort and cache")
    all_rows = rows(cfg)
    old, usual = _get(all_rows, aid) if aid else None, default(cfg, all_rows)
    row = dict(old or {"id": "", "name": "", "folder": "", "model": "", "effort": "", "cache": "", "main": False})
    for key in ("name", "folder"):
        if key in body:
            row[key] = " ".join(str(body[key] or "").split()) if key == "name" else str(body[key] or "").strip()
    row.update({k: body[k] if isinstance(body[k], (int, float, dict, list)) else str(body[k] or "").strip() for k in claude_options.KEYS if k in body})
    others = [r for r in all_rows if r is not old]
    if not row["name"]:
        raise ValueError("the agent needs a name")
    if len(row["name"]) > NAME_MAX:
        raise ValueError(f"an agent's name has at most {NAME_MAX} characters")
    if any(r["name"].lower() == row["name"].lower() for r in others):
        raise ValueError(f"another agent is called {row['name']}")
    if not row["folder"]:
        raise ValueError("the agent needs a folder to work in")
    path = _dir(row["folder"])
    if not os.path.isdir(path) or claude_options.split(row["folder"])[1]:
        raise ValueError(f"there is no folder {row['folder']}: create it first")
    if error := claude_options.problem(row, models):
        raise ValueError(error)
    if not old or _dir(old["folder"]) != path:
        by_folder = [where for where, action in refs(cfg) if old and old["main"] and not parse(action)[1].startswith("@") and find(cfg, action, all_rows) is old]
        if by_folder:
            raise ValueError(f"{_uses(by_folder)} goes to the folder {old['folder']}, not to this agent by name: add an agent for the other folder "
                             "and choose it there")
        row["main"] = not any(r["main"] and _dir(r["folder"]) == path for r in others)
    if not old or old["found"]:
        base = endpoints.slug(row["name"]) if any(c.isascii() and c.isalnum() for c in row["name"]) else "agent"
        ids, n = {r["id"] for r in others}, 2
        row["id"] = base
        while row["id"] in ids:
            row["id"], n = f"{base}-{n}", n + 1
    row["found"] = False
    new = [row if r is old else r for r in all_rows] if old else [*all_rows, row]
    return _group_with(new, row if body.get("default") is True or usual is None or usual is old else usual), row


def remove(cfg, aid, scheduled=()):
    """The "agents" setting without one. Refused while something goes to it, or it is the default of more than one."""
    all_rows = rows(cfg)
    row, usual = _get(all_rows, aid), default(cfg, all_rows)
    if where := used(cfg, scheduled, all_rows).get(aid):
        raise ValueError(f"{row['name']} is in use: {_uses(where)}. Choose another agent there first")
    rest = [r for r in all_rows if r is not row]
    if row is usual and rest:
        raise ValueError(f"{row['name']} is the default agent: make another one the default first")
    return _group_with(rest, None if row is usual else usual)


def close(svc, row):
    """Close the session of an agent that is leaving: nothing goes to it any more. The folder's own session stays. ValueError while it works."""
    if row["main"]:
        return
    from .voice.agent import directory
    agent = svc._agent_target(directory(settle({"agents": {"list": [row]}, "voice": {"wake_phrases": []}, "endpoints": []}, target(row))), svc._emit_voice).agent
    if agent.status() in ("busy", "waiting"):
        raise ValueError(f"{row['name']} is working: stop it first, or wait until it is done")
    agent.stop()


def add_routes(app, svc):
    from fastapi import Request
    from fastapi.concurrency import run_in_threadpool
    from fastapi.responses import JSONResponse

    from .voice import claude_info

    def scheduled():
        return svc.schedule.list()

    def apply(group, what):
        svc.config.update({"agents": group})
        svc.sync_pipelines()
        log.info("%s", what)
        svc.settings_changed()
        return {"ok": True, **info(svc.config.get(), scheduled())}

    def save(aid, body):
        cfg = svc.config.get()
        group, row = change(cfg, aid, body, claude_info.models.known())
        old = next((r for r in rows(cfg) if r["id"] == aid), None)
        if old and _dir(old["folder"]) != _dir(row["folder"]):
            close(svc, old)
        return apply(group, f"agent {'changed' if old else 'added'}: {json.dumps(row)}")

    def delete(aid):
        cfg = svc.config.get()
        group = remove(cfg, aid, scheduled())
        row = _get(rows(cfg), aid)
        close(svc, row)
        return apply(group, f"agent removed: {row['name']}")

    async def answer(do, *args):
        try:
            return await run_in_threadpool(do, *args)
        except LookupError as e:
            return JSONResponse({"error": str(e.args[0])}, status_code=404)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400 if do is save else 409)

    async def body_of(request):
        try:
            return await request.json()
        except ValueError:
            return None

    @app.get("/v1/agent-list")
    def agent_list():
        return info(svc.config.get(), scheduled())

    @app.post("/v1/agent-list")
    async def add(request: Request):
        """A new agent: {name, folder, model?, effort?, cache?, default?}."""
        return await answer(save, None, await body_of(request))

    @app.post("/v1/agent-list/{aid}")
    async def edit(aid: str, request: Request):
        """Change one: any of the same. 404 when it is gone."""
        return await answer(save, aid, await body_of(request))

    @app.delete("/v1/agent-list/{aid}")
    async def drop(aid: str):
        """Remove one, and close its session. 409 while something goes to it, it works, or it is the default of more than one."""
        return await answer(delete, aid)
