"""Quick questions (an ask wake phrase): the claude command that keeps the quick agent to its two web tools, the
question with the date and place, a reply read from claude's stream, the web tools over pilot.py (always the Claude
Chrome, never the user's own), one sentence sent as soon as it ends, the answer spoken on the endpoint that asked, and
the hand-offs to the house and the agent. claude and pilot.py are faked: nothing is run, opened or spoken.

Run: .venv/bin/python -m unittest discover -s tests -v
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dispatch import endpoints, house_guard, quick, quick_web, service, transcripts, web  # noqa: E402
from dispatch.config import Config  # noqa: E402
from dispatch.voice.dictation import AutoSubmit, Dictation, first_question  # noqa: E402
from dispatch.voice.targets import QuickTarget, Targets  # noqa: E402

from test_wake_window import FakeTarget, make_vi  # noqa: E402

# Sunday, December 27, 2026, 9:58 AM in Beaverton (PST)
NOW = 1798394280.0


class Permissions(unittest.TestCase):
    """ask is a capability of its own, on in both presets: it can only answer."""

    def test_the_action_needs_the_ask_capability(self):
        self.assertEqual(endpoints.capability("ask"), "ask")
        self.assertEqual(endpoints.capability(" ASK "), "ask")
        self.assertIn("ask", endpoints.CAPABILITIES)
        self.assertIn("ask", endpoints.REFUSALS)

    def test_both_presets_allow_it(self):
        self.assertTrue(endpoints.PRESETS["private"]["ask"])
        self.assertTrue(endpoints.PRESETS["public"]["ask"])

    def test_a_wake_phrase_with_it_is_kept_lower_case(self):
        self.assertEqual(endpoints.wake_entry({"phrase": "Quick  question", "action": "Ask"}),
                         {"phrase": "Quick question", "action": "ask"})

    def test_the_settings_accept_it(self):
        self.assertIsNone(web.action_error("ask"))


class Question(unittest.TestCase):
    """The question with when and where it's asked, and the reply read back."""

    def test_the_context_says_the_day_time_zone_and_place(self):
        with mock.patch.dict(os.environ, {"TZ": "America/Los_Angeles"}):
            time.tzset()
            try:
                ctx = quick.context(NOW)
            finally:
                os.environ.pop("TZ", None)
        time.tzset()
        self.assertTrue(ctx.startswith("Sunday, December 27, 2026, "), ctx)
        self.assertIn("Pacific Standard Time (PST, UTC-08:00)", ctx)
        self.assertTrue(ctx.endswith("in Beaverton, Oregon"))

    def test_the_message_gives_the_context_then_the_question(self):
        msg = quick.message("  what day is it? ", NOW)
        self.assertTrue(msg.startswith("Now: "))
        self.assertTrue(msg.endswith("\nQuestion: what day is it?"))

    def test_a_reply_is_an_answer_or_a_hand_off(self):
        self.assertEqual(quick.parse(" It's Sunday. "), ("answer", "It's Sunday."))
        self.assertEqual(quick.parse("[home]"), ("home", ""))
        self.assertEqual(quick.parse("[Agent]."), ("agent", ""))
        self.assertEqual(quick.parse("Ask [home] about it"), ("answer", "Ask [home] about it"))


