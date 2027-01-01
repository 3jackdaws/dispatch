"""HTTP server for the companion site. Read-only, except the voice controls and the camera page: GET and HEAD everywhere, POST on
/api/voice/..., /api/ar/... and /api/desk/..., and DELETE on /api/desk/... only. Every route is behind the shared-secret token, except /n/, which a pass in the path opens.

Routes:
  /                      app shell (index.html)
  /static/<file>         app assets (JS, CSS, vendored libraries, icons)
  /manifest.webmanifest  web app manifest (start_url carries the token, so the home screen icon works)
  /sw.js                 service worker (must be at the root for the whole site's scope)
  /api/list?path=        folder listing
  /api/tree              every folder's listing and the text of the markdown and text notes in them (within files.py's
                         TREE_ limits), for the page to keep in memory (ETag: a 304 while nothing in the folder changed)
  /api/raw?path=         one file, as stored (add &download=1 to force a download)
                         (&texts=0: the listings only)
  /api/preview?path=     what a file's card on the Artifacts tab shows of it (previews.py): a small JPEG of a picture or a PDF,
                         {text} (its start) of a text, {title, thumb} of a web page
  /api/search?q=         files whose name, title or (a note's) content has every word, with the line found on
  /api/backlinks?path=   the markdown notes that link to that file, each with the line its link is on
  /api/pass?path=        an HTML note's URL under /n/ and when its pass expires (passes.py)
  /n/<pass>/<path>       a file in the folder of an HTML note, for that note's relative links. GET and HEAD only
  /api/agent-files       the files the agents work on, newest first, outside the notes folder too (agent_files.py says how one gets
                         on this list, and nothing off it is served). The notes agent's and its workers'; ?dir= another
                         agent's, from the Mac itself only, as for the three below
  /api/agent-files/links the paths in the replies of the agent's current session (or ?worker=<id>'s) that are on the list
  /api/agent-files/info?path=   one of them (path: from the home folder), or why it can't be opened
  /api/agent-files/raw?path=    its bytes, looked at again each time (&download=1 to force a download)
  /api/agent-files/thumb?path=  an HTML one's for its thumbnail in a reply: no script, nothing from another site (thumbs.py).
                         ?note=  an HTML note's: goes on to its /n/ address, with ?thumb=1
  /api/agent-files/preview?path=   as /api/preview, with the checks for opening the file
  /api/agents            the agents the Agent page can show, and whether the request is from the Mac itself (local):
                         only the notes agent, except from the Mac (_local), where every agent Dispatch knows
  /api/agent[?dir=]      an agent's current session only (the one Dispatch has it in): its prompts, replies and
                         sub-agents, and whether it's working (ETag, so polling is cheap). No other session is served.
                         The notes agent's; ?dir= another agent's, from the Mac itself only (403 otherwise)
  /api/voice/status      Dispatch: its process, whether it answers, its endpoints and devices (voice_control.py)
  /api/voice/summary     the Voice tab's simplified status: rows of fixed words, and the service's memory and CPU (summary.py)
  /api/voice/levels      each endpoint's microphone level as Dispatch last heard it (opens no microphone)
  /api/voice/events      server-sent events: only Dispatch's transcription (what is being dictated), read-only
  POST /api/voice/service/<start|stop|restart>   the voice service, by the app (supervisor.py)
  POST /api/voice/site                           {"on": false}: switch the companion site off (places.site_on)
  /api/voice/speaking    whether speaking output is muted (the top bar's button, static/speaking.js); POST {"muted": bool} sets it
  POST /api/voice/endpoints/<id>                 an endpoint's enabled (the mute), input and output, and nothing else
  /api/voice/schedule    Dispatch's active timers, alarms and scheduled requests (voice_control.py)
  POST /api/voice/schedule/cancel                {id}: cancel that one entry (no adding from here)
  /api/voice/prompt      whether the Agent tab's text box can send, and the notes agent's session it goes to
  /api/voice/slash       the slash commands the text box offers (?dir= for another agent's, from the Mac itself only)
  POST /api/voice/prompt                         {text}: typed to the notes agent as if said on the phone endpoint
  POST /api/voice/send-heard                     {endpoint, listen}: that endpoint sends what it is hearing now, as its own prompt
                         (the text box's Send while it shows it); ?dir= for another agent's, from the Mac itself only
  POST /api/voice/asks/<id>                      {allow} or {answers}: the user's answer to a question of the notes agent or a worker
                         of its (dispatch/asks.py; /api/agent and /api/voice/workers/<id> have the open ones as asks); ?dir= for
                         another agent's, from the Mac itself only; from a phone, only while it may type to the notes agent
  /api/voice/workers     the dispatch work workers reporting to the notes agent, newest first (voice_control.py)
  /api/voice/workers/<id>                        one of them with its transcript, and whether it takes a follow-up
  POST /api/voice/workers/<id>/tell              {text}: a follow-up to that worker
                         (each of the three takes ?dir= for another agent's workers, from the Mac itself only)
  POST /api/voice/desk-prompt                    {directory, text}: typed on the Mac to an agent, from the Mac's own
                         endpoint as Dispatch's own page sent it (POST /v1/agents/prompt); from the Mac itself only
  /api/desk/<path>       the desktop's controls (desk.py, static/desk.js): Dispatch's own GET, POST and DELETE calls,
                         relayed for the paths desk.ROUTES lists only, and from the Mac itself only (403 otherwise)
  /api/desk/events       server-sent events: all of Dispatch's events, for the desktop's tabs; the Mac itself only
  /api/voice/web/<id>/events   the phone's page session: server-sent events, relayed from Dispatch (read-only)
  POST /api/voice/web/<id>/audio?session=<s>     the phone's microphone (raw 16 kHz PCM16, at most 16 KB a POST)
  POST /api/voice/web/<id>/control               the phone's talk button and listening: {session, action, tap?}
  POST /api/voice/screen     {numbers}: the Voice page's Send to the Mac, a phone's screen numbers to the notes log
  POST /api/voice/screens    {entries}: an installed app's screen transitions, to a log of their own (screen_log.py)
  POST /api/voice/shortcut   an iPhone Shortcut's recording (m4a, caf or wav, at most 2 minutes), said to the notes
                         agent on the iPhone endpoint; answers with the agent's reply as text (shortcut.py), or with
                         ?wait=0 as soon as it's sent. The token comes in the header Authorization: Bearer <token>,
                         and only there
  /api/voice/push            notifications (push.py): the public key a browser needs to turn them on, and the kinds of event
  POST /api/voice/push/<on|state|events|off|test>   the asking device's own, named by its push address: turned on, read, its
                         switches, turned off, and a test sent to it
  POST /api/voice/push/send  {text, title?, open?}: a message to every device (dispatch notify); from the Mac itself only
  /ar, /ar/t/<id>, /ar/tags   the camera page: live panels on the QR codes it sees, and the codes to print (ar/, which has a guest site too,
                         on a port of its own: nothing of it is served here without the token)
  /api/ar/<path>         the camera page's own GETs and POSTs (ar/routes.py)
  /download/dispatch-assistant.apk   the Android assistant app (android/), built by `make android`, to sideload
  /download/dispatch.shortcut        the iPhone Shortcut (iphone/), built by `make shortcut`; it holds the token
  /healthz               liveness, no content

With the companion site switched off (places.site_on), only the Mac itself is answered (Handler._local, as for the desktop's
controls): every request from elsewhere gets a 403 before anything else is looked at, also one that a tunnel or a proxy on this
Mac passes on, and the server listens on 127.0.0.1 only (__main__.py).

A POST (and a DELETE) needs the token and the header X-Notes-Viewer: 1. A cross-site form can't send that header, and a cross-site
fetch that sends it needs a CORS preflight, which this server never answers, so only this app's pages can make a change.
The Shortcut's POST takes the token as Authorization: Bearer instead, which a cross-site request can't send either.
The phone's audio goes through the same token check; Dispatch itself has no login, and nothing reaches it from
here except the calls in voice_control.py, and from the Mac itself (Handler._local) the ones desk.py lists.

HTML notes are served with CSP `sandbox` and without allow-same-origin, so a note's script runs in an opaque origin:
it has no cookie, no localStorage, and no same-origin request, so it cannot reach /api or read other notes. The app's
frame has the same sandbox attribute. Relative links in a note go to /n/<pass>/..., and a pass covers only the note's
folder (and its subfolders) and expires after passes.LIFETIME_S. The access log shows /n/<pass> and no query string.
"""
import hashlib
import json
import logging
import logging.handlers
import mimetypes
import os
import re
import ssl
import sys
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .. import claude_options, places
from ..voice import claude_info
from . import agent_files, agent_view, auth, desk, files, passes, previews, push, screen_log, shortcut, summary, thumbs, voice_control
from .ar import page as ar_page, routes as ar_routes, store as ar_store

