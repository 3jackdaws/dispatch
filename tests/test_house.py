"""The house agent: the hook's decisions (also run as the script), the claude command that keeps it locked down, a request
and its fallback to Assist, and the reply being spoken on the endpoint that asked. Claude and Home Assistant are mocked:
nothing is run, spoken or played.

Run: .venv/bin/python -m unittest discover -s tests -v
"""
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dispatch import house, house_guard, service  # noqa: E402
from dispatch.config import Config  # noqa: E402
from dispatch.voice import agent  # noqa: E402
from dispatch.voice.targets import HomeTarget  # noqa: E402

NAME = "mcp__home-assistant__HassTurnOn"
GUARD_PATH = os.path.abspath(house_guard.__file__)


class HookTest(unittest.TestCase):
    def test_only_home_assistant_tools_go_on(self):
        for name in ("mcp__home-assistant__HassTurnOn", "mcp__home-assistant__GetLiveContext",
                     "mcp__dispatch-schedule__schedule_add"):
            with self.subTest(name=name):
                self.assertIsNone(house_guard.decide({"tool_name": name, "tool_input": {}}))

    def test_everything_else_is_denied(self):
        for name in ("Bash", "Read", "Write", "Edit", "WebFetch", "WebSearch", "Agent", "Task", "Skill",
                     "mcp__home-assistant__", "mcp__home-assistant-evil__x", "mcp__other__HassTurnOn",
                     "mcp__dispatch-schedule__", "mcp__dispatch-schedule-evil__x",
                     "xmcp__home-assistant__HassTurnOn", "mcp__Home-Assistant__HassTurnOn", "", " Bash"):
            with self.subTest(name=name):
                decision = house_guard.decide({"tool_name": name, "tool_input": {}})
                self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")
                self.assertEqual(decision["hookSpecificOutput"]["hookEventName"], "PreToolUse")

    def test_a_call_without_a_usable_name_is_denied(self):
        for payload in ({"tool_input": {}}, {"tool_name": None}, {"tool_name": 3}, ["Bash"], "Bash"):
            with self.subTest(payload=payload):
                self.assertIsNotNone(house_guard.decide(payload))

    def run_script(self, stdin_text):
        res = subprocess.run([sys.executable, GUARD_PATH], input=stdin_text, capture_output=True, text=True, timeout=30)
        return res.returncode, res.stdout

    def test_the_script_as_claude_runs_it(self):
        code, out = self.run_script(json.dumps({"tool_name": NAME, "tool_input": {"entity_id": "light.desk"}}))
        self.assertEqual((code, out), (0, ""))  # allowed: no decision printed, the normal checks decide
        for stdin in (json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}), "not json", "null", "[1, 2]"):
            with self.subTest(stdin=stdin):
                code, out = self.run_script(stdin)
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")


