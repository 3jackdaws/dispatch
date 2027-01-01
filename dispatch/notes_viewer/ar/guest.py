"""The guest site: the camera page for phones on the home network, with no sign-in. A listener of its own, on its own port and over https with
its own certificate. It is not the companion site: port 8890 is reached from the internet through a proxy on the home network, so there an
address says nothing about who is asking. Nothing may proxy to this port.

Every request, in this order:
  the address   on a home subnet, and not on the refuse list (the proxy's own machine): else the connection is closed before TLS. This Mac's
                own proxies come from 127.0.0.1, which is on no home subnet
  the switch    the guest site and the companion site must both be on
  forwarding    a request with a proxy's header is refused, whatever it says
  the Host      only the guest site's own name (so a page elsewhere whose name points here is refused)
  the rate      LIMITS, by address

and then only these, with everything else a 404:
  GET  /t/<id>          the page
  GET  /static/<file>   the page's files (page.GUEST_FILES)
  GET  /api/state?t=<id>,<id>   those codes' panels as a guest sees them; null for a code there isn't, one that is off and one that is hidden
  POST /api/act         {tag, item, action, value?}, with the site's own Origin and a JSON body

No cookie is set or read. Actions are logged in LOG_PATH.

It listens on the one address of this Mac that its name points at ("bind"). macOS keeps the ports under 1024 of a single address for root, so
the port is 8443 and is in the codes. The certificate's renewal command ("renew") runs once a day, whether the guest site is on or not.
"""
import collections
import datetime
import ipaddress
import json
import logging
import logging.handlers
import os
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from ... import places
from . import page, panels, store

LOG_PATH = os.path.expanduser("~/Library/Logs/dispatch-guest.log")
FORWARDING = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Forwarded-Server", "X-Real-Ip", "Cf-Connecting-Ip",
              "Cf-Ray", "True-Client-Ip", "Via", "X-Original-Host", "X-Original-Url")
LIMITS = {"any": (240, 60), "act": (100, 60), "miss": (40, 60)}  # requests, in so many seconds, of one address
BODY = 1024  # bytes: an action. There is no other body, so no picture fits
CODES = 12  # codes in one question
AT_ONCE = 40  # connections
SOON = 14  # days left on the certificate when the owner is warned
RENEW_EVERY, RENEW_LONGEST = 24 * 3600, 15 * 60  # seconds
TIMEOUT = 15  # seconds a connection may be idle, or a handshake take
HEADERS = {
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY", "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(self), microphone=(), geolocation=()", "Content-Security-Policy": page.CSP,
}

log = logging.getLogger("notes_viewer")
acts = logging.getLogger("notes_viewer_guest")


def setup_log(path=LOG_PATH):
    """A line of JSON for each action asked for: when, from which address, the code, the panel, the action, and what came of it."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    acts.setLevel(logging.INFO)
    acts.handlers[:] = [handler]
    acts.propagate = False


class Rates:
    def __init__(self, limits=None):
        self.limits, self.hits, self.lock = limits or LIMITS, {}, threading.Lock()

    def over(self, address, kind, add=True):
        """True when the address has had its share. add: count this one."""
        most, span = self.limits[kind]
        now = time.monotonic()
        with self.lock:
            if len(self.hits) > 2000:
                self.hits = {k: v for k, v in self.hits.items() if v and now - v[-1] < 120}
            hits = self.hits.setdefault((address, kind), collections.deque())
            while hits and now - hits[0] > span:
                hits.popleft()
            if len(hits) >= most:
                return True
            if add:
                hits.append(now)
            return False


def admitted(address, g):
    """Whether a client at this address may connect."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in n for n in g["subnets"]) and not any(ip in n for n in g["refuse"])


