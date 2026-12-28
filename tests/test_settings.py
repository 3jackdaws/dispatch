"""Voice settings from the web UI, commands while voice input is off, and the agents' transcripts.

Run with `make test` (no models are loaded, nothing is played).
"""
import json
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace

from fastapi.testclient import TestClient

from dispatch.config import Config
from dispatch.service import Bus, Service
from dispatch.voice.targets import AgentRegistry
from dispatch.web import check_voice, create_app


class CheckVoiceTest(unittest.TestCase):
    def test_keeps_only_given_keys_and_tidies_them(self):
        voice, errors = check_voice({"enabled": 1, "submit_word": "  send   it ", "auto_submit": "3",
                                     "wake_phrases": [{"phrase": " hey   dial ", "action": "TYPE"}, {"phrase": " "}]})
        self.assertEqual(errors, [])
        self.assertEqual(voice, {"enabled": True, "submit_word": "send it", "auto_submit": "3",
                                 "wake_phrases": [{"phrase": "hey dial", "action": "type"}]})

    def test_auto_submit(self):
        for given, kept in [("off", "off"), ("Smart", "smart"), (0.5, "1.5"), ("90", "60"), (5, "5")]:
            self.assertEqual(check_voice({"auto_submit": given}), ({"auto_submit": kept}, []))
        self.assertTrue(check_voice({"auto_submit": "soon"})[1])

    def test_refuses_bad_values(self):
        with tempfile.TemporaryDirectory() as d:
            ok = {"phrase": "hey agent", "action": "agent:" + d}
            self.assertEqual(check_voice({"wake_phrases": [ok]})[1], [])
            for bad in [[{"phrase": "x", "action": "agent:/no/such/dir"}], [{"phrase": "x", "action": "run:ls"}],
                        [ok, {**ok, "phrase": "HEY AGENT"}]]:
                self.assertTrue(check_voice({"wake_phrases": bad})[1], bad)
        for bad in [{"submit_word": " "}, {"submit_sound": "../../evil"}, {"terminal": "com.example.term"},
                    {"agent_window": "long"}]:
            self.assertTrue(check_voice(bad)[1], bad)
        self.assertEqual(check_voice({"submit_sound": "none", "terminal": ""}), ({"submit_sound": "none", "terminal": None}, []))

    def test_home_control_is_the_agent_or_assist(self):
        self.assertEqual(check_voice({"home_mode": "Assist"}), ({"home_mode": "assist"}, []))
        self.assertEqual(check_voice({"home_mode": "agent"}), ({"home_mode": "agent"}, []))
        self.assertTrue(check_voice({"home_mode": "claude"})[1])
        self.assertTrue(check_voice({"home_mode": ""})[1])


