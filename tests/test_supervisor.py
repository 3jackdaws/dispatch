"""The app's children (dispatch/supervisor.py), with small stand-in processes in a folder of their own: started, started
again, stopped with the app, and never left behind when it is killed. Nothing here touches the real app, its ports or
launchd."""
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from dispatch import supervisor as sv

ROOT = Path(__file__).resolve().parents[1]

# A child: holds a port, starts a helper and a detached session of its own, and writes their pids down
CHILD = r"""
import os, signal, socket, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from dispatch import supervisor
folder, mode, port = sys.argv[2], sys.argv[3], int(sys.argv[4])
if mode == "stubborn":  # as a service that hangs with the interpreter's lock held: no signal handler and no thread runs
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
elif mode == "watchdog":
    supervisor.GRACE_SEC = 0.5
    from dispatch import watchdog
    supervisor.lifeline(watchdog.orphaned)
else:
    supervisor.GRACE_SEC = 0.5
    supervisor.lifeline()
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", port)); s.listen()
sleep = [sys.executable, "-c", "import time; time.sleep(60)"]
helper = subprocess.Popen(sleep)
detached = subprocess.Popen(sleep, start_new_session=True)
with open(os.path.join(folder, mode + ".tmp"), "w") as f:
    f.write(f"{os.getpid()} {helper.pid} {detached.pid} {os.environ.get('DISPATCH_PARENT')}")
os.replace(os.path.join(folder, mode + ".tmp"), os.path.join(folder, mode))
time.sleep(60)
"""

