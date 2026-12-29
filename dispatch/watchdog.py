"""The watchdog: keeps Dispatch's own processes running and answering. It checks three jobs:

  local.dispatch         the service (speech, the HTTP API on 127.0.0.1:8881), probed at /health
  local.dispatch-notes   the companion site (127.0.0.1:8890), probed at /healthz
  local.dispatch-ui      the app: only that it answers on its socket, since it serves no HTTP

It is a child of the app, as the first two are (supervisor.py), and a process of its own, so it keeps working while a job's
HTTP side is hung, which a thread inside the service could not do. It is stdlib only. It asks the app for each job's state,
asks each service over HTTP, and has the app restart a job (what `make restart` does). The app itself it can't bring back:
when the app ends, so does the watchdog, and launchd starts the app again after a crash. A child that ends is the app's to
start again, too; the watchdog is for one that runs and doesn't answer.

Improper, and acted on after FAILS_BEFORE_RESTART failed checks in a row:
- running, but not answering in PROBE_TIMEOUT_SEC (a hang that the app cannot see);
- not running while it should be;
- the service answers, but its Kokoro model failed to load, or is still loading TTS_LOAD_SEC after start.
A microphone or speaker stuck reconnecting or in error for AUDIO_STUCK_SEC, with its device present, gets only
POST /v1/audio/restart (the lighter fix). A device that is not connected is logged and not restarted, since a restart
cannot connect it. A microphone the service keeps reopening (digital silence or stalled callbacks, audio.py: "unstable")
is logged when that starts and when it stops; the service does the reopening itself.

Left alone:
- a job that was stopped by hand (the companion site's Voice page). It stays stopped until it is started, or the app is. The
  watchdog checks again just before a restart.
- a service that is speaking, has speech queued, or is in a voice session: its restart waits up to DEFER_MAX_SEC. If its
  /status does not answer, it counts as hung and is restarted.
- a new process has a startup grace (GRACE_SEC per job): failed checks inside it are logged, not counted.

Restarts back off: after the n-th restart, the next one waits BACKOFF_BASE_SEC * 2**(n-1), up to BACKOFF_MAX_SEC. The
count starts again once the job has been healthy for STABLE_SEC.

Every failed check and every action goes to ~/Library/Logs/dispatch-watchdog.log. The last check is written to
~/Library/Caches/com.ian.dispatch/watchdog.json, which the Status tab and `make status` read.

Its events also go to ~/Library/Caches/com.ian.dispatch/watchdog-events.jsonl, one JSON object per line: failed checks,
actions, recoveries, errors, and a status report when a job's health changes or hourly as a heartbeat. The Activity tab
reads them through GET /v1/watchdog. The watchdog writes this file itself rather than POSTing to the service, because
the service is what may be hung, and a file can be written then. A dry run or --once writes no events file.

  python -m dispatch.watchdog [--dry-run] [--once] [--summary]
"""
import argparse
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from . import log as logmod, supervisor

INTERVAL_SEC = 15.0  # between checks
PROBE_TIMEOUT_SEC = 5.0  # a probe with no reply in this time has failed
FAILS_BEFORE_RESTART = 4  # failed checks in a row: about 80 s of a hang, never one slow reply
DEFER_MAX_SEC = 20 * 60.0  # a busy service's restart waits at most this long
BACKOFF_BASE_SEC = 60.0  # the wait before the next restart: 1, 2, 4 ... min, up to BACKOFF_MAX_SEC
BACKOFF_MAX_SEC = 30 * 60.0
STABLE_SEC = 10 * 60.0  # healthy this long resets the backoff
TTS_LOAD_SEC = 5 * 60.0  # the speech model still loading this long after start is a failure
AUDIO_STUCK_SEC = 120.0  # a device reconnecting or in error this long, with the device present, gets an audio restart
AUDIO_BACKOFF_SEC = 10 * 60.0  # between audio restarts (one restart reopens every device)
HEARTBEAT_SEC = 60 * 60.0  # a status report this often when no job's health has changed
EVENTS_DAYS = 2  # the events file keeps this many days ...
EVENTS_MAX = 2000  # ... and at most this many lines
EVENTS_TRIM_BYTES = 512 * 1024  # the file is trimmed once it grows past this

