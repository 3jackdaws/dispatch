"""The Status tab's checks: every Dispatch service and what it depends on, each as ok, warn or down with one line of detail.

collect(svc) runs the checks in parallel, each with a short timeout, and keeps the result for CACHE_SEC, so the page never
waits on a slow one (a check that doesn't answer in time is reported as warn). Each check is a small function that takes
what it looks at as arguments, so tests/ can give it fakes: launchctl's output, the service's state, a log file, an HTTP
opener. The checks read state only; nothing here starts, stops or changes a service. Stdlib only, plus the modules the
service already has.
"""
import concurrent.futures
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

from . import __version__, home, house, places, supervisor
from .log import LOG_PATH
from .voice import agent as claude_agent
from .watchdog import INTERVAL_SEC as WATCHDOG_INTERVAL_SEC, STATE_PATH as WATCHDOG_STATE
from .watchdog import read_state as read_watchdog_state

OK, WARN, DOWN = "ok", "warn", "down"
RANK = {OK: 0, WARN: 1, DOWN: 2}
# "Notes viewer" is the companion site's group: a key that the pages match on, shown as "Companion site" (desk.js)
GROUPS = ["App", "Watchdog", "Service", "Notes viewer", "House agent", "Home Assistant", "Logs"]
CACHE_SEC = 5.0  # the result is reused this long (a few tabs or a reload don't run the checks again)
WAIT_SEC = 6.0  # a check still running after this is reported as not answering
NOTES_LOCAL = os.environ.get("NOTES_VIEWER_STATUS_URL", "http://127.0.0.1:8890/healthz")
LOG_WINDOW_SEC = 3600
LOG_TAIL_BYTES = 2 << 20  # the log is read from its last 2 MB: an hour of lines is far less
LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (\w+)\s+\S+: (.*)$")


def item(group, name, status, detail, **more):
    return {"group": group, "name": name, "status": status, "detail": detail, **more}


def ago(seconds):
    """A short age: 40 s, 12 min, 3 h."""
    if seconds < 90:
        return f"{int(seconds)} s"
    if seconds < 5400:
        return f"{int(seconds // 60)} min"
    return f"{int(seconds // 3600)} h"


# -- the app and its children -----------------------------------------------------------------------------------------

EXIT_SHOWN_SEC = 3600  # a child that ended by itself is a warning for this long


