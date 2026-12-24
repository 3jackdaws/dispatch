"""Dispatch as the notes viewer sees it: its status, start/stop/restart (launchctl), each endpoint's mute and
devices, and its schedule (listed, and an entry cancelled by id). The service on 127.0.0.1:8881 has no login of its own, so this module is the only way the notes viewer reaches
it, and only through the calls below: no path is passed through from a request.

When the service is not answering, the endpoints are read from its settings file so the page can still show them (all
disabled).
"""
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from .. import config

VOICE_URL = os.environ.get("NOTES_VIEWER_VOICE_URL", "http://127.0.0.1:8881")
LABEL = "local.dispatch"
PLIST = Path(os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist"))
ACTIONS = ("start", "stop", "restart")
FIELDS = ("enabled", "input", "output")  # what an endpoint may change from the phone: the mute and the two devices
ENDPOINT_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")  # what endpoints.slug() makes
TIMEOUT = 3.0


def _domain():
    return f"gui/{os.getuid()}"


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


def _launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=15)


def loaded():
    """(is the LaunchAgent loaded, its state, its pid or None)."""
    r = _launchctl("print", f"{_domain()}/{LABEL}")
    if r.returncode:
        return False, None, None
    state = re.search(r"^\s+state = (.+)$", r.stdout, re.M)
    pid = re.search(r"^\s+pid = (\d+)$", r.stdout, re.M)
    return True, state.group(1).strip() if state else None, int(pid.group(1)) if pid else None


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
    """Everything the Voice tab shows: the LaunchAgent, whether the service answers, its voice and endpoints."""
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


def service_action(action):
    """start, stop or restart the LaunchAgent. Returns {ok, action, output}. Stop unloads it (it stays down until start
    or the next login); start loads it again, or restarts it if it is loaded but not running."""
    if action not in ACTIONS:
        raise ValueError(f"no action {action!r}")
    is_loaded, _, _ = loaded()
    if action == "stop" and not is_loaded:
        return {"ok": True, "action": action, "output": "already stopped"}
    try:
        if action == "stop":
            r = _launchctl("bootout", f"{_domain()}/{LABEL}")
        elif not is_loaded:  # start or restart of a job that was unloaded (stopped, or never loaded since the login)
            r = _launchctl("bootstrap", _domain(), str(PLIST))
        elif action == "restart":
            r = _launchctl("kickstart", "-k", f"{_domain()}/{LABEL}")
        else:  # start of a loaded job that isn't running: kick it
            r = _launchctl("kickstart", f"{_domain()}/{LABEL}")
    except subprocess.TimeoutExpired:
        return {"ok": False, "action": action, "output": "launchctl did not answer"}
    return {"ok": r.returncode == 0, "action": action, "output": (r.stderr or r.stdout).strip()[:300]}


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


def transcripts():
    """Dispatch's transcription, as it changes: {"event": "transcript", "text", "partial"}, with what the dictation
    bubble needs to follow it: {"event": "voice", "state", "agent"} (an agent wake starts it, stopping drops it),
    {"event": "submitted", "text"} and {"event": "error"}. Only those events are passed on from its stream.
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
                    yield {"event": "transcript", "text": str(ev.get("text") or ""), "partial": str(ev.get("partial") or "")}
                elif kind == "voice":
                    yield {"event": "voice", "state": str(ev.get("state") or ""), "agent": str(ev.get("agent") or "")}
                elif kind == "submitted":
                    yield {"event": "submitted", "text": str(ev.get("text") or "")}
                elif kind == "error":
                    yield {"event": "error"}
    except (OSError, ValueError):
        pass
    yield {"event": "offline"}