WATCHDOG_LOG = os.environ.get("DISPATCH_WATCHDOG_LOG") or os.path.expanduser("~/Library/Logs/dispatch-watchdog.log")
STATE_PATH = (os.environ.get("DISPATCH_WATCHDOG_STATE")
              or os.path.expanduser("~/Library/Caches/com.ian.dispatch/watchdog.json"))
EVENTS_PATH = (os.environ.get("DISPATCH_WATCHDOG_EVENTS")
               or os.path.expanduser("~/Library/Caches/com.ian.dispatch/watchdog-events.jsonl"))
SERVICE_URL = "http://127.0.0.1:8881"
SERVICE_LABEL = supervisor.SERVICE


@dataclass(frozen=True)
class Spec:
    label: str
    probe: str | None  # the liveness URL (a GET that must answer 200 in time), or None: the app's word alone
    grace: float  # seconds after a new process is first seen before its failed checks count


JOBS = (Spec(SERVICE_LABEL, SERVICE_URL + "/health", 120.0),
        Spec(supervisor.NOTES, "http://127.0.0.1:8890/healthz", 30.0),
        Spec(supervisor.APP, None, 30.0))


def uid():
    return os.getuid()


def _ago(seconds):
    if seconds < 90:
        return f"{int(seconds)} s"
    if seconds < 5400:
        return f"{int(seconds // 60)} min"
    return f"{int(seconds // 3600)} h"


def _clock(t):
    return time.strftime("%H:%M:%S", time.localtime(t))


# -- the events file (what the Activity tab shows) ------------------------------------------------------------------------

def record(path, level, kind, text, label=None, what=None, now=None):
    """Append one event: {"t", "level", "kind", "text"} and, for an action, "label" and "what". kind is check, state,
    recovery, backoff, defer, action, audio, report or error. Returns False when the file could not be written."""
    rec = {"t": round(time.time() if now is None else now, 1), "level": level, "kind": kind, "text": text}
    if label:
        rec["label"] = label
    if what:
        rec["what"] = what
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        if os.path.getsize(path) > EVENTS_TRIM_BYTES:
            _trim(path, rec["t"])
    except OSError:
        return False
    return True


