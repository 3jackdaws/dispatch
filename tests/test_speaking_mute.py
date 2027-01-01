"""Stopping speech when listening starts, and muting speaking output (the top bar's speaker button, static/speaking.js): what Dispatch says is skipped in one place,
tts.TTS.submit, on every endpoint, while chimes still play and speak still succeeds. No model loads and nothing plays. The
button runs in node on a stand-in page (skipped without it).

Run with `make test`.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from test_endpoints import api_service  # noqa: E402
from test_wake_window import Speech, hear, make_vi  # noqa: E402
from dispatch import endpoints, status  # noqa: E402
from dispatch.browser import WebSink  # noqa: E402
from dispatch.config import Config  # noqa: E402
from dispatch.tts import SR, TTS, Job  # noqa: E402
from dispatch.voice.dictation import Commands, wake_phrase  # noqa: E402
from dispatch.web import create_app  # noqa: E402

STATIC = ROOT / "dispatch/notes_viewer/static"
NODE = shutil.which("node")


class Sink:
    """A speaker that keeps what it is given, at about the speed it would play."""

    def __init__(self):
        self.samples, self.cuts, self.wrote = 0, 0, threading.Event()

    def write(self, arr):
        self.samples += arr.size
        self.wrote.set()
        time.sleep(arr.size / SR)

    def cut(self):
        self.cuts += 1

    def drain(self, seconds):
        pass

    def idle(self):
        pass


def service():
    """test_endpoints' service with the real speech engine, whose threads aren't started, on a speaker that is a Sink."""
    svc = api_service()
    tts = TTS(svc.config, svc.audio)
    tts.voices = {"bm_george"}
    tts.ready.set()
    tts.settled.set()
    tts.web_sink = svc.web_sink
    svc.tts, svc.sink = tts, Sink()
    svc.audio.out_sink = lambda name: svc.sink
    svc.chimes = []
    svc.audio.chime = lambda *a: svc.chimes.append(a)
    return svc


class Muted(unittest.TestCase):
    def setUp(self):
        self.svc = service()
        self.client = TestClient(create_app(self.svc))
        self.client.post("/v1/endpoints", json={"name": "Phone", "kind": "web"})
        self.phone = next(e for e in self.svc.config.get()["endpoints"] if e["name"] == "Phone")

    def mute(self, on=True):
        r = self.client.post("/v1/config", json={"speaking_muted": on})
        self.assertEqual(r.status_code, 200, r.text)
        return r

    def test_it_is_off_at_first_and_survives_a_restart(self):
        self.assertFalse(self.svc.config.get()["speaking_muted"])
        self.mute()
        self.assertTrue(Config(self.svc.config.path).get()["speaking_muted"])
        self.assertTrue(self.client.get("/health").json()["speaking_muted"])
        self.assertTrue(self.client.get("/status").json()["tts"]["speaking_muted"])
        self.assertIn("speaking output is muted", status.tts_check(self.svc)["detail"])
        self.mute(False)
        self.assertFalse(Config(self.svc.config.path).get()["speaking_muted"])

    def test_the_microphones_mute_is_another(self):
        self.mute()
        self.assertFalse(self.svc.config.get()["muted"])
        self.client.post("/v1/config", json={"muted": True})
        self.client.post("/v1/config", json={"speaking_muted": False})
        self.assertTrue(self.svc.config.get()["muted"])
        self.assertTrue(all(e["enabled"] for e in self.svc.config.get()["endpoints"]))

    def test_only_true_or_false(self):
        self.assertEqual(self.client.post("/v1/config", json={"speaking_muted": "false"}).status_code, 400)
        self.assertFalse(self.svc.config.get()["speaking_muted"])

    def test_every_page_is_told(self):
        self.mute()
        self.assertTrue([e for e in self.svc.published if e.get("event") == "settings"][-1]["config"]["speaking_muted"])

    def test_speak_succeeds_and_plays_nothing_on_any_endpoint(self):
        self.mute()
        for ref in ({}, {"endpoint": "Office"}, {"endpoint": "Phone"}):
            for wait in (True, False):  # with no thread to play it, a job that is waited for would hang here
                r = self.client.post("/v1/audio/play", json={"input": "hello", "wait": wait, **ref})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual((r.json()["status"], r.json()["muted"]), ("muted", True))
                self.assertIn("muted", r.json()["message"])
        self.assertEqual((self.svc.tts.queued(), self.svc.tts.live), (0, set()))

    def test_speak_succeeds_without_the_model_too(self):  # a 503 makes the script play it by its other ways
        self.mute()
        self.svc.tts.load_error, self.svc.tts.voices = RuntimeError("no"), set()
        self.assertEqual(self.client.post("/v1/audio/play", json={"input": "hello", "voice": "af_nova"}).status_code, 200)
        self.assertEqual(self.client.post("/v1/audio/play", json={"input": " "}).status_code, 400)
        self.assertEqual(self.client.post("/v1/audio/play", json={"input": "x", "endpoint": "Nobody"}).status_code, 400)
        self.mute(False)
        self.assertEqual(self.client.post("/v1/audio/play", json={"input": "hello"}).status_code, 503)

    def test_what_the_service_says_itself_is_skipped_and_not_kept(self):
        self.mute()
        self.svc._speak_on("a home answer", "Speaker")
        self.svc._speak_on("a home answer", self.phone["output"])
        self.svc.announce_mute(self.phone)
        self.mute(False)
        self.assertEqual(self.svc.tts.queued(), 0)
        self.svc._speak_on("the next one", "Speaker")
        self.assertEqual([j.text for j in self.svc.tts.jobs.queue], ["the next one"])

    def test_a_timer_still_rings_without_its_label(self):
        self.mute()
        self.svc._schedule_event = lambda *a: None
        with mock.patch("dispatch.service.time.sleep"):
            self.assertEqual(self.svc._scheduled({"id": "a", "action": "announce", "kind": "timer", "label": "tea", "duration": 60,
                                                  "endpoint": "office"}, 0), "rang")
        self.assertEqual(len(self.svc.chimes), 3)
        self.assertEqual(self.svc.tts.queued(), 0)

    def test_speech_written_to_a_file_is_not_output(self):
        capture = Job("x", "bm_george", 1.0, capture=True, output="Speaker")
        self.svc.tts.submit(capture)
        self.mute()
        self.assertFalse(capture.cancelled or capture.skipped)
        self.assertEqual(list(self.svc.tts.jobs.queue), [capture])

    def test_a_sentence_stops_at_once_and_the_queue_is_dropped(self):
        tts = self.svc.tts
        threading.Thread(target=tts._write_loop, daemon=True).start()
        now, later = (Job(t, "bm_george", 1.0, capture=False, output="Speaker") for t in ("now", "later"))
        tts.submit(now)
        tts.submit(later)
        tts.audio_q.put(("audio", now, np.ones(SR * 5, np.float32)))  # five seconds of it
        self.assertTrue(self.svc.sink.wrote.wait(5))
        self.mute()
        self.assertTrue(now.done.wait(1) and later.done.wait(1))
        for _ in range(100):
            if self.svc.sink.cuts:
                break
            time.sleep(0.01)
        self.assertEqual(self.svc.sink.cuts, 1)
        self.assertLess(self.svc.sink.samples, SR * 2)
        self.assertEqual(tts.queued(), 0)

    def test_a_phone_drops_what_it_was_sent_and_what_is_held_for_it(self):
        sent = []
        sink = self.svc.web_sinks[endpoints.web_id(self.phone["output"])] = WebSink(sent.append, lambda: False)
        sink.write(np.ones(SR, np.float32))
        sink.idle()
        self.assertTrue(sink.held)
        self.mute()
        self.assertEqual((sink.replay(), sent), ([], [{"event": "cut"}]))


class StopOnWake(unittest.TestCase):
    """What Dispatch is saying stops when listening starts (the stop_on_wake setting), by its own speech engine."""

    def setUp(self):
        self.svc = service()
        self.client = TestClient(create_app(self.svc))

    def pipe(self):
        """A pipeline with the service's stop, as _make_pipe gives it one, and the settings as they are now."""
        vi = make_vi()
        vi.commands = Commands([wake_phrase("Computer")], "submit")
        vi.stop_speech = self.svc.stop_speaking
        vi.stop_on_wake = self.svc.config.get()["voice"]["stop_on_wake"]
        return vi

    def say(self, *outputs):
        jobs = [Job("hello", "bm_george", 1.0, capture=False, output=o) for o in outputs]
        for j in jobs:
            self.svc.tts.submit(j)
        return jobs

    def test_a_wake_phrase_stops_every_speaker_and_the_queue(self):
        jobs = self.say("Speaker", "Another speaker", "web:phone")
        vi = self.pipe()
        hear(vi, Speech.blocks("Computer what time is it") + Speech.silence())
        self.assertTrue(vi.listening)
        self.assertTrue(all(j.cancelled and j.done.is_set() for j in jobs))
        self.assertEqual(self.svc.tts.queued(), 0)

    def test_so_does_listen_and_it_does_not_wait_for_the_sound(self):
        self.svc.audio.out_sink = lambda name: self.fail("the pipeline's thread must not touch the speaker")
        (job,) = self.say("Speaker")
        vi = self.pipe()
        vi.command({"cmd": "listen"})
        self.assertTrue(vi.listening and job.cancelled)

    def test_speech_without_a_wake_phrase_stops_nothing(self):
        (job,) = self.say("Speaker")
        hear(self.pipe(), Speech.blocks("what time is it") + Speech.silence())
        self.assertFalse(job.cancelled)

    def test_off_nothing_is_stopped(self):
        self.svc.sync_pipelines = lambda: None
        self.assertEqual(self.client.post("/v1/voice/settings", json={"voice": {"stop_on_wake": False}}).status_code, 200)
        (job,) = self.say("Speaker")
        vi = self.pipe()
        hear(vi, Speech.blocks("Computer what time is it") + Speech.silence())
        self.assertTrue(vi.listening)
        self.assertFalse(job.cancelled)

    def test_the_stop_button_takes_the_same_way(self):
        (job,) = self.say("Speaker")
        self.assertEqual(self.client.post("/v1/audio/stop").json(), {"cancelled": 1, "queued": 0})
        self.assertTrue(job.cancelled)

    def test_the_service_gives_its_pipelines_the_stop_and_the_setting(self):
        with mock.patch("dispatch.voice.pipeline.VoiceInput") as made:
            self.svc.agent_targets = self.svc.quick = self.svc.race = self.svc.haiku = None
            pipe = self.svc._make_pipe(self.svc.config.get()["endpoints"][0])
        self.assertIs(pipe, made.return_value)
        self.assertEqual(pipe.stop_speech, self.svc.stop_speaking)
        self.assertTrue(pipe.apply.call_args[0][0]["stop_on_wake"])

    def test_an_on_wake_from_before_is_ignored(self):
        path = self.svc.config.path
        Path(path).write_text(json.dumps({"voice": {"on_wake": "/Users/x/.local/bin/speak --stop", "submit_word": "go"}}))
        voice = Config(path).get()["voice"]
        self.assertEqual((voice["submit_word"], voice["stop_on_wake"], "on_wake" in voice), ("go", True, False))
        self.svc.sync_pipelines = lambda: None
        self.assertEqual(self.client.post("/v1/voice/settings", json={"voice": {"on_wake": "touch /tmp/x"}}).status_code, 200)
        self.assertNotIn("on_wake", self.svc.config.get()["voice"])


