"""Slash commands typed in the Agent page's text box (dispatch/voice/slash_commands.py), and how much of the agent's context is
used. What a typed text is, what each side (the Mac, a phone) may run, that Claude Code's list and window sizes are asked for
without a prompt (dispatch/voice/claude_info.py, against a stand-in claude), the service's and the notes viewer's routes, the
figure read from a transcript, and the page's menu (static/slash-menu.js, in node). No Claude Code, worker, timer or screen
runs. Run with `make test`.
"""
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

from dispatch import asks, work
from dispatch.notes_viewer import agent_view, voice_control
from dispatch.voice import agent, claude_info, session_commands as sc, slash_commands as sl, targets
from dispatch.web import create_app

from test_agent_panel import panel_service
from test_typed_prompt import phone_service

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MENU_JS = os.path.join(ROOT, "dispatch", "notes_viewer", "static", "slash-menu.js")
NODE = shutil.which("node")

LISTED = [
    {"name": "greet", "description": "Say a greeting (project)", "argumentHint": "[name]", "source": "project", "descriptionEnding": " (project)"},
    {"name": "pdf", "description": "Work with PDF files. More words.", "argumentHint": "", "source": "synced", "aliases": ["docs:pdf"]},
    {"name": "code-review", "description": "Long", "menuDescription": "Review the diff", "argumentHint": "[low|high]", "builtin": True, "aliases": ["review"]},
    {"name": "clear", "description": "Start a new session", "builtin": True, "aliases": ["reset", "new"]},
    {"name": "config", "description": "Set a setting", "builtin": True, "aliases": ["settings"]},
    {"name": "heapdump", "description": "Dump the heap", "builtin": True},
    {"name": "login", "description": "Not the real one", "source": "user"},
    {"name": "mystery", "description": "From who knows where"},
]


def listing(directory):
    return LISTED


def down(directory):
    raise OSError("Claude Code didn't answer")


class Reading(unittest.TestCase):
    def read(self, text, mac=True, listing=listing, root=("tmp", "Users")):
        return sl.read(text, "/x/notes", mac, listing, exists=lambda p: p[1:] in root)

    def refused(self, text, **kw):
        with self.assertRaises(sl.Refused) as e:
            self.read(text, **kw)
        return str(e.exception)

    def test_the_sessions_own_go_through_the_session_commands(self):
        cases = {"/clear": sc.Command("clear"), "/reset": sc.Command("clear"), "/new": sc.Command("new"), "/Stop": sc.Command("stop"),
                 "/compact": sc.Command("compact"), "/compact keep  the plan": sc.Command("compact", "keep the plan"),
                 "/model": sc.Command("which-model"), "/which-model": sc.Command("which-model"),
                 "/model sonnet": sc.Command("model", "sonnet"), "/model Opus 5.5": sc.Command("model", "opus", "5.5"),
                 "/model claude-haiku-5-5-20260301": sc.Command("model", "haiku", "5.5"), "/model default": sc.Command("model", "default"),
                 "/effort high": sc.Command("effort", "high"), "/effort extra high": sc.Command("effort", "xhigh")}
        for text, command in cases.items():
            with self.subTest(text):
                self.assertEqual(self.read(text).command, command)

    def test_what_they_cannot_take(self):
        self.assertIn("no model", self.refused("/model gpt-9"))
        self.assertIn("no model", self.refused("/model opus please"))
        self.assertIn("low, medium", self.refused("/effort"))
        self.assertIn("no effort", self.refused("/effort most"))
        self.assertIn("nothing after it", self.refused("/clear the table in my notes"))

    def test_a_skill_or_custom_command_goes_as_typed(self):
        for text in ("/greet", '/greet Bob  "a  b"\nand  Ann', "/pdf merge a b", "/docs:pdf x", "/review high", "/code-review"):
            with self.subTest(text):
                self.assertEqual(self.read(text), sl.Slash("claude", text))
        self.assertEqual(self.read("/Greet Bob").text, "/greet Bob")  # a phone's capital

    def test_one_for_the_terminal_is_never_sent(self):
        for name in ("config", "settings", "login", "logout", "exit", "quit", "resume", "permissions", "context", "heapdump", "mcp", "Exit"):
            for source in (listing, down) if name != "heapdump" else (listing,):
                with self.subTest(name):
                    self.assertIn("in the terminal", self.refused(f"/{name}", listing=source))
        self.assertIn("in the terminal", self.refused("/config theme=dark"))
        self.assertIn("in the terminal", self.refused("/code-review ultra"))
        self.assertIn("in the terminal", self.refused("/mystery"))  # Claude Code doesn't say whose it is

    def test_an_unknown_one_says_so(self):
        self.assertIn("no command /nothing", self.refused("/nothing here"))
        self.assertIn("can't be checked", self.refused("/greet", listing=down))

    def test_a_text_that_starts_with_a_path_is_a_prompt(self):
        for text in ("/Users/me/notes.md has a typo", "/tmp is full", "/Users", "/etc/hosts", "/a/b", "// a comment", "/ and", "/5 of them",
                     "/", "", "what does /clear do", "/clear/x"):
            with self.subTest(text):
                self.assertIsNone(self.read(text))
        self.assertIsNone(self.read("/tmp is full", listing=down))

    def test_a_timer(self):
        cases = {"10m tea": (600, "tea"), "1h 30m": (5400, None), "1:30 eggs": (90, "eggs"), "5 eggs": (300, "eggs"),
                 "ten minutes": (600, None), "an hour and a half Bread dough": (5400, "Bread dough"),
                 "1 hour 15 minutes for the oven": (4500, "the oven")}
        for said, args in cases.items():
            with self.subTest(said):
                self.assertEqual(self.read(f"/timer {said}"), sl.Slash("timer", args=args))
        for said in ("", " tea", " tea 10m", " 0m"):
            self.assertIn("time first", self.refused(f"/timer{said}"))
        self.assertIn("24 hours", self.refused("/timer 25h"))

    def test_a_worker(self):
        self.assertEqual(self.read("/work sort the notes\n\n- by date"), sl.Slash("work", "sort the notes\n\n- by date"))
        self.assertIn("what the worker should do", self.refused("/work"))

    def test_a_phone_gains_nothing(self):
        for text in ("/work tidy up", "/timer 10m"):
            self.assertIn("on the Mac only", self.refused(text, mac=False))
        self.assertEqual(self.read("/workers", mac=False).kind, "workers")


