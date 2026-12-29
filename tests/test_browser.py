"""A phone as an audio endpoint (browser.py): endpoint kinds, the talk action, the stand-in microphone, the speech sink, the
page's session and its audio and controls, the hold-to-talk commands in the pipeline, the endpoints API for a phone, and
the companion site's relay of the page's calls (its token check). Nothing is loaded and no audio device is opened.
"""
import base64
import io
import queue
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

from dispatch import browser, endpoints
from dispatch.audio import WebMic
from dispatch.browser import WebSink
from dispatch.voice.dictation import Commands, wake_phrase
from dispatch.web import create_app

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


class FirstPage(unittest.TestCase):
    """What a phone's page is told when it is first opened: the pipeline may have reported its state long before."""

    def setUp(self):
        self.svc = api_service()
        self.svc.config.update({"endpoints": [phone()]})

    def state(self):
        return self.svc.browser("phone").snapshot()[0]

    def test_a_page_opened_after_the_models_have_loaded_does_not_say_loading(self):
        self.svc._emit_voice({"event": "voice", "state": "idle", "reason": "", "endpoint": "phone"})
        self.assertEqual(self.state(), {"event": "state", "state": "idle", "reason": ""})

    def test_a_page_opened_while_they_load_says_so_until_the_pipeline_reports(self):
        self.assertEqual(self.state()["state"], "loading")
        self.svc._emit_voice({"event": "voice", "state": "idle", "reason": "", "endpoint": "phone"})
        self.assertEqual(self.state()["state"], "idle")

    def test_a_page_opened_while_muted_says_muted(self):
        self.svc._emit_voice({"event": "voice", "state": "idle", "reason": "", "endpoint": "phone"})
        self.svc.config.update({"muted": True})
        self.assertEqual(self.state(), {"event": "state", "state": "off", "reason": "muted"})


class Recording(unittest.TestCase):
    """A finished recording (an iPhone Shortcut's) said on a web endpoint with no page: fed to a fake pipeline as a hold."""

    def setUp(self):
        self.svc = api_service()
        self.svc.config.update({"endpoints": [endpoints.new("iPhone", "", "", id="iphone", kind="web")]})
        self.svc.pipes = {"iphone": SimpleNamespace(cmds=queue.Queue())}
        self.svc.browsers, self.svc.web_sinks = {}, {}
        self.b = self.svc.browser("iphone")
        self.mic = self.svc.audio.mic("iphone")

    def pipeline(self, outcome):
        """A stand-in for the endpoint's pipeline loop: commands first, then a block, as pipeline.py reads them. At the
        hold-up it reports outcome(blocks read while held) through the service, as the pipeline's emit does."""
        log, held = [], []
        cmds, stop = self.svc.pipes["iphone"].cmds, threading.Event()

        def run():
            holding = False
            while not stop.is_set():
                while not cmds.empty():
                    cmd = cmds.get()["cmd"]
                    log.append(cmd)
                    holding = cmd == "hold-down" or (holding and cmd != "hold-up")
                    if cmd == "hold-up":
                        for ev in outcome(held):
                            self.svc._emit_voice({**ev, "endpoint": "iphone"})
                try:
                    block = self.mic.blocks.get(timeout=0.01)
                except queue.Empty:
                    continue
                if holding:
                    held.append(block)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.addCleanup(lambda: (stop.set(), t.join(1)))
        return log, held

    def test_the_recording_is_heard_whole_while_held_and_what_was_sent_comes_back(self):
        sent = [{"event": "submitted", "text": "what time is it"}, {"event": "voice", "state": "idle"}]
        log, held = self.pipeline(lambda held: sent)
        speech = np.full(16000 * 3 + 123, 0.25, np.float32)  # 3 s, not whole blocks, more than the mic queue keeps
        status, out = self.b.recording(speech)
        self.assertEqual((status, out), (200, {"sent": "what time is it"}))
        self.assertEqual(log, ["hold-down", "hold-up"])
        heard = np.concatenate(held)
        self.assertTrue(np.array_equal(heard[:speech.size], speech))  # every sample, in order, none dropped
        self.assertFalse(heard[speech.size:].any())  # then a little silence, as after a let-go
        self.assertFalse(self.b.holding)

    def test_nothing_heard_ends_it_at_once_with_nothing_sent(self):
        self.pipeline(lambda held: [{"event": "voice", "state": "idle"}])
        self.assertEqual(self.b.recording(np.zeros(16000, np.float32)), (200, {"sent": ""}))

    def test_listening_before_the_let_go_is_not_its_outcome(self):
        self.pipeline(lambda held: [{"event": "submitted", "text": "x"}])
        self.b.voice({"state": "idle"})  # a state from before (the pipeline's last one): no recording waits
        self.assertEqual(self.b.recording(np.zeros(8000, np.float32))[1], {"sent": "x"})

    def test_refused_while_a_page_has_the_endpoint_or_too_long_or_without_a_pipeline(self):
        self.assertEqual(self.b.recording(np.zeros(browser.RECORDING_MAX_SEC * 16000 + 1, np.float32))[0], 413)
        sid = self.b.open()
        self.assertEqual(self.b.recording(np.zeros(16000, np.float32))[0], 409)
        self.b.close(sid)
        del self.svc.pipes["iphone"]
        self.assertEqual(self.b.recording(np.zeros(16000, np.float32))[0], 503)

    def test_no_outcome_in_time_is_a_timeout_and_the_endpoint_is_free_again(self):
        self.pipeline(lambda held: [])
        with mock.patch.object(browser, "RECORDING_SENT_SEC", 0.2):
            self.assertEqual(self.b.recording(np.zeros(8000, np.float32))[0], 504)
        self.assertFalse(self.b.holding)
        self.assertIsNone(self.b.done)


    def test_what_is_said_on_the_endpoint_is_kept_a_while_for_the_caller(self):
        self.assertEqual(self.b.spoken(), {"said": [], "next": 0})
        self.b.spoke("first")
        self.b.spoke("second")
        self.assertEqual(self.b.spoken(1), {"said": [{"seq": 2, "text": "second"}], "next": 2})
        with mock.patch.object(browser.time, "time", return_value=time.time() + browser.SAID_SEC + 1):
            self.b.spoke("third")
        self.assertEqual([x["text"] for x in self.b.spoken()["said"]], ["third"])


