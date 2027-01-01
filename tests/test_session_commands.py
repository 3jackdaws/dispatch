"""Session commands (dispatch/voice/session_commands.py): what is said to an agent's Claude Code session itself, such as
"clear context" or "switch to sonnet". Which prompts are one, doing them on a session (a stand-in for Claude Code 2.1.352,
with its menus as its screen shows them and its transcript lines), that success is only reported once confirmed, the
order with prompts and a turn under way, and how they reach the pipeline, the service, the HUD and the Agent page. No
Claude Code, screen or audio runs. Run with `make test`.
"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

from dispatch.voice import agent, session_commands as sc
from dispatch.voice.targets import AgentTarget
from dispatch.web import create_app

from test_agent_panel import panel_service
from test_typed_prompt import phone_service
from test_wake_window import FakeTarget, Speech, hear, make_vi

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "dispatch", "static")
NODE = shutil.which("node")


class Words(unittest.TestCase):
    def test_the_whole_prompt_is_a_command(self):
        cases = {
            "clear": ["Clear context.", "clear the context", "Please clear the conversation", "um, clear the session", "reset the chat"],
            "new": ["new session", "Start a new session.", "start a fresh conversation", "restart Claude"],
            "compact": ["compact", "Compact the context.", "compact the conversation please"],
            "stop": ["Stop.", "stop it", "stop what you’re doing", "interrupt", "Stop Claude."],
            "which-model": ["What model are you using?", "which model is this", "What's the current model?", "which model is in use"],
        }
        for kind, texts in cases.items():
            for text in texts:
                with self.subTest(text):
                    self.assertEqual(sc.match(text), sc.Command(kind))

    def test_a_model_and_its_version(self):
        cases = {"switch to sonnet": ("sonnet", ""), "Use the Opus model.": ("opus", ""), "set the model to haiku": ("haiku", ""),
                 "can you switch to fable please": ("fable", ""), "change model to Claude Opus": ("opus", ""),
                 "Switch to Opus 5.5.": ("opus", "5.5"), "use sonnet five point five": ("sonnet", "5.5"),
                 "switch to opus five": ("opus", "5"), "switch back to the default model": ("default", "")}
        for text, (name, version) in cases.items():
            with self.subTest(text):
                self.assertEqual(sc.match(text), sc.Command("model", name, version))

    def test_an_effort(self):
        cases = {"set effort to high": "high", "set the reasoning effort level to extra high": "xhigh", "effort low": "low",
                 "max effort": "max", "Use medium effort.": "medium", "turn the effort up to high": "high"}
        for text, level in cases.items():
            with self.subTest(text):
                self.assertEqual(sc.match(text), sc.Command("effort", level))

    def test_a_sentence_with_the_words_in_it_is_a_prompt(self):
        for text in ("what model is used?", "clear the table in my notes", "clear", "clear context menus in the app", "",
                     "what model is used in the thermostat", "what model of car is this", "write a sonnet", "use the sonnet from my notes",
                     "switch to sonnet in the config file", "stop the timer", "stop using tabs", "add a new session to the calendar",
                     "new session notes", "compact the database", "is effort high on this", "set the high score to max",
                     "clear context and then list my tasks", "switch to the default branch", "use the default", "restart the server"):
            with self.subTest(text):
                self.assertIsNone(sc.match(text))


MODELS = [("Default (recommended)", "Use the default model (currently Opus 5.5) ·", "opus-5-5"),
          ("Opus", "Opus 5.5 · For complex work and everyday tasks ·", "opus-5-5"),
          ("Fable", "Fable 5.2 · For your toughest challenges ·", "fable-5-2"),
          ("Sonnet", "Sonnet 5.5 · Most efficient for simpler tasks ·", "sonnet-5-5"),
          ("Haiku", "Haiku 5.5 · Fastest for quick answers ·", "haiku-5-5")]
LEVELS = ["low", "medium", "high", "xhigh", "max"]
SLIDER = {"low": 9, "medium": 19, "high": 29, "xhigh": 39, "max": 49}


class FakeClaude:
    """agent.Agent's session, with Claude Code in it: menus drawn as 2.1.352 draws them, commands in the transcript."""

    def __init__(self, dir, up=True):
        self.path, self.name, self.dir = "/x/notes", "dispatch-notes", dir
        self.asks = os.path.join(dir, "asks")
        self.up, self.sid, self.state = up, 1, "idle"
        self.menu, self.cursor, self.ask, self.box = None, 0, False, ""
        self.model, self.level, self.confirm = "opus-5-5", "high", False  # confirm: it asks before switching the model
        self.deaf = False  # it does nothing with what's typed
        self.typed, self.pressed, self.slept, self.turn, self.early = [], [], 0, 0, False
        self.write({"type": "assistant", "message": {"model": "claude-opus-5-5", "content": [{"type": "text", "text": "hi"}]}})

    def file(self):
        return os.path.join(self.dir, f"{self.sid}.jsonl")

    def write(self, *entries):
        with open(self.file(), "a", encoding="utf-8") as f:
            f.writelines(json.dumps(e) + "\n" for e in entries)

    def said(self, command, out):
        self.write({"type": "user", "message": {"content": f"<command-name>/{command}</command-name>\n<command-args></command-args>"}},
                   {"type": "user", "message": {"content": f"<local-command-stdout>{out}</local-command-stdout>"}})

    # what session_commands uses of an Agent
    def running(self):
        return self.up

    def info(self):
        return {"sessionId": str(self.sid), "status": self.status()} if self.up else None

    def status(self):
        return None if not self.up else "waiting" if self.menu else self.state

    def transcript(self):
        return self.file() if self.up and os.path.exists(self.file()) else None

    def sleep(self, sec):
        self.slept += sec
        if self.state == "busy":
            self.turn -= sec
            if self.turn <= 0:
                self.state = "idle"

    def check_trusted(self):
        pass

    def forget(self):
        self.forgot = True

    def stop(self):
        self.up, self.menu, self.state = False, None, "idle"

    def start(self):
        self.up, self.sid = True, self.sid + 1

    def holding(self):
        return False

    def type(self, text, before_enter=None):
        self.guarded = before_enter()
        self.typed.append((text, self.state))
        if self.deaf:
            return
        command, _, arg = text[1:].partition(" ")
        if command == "clear":
            self.sid += 1
            self.said("clear", "")
        elif command == "compact":
            self.said("compact", "\033[2mCompacted (ctrl+o to see full summary)\033[22m")
        elif command == "model" and arg:
            self.said("model", f"Set model to `{sc.model_name(arg)}` and saved as your default for new sessions")
        else:
            self.menu, self.cursor = command, LEVELS.index(self.level) if command == "effort" else 1

    def interrupt(self):
        self.press("\033")

    def press(self, key):
        self.pressed.append(key)
        if key == sc.CLEAR_LINE:
            self.box = ""
        elif key == "\033" and self.menu:
            self.menu = None
        elif key == "\033" and self.state == "busy":
            self.state = "idle"
            if self.early:
                self.box = "the prompt"  # Claude Code gives it back
            else:
                self.write({"type": "user", "message": {"content": [{"type": "text", "text": "[Request interrupted by user]"}]}})
        elif self.menu == "model":
            self.cursor = (self.cursor + {sc.DOWN: 1, sc.UP: -1}.get(key, 0)) % len(MODELS)  # it goes around
            if self.ask and key == sc.ENTER or key == sc.SESSION_ONLY and not self.confirm:
                self.menu, self.ask, self.model = None, False, MODELS[self.cursor][2]
                self.said("model", f"Set model to `{sc.model_name(self.model)}` for this session only")
            elif key == sc.SESSION_ONLY:
                self.ask = True
        elif self.menu == "effort":
            self.cursor += {sc.RIGHT: 1, sc.LEFT: -1}.get(key, 0)
            if key == sc.SESSION_ONLY:
                self.menu, self.level = None, LEVELS[self.cursor]
                self.said("effort", f"Set effort level to {self.level} (this session only): Balanced")

    def screen_text(self):
        if self.ask:
            return "  Switch model?\n  This conversation is cached for the current model.\n  ❯ 1. Yes, switch\n    2. No, go back\n"
        if self.menu == "model":
            rows = [f"  {'❯' if i == self.cursor else ' '} {i + 1}. {(name + (' ✔' if i == 1 else '')).ljust(26)}{about}\n"
                    "                              $4/$20 per Mtok" for i, (name, about, _) in enumerate(MODELS)]
            return "\n".join(["❯ Select model 1. of cars", "  Select model", *rows, "  ↑/↓ to navigate · s to use this session only · enter to save"])
        if self.menu == "effort":
            return ("  Effort\n         Faster                             Smarter\n" + "─".rjust(10) + "\n"
                    + (" " * 9 + "─" * 41)[:SLIDER[LEVELS[self.cursor]]] + "▲" + "─" * 5 + "      Ultracode  off\n"
                    "         low     medium     high     xhigh      max      tab to toggle\n  ←/→ to adjust · s to use this session only")
        return f"▝▜██████▀  Haiku 5.5 with high effort · Claude Max\n────\n❯ {self.box}\n────\n  auto mode on"


class SessionCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.claude = FakeClaude(tmp.name)
        self.default("")

    def default(self, model):
        patch = mock.patch.object(sc, "default_model", return_value=model)
        patch.start()
        self.addCleanup(patch.stop)

    def run_it(self, text):
        self.reports = []
        return sc.run(self.claude, sc.match(text), lambda state, title=None, spoken=None: self.reports.append(state))

    def fails(self, text, why):
        with self.assertRaises(sc.Failed) as e:
            self.run_it(text)
        self.assertIn(why, str(e.exception))


class Doing(SessionCase):
    def test_clear_is_done_once_the_session_is_another(self):
        self.assertEqual(self.run_it("clear context").title, "Session cleared")
        self.assertEqual(self.claude.typed, [("/clear", "idle")])
        self.claude.deaf = True
        self.fails("clear context", "didn't confirm")

    def test_a_model_is_picked_for_this_session_only(self):
        for text, title in (("switch to haiku", "Model: Haiku 5.5"), ("use the opus model", "Model: Opus 5.5"), ("switch to fable 5", "Model: Fable 5.2")):
            with self.subTest(text):
                self.assertEqual(self.run_it(text).title, title)
                self.assertNotIn("❯ 1. Yes", self.claude.screen_text())
        self.assertEqual({t for t, _ in self.claude.typed}, {"/model"})  # never with a name, which changes the default
        self.assertNotIn(sc.ENTER, self.claude.pressed)

    def test_the_question_before_switching_a_cached_conversation_is_answered(self):
        self.claude.confirm = True
        self.assertEqual(self.run_it("switch to sonnet").spoken, "Now using Sonnet 5.5.")
        self.assertEqual(self.claude.pressed.count(sc.ENTER), 1)

    def test_a_model_that_is_already_the_default_is_named(self):
        self.default("claude-opus-5-6")  # not in the menu when another is in use
        self.assertEqual(self.run_it("switch to opus").title, "Model: Opus 5.6")
        self.assertEqual(self.run_it("switch to the default model").title, "Model: Opus 5.6")
        self.assertEqual(self.claude.typed, [("/model claude-opus-5-6", "idle")] * 2)

    def test_a_newer_model_that_this_claude_code_does_not_support_is_passed_over(self):
        rows = [sc.Row(1, "Sonnet 5.5", "Most efficient"), sc.Row(2, "Sonnet 5.6", "Not supported in this version of Claude Code")]
        self.assertEqual(sc.pick(rows, sc.Command("model", "sonnet")).n, 1)
        self.assertIsNone(sc.pick(rows, sc.Command("model", "sonnet", "5.6")))

    def test_a_model_that_is_not_in_the_menu_fails_and_closes_it(self):
        self.fails("switch to opus 4.1", "Opus 4.1 isn't in Claude Code's model menu")
        self.assertIsNone(self.claude.menu)

    def test_a_menu_that_does_not_open_fails(self):
        self.claude.deaf = True
        self.fails("switch to sonnet", "menu didn't open")
        self.assertEqual(self.claude.pressed, [])

    def test_effort_both_ways(self):
        for text, title in (("max effort", "Effort: max"), ("set effort to low", "Effort: low")):
            self.assertEqual(self.run_it(text).title, title)
        self.assertEqual({t for t, _ in self.claude.typed}, {"/effort"})

    def test_compact_and_nothing_to_compact(self):
        self.assertEqual(self.run_it("compact").title, "Context compacted")
        self.claude.type = lambda text, before=None: self.claude.said("compact", "Error: No messages to compact")
        self.fails("compact", "nothing to compact yet")

    def test_which_model_is_the_later_of_the_last_reply_and_the_last_switch(self):
        self.assertEqual(self.run_it("which model are you using").title, "Model: Opus 5.5")
        self.run_it("switch to sonnet")
        self.assertEqual(self.run_it("which model are you using").title, "Model: Sonnet 5.5")
        self.claude.write({"type": "user", "message": {"content": [{"type": "tool_result", "content": "Set model to `Fable 5.2`"}]}})
        self.assertEqual(self.run_it("which model are you using").title, "Model: Sonnet 5.5")
        self.claude.sid += 1  # a new session, with nothing in it: its banner says
        self.assertEqual(self.run_it("which model are you using").title, "Model: Haiku 5.5")

    def test_a_new_session(self):
        self.assertEqual(self.run_it("new session").title, "New session")
        self.assertEqual((self.claude.up, self.claude.sid), (True, 2))
        self.claude.start = lambda: None
        self.fails("new session", "didn't start")

    def test_without_a_session_running(self):
        self.claude.up = False
        self.assertEqual(self.run_it("clear context").title, "Session cleared")
        self.assertEqual(self.claude.typed, [])
        self.fails("compact", "isn't running")
        self.fails("which model are you using", "isn't running")
        self.assertEqual(self.run_it("switch to sonnet").title, "Model: Sonnet 5.5")  # it is started