STATIC = Path(__file__).resolve().parent / "static"
SHARED = {n: STATIC.parents[1] / "static" / n for n in ("asks.js", "asks.css")}  # the HUD's too, so they are kept with it
LOG_PATH = os.path.expanduser("~/Library/Logs/dispatch-notes.log")
CONTROL_HEADER = "X-Notes-Viewer"  # a control POST must send this, with the value 1
DEVICE_HEADER = "X-Push-Device"  # a page's id as a device with notifications, on what it asks for while it is on screen
CONTROL_BODY_LIMIT = 4096  # bytes of JSON in a control request
PROMPT_BODY_LIMIT = 16 * 1024  # bytes of JSON in a typed prompt (voice_control.PROMPT_MAX characters, escaped)
WEB_AUDIO_LIMIT = 16 * 1024  # bytes of a phone's audio in one POST (browser.py's MAX_POST, 0.5 s)
# The Android assistant app (android/): `make android` copies the signed APK here, outside the repo and the notes folder
APK_PATH = Path(os.environ.get("NOTES_VIEWER_APK", os.path.expanduser("~/.config/dispatch/android/dispatch-assistant.apk")))
APK_ROUTE = "/download/dispatch-assistant.apk"
# The iPhone Shortcut (iphone/build_shortcut.py): `make shortcut` signs it here. It holds the token, so it's served as the APK is
SHORTCUT_PATH = Path(os.environ.get("NOTES_VIEWER_SHORTCUT",
                                    os.path.expanduser("~/.config/dispatch/iphone/Dispatch.shortcut")))
SHORTCUT_DOWNLOAD = "/download/dispatch.shortcut"
SHORTCUT_ROUTE = "/api/voice/shortcut"  # the Shortcut's recording (shortcut.py)

log = logging.getLogger("notes_viewer")
access = logging.getLogger("notes_viewer.http")

# What a note's script may do. No allow-same-origin: that is what keeps it out of the cookie and the API. The rest
# keep a note working as it did: allow-scripts (the reason for HTML), allow-forms (a note's form submits to its own
# /n/ URL, which only answers GET and HEAD), allow-modals (alert, confirm, print), allow-popups (target=_blank links;
# a popup inherits the sandbox, since allow-popups-to-escape-sandbox is not given), allow-downloads (download links).
# Top navigation, storage access and pointer lock are not allowed.
NOTE_SANDBOX = "allow-scripts allow-forms allow-modals allow-popups allow-downloads"

# what each kind of file may do in the browser
CSP_HTML = f"sandbox {NOTE_SANDBOX}; frame-ancestors 'self'; base-uri 'none'"
CSP_OTHER = "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; frame-ancestors 'self'; object-src 'self'"
FONT_EXT = {".woff", ".woff2", ".ttf", ".otf"}  # fonts load in CORS mode, so a sandboxed note needs this to use them

# a file from outside the notes folder: nothing in it runs (an SVG's script), but HTML, which is in a note's sandbox. A PDF
# has no sandbox, as the browser's own viewer doesn't open in one
CSP_AGENT_FILE = f"sandbox; {CSP_OTHER}"
CHUNK = 256 * 1024  # bytes read of a file at a time
RANGE = re.compile(r"bytes=(\d*)-(\d*)$")  # one range, as a player asks for; anything else gets the whole file

