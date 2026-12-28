"""The simplified status beside the Voice tab's controls on an open phone (GET /api/voice/summary): a few rows, each ok,
warn or down with a few words, and what the service uses now.

The checks are the Mac's Status tab's own (dispatch/status.py, the service's GET /v1/status), brought together by what they
are about. Only fixed words and counts leave here: a check's own text can hold paths, addresses and log lines, so it is
matched, never passed on. Memory and CPU are the main service's process, read from here (proc_pid_rusage), and the GPU is
the whole Mac's (ioreg); none of it needs root, or anything of the service.

Nothing is read in the request: a thread does it while a page asks, and ends when none has for a while.
"""
import ctypes
import re
import subprocess
import threading
import time

from .. import memory
from . import voice_control

CHECKS_SEC = 30.0  # the checks are run again after this (some go over the network)
LOAD_SEC = 5.0  # memory, CPU and GPU: also the time the CPU's percentage is over
FIRST_SEC = 1.0  # the first time it is over this, so the page has a number soon
IDLE_SEC = 25.0  # no page asked for this long: the thread ends
RANK = {"ok": 0, "off": 0, "warn": 1, "down": 2}
NAMES = {"voice": "Voice service", "watchdog": "Watchdog", "notes": "Notes site", "home": "Home Assistant",
         "models": "Speech models", "log": "Service log", "hud": "HUD"}
ONLY_IN_TROUBLE = ("log", "hud")
SPEECH = re.compile(r"speech|voice|VAD|Kokoro|Parakeet|Canary", re.I)


def row_of(group, name):
    """Which row a check belongs to, or None: an endpoint's state is in the tab's own list."""
    if name.startswith("Endpoint "):
        return None
    if group == "Launch agents":
        return {"local.dispatch": "voice", "local.dispatch-notes": "notes", "local.dispatch-watchdog": "watchdog",
                "local.dispatch-ui": "hud"}.get(name)
    if group == "Service":
        return "models" if SPEECH.search(name) else "voice"
    return {"Watchdog": "watchdog", "Notes viewer": "notes", "House agent": "home", "Home Assistant": "home",
            "Logs": "log"}.get(group)


# row -> [(what its check says, the words for it)], the first that matches; the last word is for anything else
TROUBLE = {
    "voice": [("not loaded", "stopped"), ("not running", "not running"), ("last exit code", "ended badly last time")],
    "watchdog": [("not reporting|has stopped|not loaded|not running", "not checking"), ("", "a service is failing")],
    "notes": [("not reachable|HTTP", "not reachable from outside")],
    "home": [("not reachable", "not reachable"), ("refused", "refuses its token"), ("no token", "has no token"),
             ("failed", "the last request failed"), ("not found", "Claude Code isn't found")],
    "models": [("failed", "one failed to load"), ("DISPATCH_NO_VOICE", "switched off"), ("loading", "loading"),
               ("not loaded", "one isn't loaded")],
}
WELL = {"voice": "running", "watchdog": "watching", "notes": "reachable", "home": "connected", "models": "loaded"}


def words(key, status, detail):
    """A row's few words, from its worst check."""
    if status == "ok":
        return WELL.get(key, "")
    if key == "log":
        m = re.match(r"(\d+) error", detail)
        return f"{m.group(1)} error{'' if m.group(1) == '1' else 's'} in the last hour" if m else "can't be read"
    for pattern, say in TROUBLE.get(key, ()):
        if re.search(pattern, detail):
            return say
    return "needs a look"


def rows(status):
    """[{key, name, status, say}] from the service's GET /v1/status, in NAMES' order."""
    worst = {}
    for group in status.get("groups", []):
        for it in group.get("items", []):
            key = row_of(group.get("name"), str(it.get("name", "")))
            st = it.get("status") if it.get("status") in ("ok", "warn", "down") else "warn"
            if key and (key not in worst or RANK[st] > RANK[worst[key][0]]):
                worst[key] = (st, str(it.get("detail", "")))
    out = []
    for key, name in NAMES.items():
        if key in ONLY_IN_TROUBLE and worst.get(key, ("ok",))[0] == "ok":
            continue
        st, detail = worst.get(key, ("off", ""))
        out.append({"key": key, "name": name, "status": st, "say": "not known" if st == "off" else words(key, st, detail)})
    return out