def make_handler(settings, shown):
    rates = Rates()

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "guest", ""
        protocol_version = "HTTP/1.1"
        timeout = TIMEOUT

        def log_message(self, *_):
            pass  # only the actions are logged

        def _send(self, status, body=b"", ctype="text/plain; charset=utf-8", headers=None):
            if isinstance(body, str):
                body = body.encode()
            if status >= 400:
                self.close_connection = True  # a body it has isn't read
            self.send_response(status)
            for k, v in {**HEADERS, "Content-Type": ctype, "Content-Length": str(len(body)), **(headers or {})}.items():
                self.send_header(k, v)
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status, obj):
            self._send(status, json.dumps(obj), "application/json; charset=utf-8")

        def parse_request(self):
            """Every request, whatever its method, is checked here before its method's handler."""
            if not super().parse_request():
                return False
            g = settings.guest()
            self.names = [store.authority(g), *g["old_hosts"]]
            refused = (403, "not here") if not admitted(self.client_address[0], g) else \
                (503, "The guest site is switched off.") if not (g["on"] and g["host"] and places.site_on()) else \
                (403, "not through a proxy") if any(self.headers.get(h) is not None for h in FORWARDING) else \
                (421, "not this site") if len(self.headers.get_all("Host") or []) != 1 or self.headers["Host"].strip().lower() not in self.names else \
                (429, "Too many requests. Wait a minute.") if rates.over(self.client_address[0], "any") else None
            if refused:
                self._send(*refused)
            return refused is None

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path.startswith("/t/"):
                tag = url.path[3:]
                if not store.ID.fullmatch(tag):
                    return self._send(404, "There is nothing here.")
                return self._send(200, page.camera("guest", settings.bases(), tag), "text/html; charset=utf-8")
            if url.path.startswith("/static/") and url.path[8:] in page.GUEST_FILES:
                name = url.path[8:]
                return self._send(200, (page.STATIC / name).read_bytes(), page.GUEST_FILES[name], {"Cache-Control": "private, max-age=3600"})
            if url.path == "/api/state":
                return self._state(parse_qs(url.query).get("t", [""])[0].split(","))
            return self._send(404, "There is nothing here.")

        def _state(self, codes):
            codes = [c for c in dict.fromkeys(codes) if store.ID.fullmatch(c)][:CODES]
            out = {}
            for c in codes:
                if rates.over(self.client_address[0], "miss", add=False):
                    return self._json(429, {"error": "Too many requests. Wait a minute."})
                try:
                    out[c] = shown.view("guest", c)
                except panels.Refused:
                    out[c] = None
                    rates.over(self.client_address[0], "miss")
            return self._json(200, {"tags": out})

        def do_POST(self):
            address = self.client_address[0]
            if urlsplit(self.path).path != "/api/act":
                return self._send(404, "There is nothing here.")
            if (self.headers.get("Origin") or "") != f"https://{self.headers['Host'].strip().lower()}" or \
                    self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
                self._note({}, address, "wrong origin")
                return self._json(403, {"error": "Not from this page."})
            if (self.headers.get("Content-Type") or "").partition(";")[0].strip().lower() != "application/json":
                return self._json(415, {"error": "expected JSON"})
            length = self.headers.get("Content-Length") or ""
            if not (length.isascii() and length.isdigit()) or self.headers.get("Transfer-Encoding"):
                return self._json(411, {"error": "Content-Length required"})
            if int(length) > BODY:
                return self._json(413, {"error": "too large"})
            try:
                body = json.loads(self.rfile.read(int(length)))
            except ValueError:
                body = None
            if not isinstance(body, dict) or set(body) - {"tag", "item", "action", "value"}:
                return self._json(400, {"error": "expected an action"})
            if rates.over(address, "act") or rates.over(address, "miss", add=False):
                self._note(body, address, "too many")
                return self._json(429, {"error": "That’s a lot of taps. Wait a minute."})
            if body.get("action") in (*store.LOCKING, "open"):  # never here, whatever the settings say
                self._note(body, address, "refused: a lock")
                return self._json(403, {"error": "That isn’t allowed here."})
            try:
                pid, entity = shown.act("guest", body.get("tag"), body.get("item"), body.get("action"), body.get("value"))
            except panels.Refused as e:
                if e.status == 404:
                    rates.over(address, "miss")
                self._note(body, address, f"refused: {e}")
                return self._json(e.status, {"error": str(e)})
            self._note(body, address, "done", panel=pid, entity=entity)
            return self._json(200, {"ok": True})

        @staticmethod
        def _note(body, address, result, **more):
            said = {k: str(body[k])[:16] for k in ("tag", "action", "value") if body.get(k) is not None}
            acts.info(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "client": address, **said, **more, "result": result}, ensure_ascii=False))

        def _refuse(self):
            self._send(405, "Not allowed.", headers={"Allow": "GET, POST"})

        do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _refuse

    return Handler


class Certificate:
    """The TLS side, from the certificate's files. Read again when they change (a renewal), and a pair that doesn't fit is left for the last
    one that did."""

    def __init__(self, cert, key):
        self.cert, self.key, self.lock = cert, key, threading.Lock()
        self.stamp = self._now()
        self.context = self._load()

    def _now(self):
        return tuple((s.st_mtime_ns, s.st_size, s.st_ino) for s in (os.stat(self.cert), os.stat(self.key)))

    def _load(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(self.cert, self.key, password=lambda: "")  # one with a password fails, and doesn't ask in a terminal
        return context

    def current(self):
        with self.lock:
            try:
                stamp = self._now()
                if stamp != self.stamp:
                    self.context, self.stamp = self._load(), stamp
                    log.info("guest site: the certificate was read again")
            except (OSError, ssl.SSLError) as e:  # half written: the next connection tries again
                log.warning("guest site: can't read the new certificate, using the last one: %s", e)
            return self.context


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, settings, shown, certificate):
        self.settings, self.certificate = settings, certificate
        self.room = threading.BoundedSemaphore(AT_ONCE)
        super().__init__(address, make_handler(settings, shown))

    def verify_request(self, request, client_address):
        return admitted(client_address[0], self.settings.guest())

    def process_request(self, request, client_address):
        if not self.room.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            return super().process_request(request, client_address)
        except BaseException:
            self.room.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(TIMEOUT)  # the handshake is in the connection's own thread, so a slow one holds up nobody else
            try:
                request = self.certificate.current().wrap_socket(request, server_side=True)
            except (OSError, ValueError):
                return self.shutdown_request(request)
            super().process_request_thread(request, client_address)
        finally:
            self.room.release()

    def handle_error(self, request, client_address):
        log.info("guest site: a connection from %s broke off", client_address[0])


