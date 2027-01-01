"""Dispatch as the companion site sees it: its status, start/stop/restart (by the app, supervisor.py), each endpoint's mute and
devices, its schedule (listed, and an entry cancelled by id), which session the notes agent is in, a prompt typed on
the phone (to the phone endpoint's agent, which must be the notes folder's) or recorded by the iPhone Shortcut (to the
iPhone endpoint's, likewise), and the workers reporting to the notes agent (listed, read, and told a follow-up). The
service on 127.0.0.1:8881 has no login of its own, so this module is the only way the companion site reaches it, and
only through the calls below: no path is passed through from a request.

When the service is not answering, the endpoints are read from its settings file so the page can still show them (all
disabled).
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from .. import claude_options, config, supervisor
from ..voice import wake_pattern
from . import files

VOICE_URL = os.environ.get("NOTES_VIEWER_VOICE_URL", "http://127.0.0.1:8881")
LABEL = supervisor.SERVICE
ACTIONS = ("start", "stop", "restart")
FIELDS = ("enabled", "input", "output")  # what an endpoint may change from the phone: the mute and the two devices
ENDPOINT_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")  # what endpoints.slug() makes
TIMEOUT = 3.0


def _call(method, path, body=None, timeout=TIMEOUT, raw=None):
    """(HTTP status, parsed JSON) from Dispatch, or raises OSError if it doesn't answer. body is sent as JSON, raw
    (bytes, e.g. a phone's audio) as it is."""
    if raw is not None:
        data, ctype = raw, "application/octet-stream"
    else:
        data = None if body is None else json.dumps(body).encode("utf-8")
        ctype = "application/json"
    req = urllib.request.Request(VOICE_URL + path, data=data, method=method,
                                 headers={"Content-Type": ctype} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return res.status, json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {"error": f"HTTP {e.code}"}


def loaded(ask=supervisor.ask):
    """(should the service be running, its state, its pid or None), as the app says."""
    try:
        c = supervisor.child(LABEL, ask)
    except OSError:
        c = None
    return (c["wanted"], c["state"], c["pid"]) if c else (False, None, None)


def _answering():
    """The service's /health, or None if it doesn't answer."""
    try:
        _, body = _call("GET", "/health", timeout=2.0)
        return body
    except (OSError, ValueError):
        return None


def _endpoints_from_file():
    """The endpoints as the settings file has them, for when the service is not answering (no live state)."""
    try:
        eps = config.Config(config.PATH).get()["endpoints"]
    except Exception:  # noqa: BLE001 -- the page still shows the service as down
        return []
    return [{"id": e["id"], "name": e["name"], "kind": e.get("kind", "local"), "enabled": e["enabled"],
             "input": e["input"], "output": e["output"], "running": False, "voice": None, "state": {}} for e in eps]


def status():
    """Everything the Voice tab shows: the service's process, whether the service answers, its voice and endpoints."""
    is_loaded, state, pid = loaded()
    health = _answering()
    out = {"service": {"label": LABEL, "loaded": is_loaded, "state": state, "pid": pid,
                       "answering": health is not None},
           "voice": None, "endpoints": [], "devices": {"inputs": [], "outputs": []}, "error": None}
    if health is None:
        out["endpoints"] = _endpoints_from_file()
        return out
    try:
        _, full = _call("GET", "/status")
    except (OSError, ValueError) as e:
        out["error"] = f"status: {e}"
        out["endpoints"] = _endpoints_from_file()
        return out
    v = full.get("voice", {})
    out["voice"] = {k: v.get(k) for k in ("state", "reason", "enabled", "muted", "loaded")}
    out["endpoints"] = [{"id": e["id"], "name": e["name"], "kind": e.get("kind", "local"), "enabled": e["enabled"],
                         "input": e["input"], "output": e["output"], "running": e.get("running"), "voice": e.get("voice"),
                         "state": e.get("state", {})} for e in full.get("endpoints", [])]
    out["devices"] = full.get("audio", {}).get("devices", out["devices"])
    return out


def levels():
    """(HTTP status, {"levels": {endpoint id: {"rms", "peak", "age"}}}): each microphone's level as Dispatch last heard
    it, for the Voice page's level bars. Reading it opens no microphone; an age over a second or so means it is closed."""
    try:
        status, body = _call("GET", "/v1/audio/levels", timeout=1.0)
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering", "levels": {}}
    if status != 200:
        return status, {"error": body.get("error") or f"HTTP {status}", "levels": {}}
    out = {}
    for eid, lv in (body.get("levels") or {}).items():
        if isinstance(lv, dict):
            out[str(eid)] = {k: lv.get(k) if isinstance(lv.get(k), (int, float)) else None for k in ("rms", "peak", "age")}
    return 200, {"levels": out}


def service_action(action, ask=supervisor.ask):
    """start, stop or restart the service. Returns {ok, action, output}. Stopped, it stays so until it is started, or the
    app is."""
    if action not in ACTIONS:
        raise ValueError(f"no action {action!r}")
    try:
        r = ask(action, LABEL)
    except OSError:
        return {"ok": False, "action": action, "output": "the app did not answer"}
    return {"ok": bool(r.get("ok")), "action": action, "output": r.get("error") or ""}


def site_off(body):
    """(HTTP status, body): the phone switches the companion site off (places.site_on). Only off: once it is off, a phone
    can't reach this."""
    if body != {"on": False}:
        return 400, {"error": "the companion site can only be switched off here"}
    try:
        status, answer = _call("POST", "/v1/config", {"notes": {"site_on": False}})
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering: start it to switch the companion site off"}
    return (200, {"ok": True}) if status == 200 else (status, {"error": "; ".join(answer.get("errors") or ["not saved"])})


def speaking():
    """Whether speaking output is muted, on every endpoint, for the top bar's button (speaking.js): {"muted", "answering"}. From
    the settings file while the service doesn't answer."""
    health = _answering()
    if health is not None:
        return {"muted": bool(health.get("speaking_muted")), "answering": True}
    try:
        muted = bool(config.Config(config.PATH).get()["speaking_muted"])
    except Exception:  # noqa: BLE001 -- as _endpoints_from_file
        muted = False
    return {"muted": muted, "answering": False}


def speaking_change(body):
    """(HTTP status, body): mute speaking output ({"muted": true}) or play it again. Nothing else is taken."""
    if not isinstance(body, dict) or set(body) != {"muted"} or not isinstance(body["muted"], bool):
        return 400, {"error": "expected {\"muted\": true or false}"}
    try:
        status, answer = _call("POST", "/v1/config", {"speaking_muted": body["muted"]})
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}
    if status != 200:
        return status, {"error": "; ".join(answer.get("errors") or ["not saved"])}
    return 200, {"muted": body["muted"], "answering": True}


def endpoint_change(eid, body):
    """(HTTP status, body) after changing an endpoint's enabled, input or output. Other keys are refused."""
    if not ENDPOINT_ID.match(eid or ""):
        return 400, {"error": "no such endpoint"}
    if not isinstance(body, dict):
        return 400, {"error": "expected an object"}
    changes = {k: body[k] for k in FIELDS if k in body}
    if not changes or len(changes) != len(body):
        return 400, {"error": f"only {', '.join(FIELDS)} can be changed here"}
    if "enabled" in changes:
        changes["enabled"] = bool(changes["enabled"])
    for k in ("input", "output"):
        if k in changes and not str(changes[k] or "").strip():
            return 400, {"error": f"{k}: choose a device or System default"}
    try:
        return _call("POST", f"/v1/endpoints/{eid}", changes)
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}