class Busy(SessionCase):
    def test_a_command_waits_for_the_turn_to_end(self):
        self.claude.state, self.claude.turn = "busy", 60
        self.assertEqual(self.run_it("clear context").title, "Session cleared")
        self.assertEqual(self.claude.typed, [("/clear", "idle")])
        self.assertEqual(self.reports, ["waiting", "running"])
        self.assertGreaterEqual(self.claude.slept, 60)

    def test_a_turn_that_never_ends_is_a_failure(self):
        self.claude.state, self.claude.turn = "busy", 1e9
        self.fails("clear context", "still working")
        self.assertEqual(self.claude.typed, [])

    def test_a_session_waiting_for_an_answer(self):
        self.claude.menu = "permission"
        self.fails("clear context", "waiting for an answer")
        self.assertEqual(self.claude.typed, [])
        self.assertEqual(self.run_it("new session").title, "New session")

    def test_stop(self):
        self.assertEqual(self.run_it("stop").title, "Nothing to stop")
        self.assertEqual(self.claude.pressed, [])  # (Escape twice on an idle session opens its rewind menu)
        self.claude.state, self.claude.turn = "busy", 60
        self.assertEqual(self.run_it("stop").title, "Stopped")
        self.assertEqual(self.claude.pressed, ["\033"])

    def test_a_prompt_stopped_before_it_began_does_not_stay_in_the_box(self):
        self.claude.state, self.claude.turn, self.claude.early = "busy", 60, True
        self.assertEqual(self.run_it("stop").title, "Stopped")
        self.assertEqual(self.claude.box, "")

    def test_a_stop_that_does_not_stop_it_fails(self):
        self.claude.state, self.claude.turn, self.claude.press = "busy", 1e9, lambda key: None
        self.fails("stop", "still working")