# An app: a supervisor in a process of its own, to be killed
APP = r"""
import json, sys, time
sys.path.insert(0, sys.argv[1])
from dispatch import supervisor
specs = [supervisor.Spec(n, tuple(a)) for n, a in json.loads(sys.argv[3])]
supervisor.Supervisor(specs, sys.argv[2], grace=0.5).start()
time.sleep(60)
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def until(what, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = what()
        if got:
            return got
        time.sleep(0.02)
    raise AssertionError("it did not happen in time")


def alive(pid):
    r = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
    return bool(r.stdout.strip()) and not r.stdout.strip().startswith("Z")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.dir = tmp.name
        self.addCleanup(tmp.cleanup)
        self.pids = set()
        self.addCleanup(self.kill)
        self.sup = None

    def kill(self):
        if self.sup:
            self.sup.shutdown()
        for pid in self.pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def child(self, mode="plain", port=None):
        return (mode, (sys.executable, "-c", CHILD, str(ROOT), self.dir, mode, str(port or free_port())))

    def supervise(self, *children, **kw):
        self.sup = sv.Supervisor([sv.Spec(n, a) for n, a in children], self.dir, **{"grace": 0.5, **kw})
        self.sup.start()
        return self.sup

    def pids_of(self, mode="plain", other_than=None):
        """(the child, its helper, its detached session) once it has written them down."""
        def read():
            try:
                pids = [int(p) for p in (Path(self.dir) / mode).read_text().split()[:3]]
            except OSError:
                return None
            return pids if pids[0] != other_than else None
        pids = until(read)
        self.pids.update(pids)
        return pids

    def ask(self, do, name=None):
        return sv.ask(do, name, path=os.path.join(self.dir, "app.sock"))

    def view(self, name="plain"):
        return next(c for c in self.ask("status")["children"] if c["name"] == name)


class Running(Base):
    def test_a_quit_stops_every_child_and_its_helpers_and_leaves_detached_sessions(self):
        port = free_port()
        self.supervise(self.child(port=port), self.child("stubborn"))
        plain, stubborn = self.pids_of(), self.pids_of("stubborn")
        self.assertEqual(self.view()["pid"], plain[0])
        self.sup.shutdown()
        for pid in (*plain[:2], *stubborn[:2]):
            self.assertFalse(alive(pid))
        for pids in (plain, stubborn):
            self.assertTrue(alive(pids[2]), "the agents' screen sessions go on")
        with socket.socket() as s:
            s.bind(("127.0.0.1", port))  # free again
        self.assertRaises(OSError, self.ask, "status")
        self.assertEqual(sorted(p.name for p in Path(self.dir).iterdir()), ["plain", "stubborn"])

    def test_the_childs_own_children_dont_get_the_apps_pid(self):
        self.supervise(self.child())
        self.pids_of()
        self.assertEqual((Path(self.dir) / "plain").read_text().split()[3], "None")

    def test_one_that_dies_is_started_again_and_counted(self):
        self.supervise(self.child())
        first = self.pids_of()
        os.kill(first[0], signal.SIGKILL)
        second = self.pids_of(other_than=first[0])
        until(lambda: not alive(first[1]))
        v = self.view()
        self.assertEqual((v["pid"], v["crashes"], v["last_exit"], v["state"]), (second[0], 1, -9, "running"))

    def test_restart_stop_and_start_of_one_leave_the_other(self):
        self.supervise(self.child(), self.child("stubborn"))
        first, other = self.pids_of(), self.pids_of("stubborn")
        self.assertTrue(self.ask("restart", "plain")["ok"])
        self.assertFalse(alive(first[0]))
        second = self.pids_of(other_than=first[0])
        self.assertTrue(self.ask("restart", "stubborn")["ok"], "one that hangs is killed")
        self.assertFalse(alive(other[0]))
        third = self.pids_of("stubborn", other_than=other[0])
        self.assertTrue(self.ask("stop", "plain")["ok"])
        self.assertFalse(alive(second[0]))
        time.sleep(0.3)
        self.assertEqual((self.view()["state"], self.view()["crashes"]), ("stopped", 0))
        self.assertTrue(self.ask("start", "plain")["ok"])
        self.assertTrue(self.ask("start", "plain")["ok"], "already started is fine")
        self.pids_of(other_than=second[0])
        self.assertTrue(alive(third[0]))

    def test_exit_75_starts_again_at_once_and_other_ends_wait_longer_each_time(self):
        log = os.path.join(self.dir, "times")
        again = lambda code: (sys.executable, "-c", f"import sys, time; open({log!r}, 'a').write('x'); sys.exit({code})")
        self.supervise(("asks", again(sv.RESTART_EXIT)))
        until(lambda: os.path.exists(log) and os.path.getsize(log) >= 3, timeout=5)
        self.assertEqual(self.view("asks")["crashes"], 0)
        self.sup.shutdown()
        os.unlink(log)
        self.supervise(("fails", again(1)), ("missing", ("/nonexistent/program",)))
        until(lambda: self.view("fails")["crashes"] == 2)  # after 1 s
        v = self.view("fails")
        self.assertEqual((v["state"], v["last_exit"]), ("waiting", 1))
        self.assertGreater(v["next_at"] - time.time(), 1.0)  # 2 s now
        self.assertIn("/nonexistent/program", self.view("missing")["error"])

    def test_what_cannot_be_done_is_said(self):
        shown = []
        self.supervise(show=lambda: shown.append(1))
        self.assertIn("no child", self.ask("restart", "nothing")["error"])
        self.assertFalse(self.ask("bootout")["ok"])
        self.assertFalse(self.ask("quit")["ok"], "this one was given no way to quit")
        self.assertTrue(self.ask("show")["ok"])
        self.assertEqual(shown, [1])
        self.assertEqual(os.stat(os.path.join(self.dir, "app.sock")).st_mode & 0o777, 0o600)


class Killed(Base):
    """The app is killed with no chance to stop anything."""

    def app(self, *children):
        p = subprocess.Popen([sys.executable, "-c", APP, str(ROOT), self.dir, json.dumps(children)])
        self.pids.add(p.pid)
        self.addCleanup(p.wait)
        return p

    def test_the_children_stop_by_themselves(self):
        app = self.app(self.child())
        pids = self.pids_of()
        app.kill()
        until(lambda: not alive(pids[0]) and not alive(pids[1]), timeout=5)
        self.assertTrue(alive(pids[2]))

    def test_the_watchdog_kills_one_that_hangs(self):
        with mock.patch.dict(os.environ, {"DISPATCH_UI_LOCK": os.path.join(self.dir, "ui.lock")}):
            app = self.app(self.child("stubborn"), self.child("watchdog"))
        hung, dog = self.pids_of("stubborn"), self.pids_of("watchdog")
        until(lambda: len(json.loads((Path(self.dir) / "children.json").read_text())["children"]) == 2)
        app.kill()
        until(lambda: not alive(hung[0]) and not alive(dog[0]))
        self.assertTrue(alive(hung[2]))

    def test_the_next_app_stops_what_is_left_before_it_starts_its_own(self):
        port = free_port()
        app = self.app(self.child("stubborn", port))
        hung = self.pids_of("stubborn")
        app.kill()
        app.wait()
        self.assertTrue(alive(hung[0]))
        self.supervise(self.child("stubborn", port))  # it has the same port
        self.pids_of("stubborn", other_than=hung[0])
        self.assertFalse(alive(hung[0]))

    def test_a_pid_that_is_another_process_by_now_is_left_alone(self):
        p = subprocess.Popen(["/bin/sleep", "60"], process_group=0)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)  # first
        path = Path(self.dir) / "children.json"
        for data in ({"parent": 1, "children": [{"name": "x", "pid": p.pid, "born": "Mon Jan  1 00:00:00 2001"}]},
                     {"parent": 1, "children": [{"name": "x", "pid": p.pid, "born": ""}]}, {"children": 5}, []):
            path.write_text(json.dumps(data))
            self.assertEqual(sv.reap(path=str(path), grace=0.1), [])
        path.write_text(json.dumps({"parent": 1, "children": [{"name": "x", "pid": p.pid, "born": sv.born(p.pid)}]}))
        self.assertEqual(sv.reap(parent=2, path=str(path)), [], "another app's")
        self.assertIsNone(p.poll())


class Lifeline(unittest.TestCase):
    def test_a_copy_the_app_did_not_start_goes_on_by_itself(self):
        with mock.patch.object(sv.threading, "Thread") as thread:
            for value in ("", "x", str(os.getpid())):  # its parent is another process
                with mock.patch.dict(os.environ, {sv.PARENT_ENV: value} if value else {}):
                    sv.lifeline()
                    self.assertNotIn(sv.PARENT_ENV, os.environ)
            thread.assert_not_called()


class Command(unittest.TestCase):
    def run_main(self, *args, answer=None):
        with mock.patch.object(sv, "ask", side_effect=answer or ConnectionRefusedError) as ask, mock.patch("builtins.print"):
            return sv.main(list(args)), ask

    def test_no_app_is_fine_for_quit_only(self):
        self.assertEqual(self.run_main("quit")[0], 0)
        self.assertEqual(self.run_main("status")[0], 1)

    def test_a_child_is_named_where_one_is_needed(self):
        for args in (("restart",), ("status", "notes"), ("bootout",), ()):
            self.assertEqual(self.run_main(*args)[0], 2)
        rc, ask = self.run_main("restart", "notes", answer=lambda *a: {"ok": True})
        self.assertEqual((rc, ask.call_args[0]), (0, ("restart", "notes")))


class Children(unittest.TestCase):
    def test_the_apps_children(self):
        specs = {s.name: s for s in sv.specs("/x/dispatch", "/A/Dispatch", "/logs")}
        self.assertEqual(specs[sv.SERVICE].argv, ("/A/Dispatch", "--service"))
        self.assertEqual(specs[sv.NOTES].argv, ("/x/dispatch/.venv/bin/python", "-m", "dispatch.notes_viewer"))
        self.assertEqual(specs[sv.WATCHDOG].argv, ("/x/dispatch/.venv/bin/python", "-m", "dispatch.watchdog"))
        self.assertEqual({s.cwd for s in specs.values()}, {"/x/dispatch"})


if __name__ == "__main__":
    unittest.main()