SCHEDULE_ID = re.compile(r"^[0-9a-f]{6,32}$")  # an entry's id as schedule.py makes it (uuid hex)
SCHEDULE_FIELDS = ("id", "kind", "label", "endpoint", "endpoint_name", "action", "target", "prompt", "next_due", "left",
                   "duration")


def schedule():
    """(HTTP status, {"entries": [...]}): the active timers, alarms and scheduled requests, with only the fields the page
    shows (a repeat as its text), or 503 when the service doesn't answer."""
    try:
        status, body = _call("GET", "/v1/schedule")
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering", "entries": []}
    if status != 200:
        return status, {"error": body.get("error") or f"HTTP {status}", "entries": []}
    entries = [{**{k: e.get(k) for k in SCHEDULE_FIELDS},
                "every": (e.get("rule") or {}).get("text") if isinstance(e.get("rule"), dict) else None}
               for e in body.get("entries", []) if isinstance(e, dict)]
    return 200, {"entries": entries}


def schedule_cancel(body):
    """Cancel one entry by its id: {id} -> (HTTP status, reply). Only an id is accepted (not a label or "all"), so the
    phone cancels exactly the row it shows."""
    if not isinstance(body, dict) or set(body) != {"id"} or not SCHEDULE_ID.match(str(body["id"])):
        return 400, {"error": "expected {id} of a scheduled entry"}
    try:
        status, reply = _call("DELETE", f"/v1/schedule/{body['id']}")
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}
    if status == 200 and not reply.get("cancelled"):
        return 404, {"error": "no such entry (it may have run already)"}
    return status, reply