def launchd_check(label=supervisor.APP, run=subprocess.run):
    """The app's LaunchAgent, which starts it at login and after a crash: loaded, its PID, and its last exit status."""
    try:
        r = run(["launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired) as e:
        return item("App", label, DOWN, f"launchctl did not answer ({e})")
    if r.returncode:
        return item("App", label, WARN, "not loaded: the app won't start at login, or again after a crash (make app)")
    state = re.search(r"^\s+state = (.+)$", r.stdout, re.M)
    pid = re.search(r"^\s+pid = (\d+)$", r.stdout, re.M)
    exit_code = re.search(r"^\s+last exit code = (.+)$", r.stdout, re.M)
    last = exit_code.group(1).strip() if exit_code else ""
    if not pid:
        status, detail = WARN, (f"loaded, not running ({state.group(1).strip() if state else 'no state'}): an app opened "
                                "without launchd isn't started again after a crash")
    else:
        status, detail = OK, f"running, pid {pid.group(1)}"
    if last and last not in ("(never exited)", "0"):
        status = WARN if status == OK else status
        detail += f"; last exit code {last}"
    return item("App", label, status, detail)


def children_checks(now=None, ask=supervisor.ask):
    """The app's children (supervisor.py): running, stopped by hand, or waiting to be started again."""
    now = time.time() if now is None else now
    try:
        children = ask("status", timeout=2.0)["children"]
    except (OSError, KeyError) as e:
        return [item("App", "Services", WARN, f"the app did not answer ({e}): what it runs isn't known")]
    out = []
    for c in children:
        if c["state"] == "running":
            status, detail = OK, f"running, pid {c['pid']}, up {ago(now - c['started'])}"
        elif c["state"] == "stopped":
            status, detail = DOWN, "stopped by hand: start it on the Voice page, or open Dispatch again"
        else:
            status = DOWN
            detail = "not running" + (f": {c['error']}" if c["error"] else "") + (
                f", starting again in {max(0, c['next_at'] - now):.0f} s" if c["next_at"] else ", starting")
        if c["last_exit_at"] and now - c["last_exit_at"] < EXIT_SHOWN_SEC:
            status = WARN if status == OK else status
            detail += f"; ended by itself {ago(now - c['last_exit_at'])} ago, last exit code {c['last_exit']}"
        out.append(item("App", c["name"], status, detail))
    return out


# -- the service ---------------------------------------------------------------------------------------------------

def service_checks(svc, now=None):
    """The service's own state: the speech models, TTS, each endpoint (and a phone's page), version and uptime."""
    now = time.time() if now is None else now
    out = [item("Service", "Version", OK, f"version {__version__}, up {ago(now - svc.started)}")]
    if svc.models is None:
        if svc.no_voice:
            out.append(item("Service", "Voice input", WARN, "not loaded (DISPATCH_NO_VOICE)"))
        else:
            reason = (svc.loader or {}).get("reason") or "starting"
            out.append(item("Service", "Speech models", WARN, f"loading: {reason}"))
    else:
        out += speech_checks(svc.speech)
        out.append(item("Service", "Silero VAD (voice detection)", OK, "loaded"))
    out.append(tts_check(svc))
    out += endpoint_checks(svc)
    return out


def speech_checks(speech):
    """The main speech model and the backup (voice/speech.py)."""
    info = speech.info()
    rows = {m["id"]: m for m in info["models"]}
    main, backup = rows[info["main"]], rows.get(info["backup"])
    ready = main["state"] == "ready"
    out = [item("Service", f"{main['name']} (speech to text)", DOWN if not ready else WARN if info["note"] else OK,
                info["note"] or ("loaded" if ready else main["state"]))]
    if backup is None:
        return out + [item("Service", "Speech backup", OK, "none chosen: no second opinions")]
    bad = backup["state"] in ("failed", "not downloaded")
    detail = {"ready": "loaded for a second opinion", "downloaded": "loads when an agent asks for a second opinion"}
    return out + [item("Service", f"{backup['name']} (speech backup)", WARN if bad else OK,
                       detail.get(backup["state"], backup["state"]) + (f": {backup['why']}" if backup["why"] else ""))]


def tts_check(svc):
    tts = svc.tts
    if tts.load_error is not None:
        return item("Service", "Kokoro (speech)", DOWN, f"failed to load: {str(tts.load_error)[:120]}")
    if not tts.ready.is_set():
        return item("Service", "Kokoro (speech)", WARN, "loading")
    voice = svc.config.get()["tts"]["voice"]
    mute = " · muted (KOKORO_MUTE)" if tts.mute else ""
    if svc.config.get().get("speaking_muted"):
        mute += " · speaking output is muted"
    return item("Service", "Kokoro (speech)", OK, f"ready · {tts.queued()} queued · voice {voice}{mute}")


def endpoint_checks(svc):
    """One line per endpoint: its state, its microphone and speaker, and for a phone whether its page is connected."""
    out = []
    audio_eps = {e["id"]: e for e in svc.audio.status()["endpoints"]}
    for ep in svc.config.get()["endpoints"]:
        name = ep["name"]
        if not ep["enabled"]:
            out.append(item("Service", f"Endpoint {name}", WARN, "muted"))
            continue
        trouble = svc.pipe_trouble(ep["id"])
        if trouble is not None:  # it starts again by itself (Service._run_pipe)
            waits = trouble["retry_in"] is not None
            out.append(item("Service", f"Endpoint {name}", DOWN if waits else WARN,
                            f"voice input failed ({trouble['reason']}): " +
                            (f"starting again in {trouble['retry_in']:.0f} s" if waits else "running again since, being watched")))
            continue
        if ep.get("kind") == "web":
            b = svc.browsers.get(ep["id"])
            if b is not None and b.session is not None:
                listening = "listening on" if b.continuous else "page connected, not listening"
                out.append(item("Service", f"Endpoint {name}", OK, f"phone page connected, {listening}"))
            else:
                out.append(item("Service", f"Endpoint {name}", WARN, "no phone page open (open the companion site on the phone)"))
            continue
        aud = audio_eps.get(ep["id"], {})
        inp, outp = aud.get("input", {}), aud.get("output", {})
        status, parts = OK, []
        for label, st in (("mic", inp), ("speaker", outp)):
            s = st.get("state", "idle")  # idle, ok, reconnecting or error (audio.py)
            msg = st.get("message") or s
            if s == "error":
                status = DOWN
            elif s == "reconnecting" and status == OK:
                status = WARN
            parts.append(f"{label}: {msg}")
        rec = inp.get("recovered")
        if rec:  # reopened for digital silence or stalled callbacks (audio.py)
            parts.append(f"mic reopened {rec['count']}× in the last hour, last {ago(rec['last_ago'])} ago "
                         f"({rec['last_reason']})" + ("; it keeps failing" if rec.get("unstable") else ""))
            if rec.get("unstable") and status == OK:
                status = WARN
        echo = aud.get("echo") or {}
        if echo.get("state", "off") != "off":
            parts.append(f"echo cancellation: {echo['message']}")
            if echo["state"] == "error" and status == OK:
                status = WARN
        out.append(item("Service", f"Endpoint {name}", status, " · ".join(parts)))
    return out


# -- the companion site and the house agent ------------------------------------------------------------------------

def probe_http(url, method="GET", timeout=3.0, headers=None, opener=urllib.request.urlopen):
    """(HTTP status or None, error text or None) for one request, with a short timeout. An HTTP error is a status."""
    # a named user agent: Cloudflare in front of the companion site refuses urllib's default one (403)
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "Dispatch-status/1.0", **(headers or {})})
    try:
        with opener(req, timeout=timeout) as res:
            return res.status, None
    except urllib.error.HTTPError as e:
        return e.code, None
    except (OSError, ValueError) as e:
        return None, str(e)[:120]