class Target(unittest.TestCase):
    """AgentTarget.command: the events, what is said, and the order with prompts."""

    def setUp(self):
        self.events, self.spoken, self.sent, self.ended = [], [], [], threading.Event()
        self.go = threading.Event()
        agent_ = SimpleNamespace(place="/x/notes", path="/x/notes", name="dispatch-notes", asks="/nonexistent", info=lambda: {"sessionId": "s2"},
                                 send=lambda text: self.sent.append(text))
        self.target = AgentTarget(agent_, lambda ev: None)

    def emit(self, ev):
        self.events.append(ev)
        if ev.get("state") in ("done", "failed"):
            self.ended.set()

    def command(self, text, run):
        with mock.patch.object(sc, "run", run):
            self.target.command(sc.match(text), said=text, emit=self.emit, say=self.spoken.append)
            self.assertTrue(self.ended.wait(5))

    def test_done_is_shown_and_said_only_when_it_is(self):
        def run(agent_, cmd, report):
            self.assertEqual([e["state"] for e in self.events], ["running"])
            self.assertEqual(self.spoken, [])
            return sc.Result("Session cleared", "Session cleared.")
        self.command("clear context", run)
        done = next(e for e in self.events if e["state"] == "done")
        self.assertEqual((done["title"], done["said"], done["session"], done["directory"]),
                         ("Session cleared", "clear context", "s2", "/x/notes"))
        self.assertEqual(self.spoken, ["Session cleared."])
        self.assertEqual(len({e["id"] for e in self.events if e["event"] == "command"}), 1)

    def test_a_failure_says_why(self):
        self.command("switch to sonnet", mock.Mock(side_effect=sc.Failed("Claude Code didn't confirm it.")))
        self.assertEqual((self.events[-1]["state"], self.events[-1]["title"]), ("failed", "Model not changed"))
        self.assertEqual(self.spoken, ["Model not changed. Claude Code didn't confirm it."])

    def test_a_prompt_said_after_a_command_waits_for_it_and_stop_does_not(self):
        order = []

        def run(agent_, cmd, report):
            if cmd.kind == "clear":
                self.go.wait(5)
            order.append(cmd.kind)
            return sc.Result("x", "x.")
        self.target.agent.send = lambda text, on_held=None, mine=None: (order.append(text), self.ended.set())
        with mock.patch.object(sc, "run", run):
            self.target.command(sc.match("clear context"), emit=lambda ev: None)
            self.target.queue("next")
            self.target.command(sc.match("stop"), emit=lambda ev: self.go.set() if ev.get("state") == "done" else None)
            self.assertTrue(self.ended.wait(5))
        self.assertEqual(order, ["stop", "clear", "next"])