WEB_SESSION = re.compile(r"^[A-Za-z0-9_-]{8,64}$")  # a session id the service made (browser.py: token_urlsafe)
WEB_ACTIONS = ("down", "up", "off")  # the phone's talk button and listening (browser.py, Browser.control)
WEB_STREAM_TIMEOUT = 15.0  # the service sends a keepalive every 2 s, so a longer silence means it has gone


def web_open(eid):
    """The service's event stream for a phone's page (web.py, /v1/web/<id>/events), as an open response to read lines
    from. Raises urllib.error.HTTPError if the service refuses it (no such endpoint, or it is muted), and OSError if the
    Dispatch doesn't answer, and ValueError for an id that can't be an endpoint's. The caller relays it as it comes;
    closing the response ends the session."""
    if not ENDPOINT_ID.match(eid or ""):
        raise ValueError(f"no such endpoint {eid!r}")
    req = urllib.request.Request(f"{VOICE_URL}/v1/web/{eid}/events", headers={"Accept": "text/event-stream"})
    return urllib.request.urlopen(req, timeout=WEB_STREAM_TIMEOUT)


def web_audio(eid, sid, data):
    """One POST of the phone's microphone (16 kHz, 16-bit mono PCM, as the page sends it) to the service -> (HTTP status,
    reply). The endpoint and the session id are checked here first, so a request that can't be right makes no call."""
    if not ENDPOINT_ID.match(eid or "") or not WEB_SESSION.match(sid or ""):
        return 400, {"error": "no such session"}
    try:
        return _call("POST", f"/v1/web/{eid}/audio?session={sid}", raw=data)
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}


def web_control(eid, body):
    """The phone's talk button or listening: {session, action: down|up|off, tap?} -> (HTTP status, reply). Only those
    fields are passed on."""
    if not ENDPOINT_ID.match(eid or ""):
        return 404, {"error": "no such endpoint"}
    if not isinstance(body, dict):
        return 400, {"error": "expected an object"}
    sid, action = str(body.get("session") or ""), body.get("action")
    if not WEB_SESSION.match(sid) or action not in WEB_ACTIONS:
        return 400, {"error": "expected a session, and an action of down, up or off"}
    try:
        return _call("POST", f"/v1/web/{eid}/control", {"session": sid, "action": action, "tap": bool(body.get("tap"))})
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}


PHONE_ENDPOINT = os.environ.get("NOTES_VIEWER_PHONE_ENDPOINT", "phone")  # the endpoint the phone's page is (phone.js)
PROMPT_MAX = 2000  # characters of a typed prompt (Dispatch's own limit, service.TYPED_MAX)
LISTEN_ID = re.compile(r"^[0-9a-f]{12}$")  # one listening of an endpoint (pipeline.VoiceInput.listen)
SEND_HEARD_TIMEOUT = 15.0  # s: longer than Dispatch waits for the endpoint (service.SEND_HEARD_SEC)
PROMPT_TIMEOUT = 35.0  # s: a prompt is taken at once, starting a worker (/work) has 30 s


