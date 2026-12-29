"""The app's children: the UI process (bundle.py) starts the voice service, the companion site and the watchdog, starts one
again when it ends, and stops them all when it quits. Stdlib only.

  local.dispatch           the voice service: Dispatch --service, the app's own executable
  local.dispatch-notes     the companion site: python -m dispatch.notes_viewer, in the checkout
  local.dispatch-watchdog  the watchdog: python -m dispatch.watchdog, in the checkout

(The names are those of the LaunchAgents they used to be. The app itself is one: local.dispatch-ui.)

Who starts what again:
- launchd: the app, after a crash or a force quit (exit status not 0), never after a quit.
- the app (Supervisor): a child that ended. At once when it asked for it (exit 75) or was told to; otherwise after 1 s, then
  twice as long each time up to BACKOFF_MAX_SEC, until one has run for WELL_SEC.
- the watchdog: the service or the companion site when it runs but doesn't answer. It asks the app to restart it.

No child outlives the app:
- a quit sends each SIGTERM, and SIGKILL to what is left of its process group after GRACE_SEC;
- when the app dies without that (a crash, SIGKILL), each child sees its parent end and stops itself (lifeline), and the
  watchdog, which does nothing that can hang, then kills one that couldn't (reap);
- the app does the same at its start with what the copy before it left (children.json), before it starts its own.
Each child leads a process group of its own, so what it runs for itself (claude -p, osascript) goes with it. The agents' and
workers' screen sessions are sessions of their own: none of this reaches them.

Others ask the app over a unix socket beside its lock file, one line of JSON each way ({"do": "restart", "name": ...}):
the watchdog, the companion site, the Status tab, and the Makefile through the command line:

  python -m dispatch.supervisor status | start|stop|restart <name> | show | quit
"""
import json
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

from . import log as logmod

APP = "local.dispatch-ui"  # the app's own LaunchAgent
SERVICE, NOTES, WATCHDOG = "local.dispatch", "local.dispatch-notes", "local.dispatch-watchdog"
SHORT = {"service": SERVICE, "notes": NOTES, "watchdog": WATCHDOG}  # the names on the command line

UI_LOCK = os.environ.get("DISPATCH_UI_LOCK") or os.path.expanduser("~/Library/Caches/com.ian.dispatch/ui.lock")
RUN_DIR = os.path.dirname(UI_LOCK)
SOCKET = os.path.join(RUN_DIR, "app.sock")
CHILDREN = os.path.join(RUN_DIR, "children.json")  # the running children, for whoever finds them without their app
PARENT_ENV = "DISPATCH_PARENT"  # the app's pid, given to each child

RESTART_EXIT = 75  # a child that ends with this wants to be started again now (POST /v1/service/restart)
GRACE_SEC = 5.0  # from SIGTERM to SIGKILL
BACKOFF_MAX_SEC = 60.0
WELL_SEC = 60.0  # one that ran this long starts again after 1 s
ASK_SEC = 15.0  # a restart answers when the old process is gone, which takes GRACE_SEC at most

log = logmod.get("app")


@dataclass(frozen=True)
class Spec:
    name: str
    argv: tuple
    cwd: str | None = None
    output: str | None = None  # the file for its stdout and stderr: what its own log doesn't get, such as a crash
    drop_env: tuple = ()


def specs(checkout, executable=None, logs=None):
    """The app's children. checkout: the folder the repo is in, where the companion site and the watchdog run from."""
    checkout = str(checkout)
    logs = logs or os.path.expanduser("~/Library/Logs")
    python = os.path.join(checkout, ".venv/bin/python")
    ours = ("PYTHONDONTWRITEBYTECODE",)  # set by launcher.c for the bundle, whose signature a .pyc would break
    return (Spec(SERVICE, (executable or sys.executable, "--service"), checkout, f"{logs}/dispatch.stderr.log"),
            Spec(NOTES, (python, "-m", "dispatch.notes_viewer"), checkout, f"{logs}/dispatch-notes.stderr.log", ours),
            Spec(WATCHDOG, (python, "-m", "dispatch.watchdog"), checkout, f"{logs}/dispatch-watchdog.stderr.log", ours))


# -- processes ------------------------------------------------------------------------------------------------------------