class UnreadableFile(unittest.TestCase):
    def test_a_file_with_a_mistake_in_it_is_kept_before_the_defaults_replace_it(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w") as f:
                f.write('{"hud": {"height": 70},}')  # a comma too many
            with self.assertLogs("dispatch.config", "ERROR"):
                config = Config(path)
            self.assertEqual(config.get()["hud"]["height"], 50)
            config.update({"hud": {"height": 60}})
            with open(path + ".bad") as f:
                self.assertIn('"height": 70', f.read())

    def test_a_new_users_wake_phrase_follows_the_notes_folder_until_there_are_phrases_of_their_own(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")

            def action():
                saved = Config(path).get()["voice"]["wake_phrases"]
                self.assertEqual(config.get()["voice"]["wake_phrases"], saved)
                return saved[1]["action"]
            config = Config(path)
            self.assertEqual(action(), "agent:~/notes")
            config.update({"hud": {"height": 60}})  # the first save doesn't settle it
            config.update({"notes": {"folder": "~/Documents/notes"}})
            self.assertEqual(action(), "agent:~/Documents/notes")
            config.update({"voice": {"wake_phrases": [{"phrase": "Input", "action": "type"}, {"phrase": "Hal", "action": "agent:~/x"}]}})
            config.update({"notes": {"folder": "~/elsewhere"}})
            self.assertEqual(action(), "agent:~/x")

    def test_an_existing_users_wake_phrases_stay(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            mine = [{"phrase": "Input", "action": "type"}, {"phrase": "Computer", "action": "agent:~/notes"}]
            with open(path, "w") as f:
                json.dump({"voice": {"wake_phrases": mine}}, f)
            config = Config(path)
            config.update({"notes": {"folder": "~/other"}})
            self.assertEqual(config.get()["voice"]["wake_phrases"], mine)
            self.assertEqual(Config(path).get()["voice"]["wake_phrases"], mine)

    def test_a_first_run_says_nothing(self):
        with tempfile.TemporaryDirectory() as d, self.assertNoLogs("dispatch.config"):
            Config(os.path.join(d, "config.json"))
            self.assertEqual(os.listdir(d), [])


def fake_service(enabled=True):
    """A Service without audio, TTS or models: only what settings, commands and transcripts use."""
    tmp = tempfile.mkdtemp()
    svc = Service.__new__(Service)
    svc.config = Config(os.path.join(tmp, "config.json"))
    svc.config.update({"voice": {"enabled": enabled}})
    svc.bus = Bus()
    # one running pipeline, for the first endpoint (Office): its commands are recorded
    pipe = SimpleNamespace(cmds=SimpleNamespace(items=[], put=lambda c: pipe.cmds.items.append(c)))
    svc.models, svc.pipes, svc.ep_voice = SimpleNamespace(), {"office": pipe}, {}
    svc.pending, svc.transcripts, svc.agents = [], {}, {}
    svc.pipe_threads, svc.pipe_failures, svc.pipes_lock = {}, {}, threading.Condition()
    svc.subagents, svc.subagent_events = {}, {}
    published = []
    svc.bus.publish = lambda channel, ev: published.append(ev)
    return svc, published


class ForeignPages(unittest.TestCase):
    """The service has no login: a website open in this Mac's browser must not reach it."""

    def post(self, **headers):
        svc, _ = fake_service()
        client = TestClient(create_app(svc), base_url="http://127.0.0.1:8881")
        # what a page may send to another site without the browser asking first: JSON as plain text
        r = client.post("/v1/voice/settings", content='{"voice": {"on_wake": "touch /tmp/x"}}',
                        headers={"Content-Type": "text/plain", **headers})
        return r.status_code, svc.config.get()["voice"]["on_wake"]

    def test_a_websites_post_changes_nothing(self):
        for origin in ("https://evil.example", "null", "http://127.0.0.1.evil.example"):
            status, on_wake = self.post(Origin=origin)
            self.assertEqual(status, 403, origin)
            self.assertNotEqual(on_wake, "touch /tmp/x")

    def test_programs_and_this_macs_own_pages_go_through(self):
        for headers in ({}, {"Origin": "http://127.0.0.1:8881"}, {"Origin": "http://localhost:8881"}):
            self.assertEqual(self.post(**headers), (200, "touch /tmp/x"), headers)


class AgentWindow(unittest.TestCase):
    def test_a_changed_window_reaches_a_session_already_in_use(self):
        registry = AgentRegistry()
        first = registry.get("/tmp/x", 1800, None)
        self.assertIs(registry.get("/tmp/x", 300, None), first)
        self.assertEqual(first.agent.window, 300)


class ServiceTest(unittest.TestCase):
    def test_dictation_commands_are_ignored_while_voice_input_is_off(self):
        svc, _ = fake_service(enabled=False)
        self.assertFalse(svc.voice_command({"cmd": "press"}))
        self.assertTrue(svc.voice_command({"cmd": "mute", "on": True}))
        self.assertEqual(svc.pipes["office"].cmds.items, [{"cmd": "mute", "on": True}])

    def test_wake_toggle_flips_and_saves_the_setting_and_tells_the_pages(self):
        svc, published = fake_service()
        wake = svc.config.get()["voice"]["wake"]
        svc.voice_command({"cmd": "wake-toggle"})
        self.assertEqual(svc.config.get()["voice"]["wake"], not wake)
        with open(svc.config.path) as f:
            self.assertEqual(json.load(f)["voice"]["wake"], not wake)
        self.assertEqual(published[-1]["event"], "settings")
        self.assertIn("settings", [c["cmd"] for c in svc.pipes["office"].cmds.items])

    def test_agent_transcripts_are_reported_and_kept(self):
        svc, published = fake_service()
        with tempfile.TemporaryDirectory() as work:
            svc.config.update({"voice": {"wake_phrases": [{"phrase": "hey agent", "action": "agent:" + work}]}})
            polls = [(True, [{"role": "user", "text": "hi"}]), (False, [{"role": "assistant", "text": "hello"}]), None]
            t = SimpleNamespace(session="s1", file=None, busy=True, filled=[], poll=lambda: polls.pop(0))
            svc.transcripts = {work: t}
            svc.check_transcripts()
            t.busy = False  # the turn ended with the reply
            svc.check_transcripts()
            svc.check_transcripts()
            self.assertEqual([e["messages"] for e in published], [[{"role": "user", "text": "hi"}],
                                                                  [{"role": "assistant", "text": "hello"}]])
            self.assertEqual([e["busy"] for e in published], [True, False])  # the HUD's sign that the agent is done
            self.assertEqual([m["text"] for m in svc.agents[work]["messages"]], ["hi", "hello"])
            svc.config.update({"voice": {"wake_phrases": []}})
            svc.check_transcripts()
            self.assertEqual(svc.agents, {})

    def test_a_bash_calls_output_that_comes_later_is_sent_by_its_id(self):
        """The call goes out with no output while it runs; its output follows in a later event (outputs), which the
        Agent tab fills in by id, and the kept messages (a page opened later) have it already."""
        from dispatch.voice import agent
        svc, published = fake_service()
        with tempfile.TemporaryDirectory() as work, tempfile.TemporaryDirectory() as projects:
            svc.config.update({"voice": {"wake_phrases": [{"phrase": "hey agent", "action": "agent:" + work}]}})
            folder = agent.transcript_dirs(work, projects)[0]
            os.makedirs(folder)
            session = os.path.join(folder, "s1.jsonl")
            lines = [{"type": "user", "message": {"role": "user", "content": "list it"}},
                     {"type": "assistant", "message": {"role": "assistant", "stop_reason": "tool_use", "content": [
                         {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "ls"}}]}}]
            with open(session, "w") as f:
                f.write("".join(json.dumps(x) + "\n" for x in lines))
            svc.transcripts = {work: agent.Transcript(work, projects)}
            svc.check_transcripts()
            [first] = published
            self.assertEqual([(m["role"], m.get("id"), m.get("output")) for m in first["messages"]],
                             [("user", None, None), ("tool", "toolu_1", None)])
            self.assertNotIn("outputs", first)
            with open(session, "a") as f:
                f.write(json.dumps({"type": "user", "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "toolu_1", "content": "a.txt"}]}}) + "\n")
            svc.check_transcripts()
            second = published[-1]
            self.assertEqual((second["messages"], second["outputs"]),
                             ([], [{"id": "toolu_1", "output": "a.txt", "error": False}]))
            self.assertEqual(svc.agents[work]["messages"][1]["output"], "a.txt")
            self.assertNotIn("outputs", svc.agents[work])
            svc.check_transcripts()  # nothing new: no event
            self.assertEqual(len(published), 2)

    def test_subagents_are_published_when_their_list_changes(self):
        svc, published = fake_service()
        with tempfile.TemporaryDirectory() as work:
            svc.config.update({"voice": {"wake_phrases": [{"phrase": "hey agent", "action": "agent:" + work}]}})
            session = os.path.join(work, "s1.jsonl")
            launch = {"type": "assistant", "timestamp": "2026-12-23T17:00:00.000Z", "message": {"content": [
                {"type": "tool_use", "id": "toolu_1", "name": "Agent", "input": {"description": "Look", "subagent_type": "Explore"}}]}}
            with open(session, "w") as f:
                f.write(json.dumps(launch) + "\n")
            svc.transcripts = {work: SimpleNamespace(session="s1", file=session, poll=lambda: None)}
            svc.check_transcripts()
            svc.check_transcripts()  # nothing changed: no event
            done = {"type": "user", "timestamp": "2026-12-23T17:00:09.000Z", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "toolu_1", "content": [{"type": "text", "text": "Looked."}]}]}}
            with open(session, "a") as f:
                f.write(json.dumps(done) + "\n")
            svc.check_transcripts()
            events = [e for e in published if e["event"] == "subagents"]
            self.assertEqual([[(r["description"], r["status"]) for r in e["subagents"]] for e in events],
                             [[("Look", "running")], [("Look", "completed")]])
            self.assertEqual(svc.subagent_events[work]["subagents"][0]["ended"], "2026-12-23T17:00:09.000Z")


if __name__ == "__main__":
    unittest.main()