class Guest:
    """Runs the listener while the settings say so: looks every two seconds, and at once after a change on the owner's page."""

    def __init__(self, settings=None, shown=None):
        self.settings, self.shown = settings or store.shared, shown or panels.shared
        self.lock, self.server, self.running, self.why = threading.Lock(), None, None, ""

    def start(self):
        threading.Thread(target=self._keep, name="guest-site", daemon=True).start()
        threading.Thread(target=self._renewing, name="guest-certificate", daemon=True).start()

    def _keep(self):
        while True:
            try:
                self.look()
            except Exception:  # noqa: BLE001 -- the companion site goes on without it
                log.exception("guest site")
            time.sleep(2)

    def missing(self, g):
        """Why it can't run as it is set, or ""."""
        if not g["host"]:
            return "It has no host name yet."
        if not g["bind"]:
            return "It has no address on this Mac to listen on yet (bind)."
        if not g["cert"] or not g["key"]:
            return "It has no certificate yet."
        if not os.path.isfile(g["cert"]) or not os.path.isfile(g["key"]):
            return "The certificate’s files aren’t there."
        if not g["subnets"]:
            return "It has no home network (subnets) set."
        return ""

    def look(self):
        with self.lock:
            g = self.settings.guest()
            on = g["on"] and places.site_on()
            why = self.missing(g) if g["on"] else ""
            if g["on"] and not why and not on:
                why = "The companion site is switched off."
            want = (g["bind"], g["port"], g["cert"], g["key"]) if on and not why else None
            if want != self.running:
                self._stop()
                if want:
                    try:
                        self.server = Server((g["bind"], g["port"]), self.settings, self.shown, Certificate(g["cert"], g["key"]))
                        threading.Thread(target=self.server.serve_forever, name="guest-site-server", daemon=True).start()
                        self.running = want
                        log.info("guest site: on, at https://%s", store.authority(g))
                    except (OSError, ssl.SSLError) as e:
                        why = f"{g['bind']}, port {g['port']}, or the certificate can’t be used now."
                        if why != self.why:
                            log.error("guest site: can't start: %s", e)
            self.why = why

    def _stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            log.info("guest site: off")
        self.server, self.running = None, None

    # -- the certificate's renewal

    def _renewing(self):
        time.sleep(60)
        while True:
            try:
                self.renew()
            except Exception:  # noqa: BLE001 -- tried again tomorrow
                log.exception("guest site: the certificate's renewal")
            time.sleep(600)

    def _renewed(self):
        """{"at", "ok"} of the last time the renewal command ran."""
        try:
            with open(self.settings.home / "renewal.json", encoding="utf-8") as f:
                last = json.load(f)
            return {"at": float(last["at"]), "ok": last["ok"] is True}
        except (OSError, ValueError, LookupError, TypeError):
            return None

    def renew(self):
        """Runs the renewal command when it last ran a day or more ago. It does nothing itself until a renewal is due. What it says is in its own
        log; only whether it went well is kept."""
        command, last = self.settings.guest()["renew"], self._renewed()
        if not command or last and 0 <= time.time() - last["at"] < RENEW_EVERY:
            return
        env = {**os.environ, "PATH": os.pathsep.join([os.path.expanduser("~/.local/bin"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"])}
        try:
            ok = subprocess.run([command], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=RENEW_LONGEST, env=env).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        (log.info if ok else log.warning)("guest site: the certificate's renewal command %s", "ran" if ok else "failed")
        tmp = self.settings.home / "renewal.tmp"
        tmp.write_text(json.dumps({"at": time.time(), "ok": ok}), encoding="utf-8")
        os.replace(tmp, self.settings.home / "renewal.json")

    def warning(self, g):
        """What the owner should know about the certificate, or ""."""
        if not g["cert"]:
            return ""
        last = self._renewed()
        failed = " Its renewal failed the last time it was tried." if last and not last["ok"] else ""
        try:
            from cryptography import x509  # not needed for anything else here
            with open(g["cert"], "rb") as f:
                left = (x509.load_pem_x509_certificate(f.read()).not_valid_after_utc - datetime.datetime.now(datetime.timezone.utc)).days
        except (ImportError, OSError, ValueError):
            return f"The guest site’s certificate can’t be read.{failed}"
        if left < 0:
            return f"The guest site’s certificate has run out, so phones refuse it.{failed}"
        if left < SOON or failed:
            return f"The guest site’s certificate has {left} {'day' if left == 1 else 'days'} left.{failed}"
        return ""

    def status(self):
        g = self.settings.guest()
        return {"on": g["on"], "running": self.running is not None, "why": self.why or self.missing(g),
                "address": f"https://{store.authority(g)}" if g["host"] else "",
                "warning": self.warning(g)}


shared = Guest()