# a notice shown in place of a note's file when its link is refused or has expired (it is shown in the frame)
NOTICE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dispatch</title><body style="font-family:-apple-system,sans-serif;padding:24px;line-height:1.4"><p>{}</p></body>"""

# From the Mac itself (Handler._local): a loopback client, addressing a loopback host name (so a page whose own host
# name points at 127.0.0.1, DNS rebinding, is refused), and no proxy's forwarding header (a proxy or tunnel on this Mac,
# Cloudflare's for instance, connects from loopback on behalf of someone else)
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
FORWARDING = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-Ip", "Cf-Connecting-Ip", "Cf-Ray",
              "True-Client-Ip", "Via")
LOCAL_ONLY = "only from the Mac itself"
SITE_OFF = "The companion site is switched off. It can only be switched on again on the Mac."

BASE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "SAMEORIGIN",
}

QUERY = re.compile(r"\?[^\s\"]*")  # a query string, where ?token= goes
PASS_PATH = re.compile(r"/n/[^/\s\"]+")  # the pass in /n/<pass>/..., which can read that folder


def redact(line: str) -> str:
    """An access log line without its query string, and with the pass in /n/<pass> replaced."""
    return PASS_PATH.sub("/n/<pass>", QUERY.sub("", line))


def setup_logging(path=LOG_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"))
    root = logging.getLogger("notes_viewer")
    root.setLevel(logging.INFO)
    root.handlers.clear()
    root.addHandler(handler)
    root.propagate = False


def make_handler(token: str):
    limiter = shortcut.Limiter()
    screens = screen_log.Log()

    class Handler(BaseHTTPRequestHandler):
        server_version = "notes-viewer"
        protocol_version = "HTTP/1.1"

        # ---- plumbing -------------------------------------------------------------------------------------

        def log_message(self, fmt, *args):
            # the request line without its query string, so the token never reaches the log; and no pass
            line = redact(fmt % args)
            if "/api/voice/web/" in line and "/audio" in line:  # a phone's audio: several a second, so not logged
                return
            if ('"GET /api/voice/speaking ' in line or '"GET /api/ar/state ' in line) and '" 200 ' in line:  # every open page asks every few seconds
                return
            access.info("%s %s", self.client_address[0], line)

        def parse_request(self):
            """Every request, whatever its method, comes through here before its method's handler."""
            if not super().parse_request():
                return False
            if places.site_on() or self._local():
                return True
            path, close = urlsplit(self.path).path, {"Connection": "close"}  # a body it has isn't read
            if path.startswith("/api/") and path != SHORTCUT_ROUTE:
                self._json(403, {"error": SITE_OFF}, self.command == "HEAD", close)
            else:
                self._send(403, SITE_OFF, headers=close, head=self.command == "HEAD")
            return False

        def _send(self, status, body=b"", ctype="text/plain; charset=utf-8", headers=None, head=False):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            for k, v in BASE_HEADERS.items():
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def _json(self, status, obj, head=False, headers=None):
            self._send(status, json.dumps(obj), "application/json; charset=utf-8", headers, head)

        def _authorised(self, query):
            """True if the cookie or ?token= matches. A matching ?token= also sets the long-lived cookie."""
            cookie = self.headers.get("Cookie", "")
            for part in cookie.split(";"):
                name, _, value = part.strip().partition("=")
                if name == auth.COOKIE and auth.matches(value, token):
                    return {}
            given = query.get("token", [""])[0]
            if auth.matches(given, token):
                secure = "; Secure" if getattr(self.server, "tls", False) else ""
                return {"Set-Cookie": f"{auth.COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; "
                                      f"Max-Age={auth.COOKIE_MAX_AGE}{secure}"}
            return None

        def _local(self):
            """True for a request from the Mac itself: the desktop's controls (desk.py) and other agents than the
            notes agent need it on top of the token. See LOOPBACK."""
            host = (self.headers.get("Host") or "").strip().lower()
            host = host[1:host.index("]")] if host.startswith("[") and "]" in host else host.rsplit(":", 1)[0]
            peer = self.client_address[0]
            peer = peer[len("::ffff:"):] if peer.startswith("::ffff:") else peer
            return (peer in LOOPBACK and host in LOOPBACK
                    and not any(self.headers.get(name) for name in FORWARDING))

        def _picked_dir(self, query):
            """The ?dir= a request names (an agent other than the notes agent), or None for the notes agent. Raises
            PermissionError for one from anywhere but the Mac itself."""
            d = query.get("dir", [""])[0]
            if not d or claude_options.real(d) == str(files.NOTES_ROOT):
                return None
            if not self._local():
                raise PermissionError(LOCAL_ONLY)
            return d

        def _dispatch(self, head):
            url = urlsplit(self.path)
            query = parse_qs(url.query, keep_blank_values=True)
            path = url.path

            if path == "/healthz":
                return self._send(200, "ok", head=head)
            if path.startswith("/n/"):  # an HTML note's linked files: the pass in the path takes the place of the cookie
                return self._pass_file(path, head, query.get("thumb", [""])[0] == "1")

            cookies = self._authorised(query)
            if cookies is None:
                if path.startswith("/api/"):
                    return self._json(401, {"error": "not authorised"}, head=head)
                return self._send(401, UNAUTHORISED, "text/html; charset=utf-8", head=head)
            extra = cookies

            if path == "/api/voice/events":  # a stream, so it writes its own headers
                if head:
                    return self._send(200, b"", "text/event-stream; charset=utf-8", extra, head=True)
                return self._voice_events(extra)
            if path.startswith("/api/desk/"):  # the desktop's controls (desk.py): the Mac itself only
                if not self._local():
                    return self._json(403, {"error": LOCAL_ONLY}, head=head, headers=extra)
                if path == "/api/desk/events":  # a stream
                    if head:
                        return self._send(200, b"", "text/event-stream; charset=utf-8", extra, head=True)
                    return self._desk_events(extra)
                return self._desk("GET", path[len("/api/desk"):], url.query, None, head, extra)
            if path.startswith("/api/voice/web/") and path.endswith("/events"):  # a phone's page session (a stream)
                eid = path[len("/api/voice/web/"):-len("/events")]
                if head:
                    return self._send(200, b"", "text/event-stream; charset=utf-8", extra, head=True)
                return self._web_events(eid, extra)

            try:
                if path in ("/", "/index.html"):
                    return self._static("index.html", head, extra, no_cache=True)
                if path == "/manifest.webmanifest":
                    return self._manifest(head, extra)
                if path == "/sw.js":
                    return self._static("sw.js", head, extra, no_cache=True)
                if path in ("/ar", "/ar/tags") or path.startswith("/ar/t/"):
                    return self._ar_page(path, head, extra)
                if path.startswith("/api/ar/"):
                    status, result = ar_routes.shared.get(path[len("/api/ar"):], query)
                    return self._json(status, result, head, {**extra, "Cache-Control": "no-store"})
                if path == APK_ROUTE:
                    return self._apk(head, extra)
                if path == SHORTCUT_DOWNLOAD:
                    return self._shortcut_file(head, extra)
                if path.startswith("/static/"):
                    return self._static(path[len("/static/"):], head, extra)
                if path == "/api/list":
                    body = files.list_dir(query.get("path", [""])[0])
                    return self._json(200, body, head, extra)
                if path == "/api/tree":
                    return self._tree(head, extra, query.get("texts", [""])[0] != "0")
                if path == "/api/search":
                    return self._json(200, files.search(query.get("q", [""])[0]), head, extra)
                if path == "/api/backlinks":
                    return self._json(200, files.backlinks(query.get("path", [""])[0]), head, extra)
                if path == "/api/raw":
                    return self._raw(query.get("path", [""])[0], query.get("download", [""])[0] == "1",
                                     head, extra)
                if path == "/api/preview":
                    target = files.resolve(query.get("path", [""])[0])
                    if not target.is_file():
                        raise files.NotFound("not found")
                    with open(target, "rb") as f:
                        st, kind = os.fstat(f.fileno()), files.kind_of(target)
                        data = None if kind in files.MEDIA else f.read(previews.TEXT_MAX + 1)
                        return self._preview(target, f, st, kind, data, head, extra)
                if path == "/api/pass":
                    return self._pass_url(query.get("path", [""])[0], head, extra)
                if path.startswith("/api/agent-files"):
                    return self._agent_files(path[len("/api/agent-files"):], query, head, extra)
                if path == "/api/agents":
                    status, result = voice_control.agents(self._local())
                    return self._json(status, result, head, {**extra, "Cache-Control": "no-cache"})
                if path == "/api/agent":
                    directory = self._picked_dir(query)
                    if directory is None:
                        push.shared.seen(self.headers.get(DEVICE_HEADER), "agent")
                    return self._agent(head, extra, directory)
                if path == "/api/voice/status":
                    return self._json(200, voice_control.status(), head, extra)
                if path == "/api/voice/summary":
                    return self._json(200, summary.reader.get(), head, {**extra, "Cache-Control": "no-store"})
                if path == "/api/voice/speaking":
                    return self._json(200, voice_control.speaking(), head, extra)
                if path == "/api/voice/levels":
                    status, result = voice_control.levels()
                    return self._json(status, result, head, {**extra, "Cache-Control": "no-cache"})
                if path == "/api/voice/schedule":
                    status, result = voice_control.schedule()
                    return self._json(status, result, head, extra)
                if path == "/api/voice/prompt":
                    status, result = voice_control.prompt_info()
                    return self._json(status, result, head, extra)
                if path == "/api/voice/slash":  # on the Mac, what desk-prompt takes: also for the notes agent
                    directory = self._picked_dir(query)
                    status, result = voice_control.slash(directory or (str(files.NOTES_ROOT) if self._local() else None))
                    return self._json(status, result, head, {**extra, "Cache-Control": "no-cache"})
                if path == "/api/voice/push":
                    status, result = push.shared.info()
                    return self._json(status, result, head, {**extra, "Cache-Control": "no-store"})
                if path == "/api/voice/workers":
                    status, result = voice_control.workers(self._picked_dir(query))
                    return self._json(status, result, head, {**extra, "Cache-Control": "no-cache"})
                if path.startswith("/api/voice/workers/"):
                    wid = path[len("/api/voice/workers/"):]
                    status, result = voice_control.worker(wid, self._picked_dir(query))
                    if status == 200:
                        push.shared.seen(self.headers.get(DEVICE_HEADER), wid)
                    return self._json(status, result, head, {**extra, "Cache-Control": "no-cache"})
            except (files.Forbidden, PermissionError) as e:
                return self._json(403, {"error": str(e)}, head=head)
            except files.NotFound as e:
                return self._json(404, {"error": str(e)}, head=head)
            except OSError:
                return self._json(404, {"error": "not found"}, head=head)
            return self._json(404, {"error": "not found"}, head=head)

        # ---- routes ---------------------------------------------------------------------------------------

        def _static(self, rel, head, extra, no_cache=False):
            target = SHARED.get(rel) or (STATIC / rel).resolve()
            if rel not in SHARED and STATIC not in target.parents or not target.is_file():
                return self._json(404, {"error": "not found"}, head=head)
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype == "application/javascript":
                ctype += "; charset=utf-8"
            headers = dict(extra)
            # private: a proxy in front (Cloudflare, say) must not keep a copy, or a change to the app takes hours to show
            headers["Cache-Control"] = "private, no-cache" if no_cache else "private, max-age=3600"
            if rel.startswith("ar/"):
                headers["Content-Security-Policy"] = ar_page.CSP  # a worker has the one its script came with
            if rel == "sw.js":
                headers["Service-Worker-Allowed"] = "/"
            body = target.read_bytes()
            if rel == "index.html":
                body = _versioned(body)
            if rel == "index.html":
                site = _site()
                if site:  # so a link to the site by its address stays in the app, also on the Mac (agent-files.js, ownLink)
                    body = body.replace(b"<body", f'<body data-site="{site}"'.encode(), 1)
                if self._local():  # the app on the Mac itself: the picker of agents, no phone microphone (app.js)
                    body = body.replace(b"<body", b'<body class="on-mac"', 1)
            return self._send(200, body, ctype, headers, head)

        def _manifest(self, head, extra):
            manifest = {
                "name": "Dispatch",
                "short_name": "Dispatch",
                "description": "Dispatch: the notes folder, Claude Code sessions, and the voice controls.",
                "id": "/",
                "start_url": f"/?token={quote(token)}",
                "scope": "/",
                "display": "standalone",
                "orientation": "any",  # an iPhone that opens is wider than tall
                "background_color": "#121514",
                "theme_color": "#121514",
                "icons": [
                    {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
                    {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
                    {"src": "/static/icons/apple-touch-icon.png", "sizes": "180x180", "type": "image/png"},
                ],
            }
            headers = {**extra, "Cache-Control": "no-cache"}
            return self._send(200, json.dumps(manifest), "application/manifest+json", headers, head)

        def _apk(self, head, extra):
            """The Android assistant app's APK, as a download (one fixed file: nothing in the request picks a path)."""
            if not APK_PATH.is_file():
                return self._json(404, {"error": "not built yet (make android)"}, head=head)
            headers = {**extra, "Cache-Control": "private, no-cache",
                       "Content-Disposition": f"attachment; filename=\"{APK_PATH.name}\""}
            return self._send(200, APK_PATH.read_bytes(), "application/vnd.android.package-archive", headers, head)

        def _shortcut_file(self, head, extra):
            """The iPhone Shortcut, as a download: one fixed file, as the APK."""
            if not SHORTCUT_PATH.is_file():
                return self._json(404, {"error": "not built yet (make shortcut)"}, head=head)
            headers = {**extra, "Cache-Control": "private, no-cache",
                       "Content-Disposition": "attachment; filename=\"Dispatch.shortcut\""}
            return self._send(200, SHORTCUT_PATH.read_bytes(), "application/octet-stream", headers, head)

        def _unchanged(self, etag):
            """True when the request's If-None-Match has this ETag. A proxy that compresses the answer (Cloudflare) makes
            the ETag weak (W/"..."), and the page sends it back so."""
            given = (self.headers.get("If-None-Match") or "").split(",")
            return etag in [g.strip().removeprefix("W/") for g in given]

        def _tree(self, head, extra, texts=True):
            """The whole folder for the page to keep. The listings have each file's time and size, so the ETag is theirs
            and the notes are read only when something changed."""
            found = files.tree()
            etag = '"' + hashlib.sha1(json.dumps(found, sort_keys=True).encode()).hexdigest()[:20] + ('"' if texts else '-l"')
            headers = {**extra, "ETag": etag, "Cache-Control": "private, no-cache"}
            if self._unchanged(etag):
                return self._send(304, b"", headers=headers, head=head)
            return self._json(200, {**found, "texts": files.tree_texts(found["folders"]) if texts else {}}, head, headers)

        def _raw(self, rel, download, head, extra):
            target = files.resolve(rel)
            if not target.is_file():
                return self._json(404, {"error": "not found"}, head=head)
            return self._file(target, head, extra, download)

        def _preview(self, path, f, st, kind, data, head, extra):
            """What a file's card shows (previews.py), of a file the caller has opened and checked: data is its bytes, None for a
            picture, a PDF and such. A kind with nothing to show, and one too large, is a 404: the card keeps its icon."""
            etag = '"p-' + "-".join(f"{n:x}" for n in previews.mark(st)) + '"'
            headers = {**extra, "Cache-Control": "private, no-cache", "ETag": etag, "Cross-Origin-Resource-Policy": "same-origin",
                       "Content-Security-Policy": CSP_AGENT_FILE}
            if kind in ("image", "pdf"):
                if self._unchanged(etag):
                    return self._send(304, b"", headers=headers, head=head)
                if path.suffix.lower() == ".svg":
                    made, ctype = f.read() if st.st_size <= previews.SVG_MAX else None, "image/svg+xml"
                else:
                    size = files.picture_size(path, st) if kind == "image" else None
                    made, ctype = previews.still(str(path), f, st, size), "image/jpeg"
                if made:
                    return self._send(200, made, ctype, headers, head)
            elif data is not None and len(data) <= previews.TEXT_MAX and kind in ("markdown", "text", "html"):
                found = thumbs.of(str(path), lambda: data) if kind == "html" else {"text": previews.start(data)}
                return self._json(200, found, head, headers)
            raise files.NotFound("no preview")

        def _file(self, target, head, extra, download):
            """One file as stored, with the headers for its kind: the CSP, the disposition and the length."""
            kind = files.kind_of(target)
            ctype = files.content_type(target, kind)
            headers = dict(extra)
            headers["Cache-Control"] = "no-cache"
            headers["Content-Security-Policy"] = CSP_HTML if kind == "html" else CSP_OTHER
            disposition = "attachment" if download or kind in ("binary", "model") else "inline"  # no browser shows a model by itself
            headers["Content-Disposition"] = f"{disposition}; filename*=UTF-8''{quote(target.name)}"
            with open(target, "rb") as f:
                return self._stream(f, os.fstat(f.fileno()), ctype, headers, head)

        def _stream(self, f, st, ctype, headers, head):
            """An open file: all of it, or the range asked for (a player's, to begin or to skip). A picture opened again is
            asked for each time (no-cache), and answered with a 304 while the file is the same."""
            size = st.st_size
            etag = f'"{st.st_mtime_ns:x}-{size:x}"'
            headers = {**headers, "ETag": etag, "Accept-Ranges": "bytes"}
            if self._unchanged(etag):
                return self._send(304, b"", ctype, headers, head)
            status, start, end = 200, 0, size - 1
            asked = RANGE.match(self.headers.get("Range") or "")
            if asked and any(asked.groups()) and self.headers.get("If-Range", etag) == etag:
                a, b = asked.groups()
                start, end = (int(a), min(int(b or size), size - 1)) if a else (max(0, size - int(b)), size - 1)
                if start > end:
                    return self._send(416, b"", ctype, {**headers, "Content-Range": f"bytes */{size}"}, head)
                status, headers["Content-Range"] = 206, f"bytes {start}-{end}/{size}"
            left = end - start + 1
            self.send_response(status)
            for k, v in {**BASE_HEADERS, "Content-Type": ctype, "Content-Length": str(left), **headers}.items():
                self.send_header(k, v)
            self.end_headers()
            if head:
                return None
            f.seek(start)
            while left > 0:
                part = f.read(min(CHUNK, left))
                if not part:  # it was cut short meanwhile: the browser sees that it didn't get all of it
                    self.close_connection = True
                    break
                self.wfile.write(part)
                left -= len(part)
            return None

        def _agent_files(self, what, query, head, extra):
            """/api/agent-files...: the files the agents work on (agent_files.py), which decides what is on the list. The
            notes agent's list, or from the Mac itself that of another agent Dispatch knows."""
            directory = self._picked_dir(query)
            if directory is not None:
                directory = claude_options.real(directory)
                if not any(a["directory"] == directory for a in voice_control.agents(True)[1]["agents"]):
                    raise files.Forbidden("no such agent")
            outside = self._local() or places.agent_files_everywhere()
            headers = {**extra, "Cache-Control": "no-store"}
            if what == "":
                return self._json(200, agent_files.listing(directory, outside), head, headers)
            if what == "/links":
                worker = query.get("worker", [""])[0]
                sid = None if worker else voice_control.agent(directory)[0]
                found = agent_files.links(sid, worker, directory, outside) if worker or sid else {"links": {}}
                return self._json(200, found, head, headers)
            path = query.get("path", [""])[0]
            if what == "/thumb":
                if "note" in query:
                    url, _ = self._pass_for(query["note"][0])
                    return self._send(302, b"", headers={**headers, "Location": f"{url}?thumb=1"}, head=head)
                return self._send(200, agent_files.thumb(path, directory, outside), "text/html; charset=utf-8",
                                  {**headers, **thumbs.HEADERS[False], "Cross-Origin-Resource-Policy": "same-origin"}, head)
            if what == "/preview":
                entry = agent_files.find(path, directory, outside)
                if agent_files.asks_first(entry["real"]):  # it loads by itself, and macOS would ask about it
                    raise agent_files.Refused("private")
                if entry["kind"] not in files.MEDIA and entry["size"] > previews.TEXT_MAX:
                    raise agent_files.Refused("large")
                f, st, kind, data = agent_files.open_file(entry["real"])
                with f:
                    return self._preview(Path(entry["real"]), f, st, kind, data, head, extra)
            if what not in ("/info", "/raw"):
                return self._json(404, {"error": "not found"}, head=head)
            entry, f, st, kind, data = agent_files.opened(path, directory, outside)
            with f:
                if what == "/info":
                    return self._json(200, {**agent_files.public(entry), "kind": kind, "size": st.st_size, "mtime": st.st_mtime},
                                      head, headers)
                ctype = files.content_type(Path(entry["real"]), kind)
                headers = {**extra, "Cache-Control": "private, no-cache", "Cross-Origin-Resource-Policy": "same-origin",
                           "Content-Security-Policy": {"html": CSP_HTML, "pdf": CSP_OTHER}.get(kind, CSP_AGENT_FILE)}
                disposition = "attachment" if query.get("download", [""])[0] == "1" or kind == "model" else "inline"
                headers["Content-Disposition"] = f"{disposition}; filename*=UTF-8''{quote(entry['name'])}"
                if data is None:
                    return self._stream(f, st, ctype, headers, head)
                return self._send(200, data, ctype, headers, head)  # the very bytes that were looked at

        def _pass_url(self, rel, head, extra):
            """The URL of one HTML note under a pass for its folder, and the time the pass runs out."""
            url, expires = self._pass_for(rel)
            return self._json(200, {"url": url, "expires": expires}, head, extra)

        def _pass_for(self, rel):
            target = files.resolve(rel)
            if not target.is_file() or files.kind_of(target) != "html":
                raise files.NotFound("not found")
            segment, expires = passes.make(token, files.rel_of(target.parent))
            return f"/n/{segment}/{quote(files.rel_of(target))}", expires

        def _pass_file(self, raw, head, thumb=False):
            """/n/<pass>/<path>: a file in the folder the pass names. The pass is the only credential, so nothing else
            is looked at. The path is decoded only after the pass is split off, so an encoded slash can't move it."""
            parts = raw.split("/", 3)  # "", "n", <pass>, <path>
            if len(parts) < 4 or not parts[3]:
                return self._json(404, {"error": "not found"}, head=head)
            try:
                scope = files.resolve(passes.check(parts[2], token))
                target = files.resolve(unquote(parts[3]))
                if target != scope and scope not in target.parents:
                    raise files.Forbidden("outside the note's folder")
            except passes.Expired:
                notice = NOTICE.format("This link has expired. Reopen the note from Dispatch to see it.")
                return self._send(410, notice, "text/html; charset=utf-8", {"Content-Security-Policy": CSP_HTML}, head)
            except (passes.Invalid, files.Forbidden):
                notice = NOTICE.format("This link is not allowed.")
                return self._send(403, notice, "text/html; charset=utf-8", {"Content-Security-Policy": CSP_HTML}, head)
            except OSError:
                return self._json(404, {"error": "not found"}, head=head)
            if not target.is_file():
                return self._json(404, {"error": "not found"}, head=head)
            if thumb and files.kind_of(target) == "html":
                if target.stat().st_size > thumbs.MAX:
                    return self._json(403, {"error": agent_files.WHY["large"]}, head=head)
                return self._send(200, thumbs.still(target.read_bytes(), own=True), "text/html; charset=utf-8",
                                  {**thumbs.HEADERS[True], "Cache-Control": "no-store"}, head)
            extra = {"Access-Control-Allow-Origin": "*"} if target.suffix.lower() in FONT_EXT else {}
            return self._file(target, head, extra, download=False)

        def _voice_events(self, extra):
            """Server-sent events: Dispatch's transcription (what is being dictated), and nothing else from it.
            Ends when Dispatch's stream does (the browser reconnects), after an {"event": "offline"}."""
            self.send_response(200)
            for k, v in BASE_HEADERS.items():
                self.send_header(k, v)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.close_connection = True
            try:
                for ev in voice_control.transcripts():
                    chunk = ": keepalive\n\n" if ev is None else f"data: {json.dumps(ev)}\n\n"
                    self.wfile.write(chunk.encode("utf-8"))
                    self.wfile.flush()
            except OSError:
                pass  # the viewer went away

        def _web_events(self, eid, extra):
            """Server-sent events: a phone's page session, relayed line by line from Dispatch (web.py). When the voice
            agent refuses the stream (no such endpoint, or it is muted), or doesn't answer, that answer is sent instead of a
            stream, with the status it gave. Closing the connection ends the session on Dispatch's side."""
            try:
                upstream = voice_control.web_open(eid)
            except urllib.error.HTTPError as e:
                try:
                    body = json.loads(e.read() or b"{}")
                except ValueError:
                    body = {"error": f"HTTP {e.code}"}
                return self._json(e.code, body, headers=extra)
            except ValueError:
                return self._json(404, {"error": "not found"}, headers=extra)
            except OSError:
                return self._json(503, {"error": "Dispatch is not answering"}, headers=extra)
            self.send_response(200)
            for k, v in BASE_HEADERS.items():
                self.send_header(k, v)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.close_connection = True
            try:
                with upstream:
                    for line in upstream:  # the service's lines as they are: its keepalives, and each event's data
                        self.wfile.write(line)
                        self.wfile.flush()
            except OSError:
                pass  # the page went away, or Dispatch's stream ended: the session is over either way

        def _desk(self, method, service_path, query, body, head, extra):
            """/api/desk/<service path>: relayed to the service when desk.py allows it, its answer passed back as it
            is. The caller has checked the token and that the request is from the Mac (and the header, for a write)."""
            if not desk.allowed(method, service_path):
                return self._json(404, {"error": "not found"}, head=head, headers=extra)
            try:
                status, ctype, data = desk.call(method, service_path, desk.query_without_token(query), body)
            except OSError:
                return self._json(503, {"error": "Dispatch is not answering"}, head=head, headers=extra)
            return self._send(status, data, ctype, {**extra, "Cache-Control": "no-store"}, head)

        def _desk_events(self, extra):
            """Server-sent events: the service's whole event stream (desk.events), for the desktop's tabs; relayed line
            by line until either side goes away (the page's EventSource reconnects)."""
            try:
                upstream = desk.events()
            except OSError:
                return self._json(503, {"error": "Dispatch is not answering"}, headers=extra)
            self.send_response(200)
            for k, v in BASE_HEADERS.items():
                self.send_header(k, v)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.close_connection = True
            try:
                with upstream:
                    for line in upstream:
                        self.wfile.write(line)
                        self.wfile.flush()
            except OSError:
                pass

        def _desk_write(self, method):
            """POST or DELETE /api/desk/<service path>: the token, the Mac itself and the header, then desk.py's list."""
            url = urlsplit(self.path)
            query = parse_qs(url.query, keep_blank_values=True)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._json(400, {"error": "bad Content-Length"})
            if length > desk.BODY_LIMIT:
                self.close_connection = True
                return self._json(413, {"error": "too large"})
            raw = self.rfile.read(length) if length > 0 else b""
            cookies = self._authorised(query)
            if cookies is None:
                return self._json(401, {"error": "not authorised"})
            if self.headers.get(CONTROL_HEADER) != "1":
                return self._json(403, {"error": f"{CONTROL_HEADER}: 1 header required"}, headers=cookies)
            if not self._local():
                return self._json(403, {"error": LOCAL_ONLY}, headers=cookies)
            service_path = url.path[len("/api/desk"):]
            log.info("desk: %s %s", method, service_path[:80])
            return self._desk(method, service_path, url.query, raw if method == "POST" else None, False, cookies)

        def _ar_page(self, path, head, extra):
            tag = path[len("/ar/t/"):] if path.startswith("/ar/t/") else ""
            if tag and not ar_store.ID.fullmatch(tag) or path == "/ar/t/":
                return self._json(404, {"error": "not found"}, head=head)
            body = ar_page.sheet() if path == "/ar/tags" else ar_page.camera("owner", ar_store.shared.bases(), tag)
            return self._send(200, body, "text/html; charset=utf-8",
                              {**extra, "Cache-Control": "private, no-cache", "Content-Security-Policy": ar_page.CSP}, head)

        def _ar_post(self):
            """POST /api/ar/<path>: the token and the header, checked before the body is read."""
            url = urlsplit(self.path)
            path = url.path[len("/api/ar"):]
            cookies = self._authorised(parse_qs(url.query, keep_blank_values=True))
            length = self.headers.get("Content-Length") or ""
            refused = (401, "not authorised") if cookies is None else \
                (403, f"{CONTROL_HEADER}: 1 header required") if self.headers.get(CONTROL_HEADER) != "1" else \
                (411, "Content-Length required") if not (length.isascii() and length.isdigit()) else \
                (413, "too large") if int(length) > ar_routes.BODY else None
            if refused:
                self.close_connection = True  # its body isn't read
                return self._json(refused[0], {"error": refused[1]}, headers=cookies)
            status, result = ar_routes.shared.post(path, self.rfile.read(int(length)), self.client_address[0])
            return self._json(status, result, headers={**cookies, "Cache-Control": "no-store"})

        def _web_post(self, rest, raw, query, cookies):
            """POST /api/voice/web/<id>/audio (the page's microphone, with ?session=) or /control (its talk button and
            listening): relayed to Dispatch, which checks the session (voice_control.py)."""
            eid, _, action = rest.partition("/")
            if action == "audio":
                status, result = voice_control.web_audio(eid, query.get("session", [""])[0], raw)
            elif action == "control":
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    return self._json(400, {"error": "expected JSON"}, headers=cookies)
                status, result = voice_control.web_control(eid, body)
            else:
                return self._json(404, {"error": "not found"}, headers=cookies)
            return self._json(status, result, headers=cookies)

        def _agent(self, head, extra, directory=None):
            """An agent's current session: the notes agent's, or (from the Mac only, _picked_dir) the agent in
            directory. Dispatch says which session that is and whether it's busy; its transcript is read here. Nothing
            in the request picks a session. commands: the session commands said to this session."""
            sid, busy, reason = voice_control.agent(directory)
            found = agent_view.current(sid, directory) if sid else None
            commands = voice_control.commands(directory)
            fresh = next((c for c in reversed(commands) if c["state"] == "done" and c["command"] in ("clear", "new")), None)
            if fresh and fresh["session"] and fresh["session"] != sid and fresh["at"] > (found and found[1]["active"] or 0):
                sid, found, reason = fresh["session"], None, None  # a new session: it has no transcript before its first prompt
            commands = [c for c in commands if c["session"] in (None, sid)]
            asked = {k: v for k, v in voice_control.asks(directory).items() if v}  # asks, and the prompts held until they're answered
            if found is None:
                body = {"session": sid if commands else None, "busy": False, "reason": reason, "title": None, "turns": [],
                        "subagents": [], **({"commands": commands} if commands else {}), **asked}
                return self._json(200, body, head, {**extra, "Cache-Control": "no-cache"})
            etag, body = found
            use = agent_view.context(sid, directory)
            if use:  # the window's size is Claude Code's own figure, once it is known (the page shows tokens until then)
                use = body["context"] = {**use, **(claude_info.windows.get(claude_options.folder(directory or str(files.NOTES_ROOT)), use["model"]) or {})}
            mark = "-" + hashlib.sha1(json.dumps([commands, use, asked]).encode()).hexdigest()[:8] if commands or use or asked else ""
            etag = etag[:-1] + ("-busy" if busy else "") + mark + '"'
            body.update(busy=busy, **({"commands": commands} if commands else {}), **asked)
            headers = {**extra, "ETag": etag, "Cache-Control": "no-cache"}
            if self._unchanged(etag):
                return self._send(304, b"", headers=headers, head=head)
            return self._json(200, body, head, headers)

        # ---- verbs ----------------------------------------------------------------------------------------

        def do_GET(self):
            self._dispatch(head=False)

        def do_HEAD(self):
            self._dispatch(head=True)

        def _refuse(self):
            self._json(405, {"error": "read-only"})

        def do_POST(self):
            path = urlsplit(self.path).path
            if path == SHORTCUT_ROUTE:
                return self._shortcut()
            if path.startswith("/api/desk/"):
                return self._desk_write("POST")
            if path.startswith("/api/ar/"):
                return self._ar_post()
            self._control()

        def do_DELETE(self):
            if urlsplit(self.path).path.startswith("/api/desk/"):
                return self._desk_write("DELETE")
            self.close_connection = True
            self._refuse()

        def _shortcut(self):
            """POST /api/voice/shortcut: an iPhone Shortcut's recording -> the notes agent's reply, as text/plain
            (Markdown). The token comes as Authorization: Bearer, checked before the body is read; the cookie and
            ?token= don't count here, so a page elsewhere can't make the browser send one (and no X-Notes-Viewer is
            needed: a cross-site request can't set Authorization without a CORS preflight, which is never answered)."""
            started = time.monotonic()
            scheme, _, given = (self.headers.get("Authorization") or "").partition(" ")
            if scheme.lower() != "bearer" or not auth.matches(given.strip(), token):
                self.close_connection = True
                return self._send(401, "Not authorised: send Authorization: Bearer <token>.\n",
                                  headers={"WWW-Authenticate": "Bearer"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self.close_connection = True
                return self._send(400, "Bad Content-Length.\n")
            if length > shortcut.BODY_LIMIT:
                self.close_connection = True
                return self._send(413, "The recording is too large.\n")
            if length <= 0:
                return self._send(400, "No recording was sent.\n")
            raw = self.rfile.read(length)
            wait = shortcut.wait_for(parse_qs(urlsplit(self.path).query))
            heard = reply = ""
            try:
                limiter.take()
                try:
                    pcm = shortcut.decode(raw)
                    heard, reply = shortcut.ask(pcm, wait=wait)
                finally:
                    limiter.done()
                status, text = 202 if heard and not wait else 200, reply
            except shortcut.Refused as e:
                status, text = e.status, str(e)
            log.info("shortcut from %s: %s bytes, wait %.0f, %.0f s -> %s, heard %s characters, replied %s",
                     self.client_address[0], length, wait, time.monotonic() - started, status, len(heard), len(reply))
            return self._send(status, text.rstrip() + "\n", "text/plain; charset=utf-8",
                              {"Cache-Control": "no-store"})

        def _control(self):
            """POST /api/voice/...: the voice controls. Any other POST is refused."""
            url = urlsplit(self.path)
            query = parse_qs(url.query, keep_blank_values=True)
            path = url.path
            if not path.startswith("/api/voice/"):
                self.close_connection = True  # the body is not read, so the connection can't be reused
                return self._refuse()
            rest = path[len("/api/voice/"):]
            web = rest.startswith("web/")  # a phone's page: its audio is binary (not JSON), so it has its own limit
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._json(400, {"error": "bad Content-Length"})
            tell = rest.startswith("workers/") and rest.endswith("/tell")  # a follow-up: as long as a typed prompt
            limit = WEB_AUDIO_LIMIT if rest.endswith("/audio") and web else \
                PROMPT_BODY_LIMIT if rest in ("prompt", "desk-prompt") or tell or rest.startswith("asks/") else \
                screen_log.BODY_LIMIT if rest == "screens" else CONTROL_BODY_LIMIT
            if length > limit:
                self.close_connection = True
                return self._json(413, {"error": "too large"})
            raw = self.rfile.read(length) if length > 0 else b""

            cookies = self._authorised(query)
            if cookies is None:
                return self._json(401, {"error": "not authorised"})
            if self.headers.get(CONTROL_HEADER) != "1":
                return self._json(403, {"error": f"{CONTROL_HEADER}: 1 header required"})
            if web:
                return self._web_post(rest[len("web/"):], raw, query, cookies)
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._json(400, {"error": "expected JSON"}, headers=cookies)

            if rest == "screen":  # what a phone says about its screen, one tap on the Voice page: numbers only, to the log
                given = body if isinstance(body, dict) else {}
                numbers = {k: given[k] for k in screen_log.NUMBERS if screen_log.is_number(given.get(k))}
                if not numbers:
                    return self._json(400, {"error": "no numbers"}, headers=cookies)
                log.info("screen numbers: %s", json.dumps(numbers))
                return self._json(200, {"ok": True}, headers=cookies)
            if rest == "screens":  # its screen at each transition (static/screen-log.js), to the screen log
                entries = screen_log.check(body)
                if entries is None:
                    return self._json(400, {"error": "not screen entries"}, headers=cookies)
                if not screens.allowed():
                    return self._json(429, {"error": "too many"}, headers=cookies)
                screens.write(entries)
                return self._json(200, {"ok": True}, headers=cookies)
            if rest == "push/send":
                if not self._local():
                    return self._json(403, {"error": LOCAL_ONLY}, headers=cookies)
                status, result = push.shared.send(body)
                return self._json(status, result, headers=cookies)
            if rest.startswith("push/"):
                status, result = push.shared.control(rest[len("push/"):], body, self.headers.get("User-Agent"))
                return self._json(status, result, headers=cookies)
            if rest.startswith("service/"):
                action = rest[len("service/"):]
                if action not in voice_control.ACTIONS:
                    return self._json(404, {"error": "not found"}, headers=cookies)
                log.info("Dispatch: %s requested from %s", action, self.client_address[0])
                result = voice_control.service_action(action)
                log.info("Dispatch: %s %s (%s)", action, "done" if result["ok"] else "failed", result["output"])
                return self._json(200 if result["ok"] else 500, result, headers=cookies)
            if rest == "site":
                log.info("the companion site: switched off from %s", self.client_address[0])
                status, result = voice_control.site_off(body)
                return self._json(status, result, headers=cookies)
            if rest == "speaking":
                status, result = voice_control.speaking_change(body)
                log.info("speaking output from %s: %s -> %s", self.client_address[0], json.dumps(body)[:80], status)
                return self._json(status, result, headers=cookies)
            if rest == "prompt":
                status, result = voice_control.prompt_send(body)
                text = body.get("text") if isinstance(body, dict) else None
                log.info("typed prompt from %s: %s characters -> %s", self.client_address[0],
                         len(text) if isinstance(text, str) else "?", status)
                return self._json(status, result, headers=cookies)
            if rest == "send-heard":  # the text box's Send, while it shows what another endpoint hears
                try:
                    directory = self._picked_dir(query)
                except PermissionError as e:
                    return self._json(403, {"error": str(e)}, headers=cookies)
                status, result = voice_control.send_heard(body, directory)
                log.info("send what was heard, from %s: %s -> %s %s", self.client_address[0], json.dumps(body)[:80], status,
                         result.get("outcome") or result.get("error"))
                return self._json(status, result, headers=cookies)
            if rest == "desk-prompt":  # typed on the Mac, to any agent, as Dispatch's own page did
                if not self._local():
                    return self._json(403, {"error": LOCAL_ONLY}, headers=cookies)
                status, result = voice_control.desk_prompt(body)
                text = body.get("text") if isinstance(body, dict) else None
                log.info("typed prompt on the Mac: %s characters -> %s", len(text) if isinstance(text, str) else "?",
                         status)
                return self._json(status, result, headers=cookies)
            if rest.startswith("asks/"):
                aid = rest[len("asks/"):]
                try:
                    directory = self._picked_dir(query)
                except PermissionError as e:
                    return self._json(403, {"error": str(e)}, headers=cookies)
                status, result = voice_control.ask_answer(aid, body, self._local(), directory)
                log.info("answer from %s to question %s -> %s", self.client_address[0], aid[:16], status)
                return self._json(status, result, headers=cookies)
            if tell:
                wid = rest[len("workers/"):-len("/tell")]
                try:
                    directory = self._picked_dir(query)
                except PermissionError as e:
                    return self._json(403, {"error": str(e)}, headers=cookies)
                status, result = voice_control.worker_tell(wid, body, directory)
                text = body.get("text") if isinstance(body, dict) else None
                log.info("worker follow-up from %s to %s: %s characters -> %s", self.client_address[0], wid[:40],
                         len(text) if isinstance(text, str) else "?", status)
                return self._json(status, result, headers=cookies)
            if rest.startswith("workers/") and rest.endswith("/dismiss"):
                if body != {}:
                    return self._json(400, {"error": "expected {}"}, headers=cookies)
                wid = rest[len("workers/"):-len("/dismiss")]
                try:
                    directory = self._picked_dir(query)
                except PermissionError as e:
                    return self._json(403, {"error": str(e)}, headers=cookies)
                status, result = voice_control.worker_dismiss(wid, directory)
                log.info("worker dismissed from %s: %s -> %s", self.client_address[0], wid[:40], status)
                return self._json(status, result, headers=cookies)
            if rest == "schedule/cancel":
                status, result = voice_control.schedule_cancel(body)
                log.info("schedule cancel %s -> %s", json.dumps(body)[:80], status)
                return self._json(status, result, headers=cookies)
            if rest.startswith("endpoints/"):
                eid = rest[len("endpoints/"):]
                status, result = voice_control.endpoint_change(eid, body)
                log.info("voice endpoint %s: %s -> %s", eid, json.dumps(body), status)
                return self._json(status, result, headers=cookies)
            return self._json(404, {"error": "not found"}, headers=cookies)

        do_PUT = do_PATCH = do_OPTIONS = _refuse

    return Handler


UNAUTHORISED = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dispatch</title><body style="font-family:-apple-system,sans-serif;padding:24px;line-height:1.4">
<h2>Not authorised</h2><p>Open the link that includes <code>?token=</code> once on this device. It is printed by
<code>make notes-url</code> in the dispatch project.</p></body>"""



def _site():
    """The site's public address (a plain https origin, so nothing in it needs escaping), or ""."""
    try:
        return places.site()
    except ValueError:  # an edit by hand
        return ""


def _versioned(html):
    """index.html with ?v=<the file's modification time> on each /static/ file it loads (or names, for later: data-...), so a changed file has a new URL
    that no cache (the browser's, the service worker's, Cloudflare's) has seen yet."""
    def stamp(m):
        f = SHARED.get(m.group(2)) or STATIC / m.group(2)
        return f'{m.group(1)}/static/{m.group(2)}?v={int(f.stat().st_mtime)}"' if f.is_file() else m.group(0)
    return re.sub(r'((?:src|href|data-[a-z]+)=")/static/([^"?]+)"', stamp, html.decode()).encode()

class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    tls = False

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):  # the browser went away in the middle: nothing is wrong
            super().handle_error(request, client_address)


def build(host: str, port: int, token: str, cert=None, key=None) -> Server:
    server = Server((host, port), make_handler(token))
    if cert and key:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        server.tls = True
    return server
