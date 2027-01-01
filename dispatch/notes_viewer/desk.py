"""The desktop's controls in the companion site (static/desk.js): Dispatch's Transcripts, Activity, Status and
Settings tabs, which were its own page (ui.html) on 127.0.0.1:8881. The page calls /api/desk/<the service's path>, and
this relays the call to the service, for the paths below only (a path, its method and its form): anything else is
refused before the service sees it.

Only from the Mac itself (server.py, Handler._local), on top of the token: these change what the service listens to and
runs, restart it, and show the phone's setup link with the token, so they are not reachable through the tunnel even
with the token. A write (POST, DELETE) needs the X-Notes-Viewer header too, as the phone's controls do.
"""
import re
import urllib.error
import urllib.parse
import urllib.request

from . import voice_control

SEG = r"(?:[A-Za-z0-9._~-]|%[0-9A-Fa-f]{2})+"  # one path segment, percent-encoded

# What the page may call, by method: the service's path (web.py), its {segments} one segment each
ROUTES = {
    "GET": [
        "/status", "/v1/status", "/v1/log", "/v1/watchdog", "/v1/audio/level", "/v1/endpoints", "/v1/voice/settings",
        "/v1/voices", "/v1/transcripts", "/v1/transcripts/heard", "/v1/schedule", "/v1/audio/voices",
        "/v1/phone-setup", "/v1/claude/models", "/v1/agent-list", "/v1/agents", "/v1/subagents", "/v1/subagents/{rid}/messages", "/v1/workers",
    ],
    "POST": [
        "/v1/audio/restart", "/v1/service/restart", "/v1/notes/restart", "/v1/config", "/v1/endpoints", "/v1/endpoints/{eid}",
        "/v1/voice/settings", "/v1/voices/enroll", "/v1/voices/test", "/v1/voices/enroll/cancel", "/v1/voice/command",
        "/v1/transcripts/heard/{hid}/ignore", "/v1/schedule", "/v1/audio/chime", "/v1/choose-folder",
        "/v1/open-settings", "/v1/hold-key", "/v1/hold-key/record", "/v1/agent-list", "/v1/agent-list/{aid}", "/v1/speech-models", "/v1/audio/play", "/v1/audio/stop", "/v1/audio/speech", "/v1/workers/{wid}/dismiss",
    ],
    "DELETE": [
        "/v1/endpoints/{eid}", "/v1/agent-list/{aid}", "/v1/schedule/{ref}", "/v1/voices/{name}", "/v1/voices/{name}/enrollments/{eid}",
    ],
}
PATTERNS = {method: [re.compile("^" + re.sub(r"\\\{\w+\\\}", SEG, re.escape(p)) + "$") for p in paths]
            for method, paths in ROUTES.items()}
BODY_LIMIT = 64 * 1024  # bytes of JSON in a desk write (an endpoint with its wake phrases is the largest)
TIMEOUT = 15.0  # a restart or the folder picker takes a while


def allowed(method, path):
    """Whether the page may call path (the service's) with method: one of ROUTES, and no segment that is, or decodes
    to, a dot segment or a slash."""
    if not any(p.match(path) for p in PATTERNS.get(method, ())):
        return False
    for seg in path.split("/")[1:]:
        plain = urllib.parse.unquote(seg)
        if plain in (".", "..") or "/" in plain or "\\" in plain:
            return False
    return True


def call(method, path, query="", body=None):
    """(status, content type, bytes) of the service's answer to method path?query, body (bytes, JSON) sent as it is.
    Raises OSError if it doesn't answer. The caller has checked allowed()."""
    url = voice_control.VOICE_URL + path + (f"?{query}" if query else "")
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"Content-Type": "application/json"} if body is not None else {})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
            return res.status, res.headers.get("Content-Type") or "application/json", res.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type") or "application/json", e.read()


def query_without_token(query):
    """The page's query string for the service: as it came, less the companion site's own token."""
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    return urllib.parse.urlencode([(k, v) for k, v in pairs if k != "token"])


def events():
    """The service's event stream (GET /v1/events: every event, the Activity tab's Recent events), line by line as
    bytes. Raises OSError if it doesn't answer."""
    req = urllib.request.Request(voice_control.VOICE_URL + "/v1/events", headers={"Accept": "text/event-stream"})
    return urllib.request.urlopen(req, timeout=30)