def _real(d):
    return claude_options.real(d) if isinstance(d, str) and d.strip() else None


def agent(directory=None):
    """(session id or None, busy, reason): the current Claude Code session of the agent in directory (the notes
    agent's when None) as Dispatch has it (GET /v1/agents). reason says why there is none."""
    want = _real(directory) if directory else str(files.NOTES_ROOT)
    try:
        status, body = _call("GET", "/v1/agents")
    except (OSError, ValueError):
        return None, False, "Dispatch is not answering"
    if status != 200:
        return None, False, f"Dispatch: HTTP {status}"
    for a in body.get("agents") or []:
        if _real(a.get("directory")) == want:
            sid = a.get("session")
            return (sid if isinstance(sid, str) else None), bool(a.get("busy")), None if sid else "no session yet"
    return None, False, "no notes agent" if directory is None else "no session yet"


COMMAND_FIELDS = ("id", "command", "state", "title", "detail", "said", "session", "at", "endpoint")


def commands(directory=None):
    """The session commands ("clear context", "switch to sonnet") said to the agent in directory (the notes agent's when
    None), oldest first, only what the page shows of each (GET /v1/agents/commands); [] when Dispatch doesn't answer."""
    want = _real(directory) if directory else str(files.NOTES_ROOT)
    try:
        status, body = _call("GET", f"/v1/agents/commands?directory={urllib.parse.quote(want)}")
    except (OSError, ValueError):
        return []
    rows = body.get("commands") if status == 200 and isinstance(body, dict) else None
    return [{k: c.get(k) for k in COMMAND_FIELDS} for c in rows or [] if isinstance(c, dict)]


def agents(local):
    """(HTTP status, {"agents": [{directory, name, notes, wake?, title?}], "local"}): the agents the Agent page can show. From the
    Mac itself (local), every agent: those Dispatch has a conversation for and those an agent: wake phrase sends to
    (wake, the first such phrase), and those defined in Settings (title: the name there);
    from anywhere else, only the notes agent. name is its screen session (`screen -r <name>`), only for the Mac."""
    notes = {"directory": str(files.NOTES_ROOT), "name": None, "notes": True}
    if not local:
        return 200, {"agents": [notes], "local": False}
    found = {notes["directory"]: notes}
    try:
        status, body = _call("GET", "/v1/agents")
        for a in body.get("agents") or [] if status == 200 else []:
            d = _real(a.get("directory"))
            if d:
                found.setdefault(d, {"directory": d, "name": None, "notes": False})["name"] = a.get("name")
        for w in body.get("places") or [] if status == 200 else []:
            d = _real(w.get("directory"))
            if d:
                a = found.setdefault(d, {"directory": d, "name": None, "notes": False})
                if isinstance(w.get("name"), str):
                    a["title"] = w["name"]
                if isinstance(w.get("phrase"), str) and not a.get("wake"):
                    a["wake"] = wake_pattern.example(w["phrase"])  # the message box's "say “hey notes”, or type"
    except (OSError, ValueError, AttributeError):
        pass  # the notes agent is always there
    return 200, {"agents": list(found.values()), "local": True}


SLASH_FIELDS = ("name", "about", "hint", "aliases", "choices", "group")


def slash(directory=None):
    """(HTTP status, {commands, note}): the slash commands the text box offers. The phone's (directory None): those its
    endpoint may type to the notes agent, asked as prompt_info is, so a phone that can't type gets none. From the Mac
    (directory): that agent's, with /work and /timer."""
    if directory:
        path = f"/v1/agents/slash?directory={urllib.parse.quote(directory)}"
    else:
        path = f"/v1/web/{PHONE_ENDPOINT}/slash?expect={urllib.parse.quote(str(files.NOTES_ROOT))}"
    try:
        status, body = _call("GET", path, timeout=15.0)  # Claude Code is asked for its list
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}
    if status != 200:
        return status, {"error": body.get("error") or f"HTTP {status}"}
    return 200, {"commands": [{k: c.get(k) for k in SLASH_FIELDS} for c in body.get("commands") or [] if isinstance(c, dict)],
                 "note": body.get("note")}