class Pipeline(unittest.TestCase):
    """What is said on an endpoint: a command goes to the session, never as a prompt."""

    def setUp(self):
        self.vi, self.kept, self.commands, self.entered = make_vi(), [], [], []
        self.vi.keep = self.kept.append
        test = self

        class Agent(FakeTarget):
            where = "/x/notes"

            def agent_dir(self):
                return self.where

            def command(self, cmd, said="", emit=None, say=None):
                test.commands.append((cmd.kind, cmd.arg, said))
                test.assertIs(emit, test.vi.emit)
                test.assertIs(say, test.vi.say)

            def enter(self):
                test.entered.append(self.text)
        self.vi.target = self.vi.dictation.target = Agent()

    def phrase(self, text):
        hear(self.vi, Speech.blocks(text) + Speech.silence())

    def test_a_command_is_done_and_listening_stops(self):
        self.phrase("Computer clear context")
        self.assertEqual(self.commands, [("clear", "", "clear context")])
        self.assertEqual((self.entered, self.vi.target.text, self.vi.listening), ([], "", False))
        self.assertEqual([(r["outcome"], r["prompt"]) for r in self.kept], [("command", "clear context")])
        self.assertNotIn("submitted", [e["event"] for e in self.vi.events])

    def test_with_the_submit_word_or_in_two_phrases(self):
        self.phrase("Computer switch to sonnet submit")
        self.phrase("Computer switch to")
        self.phrase("haiku submit")
        self.assertEqual([c[1] for c in self.commands], ["sonnet", "haiku"])
        self.assertEqual(self.entered, [])

    def test_a_phrase_of_a_longer_prompt_is_part_of_it(self):
        self.phrase("Computer explain how these differ")
        self.phrase("clear context")
        self.phrase("new session submit")
        self.assertEqual(self.commands, [])
        self.assertEqual(self.entered, ["explain how these differ clear context new session"])

    def test_only_words_where_there_is_no_session(self):
        self.vi.target.where = None
        self.phrase("Computer clear context submit")
        self.assertEqual((self.commands, self.entered), ([], ["clear context"]))

    def test_held_on_a_phone_it_waits_for_the_button(self):
        self.vi.wake("talk button")
        self.vi.hold_active = True
        self.phrase("stop")
        self.assertEqual(self.commands, [])
        self.vi.hold_up()
        self.assertEqual(self.commands, [("stop", "", "stop")])

    def test_a_room_that_lost_the_wake_race_does_nothing(self):
        self.vi.race_settled = lambda: False
        self.phrase("Computer new session")
        self.assertEqual(self.commands, [])


