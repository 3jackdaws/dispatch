"""An endpoint's voice input after an unexpected error (Service._run_pipe): it starts again by itself, on a new pipeline,
with the commands sent meanwhile, and never beside another one. Real pipelines; the models and the microphone are fakes."""
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

from dispatch import endpoints, service, status, tts
from dispatch.voice import pipeline
from dispatch.voice.targets import AgentRegistry

from test_endpoints import api_service

BLOCK = np.zeros(2560, np.float32)
BOOM = np.full(2560, 0.5, np.float32)


def until(what, sec=5.0):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.005)
    return False


class Restart(unittest.TestCase):
    def setUp(self):
        self.svc = svc = api_service()
        svc.agent_targets, svc.race, svc.history = AgentRegistry(), None, SimpleNamespace(add=lambda *a: None)
        svc.quick = svc.haiku = svc.enrollment = None
        svc.no_voice = False
        svc.audio.chime = lambda *a: None  # no sound and no command: this Mac's own Dispatch may be running
        svc.config.update({"voice": {"on_wake": ""}})
        svc.models = SimpleNamespace(np=np, torch=None, vad=lambda: SimpleNamespace(reset_states=lambda: None), voices=[], speaker=object(),
                                     asr=object(), checker=None)
        self.live, self.most, self.heard = 0, 0, []
        loop, test = pipeline.VoiceInput.loop, self

        def counted(vi):  # how many loops read this microphone at once
            test.live += 1
            test.most = max(test.most, test.live)
            try:
                loop(vi)
            finally:
                test.live -= 1

        def process(vi, block):
            test.heard.append(vi)
            if block[0] == 0.5:
                vi.listening = True  # in the middle of a prompt
                raise ValueError("boom")
        for p in (mock.patch.object(pipeline.VoiceInput, "loop", counted), mock.patch.object(pipeline.VoiceInput, "process", process),
                  mock.patch.object(service, "PIPE_RETRY_SEC", 0.05), mock.patch.object(service, "PIPE_RETRY_MAX_SEC", 0.2),
                  mock.patch.object(pipeline, "mic_allowed", lambda: True)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.stop)
        self.logs = self.enterContext(self.assertLogs("dispatch", "INFO"))
        svc.sync_pipelines()
        self.mic = svc.audio.mic("office")
        self.assertTrue(until(lambda: self.mic.want_input))

    def stop(self):
        with self.svc.pipes_lock:
            for eid in list(self.svc.pipes):
                self.svc._drop_pipe(eid)
        for t in self.svc.pipe_threads.values():
            t.join(5)
            self.assertFalse(t.is_alive())

    def fail(self):
        """One more error, up to the wait after it."""
        self.mic.push(BOOM)
        self.assertTrue(until(lambda: self.waiting()))

    def waiting(self):
        return (self.svc.pipe_trouble("office") or {}).get("retry_in") is not None

    def runs(self):
        return until(lambda: self.live == 1 and not self.waiting())

    def enable(self, on):
        eps = self.svc.config.get()["endpoints"]
        eps[0]["enabled"] = on
        self.svc.config.update({"endpoints": eps})
        self.svc.sync_pipelines()

    def slow(self, sec=30.0):
        """Voice input off and on again, in a thread that takes this longer delay."""
        p = mock.patch.object(service, "PIPE_RETRY_SEC", sec)
        p.start()
        self.addCleanup(p.stop)
        self.enable(False)
        self.svc.pipe_threads["office"].join(5)
        self.enable(True)
        self.assertTrue(self.runs())

    def office(self):
        self.svc.audio.status = lambda: {"endpoints": []}
        return status.endpoint_checks(self.svc)[0]

    def test_it_hears_again_after_an_error_on_a_new_pipeline(self):
        old = self.svc.pipes["office"]
        self.fail()
        self.assertFalse(self.mic.want_input, "the microphone is let go meanwhile")
        self.assertEqual(self.office()["status"], status.DOWN)
        self.assertIn("ValueError: boom", self.office()["detail"])
        self.assertTrue(self.runs())
        new = self.svc.pipes["office"]
        self.assertIsNot(new, old)
        self.assertFalse(new.listening, "the prompt that was being dictated is dropped")
        self.mic.push(BLOCK)
        self.assertTrue(until(lambda: self.heard[-1] is new))
        self.assertEqual(self.office()["status"], status.WARN)
        with mock.patch.object(service, "PIPE_WELL_SEC", 0.0):
            self.assertEqual(self.office()["status"], status.OK)
        self.assertEqual(self.most, 1)
        self.assertNotIn("submitted", [e.get("event") for e in self.svc.published])

    def test_repeated_errors_wait_longer_and_log_one_traceback(self):
        waits = []
        failed = self.svc._pipe_failed
        self.svc._pipe_failed = lambda *a, **k: waits.append(a[4]) or failed(*a, **k)
        for _ in range(4):
            self.assertTrue(self.runs())
            self.fail()
        self.assertEqual(waits, [0.05, 0.1, 0.2, 0.2])
        self.assertEqual(sum(r.exc_info is not None for r in self.logs.records), 1)
        self.assertEqual(sum("failed again" in r.getMessage() for r in self.logs.records), 3)
        self.assertEqual(sum(e.get("event") == "error" for e in self.svc.published), 1)
        self.assertTrue(self.runs())
        with mock.patch.object(service, "PIPE_WELL_SEC", 0.0):  # it ran well: from the start again
            self.fail()
        self.assertEqual(waits[-1], 0.05)
        self.assertEqual(self.most, 1)

    def test_what_is_sent_while_it_waits_is_done_after(self):
        self.slow(0.4)
        old = self.svc.pipes["office"]
        self.fail()
        self.mic.push(BLOCK)  # said meanwhile: not heard late
        heard = len(self.heard)
        self.svc.config.update({"voice": {"submit_word": "send it"}})
        self.svc.sync_pipelines()
        self.assertTrue(self.svc.voice_command({"cmd": "listen"}))
        old.cmds.put({"cmd": "wake", "on": False})  # by something that still holds the old pipeline
        self.assertTrue(self.waiting())
        self.assertTrue(self.runs())
        new = self.svc.pipes["office"]
        self.assertTrue(until(lambda: new.wake_on is False))
        self.assertTrue(new.listening)
        self.assertEqual(new.args.submit_word, "send it")
        self.assertEqual(len(self.heard), heard)
        self.svc.set_mute(True)
        self.assertTrue(until(lambda: new.muted and not self.mic.want_input))

    def test_the_mute_switched_on_while_it_waits_holds(self):
        self.fail()
        self.svc.config.update({"muted": True})
        self.svc.set_mute(True)
        self.assertTrue(self.runs())
        time.sleep(0.15)
        self.assertTrue(self.svc.pipes["office"].muted)
        self.assertFalse(self.mic.want_input)

    def test_muted_while_it_waits_it_stays_off_until_unmuted(self):
        self.slow()
        self.fail()
        thread = self.svc.pipe_threads["office"]
        self.svc.enroll("Al")
        self.enable(False)
        thread.join(2)
        self.assertFalse(thread.is_alive(), "the wait ends at once")
        self.assertEqual((self.svc.pipes, self.svc.pipe_failures, self.svc.ep_voice), ({}, {}, {}))
        self.assertEqual(self.svc.enrollment["state"], "failed", "else no other could start")
        self.assertEqual(self.office()["detail"], "muted")
        self.enable(True)
        self.assertTrue(self.runs())
        self.assertEqual(self.most, 1)

    def test_removed_while_it_waits(self):
        self.slow()
        self.fail()
        self.svc.config.update({"endpoints": [endpoints.new("Den", "a", "b", "private", id="den")]})
        self.svc.sync_pipelines()
        self.svc.pipe_threads["office"].join(2)
        self.assertFalse(self.svc.pipe_threads["office"].is_alive())
        self.assertEqual(list(self.svc.pipes), ["den"])

    def test_off_and_on_again_waits_for_the_old_loop(self):
        gate, entered = threading.Event(), threading.Event()

        def stuck(vi, block):
            entered.set()
            gate.wait(5)
        with mock.patch.object(pipeline.VoiceInput, "process", stuck):
            self.mic.push(BLOCK)
            self.assertTrue(entered.wait(5))
            self.enable(False)
            self.enable(True)  # while the old loop is still busy with a phrase
            time.sleep(0.1)
            self.assertEqual(self.live, 1)
            gate.set()
        self.assertTrue(self.runs())
        self.assertTrue(until(lambda: self.mic.want_input))
        self.assertEqual(self.most, 1)

    def test_a_new_pipeline_that_cant_be_made_is_tried_again(self):
        self.svc.models.vad, vad = mock.Mock(side_effect=[OSError("no model"), self.svc.models.vad()]), self.svc.models.vad
        self.fail()
        self.assertTrue(until(lambda: self.svc.models.vad.call_count == 2 and not self.waiting()))
        self.svc.models.vad = vad
        self.assertTrue(self.runs())

    def test_a_phones_continuous_listening_is_on_again(self):
        self.svc.config.update({"endpoints": [endpoints.normalise({"id": "phone", "name": "Phone", "kind": "web"})]})
        self.svc.sync_pipelines()
        self.svc.audio.mics.clear()
        self.svc.browser("phone").continuous = True
        self.assertTrue(self.svc._make_pipe(self.svc.endpoint("phone")).wake_on)


class Speech(unittest.TestCase):
    """The same for speech: a playback error, expected or not, ends that job only."""

    def test_the_speaker_plays_the_next_job_after_any_error(self):
        played = []

        class Sink:
            def write(self, arr):
                if played == [] and not self.failed.is_set():
                    self.failed.set()
                    raise RuntimeError("an error nobody expected")
                played.append(arr.size)

            def drain(self, sec): pass
            def cut(self): pass
            def idle(self): pass
            failed = threading.Event()
        t = tts.TTS(None, SimpleNamespace(out_sink=lambda name: Sink(), primary_output=lambda: "Speaker"))
        threading.Thread(target=t._write_loop, daemon=True).start()
        jobs = [tts.Job(text, "bm_george", 1.0, False, "Speaker") for text in ("a", "b")]
        with self.assertLogs("dispatch.tts", "ERROR"):
            for job in jobs:
                t.audio_q.put(("audio", job, np.ones(480, np.float32)))
                t.audio_q.put(("end", job, None))
            self.assertTrue(all(job.done.wait(5) for job in jobs))
        self.assertIsInstance(jobs[0].error, RuntimeError)
        self.assertIsNone(jobs[1].error)
        self.assertTrue(played)


if __name__ == "__main__":
    unittest.main()