def _sent(reply):
    """What the page gets of a typed text that was taken: the session, and what became of a command (command: its id, open:
    the view it asked for, send: the skill or custom command as it was typed into the session)."""
    return {"sent": True, "session": reply.get("session"), **{k: reply[k] for k in ("command", "open", "send") if reply.get(k)}}


def desk_prompt(body):
    """Text typed on the Mac to the agent in a directory: {directory, text} -> (HTTP status, {sent, session} or
    {error}), as Dispatch's own page sent it (POST /v1/agents/prompt): from the Mac's own endpoint, never spoken on the
    phone. Dispatch checks the directory is an agent's and the endpoint may use it. Only for a request from the Mac."""
    if (not isinstance(body, dict) or set(body) != {"directory", "text"}
            or not all(isinstance(body[k], str) for k in body)):
        return 400, {"error": "expected {directory, text}"}
    text = body["text"].strip()
    if not text:
        return 400, {"error": "nothing to send"}
    if len(text) > PROMPT_MAX:
        return 400, {"error": f"at most {PROMPT_MAX} characters"}
    try:
        status, reply = _call("POST", "/v1/agents/prompt", {"directory": body["directory"], "text": text}, timeout=PROMPT_TIMEOUT)
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}
    if status != 200:
        return status, {"error": reply.get("error") or f"HTTP {status}"}
    return 200, _sent(reply)


def send_heard(body, directory=None):
    """The Send button in the text box, while it shows what another endpoint hears: {endpoint, listen} -> (HTTP status, {outcome}
    or {error}). That endpoint sends what it heard in that listening now, as its own prompt: no text is passed on. The agent it
    talks to must be the one shown, in directory (None: the notes agent), which Dispatch checks."""
    if not isinstance(body, dict) or set(body) != {"endpoint", "listen"} or not all(isinstance(v, str) for v in body.values()) \
            or not ENDPOINT_ID.match(body["endpoint"]) or not LISTEN_ID.match(body["listen"]):
        return 400, {"error": "expected {endpoint, listen}"}
    try:
        status, reply = _call("POST", "/v1/voice/send-heard", {**body, "expect": directory or str(files.NOTES_ROOT)}, timeout=SEND_HEARD_TIMEOUT)
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}
    if status != 200:
        return status, {"error": reply.get("error") or f"HTTP {status}"}
    return 200, {"outcome": str(reply.get("outcome") or "")}


def _prompt_path():
    """Dispatch's route for the phone endpoint's text box, with the directory its agent must run in: the notes folder,
    so typing reaches only the agent whose sessions this app shows, never one picked by the request."""
    return f"/v1/web/{PHONE_ENDPOINT}/prompt", str(files.NOTES_ROOT)


def prompt_info():
    """(HTTP status, {allowed, reason, session}): whether the text box can send now, and the agent's session id (the
    conversation a typed prompt goes to), or 503 when Dispatch doesn't answer."""
    path, expect = _prompt_path()
    try:
        status, body = _call("GET", f"{path}?expect={urllib.parse.quote(expect)}")
    except (OSError, ValueError):
        return 503, {"allowed": False, "reason": "Dispatch is not answering", "session": None}
    if status != 200:
        return status, {"allowed": False, "reason": body.get("error") or f"HTTP {status}", "session": None}
    return 200, {"allowed": bool(body.get("allowed")), "reason": body.get("reason"), "session": body.get("session")}


def prompt_send(body):
    """Send typed text to the notes agent as if said on the phone: {text} -> (HTTP status, {sent, session} or {error}).
    Only the text is passed on: the endpoint and the agent are fixed here and checked by Dispatch (its permissions,
    and that it isn't muted), which tags the prompt [from Phone] and records it as typed."""
    if not isinstance(body, dict) or set(body) != {"text"} or not isinstance(body["text"], str):
        return 400, {"error": "expected {text}"}
    text = body["text"].strip()
    if not text:
        return 400, {"error": "nothing to send"}
    if len(text) > PROMPT_MAX:
        return 400, {"error": f"at most {PROMPT_MAX} characters"}
    path, expect = _prompt_path()
    try:
        status, reply = _call("POST", path, {"text": text, "expect": expect}, timeout=PROMPT_TIMEOUT)
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}
    if status != 200:
        return status, {"error": reply.get("error") or f"HTTP {status}"}
    return 200, _sent(reply)