class ServiceSide(unittest.TestCase):
    """Text typed on the pages, and what the service keeps for them."""

    def agents(self, svc):
        def get(path, window, emit):
            return SimpleNamespace(
                command=lambda cmd, said, emit, say: (self.done.append((path, cmd.kind, said)), say("Session cleared."), "c1")[-1],
                prompt=lambda text: self.done.append(("send", text)), queue=lambda text: self.done.append(("send", text)))
        self.done = []
        svc.agent_targets = SimpleNamespace(get=get)

    def test_typed_on_the_phone(self):
        svc, folder = phone_service()
        self.agents(svc)
        svc.browsers = {}
        out = svc.typed_prompt("phone", "Clear context", expect=folder)
        self.assertEqual((self.done, out["command"]), ([(folder, "clear", "Clear context")], "c1"))
        self.assertEqual(svc.history.query("phone")["transcripts"][0]["outcome"], "command")
        self.assertEqual(svc.tts.jobs[-1].text, "Session cleared.")

    def test_typed_on_the_mac(self):
        folder = os.path.realpath(tempfile.mkdtemp(prefix="commands-"))
        svc = panel_service(folder)
        self.agents(svc)
        self.assertEqual(svc.desk_prompt(folder, "clear context")["command"], "c1")
        self.assertNotIn("command", svc.desk_prompt(folder, "clear the table"))
        self.assertEqual(self.done[1], ("send", "[from Office] clear the table"))

    def test_the_kept_commands(self):
        folder = os.path.realpath(tempfile.mkdtemp(prefix="commands-"))
        svc = panel_service(folder)
        phone = mock.Mock()
        svc.browsers = {"phone": phone}

        def ev(cid, state, command="model", spoken=""):
            svc._emit_voice({"event": "command", "id": cid, "command": command, "state": state, "title": cid, "directory": folder,
                             "said": "words", "spoken": spoken, "session": None, "at": 1.0, "endpoint": "phone"})
        ev("a", "running")
        ev("a", "done", spoken="Now using Sonnet 5.5.")
        self.assertEqual([(c["id"], c["state"]) for c in svc.commands(folder)], [("a", "done")])
        phone.submitted.assert_called_once_with("words")
        phone.spoke.assert_called_once_with("Now using Sonnet 5.5.")
        ev("b", "failed")
        ev("c", "done", command="clear")
        self.assertEqual([c["id"] for c in svc.commands(folder)], ["c"])  # a cleared session starts without them
        got = TestClient(create_app(svc)).get("/v1/agents/commands", params={"directory": folder}).json()
        self.assertEqual([c["id"] for c in got["commands"]], ["c"])


