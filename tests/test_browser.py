"""A phone as an audio endpoint (browser.py): endpoint kinds, the talk action, the stand-in microphone, the speech sink, the
page's session and its audio and controls, the hold-to-talk commands in the pipeline, the endpoints API for a phone, and
the notes viewer's relay of the page's calls (its token check). Nothing is loaded and no audio device is opened.
"""
import base64
import io
import json
import queue
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

from voice_agent import audio, browser, endpoints
from voice_agent.audio import WebMic
from voice_agent.browser import WebSink
from voice_agent.voice import pipeline
from voice_agent.voice.dictation import Commands, wake_phrase
from voice_agent.web import create_app

from test_endpoints import api_service
from test_wake_window import BLOCK, Speech, hear, make_vi

GLOBAL = [{"phrase": "Input", "action": "type"}, {"phrase": "Computer", "action": "agent:~/notes"},
          {"phrase": "hey claude", "action": "home"}]
SESSION_OK = "abcdefgh1234"  # a session id in the form the service makes


def phone(**over):
    """A web endpoint as the Phone is set up: agent and home on, type and terminal off."""
    perms = {"agent": True, "home": True, "type": False, "terminal": False}
    return endpoints.normalise({"id": "phone", "name": "Phone", "kind": "web", "permissions": perms,
                                "wake_phrases": [{"phrase": "Computer", "action": None},
                                                 {"phrase": "hey claude", "action": "home"}], **over})


class Kinds(unittest.TestCase):
    def test_an_unknown_kind_is_a_local_endpoint(self):
        ep = endpoints.normalise({"id": "x", "name": "X", "kind": "remote"})
        self.assertEqual(ep["kind"], "local")
        self.assertIsNone(ep["talk_action"])

    def test_a_web_endpoint_has_its_page_as_both_devices(self):
        ep = endpoints.normalise({"id": "phone", "name": "Phone", "kind": "web", "input": "EMEET", "output": "EMEET"})
        self.assertEqual(ep["input"], "browser:phone")
        self.assertEqual(ep["output"], "browser:phone")
        self.assertTrue(endpoints.is_web(ep))
        self.assertTrue(endpoints.is_web("browser:phone"))
        self.assertFalse(endpoints.is_web("EMEET OfficeCore M0 Plus"))
        self.assertEqual(endpoints.web_id("browser:phone"), "phone")

    def test_clean_refuses_an_unknown_kind_and_accepts_web(self):
        _, errors = endpoints.clean({"kind": "remote"})
        self.assertTrue(errors)
        out, errors = endpoints.clean({"kind": "web"})
        self.assertEqual((out["kind"], errors), ("web", []))

    def test_talk_target_is_the_first_allowed_wake_target(self):
        self.assertEqual(endpoints.talk_target(phone(), GLOBAL), "agent:~/notes")
        only_home = phone(permissions={"agent": False, "home": True, "type": False, "terminal": False})
        self.assertEqual(endpoints.talk_target(only_home, GLOBAL), "home")

    def test_talk_target_is_the_explicit_action_when_set_and_none_for_local(self):
        self.assertEqual(endpoints.talk_target(phone(talk_action="home"), GLOBAL), "home")
        local = endpoints.normalise({"id": "office", "name": "Office", "talk_action": "home"})
        self.assertIsNone(endpoints.talk_target(local, GLOBAL))
        self.assertIsNone(local["talk_action"])


class StandInMic(unittest.TestCase):
    def test_samples_are_cut_into_whole_blocks_and_the_rest_waits(self):
        mic = WebMic("phone")
        mic.feed(np.ones(BLOCK * 2 + 100, np.float32))
        self.assertEqual(mic.blocks.qsize(), 2)
        self.assertEqual(mic.rest.size, 100)
        mic.feed(np.ones(BLOCK - 100, np.float32))
        self.assertEqual(mic.blocks.qsize(), 3)
        self.assertEqual(mic.rest.size, 0)
        self.assertEqual(mic.read(timeout=0).size, BLOCK)

    def test_the_engine_makes_a_stand_in_mic_and_opens_no_device_for_a_phone(self):
        svc = api_service()
        svc.config.update({"endpoints": [endpoints.new("Office", "System default", "System default", id="office"),
                                         endpoints.new("Phone", "", "", id="phone", kind="web")]})
        self.assertIsInstance(svc.audio.mic("phone"), WebMic)
        self.assertNotIsInstance(svc.audio.mic("office"), WebMic)
        svc.audio._check_inputs(time.monotonic())
        self.assertEqual(svc.audio.inputs, {}, "the phone's input is its page, not a device")