SHORTCUT_ENDPOINT = os.environ.get("NOTES_VIEWER_SHORTCUT_ENDPOINT", "iphone")  # the iPhone Shortcut's (shortcut.py)
RECORDING_TIMEOUT = 120.0  # seconds Dispatch may take to hear a recording (it reads faster than real time)


def recording(pcm):
    """A finished recording (16 kHz 16-bit mono PCM) said on the iPhone Shortcut's endpoint, to the notes agent ->
    (HTTP status, {sent, name} or {error}): what was sent ("" for nothing heard) and the endpoint's name, its prompts'
    tag. The endpoint and the agent's directory are fixed here, and Dispatch checks them as for a typed prompt."""
    try:
        return _call("POST", f"/v1/web/{SHORTCUT_ENDPOINT}/recording?expect={urllib.parse.quote(str(files.NOTES_ROOT))}",
                     raw=pcm, timeout=RECORDING_TIMEOUT)
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}


def said(since=0):
    """(what was said on the iPhone Shortcut's endpoint after seq since: [texts], the latest seq), or ([], since) when
    Dispatch doesn't answer."""
    try:
        status, body = _call("GET", f"/v1/web/{SHORTCUT_ENDPOINT}/said?since={int(since)}")
    except (OSError, ValueError):
        return [], since
    if status != 200:
        return [], since
    texts = [x["text"] for x in body.get("said") or [] if isinstance(x, dict) and isinstance(x.get("text"), str)]
    return texts, int(body.get("next") or since)


def _listening(ev, *names):
    """Which listening an event is from, for the Send button: the fields of names, when the event has a listening's id."""
    if not ev.get("listen"):
        return {}
    return {k: [str(x) for x in ev[k]] if isinstance(ev[k], list) else str(ev[k]) for k in names if ev.get(k)}