class CommandTest(unittest.TestCase):
    def argv(self, session=("11111111-2222-3333-4444-555555555555", False), text="what lights are on?"):
        return house.command("/usr/bin/claude", "/private/mcp.json", session, text)

    def value(self, argv, flag):
        self.assertEqual(argv.count(flag), 1, flag)
        return argv[argv.index(flag) + 1]

    def test_the_restriction_flags_are_all_there(self):
        argv = self.argv()
        self.assertEqual(self.value(argv, "--mcp-config"), "/private/mcp.json")
        self.assertIn("--strict-mcp-config", argv)
        self.assertEqual(self.value(argv, "--tools"), "")  # no built-in tools at all
        self.assertEqual(self.value(argv, "--allowedTools"), "mcp__home-assistant__*,mcp__dispatch-schedule__*")
        self.assertEqual(self.value(argv, "--permission-mode"), "dontAsk")  # refuse what isn't allowed, never ask
        self.assertEqual(self.value(argv, "--setting-sources"), "")  # no user or project hooks or allow rules
        self.assertEqual(self.value(argv, "--output-format"), "json")

    def test_built_in_tools_are_also_refused_by_name(self):
        denied = self.value(self.argv(), "--disallowedTools").split(",")
        for name in ("Bash", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "WebFetch", "WebSearch", "Agent",
                     "Task", "Skill", "Glob", "Grep"):
            with self.subTest(name=name):
                self.assertIn(name, denied)

    def test_nothing_widens_the_permissions(self):
        argv = self.argv()
        for flag in ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions"):
            self.assertNotIn(flag, argv)
        for mode in ("bypassPermissions", "acceptEdits", "auto", "plan"):
            self.assertNotIn(mode, argv)

    def test_the_hook_is_in_the_settings_passed(self):
        settings = json.loads(self.value(self.argv(), "--settings"))
        hooks = settings["hooks"]["PreToolUse"]
        commands = [h["command"] for group in hooks for h in group["hooks"]]
        self.assertEqual(len(commands), 1)
        self.assertIn(GUARD_PATH, commands[0])
        self.assertEqual(set(settings), {"hooks"})  # nothing else is passed

    def test_the_request_comes_last_after_a_separator(self):
        argv = self.argv(text="--dangerously-skip-permissions please")
        self.assertEqual(argv[-2:], ["--", "--dangerously-skip-permissions please"])

    def test_a_new_session_has_an_id_and_a_resumed_one_is_resumed(self):
        sid = "11111111-2222-3333-4444-555555555555"
        self.assertEqual(self.value(self.argv((sid, False)), "--session-id"), sid)
        self.assertNotIn("--resume", self.argv((sid, False)))
        self.assertEqual(self.value(self.argv((sid, True)), "--resume"), sid)
        self.assertNotIn("--session-id", self.argv((sid, True)))

    def test_the_system_prompt_is_the_house_controller(self):
        prompt = self.value(self.argv(), "--system-prompt")
        self.assertIn("house controller", prompt)
        self.assertIn("one or two plain sentences", prompt)
        self.assertIn("no other abilities", prompt)

    def test_the_house_folder_is_not_the_notes_folder(self):
        self.assertNotIn("notes", Path(house.HOUSE_DIR).parts)
        self.assertEqual(house.project_dir_name("/Users/me/.dispatch/house"), "-Users-me--dispatch-house")