class Menu(unittest.TestCase):
    def test_what_is_offered_and_in_which_order(self):
        menu = sl.menu("/x", True, listing)
        names = [c["name"] for c in menu["commands"]]
        self.assertEqual(names, ["clear", "compact", "model", "effort", "stop", "work", "workers", "timer", "new", "which-model",
                                 "greet", "code-review", "pdf"])
        self.assertIsNone(menu["note"])
        by = {c["name"]: c for c in menu["commands"]}
        self.assertEqual((by["greet"]["about"], by["greet"]["hint"], by["code-review"]["about"], by["pdf"]["about"]),
                         ("Say a greeting", "[name]", "Review the diff", "Work with PDF files."))
        self.assertEqual([c["name"] for c in by["effort"]["choices"]], list(sc.EFFORTS))
        self.assertEqual([c["name"] for c in by["model"]["choices"]], list(sc.MODELS))
        for c in menu["commands"][:10]:  # all that is offered can be run
            sl.read(f"/{c['name']} " + {"work": "x", "timer": "5m", "effort": "low"}.get(c["name"], ""), "/x", True, listing)

    def test_a_phone_is_offered_what_it_may_run(self):
        names = [c["name"] for c in sl.menu("/x", False, listing)["commands"]]
        self.assertNotIn("work", names)
        self.assertNotIn("timer", names)
        self.assertIn("workers", names)

    def test_without_claude_codes_list(self):
        menu = sl.menu("/x", True, down)
        self.assertEqual(len(menu["commands"]), len(sl.OWN))
        self.assertIn("didn't answer", menu["note"])


CLAUDE = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps([os.getcwd(), sys.argv[1:], os.environ.get("ANTHROPIC_BASE_URL"), os.environ.get("CLAUDECODE")]) + "\\n")
model = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else ""
print(json.dumps({"type": "system", "subtype": "hello"}), flush=True)
for line in sys.stdin:
    d = json.loads(line)
    assert d["type"] == "control_request", d
    what = d["request"]["subtype"]
    if what == "initialize":
        r = {"commands": [{"name": "greet", "source": "project"}, "junk"], "account": {"email": "x"}}
    else:
        r = {"rawMaxTokens": 400000, "autoCompactThreshold": 367000, "isAutoCompactEnabled": True, "model": model,
             "autocompactSource": "unknown-model" if "odd" in model or "new" in model and os.environ.get("ANTHROPIC_BASE_URL") else "settings"}
    print(json.dumps({"type": "control_response", "response": {"subtype": "success", "request_id": d["request_id"], "response": r}}), flush=True)