class WebSpeech(unittest.TestCase):
    def test_speech_goes_to_the_page_as_pcm16_and_a_cut_is_sent(self):
        events = []
        sink = WebSink(events.append)
        sink.write(np.full(browser.CHUNK, 0.5, np.float32))  # one piece is sent once it's full
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertEqual((ev["event"], ev["sr"]), ("audio", 24000))
        pcm = np.frombuffer(base64.b64decode(ev["pcm"]), "<i2")
        self.assertEqual(pcm.size, browser.CHUNK)
        self.assertAlmostEqual(int(pcm[0]) / 32767, 0.5, places=3)
        sink.cut()
        self.assertEqual(events[-1], {"event": "cut"})

    def test_a_chime_is_sent_whole_at_its_own_rate(self):
        events = []
        WebSink(events.append).clip(np.zeros(4410, np.float32), 44100)
        self.assertEqual(events[0]["sr"], 44100)


    def test_speech_for_a_page_that_is_away_is_held_and_replayed_to_the_next_one(self):
        events, up = [], [False]
        sink = WebSink(events.append, lambda: up[0])
        sink.write(np.full(browser.CHUNK, 0.5, np.float32))
        sink.clip(np.zeros(4410, np.float32), 44100)  # a chime isn't held
        sink.drain(5)
        self.assertEqual(events, [])
        sink.cut(keep_held=True)  # the page going away keeps the reply
        up[0] = True
        held = sink.replay()
        self.assertEqual([(e["event"], e["sr"]) for e in held], [("audio", 24000)])
        self.assertEqual(sink.replay(), [], "replayed once")

    def test_a_stop_drops_held_speech(self):
        sink = WebSink(lambda ev: None, lambda: False)
        sink.write(np.full(browser.CHUNK, 0.5, np.float32))
        sink.cut()
        self.assertEqual(sink.replay(), [])


class Session(unittest.TestCase):
    def setUp(self):
        self.svc = api_service()
        self.svc.config.update({"endpoints": [endpoints.new("Office", "System default", "System default", id="office"),
                                              endpoints.new("Phone", "", "", id="phone", kind="web")]})
        self.svc.pipes = {"phone": SimpleNamespace(cmds=queue.Queue())}
        self.svc.browsers, self.svc.web_sinks = {}, {}
        self.b = self.svc.browser("phone")
        self.cmds = self.svc.pipes["phone"].cmds

    def next_cmds(self):
        out = []
        while not self.cmds.empty():
            out.append(self.cmds.get())
        return out

    def test_only_the_web_endpoint_has_a_browser(self):
        self.assertIsNone(self.svc.browser("office"))
        self.assertIsNotNone(self.b)

    def test_a_new_page_takes_the_session_over(self):
        s1 = self.b.open()
        s2 = self.b.open()
        self.assertFalse(self.b.alive(s1))
        self.assertTrue(self.b.alive(s2))
        ended = [e for e in self.svc.published if e.get("ended") == s1]
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["reason"], "another page took over")

    def test_the_talk_button_holds_and_lets_go_through_the_pipeline(self):
        sid = self.b.open()
        self.assertEqual(self.b.control(sid, {"action": "down"})[0], 200)
        self.assertEqual(self.next_cmds(), [{"cmd": "hold-down"}])
        self.b.control(sid, {"action": "up", "tap": False})
        self.assertEqual(self.next_cmds(), [{"cmd": "hold-up"}])

    def test_a_tap_toggles_continuous_listening(self):
        sid = self.b.open()
        self.b.control(sid, {"action": "down"})
        self.next_cmds()
        self.b.control(sid, {"action": "up", "tap": True})
        self.assertEqual(self.next_cmds(), [{"cmd": "hold-cancel"}, {"cmd": "wake", "on": True}])
        self.assertTrue(self.b.continuous)
        self.b.control(sid, {"action": "down"})
        self.b.control(sid, {"action": "up", "tap": True})
        self.assertFalse(self.b.continuous)
        self.assertIn({"cmd": "wake", "on": False}, self.next_cmds())

    def test_control_needs_the_session_and_a_known_action(self):
        self.assertEqual(self.b.control(SESSION_OK, {"action": "down"})[0], 409)
        sid = self.b.open()
        self.assertEqual(self.b.control("someone-else-x", {"action": "down"})[0], 409)
        self.assertEqual(self.b.control(sid, {"action": "shout"})[0], 400)

    def test_audio_is_fed_only_while_the_button_is_held_or_listening(self):
        sid = self.b.open()
        block = np.zeros(BLOCK, np.int16).tobytes()
        status, body = self.b.audio(sid, block)
        self.assertEqual((status, body["fed"]), (200, False))
        self.assertEqual(self.svc.audio.mic("phone").blocks.qsize(), 0)
        self.b.control(sid, {"action": "down"})
        self.assertEqual(self.b.audio(sid, block)[1]["fed"], True)
        self.assertEqual(self.svc.audio.mic("phone").blocks.qsize(), 1)

    def test_audio_is_refused_without_the_session_or_when_too_big_or_too_fast(self):
        sid = self.b.open()
        self.assertEqual(self.b.audio("nope-nope-nope", b"\0\0")[0], 409)
        self.assertEqual(self.b.audio(sid, b"\0" * (browser.MAX_POST + 2))[0], 413)
        self.assertEqual(self.b.audio(sid, b"\0")[0], 400)
        chunk = b"\0" * browser.MAX_POST
        codes = [self.b.audio(sid, chunk)[0] for _ in range(6)]  # the burst is about 6 such POSTs
        self.assertEqual(codes[:5], [200] * 5)
        self.assertEqual(codes[5], 429)

    def test_ending_the_session_stops_listening(self):
        sid = self.b.open()
        self.b.control(sid, {"action": "up", "tap": True})
        self.next_cmds()
        self.b.close(sid)
        cmds = self.next_cmds()
        self.assertIn({"cmd": "wake", "on": False}, cmds)
        self.assertTrue(any(c.get("cmd") == "stop-input" for c in cmds))
        self.assertFalse(self.b.continuous)
        self.assertIsNone(self.b.session)