def notes_local_check(probe=probe_http):
    code, err = probe(NOTES_LOCAL, timeout=2.0)
    if code == 200:
        return item("Notes viewer", "On this Mac (port 8890)", OK, "answering")
    return item("Notes viewer", "On this Mac (port 8890)", DOWN, err or f"HTTP {code}")


def notes_public_checks(settings, probe=probe_http):
    """The companion site from outside (a HEAD, with no token), or nothing when its address isn't set."""
    try:
        site = places.site(settings)
    except ValueError as e:
        return [item("Notes viewer", "Public address", WARN, str(e))]
    if not site:
        return []
    name = f"Public ({site.removeprefix('https://')})"
    code, err = probe(site + "/", method="HEAD", timeout=4.0)
    if not places.site_on(settings):  # refused, or nothing there: as it should be
        if code is not None and code < 400 or code == 401:
            return [item("Notes viewer", name, WARN, f"switched off, but something still answers there (HTTP {code})")]
        return [item("Notes viewer", name, OK, "switched off: only this Mac can open it")]
    if code is None:
        return [item("Notes viewer", name, DOWN, f"not reachable: {err}")]
    if code == 401:  # the viewer's answer without a token: reachable, as it should be
        return [item("Notes viewer", name, OK, "reachable, HTTP 401 without a token (expected)")]
    if code >= 400:  # refused or failing at the edge: the code is shown
        return [item("Notes viewer", name, WARN, f"reachable, but HTTP {code}")]
    return [item("Notes viewer", name, OK, f"reachable, HTTP {code}")]