"""


class AskingClaude(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="slash-claude-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.claude, self.log = os.path.join(self.dir, "claude"), os.path.join(self.dir, "log")
        Path(self.claude).write_text(CLAUDE)
        os.chmod(self.claude, os.stat(self.claude).st_mode | stat.S_IXUSR)
        p = mock.patch.dict(os.environ, {"FAKE_LOG": self.log, "CLAUDECODE": "1"})
        p.start()
        self.addCleanup(p.stop)

    def ask(self, *a, **kw):
        return claude_info.ask(*a, **{"claude": self.claude, **kw})

    def test_no_prompt_no_session_no_network(self):
        got = claude_info.Commands(self.ask)(self.dir)
        self.assertEqual(got, [{"name": "greet", "source": "project"}])
        [cwd, args, address, nested] = json.loads(Path(self.log).read_text())
        self.assertEqual((cwd, address, nested), (self.dir, claude_info.NOWHERE, None))
        self.assertIn("--no-session-persistence", args)
        self.assertIn("--strict-mcp-config", args)
        self.assertTrue(json.loads(args[args.index("--settings") + 1])["disableAllHooks"])

    def test_the_list_is_kept_for_a_while_and_through_a_failure(self):
        now, asked = [0], []

        def ask(d, *requests):
            asked.append(d)
            if len(asked) == 2:
                raise OSError("no")
            return [{"commands": [{"name": f"c{len(asked)}"}]}]
        commands = claude_info.Commands(ask, clock=lambda: now[0])
        names = []
        for t in (0, 30, 100, 200):
            now[0] = t
            names.append(commands("/x")[0]["name"])
        self.assertEqual((names, len(asked)), (["c1", "c1", "c1", "c3"], 3))
        with self.assertRaises(OSError):
            claude_info.Commands(lambda *a: [{}])("/x")

    def test_one_that_does_not_answer(self):
        Path(self.claude).write_text("#!/bin/sh\nexec sleep 30\n")
        t = time.monotonic()
        with self.assertRaises(OSError):
            self.ask(self.dir, "initialize", timeout=0.3)
        self.assertLess(time.monotonic() - t, 5)
        with self.assertRaises(OSError):
            self.ask(os.path.join(self.dir, "gone"), "initialize")

    def window(self, model, windows=None):
        windows = windows or claude_info.Windows(self.ask, claude=lambda: self.claude)
        first = windows.get(self.dir, model)
        for _ in range(200):
            if not windows.asking:
                break
            time.sleep(0.02)
        return first, windows.get(self.dir, model), windows

    def test_the_window_is_claude_codes_own_figure(self):
        first, then, windows = self.window("claude-opus-5-5")
        self.assertIsNone(first)  # the page isn't held up for it
        self.assertEqual(then, {"window": 400000, "compact_at": 367000})
        self.assertEqual(len(Path(self.log).read_text().splitlines()), 1)
        os.makedirs(os.path.join(self.dir, ".claude"))
        Path(self.dir, ".claude", "settings.json").write_text("{}")
        self.assertEqual(self.window("claude-opus-5-5", windows)[1]["window"], 400000)
        self.assertEqual(len(Path(self.log).read_text().splitlines()), 2)  # a setting may have changed it: asked again

    def test_a_new_model_is_looked_up_with_the_network(self):
        self.assertEqual(self.window("new-model")[1]["window"], 400000)
        addresses = [json.loads(x)[2] for x in Path(self.log).read_text().splitlines()]
        self.assertEqual(addresses, [claude_info.NOWHERE, os.environ.get("ANTHROPIC_BASE_URL")])

    def test_a_guess_is_not_used(self):
        self.assertIsNone(self.window("odd-model")[1])


class ServiceSide(unittest.TestCase):
    def setUp(self):
        self.done = []
        for target, value in ((claude_info, dict(commands=listing)), (work, dict(launch=self.launch))):
            for name, v in value.items():
                p = mock.patch.object(target, name, v)
                p.start()
                self.addCleanup(p.stop)

    def launch(self, task, directory, endpoint):
        self.done.append(("work", task, directory, endpoint))
        if "fail" in task:
            raise ValueError("the worker didn't start: no reason given")
        return {"id": "1228-0000-abcd", "title": "Sort the notes"}

    def on(self, svc):
        svc.agent_targets = SimpleNamespace(get=lambda path, window, emit: SimpleNamespace(
            command=lambda cmd, said, emit, say: (self.done.append(("command", *cmd)), "c1")[-1],
            prompt=lambda text: self.done.append(("send", text))))
        return svc

    def mac(self, **office):
        folder = os.path.realpath(tempfile.mkdtemp(prefix="slash-"))
        self.addCleanup(shutil.rmtree, folder, True)
        return self.on(panel_service(folder, **office)), folder

    def phone(self, **over):
        svc, folder = phone_service(**over)
        return self.on(svc), folder

    def test_on_the_mac(self):
        svc, folder = self.mac()
        self.assertEqual(svc.desk_prompt(folder, "/model sonnet")["command"], "c1")
        self.assertEqual(svc.desk_prompt(folder, "/greet Bob\n  and Ann")["send"], "/greet Bob\n  and Ann")
        out = svc.desk_prompt(folder, "/workers")
        self.assertEqual((out["open"], "command" in out), ("workers", False))
        svc.desk_prompt(folder, "/Users/me/x  has a typo")
        self.assertEqual(self.done, [("command", "model", "sonnet", ""), ("send", "[from Office] /greet Bob\n  and Ann"),
                                     ("send", "[from Office] /Users/me/x has a typo")])

    def test_a_refused_one_sends_nothing(self):
        svc, folder = self.mac()
        phone, notes = self.phone()
        for text in ("/exit", "/login", "/nothing", "/clear it all"):
            with self.subTest(text), self.assertRaises(ValueError):
                svc.desk_prompt(folder, text)
            with self.subTest(text), self.assertRaises(ValueError):
                phone.typed_prompt("phone", text, expect=notes)
        self.assertEqual(self.done, [])

    def test_a_worker_starts_at_once_and_reports_to_the_agent(self):
        svc, folder = self.mac()
        cid = svc.desk_prompt(folder, "/work sort the notes\nby date")["command"]
        self.assertEqual(self.done, [("work", "sort the notes\nby date", folder, "Office")])
        [c] = svc.commands(folder)
        self.assertEqual((c["id"], c["command"], c["state"], c["title"], c["detail"], c["endpoint"]),
                         (cid, "work", "done", "Worker started", "Sort the notes", "office"))
        with self.assertRaisesRegex(ValueError, "didn't start"):
            svc.desk_prompt(folder, "/work fail")
        self.assertEqual(len(svc.commands(folder)), 1)

    def test_a_timer_is_set_on_the_macs_endpoint(self):
        svc, folder = self.mac()
        svc.asked = ("kitchen", 0)
        svc.desk_prompt(folder, "/timer 10m tea")
        [e] = svc.schedule.list()
        self.assertEqual((e["kind"], e["label"], e["endpoint"], e["duration"]), ("timer", "tea", "office", 600))
        [c] = svc.commands(folder)
        self.assertEqual((c["title"], c["detail"], c["said"]), ("Timer set", "tea · 10 minutes · Office", "/timer 10m tea"))
        self.assertEqual((self.done, svc.tts.jobs), ([], []))  # the agent isn't asked, and nothing is said

    def test_a_phone_cannot_start_a_worker_or_a_timer(self):
        svc, folder = self.phone()
        for text in ("/work tidy up", "/timer 10m tea"):
            with self.subTest(text), self.assertRaisesRegex(ValueError, "Mac only"):
                svc.typed_prompt("phone", text, expect=folder)
        self.assertEqual((self.done, svc.schedule.list()), ([], []))

    def test_on_a_phone(self):
        svc, folder = self.phone()
        self.assertEqual(svc.typed_prompt("phone", "/stop", expect=folder)["command"], "c1")
        self.assertEqual(svc.typed_prompt("phone", "/workers", expect=folder)["open"], "workers")
        svc.typed_prompt("phone", "/pdf merge", expect=folder)
        self.assertEqual(self.done, [("command", "stop", "", ""), ("send", "[from Phone] /pdf merge")])
        self.assertEqual(sorted(p["outcome"] for p in svc.history.query("phone", grouped=False)["transcripts"]), ["command", "sent"])

    def test_while_a_question_is_open(self):
        """The skill waits in the queue as it was typed; /stop and /workers go on; /clear is refused, with the reason."""
        svc, folder = self.mac()
        root = os.path.join(folder, "asks")
        typed, open_ = [], [True]
        a = agent.Agent(folder, asks=root, stamps=folder, run=lambda *a, **k: None, screen="screen", claude="claude", name="dispatch-t")
        a.sleep, a.check_trusted, a.screen_pid, a.running = lambda s: time.sleep(0.01), lambda: None, lambda: 1, lambda: True
        a.holding = lambda: open_[0]
        a.type = lambda text, before_enter=None: (typed.append(text), before_enter())[1]
        target = targets.AgentTarget(a, lambda ev: None)
        svc.agent_targets = SimpleNamespace(get=lambda path, window, emit: target)
        svc.desk_prompt(folder, "/greet Bob")
        svc.desk_prompt(folder, "and then this")
        deadline = time.monotonic() + 3
        while not target.held and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual([h["text"].replace("[from Office] ", "") for h in asks.held("dispatch-t", root)], ["/greet Bob", "and then this"])
        self.assertEqual(svc.desk_prompt(folder, "/workers")["open"], "workers")
        ran = []
        with mock.patch.object(sc, "run", lambda agent, cmd, report: (ran.append(cmd.kind), sc.Result("x", "x"))[1]):
            svc.desk_prompt(folder, "/clear")
            svc.desk_prompt(folder, "/stop")
            while not ran and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(ran, ["stop"])
        c = next(c for c in svc.commands(folder) if c["command"] == "clear")
        self.assertEqual((c["state"], c["detail"]), ("failed", sc.ASKED))
        self.assertEqual(typed, [])
        open_[0] = False
        while len(typed) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(typed, ["/greet Bob", "and then this"])

    def test_where_text_is_refused_so_are_commands_and_the_list(self):
        svc, folder = self.mac(enabled=False)
        phone, notes = self.phone(preset="public")
        for do in (lambda: svc.desk_prompt(folder, "/clear"), lambda: svc.desk_prompt(folder, "/work x"), lambda: svc.desk_menu(folder),
                   lambda: phone.typed_prompt("phone", "/clear", expect=notes), lambda: phone.typed_menu("phone", notes),
                   lambda: self.phone()[0].typed_menu("phone", "/somewhere/else")):
            with self.assertRaises(PermissionError):
                do()
        self.assertEqual(self.done, [])

    def test_the_routes(self):
        svc, folder = self.mac()
        client = TestClient(create_app(svc))
        names = [c["name"] for c in client.get("/v1/agents/slash", params={"directory": folder}).json()["commands"]]
        self.assertIn("work", names)
        self.assertEqual(client.get("/v1/agents/slash", params={"directory": "/nope"}).status_code, 404)
        r = client.post("/v1/agents/prompt", json={"directory": folder, "text": "/exit"})
        self.assertEqual((r.status_code, "in the terminal" in r.json()["error"]), (400, True))
        svc, folder = self.phone()
        client = TestClient(create_app(svc))
        names = [c["name"] for c in client.get("/v1/web/phone/slash", params={"expect": folder}).json()["commands"]]
        self.assertEqual(("work" in names, "clear" in names), (False, True))
        self.assertEqual(client.get("/v1/web/phone/slash", params={"expect": "/else"}).status_code, 403)
        self.assertEqual(client.get("/v1/web/office/slash").status_code, 404)

    def test_the_notes_viewer_passes_on_only_what_the_page_shows(self):
        calls = []

        def call(method, path, body=None, timeout=0, raw=None):
            calls.append(path.split("?")[0])
            return 200, {"commands": [{"name": "greet", "secret": 1}], "note": None, "directory": "/x", "open": "workers", "sent": True}
        with mock.patch.object(voice_control, "_call", call):
            self.assertEqual(voice_control.slash()[1]["commands"][0].get("secret", "none"), "none")
            voice_control.slash("/x/notes")
            self.assertEqual(voice_control.prompt_send({"text": "/workers"})[1], {"sent": True, "session": None, "open": "workers"})
        self.assertEqual(calls, ["/v1/web/phone/slash", "/v1/agents/slash", "/v1/web/phone/prompt"])


class StartingAWorker(unittest.TestCase):
    def test_as_dispatch_work_does(self):
        seen = []

        def run(cmd, **kw):
            seen.append(cmd)
            return SimpleNamespace(returncode=0, stdout="started worker 1228-0000-abcd in /x (screen -r y); it reports to /x\n", stderr="")
        with mock.patch.object(work.Store, "load", lambda self, wid: {"id": wid}):
            self.assertEqual(work.launch("--all of it", "/x", "Office", run), {"id": "1228-0000-abcd"})
        self.assertEqual(seen[0][3:], ["--dir", "/x", "--report-to", "/x", "--endpoint", "Office", "--", "--all of it"])
        # the command takes those as they are meant
        started = mock.Mock(**{"start.return_value": {"id": "i", "label": None, "dir": "/x", "screen": "s", "report_to": "/x"}})
        with mock.patch("builtins.print"):
            work.cli(seen[0][3:], started)
        args, kw = started.start.call_args
        self.assertEqual(args[:5], ("--all of it", "/x", None, "Office", "/x"))

    def test_a_failure_says_why(self):
        with self.assertRaisesRegex(ValueError, "didn't start: /x is not a folder"):
            work.launch("x", "/x", run=lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="dispatch work: /x is not a folder\n"))


class TypingIt(unittest.TestCase):
    def pasted(self, text):
        out = []

        def run(cmd, **kw):
            if "readbuf" in cmd:
                out.append(Path(cmd[-1]).read_text(encoding="utf-8"))
            return SimpleNamespace(stdout="", returncode=0)
        agent.Agent("/x", run=run, sleep=lambda s: None, screen="screen", claude="claude").type(text)
        return out

    def test_a_long_command_is_not_one_paste(self):
        text = "/greet " + "é\nab" * 400
        got = self.pasted(text)
        self.assertEqual("".join(got), text)
        self.assertLessEqual(max(len(p.encode()) for p in got), 1000)

    def test_a_prompt_is_as_before(self):
        for text in ("a long prompt " * 100, "/Users/me/x " * 100, "/clear"):
            self.assertEqual(self.pasted(text), [text])


class Context(unittest.TestCase):
    """The figure from a session's transcript, as Claude Code 2.1.352 writes it."""

    def session(self, *lines):
        d = tempfile.mkdtemp(prefix="context-")
        self.addCleanup(shutil.rmtree, d, True)
        path = Path(d, "s.jsonl")
        path.write_text("".join(json.dumps(x) + "\n" for x in lines))
        return {**agent_view._parse(path), "context": agent.ContextUse().poll(str(path))}

    @staticmethod
    def reply(cached, model="claude-opus-5-5", **kw):
        return {"type": "assistant", "message": {"model": model, "content": [{"type": "text", "text": "ok"}], "usage": {
            "input_tokens": 2, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": cached, "output_tokens": 900}}, **kw}

    PROMPT = {"type": "user", "message": {"content": "hi"}}
    COMPACTED = {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"preTokens": 9, "postTokens": 3}}

    def test_what_the_last_reply_was_made_from(self):
        self.assertIsNone(self.session(self.PROMPT)["context"])
        self.assertEqual(self.session(self.reply(5000), self.PROMPT, self.reply(8000))["context"], {"tokens": 9002, "model": "claude-opus-5-5"})

    def test_it_follows_the_transcript(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"NOTES_VIEWER_PROJECTS": d}):
            path = Path(d, "s1.jsonl")
            for cached in (5000, 9000):
                with open(path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(self.reply(cached)) + "\n")
                self.assertEqual(agent_view.context("s1")["tokens"], cached + 1002)
            self.assertIsNone(agent_view.context("s2"))  # a cleared session, with no transcript yet

    def test_not_a_sub_agents_nor_an_error(self):
        got = self.session(self.reply(5000), self.reply(90, isSidechain=True), self.reply(0, "<synthetic>"))["context"]
        self.assertEqual(got["tokens"], 6002)

    def test_after_compacting_it_waits_for_the_next_reply(self):
        self.assertEqual(self.session(self.reply(5000), self.COMPACTED)["context"], {"tokens": None, "model": "claude-opus-5-5"})
        self.assertEqual(self.session(self.reply(5000), self.COMPACTED, self.reply(1))["context"]["tokens"], 1003)

    def test_another_model(self):
        said = {"type": "user", "message": {"content": "<local-command-stdout>Set model to \x1b[1mSonnet 5.5\x1b[22m for this session only</local-command-stdout>"}}
        self.assertEqual(self.session(self.reply(5000), said)["context"], {"tokens": 6002, "model": "claude-sonnet-5-5"})

    def test_a_skill_shows_in_the_conversation_as_it_was_typed(self):
        ran = "<command-message>greet</command-message>\n<command-name>/greet</command-name>\n<command-args>Bob  \"x\"\nand Ann</command-args>"
        own = "<command-name>/compact</command-name>\n<command-message>compact</command-message>\n<command-args></command-args>"
        got = self.session({"type": "user", "message": {"content": ran}}, {"type": "user", "isMeta": True, "message": {"content": "Say hi"}},
                           self.reply(1), {"type": "user", "message": {"content": own}})
        self.assertEqual([t["text"] for t in got["turns"]], ['/greet Bob  "x"\nand Ann', "ok"])


JS = r"""
const m = require(process.argv[1])
const commands = JSON.parse(process.argv[2])
const names = v => { const r = m.offers(commands, v); return r && r.map(x => x.text) }
const out = { names: {}, facts: {}, complete: {} }
for (const v of ['/', '/c', '/C', '/clear', '/review', '/mo', '/model ', '/model so', '/model x', '/effort h', '/greet Bob', '/greet ', '/zz',
  '/Users/me', '/tmp is', 'hi /c', '/clear\nx']) out.names[v] = names(v)
for (const [k, c] of Object.entries({ none: null, compacted: { tokens: null, model: 'x' }, unknown: { tokens: 35241, model: 'x' },
  some: { tokens: 168000, window: 400000, compact_at: 367000 }, near: { tokens: 320000, window: 400000, compact_at: 367000 },
  little: { tokens: 1500, window: 1000000, compact_at: null }, over: { tokens: 420000, window: 400000, compact_at: null } })) out.facts[k] = m.contextFacts(c)
const row = (v, i = 0) => m.offers(commands, v)[i]
out.complete = { exact: m.complete(row('/clear'), '/clear'), part: m.complete(row('/cl'), '/cl'), skill: m.complete(row('/greet'), '/greet'),
  choices: m.complete(row('/model'), '/model'), choice: m.complete(row('/model sonnet'), '/model sonnet'), none: m.complete(undefined, '/zz') }
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(NODE, "node is not installed")
class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", JS, MENU_JS, json.dumps(sl.menu("/x", True, listing)["commands"])], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def test_it_filters_as_you_type(self):
        names = self.out["names"]
        self.assertEqual(len(names["/"]), 13)
        self.assertEqual(names["/"][0], "/clear")
        self.assertEqual(names["/c"], ["/clear", "/compact ", "/code-review "])
        self.assertEqual(names["/C"], names["/c"])
        self.assertEqual(names["/clear"], ["/clear"])
        self.assertEqual(names["/review"], ["/code-review "])
        self.assertEqual(names["/mo"], ["/model ", "/which-model"])
        self.assertEqual(names["/model so"], ["/model sonnet"])
        self.assertEqual(len(names["/model "]), 5)
        self.assertEqual(names["/effort h"], ["/effort high"])
        self.assertEqual((names["/zz"], names["/model x"]), ([], []))

    def test_other_text_opens_no_menu(self):
        for text in ("/Users/me", "/tmp is", "hi /c", "/clear\nx", "/greet Bob", "/greet "):
            with self.subTest(text):
                self.assertIsNone(self.out["names"][text])

    def test_enter_sends_only_what_is_written_out(self):
        self.assertEqual(self.out["complete"], {"exact": True, "part": False, "skill": True, "choices": False, "choice": True, "none": True})

    def test_the_context_figure(self):
        f = self.out["facts"]
        self.assertIsNone(f["none"])
        self.assertEqual(f["some"], {"text": "Context 42%", "more": "168k of 400k tokens", "near": False})
        self.assertEqual((f["near"]["text"], f["near"]["near"]), ("Context 80%", True))  # it compacts at 367k
        self.assertEqual((f["unknown"]["text"], f["unknown"]["more"]), ("Context 35.2k", "35,241 tokens"))  # no guessed percentage
        self.assertEqual((f["little"]["text"], f["over"]["text"], f["compacted"]["text"]), ("Context <1%", "Context 100%", "Context compacted"))


if __name__ == "__main__":
    unittest.main()