class Transcript(unittest.TestCase):
    def test_a_slash_command_does_not_leave_the_agent_working(self):
        for text in ("<command-name>/model</command-name>", "<local-command-stdout>Set model to `Sonnet 5.5`</local-command-stdout>"):
            self.assertIsNone(agent.turn_start({"type": "user", "message": {"content": text}}), text)
        self.assertEqual(agent.turn_start({"type": "user", "message": {"content": "<command-name>/review</command-name>"}}), "prompt")

    def test_a_compacted_sessions_summary_is_not_a_prompt(self):
        entry = {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content": "This session is being continued"}}
        self.assertIsNone(agent.turn_start(entry))
        self.assertEqual(agent.messages(entry), [])

    def test_the_session_in_the_screen_is_read_from_its_own_file(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(agent, "SESSIONS", d):
            for pid, sid in ((50, "ours"), (60, "another")):
                with open(os.path.join(d, f"{pid}.json"), "w", encoding="utf-8") as f:
                    json.dump({"sessionId": sid, "status": "busy"}, f)

            def run(cmd, **_):
                return SimpleNamespace(stdout="\t49.dispatch-x\t(Detached)\n" if "-ls" in cmd else "   60     1\n   50    49\n")
            a = agent.Agent("/x", run=run, screen="screen", claude="claude", stamps=d, name="dispatch-x", asks=d)
            self.assertEqual((a.info()["sessionId"], a.status()), ("ours", "busy"))


HUD = r"""
const chat = require(process.argv[1])
const out = JSON.parse(process.argv[2]).map(events => {
  let hud = null
  for (const ev of events) hud = chat.hudUpdate(hud, ev, null, 1000)
  const bar = hud && chat.hudBar(hud, { place: 'Office' })
  return hud && { state: hud.state, title: hud.command && hud.command.title, cards: (hud.cards || []).map(c => c.title), earlier: hud.earlier.length,
    lead: bar.lead, parts: bar.parts, tone: bar.tone, live: bar.live, linger: chat.hudLinger(hud) }
})
const av = require(process.argv[3])
const turns = [{ role: 'user', time: '2026-12-27T10:00:00Z' }, { role: 'assistant', time: '2026-12-27T10:00:09Z' }]
const at = s => Date.parse(s) / 1000
const page = av.withCommands(turns, [{ id: 'busy', state: 'waiting', at: 1 }, { id: 'last', state: 'done', at: at('2026-12-27T10:01:00Z') },
  { id: 'first', state: 'done', at: at('2026-12-27T09:59:00Z') }]).map(x => x.command ? x.command.id : x.turn.role)
console.log(JSON.stringify({ out, page }))
"""


@unittest.skipUnless(NODE, "node isn't installed")
class Shown(unittest.TestCase):
    """The HUD's state (static/chat.js) and the plates among the Agent page's turns (notes_viewer/static/agent.js)."""

    def test_the_hud_and_the_page(self):
        wake = {"event": "voice", "state": "listening", "agent": "/x/notes", "endpoint": "office"}
        idle = {"event": "voice", "state": "idle"}

        def cmd(state, title, step=0, command="clear", **more):
            return {"event": "command", "id": "c", "step": step, "command": command, "state": state, "title": title, "detail": "",
                    "said": "clear context", "directory": "/x/notes", "endpoint": "office", "at": 1, **more}
        sent = [wake, {"event": "submitted", "text": "go"}, {"event": "agent", "did": "send"}]
        replied = {"event": "agent-transcript", "directory": "/x/notes", "session": "s", "busy": False, "reset": False,
                   "messages": [{"role": "user", "text": "go"}, {"role": "assistant", "text": "Done."}]}
        cases = [
            [wake, cmd("running", "Clearing the session"), idle],
            [*sent, replied, wake, cmd("running", "Clearing the session"), idle, cmd("done", "Session cleared", 1)],
            [*sent, replied, wake, cmd("running", "Switching the model", command="model"), idle,
             cmd("failed", "Model not changed", 1, "model", detail="Claude Code didn't confirm it.")],
            [wake, cmd("running", "Clearing the session"), idle, *sent, cmd("done", "Session cleared", 1)],
            [wake, cmd("running", "Clearing the session"), idle, wake, cmd("done", "Session cleared", 1)],
        ]
        got = json.loads(subprocess.run([NODE, "-e", HUD, os.path.join(STATIC, "chat.js"), json.dumps(cases),
                                         os.path.join(ROOT, "dispatch", "notes_viewer", "static", "agent.js")],
                                        capture_output=True, text=True, check=True).stdout)
        running, done, failed, over, listening = got["out"]
        self.assertEqual((running["state"], running["title"], running["live"]), ("command", "Clearing the session", "spin"))
        self.assertEqual((done["title"], done["tone"], done["earlier"], done["parts"]),
                         ("Session cleared", "ok", 0, ["“clear context”", "notes", "Office"]))
        self.assertLess(done["linger"], 60_000)
        self.assertEqual((failed["title"], failed["tone"], failed["parts"][0]), ("Model not changed", "bad", "Claude Code didn't confirm it."))
        self.assertGreater(failed["earlier"], 0)
        self.assertEqual((over["state"], over["cards"]), ("sent", ["Session cleared"]))  # another prompt's HUD: a card in it
        self.assertEqual((listening["state"], listening["cards"]), ("listening", ["Session cleared"]))
        self.assertEqual(got["page"], ["first", "user", "assistant", "last", "busy"])


if __name__ == "__main__":
    unittest.main()
