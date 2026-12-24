"""Audio endpoints: settings migration, permissions enforced before anything runs, shared devices, Home Assistant, and the
endpoints API. Nothing is loaded and no audio device is opened (the streams are fakes); run with `make test`.
"""
import http.server
import json
import os
import queue
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

from voice_agent import audio, devices, endpoints, home
from voice_agent.config import SPEAKERPHONE, Config, migrate
from voice_agent.service import Bus, Service
from voice_agent.voice import pipeline
from voice_agent.voice.dictation import Commands, wake_phrase
from voice_agent.web import create_app

from test_wake_window import Speech, hear, make_vi, states


def office(**over):
    return endpoints.normalise({**endpoints.new("Office", "System default", "System default", "private", id="office"),
                                **over})


class Migration(unittest.TestCase):
    def test_old_input_and_output_become_office_with_every_permission(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w") as f:
                json.dump({"input": "System default", "output": "Fosi", "muted": False, "tts": {"voice": "bm_george",
                           "speed": 1.1}}, f)
            cfg = Config(path)
            eps = cfg.get()["endpoints"]
            self.assertEqual(len(eps), 1)
            self.assertEqual((eps[0]["name"], eps[0]["id"]), ("Office", "office"))
            self.assertEqual((eps[0]["input"], eps[0]["output"]), ("System default", "Fosi"))
            self.assertEqual(eps[0]["permissions"], {k: True for k in endpoints.CAPABILITIES})
            self.assertTrue(eps[0]["enabled"])
            self.assertIsNone(eps[0]["wake_phrases"])
            self.assertNotIn("input", cfg.get())
            cfg.update({"muted": True})
            with open(path) as f:
                saved = json.load(f)
            self.assertNotIn("input", saved)
            self.assertNotIn("output", saved)
            self.assertEqual(saved["endpoints"][0]["output"], "Fosi")

    def test_no_file_gives_the_speakerphone_office(self):
        with tempfile.TemporaryDirectory() as d:
            eps = Config(os.path.join(d, "missing.json")).get()["endpoints"]
            self.assertEqual((eps[0]["input"], eps[0]["output"]), (SPEAKERPHONE, SPEAKERPHONE))

    def test_a_file_with_endpoints_is_kept_and_stray_keys_dropped(self):
        raw = {"input": "old", "endpoints": [{"name": "Den", "input": "Mic"}]}
        out = migrate(raw)
        self.assertEqual(out["endpoints"], [{"name": "Den", "input": "Mic"}])
        self.assertNotIn("input", out)
        ep = endpoints.normalise(out["endpoints"][0])
        self.assertEqual(ep["permissions"], {k: False for k in endpoints.CAPABILITIES}, "missing permissions are off")
        self.assertTrue(ep["enabled"])


class Permissions(unittest.TestCase):
    def test_each_action_needs_its_capability(self):
        private = office()
        cases = {"type": "type", None: "type", "agent:~/notes": "agent", "claude:~/code": "terminal", "home": "home"}
        for action, cap in cases.items():
            self.assertEqual(endpoints.check(private, action), (True, cap), action)
        self.assertEqual(endpoints.check(private, "run:rm -rf /"), (False, None))

    def test_public_preset_can_only_control_the_house(self):
        public = endpoints.new("Lobby", "System default", "System default", "public")
        self.assertEqual(endpoints.check(public, "home"), (True, "home"))
        for action in ("type", "agent:~/notes", "claude:~/code"):
            self.assertFalse(endpoints.check(public, action)[0], action)

    def test_a_disabled_endpoint_can_do_nothing(self):
        self.assertFalse(endpoints.check(office(enabled=False), "home")[0])

    def test_wake_phrases_restricted_per_endpoint(self):
        phrases = [{"phrase": "Input", "action": "type"}, {"phrase": "Computer", "action": "home"}]
        self.assertEqual(endpoints.wake_phrases_for(office(), phrases), phrases)
        only = office(wake_phrases=["computer"])
        self.assertEqual(endpoints.wake_phrases_for(only, phrases), [phrases[1]])
        self.assertEqual(endpoints.wake_phrases_for(office(wake_phrases=[]), phrases), [])

    def test_clean_refuses_unknown_permissions_and_remote_endpoints(self):
        self.assertTrue(endpoints.clean({"permissions": {"launch": True}})[1])
        self.assertTrue(endpoints.clean({"kind": "remote"})[1])
        self.assertTrue(endpoints.clean({"preset": "root"})[1])
        changes, errors = endpoints.clean({"preset": "public", "permissions": {"type": True}})
        self.assertEqual(errors, [])
        self.assertEqual(changes["permissions"], {"agent": False, "terminal": False, "type": True, "home": True})


class PipelineEnforcement(unittest.TestCase):
    """The pipeline with an endpoint's permissions: a refused phrase runs nothing and is said once, on that endpoint."""

    def setUp(self):
        self.said, self.hooks = [], []
        patch = mock.patch.object(pipeline, "run_hook", lambda command, emit: self.hooks.append(command))
        patch.start()
        self.addCleanup(patch.stop)

    def vi(self, enabled_caps, wake="Computer=agent:/tmp"):
        perms = {k: k in enabled_caps for k in endpoints.CAPABILITIES}
        ep = endpoints.normalise({"id": "lobby", "name": "Lobby", "permissions": perms})
        vi = make_vi()
        vi.commands = Commands([wake_phrase(wake)], "submit")
        vi.on_wake = "notify-the-room"
        vi.name = "Lobby"
        vi.say = self.said.append
        vi.permit = lambda action: endpoints.check(ep, action)
        return vi

    def test_refused_wake_phrase_runs_nothing_and_is_said_once(self):
        vi = self.vi({"home"})
        with self.assertLogs("voice_agent.pipeline", "WARNING") as logs:
            hear(vi, Speech.blocks("Computer list the pull requests") + Speech.silence())
        self.assertFalse(vi.listening)
        self.assertEqual(vi.target.text, "")
        self.assertEqual(self.hooks, [], "the on-wake hook must not run for a refused phrase")
        self.assertEqual(self.said, [endpoints.REFUSALS["agent"]])
        self.assertTrue(any("refused on Lobby" in line for line in logs.output), logs.output)
        self.assertTrue(any(e.get("event") == "refused" for e in vi.events))
        self.assertNotIn("listening", states(vi))

    def test_an_allowed_phrase_on_the_same_endpoint_still_works(self):
        vi = self.vi({"home"}, wake="Computer=home")
        hear(vi, Speech.blocks("Computer what time is it") + Speech.silence())
        self.assertTrue(vi.listening)
        self.assertEqual(vi.target.text, "what time is it")
        self.assertEqual(self.said, [])
        self.assertEqual(self.hooks, ["notify-the-room"])

    def test_the_dial_types_only_when_the_endpoint_may_type(self):
        vi = self.vi({"home"})
        vi.command({"cmd": "listen"})
        self.assertFalse(vi.listening)
        self.assertEqual(self.said, [endpoints.REFUSALS["type"]])
        self.assertEqual(self.hooks, [])
        vi.command({"cmd": "press"})
        self.assertFalse(vi.listening)
        allowed = self.vi({"type"})
        allowed.command({"cmd": "listen"})
        self.assertTrue(allowed.listening)

    def test_the_last_line_of_defence_in_wake(self):
        vi = self.vi(set())
        vi.wake("heard the wake phrase", "agent:/tmp")
        self.assertFalse(vi.listening)

    def test_nothing_is_allowed_without_a_permit(self):
        vi = make_vi()
        vi.commands = Commands([wake_phrase("Computer")], "submit")
        vi.name, vi.say = "Lobby", self.said.append
        vi.permit = lambda action: (False, endpoints.capability(action))
        hear(vi, Speech.blocks("Computer list the pull requests") + Speech.silence())
        self.assertFalse(vi.listening)


class SharedDevices(unittest.TestCase):
    """Two endpoints on one input device share one stream; a device that goes away is reported and retried."""

    class Stream:
        opened = []

        def __init__(self, *a, **k):
            self.active, self.callback = True, k["callback"]
            SharedDevices.Stream.opened.append(self)

        def start(self):
            pass

        def stop(self):
            self.active = False

        def close(self):
            pass

    def setUp(self):
        self.Stream.opened = []
        with mock.patch.object(audio.AudioEngine, "_watchdog", lambda self: None):
            self.cfg = Config(os.path.join(tempfile.mkdtemp(), "c.json"))
            self.cfg.update({"endpoints": [office(id="a", name="A", input="Mic"), office(id="b", name="B", input="Mic")]})
            self.eng = audio.AudioEngine(self.cfg, lambda *a: None)
        self.eng.snap = [SimpleNamespace(id=7, uid="u", name="Mic", inputs=True, outputs=False)]
        patches = [mock.patch.object(audio.sd, "InputStream", self.Stream),
                   mock.patch.object(audio.AudioEngine, "_resolve", lambda self, name, key: 1),
                   mock.patch.object(audio.sd, "_terminate", lambda: None),
                   mock.patch.object(audio.sd, "_initialize", lambda: None),
                   mock.patch.object(devices, "find", lambda name, want: SimpleNamespace(id=7) if name == "Mic" else None),
                   mock.patch.object(devices, "devices", lambda: [])]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_two_endpoints_on_one_device_share_one_stream(self):
        a, b = self.eng.mic("a"), self.eng.mic("b")
        a.set_want_input(True)
        b.set_want_input(True)
        self.eng._check_inputs(0.0)
        self.assertEqual(len(self.Stream.opened), 1)
        ch = self.eng.inputs["Mic"]
        self.assertEqual(len(ch.mics), 2)
        ch.callback(np.ones((audio.IN_BLOCK, 1), np.float32), audio.IN_BLOCK, None, None)
        self.assertEqual(a.read(timeout=0).size, audio.IN_BLOCK)
        self.assertEqual(b.read(timeout=0).size, audio.IN_BLOCK)

    def test_a_device_that_goes_away_is_reported_and_retried(self):
        a = self.eng.mic("a")
        a.set_want_input(True)
        self.eng._check_inputs(0.0)
        self.assertEqual(self.eng.inputs["Mic"].state["state"], "ok")
        with mock.patch.object(devices, "find", lambda name, want: None):
            self.eng._check_inputs(10.0)
        self.assertEqual(self.eng.inputs["Mic"].state["state"], "reconnecting")
        self.assertIsNone(self.eng.inputs["Mic"].stream)
        self.eng._check_inputs(20.0)  # back: the retry opens it again
        self.assertEqual(len(self.Stream.opened), 2)

    def test_nobody_listening_means_no_stream(self):
        self.eng._check_inputs(0.0)
        self.assertEqual(self.Stream.opened, [])
        self.assertEqual(self.eng.status()["endpoints"][0]["input"]["state"], "idle")


class HomeAssistant(unittest.TestCase):
    def test_ask_sends_the_text_with_the_token_and_gives_the_speech(self):
        seen = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen["path"] = self.path
                seen["auth"] = self.headers.get("Authorization")
                seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                reply = json.dumps({"response": {"speech": {"plain": {"speech": "It is noon."}}}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *a):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as d:
            token = os.path.join(d, "token.txt")
            with open(token, "w") as f:
                f.write("secret-token\n")
            url = f"http://127.0.0.1:{server.server_address[1]}"
            self.assertEqual(home.ask("what time is it", url=url, token_file=token), "It is noon.")
        self.assertEqual(seen["path"], "/api/conversation/process")
        self.assertEqual(seen["auth"], "Bearer secret-token")
        self.assertEqual(seen["body"]["text"], "what time is it")


class FakeTTS:
    """Records the jobs; no model, no device."""

    def __init__(self):
        self.ready, self.settled = threading.Event(), threading.Event()
        self.ready.set()
        self.settled.set()
        self.load_error = None
        self.voices = {"bm_george"}
        self.live, self.mute, self.jobs = set(), True, []

    def submit(self, job):
        job.output = job.output or "System default"  # as the real TTS resolves it
        self.jobs.append(job)
        job.done.set()

    def stop_all(self):
        return 0

    def queued(self):
        return 0

    def default_voice(self):
        return "bm_george", 1.0


def api_service():
    """A Service with the real settings and audio engine (no streams are open), and a fake TTS."""
    svc = Service.__new__(Service)
    svc.config = Config(os.path.join(tempfile.mkdtemp(), "config.json"))
    svc.config.update({"voice": {"wake_phrases": [{"phrase": "Input", "action": "type"},
                                                  {"phrase": "Computer", "action": "home"}]}})
    svc.bus = Bus()
    svc.published = []
    svc.bus.publish = lambda channel, ev: svc.published.append(ev)
    with mock.patch.object(audio.AudioEngine, "_watchdog", lambda self: None):
        svc.audio = audio.AudioEngine(svc.config, lambda *a: None)
    svc.tts = FakeTTS()
    svc.models, svc.pipes, svc.ep_voice, svc.loader = None, {}, {}, {}
    svc.voice_state, svc.pending, svc.started = {"state": "loading"}, [], 0.0
    svc.asked = None
    svc.transcripts, svc.agents, svc.subagents, svc.subagent_events = {}, {}, {}, {}
    svc.no_voice = True
    svc.agent_targets = None
    svc.on_show_window = None
    svc.enabled_seen = {ep["id"]: ep["enabled"] for ep in svc.config.get()["endpoints"]}
    return svc


class EndpointsApi(unittest.TestCase):
    def setUp(self):
        self.svc = api_service()
        self.client = TestClient(create_app(self.svc))

    def test_the_office_endpoint_is_listed_with_every_permission(self):
        body = self.client.get("/v1/endpoints").json()
        self.assertEqual([e["name"] for e in body["endpoints"]], ["Office"])
        self.assertEqual(body["endpoints"][0]["permissions"], {k: True for k in endpoints.CAPABILITIES})
        self.assertEqual(set(body["capabilities"]), set(endpoints.CAPABILITIES))
        self.assertEqual(set(body["presets"]), {"private", "public"})

    def test_create_defaults_to_the_public_preset_and_checks_the_name(self):
        r = self.client.post("/v1/endpoints", json={"name": "Lobby"})
        self.assertEqual(r.status_code, 201, r.text)
        lobby = r.json()["endpoints"][1]
        self.assertEqual(lobby["id"], "lobby")
        self.assertEqual(lobby["permissions"], endpoints.PRESETS["public"])
        self.assertEqual(self.client.post("/v1/endpoints", json={"name": "lobby"}).status_code, 400)
        self.assertEqual(self.client.post("/v1/endpoints", json={"name": " "}).status_code, 400)

    def test_wake_phrases_must_exist(self):
        r = self.client.post("/v1/endpoints", json={"name": "Den", "wake_phrases": ["Nope"]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("no wake phrase 'Nope'", r.json()["errors"][0])
        r = self.client.post("/v1/endpoints", json={"name": "Den", "wake_phrases": ["computer"], "preset": "private"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["endpoints"][1]["wake_phrases"], [{"phrase": "computer", "action": None}])

    def test_wake_phrases_with_a_target_of_their_own(self):
        self.svc.config.update({"voice": {"wake_phrases": GLOBAL_PHRASES}})
        r = self.client.post("/v1/endpoints", json={"name": "Kitchen", "preset": "public",
                                                    "wake_phrases": ["hey claude", "Computer"]})
        self.assertEqual(r.status_code, 400, "Computer goes to agent:/tmp by default, which Public can't use")
        self.assertIn("'Computer'", r.json()["errors"][0])
        r = self.client.post("/v1/endpoints", json={"name": "Kitchen", "preset": "public", "wake_phrases": [
            "hey claude", {"phrase": "Computer", "action": "HOME"}]})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["endpoints"][1]["wake_phrases"], [
            {"phrase": "hey claude", "action": None}, {"phrase": "Computer", "action": "home"}])

    def test_a_permission_cannot_go_off_under_a_target_it_gives(self):
        self.svc.config.update({"voice": {"wake_phrases": GLOBAL_PHRASES}})
        r = self.client.post("/v1/endpoints/office", json={"wake_phrases": [{"phrase": "Computer", "action": "agent:/tmp"}]})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.post("/v1/endpoints/office", json={"permissions": {"agent": False}})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("the agent permission is off", r.json()["errors"][0])
        self.assertTrue(self.svc.endpoint("office")["permissions"]["agent"])
        r = self.client.post("/v1/endpoints/office", json={"permissions": {"agent": False},
                                                           "wake_phrases": [{"phrase": "Computer", "action": "home"}]})
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_listed_phrase_on_its_default_target_is_checked_against_permissions(self):
        self.svc.config.update({"voice": {"wake_phrases": GLOBAL_PHRASES}})
        r = self.client.post("/v1/endpoints", json={"name": "Den", "preset": "public", "wake_phrases": ["Input"]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("'Input' goes to 'type'", r.json()["errors"][0])

    def test_an_unrelated_change_is_not_held_up_by_an_old_target(self):
        self.svc.config.update({"voice": {"wake_phrases": GLOBAL_PHRASES}})
        stale = endpoints.normalise({"id": "den", "name": "Den", "permissions": endpoints.PRESETS["public"],
                                     "wake_phrases": [{"phrase": "Computer", "action": "agent:/tmp"}]})
        self.svc.config.update({"endpoints": [*self.svc.config.get()["endpoints"], stale]})
        r = self.client.post("/v1/endpoints/den", json={"enabled": False})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(self.svc.endpoint("den")["enabled"])

    def test_a_target_must_be_a_folder_that_exists(self):
        self.svc.config.update({"voice": {"wake_phrases": GLOBAL_PHRASES}})
        r = self.client.post("/v1/endpoints", json={"name": "Den", "preset": "private", "wake_phrases": [
            {"phrase": "Computer", "action": "agent:/no/such/folder"}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("no directory /no/such/folder", r.json()["errors"][0])

    def test_the_agent_sessions_follow_every_endpoints_targets(self):
        self.svc.config.update({"voice": {"wake_phrases": GLOBAL_PHRASES}})
        self.client.post("/v1/endpoints/office", json={"wake_phrases": [{"phrase": "Computer", "action": "agent:/usr"}]})
        self.assertEqual(self.svc.wake_actions(), {"agent:/usr"}, "Computer's global default is no endpoint's target now")


    def test_update_changes_some_permissions_and_keeps_the_rest(self):
        self.client.post("/v1/endpoints", json={"name": "Lobby", "preset": "public"})
        r = self.client.post("/v1/endpoints/lobby", json={"permissions": {"type": True}, "enabled": False})
        self.assertEqual(r.status_code, 200, r.text)
        lobby = self.svc.endpoint("lobby")
        self.assertEqual(lobby["permissions"], {"agent": False, "terminal": False, "type": True, "home": True})
        self.assertFalse(lobby["enabled"])
        self.assertEqual(self.client.post("/v1/endpoints/nope", json={}).status_code, 404)
        self.assertEqual(self.client.post("/v1/endpoints/lobby", json={"permissions": {"root": True}}).status_code, 400)

    def test_delete_keeps_at_least_one_endpoint(self):
        self.assertEqual(self.client.delete("/v1/endpoints/office").status_code, 400)
        self.client.post("/v1/endpoints", json={"name": "Lobby"})
        self.assertEqual(self.client.delete("/v1/endpoints/office").status_code, 200)
        self.assertEqual([e["id"] for e in self.svc.config.get()["endpoints"]], ["lobby"])

    def test_the_old_input_and_output_routes_change_the_first_endpoint(self):
        self.client.post("/v1/endpoints", json={"name": "Lobby"})
        r = self.client.post("/v1/config", json={"input": "USB PnP Audio Device", "output": "Fosi"})
        self.assertEqual(r.status_code, 200, r.text)
        first, second = self.svc.config.get()["endpoints"]
        self.assertEqual((first["input"], first["output"]), ("USB PnP Audio Device", "Fosi"))
        self.assertEqual(second["input"], "System default")

    def test_speech_goes_to_the_named_endpoint_speaker(self):
        self.client.post("/v1/endpoints", json={"name": "Lobby", "preset": "public"})
        self.client.post("/v1/endpoints/lobby", json={"output": "Fosi"})
        r = self.client.post("/v1/audio/play", json={"input": "hello", "wait": False, "endpoint": "Lobby"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.svc.tts.jobs[-1].output, "Fosi")
        self.client.post("/v1/audio/play", json={"input": "hello", "wait": False})
        self.assertEqual(self.svc.tts.jobs[-1].output, "System default")
        self.assertEqual(self.client.post("/v1/audio/play", json={"input": "x", "endpoint": "Nobody"}).status_code, 400)

    def test_a_reply_plays_where_the_agent_was_last_asked(self):
        self.client.post("/v1/endpoints", json={"name": "Lobby", "preset": "public"})
        self.client.post("/v1/endpoints/lobby", json={"output": "Fosi"})
        self.svc.asked = ("lobby", time.monotonic())
        self.client.post("/v1/audio/play", json={"input": "hello", "wait": False})
        self.assertEqual(self.svc.tts.jobs[-1].output, "Fosi")
        self.svc.asked = ("lobby", time.monotonic() - 31 * 60)  # past the 30 minute agent window: the default again
        self.client.post("/v1/audio/play", json={"input": "hello", "wait": False})
        self.assertEqual(self.svc.tts.jobs[-1].output, "System default")

    def test_a_reply_goes_to_the_phone_that_asked_even_while_its_page_is_closed(self):
        self.client.post("/v1/endpoints", json={"name": "Phone", "kind": "web"})
        eid = [e for e in self.svc.config.get()["endpoints"] if e["name"] == "Phone"][0]["id"]
        self.svc.asked = (eid, time.monotonic())
        self.client.post("/v1/audio/play", json={"input": "hello", "wait": False})
        self.assertEqual(self.svc.tts.jobs[-1].output, endpoints.web_device(eid))

    def test_level_is_per_endpoint(self):
        self.assertEqual(self.client.get("/v1/audio/level?endpoint=nobody").status_code, 404)
        self.assertEqual(self.client.get("/v1/audio/level").status_code, 200)

    def test_status_carries_the_endpoints_and_the_old_device_keys(self):
        status = self.client.get("/status").json()
        self.assertEqual(status["endpoints"][0]["name"], "Office")
        self.assertEqual(status["config"]["input"], SPEAKERPHONE)
        self.assertIn("input", status["audio"])

GLOBAL_PHRASES = [{"phrase": "Input", "action": "type"}, {"phrase": "Computer", "action": "agent:/tmp"},
                  {"phrase": "hey claude", "action": "home"}]


class WakeTargets(unittest.TestCase):
    """An endpoint's own list of wake phrases: a plain phrase takes the global default, {phrase, action} its own target,
    and the permissions decide which targets are allowed."""

    def test_both_forms_are_stored_one_way(self):
        ep = endpoints.normalise({"id": "k", "wake_phrases": ["hey claude", {"phrase": " Computer ", "action": "HOME"},
                                                              "computer", {"phrase": "Input", "action": "Type"}]})
        self.assertEqual(ep["wake_phrases"], [{"phrase": "hey claude", "action": None},
                                              {"phrase": "Computer", "action": "home"},
                                              {"phrase": "Input", "action": "type"}], "a repeat keeps the first entry")
        self.assertIsNone(endpoints.normalise({"id": "k"})["wake_phrases"], "no list: all of them")

    def test_a_plain_phrase_takes_the_global_default_and_its_own_target_wins(self):
        kitchen = endpoints.normalise({"id": "kitchen", "permissions": endpoints.PRESETS["public"],
                                       "wake_phrases": ["hey claude", {"phrase": "Computer", "action": "home"}]})
        self.assertEqual(endpoints.wake_phrases_for(kitchen, GLOBAL_PHRASES), [
            {"phrase": "Computer", "action": "home"}, {"phrase": "hey claude", "action": "home"}])
        office = endpoints.normalise({"id": "office", "permissions": endpoints.PRESETS["private"],
                                      "wake_phrases": ["Input", "Computer"]})
        self.assertEqual(endpoints.wake_phrases_for(office, GLOBAL_PHRASES), [
            {"phrase": "Input", "action": "type"}, {"phrase": "Computer", "action": "agent:/tmp"}])

    def test_the_global_default_is_followed_when_no_target_of_its_own(self):
        ep = endpoints.normalise({"id": "den", "wake_phrases": ["Computer"]})
        renamed = [{"phrase": "Computer", "action": "home"}]
        self.assertEqual(endpoints.wake_phrases_for(ep, renamed), [{"phrase": "Computer", "action": "home"}])

    def test_the_kitchen_is_refused_only_where_the_target_is_not_its_own(self):
        kitchen = endpoints.normalise({"id": "kitchen", "permissions": endpoints.PRESETS["public"],
                                       "wake_phrases": [{"phrase": "Computer", "action": "home"}]})
        self.assertEqual(endpoints.check(kitchen, "home"), (True, "home"))
        self.assertFalse(endpoints.check(kitchen, "agent:/tmp")[0], "the runtime guard still refuses an agent")

    def test_target_errors_name_each_listed_phrase_the_permissions_do_not_allow(self):
        public = endpoints.PRESETS["public"]
        bad = endpoints.wake_list(["hey claude", "Computer", "Input"])
        errors = endpoints.target_errors(bad, GLOBAL_PHRASES, public)
        self.assertEqual(len(errors), 2)
        self.assertIn("'Input' goes to 'type'", errors[0], "in the order of the global list")
        self.assertIn("'Computer' goes to 'agent:/tmp'", errors[1])
        self.assertEqual(endpoints.target_errors(endpoints.wake_list([{"phrase": "Computer", "action": "home"}]),
                                                 GLOBAL_PHRASES, public), [])
        self.assertEqual(endpoints.target_errors(None, GLOBAL_PHRASES, public), [], "all phrases is refused when heard")

    def test_clean_refuses_a_phrase_said_twice(self):
        changes, errors = endpoints.clean({"wake_phrases": ["Computer", {"phrase": "computer", "action": "home"}]})
        self.assertEqual(errors, ["wake phrase 'computer' is there twice"])
        self.assertEqual(changes["wake_phrases"], [{"phrase": "Computer", "action": None}])
        changes, errors = endpoints.clean({"wake_phrases": [{"phrase": "Computer", "action": "home"}]})
        self.assertEqual((changes["wake_phrases"], errors), ([{"phrase": "Computer", "action": "home"}], []))

    def test_the_pipeline_hears_each_phrase_as_its_target_here(self):
        kitchen = endpoints.normalise({"id": "kitchen", "permissions": endpoints.PRESETS["public"],
                                       "wake_phrases": ["hey claude", {"phrase": "Computer", "action": "home"}]})
        vi = make_vi()
        vi.commands = Commands([(w["phrase"], w["action"]) for w in endpoints.wake_phrases_for(kitchen, GLOBAL_PHRASES)],
                               "submit")
        vi.name, vi.say = "Kitchen", lambda text: None
        vi.permit = lambda action: endpoints.check(kitchen, action)
        with mock.patch.object(pipeline, "run_hook", lambda command, emit: None):
            hear(vi, Speech.blocks("Computer what time is it") + Speech.silence())
        self.assertTrue(vi.listening)
        self.assertEqual(vi.action, "home")
        self.assertEqual(vi.target.text, "what time is it")


class MuteAnnouncements(unittest.TestCase):
    """An endpoint's enabled flag changing is announced on its own speaker, whoever changed it."""

    def setUp(self):
        self.svc = api_service()
        self.client = TestClient(create_app(self.svc))
        self.client.post("/v1/endpoints", json={"name": "Lobby", "output": "Fosi"})

    def said(self):
        return [(j.text, j.output, j.capture) for j in self.svc.tts.jobs]

    def test_muting_says_muted_on_that_speaker(self):
        self.client.post("/v1/endpoints/lobby", json={"enabled": False})
        self.assertEqual(self.said(), [("Muted", "Fosi", False)])

    def test_unmuting_says_unmuted_on_that_speaker(self):
        self.client.post("/v1/endpoints/lobby", json={"enabled": False})
        self.client.post("/v1/endpoints/lobby", json={"enabled": True})
        self.assertEqual([t for t, _, _ in self.said()], ["Muted", "Unmuted"])
        self.assertEqual(self.svc.tts.jobs[-1].output, "Fosi")

    def test_the_words_never_wake_the_mic(self):
        for word in ("Muted", "Unmuted"):
            self.assertNotIn("Computer", word)
            self.assertNotIn("Input", word)

    def test_nothing_is_said_when_the_flag_does_not_change(self):
        before = len(self.svc.tts.jobs)
        self.client.post("/v1/endpoints/lobby", json={"enabled": True})
        self.client.post("/v1/endpoints/lobby", json={"output": "Other speaker"})
        self.client.post("/v1/endpoints/lobby", json={"permissions": {"type": True}})
        self.assertEqual(len(self.svc.tts.jobs), before)

    def test_a_new_endpoint_is_not_announced(self):
        self.client.post("/v1/endpoints", json={"name": "Den", "enabled": False})
        self.assertEqual(self.svc.tts.jobs, [])

    def test_a_change_from_anywhere_else_is_announced_too(self):
        # e.g. the settings file edited and applied by endpoints_changed() alone
        eps = self.svc.config.get()["endpoints"]
        eps = [{**e, "enabled": False} if e["id"] == "lobby" else e for e in eps]
        self.svc.config.update({"endpoints": eps})
        self.svc.endpoints_changed()
        self.assertEqual(self.said(), [("Muted", "Fosi", False)])

    def test_the_speaking_goes_to_the_endpoint_not_the_first_one(self):
        self.client.post("/v1/endpoints/lobby", json={"enabled": False})
        self.assertNotEqual(self.svc.tts.jobs[-1].output, self.svc.endpoint("office")["output"])



if __name__ == "__main__":
    unittest.main()