def rows_without_service(is_loaded):
    """The rows when the service doesn't answer: only what can be seen from here."""
    from .. import status as checks
    dog = checks.watchdog_check()
    known = {"voice": ("down", "not answering" if is_loaded else "stopped"), "notes": ("ok", "running"),
             "watchdog": (dog["status"], words("watchdog", dog["status"], dog["detail"]))}
    return [{"key": k, "name": n, "status": known.get(k, ("off", ""))[0], "say": known.get(k, ("", "not known"))[1]}
            for k, n in NAMES.items() if k not in ONLY_IN_TROUBLE]


# -- what the service uses

class _Timebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


def used(pid):
    """(footprint in bytes, CPU seconds so far) of process pid, as Activity Monitor has them, or None."""
    try:
        lib = ctypes.CDLL("/usr/lib/libSystem.dylib")
        use, base = memory._Usage(), _Timebase()
        if lib.proc_pid_rusage(int(pid), 0, ctypes.byref(use)) or lib.mach_timebase_info(ctypes.byref(base)):
            return None
        return use.phys_footprint, (use.user_time + use.system_time) * base.numer / base.denom / 1e9
    except (OSError, AttributeError, TypeError, ValueError, ZeroDivisionError):
        return None


def gpu_percent(run=subprocess.run):
    """How busy the Mac's GPU is now, 0 to 100, or None."""
    try:
        r = run(["/usr/sbin/ioreg", "-r", "-d", "1", "-c", "IOAccelerator"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    found = [int(n) for n in re.findall(r'"Device Utilization %"=(\d+)', r.stdout)]
    return min(100, max(found)) if found else None


def load_rows(now, before, gpu):
    """The rows for memory, CPU and GPU. now and before: (time, pid, footprint, CPU seconds) or None. CPU is the share of
    one core since before, as in Activity Monitor (it can pass 100 %); its value is None until there are two readings."""
    out = []
    if now:
        t, pid, foot, cpu = now
        over = foot > memory.WARN_GB * memory.GB
        out.append({"key": "memory", "name": "Memory", "status": "warn" if over else "ok", "value": f"{foot / memory.GB:.1f} GB",
                    "say": f"over {memory.WARN_GB:.0f} GB" if over else ""})
        percent = None
        if before and before[1] == pid and t > before[0]:
            percent = f"{max(0.0, (cpu - before[3]) / (t - before[0]) * 100):.0f}%"
        out.append({"key": "cpu", "name": "CPU", "status": "ok", "value": percent, "say": ""})
    if gpu is not None:
        out.append({"key": "gpu", "name": "GPU", "status": "ok", "value": f"{gpu}%", "say": ""})
    return out


class Reader:
    """Reads in a thread while asked for. get() never waits."""

    def __init__(self):
        self.lock = threading.Lock()
        self.asked = 0.0
        self.thread = None
        self.checks = None  # rows, or None before the first
        self.load = None

    def get(self):
        with self.lock:
            self.asked = time.monotonic()
            if self.thread is None:
                self.checks = self.load = None  # what was read for a page an hour ago says nothing; the page has its own copy
                self.thread = threading.Thread(target=self._loop, name="summary", daemon=True)
                self.thread.start()
            return {"checks": self.checks, "load": self.load}

    def _loop(self):
        checker, next_checks, before = None, 0.0, None
        while True:
            if (checker is None or not checker.is_alive()) and time.monotonic() >= next_checks:
                next_checks = time.monotonic() + CHECKS_SEC
                checker = threading.Thread(target=self._check, daemon=True)  # it can take seconds: the numbers don't wait
                checker.start()
            pid = voice_control.loaded()[2]
            use = used(pid) if pid else None
            now = (time.monotonic(), pid, *use) if use else None
            self.load = load_rows(now, before, gpu_percent())
            first, before = before is None, now
            time.sleep(FIRST_SEC if first else LOAD_SEC)
            with self.lock:
                if time.monotonic() - self.asked > IDLE_SEC:
                    self.thread = None
                    return

    def _check(self):
        try:
            code, body = voice_control._call("GET", "/v1/status", timeout=8.0)
            if code != 200:
                raise ValueError(code)
            self.checks = rows(body)
        except (OSError, ValueError, AttributeError, TypeError):
            self.checks = rows_without_service(voice_control.loaded()[0])


reader = Reader()