def folder_checks(settings):
    """The notes folder, when it isn't there."""
    path = places.folder(settings)
    return [] if os.path.isdir(path) else [item("Notes viewer", "Notes folder", WARN, f"there is no folder {path}: create it, or "
                                                "set another one below")]


def house_checks(now=None, find_claude=claude_agent.find_claude, claude_json=house.CLAUDE_JSON):
    """The house agent: the claude command, the Home Assistant MCP server in ~/.claude.json, and its last request."""
    now = time.time() if now is None else now
    out = []
    claude = find_claude()
    out.append(item("House agent", "claude command", OK if claude else DOWN, claude or "not found"))
    try:
        with open(claude_json) as f:
            servers = json.load(f).get("mcpServers", {})
        has = house.SERVER in servers
        out.append(item("House agent", "Home Assistant MCP server", OK if has else WARN,
                        "configured in ~/.claude.json" if has else f"no {house.SERVER} entry in ~/.claude.json"))
    except (OSError, ValueError, AttributeError):
        out.append(item("House agent", "Home Assistant MCP server", WARN, "~/.claude.json not readable"))
    last = dict(house.LAST)
    if last["at"] is None:
        out.append(item("House agent", "Last request", OK, "none since the service started"))
    elif last["ok"]:
        out.append(item("House agent", "Last request", OK, f"answered {ago(now - last['at'])} ago"))
    else:
        out.append(item("House agent", "Last request", WARN,
                        f"failed {ago(now - last['at'])} ago: {last['detail']}"))
    return out


def home_check(settings, probe=probe_http, token_file=home.TOKEN_FILE):
    """Home Assistant: its address, the token file, and whether the API answers with the token."""
    try:
        base = places.home_url(settings)
    except ValueError as e:
        return item("Home Assistant", "Address", WARN, str(e))
    try:
        with open(token_file) as f:
            token = f.read().strip()
    except OSError:
        return item("Home Assistant", base, WARN, f"no token in {token_file}")
    code, err = probe(base + "/api/", timeout=3.0, headers={"Authorization": f"Bearer {token}"})
    if code == 200:
        return item("Home Assistant", base, OK, "reachable, token accepted")
    if code == 401:
        return item("Home Assistant", base, WARN, "reachable, but the token was refused")
    if code is None:
        return item("Home Assistant", base, DOWN, f"not reachable: {err}")
    return item("Home Assistant", base, WARN, f"HTTP {code}")


# -- the watchdog -----------------------------------------------------------------------------------------------------

def watchdog_check(path=WATCHDOG_STATE, now=None):
    """The watchdog's last check (dispatch/watchdog.py writes it every INTERVAL_SEC): whether it is still checking,
    whether a job is failing, and what it did last. It only reads the file."""
    now = time.time() if now is None else now
    st = read_watchdog_state(path)
    if st is None:
        return item("Watchdog", "Watchdog", WARN, "not reporting: no check written yet (make watchdog-restart)")
    age = now - float(st.get("checked", 0))
    if age > 3 * WATCHDOG_INTERVAL_SEC:
        return item("Watchdog", "Watchdog", WARN, f"last check {ago(age)} ago: it has stopped (make watchdog-restart)")
    bad = [f"{label} {j.get('summary')}" for label, j in (st.get("jobs") or {}).items()
           if j.get("summary") not in ("ok", "stopped")]
    parts = [f"checks every {WATCHDOG_INTERVAL_SEC:.0f} s, last {ago(age)} ago"]
    if st.get("dry_run"):
        parts.append("dry run: restarts nothing")
    last = st.get("last_action")
    if last:
        parts.append(f"last {ago(now - float(last.get('at', now)))} ago: {last.get('what')} {last.get('label')} "
                     f"({last.get('reason')})")
    if bad:
        parts.insert(0, "; ".join(bad))
    return item("Watchdog", "Watchdog", WARN if bad else OK, " · ".join(parts))