class Pipeline(unittest.TestCase):
    """The hold-to-talk commands in the pipeline, with the fakes from test_wake_window."""

    def vi(self, permitted=True):
        vi = make_vi(wake_on=False)
        vi.commands = Commands([wake_phrase("Computer")], "submit")
        vi.talk_action = "agent:/tmp"
        vi.said = []
        vi.say = vi.said.append
        vi.sent = []
        vi.target.enter = lambda: vi.sent.append(vi.target.text)
        vi.permit = (lambda action: (True, None)) if permitted else (lambda action: (False, "agent"))
        return vi

    def test_a_hold_listens_and_letting_go_sends_what_was_said(self):
        vi = self.vi()
        vi.command({"cmd": "hold-down"})
        self.assertTrue(vi.listening)
        self.assertEqual(vi.action, "agent:/tmp")
        hear(vi, Speech.blocks("run tests"))
        vi.command({"cmd": "hold-up"})
        self.assertEqual(vi.sent, ["run tests"])
        self.assertFalse(vi.listening)
        self.assertFalse(vi.hold_active)

    def test_a_tap_of_the_talk_button_sends_nothing(self):
        vi = self.vi()
        vi.command({"cmd": "hold-down"})
        vi.command({"cmd": "hold-cancel"})
        self.assertFalse(vi.listening)
        vi.command({"cmd": "hold-up"})
        self.assertEqual(vi.sent, [])

    def test_a_refused_talk_action_is_said_and_listens_to_nothing(self):
        vi = self.vi(permitted=False)
        vi.command({"cmd": "hold-down"})
        self.assertFalse(vi.listening)
        self.assertEqual(vi.said, [endpoints.REFUSALS["agent"]])

    def test_holding_while_already_listening_carries_on_and_release_sends(self):
        vi = self.vi()
        vi.wake_on = True
        vi.listening = True
        vi.command({"cmd": "hold-down"})
        hear(vi, Speech.blocks("tell me"))
        vi.command({"cmd": "hold-up"})
        self.assertEqual(vi.sent, ["tell me"])


class WebEndpointApi(unittest.TestCase):
    def setUp(self):
        self.svc = api_service()
        self.client = TestClient(create_app(self.svc))

    def test_a_phone_is_created_with_its_page_as_device_and_a_talk_action(self):
        r = self.client.post("/v1/endpoints", json={
            "name": "Phone", "kind": "web", "permissions": {"agent": True, "home": True, "type": False, "terminal": False},
            "wake_phrases": [{"phrase": "Computer", "action": None}], "talk_action": "agent:/tmp"})
        self.assertEqual(r.status_code, 201, r.text)
        ep = r.json()["endpoints"][-1]
        self.assertEqual((ep["id"], ep["kind"], ep["input"], ep["output"]), ("phone", "web", "browser:phone", "browser:phone"))
        self.assertEqual(ep["talk_action"], "agent:/tmp")

    def test_a_phone_cannot_change_its_device_kind_or_talk_into_a_refused_action(self):
        self.client.post("/v1/endpoints", json={"name": "Phone", "kind": "web", "preset": "private"})
        self.assertEqual(self.client.post("/v1/endpoints/phone", json={"input": "EMEET"}).status_code, 400)
        self.assertEqual(self.client.post("/v1/endpoints/phone", json={"kind": "local"}).status_code, 400)
        r = self.client.post("/v1/endpoints/phone", json={"talk_action": "type", "permissions": {"type": False}})
        self.assertEqual(r.status_code, 400)
        self.assertIn("type", r.json()["errors"][0])

    def test_only_a_phone_has_a_talk_action(self):
        r = self.client.post("/v1/endpoints", json={"name": "Lobby", "talk_action": "home"})
        self.assertEqual(r.status_code, 400)