def transcripts():
    """Dispatch's transcription, as it changes: {"event": "transcript", "text", "partial"}, with what the dictation
    bubble needs to follow it: {"event": "voice", "state", "agent", "endpoint"} (an agent wake starts it, stopping drops
    it; endpoint is the one listening, or ""),
    each with listen, the id of the listening it is from, and a transcript with its endpoint and agent too; listens in a voice
    event are all those under way. {"event": "submitted", "text"}, {"event": "command", "directory", "state"} (a session command moved on: the page reads
    the conversation again) and {"event": "error"}. Only those events are passed on from its stream.
    {"event": "offline"} when it doesn't answer or its stream ends, and None for a keepalive."""
    req = urllib.request.Request(VOICE_URL + "/v1/voice/events", headers={"Accept": "text/event-stream"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            for raw in res:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line.startswith(":"):
                    yield None
                    continue
                if not line.startswith("data:"):
                    continue
                try:
                    ev = json.loads(line[len("data:"):])
                except ValueError:
                    continue
                kind = ev.get("event")
                if kind == "transcript":
                    yield {"event": "transcript", "text": str(ev.get("text") or ""), "partial": str(ev.get("partial") or ""),
                           **_listening(ev, "listen", "endpoint", "agent")}
                elif kind == "voice":
                    yield {"event": "voice", "state": str(ev.get("state") or ""), "agent": str(ev.get("agent") or ""),
                           "endpoint": str(ev.get("endpoint") or ""), **_listening(ev, "listen", "listens")}
                elif kind == "submitted":
                    yield {"event": "submitted", "text": str(ev.get("text") or ""), **_listening(ev, "listen")}
                elif kind == "command":
                    yield {"event": "command", "directory": str(ev.get("directory") or ""), "state": str(ev.get("state") or "")}
                elif kind == "error":
                    yield {"event": "error"}
    except (OSError, ValueError):
        pass
    yield {"event": "offline"}


# The dispatch work workers reporting to the notes agent (the Agent tab's Workers list): listed, one read as a
# conversation, and a follow-up typed to one. Only workers whose report goes to the notes folder, and only the fields
# the page shows: no task text, folder, screen or session ids.
WORKER_ID = re.compile(r"^\d{4}-\d{4}-[0-9a-f]{4,8}$")  # work.new_id(): MMDD-HHMM-<hex>
ASK_ID = re.compile(r"^[0-9a-f]{16}$")  # what asks.py makes ("Answer on the Mac" ones, mac-..., take no answer)


def asks(directory=None):
    """{asks, held}: what the notes agent (or the one in directory) and the workers reporting to it ask now, and the prompts
    held for that agent until it is answered (GET /v1/asks); both empty when Dispatch doesn't answer."""
    want = _real(directory) if directory else str(files.NOTES_ROOT)
    try:
        status, body = _call("GET", f"/v1/asks?directory={urllib.parse.quote(want)}")
    except (OSError, ValueError):
        status, body = 0, {}
    body = body if status == 200 and isinstance(body, dict) else {}
    return {"asks": body.get("asks") or [], "held": body.get("held") or []}


def ask_answer(aid, body, local=False, directory=None):
    """The user's answer to an open question: {allow} or {answers} -> (HTTP status, {answered} or {error}). Only one that the
    notes agent (or, on the Mac, the agent in directory) or a worker of its asks: the page shows no others. From a phone, only
    while it may type to the notes agent, as for a prompt (prompt_info); Dispatch checks the endpoint again."""
    if not ASK_ID.match(aid or ""):
        return 404, {"error": "That question is no longer open."}
    if not isinstance(body, dict) or set(body) not in ({"allow"}, {"answers"}):
        return 400, {"error": "expected {allow} or {answers}"}
    given = {**body, "directory": _real(directory) if directory else str(files.NOTES_ROOT)}
    if not local:
        code, info = prompt_info()
        if code != 200 or not info.get("allowed"):
            return 409 if code == 200 else code, {"error": info.get("reason") or "the phone can't type to the agent"}
        given["endpoint"] = PHONE_ENDPOINT
    try:
        status, reply = _call("POST", f"/v1/asks/{aid}/answer", given, timeout=10.0)
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}
    return (200, {"answered": True}) if status == 200 else (status, {"error": reply.get("error") or f"HTTP {status}"})


WORKER_FIELDS = ("id", "title", "label", "status", "doing", "started", "ended", "error", "tells", "delivered")
WORKER_ROLES = ("user", "assistant", "tool")  # a transcript's messages shown (not slash commands)
WORKER_OUTPUT = ("command", "output", "error")  # what a Bash call shows when it is opened
WORKER_OPEN = ("running", "idle")  # a worker whose session takes a follow-up (work.tell refuses the rest)


def _notes_worker(row, directory=None):
    """True for a worker whose report goes to the notes folder (the agent this app shows), or to directory (one the
    Mac picked: server.py passes it only for a request from the Mac)."""
    to = row.get("report_to") if isinstance(row, dict) else None
    return _real(to) is not None and _real(to) == (_real(directory) if directory else str(files.NOTES_ROOT))


def _worker_row(row):
    out = {k: row.get(k) for k in WORKER_FIELDS}
    if isinstance(out["error"], str):
        out["error"] = out["error"][:300]
    return out


def workers(directory=None):
    """(HTTP status, {"workers": [...]}): the workers reporting to the notes agent (or to directory), newest first, or
    503."""
    try:
        status, body = _call("GET", f"/v1/workers?directory={urllib.parse.quote(_real(directory) or str(files.NOTES_ROOT))}")
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering", "workers": []}
    if status != 200:
        return status, {"error": body.get("error") or f"HTTP {status}", "workers": []}
    needs = {(a.get("worker") or {}).get("id") for a in asks(directory)["asks"]}
    return 200, {"workers": [{**_worker_row(w), **({"needs": True} if w.get("id") in needs else {})}
                             for w in body.get("workers", []) if _notes_worker(w, directory)]}


def _worker(wid, directory=None):
    """(HTTP status, the service's worker with its transcript) for a notes worker (or one reporting to directory); 404
    for an id that isn't one."""
    if not WORKER_ID.match(wid or ""):
        return 404, {"error": "no such worker"}
    try:
        status, body = _call("GET", f"/v1/workers/{wid}")
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}
    if status != 200:
        return status, {"error": body.get("error") or f"HTTP {status}"}
    if body.get("id") != wid or not _notes_worker(body, directory):  # the service also finds a label or a prefix: not here
        return 404, {"error": "no such worker"}
    return 200, body


