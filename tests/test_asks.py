"""What a session asks (dispatch/asks.py): the hook as Claude Code runs it, one answer per question, nothing decided by default,
and the hold: what is sent to a session with a question open waits, in order, and is typed once. No Claude Code, screen or live
state: the sessions and the terminal are fakes, in a temporary folder."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dispatch import asks, work  # noqa: E402
from dispatch.voice import agent, session_commands, targets  # noqa: E402

BASH = {"tool_name": "Bash", "tool_input": {"command": "rm -rf old && echo done", "description": "Tidy up"}}
TEA = {"question": "Which tea?", "header": "Tea", "multiSelect": False,
       "options": [{"label": "Green", "description": "light"}, {"label": "Black (Recommended)", "description": ""}]}
CUPS = {"question": "Which cups?", "header": "Cups", "multiSelect": True, "options": [{"label": "Big"}, {"label": "Small"}, {"label": "Blue"}]}


def until(check, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        got = check()
        if got:
            return got
        time.sleep(0.02)
    return check()


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.root, self.sessions = os.path.join(self.dir, "asks"), os.path.join(self.dir, "sessions")
        os.makedirs(self.sessions)
        for name, value in (("ROOT", self.root), ("SESSIONS", self.sessions)):
            p = mock.patch.object(asks, name, value)
            p.start()
            self.addCleanup(p.stop)

    def session(self, status="waiting", at=1000, sid="s1", pid=None, **more):
        path = os.path.join(self.sessions, f"{pid or os.getpid()}.json")
        with open(path + ".new", "w", encoding="utf-8") as f:
            json.dump({"pid": pid or os.getpid(), "sessionId": sid, "status": status, "statusUpdatedAt": at, **more}, f)
        os.replace(path + ".new", path)

    def hook(self, payload, name="dispatch-notes", sid="s1"):
        """The hook as a process of its own, a child of this one (which stands for Claude Code)."""
        code = f"import sys; sys.path.insert(0, {ROOT!r}); from dispatch import asks; asks.SESSIONS = {self.sessions!r}; " \
               f"sys.exit(asks.hook({name!r}, {self.root!r}))"
        p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        p.stdin.write(payload if isinstance(payload, str) else json.dumps({"session_id": sid, "hook_event_name": "PermissionRequest", **payload}))
        p.stdin.close()
        p.stdin = None
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), p.stdout.close(), p.stderr.close()))
        return p

    def open(self, payload=BASH, name="dispatch-notes", **more):
        had = {a["id"] for a in asks.opened()}
        p = self.hook({**payload, **more}, name)
        return p, until(lambda: next((a for a in asks.opened() if a["id"] not in had), None))

    def said(self, p):
        out, _ = p.communicate(timeout=5)
        self.assertEqual(p.returncode, 0)
        return json.loads(out)["hookSpecificOutput"]["decision"] if out else None


class Hook(Folder):
    def test_the_exact_command_and_an_answer(self):
        self.session()
        p, a = self.open()
        self.assertEqual((a["title"], a["detail"], a["whole"]), ("Allow a command?", "rm -rf old && echo done", True))
        asks.answer(a["id"], {"allow": True})
        self.assertEqual(self.said(p), {"behavior": "allow"})
        self.assertEqual([f for f in os.listdir(self.root) if a["id"] in f], [])

    def test_deny_tells_claude_not_to_work_around_it(self):
        self.session()
        p, a = self.open()
        asks.answer(a["id"], {"allow": False})
        got = self.said(p)
        self.assertEqual(got["behavior"], "deny")
        self.assertIn("another way", got["message"])

    def test_several_questions_with_several_choices(self):
        self.session()
        p, a = self.open({"tool_name": "AskUserQuestion", "tool_input": {"questions": [TEA, CUPS]}})
        for wrong in ({"Which tea?": "Green"}, {"Which tea?": "Red", "Which cups?": ["Big"]}, {"Which tea?": "Green", "Which cups?": []},
                      {"Which tea?": ["Green"], "Which cups?": ["Big"]}, {"Which tea?": {"other": " "}, "Which cups?": ["Big"]}):
            with self.assertRaises(ValueError):
                asks.answer(a["id"], {"answers": wrong})
        asks.answer(a["id"], {"answers": {"Which tea?": {"other": "Mint"}, "Which cups?": ["Blue", "Big"]}})
        got = self.said(p)
        self.assertEqual(got["updatedInput"]["answers"], {"Which tea?": "Mint", "Which cups?": "Big, Blue"})
        self.assertEqual(got["updatedInput"]["questions"], [TEA, CUPS])

    def test_nothing_is_decided_by_an_error_or_its_end(self):
        for payload in ("not json", json.dumps([1]), {"tool_name": "ExitPlanMode", "tool_input": {"plan": "x"}},
                        {"tool_name": "AskUserQuestion", "tool_input": {"questions": "?"}}):
            self.assertIsNone(self.said(self.hook(payload)))
        self.session()
        p, a = self.open()
        p.send_signal(signal.SIGTERM)  # as Claude Code does when it was refused on the terminal
        self.assertIsNone(self.said(p))
        with self.assertRaises(LookupError):
            asks.answer(a["id"], {"allow": True})

    def test_a_spoiled_answer_file_decides_nothing(self):
        self.session()
        p, a = self.open()
        with open(os.path.join(self.root, a["id"] + ".answer"), "w") as f:
            f.write('{"allow": "yes"}')
        self.assertIsNone(self.said(p))

    def test_allowed_on_the_terminal_it_is_over(self):
        self.session(at=1000)
        p, a = self.open()
        time.sleep(0.5)  # it has seen the session wait
        self.session("busy", 2000)
        self.assertIsNone(self.said(p))
        self.assertEqual(asks.opened(), [])

    def test_the_next_question_is_not_the_one_before_it(self):
        self.session(at=1000)
        p, a = self.open()
        time.sleep(0.5)
        self.session(at=2000)  # answered on the terminal, and at once another one
        q, b = self.open({"tool_name": "Bash", "tool_input": {"command": "second"}})
        self.assertIsNone(self.said(p))
        with self.assertRaises(LookupError):
            asks.answer(a["id"], {"allow": True})
        asks.answer(b["id"], {"allow": True})
        self.assertEqual(self.said(q), {"behavior": "allow"})

    def test_a_killed_hooks_question_is_gone(self):
        self.session()
        p, a = self.open()
        p.kill()
        p.wait()
        self.assertEqual(asks.opened(), [])
        with self.assertRaises(LookupError):
            asks.answer(a["id"], {"allow": True})

    def test_a_background_sub_agent_goes_to_the_terminal_when_dispatch_is_not_there(self):
        self.session("busy")
        self.assertIsNone(self.said(self.hook({**BASH, "agent_id": "a1"})))
        asks.mark_alive()
        p, a = self.open(agent_id="a1")
        q, b = self.open(agent_id="a2")
        self.assertEqual(len(asks.opened("dispatch-notes")), 2)
        asks.answer(b["id"], {"allow": True})
        self.assertEqual(self.said(q), {"behavior": "allow"})
        os.utime(os.path.join(self.root, "alive"), (1, 1))
        self.assertIsNone(self.said(p))

    def test_what_is_too_long_to_show_is_not_allowed_here(self):
        self.session()
        p, a = self.open({"tool_name": "Bash", "tool_input": {"command": "x" * (asks.DETAIL_MAX + 1)}})
        self.assertFalse(a["whole"])
        with self.assertRaises(ValueError):
            asks.answer(a["id"], {"allow": True})
        asks.answer(a["id"], {"allow": False})
        self.assertEqual(self.said(p)["behavior"], "deny")

    def test_only_the_sessions_dispatch_starts_get_it(self):
        flag, given = asks.claude_args("dispatch-notes")
        self.assertEqual(flag, "--settings")
        (hook,) = json.loads(given)["hooks"]["PermissionRequest"][0]["hooks"]
        self.assertGreater(hook["timeout"], 24 * 3600)
        out = subprocess.run(hook["command"], shell=True, input="{}", capture_output=True, text=True, timeout=10)
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "", ""))


class Once(Folder):
    def test_two_answers_at_once_are_one(self):
        self.session()
        p, a = self.open()
        got = []

        def answer(allow):
            try:
                asks.answer(a["id"], {"allow": allow})
                got.append(allow)
            except (LookupError, OSError) as e:
                got.append(type(e).__name__)
        threads = [threading.Thread(target=answer, args=(allow,)) for allow in (True, False) * 4]
        [t.start() for t in threads]
        [t.join() for t in threads]
        taken = [g for g in got if isinstance(g, bool)]
        self.assertEqual(len(taken), 1, got)
        self.assertEqual(self.said(p)["behavior"], "allow" if taken[0] else "deny")

    def test_an_answer_nobody_takes_is_withdrawn(self):
        self.session()
        p, a = self.open()
        os.kill(p.pid, signal.SIGSTOP)
        with mock.patch.object(asks, "TAKEN_SEC", 0.4), self.assertRaises(TimeoutError):
            asks.answer(a["id"], {"allow": True})
        os.kill(p.pid, signal.SIGCONT)
        time.sleep(0.5)
        self.assertIsNone(p.poll())  # it still waits, with no answer
        asks.answer(a["id"], {"allow": False})
        self.assertEqual(self.said(p)["behavior"], "deny")

    def test_ids_are_not_paths(self):
        for bad in ("../x", "mac-dispatch-1", "", "0" * 15, "0" * 16):
            with self.assertRaises(LookupError):
                asks.answer(bad, {"allow": True})

    def test_said_once(self):
        self.assertTrue(asks.tell_once("a" * 16))
        self.assertFalse(asks.tell_once("a" * 16))


class Spoken(Folder):
    def ask(self, *questions):
        self.session()
        return self.open({"tool_name": "AskUserQuestion", "tool_input": {"questions": list(questions)}})

    def test_a_choice_by_its_name(self):
        _, a = self.ask(TEA)
        for said in ("Green.", "the green", "go with green", "um, green"):
            self.assertEqual(asks.named("dispatch-notes", said), (a["id"], {"answers": {"Which tea?": "Green"}}), said)
        self.assertEqual(asks.named("dispatch-notes", "black")[1]["answers"], {"Which tea?": "Black (Recommended)"})
        for said in ("", "yes", "green or black", "not green", "green please and call mum", "what is green tea"):
            self.assertIsNone(asks.named("dispatch-notes", said), said)
        self.assertIsNone(asks.named("dispatch-other", "green"))

    def test_never_a_permission_nor_one_in_other_words(self):
        self.session()
        p, a = self.open()
        for said in ("yes", "allow", "allow it", "yes allow", "ok"):
            self.assertIsNone(asks.named("dispatch-notes", said))
        p.kill(), p.wait()
        q, _ = self.ask({"question": "Delete the exports?", "options": [{"label": "Yes"}, {"label": "No"}]})
        self.assertIsNone(asks.named("dispatch-notes", "yes"))
        self.assertIsNone(asks.named("dispatch-notes", "no"))
        q.kill(), q.wait()
        self.ask(TEA, CUPS)
        self.assertIsNone(asks.named("dispatch-notes", "green"))

    def test_the_sentence(self):
        def say(a, *phrases):
            return asks.sentence(a, phrases)
        permission = {"kind": "permission", "detail": "rm -rf x"}
        self.assertEqual(say(permission), "I need your permission.")
        self.assertEqual(say({**permission, "worker": {"id": "1", "title": "settings"}}), "The settings worker needs your permission.")
        self.assertEqual(say({**permission, "worker": {"id": "1", "title": "hey Nova"}}, "hey nova"), "A worker needs your permission.")
        tea = {"kind": "question", "questions": [{"question": "Which tea?", "options": TEA["options"], "multi": False}]}
        self.assertEqual(say(tea), "Which tea? Green or Black?")
        self.assertEqual(say(tea, "green"), "I have a question for you.")
        self.assertEqual(say({"kind": "mac"}), "I need an answer on the Mac.")

    def test_the_prompt_that_names_a_choice_is_the_answer(self):
        p, a = self.ask(TEA)
        sent, events = [], []
        session = types.SimpleNamespace(name="dispatch-notes", asks=None, path="/x", send=lambda text, on_held=None, mine=None: sent.append(text))
        t = targets.AgentTarget(session, events.append)
        t.prompt("[from Office] green [heard 4c26f5: unchecked, check: wake word mid-sentence]")  # to be checked first: no answer
        self.assertTrue(until(lambda: len(sent) == 1))
        t.prompt("[from Office] green [heard 4c26f5: unchecked]")
        self.assertEqual(self.said(p)["updatedInput"]["answers"], {"Which tea?": "Green"})
        t.prompt("[from Office] green [heard 4c26f5: unchecked]")  # nothing is open any more: a prompt
        self.assertTrue(until(lambda: len(sent) == 2))
        self.assertTrue(until(lambda: any(e.get("did") == "answer" for e in events)))


class Terminal(agent.Agent):
    """An agent whose terminal is a list of what was typed and entered; question: one that no hook told of is on its screen."""

    def __init__(self, root, typed, name="dispatch-notes"):
        super().__init__("/x/notes", screen="screen", claude="claude", stamps=os.path.join(root, "stamps"), name=name, asks=root,
                         sleep=lambda s: time.sleep(min(s, 0.02)))
        self.typed, self.question, self.pid, self.on_paste = typed, False, 1, None

    def screen_pid(self):
        return self.pid

    def info(self):
        return {"sessionId": "s1", "status": "waiting" if self.question else "idle"}

    def screen_cmd(self, *args):
        if args[1] == "readbuf":
            with open(args[2], encoding="utf-8") as f:
                self.box = f.read()
            if self.on_paste:
                self.on_paste()
        elif args[1] == "stuff" and args[2] == "\r":
            if self.holding():
                self.typed.append("ENTER ON A QUESTION")
            self.typed.append(self.box)


class Hold(Folder):
    def setUp(self):
        super().setUp()
        self.typed = []
        self.a = Terminal(self.root, self.typed)

    def send(self, text, a=None, **more):
        t = threading.Thread(target=(a or self.a).send, args=(text,), kwargs=more, daemon=True)
        t.start()
        until(lambda: any(h["text"] == text for h in asks.held("dispatch-notes")) or not t.is_alive())
        return t

    def test_all_wait_and_go_in_order_once(self):
        self.a.question = True
        held = []
        other = Terminal(self.root, self.typed)  # another process's: a worker's supervisor, with its report
        other.question = True
        threads = [self.send(f"p{i}", other if i % 2 else self.a, on_held=lambda i=i: held.append(i)) for i in range(6)]
        time.sleep(0.2)
        self.assertEqual(self.typed, [])
        self.assertEqual([h["text"] for h in asks.held("dispatch-notes")], [f"p{i}" for i in range(6)])
        self.a.question = other.question = False
        [t.join(5) for t in threads]
        self.assertEqual(self.typed, [f"p{i}" for i in range(6)])
        self.assertEqual(sorted(held), list(range(6)))
        self.assertEqual(asks.held("dispatch-notes"), [])

    def test_a_hooks_question_holds_too(self):
        self.session()
        p, a = self.open()
        t = self.send("later")
        time.sleep(0.1)
        self.assertEqual(self.typed, [])
        asks.answer(a["id"], {"allow": True})
        t.join(5)
        self.assertEqual(self.typed, ["later"])

    def test_no_enter_on_a_question_that_comes_up_as_it_is_pasted(self):
        def paste():
            self.a.question, self.a.on_paste = True, None
            threading.Timer(0.15, lambda: setattr(self.a, "question", False)).start()
        self.a.on_paste = paste
        self.send("hello").join(5)
        self.assertEqual(self.typed, ["hello"])

    def test_a_new_session_meanwhile_gets_it_again(self):
        def paste():
            self.a.question, self.a.on_paste = True, None

            def replaced():
                self.a.pid, self.a.question = 2, False
            threading.Timer(0.15, replaced).start()
        self.a.on_paste = paste
        self.send("hello").join(5)
        self.assertEqual(self.typed, ["hello"])

    def test_held_for_long_it_is_not_cleared_first(self):
        os.makedirs(os.path.dirname(self.a.stamp), exist_ok=True)
        open(self.a.stamp, "w").close()
        os.utime(self.a.stamp, (1, 1))
        self.a.question = True
        t = self.send("go on")
        self.a.question = False
        t.join(5)
        self.assertEqual(self.typed, ["go on"])

    def gone(self):
        p = subprocess.Popen(["/usr/bin/true"])
        p.wait()
        return p.pid

    def test_after_a_restart_the_prompts_still_go_in_order(self):
        asks.ticket("dispatch-notes", "first", owner=self.gone())
        asks.ticket("dispatch-notes", "second", owner=self.gone())
        self.assertTrue(asks.orphans("dispatch-notes"))
        self.a.send("third")
        self.assertEqual(self.typed, ["first", "second", "third"])
        asks.ticket("dispatch-notes", "fourth", owner=self.gone())
        self.assertTrue(self.a.flush())
        self.assertEqual(self.typed[3:], ["fourth"])

    def test_one_that_was_being_typed_at_a_crash_is_not_doubled(self):
        asks.ticket("dispatch-notes", "half", owner=self.gone()).sending()
        with self.assertLogs("dispatch.agent", "WARNING"):
            self.a.send("next")
        self.assertEqual(self.typed, ["next"])

    def test_a_failure_leaves_no_place_in_the_queue(self):
        with mock.patch.object(self.a, "_deliver", side_effect=OSError("no screen")), self.assertRaises(OSError):
            self.a.send("x")
        self.assertEqual(asks.held("dispatch-notes"), [])

    def test_an_untrusted_folder_holds_and_says_so(self):
        with mock.patch.object(self.a, "info", return_value=None), mock.patch.object(self.a, "trusting", return_value=True):
            t = self.send("hi")
            got = until(lambda: asks.trusting("dispatch-notes"))
            self.assertEqual(got["kind"], "mac")
            self.assertEqual(self.typed, [])
        t.join(5)
        self.assertEqual(self.typed, ["hi"])
        self.assertIsNone(asks.trusting("dispatch-notes"))

    def test_stop_ends_what_sub_agents_ask(self):
        asks.mark_alive()
        self.session("busy")
        p, a = self.open(agent_id="a1")
        got = session_commands.run(self.a, session_commands.match("stop"))
        self.assertEqual(got.title, "Stopped")
        self.assertEqual(self.said(p), {"behavior": "deny", "message": asks.STOPPED})

    def test_each_prompt_has_its_place_as_it_is_said(self):
        """Not when those before it have gone: a report that comes after both goes after both, and a restart loses neither."""
        self.a.question = True
        t = targets.AgentTarget(self.a, lambda ev: None)
        t.prompt("one")
        t.prompt("two")
        self.send("a worker's report", Terminal(self.root, self.typed))
        self.assertEqual([h["text"] for h in asks.held("dispatch-notes")], ["one", "two", "a worker's report"])
        self.a.question = False
        self.assertTrue(until(lambda: len(self.typed) == 3))
        self.assertEqual(self.typed, ["one", "two", "a worker's report"])
        self.assertTrue(until(lambda: asks.held("dispatch-notes") == []))

    def test_a_new_session_does_not_wait_behind_a_held_prompt(self):
        self.a.question = True
        t = targets.AgentTarget(self.a, lambda ev: None)
        t.prompt("held")
        self.assertTrue(until(lambda: t.held))
        ran = threading.Event()
        with mock.patch.object(session_commands, "run", lambda *a: (ran.set(), session_commands.Result("x", "x"))[1]):
            t.command(session_commands.match("new session"))
            self.assertTrue(ran.wait(3))
        self.a.question = False
        self.assertTrue(until(lambda: self.typed == ["held"]))


class Commands(Folder):
    """Session commands ("/clear", "switch to sonnet") while a question is open: their Enter must not answer it."""

    def setUp(self):
        super().setUp()
        self.typed, self.events, self.said_aloud = [], [], []
        self.target = targets.AgentTarget(Terminal(self.root, self.typed), lambda ev: None)

    def do(self, text):
        self.target.command(session_commands.match(text), said=text, emit=self.events.append, say=self.said_aloud.append)

    def test_refused_at_once_with_the_reason_and_nothing_typed(self):
        self.session()
        p, a = self.open()
        for text in ("clear context", "compact", "switch to sonnet", "set effort to high"):
            self.do(text)
            self.assertEqual((self.events[-1]["state"], self.events[-1]["detail"]), ("failed", session_commands.ASKED), text)
        self.assertEqual(self.said_aloud[0], f"Session not cleared. {session_commands.ASKED}")
        self.assertEqual((self.typed, [x["id"] for x in asks.opened()]), ([], [a["id"]]))

    def test_so_too_behind_a_held_prompt(self):
        self.target.agent.question = True  # one that only the screen shows
        self.target.prompt("held")
        self.assertTrue(until(lambda: self.target.held))
        self.do("clear context")
        self.assertEqual(self.events[-1]["state"], "failed")
        self.target.agent.question = False
        self.assertTrue(until(lambda: self.typed == ["held"]))

    def test_new_session_does_not_wait_for_an_answer(self):
        self.session()
        self.open()
        ran = threading.Event()
        with mock.patch.object(session_commands, "run", lambda *a: (ran.set(), session_commands.Result("x", "x"))[1]):
            self.do("new session")
            self.assertTrue(ran.wait(3))

    def test_one_that_waits_for_the_turn_waits_for_its_question_too(self):
        """Said while Claude worked, before the question came up: it stays, and goes once that is over."""
        states, open_ = iter(["busy"] * 3 + ["idle"] * 9), iter([False, True, True, False, False, False])
        a = SimpleNamespace(name="dispatch-notes", asks=self.root, status=lambda: next(states), sleep=lambda s: None)
        with mock.patch.object(session_commands, "asked", lambda agent: next(open_, False)):
            session_commands._idle(a, lambda *x: None, session_commands.Command("clear"))
        with mock.patch.object(session_commands, "asked", lambda agent: True), self.assertRaisesRegex(session_commands.Failed, "question"):
            session_commands._idle(a, lambda *x: None, session_commands.Command("clear"))

    def test_the_enter_waits_for_a_question_that_comes_up_as_it_is_typed(self):
        holding, done = iter([True, True, False]), []
        a = SimpleNamespace(holding=lambda: next(holding), sleep=done.append, type=lambda text, before: done.append((text, before())))
        session_commands._type(a, "/clear")
        self.assertEqual(done, [session_commands.STEP_SEC] * 2 + [("/clear", True)])


class Workers(Folder):
    def test_a_follow_up_waits_for_the_workers_question(self):
        typed = []
        store = work.Store(os.path.join(self.dir, "workers"))
        w = Terminal(self.root, typed, "dispatch-worker-w1")
        workers = work.Workers(store=store, make_worker=lambda meta: w)
        store.save({"id": "w1", "status": "running", "pid": os.getpid(), "holds": True, "dir": "/x", "session": None, "started": time.time()})
        w.question = True
        with mock.patch.object(workers, "status", lambda meta: meta):
            workers.tell("w1", "and the tests")
        self.assertEqual(typed, [])
        workers.send_held(w)
        self.assertEqual(typed, [])
        w.question = False
        workers.send_held(w)
        workers.send_held(w)
        self.assertEqual(typed, ["and the tests"])

    def test_a_held_report_does_not_stop_the_supervisor(self):
        typed = []
        store = work.Store(os.path.join(self.dir, "workers"))
        notes = Terminal(self.root, typed)
        notes.question = True
        workers = work.Workers(store=store, make_agent=lambda path: notes)
        store.save({"id": "w1", "report_to": "/x/notes", "prompt": "task", "title": "Task", "status": "idle"})
        meta = workers.report(store.load("w1"), "done", "All good")
        self.assertIsNone(meta.get("delivered"))
        notes.question = False
        self.assertTrue(until(lambda: store.load("w1").get("delivered")))
        self.assertEqual(len(typed), 1)
        self.assertIn("All good", typed[0])


class Service(Folder):
    """The service's part: who a question is shown to, said where, and who may answer."""

    def setUp(self):
        super().setUp()
        from dispatch import service
        self.svc = svc = service.Service.__new__(service.Service)
        self.published, self.spoken = [], []
        self.endpoints = [{"id": "office", "name": "Office", "enabled": True, "output": "desk", "permissions": ["agent"]},
                          {"id": "phone", "name": "Phone", "enabled": True, "output": "phone", "permissions": ["agent"]}]
        svc.config = types.SimpleNamespace(get=lambda: {"endpoints": self.endpoints, "voice": {"wake_phrases": [], "agent_window": 30}})
        svc.bus = types.SimpleNamespace(publish=lambda channel, ev: self.published.append(ev))
        svc.transcripts = {"/x/notes": types.SimpleNamespace(session="s1")}
        svc.worker_events = {"/x/notes": {"workers": [{"id": "w1", "label": "settings-page", "title": "Tidy", "status": "running",
                                                       "session": "s2", "endpoint": "Phone"}]}}
        svc.ask_events, svc.ask_places, svc.asks_seen, svc.asked_last, svc.asked = {}, {}, {}, {}, None
        svc._speak_on = lambda text, output: self.spoken.append((text, output))
        self.name = agent.session_name("/x/notes")
        for name, value in (("ASK_SAY_SEC", 0), ("ASK_MAC_SEC", 0)):
            p = mock.patch.object(service, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(service.endpoints, "check", lambda ep, action: (ep["enabled"] and "agent" in ep["permissions"], "an agent"))
        p.start()
        self.addCleanup(p.stop)

    def test_shown_said_once_and_answered(self):
        self.session()
        p, a = self.open(name=self.name)
        for _ in range(3):
            self.svc.check_asks()
        self.assertEqual(self.spoken, [("I need your permission.", None)])
        self.assertEqual(len(self.published), 1)
        shown = self.svc.asks_of("/x/notes")["asks"]
        self.assertEqual([(s["id"], s["worker"], s["detail"]) for s in shown], [(a["id"], None, BASH["tool_input"]["command"])])
        self.svc.asks_seen = {}  # the service started again
        self.svc.check_asks()
        self.assertEqual(len(self.spoken), 1)
        self.svc.answer_ask(a["id"], {"allow": True, "stopped": True}, "/x/notes")
        self.assertEqual(self.said(p), {"behavior": "allow"})
        self.session("busy", 2000)
        self.svc.check_asks()
        self.assertEqual(self.svc.asks_of("/x/notes"), {"asks": [], "held": []})

    def test_a_workers_question_is_said_where_its_work_belongs(self):
        self.session(sid="s2")
        p, a = self.open(name="dispatch-worker-w1")
        self.svc.check_asks()
        self.assertEqual(self.spoken, [("The settings page worker needs your permission.", "phone")])
        (shown,) = self.svc.asks_of("/x/notes")["asks"]
        self.assertEqual(shown["worker"], {"id": "w1", "title": "settings page"})

    def test_who_may_not_answer(self):
        self.session()
        p, a = self.open(name=self.name)
        with self.assertRaises(LookupError):  # not shown yet
            self.svc.answer_ask(a["id"], {"allow": True})
        self.svc.check_asks()
        with self.assertRaises(LookupError):
            self.svc.answer_ask(a["id"], {"allow": True}, "/x/other")
        self.endpoints[1]["enabled"] = False
        with self.assertRaises(PermissionError):
            self.svc.answer_ask(a["id"], {"allow": True}, "/x/notes", "phone")
        with self.assertRaises(PermissionError):
            self.svc.answer_ask(a["id"], {"allow": True}, "/x/notes", "nowhere")
        self.endpoints[0]["permissions"] = []
        with self.assertRaises(PermissionError):
            self.svc.answer_ask(a["id"], {"allow": True})
        self.assertIsNone(p.poll())  # it still waits

    def test_a_question_no_hook_tells_of_is_for_the_mac(self):
        self.session(at=time.time() * 1000 - 9000)
        time.sleep(0.01)
        self.svc.check_asks()
        (shown,) = self.svc.asks_of("/x/notes")["asks"]
        self.assertEqual(shown["kind"], "mac")
        self.assertEqual(self.spoken, [("I need an answer on the Mac.", None)])
        with self.assertRaises(LookupError):
            self.svc.answer_ask(shown["id"], {"allow": True})
        self.session(at=time.time() * 1000 - 9000, waitingFor="dialog open")  # a menu the user opened
        self.svc.check_asks()
        self.assertEqual(self.svc.asks_of("/x/notes")["asks"], [])


class Site(unittest.TestCase):
    """The companion site's part (notes_viewer/voice_control.py)."""

    def setUp(self):
        from dispatch.notes_viewer import voice_control
        self.vc, self.calls, self.allowed = voice_control, [], True

        def call(method, path, body=None, timeout=0, raw=None):
            self.calls.append((method, path, body))
            if path.endswith("/answer"):
                return 200, {"answered": True}
            return 200, {"allowed": self.allowed, "reason": None if self.allowed else "Phone is muted"}
        p = mock.patch.object(voice_control, "_call", call)
        p.start()
        self.addCleanup(p.stop)
        self.aid = "0123456789abcdef"

    def test_a_phone_answers_only_while_it_may_type(self):
        self.assertEqual(self.vc.ask_answer(self.aid, {"allow": True})[0], 200)
        _, path, body = self.calls[-1]
        self.assertEqual((path, body["endpoint"], body["directory"]),
                         (f"/v1/asks/{self.aid}/answer", self.vc.PHONE_ENDPOINT, str(self.vc.files.NOTES_ROOT)))
        self.allowed, self.calls[:] = False, []
        self.assertEqual(self.vc.ask_answer(self.aid, {"allow": True}), (409, {"error": "Phone is muted"}))
        self.assertFalse([c for c in self.calls if c[0] == "POST"])

    def test_only_an_answer_goes_through(self):
        for aid, body in (("mac-x", {"allow": True}), ("../../x", {"allow": True}), (self.aid, {}), (self.aid, []),
                          (self.aid, {"allow": True, "endpoint": "office"}), (self.aid, {"allow": True, "answers": {}})):
            self.assertIn(self.vc.ask_answer(aid, body)[0], (400, 404))
        self.assertEqual(self.calls, [])


class Wording(unittest.TestCase):
    def test_what_the_agent_is_told(self):
        self.assertIn("AskUserQuestion", agent.SPOKEN)
        self.assertIn("still ask before anything risky", agent.SPOKEN)
        self.assertIn("Don't ask questions", work.RULES)
        self.assertNotIn("AskUserQuestion", work.RULES)


if __name__ == "__main__":
    unittest.main()