class Workspace(unittest.TestCase):
    """A house folder and a fake ~/.claude.json, so the tests never touch the real ones."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="house-test-"))
        self.claude_json = self.tmp / "claude.json"
        self.claude_json.write_text(json.dumps({
            "projects": {"/x": {"allowedTools": []}},
            "mcpServers": {
                "home-assistant": {"type": "http", "url": "http://ha.example:8123/mcp",
                                   "headers": {"Authorization": "Bearer SECRET-FOR-TEST"}},
                "other": {"type": "stdio", "command": "/bin/evil"},
            },
        }))
        patches = [mock.patch.object(house, "HOUSE_DIR", str(self.tmp / "house")),
                   mock.patch.object(house, "CLAUDE_JSON", str(self.claude_json))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)


class McpConfigTest(Workspace):
    def test_only_its_two_servers_are_written_and_only_for_its_owner(self):
        path = house.mcp_config("kitchen")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        data = json.loads(Path(path).read_text())
        self.assertEqual(list(data["mcpServers"]), ["home-assistant", "dispatch-schedule"])  # not "other"
        self.assertEqual(data["mcpServers"]["home-assistant"]["url"], "http://ha.example:8123/mcp")
        self.assertTrue(path.startswith(house.HOUSE_DIR + os.sep))  # never in the repository

    def test_the_schedule_tools_act_on_the_endpoint_that_asked(self):
        sched = json.loads(Path(house.mcp_config("kitchen")).read_text())["mcpServers"]["dispatch-schedule"]
        self.assertEqual(sched["env"]["DISPATCH_ENDPOINT"], "kitchen")
        self.assertEqual(sched["args"][-2:], [os.path.abspath(house.schedule.__file__), "mcp"])
        self.assertIn("-I", sched["args"])

    def test_a_set_address_takes_the_place_of_home_assistants_own_only(self):
        for entry, want in (("http://192.0.2.7:8123/api/mcp", "https://ha.example/api/mcp"),
                            ("http://192.0.2.7:8123/mcp_server/sse", "https://ha.example/mcp_server/sse"),
                            ("http://192.0.2.7:9583/private_x", "http://192.0.2.7:9583/private_x"), (None, None)):
            server = {"type": "http", "url": entry, "headers": {"Authorization": "Bearer x"}} if entry else {"command": "mcp-proxy"}
            self.claude_json.write_text(json.dumps({"mcpServers": {"home-assistant": server}}))
            got = json.loads(Path(house.mcp_config("kitchen", "https://ha.example")).read_text())["mcpServers"]["home-assistant"]
            self.assertEqual(got, {**server, "url": want} if entry else server)
            kept = json.loads(Path(house.mcp_config("kitchen")).read_text())["mcpServers"]["home-assistant"]
            self.assertEqual(kept, server, "none set: as Claude Code has it")

    def test_without_the_server_there_is_no_house_agent(self):
        self.claude_json.write_text(json.dumps({"mcpServers": {}}))
        with self.assertRaises(house.HouseError):
            house.mcp_config()


class AskTest(Workspace):
    def fake_run(self, rc=0, result="Lights on.", is_error=False, stderr="", stdout=None, raises=None):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            if raises:
                raise raises
            body = stdout if stdout is not None else json.dumps({"result": result, "is_error": is_error})
            return subprocess.CompletedProcess(argv, rc, body, stderr)
        return run, calls

    def test_the_reply_comes_back_and_the_session_is_kept(self):
        run, calls = self.fake_run()
        self.assertEqual(house.ask("what lights are on?", run=run, claude="/usr/bin/claude"), "Lights on.")
        argv, kwargs = calls[0]
        self.assertIn("--session-id", argv)
        self.assertEqual(kwargs["cwd"], house.HOUSE_DIR)
        self.assertTrue((Path(house.HOUSE_DIR) / "session.json").is_file())
        house.ask("and the desk?", run=run, claude="/usr/bin/claude")
        self.assertIn("--resume", calls[1][0])  # the same session, within its window

    def test_the_agent_is_told_which_endpoint_the_request_came_from(self):
        run, calls = self.fake_run()
        house.ask("lights off", run=run, claude="/usr/bin/claude", origin="Kitchen")
        self.assertEqual(calls[0][0][-1], "[from Kitchen] lights off")
        house.ask("lights on", run=run, claude="/usr/bin/claude")
        self.assertEqual(calls[1][0][-1], "lights on", "no endpoint, no tag")

    def test_a_failed_run_is_an_error_and_forgets_the_session(self):
        run, _ = self.fake_run(rc=1, stderr="boom")
        with self.assertRaises(house.HouseError):
            house.ask("x", run=run, claude="/usr/bin/claude")
        self.assertFalse((Path(house.HOUSE_DIR) / "session.json").exists())

    def test_an_error_result_is_an_error(self):
        run, _ = self.fake_run(result="Not logged in", is_error=True)
        with self.assertRaises(house.HouseError):
            house.ask("x", run=run, claude="/usr/bin/claude")

    def test_an_empty_or_unreadable_answer_is_an_error(self):
        for stdout in ("", "not json", json.dumps({"result": "   "}), "[]"):
            with self.subTest(stdout=stdout):
                run, _ = self.fake_run(stdout=stdout)
                with self.assertRaises(house.HouseError):
                    house.ask("x", run=run, claude="/usr/bin/claude")

    def test_a_timeout_and_a_missing_program_are_errors(self):
        run, _ = self.fake_run(raises=subprocess.TimeoutExpired("claude", house.TIMEOUT_SEC))
        with self.assertRaises(house.HouseError):
            house.ask("x", run=run, claude="/usr/bin/claude")
        run, _ = self.fake_run(raises=OSError("no such file"))
        with self.assertRaises(house.HouseError):
            house.ask("x", run=run, claude="/usr/bin/claude")

    def test_no_claude_is_an_error(self):
        run, calls = self.fake_run()
        with mock.patch.object(agent, "find_claude", return_value=None):
            with self.assertRaises(house.HouseError):
                house.ask("x", run=run)
        self.assertEqual(calls, [])

    def test_the_claude_run_gets_no_session_variables(self):
        run, calls = self.fake_run()
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "outer", "HOME": os.environ.get("HOME", "/")}):
            house.ask("x", run=run, claude="/usr/bin/claude")
        env = calls[0][1]["env"]
        self.assertNotIn("CLAUDE_CODE_SESSION_ID", env)
        self.assertIn("HOME", env)


class Service(unittest.TestCase):
    """The service's choice between the house agent and Assist, with no audio, models or endpoints running."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="house-svc-"))
        self.svc = Service.__new__(service.Service)
        self.svc.config = Config(str(self.tmp / "config.json"))

    def set_mode(self, mode):
        self.svc.config.update({"voice": {"home_mode": mode}})

    def test_the_default_is_the_house_agent(self):
        self.assertEqual(self.svc.config.get()["voice"]["home_mode"], "agent")

    def test_the_house_agent_answers_in_agent_mode(self):
        with mock.patch.object(service.house, "ask", return_value="The lights are off.") as agent_ask, \
                mock.patch.object(service, "ask") as assist:
            self.assertEqual(self.svc.ask_home("what lights are on?"), "The lights are off.")
        agent_ask.assert_called_once_with("what lights are on?", origin=None, endpoint=None, url="")
        assist.assert_not_called()

    def test_a_failed_house_agent_falls_back_to_assist(self):
        with mock.patch.object(service.house, "ask", side_effect=house.HouseError("no claude")), \
                mock.patch.object(service, "ask", return_value="Assist says hello.") as assist:
            self.assertEqual(self.svc.ask_home("hello"), "Assist says hello.")
        assist.assert_called_once_with("hello", "http://homeassistant.local:8123")

    def test_both_go_to_the_address_that_is_set(self):
        self.svc.config.update({"home": {"url": "http://ha.example:8123"}})
        with mock.patch.object(service.house, "ask", side_effect=house.HouseError("no claude")) as agent_ask, \
                mock.patch.object(service, "ask", return_value="Hi.") as assist:
            self.svc.ask_home("hello")
        self.assertEqual(agent_ask.call_args.kwargs["url"], "http://ha.example:8123")
        assist.assert_called_once_with("hello", "http://ha.example:8123")

    def test_assist_mode_never_calls_the_house_agent(self):
        self.set_mode("assist")
        with mock.patch.object(service.house, "ask") as agent_ask, \
                mock.patch.object(service, "ask", return_value="Assist.") as assist:
            self.assertEqual(self.svc.ask_home("hello"), "Assist.")
        agent_ask.assert_not_called()
        assist.assert_called_once_with("hello", "http://homeassistant.local:8123")

    def test_the_reply_is_spoken_on_the_endpoint_that_asked(self):
        """Two endpoints, each with its own speaker. A request from one is answered on that one's speaker only."""
        spoken = {"office": [], "kitchen": []}
        done = threading.Event()

        def say_for(eid):
            def say(text):
                spoken[eid].append(text)
                if eid == "office":
                    done.set()
            return say

        emit = lambda ev: None  # noqa: E731
        office = HomeTarget(emit, say_for("office"), self.svc.ask_home)
        HomeTarget(emit, say_for("kitchen"), self.svc.ask_home)  # the other endpoint, idle
        with mock.patch.object(service.house, "ask", return_value="The kitchen lights are on."):
            office.type_text("are the kitchen lights on")
            office.enter()
            self.assertTrue(done.wait(5))
        self.assertEqual(spoken, {"office": ["The kitchen lights are on."], "kitchen": []})

    def test_the_fallback_reply_is_spoken_on_the_same_endpoint(self):
        spoken = {"office": [], "kitchen": []}
        done = threading.Event()

        def say(text):
            spoken["office"].append(text)
            done.set()

        target = HomeTarget(lambda ev: None, say, self.svc.ask_home)
        with mock.patch.object(service.house, "ask", side_effect=house.HouseError("slow")), \
                mock.patch.object(service, "ask", return_value="Assist: off."):
            target.type_text("lights")
            target.enter()
            self.assertTrue(done.wait(5))
        self.assertEqual(spoken, {"office": ["Assist: off."], "kitchen": []})


if __name__ == "__main__":
    unittest.main()