class RelayAuth(unittest.TestCase):
    """The notes viewer's relay of a phone's page: nothing reaches the voice agent without the token (or the header)."""

    TOKEN = "t" * 32

    @classmethod
    def setUpClass(cls):
        # imported here, not at the top: the notes viewer reads its folders from the environment when it is imported,
        # and test_notes_viewer sets that up when it loads (discover imports every test module before running any)
        global server, voice_control
        from voice_agent.notes_viewer import server, voice_control
        cls.httpd = server.build("127.0.0.1", 0, cls.TOKEN)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def call(self, method, path, body=None, cookie=True, header=True):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Content-Type": "application/octet-stream"}
        if cookie:
            headers["Cookie"] = f"{server.auth.COOKIE}={self.TOKEN}"
        if header:
            headers[server.CONTROL_HEADER] = "1"
        conn.request(method, path, body=body, headers=headers)
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, data

    def test_the_page_routes_need_the_token(self):
        with mock.patch.object(voice_control, "web_open", side_effect=AssertionError("reached the voice agent")):
            self.assertEqual(self.call("GET", "/api/voice/web/phone/events", cookie=False)[0], 401)
        with mock.patch.object(voice_control, "web_audio", side_effect=AssertionError("reached the voice agent")):
            self.assertEqual(self.call("POST", f"/api/voice/web/phone/audio?session={SESSION_OK}", b"\0\0", cookie=False)[0], 401)
            self.assertEqual(self.call("POST", f"/api/voice/web/phone/audio?session={SESSION_OK}", b"\0\0", header=False)[0], 403)

    def test_the_audio_and_control_posts_are_relayed_when_authorised(self):
        with mock.patch.object(voice_control, "web_audio", return_value=(200, {"ok": True})) as relay:
            status, _ = self.call("POST", f"/api/voice/web/phone/audio?session={SESSION_OK}", b"\0\0")
        self.assertEqual(status, 200)
        relay.assert_called_once_with("phone", SESSION_OK, b"\0\0")

    def test_audio_over_the_limit_is_refused_before_the_voice_agent(self):
        with mock.patch.object(voice_control, "web_audio", side_effect=AssertionError("reached the voice agent")):
            status, _ = self.call("POST", f"/api/voice/web/phone/audio?session={SESSION_OK}", b"\0" * (server.WEB_AUDIO_LIMIT + 2))
        self.assertEqual(status, 413)

    def test_the_event_stream_is_relayed_line_by_line(self):
        upstream = io.BytesIO(b'data: {"event": "session", "id": "x"}\n\n: keepalive\n\n')
        with mock.patch.object(voice_control, "web_open", return_value=upstream):
            status, data = self.call("GET", "/api/voice/web/phone/events")
        self.assertEqual(status, 200)
        self.assertIn(b'data: {"event": "session", "id": "x"}', data)
        self.assertIn(b": keepalive", data)

    def test_a_refused_stream_gives_the_service_status(self):
        import urllib.error
        err = urllib.error.HTTPError("u", 409, "muted", {}, io.BytesIO(b'{"error": "this endpoint is muted"}'))
        with mock.patch.object(voice_control, "web_open", side_effect=err):
            status, data = self.call("GET", "/api/voice/web/phone/events")
        self.assertEqual(status, 409)
        self.assertIn(b"muted", data)

    def test_endpoint_names_are_checked_before_any_call(self):
        self.assertEqual(voice_control.web_control("../x", {"session": SESSION_OK, "action": "down"})[0], 404)
        self.assertEqual(voice_control.web_audio("phone", "bad session!", b"")[0], 400)
        with self.assertRaises(ValueError):
            voice_control.web_open("../x")


if __name__ == "__main__":
    unittest.main()