BUTTON = r"""
const src = require('fs').readFileSync(process.argv[1], 'utf8')
const later = () => new Promise(done => setImmediate(done))
async function page ({ muted = false, status = 200, at = { left: 1340, right: 1380 }, width = 1400, tipWidth = 170 } = {}) {
  const el = () => { const e = { attrs: {}, on: {}, style: { setProperty (k, v) { this[k] = v } }, hidden: false, textContent: '', offsetWidth: tipWidth, keyboard: false,
    setAttribute (k, v) { this.attrs[k] = v }, removeAttribute (k) { delete this.attrs[k] }, addEventListener (k, f) { this.on[k] = f }, matches () { return this.keyboard },
    getBoundingClientRect: () => ({ left: at.left, right: at.right, width: at.right - at.left, bottom: 48 }) }; return e }
  const button = el(), tip = el(), docOn = {}, timers = new Map(); let n = 0
  const service = { muted, status, posts: [] }
  const document = { hidden: false, getElementById: () => button, createElement: () => tip, body: { append () {} }, documentElement: { clientWidth: width }, addEventListener: (k, f) => { docOn[k] = f } }
  const p = { button, tip, docOn, service, document }
  const fetch = async (url, o) => { if (o.method !== 'POST') return { ok: true, json: async () => ({ muted: service.muted }) }
    service.posts.push(JSON.parse(o.body).muted); if (service.status !== 200) return { ok: false, status: service.status, json: async () => ({ error: 'Dispatch is not answering' }) }
    service.muted = JSON.parse(o.body).muted; return { ok: true, json: async () => ({ muted: service.muted }) } }
  new Function('document', 'window', 'fetch', 'setTimeout', 'clearTimeout', 'setInterval', src)(document, { addEventListener () {} }, fetch,
    f => { timers.set(++n, f); return n }, i => timers.delete(i), f => { p.poll = f })
  p.tick = () => { const all = [...timers.values()]; timers.clear(); all.forEach(f => f()) }
  p.see = () => ({ pressed: button.attrs['aria-pressed'], tip: tip.hidden ? null : tip.textContent, role: tip.attrs.role, described: button.attrs['aria-describedby'] || null })
  p.hover = (type = 'mouse') => { button.on.pointerenter({ pointerType: type }); p.tick() }
  await later(); await later()
  return p
}
;(async () => {
  const out = {}
  let p = await page(); out.start = p.see(); p.hover(); out.hover = p.see()
  p.button.on.click(); out.clicked = p.see(); await later(); await later(); out.posts = p.service.posts; out.after = p.see()
  p.button.on.pointerleave(); out.left = p.see()
  p.service.muted = false; await p.poll(); out.elsewhere = p.see()
  p.button.keyboard = true; p.button.on.focus(); out.focus = p.see(); p.docOn.keydown({ key: 'Escape' }); out.escape = p.see()
  p = await page({ muted: true }); out.muted = p.see(); p.hover('touch'); out.touch = p.see()
  p.button.on.pointerdown({ pointerType: 'touch' }); p.button.on.focus(); p.button.on.click(); await later(); out.tapped = p.see()
  p = await page({ status: 503 }); p.button.on.click(); await later(); await later(); out.failed = p.see(); p.tick(); out.failedLater = p.see()
  p = await page(); p.button.on.click(); p.button.on.click(); p.button.on.click(); await later(); await later(); await later(); out.quick = [p.service.muted, p.see().pressed]
  p = await page(); const slow = p.poll(); p.button.on.click(); await slow; await later(); await later(); out.overtaken = p.see().pressed
  const spot = async o => { const q = await page(o); q.hover(); const l = parseFloat(q.tip.style.left); return [l, l + (o.tipWidth || 170), parseFloat(q.tip.style['--at']) + l] }
  out.edge = await spot({ at: { left: 1356, right: 1396 } }); out.phone = await spot({ at: { left: 330, right: 374 }, width: 390 }); out.inside = await spot({ at: { left: 600, right: 640 } })
  p = await page(); p.hover(); p.document.hidden = true; p.docOn.visibilitychange(); out.away = p.see()
  console.log(JSON.stringify(out))
})()
"""
PAUSE, PLAY = "Pause speaking output", "Play speaking output"