# -- the log ----------------------------------------------------------------------------------------------------------

def log_check(path=LOG_PATH, now=None):
    """ERROR and WARNING lines in the service log over the last hour, and the last few of them."""
    now = time.time() if now is None else now
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - LOG_TAIL_BYTES))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError as e:
        return item("Logs", "Service log", WARN, f"can't read it: {e.strerror or e}")
    if size > LOG_TAIL_BYTES:
        lines = lines[1:]  # the first line may be cut in half
    errors = warnings = 0
    recent = []
    for line in lines:
        m = LINE.match(line)
        if not m or m.group(2) not in ("ERROR", "WARNING"):
            continue
        try:
            when = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            continue
        if now - when > LOG_WINDOW_SEC:
            continue
        if m.group(2) == "ERROR":
            errors += 1
        else:
            warnings += 1
        recent.append(f"{m.group(1)[11:]} {m.group(2)} {m.group(3)[:160]}")
    status = WARN if errors else OK
    detail = f"{errors} error{'s' if errors != 1 else ''}, {warnings} warning{'s' if warnings != 1 else ''} in the last hour"
    return item("Logs", "Service log, last hour", status, detail, recent=recent[-3:])


# -- aggregation ---------------------------------------------------------------------------------------------------

def summarise(items):
    """The whole picture: the worst status, the counts, and the items grouped in GROUPS order (empty groups left out)."""
    worst = max((i["status"] for i in items), key=RANK.get, default=OK)
    counts = {s: sum(1 for i in items if i["status"] == s) for s in (OK, WARN, DOWN)}
    groups = [{"name": g, "items": [i for i in items if i["group"] == g]} for g in GROUPS]
    return {"status": worst, "counts": counts, "groups": [g for g in groups if g["items"]],
            "generated": time.time()}


def build(svc, now=None):
    """Every check, run in parallel with a short timeout each. A check that raises, or that doesn't finish in WAIT_SEC,
    is reported (as down, or warn for a timeout), so one broken check never hides the others."""
    now = time.time() if now is None else now
    jobs = {"launch": lambda: [launchd_check()],
            "children": lambda: children_checks(now),
            "service": lambda: service_checks(svc, now),
            "notes-local": lambda: [notes_local_check()],
            "notes-folder": lambda: folder_checks(svc.config.get()),
            "notes-public": lambda: notes_public_checks(svc.config.get()),
            "house": lambda: house_checks(now),
            "home": lambda: [home_check(svc.config.get())],
            "watchdog": lambda: [watchdog_check(now=now)],
            "log": lambda: [log_check(now=now)]}
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix="status")
    futures = {pool.submit(fn): name for name, fn in jobs.items()}
    done, _ = concurrent.futures.wait(futures, timeout=WAIT_SEC)
    pool.shutdown(wait=False, cancel_futures=True)
    items = []
    for fut, name in futures.items():
        if fut in done:
            try:
                items += fut.result()
            except Exception as e:  # noqa: BLE001 -- one broken check is one line, not an error page
                items.append(item(_group_of(name), name, DOWN, f"check failed: {str(e)[:120]}"))
        else:
            items.append(item(_group_of(name), name, WARN, "no answer in time"))
    return summarise(items)


def _group_of(name):
    return {"launch": "App", "children": "App", "service": "Service", "notes-local": "Notes viewer",
            "notes-folder": "Notes viewer", "notes-public": "Notes viewer", "house": "House agent", "home": "Home Assistant", "watchdog": "Watchdog",
            "log": "Logs"}.get(name, "Service")


_cache = {"at": 0.0, "value": None}
_lock = threading.Lock()


def collect(svc):
    """The status, from the cache when it is fresh (CACHE_SEC), else built now."""
    with _lock:
        if _cache["value"] is not None and time.time() - _cache["at"] < CACHE_SEC:
            return _cache["value"]
    value = build(svc)
    with _lock:
        _cache.update(at=time.time(), value=value)
    return value