def worker(wid, directory=None):
    """(HTTP status, one worker's row with busy, its messages ({role, text, time}, and a Bash call's command, output and
    error) and whether a follow-up can be typed to it (can_tell, with the reason when not)."""
    status, body = _worker(wid, directory)
    if status != 200:
        return status, body
    msgs = [{"role": m.get("role"), "text": str(m.get("text") or ""), "time": m.get("time"),
             **{k: m[k] for k in WORKER_OUTPUT if k in m}}
            for m in body.get("messages") or [] if isinstance(m, dict) and m.get("role") in WORKER_ROLES]
    out = {**_worker_row(body), "busy": bool(body.get("busy")), "messages": msgs}
    out["can_tell"], out["reason"] = _can_tell(out["status"], directory)
    mine = [a for a in asks(directory)["asks"] if (a.get("worker") or {}).get("id") == wid]
    return 200, {**out, **({"asks": mine, "needs": True} if mine else {})}


def _can_tell(status, directory=None):
    """(bool, reason): a follow-up goes only to a worker whose session is up, and only while the phone can type to the
    notes agent (the same permission as the text box: prompt_info). From the Mac (directory given), as Dispatch's own
    page: the session being up is enough."""
    if status not in WORKER_OPEN:
        return False, f"it is {status}: it takes no follow-ups"
    if directory:
        return True, None
    code, info = prompt_info()
    if code != 200 or not info.get("allowed"):
        return False, info.get("reason") or "the phone can't type to the agent"
    return True, None


def worker_dismiss(wid, directory=None):
    """Take a finished notes worker off the lists, closing its session if it's still up, as the X on the Mac does ->
    (HTTP status, {dismissed} or {error}). Only while the phone may type to the notes agent, as worker_tell."""
    status, found = _worker(wid, directory)
    if status != 200:
        return status, found
    if found.get("status") == "running":
        return 409, {"error": "it is running again"}
    if not directory:
        code, info = prompt_info()
        if code != 200 or not info.get("allowed"):
            return 409, {"error": info.get("reason") or "the phone can't type to the agent"}
    try:
        status, reply = _call("POST", f"/v1/workers/{wid}/dismiss", {}, timeout=15.0)
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}
    if status != 200:
        return status, {"error": reply.get("error") or f"HTTP {status}"}
    return 200, {"dismissed": True}


def worker_tell(wid, body, directory=None):
    """A follow-up typed to a notes worker: {text} -> (HTTP status, {sent, status} or {error}). Only the text is passed
    on, at most PROMPT_MAX characters, and only when _can_tell allows it."""
    if not isinstance(body, dict) or set(body) != {"text"} or not isinstance(body["text"], str):
        return 400, {"error": "expected {text}"}
    text = body["text"].strip()
    if not text:
        return 400, {"error": "nothing to send"}
    if len(text) > PROMPT_MAX:
        return 400, {"error": f"at most {PROMPT_MAX} characters"}
    status, found = _worker(wid, directory)
    if status != 200:
        return status, found
    ok, reason = _can_tell(found.get("status"), directory)
    if not ok:
        return 409, {"error": f"Can't send: {reason}"}
    try:
        status, reply = _call("POST", f"/v1/workers/{wid}/tell", {"text": text}, timeout=10.0)
    except (OSError, ValueError):
        return 503, {"error": "Dispatch is not answering"}
    if status != 200:
        return status, {"error": reply.get("error") or f"HTTP {status}"}
    return 200, {"sent": True, "status": reply.get("status")}