class Command(unittest.TestCase):
    """The claude command: Sonnet, only the web tools, nothing else."""

    def setUp(self):
        self.cmd = quick.command("/bin/claude", "/x/mcp.json")

    def value(self, flag):
        return self.cmd[self.cmd.index(flag) + 1]

    def test_it_asks_sonnet(self):
        self.assertEqual(self.value("--model"), "claude-sonnet-5-5")

    def test_only_the_web_tools(self):
        self.assertEqual(self.value("--tools"), "")
        self.assertIn("Bash", self.value("--disallowedTools"))
        self.assertEqual(self.value("--allowedTools"),
                         "mcp__dispatch-web__web_search,mcp__dispatch-web__read_page")
        self.assertIn("--strict-mcp-config", self.cmd)
        self.assertEqual(self.value("--permission-mode"), "dontAsk")
        self.assertEqual(self.value("--setting-sources"), "")
        self.assertIn("--no-session-persistence", self.cmd)

    def test_the_guard_hook_allows_only_the_web_tools(self):
        hook = json.loads(self.value("--settings"))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertTrue(hook.endswith("house_guard.py mcp__dispatch-web__"), hook)

    def test_the_mcp_config_runs_only_the_web_server(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(quick, "QUICK_DIR", tmp):
            path = quick.mcp_config()
            with open(path) as f:
                servers = json.load(f)["mcpServers"]
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(list(servers), ["dispatch-web"])
        self.assertTrue(servers["dispatch-web"]["args"][-1].endswith("quick_web.py"))


class Guard(unittest.TestCase):
    """house_guard.py with prefixes on its command line allows only those tools."""

    def run_guard(self, name, argv):
        out = io.StringIO()
        house_guard.main(io.StringIO(json.dumps({"tool_name": name})), out, argv)
        return out.getvalue()

    def test_the_web_tools_pass_and_nothing_else(self):
        argv = ["mcp__dispatch-web__"]
        self.assertEqual(self.run_guard("mcp__dispatch-web__web_search", argv), "")
        self.assertIn("deny", self.run_guard("mcp__home-assistant__HassTurnOn", argv))
        self.assertIn("deny", self.run_guard("Bash", argv))

    def test_without_prefixes_it_is_the_house_agents_guard(self):
        self.assertEqual(self.run_guard("mcp__home-assistant__HassTurnOn", []), "")
        self.assertIn("deny", self.run_guard("mcp__dispatch-web__web_search", []))


class Input(io.StringIO):
    """A process's stdin that keeps what was written after it's closed."""

    def close(self):
        self.sent = self.getvalue()
        super().close()


class FakeProc:
    """A claude process: what it's sent, and the stream-json lines it answers with."""

    def __init__(self, lines):
        self.stdin = Input()
        self.stdout = iter(json.dumps(x) + "\n" if isinstance(x, dict) else x for x in lines)
        self.killed = False
        self.done = False

    def poll(self):
        return 0 if self.killed or self.done else None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


def tool_use(name="mcp__dispatch-web__web_search"):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": {}}]}}


def result(text, error=False):
    return {"type": "result", "is_error": error, "result": text}


class AskerTest(unittest.TestCase):
    """Asker: a process started at the wake phrase, the question written to it, the reply read from its stream."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        patch = mock.patch.object(quick, "QUICK_DIR", self.tmp.name)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)
        self.procs, self.lines = [], []

    def popen(self, cmd, **kw):
        p = FakeProc(self.lines)
        p.cmd, p.kw = cmd, kw
        self.procs.append(p)
        return p

    def asker(self):
        return quick.Asker(claude="/bin/claude", popen=self.popen)

    def test_a_direct_answer(self):
        self.lines = [{"type": "system"}, result("It's Sunday, December 27th.")]
        got = self.asker().ask("what day is it?", now=NOW)
        self.assertEqual((got["kind"], got["text"], got["searches"], got["warm"]),
                         ("answer", "It's Sunday, December 27th.", 0, False))
        sent = json.loads(self.procs[0].stdin.sent)
        self.assertEqual(sent["type"], "user")
        self.assertIn("Question: what day is it?", sent["message"]["content"])
        self.assertTrue(self.procs[0].stdin.closed)  # the process is ended after its one question

    def test_a_search_says_so_once(self):
        self.lines = [tool_use(), tool_use("mcp__dispatch-web__read_page"), result("It's 45 and raining.")]
        searching = []
        got = self.asker().ask("weather?", on_search=lambda: searching.append(1), now=NOW)
        self.assertEqual(searching, [1])
        self.assertEqual(got["searches"], 2)
        self.assertEqual(got["text"], "It's 45 and raining.")

    def test_the_process_started_at_the_wake_phrase_is_used(self):
        self.lines = [result("Friday.")]
        a = self.asker()
        a.prepare()
        a.prepare()  # already one ready: no second
        self.assertEqual(len(self.procs), 1)
        got = a.ask("what day is New Year's Day?", now=NOW)
        self.assertTrue(got["warm"])
        self.assertEqual(len(self.procs), 1)
        self.assertNotIn("CLAUDE_CODE_SESSION_ID", self.procs[0].kw["env"])

    def test_a_hand_off(self):
        self.lines = [result("[home]")]
        self.assertEqual(self.asker().ask("turn off the lights", now=NOW)["kind"], "home")

    def test_too_many_lookups_fail(self):
        self.lines = [tool_use() for _ in range(quick.MAX_TOOL_CALLS + 2)] + [result("late")]
        with self.assertRaises(quick.QuickError):
            self.asker().ask("everything?", now=NOW)

    def test_an_error_or_no_reply_fails(self):
        self.lines = [result("overloaded", error=True)]
        with self.assertRaises(quick.QuickError):
            self.asker().ask("x?", now=NOW)
        self.lines = [{"type": "system"}]
        with self.assertRaises(quick.QuickError):
            self.asker().ask("x?", now=NOW)

    def test_no_claude_fails(self):
        with mock.patch.object(quick.agent, "find_claude", return_value=None):
            with self.assertRaises(quick.QuickError):
                quick.Asker(popen=self.popen).ask("x?")
            quick.Asker(popen=self.popen).prepare()  # never raises


class FakePilot:
    """pilot.py: records each command and answers as it would."""

    def __init__(self, fail_text=False):
        self.calls, self.fail_text = [], fail_text

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        verb = cmd[3]
        if verb == "open":
            return mock.Mock(returncode=0, stdout=f"Opened  |  {cmd[4]}#landed\n", stderr="")
        if verb == "text" and self.fail_text:
            return mock.Mock(returncode=1, stdout="", stderr="no such element")
        return mock.Mock(returncode=0, stdout="page text" if verb == "text" else "", stderr="")


class WebTools(unittest.TestCase):
    """web_search and read_page: a new tab in the Claude Chrome, its text, the tab closed."""

    def test_a_search_opens_google_reads_the_results_and_closes_the_tab(self):
        run = FakePilot()
        text, bad = quick_web.mcp_call("web_search", {"query": "portland weather"}, run)
        self.assertEqual((text, bad), ("page text", False))
        self.assertEqual([c[3] for c in run.calls], ["open", "text", "close"])
        self.assertTrue(run.calls[0][4].startswith("https://www.google.com/search?hl=en&q=portland+weather"))
        self.assertIn("#rcnt", run.calls[1])
        self.assertEqual(run.calls[2][4], run.calls[0][4] + "#landed")

    def test_always_the_claude_browser(self):
        run = FakePilot()
        quick_web.mcp_call("read_page", {"url": "https://example.com/a"}, run)
        for c in run.calls:
            self.assertEqual(c[1:3], ["--browser", "pilot"])
        self.assertNotIn("main", sum(run.calls, []))

    def test_the_tab_is_closed_when_reading_fails(self):
        run = FakePilot(fail_text=True)
        text, bad = quick_web.mcp_call("read_page", {"url": "https://example.com/a"}, run)
        self.assertTrue(bad)
        self.assertEqual(run.calls[-1][3], "close")

    def test_only_web_pages(self):
        for url in ("file:///etc/passwd", "http://localhost:8080", "http://tiamat.local", "http://192.168.1.194/",
                    "javascript:alert(1)", "chrome://settings", ""):
            self.assertIsNone(quick_web.web_url(url), url)
        self.assertEqual(quick_web.web_url("https://example.com/x"), "https://example.com/x")
        run = FakePilot()
        self.assertTrue(quick_web.mcp_call("read_page", {"url": "http://localhost/"}, run)[1])
        self.assertEqual(run.calls, [])

    def test_the_server_lists_two_tools_and_stops_after_max_calls(self):
        run = FakePilot()
        lines = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}]
        lines += [{"jsonrpc": "2.0", "id": 2 + n, "method": "tools/call",
                   "params": {"name": "web_search", "arguments": {"query": f"q{n}"}}}
                  for n in range(quick_web.MAX_CALLS + 1)]
        out = io.StringIO()
        quick_web.mcp_server(io.StringIO("".join(json.dumps(x) + "\n" for x in lines)), out, run)
        replies = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual([t["name"] for t in replies[1]["result"]["tools"]], ["web_search", "read_page"])
        calls = replies[2:]
        self.assertEqual([c["result"]["isError"] for c in calls], [False] * quick_web.MAX_CALLS + [True])
        self.assertEqual(sum(1 for c in run.calls if c[3] == "open"), quick_web.MAX_CALLS)


class OneSentence(unittest.TestCase):
    """The question is one sentence, sent as soon as it ends, with no submit word."""

    def test_the_first_question_is_kept(self):
        self.assertEqual(first_question("what day is it? and turn the music down"), "what day is it?")
        self.assertEqual(first_question("how far is the moon"), "how far is the moon")
        self.assertEqual(first_question("wow! that's far"), "wow!")

    def test_the_wait_after_it(self):
        auto = AutoSubmit("off")  # whatever the mode
        self.assertIsNone(auto.ask_wait(" "))
        self.assertEqual(auto.ask_wait("what day is it?"), 0)
        self.assertEqual(auto.ask_wait("how far is the moon"), AutoSubmit.ASK_UNSURE)
        self.assertEqual(auto.ask_wait("what's the weather in"), AutoSubmit.ASK_TRAILING)

    def vi(self):
        vi = make_vi()
        target = FakeTarget()
        target.asking = lambda: True
        vi.target, vi.dictation = target, Dictation(target)
        vi.submitted, vi.recorded = [], []
        vi.submit = lambda info=None, how="": vi.submitted.append((vi.dictation.committed(), how))
        vi.record = lambda outcome, info=None, **kw: vi.recorded.append(outcome)
        vi.show = lambda: None
        return vi

    def test_a_finished_question_is_sent_at_once_without_what_follows(self):
        vi = self.vi()
        vi.ask("What day is it? And turn the music down.", {"text": "", "wake": "", "action": "ask"})
        self.assertEqual(vi.submitted, [("What day is it?", "one sentence")])

    def test_an_unfinished_one_waits(self):
        vi = self.vi()
        vi.ask("What's the weather in", {"text": "", "wake": "", "action": "ask"})
        self.assertEqual(vi.submitted, [])
        self.assertEqual(vi.recorded, ["dictated"])

    def test_the_quick_target_asks_and_gets_no_origin_tag(self):
        asker = mock.Mock()
        quick_target = QuickTarget(lambda ev: None, lambda text: None, asker)
        targets = Targets(lambda ev: None, quick=quick_target, origin=lambda: "Kitchen")
        targets.aim("ask")
        asker.prepare.assert_called_once()
        self.assertTrue(targets.asking())
        self.assertEqual(targets.prefix(), "")
        targets.aim("type")
        self.assertFalse(targets.asking())


class Answering(unittest.TestCase):
    """QuickTarget: the answer is spoken, a search is announced, a hand-off is passed on, a failure is said briefly."""

    def run_target(self, got=None, error=None, handoff=None, search=False):
        spoken, events = [], []
        asker = mock.Mock()

        def ask(text, on_search=None):
            if search:
                on_search()
            if error:
                raise error
            return got
        asker.ask.side_effect = ask
        t = QuickTarget(events.append, spoken.append, asker, handoff)
        t.answer("what's up?")
        return spoken, events[-1]

    def test_an_answer_is_spoken(self):
        spoken, ev = self.run_target({"kind": "answer", "text": "Sunday.", "ms": 900, "searches": 0})
        self.assertEqual(spoken, ["Sunday."])
        self.assertEqual((ev["event"], ev["text"], ev["reply"], ev["handoff"], ev["ms"]),
                         ("ask", "what's up?", "Sunday.", None, 900))

    def test_a_search_is_announced_first(self):
        spoken, ev = self.run_target({"kind": "answer", "text": "Rain.", "ms": 3000, "searches": 1}, search=True)
        self.assertEqual(spoken, [QuickTarget.LOOKUP, "Rain."])

    def test_a_hand_off_says_what_the_handoff_says(self):
        spoken, ev = self.run_target({"kind": "home", "text": "", "ms": 800, "searches": 0},
                                     handoff=lambda kind, text: f"{kind}: {text}")
        self.assertEqual(spoken, ["home: what's up?"])
        self.assertEqual(ev["handoff"], "home")

    def test_a_failure_is_said_briefly(self):
        spoken, ev = self.run_target(error=quick.QuickError("no answer in 30 s"))
        self.assertEqual(spoken, [QuickTarget.FAILED])

    def test_enter_answers_in_its_thread(self):
        done = threading.Event()
        asker = mock.Mock()
        asker.ask.return_value = {"kind": "answer", "text": "Yes.", "ms": 1, "searches": 0}
        t = QuickTarget(lambda ev: None, lambda text: done.set(), asker)
        t.type_text("is it Sunday?")
        t.enter()
        self.assertTrue(done.wait(5))
        self.assertEqual(asker.ask.call_args[0][0], "is it Sunday?")


class HandOff(unittest.TestCase):
    """The service passes a handed-back question to the house or the endpoint's agent, if the endpoint may."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="quick-svc-"))
        self.svc = service.Service.__new__(service.Service)
        self.svc.config = Config(str(self.tmp / "config.json"))
        self.ep = {"id": "office", "name": "Office", "enabled": True, "permissions": dict(endpoints.PRESETS["private"])}
        self.svc.endpoint = lambda eid: self.ep

    def test_the_house_answers_a_house_question(self):
        self.svc.ask_home = mock.Mock(return_value="The lights are off.")
        self.assertEqual(self.svc.quick_handoff("office", "home", "turn off the lights"), "The lights are off.")
        self.svc.ask_home.assert_called_once_with("turn off the lights", origin="Office", endpoint="office")

    def test_an_endpoint_without_home_says_so(self):
        self.ep["permissions"]["home"] = False
        self.svc.ask_home = mock.Mock()
        self.assertEqual(self.svc.quick_handoff("office", "home", "lights off"), endpoints.REFUSALS["home"])
        self.svc.ask_home.assert_not_called()

    def test_no_agent_to_hand_to_says_so(self):
        self.svc._prompt_target = mock.Mock(return_value=None)
        self.assertEqual(self.svc.quick_handoff("office", "agent", "what's on my calendar?"),
                         "That needs more than a quick answer.")

    def test_an_agent_question_goes_to_the_endpoints_agent(self):
        jobs = mock.Mock()
        self.svc._prompt_target = mock.Mock(return_value="agent:~/notes")
        self.svc.agent_targets = mock.Mock()
        self.svc.agent_targets.get.return_value.jobs = jobs
        self.svc._emit_voice = lambda ev: None
        self.assertEqual(self.svc.quick_handoff("office", "agent", "what's on my calendar?"), "I'll ask Claude.")
        jobs.put.assert_called_once_with(("send", "[from Office] what's on my calendar?"))
        self.assertEqual(self.svc.asked[0], "office")


class Transcript(unittest.TestCase):
    """The answer goes with the question in the transcripts."""

    def test_the_answer_joins_the_question(self):
        rows = [{"ts": 100.0, "endpoint": "office", "outcome": "sent", "text": "what day is it?", "wake": "Quick question",
                 "action": "ask"},
                {"ts": 101.5, "endpoint": "office", "outcome": "answered", "text": "", "wake": "", "action": "ask",
                 "prompt": "Sunday."}]
        groups = transcripts.group(rows)
        self.assertEqual(len(groups), 1)
        self.assertEqual([p["outcome"] for p in groups[0]["parts"]], ["sent", "answered"])


if __name__ == "__main__":
    unittest.main()