class RecordingRoute(unittest.TestCase):
    """POST /v1/web/<id>/recording: as for a typed prompt, only to the endpoint's agent in the expected folder."""

    def setUp(self):
        self.svc = api_service()
        perms = {"agent": True, "home": True, "type": False, "terminal": False}
        self.svc.config.update({"endpoints": [
            endpoints.new("Office", "System default", "System default", id="office"),
            endpoints.normalise({"id": "iphone", "name": "iPhone", "kind": "web", "permissions": perms,
                                 "talk_action": "agent:/tmp"})]})
        self.svc.browsers, self.svc.web_sinks, self.svc.pipes = {}, {}, {}
        self.client = TestClient(create_app(self.svc))

    def post(self, eid="iphone", expect="/tmp", data=b"\0\0" * 1600):
        return self.client.post(f"/v1/web/{eid}/recording", params={"expect": expect}, content=data)

    def test_the_pcm_goes_to_the_endpoints_browser_and_the_name_comes_back(self):
        got = []

        def recording(b, samples):
            got.append((b.eid, samples.dtype, samples.size, float(samples.max())))
            return 200, {"sent": "hello"}
        with mock.patch.object(browser.Browser, "recording", recording):
            r = self.post(data=np.full(1600, 16384, "<i2").tobytes())
        self.assertEqual((r.status_code, r.json()), (200, {"sent": "hello", "name": "iPhone"}))
        self.assertEqual(got, [("iphone", np.float32, 1600, 0.5)])

    def test_speech_on_the_endpoint_is_kept_and_listed(self):
        self.svc.tts.ready = True
        with mock.patch.object(self.svc.tts, "submit", lambda job: None, create=True):
            r = self.client.post("/v1/audio/play", json={"input": "It's noon.", "endpoint": "iPhone", "wait": False})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.client.get("/v1/web/iphone/said").json(), {"said": [{"seq": 1, "text": "It's noon."}],
                                                                         "next": 1})
        self.assertEqual(self.client.get("/v1/web/iphone/said?since=1").json()["said"], [])
        self.assertEqual(self.client.get("/v1/web/office/said").status_code, 404)

    def test_refused_for_another_endpoint_folder_or_odd_bytes_and_when_muted(self):
        with mock.patch.object(browser.Browser, "recording", lambda b, s: (200, {"sent": "x"})):
            self.assertEqual(self.post(eid="office").status_code, 404)
            self.assertEqual(self.post(eid="nope").status_code, 404)
            self.assertEqual(self.post(expect="/Users").status_code, 403)
            self.assertEqual(self.post(data=b"\0" * 3).status_code, 400)
            self.svc.config.update({"muted": True})
            self.assertEqual(self.post().status_code, 409)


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
    """The companion site's relay of a phone's page: nothing reaches Dispatch without the token (or the header)."""

    TOKEN = "t" * 32

    @classmethod
    def setUpClass(cls):
        # imported here, not at the top: the companion site reads its folders from the environment when it is imported,
        # and test_notes_viewer sets that up when it loads (discover imports every test module before running any)
        global server, voice_control
        from dispatch.notes_viewer import server, voice_control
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
        with mock.patch.object(voice_control, "web_open", side_effect=AssertionError("reached Dispatch")):
            self.assertEqual(self.call("GET", "/api/voice/web/phone/events", cookie=False)[0], 401)
        with mock.patch.object(voice_control, "web_audio", side_effect=AssertionError("reached Dispatch")):
            self.assertEqual(self.call("POST", f"/api/voice/web/phone/audio?session={SESSION_OK}", b"\0\0", cookie=False)[0], 401)
            self.assertEqual(self.call("POST", f"/api/voice/web/phone/audio?session={SESSION_OK}", b"\0\0", header=False)[0], 403)

    def test_the_audio_and_control_posts_are_relayed_when_authorised(self):
        with mock.patch.object(voice_control, "web_audio", return_value=(200, {"ok": True})) as relay:
            status, _ = self.call("POST", f"/api/voice/web/phone/audio?session={SESSION_OK}", b"\0\0")
        self.assertEqual(status, 200)
        relay.assert_called_once_with("phone", SESSION_OK, b"\0\0")

    def test_audio_over_the_limit_is_refused_before_it_reaches_dispatch(self):
        with mock.patch.object(voice_control, "web_audio", side_effect=AssertionError("reached Dispatch")):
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