def born(pid):
    """When process pid started, as ps says it, or "" when there is none: a pid alone may be another process by now."""
    try:
        return subprocess.run(["/bin/ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True, timeout=5,
                              env={"LC_ALL": "C", "TZ": "UTC"}, close_fds=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def signal_group(pgid, sig):
    """Send sig to a process group. False when there is none."""
    try:
        os.killpg(pgid, sig)
        return True
    except OSError:
        return False


def reap(parent=None, path=None, grace=GRACE_SEC):
    """Stop the children that an app which is gone left behind: those in children.json that are still the same processes.
    Returns when they are gone. parent: only if they are that app's (another may have started since)."""
    try:
        with open(path or CHILDREN, encoding="utf-8") as f:
            data = json.load(f)
        if parent is not None and data["parent"] != parent:
            return []
        left = [(c["name"], int(c["pid"])) for c in data["children"] if c["born"] and born(c["pid"]) == c["born"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 2.0)):
        for name, pid in left:
            signal_group(pid, sig)
        until = time.monotonic() + wait
        while time.monotonic() < until and any(_there(pid) for _, pid in left):
            time.sleep(0.05)
    return [name for name, _ in left]


def _there(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def lifeline(orphaned=None):
    """Called by each child as it starts: when the app that started it is gone, stop (orphaned(the app's pid) instead when
    given). A copy that the app didn't start (by hand, a test) goes on by itself."""
    try:
        parent = int(os.environ.pop(PARENT_ENV, 0))  # not for what this process starts
    except ValueError:
        return
    if parent and os.getppid() in (parent, 1):  # 1: the app is gone already
        threading.Thread(target=_watch, args=(parent, orphaned or _leave), name="lifeline", daemon=True).start()


def _watch(parent, orphaned):
    kq = select.kqueue()
    ended = select.kevent(parent, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)
    while os.getppid() == parent:
        try:
            kq.control([ended], 1, 30.0)
        except OSError:  # gone between the two
            time.sleep(0.05)
    log.warning("the app (pid %d) is gone: stopping", parent)
    orphaned(parent)


def _leave(_parent):
    group = os.getpgrp() == os.getpid()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if group:
            signal_group(os.getpid(), sig)
        else:
            os.kill(os.getpid(), sig)
        time.sleep(GRACE_SEC)


# -- the supervisor -------------------------------------------------------------------------------------------------------

@dataclass
class Child:
    spec: Spec
    wanted: bool = True  # False: stopped by hand, until started or the app's next start
    asked: bool = False  # a start or restart was asked for: no waiting
    proc: subprocess.Popen | None = None
    born: str = ""
    started: float | None = None
    crashes: int = 0  # ends nobody asked for, since the app started
    last_exit: int | None = None  # of the last of those (negative: the signal)
    last_exit_at: float | None = None
    quick: int = 0  # those in a row that came before WELL_SEC
    next_at: float | None = None  # when it is started again, while it waits
    error: str | None = None  # why it could not be started
    thread: threading.Thread | None = field(default=None, repr=False)

    def view(self):
        state = ("running" if self.proc else "stopped" if not self.wanted else "waiting" if self.next_at else "starting")
        return {"name": self.spec.name, "state": state, "wanted": self.wanted, "pid": self.proc.pid if self.proc else None,
                "started": self.started if self.proc else None, "crashes": self.crashes, "last_exit": self.last_exit,
                "last_exit_at": self.last_exit_at, "next_at": self.next_at, "error": self.error}


class Supervisor:
    """Runs the children, one thread each, and answers on the socket. show and quit are the app's (bundle.py)."""

    def __init__(self, children, run_dir=RUN_DIR, show=None, quit=None, version="", grace=GRACE_SEC,
                 backoff_max=BACKOFF_MAX_SEC, well=WELL_SEC):
        self.children = {s.name: Child(s) for s in children}
        self.socket_path, self.list_path = os.path.join(run_dir, "app.sock"), os.path.join(run_dir, "children.json")
        self.show, self.quit, self.version = show, quit, version
        self.grace, self.backoff_max, self.well = grace, backoff_max, well
        self.cond = threading.Condition()
        self.closing = False
        self.closed = threading.Event()
        self.server = None

    def start(self):
        """Answer on the socket and start every child, once what an app before this one left is gone."""
        os.makedirs(os.path.dirname(self.socket_path), exist_ok=True)
        self._listen()
        threading.Thread(target=self._serve, name="app-socket", daemon=True).start()
        threading.Thread(target=self._begin, name="children", daemon=True).start()

    def _begin(self):
        left = reap(path=self.list_path, grace=self.grace)
        if left:
            log.warning("stopped what the app before this one left running: %s", ", ".join(left))
        with self.cond:
            if self.closing:
                return
            for c in self.children.values():
                c.thread = threading.Thread(target=self._run, args=(c,), name=c.spec.name, daemon=True)
                c.thread.start()

    def _run(self, c):
        """One child: start it, wait for its end, and again."""
        while True:
            with self.cond:
                self.cond.wait_for(lambda: self.closing or c.wanted)
                if self.closing:
                    return
                c.asked, c.next_at = False, None
                proc = self._spawn(c)
                self.cond.notify_all()
            code = proc.wait() if proc else None
            with self.cond:
                now = time.time()
                if proc:
                    signal_group(proc.pid, signal.SIGKILL)  # what it ran for itself
                    ran = now - c.started
                    c.proc = None
                    self._write_list()
                    self.cond.notify_all()
                    if self.closing or not c.wanted:
                        log.info("%s stopped", c.spec.name)
                        continue
                    if c.asked or code == RESTART_EXIT:
                        log.info("%s ended to be started again", c.spec.name)
                        c.quick = 0
                        continue
                    if ran >= self.well:
                        c.quick = 0
                    c.crashes, c.last_exit, c.last_exit_at = c.crashes + 1, code, now
                delay = min(self.backoff_max, 2.0 ** min(c.quick, 10))
                c.quick += 1
                c.next_at = now + delay
                log.warning("%s %s: starting it again in %.0f s", c.spec.name,
                            f"ended after {ran:.0f} s with {code}" if proc else f"could not be started ({c.error})", delay)
                self.cond.wait_for(lambda: self.closing or c.asked or not c.wanted, timeout=delay)

    def _spawn(self, c):
        s = c.spec
        env = {k: v for k, v in os.environ.items() if k not in s.drop_env}
        env[PARENT_ENV] = str(os.getpid())
        try:
            out = open(s.output, "ab") if s.output else open(os.devnull, "wb")
            with out:
                c.proc = subprocess.Popen(s.argv, cwd=s.cwd, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                          stderr=subprocess.STDOUT, process_group=0)
        except OSError as e:
            c.proc, c.error = None, str(e)
            return None
        c.error, c.started, c.born = None, time.time(), born(c.proc.pid)
        self._write_list()
        log.info("%s started (pid %d)", s.name, c.proc.pid)
        return c.proc

    def _write_list(self):
        data = {"parent": os.getpid(), "children": [{"name": c.spec.name, "pid": c.proc.pid, "born": c.born}
                                                    for c in self.children.values() if c.proc]}
        try:
            with open(self.list_path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(self.list_path + ".tmp", self.list_path)
        except OSError as e:
            log.warning("could not write %s: %s", self.list_path, e)

    # -- what can be asked of it

    def _end(self, *children):
        """End the processes these children have now: SIGTERM, then SIGKILL after the grace. Called with the lock held."""
        procs = [(c, c.proc) for c in children if c.proc]
        def going():
            return [(c, p) for c, p in procs if c.proc is p]
        for _, p in procs:
            try:
                os.kill(p.pid, signal.SIGTERM)  # it ends what it runs itself
            except OSError:
                pass
        if not self.cond.wait_for(lambda: not going(), timeout=self.grace):
            for c, p in going():
                log.warning("%s did not stop in %.0f s: killed", c.spec.name, self.grace)
                signal_group(p.pid, signal.SIGKILL)
            self.cond.wait_for(lambda: not going(), timeout=2.0)

    def act(self, do, name):
        """start, stop or restart a child. Returns an error text or None, when the old process is gone."""
        c = self.children.get(SHORT.get(name, name))
        if c is None:
            return f"no child {name!r}"
        with self.cond:
            if self.closing:
                return "Dispatch is quitting"
            log.info("%s: %s asked for", c.spec.name, do)
            if do == "stop":
                c.wanted = False
            else:
                if do == "start" and c.proc:
                    return None
                c.wanted, c.asked, c.error = True, True, None
            self.cond.notify_all()
            old = c.proc
            self._end(c)
            if do != "stop":
                self.cond.wait_for(lambda: self.closing or (c.proc and c.proc is not old) or c.error, timeout=3.0)
                return c.error
            return None if c.proc is None else "it did not stop"

    def status(self):
        with self.cond:
            return {"ok": True, "pid": os.getpid(), "version": self.version, "quitting": self.closing,
                    "children": [c.view() for c in self.children.values()]}

    def shutdown(self):
        """Stop every child, for good, and stop answering. Returns when they are gone."""
        with self.cond:
            first, self.closing = not self.closing, True
            self.cond.notify_all()
            if first:
                log.info("stopping: %s", ", ".join(c.spec.name for c in self.children.values() if c.proc) or "no children")
                self._end(*self.children.values())
        if not first:
            self.closed.wait(self.grace + 3.0)
            return
        for path in (self.socket_path, self.list_path):
            try:
                os.unlink(path)
            except OSError:
                pass
        self.closed.set()
        log.info("every child has stopped")

    # -- the socket

    def _listen(self):
        try:
            os.unlink(self.socket_path)  # a dead app's: the lock file says that there is no other
        except OSError:
            pass
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(self.socket_path)
        os.chmod(self.socket_path, 0o600)
        server.listen(8)
        server.settimeout(30.0)
        self.server = server

    def _serve(self):
        while not self.closed.is_set():
            try:
                conn, _ = self.server.accept()
            except TimeoutError:
                if not self.closing and not os.path.exists(self.socket_path):  # it is in ~/Library/Caches
                    self.server.close()
                    self._listen()
                continue
            except OSError:
                time.sleep(1.0)
                continue
            threading.Thread(target=self._answer, args=(conn,), daemon=True).start()

    def _answer(self, conn):
        with conn:
            try:
                conn.settimeout(5.0)
                req = json.loads(conn.makefile("rb").readline(4096))
                conn.sendall(json.dumps(self._reply(req)).encode() + b"\n")
            except (OSError, ValueError, AttributeError) as e:
                log.warning("a request on the socket failed: %s", e)

    def _reply(self, req):
        do = req.get("do")
        if do == "status":
            return self.status()
        if do in ("start", "stop", "restart"):
            error = self.act(do, str(req.get("name")))
        elif do in ("show", "quit") and getattr(self, do):
            error = "Dispatch is quitting" if self.closing else getattr(self, do)()
        else:
            error = f"can't do {do!r}"
        return {"ok": not error, "error": error or None, "quitting": self.closing, "pid": os.getpid()}


# -- asking the app -------------------------------------------------------------------------------------------------------

def ask(do, name=None, timeout=ASK_SEC, path=None):
    """What the running app answers, a dict with "ok" and, when that is false, "error". OSError when there is no app."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path or SOCKET)
        s.sendall(json.dumps({"do": do, "name": name}).encode() + b"\n")
        line = s.makefile("rb").readline()
    try:
        return json.loads(line)
    except ValueError:
        raise OSError("the app gave no answer") from None


def child(name, ask=ask):
    """What the app says of one child (Child.view), or None when it has none of that name. OSError as for ask."""
    return next((c for c in ask("status", timeout=3.0).get("children", []) if c["name"] == name), None)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    do, name = (args + ["", ""])[:2]
    if do not in ("status", "start", "stop", "restart", "show", "quit") or bool(name) != (do in ("start", "stop", "restart")):
        print("usage: python -m dispatch.supervisor status | start|stop|restart service|notes|watchdog | show | quit",
              file=sys.stderr)
        return 2
    try:
        r = ask(do, name or None)
    except OSError:
        print("Dispatch isn't running")
        return 0 if do == "quit" else 1
    if not r.get("ok"):
        print(f"could not {do} {name}".rstrip() + f": {r.get('error')}", file=sys.stderr)
        return 1
    if do == "status":
        print(f"{APP}: running, pid {r['pid']}" + (" (quitting)" if r["quitting"] else ""))
        for c in r["children"]:
            print(f"  {c['name']}: {c['state']}" + (f", pid {c['pid']}" if c["pid"] else "")
                  + (f", ended by itself {c['crashes']}x (last exit code {c['last_exit']})" if c["crashes"] else "")
                  + (f", {c['error']}" if c["error"] else ""))
    elif do == "quit":
        until = time.monotonic() + GRACE_SEC + 5.0
        while time.monotonic() < until and _there(r["pid"]):
            time.sleep(0.1)
        if _there(r["pid"]):
            print("Dispatch is still quitting", file=sys.stderr)
            return 1
        print("Dispatch has quit")
    else:
        print({"show": "shown"}.get(do) or f"{name}: {do} done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