def _trim(path, now):
    """Keep the last EVENTS_DAYS days, and at most EVENTS_MAX lines of them."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
        cutoff = now - EVENTS_DAYS * 86400.0
        kept = []
        for line in lines:
            try:
                if json.loads(line)["t"] >= cutoff:
                    kept.append(line)
            except (ValueError, KeyError, TypeError):
                continue
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(kept[-EVENTS_MAX:])
        os.replace(tmp, path)
    except OSError:
        pass  # the next write tries again


def read_events(path=None):
    """Every event in the file, oldest first. Lines that do not parse are skipped; no file is no events."""
    events = []
    try:
        with open(path or EVENTS_PATH, encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and "t" in rec:
                    events.append(rec)
    except OSError:
        pass
    return events


def restart_counts(events, now, window=86400.0):
    """How many restarts and audio restarts each job had in the last window (a day):
    {label: {"restart": n, "audio restart": m}}. Attempts count, including one that the app refused."""
    counts = {}
    for e in events:
        if e.get("kind") != "action" or e.get("what") not in ("restart", "audio restart") or not e.get("label"):
            continue
        if e.get("t", 0) < now - window:
            continue
        c = counts.setdefault(e["label"], {"restart": 0, "audio restart": 0})
        c[e["what"]] += 1
    return counts


# -- what the app and the services say ----------------------------------------------------------------------------------

@dataclass
class Process:
    loaded: bool
    pid: int | None
    state: str


def process_state(label, ask=supervisor.ask):
    """What the app says about a job, or None when it did not answer or is quitting (then nothing is judged this time).
    loaded: it should be running."""
    try:
        app = ask("status", timeout=5.0)
    except OSError:
        return None
    if not app.get("ok") or app.get("quitting"):
        return None
    if label == supervisor.APP:
        return Process(True, app["pid"], "running")
    c = next((c for c in app["children"] if c["name"] == label), None)
    return Process(c["wanted"], c["pid"], c["state"]) if c else Process(False, None, "stopped")


def restart(label, ask=supervisor.ask):
    """Have the app restart a job, as `make restart` does. Returns an error text or None."""
    try:
        r = ask("restart", label)
    except OSError as e:
        return str(e)[:120]
    return None if r.get("ok") else str(r.get("error"))[:120]


def fetch(url, method="GET", data=None, timeout=PROBE_TIMEOUT_SEC, opener=urllib.request.urlopen):
    """(HTTP status or None, body text, error text or None). The status is None when nothing answered: refused, or no
    reply within the timeout."""
    req = urllib.request.Request(url, method=method, data=data, headers={"User-Agent": "dispatch-watchdog/1.0"})
    try:
        with opener(req, timeout=timeout) as res:
            return res.status, res.read(65536).decode("utf-8", "replace"), None
    except urllib.error.HTTPError as e:
        return e.code, "", None
    except (OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, TimeoutError) or "timed out" in str(reason):
            return None, "", f"no reply in {timeout:.0f} s"
        return None, "", f"not answering ({str(reason)[:100]})"


def probe(spec, get=fetch):
    """(ok, detail) for a job's liveness URL, or None when it has none. The service's answer must be its /health (a JSON
    object with "ready"), so another server on the port is not taken for it."""
    if spec.probe is None:
        return None
    status, body, err = get(spec.probe)
    if status != 200:
        return False, err or f"HTTP {status}"
    if spec.label == SERVICE_LABEL:
        try:
            data = json.loads(body)
        except ValueError:
            data = None
        if not isinstance(data, dict) or "ready" not in data:
            return False, "answered, but not with /health"
    return True, "answering"


def service_status(get=fetch):
    """(the service's /status as a dict or None, error text or None)."""
    status, body, err = get(SERVICE_URL + "/status")
    if status != 200:
        return None, err or f"HTTP {status}"
    try:
        data = json.loads(body)
    except ValueError:
        return None, "answered, but not with JSON"
    return (data, None) if isinstance(data, dict) else (None, "answered, but not with a status")


def busy_reason(status):
    """Why a restart of the service should wait: it is speaking, has speech queued, or is in a voice session. None when
    it is free, or when its status is unknown (then it counts as hung)."""
    if not status:
        return None
    tts, voice = status.get("tts") or {}, status.get("voice") or {}
    if tts.get("speaking"):
        return "speaking"
    if tts.get("queued"):
        return "speech queued"
    if voice.get("state") == "listening":
        return "in a voice session"
    return None


# -- the decisions ------------------------------------------------------------------------------------------------------

@dataclass
class JobState:
    loaded: bool | None = None  # None until the first look
    pid: int | None = None
    seen_at: float | None = None  # when this process was first seen: its startup grace runs from here
    fails: int = 0  # failed checks in a row (none are counted inside the grace)
    healthy_since: float | None = None
    restarts: int = 0  # restarts since the job was last healthy for STABLE_SEC
    next_restart_at: float = 0.0
    backoff_logged: bool = False
    deferred_since: float | None = None
    audio_since: dict = field(default_factory=dict)  # "<side>" of an endpoint -> when it went bad
    unstable: set = field(default_factory=set)  # the endpoints whose microphone the service keeps reopening
    audio_next_at: float = 0.0
    summary: str = "unknown"  # ok, starting, failing, stopped
    detail: str = ""


@dataclass
class Obs:
    """What one check saw of a job: the app's word on it (None when the app did not answer), the probe's result, and for the
    service its /status (or why it didn't answer)."""
    process: Process | None
    probe: tuple | None = None
    status: dict | None = None
    status_error: str | None = None


def audio_judge(st, status, now, logs):
    """The service's microphones and speakers. A device that is missing is logged only, since a restart cannot connect it.
    One stuck reconnecting or in error for AUDIO_STUCK_SEC, with its device present, gets POST /v1/audio/restart (it
    reopens them all), at most once every AUDIO_BACKOFF_SEC. Returns the actions."""
    for ep in (status.get("audio") or {}).get("endpoints") or []:  # the top-level "endpoints" is their config
        rec = (ep.get("input") or {}).get("recovered") or {}
        mic = f"{ep.get('id')} input {(ep.get('input') or {}).get('selected')}"
        if rec.get("unstable") and ep.get("id") not in st.unstable:
            st.unstable.add(ep.get("id"))
            logs.append(("warning", "audio", f"audio: {mic} keeps failing: the service reopened it {rec.get('count')} "
                                             f"time(s) in the last hour (last: {rec.get('last_reason')})"))
        elif not rec.get("unstable") and ep.get("id") in st.unstable:
            st.unstable.discard(ep.get("id"))
            logs.append(("info", "recovery", f"audio: {mic} is steady again"))
        for side in ("input", "output"):
            s = ep.get(side) or {}
            key = f"{ep.get('id')} {side}"
            state, msg, device = s.get("state"), s.get("message") or "", s.get("selected")
            if state not in ("reconnecting", "error"):
                st.audio_since.pop(key, None)
                continue
            if "not connected" in msg or "no default device" in msg:
                st.audio_since.pop(key, None)
                logs.append(("warning", "audio", f"audio: {side} {device} is missing ({msg}); not restarted, a restart "
                                                 "cannot connect it"))
                continue
            since = st.audio_since.setdefault(key, now)
            logs.append(("warning", "audio", f"audio: {side} {device} is {state}: {msg} (for {_ago(now - since)})"))
            if now - since >= AUDIO_STUCK_SEC and now >= st.audio_next_at:
                st.audio_next_at = now + AUDIO_BACKOFF_SEC
                st.audio_since = {}
                return [("audio", SERVICE_LABEL, f"{side} {device} {state} for {_ago(now - since)}: {msg}")]
    return []


def judge(st, spec, obs, now, busy=lambda: None):
    """One check of one job. Returns the (level, kind, text) log lines and the actions to take, from the state and what was
    observed, and updates the state. busy() is asked only when a restart is due."""
    logs, acts = [], []
    L = obs.process
    if L is None:
        logs.append(("warning", "check", f"{spec.label}: the app did not answer; not judged this time"))
        return logs, acts
    if not L.loaded:
        if st.loaded is not False:
            logs.append(("info", "state", f"{spec.label} was stopped by hand: left alone"))
        st.loaded, st.pid, st.seen_at, st.fails, st.healthy_since = False, None, None, 0, None
        st.deferred_since, st.summary, st.detail = None, "stopped", ""
        return logs, acts
    if st.loaded is False:
        logs.append(("info", "recovery", f"{spec.label} is started again"))
    st.loaded = True
    if L.pid != st.pid:  # a new process (or none): its grace starts when it is first seen; its checks start afresh
        st.pid = L.pid
        st.seen_at = now if L.pid is not None else None
        st.fails, st.healthy_since, st.audio_since = 0, None, {}
    in_grace = st.seen_at is not None and now - st.seen_at < spec.grace

    problems = []
    if L.pid is None:
        problems.append(f"not running ({L.state})")
    elif obs.probe is not None and not obs.probe[0]:
        problems.append(f"not answering: {obs.probe[1]}")
    elif obs.status is not None and spec.label == SERVICE_LABEL:
        tts = obs.status.get("tts") or {}
        if tts.get("load_error"):
            problems.append(f"Kokoro failed to load: {str(tts['load_error'])[:120]}")
        elif not tts.get("ready") and now - st.seen_at >= TTS_LOAD_SEC:
            problems.append(f"Kokoro still not loaded {_ago(now - st.seen_at)} after start")
    if obs.status_error and obs.probe is not None and obs.probe[0]:
        logs.append(("warning", "check", f"{spec.label}: /status did not answer ({obs.status_error}); audio and speech not "
                                         "checked this time"))

    if not problems:
        if st.fails:
            logs.append(("info", "recovery", f"{spec.label}: fine again after {st.fails} failed check(s)"))
        st.fails, st.summary, st.detail = 0, "ok", ""
        if st.healthy_since is None:
            st.healthy_since = now
        if st.restarts and now - st.healthy_since >= STABLE_SEC:
            st.restarts, st.backoff_logged = 0, False
            logs.append(("info", "recovery", f"{spec.label}: healthy for {_ago(STABLE_SEC)}; the restart backoff is reset"))
        if obs.status is not None and spec.label == SERVICE_LABEL and not in_grace:
            acts += audio_judge(st, obs.status, now, logs)
        return logs, acts

    st.healthy_since, st.detail = None, "; ".join(problems)
    if in_grace:
        st.summary = "starting"
        logs.append(("warning", "check", f"{spec.label}: {st.detail} (starting: inside its {spec.grace:.0f} s grace)"))
        return logs, acts
    st.summary = "failing"
    st.fails += 1
    logs.append(("warning", "check", f"{spec.label}: {st.detail} (failed check {st.fails} of {FAILS_BEFORE_RESTART})"))
    if st.fails < FAILS_BEFORE_RESTART:
        return logs, acts
    if now < st.next_restart_at:
        if not st.backoff_logged:
            st.backoff_logged = True
            logs.append(("info", "backoff", f"{spec.label}: restart held until {_clock(st.next_restart_at)}, backing off "
                                            f"after {st.restarts} restart(s)"))
        return logs, acts
    if L.pid is not None and spec.label == SERVICE_LABEL:
        why = busy()
        if why:
            if st.deferred_since is None:
                st.deferred_since = now
            waited = now - st.deferred_since
            if waited < DEFER_MAX_SEC:
                logs.append(("info", "defer", f"{spec.label}: restart deferred while {why} (waiting {_ago(waited)}, up to "
                                              f"{_ago(DEFER_MAX_SEC)})"))
                return logs, acts
            logs.append(("warning", "action", f"{spec.label}: still {why} after {_ago(DEFER_MAX_SEC)}; restarting anyway"))
    st.deferred_since = None
    st.restarts += 1
    st.next_restart_at = now + min(BACKOFF_MAX_SEC, BACKOFF_BASE_SEC * 2 ** (st.restarts - 1))
    st.fails, st.backoff_logged = 0, False
    acts.append(("restart", spec.label, st.detail))
    return logs, acts


class Watchdog:
    """The checks, run by check() every INTERVAL_SEC: each job judged, the actions taken (only logged with act=False), and
    the state written. The outside world is passed in (process, get, kick, now), so tests use fakes."""

    def __init__(self, act=True, jobs=JOBS, process=process_state, get=fetch, kick=restart, now=time.time, log=None,
                 state_path=STATE_PATH, events_path=None):
        self.act, self.jobs, self.process, self.get, self.kick, self.now = act, jobs, process, get, kick, now
        self.log = log or logmod.get("watchdog")
        self.state_path = state_path
        self.events_path = events_path  # None: no events file (the tests, --once and --dry-run)
        self.states = {spec.label: JobState() for spec in jobs}
        self.last_action = None
        self.report_key, self.report_at = None, None  # the last status report: each job's summary, and when it was written

    def observe(self, spec):
        L = self.process(spec.label)
        if L is None or not L.loaded or L.pid is None:
            return Obs(L)  # nothing to probe
        ok = probe(spec, self.get)
        status, status_error = None, None
        if spec.label == SERVICE_LABEL and ok is not None and ok[0]:
            status, status_error = service_status(self.get)
        return Obs(L, ok, status, status_error)

    def event(self, level, kind, text, label=None, what=None):
        """One line to the watchdog's log, and one event to the events file when there is one."""
        getattr(self.log, level)("%s", text)
        if self.events_path and not record(self.events_path, level, kind, text, label, what):
            self.log.warning("could not write %s", self.events_path)

    def check(self):
        now = self.now()
        for spec in self.jobs:
            st = self.states[spec.label]
            logs, acts = judge(st, spec, self.observe(spec), now, busy=lambda: busy_reason(service_status(self.get)[0]))
            for level, kind, text in logs:
                self.event(level, kind, text, label=spec.label)
            for act in acts:
                self._act(act, now)
        self._report(now)
        self._write_state(now)

    def _report(self, now):
        """The status report: each job's summary. Written when one changes, and as a heartbeat HEARTBEAT_SEC after the last
        one otherwise, so the events file is not written on every check."""
        rows = [(label, st.summary, st.detail) for label, st in self.states.items()]
        key = tuple((label, summary) for label, summary, _ in rows)
        changed = key != self.report_key
        if not changed and self.report_at is not None and now - self.report_at < HEARTBEAT_SEC:
            return
        text = "; ".join(f"{label} {summary}" + (f" ({detail})" if detail else "") for label, summary, detail in rows)
        self.event("info", "report", ("status: " if changed else "status (heartbeat): ") + text)
        self.report_key, self.report_at = key, now

    def _act(self, act, now):
        kind, label, reason = act
        what = "restart" if kind == "restart" else "audio restart"
        if not self.act:
            self.event("warning", "action", f"dry run: would {what} {label}: {reason}", label=label, what=what)
        elif kind == "restart" and not self._restart(label, reason):
            return
        elif kind == "audio" and not self._audio_restart(reason):
            return
        self.last_action = {"at": now, "what": what, "label": label, "reason": reason, "dry_run": not self.act}

    def _restart(self, label, reason):
        L = self.process(label)
        if L is None or not L.loaded:  # stopped since the check: the app must not be asked to bring it back
            self.event("info", "state", f"not restarting {label}: it was stopped since the check, or the app is quitting",
                       label=label)
            return False
        self.event("warning", "action", f"restarting {label}: {reason}", label=label, what="restart")
        err = self.kick(label)
        if err:
            self.event("warning", "error", f"restart of {label} failed: {err}", label=label)
            return False
        return True

    def _audio_restart(self, reason):
        status, _, err = self.get(SERVICE_URL + "/v1/audio/restart", method="POST", data=b"")
        if status == 200:
            self.event("warning", "action", f"restarting the audio engine: {reason}", label=SERVICE_LABEL,
                       what="audio restart")
            return True
        why = err or f"HTTP {status}"
        self.event("warning", "error", f"audio restart failed ({why}): {reason}", label=SERVICE_LABEL)
        return False

    def _write_state(self, now):
        data = {"checked": now, "pid": os.getpid(), "interval": INTERVAL_SEC, "dry_run": not self.act,
                "jobs": {label: {"summary": st.summary, "detail": st.detail, "fails": st.fails, "restarts": st.restarts}
                         for label, st in self.states.items()},
                "last_action": self.last_action}
        try:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            tmp = self.state_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(data, f)
            os.replace(tmp, self.state_path)
        except OSError as e:
            self.event("warning", "error", f"could not write {self.state_path}: {e}")


def read_state(path=None):
    """The last check the watchdog wrote, or None (not written yet, or unreadable)."""
    try:
        with open(path or STATE_PATH) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def summary(path=STATE_PATH, now=None):
    """One line for `make status`: when the watchdog last checked, and what each job is."""
    now = time.time() if now is None else now
    st = read_state(path)
    if st is None:
        return "watchdog: not reporting (make watchdog-restart)"
    jobs = "; ".join(f"{label} {j.get('summary')}" for label, j in (st.get("jobs") or {}).items())
    return (f"watchdog: checked {_ago(now - float(st.get('checked', now)))} ago; {jobs}"
            + (" (dry run)" if st.get("dry_run") else ""))


def orphaned(app):
    """The app is gone (a crash, a force quit). The other children stop by themselves; one that hangs can't, so it is killed
    here once they have had their time. Then this process ends: launchd starts the app again, with a new watchdog."""
    time.sleep(supervisor.GRACE_SEC + 1.0)
    supervisor.reap(parent=app, grace=0.0)  # this one too
    os._exit(0)


def main(argv=None):
    p = argparse.ArgumentParser(description="Keep Dispatch's processes running and answering.")
    p.add_argument("--dry-run", action="store_true", help="log what would be restarted; restart nothing")
    p.add_argument("--once", action="store_true", help="run one check and exit")
    p.add_argument("--summary", action="store_true", help="print the last check (for make status) and exit")
    args = p.parse_args(argv)
    if args.summary:
        print(summary())
        return 0
    logmod.setup(WATCHDOG_LOG)
    log = logmod.get("watchdog")
    supervisor.lifeline(orphaned)
    # only the app's own watchdog keeps the events the Activity tab shows: a dry run or --once is a test and writes none
    events = None if args.dry_run or args.once else EVENTS_PATH
    wd = Watchdog(act=not args.dry_run, log=log, events_path=events)
    wd.event("info", "state", f"watchdog started (pid {os.getpid()}): checking {', '.join(spec.label for spec in JOBS)} "
                              f"every {INTERVAL_SEC:.0f} s" + (" (dry run)" if args.dry_run else ""))
    if args.once:
        wd.check()
        return 0
    while True:
        try:
            wd.check()
        except Exception as e:  # noqa: BLE001 -- one bad check must not stop the watchdog
            log.exception("watchdog check failed")
            if events:
                record(events, "warning", "error", f"watchdog check failed: {type(e).__name__}: {str(e)[:160]}")
        time.sleep(INTERVAL_SEC)


if __name__ == "__main__":
    raise SystemExit(main())