@unittest.skipUnless(NODE, "node is not installed")
class Button(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", BUTTON, str(STATIC / "speaking.js")], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def test_the_tooltip_says_what_a_click_does(self):
        self.assertEqual([self.out[k]["tip"] for k in ("start", "hover", "clicked", "after", "left")], [None, PAUSE, PLAY, PLAY, None])
        self.assertEqual([self.out[k]["tip"] for k in ("focus", "escape", "away")], [PAUSE, None, None])

    def test_pressed_is_muted(self):
        self.assertEqual([self.out[k]["pressed"] for k in ("start", "clicked", "after", "elsewhere", "muted")],
                         ["false", "true", "true", "false", "true"])
        self.assertEqual(self.out["posts"], [True])
        self.assertEqual((self.out["start"]["described"], self.out["muted"]["described"]), (None, "speaking-tip"))

    def test_a_touch_opens_none(self):
        self.assertEqual((self.out["touch"]["tip"], self.out["tapped"]["tip"], self.out["tapped"]["pressed"]), (None, None, "false"))

    def test_a_change_that_failed_is_taken_back_and_said_for_a_moment(self):
        self.assertEqual(self.out["failed"], {"pressed": "false", "tip": "Not changed: Dispatch is not answering", "role": "alert", "described": None})
        self.assertIsNone(self.out["failedLater"]["tip"])

    def test_the_last_click_wins(self):
        self.assertEqual(self.out["quick"], [True, "true"])
        self.assertEqual(self.out["overtaken"], "true")  # an answer asked for before the click

    def test_the_tooltip_stays_in_the_window_and_its_arrow_on_the_button(self):
        for name, width, middle in (("edge", 1400, 1376), ("phone", 390, 352), ("inside", 1400, 620)):
            left, right, arrow = self.out[name]
            self.assertGreaterEqual(left, 8, name)
            self.assertLessEqual(right, width - 8, name)
            self.assertEqual(arrow, middle, name)

    def test_the_page_has_it_last_in_the_top_bar_without_the_browsers_own_tooltip(self):
        page = (STATIC / "index.html").read_text()
        bar = page[page.index('<header class="topbar">'):page.index("</header>")]
        self.assertLess(bar.index("top-search"), bar.index('id="speaking"'))
        button = bar[bar.index('<button id="speaking"'):]
        self.assertTrue(button.rstrip().endswith("</button>"))
        self.assertIn(f'aria-label="{PAUSE}"', button)
        self.assertNotIn("title", button)
        self.assertIn("/static/speaking.js", page)


if __name__ == "__main__":
    unittest.main()
