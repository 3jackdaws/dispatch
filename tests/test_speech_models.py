"""The speech models: the choice of the one that listens and the backup (dispatch/speech_models.py), loading and switching them
(voice/speech.py), the audio kept for a second opinion (voice/kept_audio.py), an agent asking for one (Service.second_opinion,
`dispatch heard --second`), and the page's words. Every model is a fake that says who it is: nothing is loaded, downloaded or
played, and no microphone is opened. The pipeline is test_wake_window's. Run with `make test`.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dispatch import heard, prompt_meta, schedule, speech_models, status, transcripts  # noqa: E402
from dispatch.config import Config  # noqa: E402
from dispatch.notes_viewer import desk  # noqa: E402
from dispatch.voice import pipeline, speech  # noqa: E402
from dispatch.voice.dictation import Dictation  # noqa: E402
from dispatch.voice.kept_audio import Gone, KeptAudio  # noqa: E402
from dispatch.voice.loading import LoadProgress  # noqa: E402
from dispatch.voice.speech import Speech  # noqa: E402
from dispatch.web import create_app  # noqa: E402
from test_endpoints import api_service  # noqa: E402
from test_wake_window import FakeAsr, FakeTarget, Speech as Said, TaggedTarget, hear, make_vi  # noqa: E402

NODE = shutil.which("node")
CANARY, PARAKEET, NANO = (speech_models.MODELS[m] for m in ("canary", "parakeet", "cohere-nano"))
CLIP = np.ones(16000, np.float32)


def until(what, sec=5):
    end = time.monotonic() + sec
    while not what():
        if time.monotonic() > end:
            raise AssertionError("it never happened")
        time.sleep(0.005)


class FakeModels:
    """The models' own parts for Speech: loads, downloads and memory, with what was done in order (log)."""

    def __init__(self, on_disk=("canary", "parakeet", "cohere-nano"), broken=(), free=80.0):
        self.on_disk, self.broken, self.free, self.log = set(on_disk), set(broken), free, []
        self.gates, self.live, self.threads = {}, set(), {}
        self.says = {}

    def load(self, model, stage):
        stage("model")
        self.log.append(f"load {model.id}")
        if model.id in self.gates:
            self.gates[model.id].wait(5)
        if model.id in self.broken:
            raise RuntimeError(f"no {model.id} today\nand a long trace")
        fakes, home = self, threading.get_ident()
        self.live.add(model.id)

        class Model:
            def transcribe(self, audio):
                assert threading.get_ident() == home, "called on another thread than the one that loaded it"
                fakes.threads[model.id] = home
                text = fakes.says.get(model.id, f"{model.id} heard {len(audio)}")
                if isinstance(text, Exception):
                    raise text
                return text if model.id == "canary" else {"text": text, "mean_confidence": 0.9, "min_confidence": 0.5}

            def __del__(self):
                fakes.live.discard(model.id)
                fakes.log.append(f"drop {model.id}")
        return Model()

    def download(self, model):
        self.log.append(f"download {model.id}")
        if model.id in self.gates:
            self.gates[model.id].wait(5)
        if f"{model.id} download" in self.broken:
            raise OSError("no network")
        self.on_disk.add(model.id)

    def speech(self, settings=None, **more):
        self.saved = []
        return Speech(settings, save=self.saved.append, load=self.load, download=self.download,
                      downloaded=lambda m: m.id in self.on_disk, free_gb=lambda: self.free, **more)


def settled(s):
    until(lambda: not s.changing.locked())


def state(s, mid):
    return next(m for m in s.info()["models"] if m["id"] == mid)


class Choice(unittest.TestCase):
    def test_the_defaults_are_canary_with_parakeet_behind_it(self):
        self.assertEqual(speech_models.SETTINGS, {"main": "canary", "backup": "parakeet", "keep_minutes": 15})
        with tempfile.TemporaryDirectory() as d:  # and a config from before there was a choice has them
            path = os.path.join(d, "config.json")
            with open(path, "w") as f:
                json.dump({"voice": {"submit_word": "send"}}, f)
            self.assertEqual(Config(path).get()["speech"], speech_models.SETTINGS)

    def test_a_choice_that_cant_be_used_becomes_one_that_can(self):
        for given, used in (({}, ("canary", "parakeet")), ({"main": "whisper", "backup": 3}, ("canary", "parakeet")),
                            ({"main": "parakeet"}, ("parakeet", "")), ({"main": "canary", "backup": "canary"}, ("canary", "")),
                            ({"main": "cohere-nano", "backup": ""}, ("cohere-nano", "")), (None, ("canary", "parakeet"))):
            self.assertEqual(speech_models.clean(given), dict(zip(("main", "backup"), used)), given)

    def test_changes(self):
        now = {"main": "canary", "backup": "parakeet"}
        self.assertEqual(speech_models.change(now, {"main": "cohere-nano"}), {"main": "cohere-nano", "backup": "parakeet"})
        self.assertEqual(speech_models.change(now, {"main": "parakeet"}), {"main": "parakeet", "backup": "canary"})  # swapped
        self.assertEqual(speech_models.change(now, {"backup": None}), {"main": "canary", "backup": ""})
        for bad in ({"main": ""}, {"main": "whisper"}, {"backup": "canary"}, {"main": "parakeet", "backup": "parakeet"}, {"main": 1}):
            with self.assertRaises(ValueError, msg=bad):
                speech_models.change(now, bad)

    def test_what_is_weaker_is_said(self):
        self.assertEqual(speech_models.cautions("canary", "parakeet", 15), [])
        self.assertIn("untested with Cohere Nano", speech_models.cautions("cohere-nano", "parakeet", 15)[0])
        self.assertIn("rather than the number", speech_models.cautions("canary", "cohere-nano", 15)[0])
        self.assertIn("No backup", speech_models.cautions("canary", "", 15)[0])
        self.assertIn("No audio is kept", speech_models.cautions("canary", "parakeet", 0)[0])

    def test_names_of_records_new_and_old(self):
        old = {"text": "a", "check": {"text": "a", "model": PARAKEET.repo}}
        new = {"text": "a", "model": NANO.repo, "check": {"text": "b", "model": CANARY.repo}}
        self.assertEqual(speech_models.names([old]), {"main": "Canary", "second": "Parakeet"})
        self.assertEqual(speech_models.names([new, {"text": ""}]), {"main": "Cohere Nano", "second": "Canary"})
        self.assertEqual(speech_models.names([old, new]), {"main": "Canary, Cohere Nano", "second": "Parakeet, Canary"})
        self.assertEqual(speech_models.names([{"text": "a", "model": "x/some-model"}]), {"main": "some-model", "second": None})


class Listening(unittest.TestCase):
    """The main model, and switching it."""

    def start(self, fakes=None, **more):
        self.f = fakes or FakeModels()
        s = self.f.speech(**more)
        s.start()
        return s

    def test_only_the_main_model_is_loaded(self):
        s = self.start()
        self.assertEqual(self.f.log, ["load canary"])
        self.assertEqual(s.transcribe(CLIP), ("canary heard 16000", CANARY.repo))
        self.assertEqual((state(s, "canary")["state"], state(s, "canary")["role"]), ("ready", "main"))
        self.assertEqual((state(s, "parakeet")["state"], state(s, "parakeet")["role"]), ("downloaded", "backup"))

    def test_the_new_one_is_loaded_beside_the_old_which_goes_on_listening(self):
        s = self.start()
        gate = self.f.gates["cohere-nano"] = threading.Event()
        s.choose({"main": "cohere-nano"})
        until(lambda: "load cohere-nano" in self.f.log)
        self.assertEqual(state(s, "cohere-nano")["state"], "loading")
        self.assertEqual(s.transcribe(CLIP)[1], CANARY.repo)
        self.assertEqual(self.f.saved, [])  # a restart now would still use the old one
        with self.assertRaisesRegex(RuntimeError, "still loading"):
            s.choose({"main": "parakeet"})
        gate.set()
        settled(s)
        self.assertEqual(s.transcribe(CLIP), ("cohere-nano heard 16000", NANO.repo))
        self.assertEqual(self.f.log, ["load canary", "load cohere-nano", "drop canary"])
        self.assertEqual(self.f.saved, [{"main": "cohere-nano", "backup": "parakeet"}])

    def test_it_waits_until_nobody_is_talking(self):
        talking = [True]
        s = self.start(quiet=lambda: not talking[0])
        s.choose({"main": "cohere-nano"})
        time.sleep(0.15)
        self.assertEqual((self.f.log, s.main_model.id), (["load canary"], "canary"))
        talking[0] = False
        settled(s)
        self.assertEqual(s.main_model.id, "cohere-nano")

    def test_transcriptions_under_way_while_it_switches_all_answer(self):
        s, got, stop = self.start(), [], threading.Event()

        def talk():
            while not stop.is_set():
                got.append(s.transcribe(CLIP)[1])
        threads = [threading.Thread(target=talk) for _ in range(3)]
        for t in threads:
            t.start()
        for mid in ("cohere-nano", "parakeet", "canary"):
            s.choose({"main": mid})
            settled(s)
            n = len(got)
            until(lambda: len(got) > n + 5)
        stop.set()
        for t in threads:
            t.join(5)
            self.assertFalse(t.is_alive())
        self.assertEqual(set(got), {CANARY.repo, NANO.repo, PARAKEET.repo})
        self.assertEqual(self.f.live, {"canary"})

    def test_one_that_fails_leaves_the_old_one_listening_and_says_why(self):
        s = self.start(FakeModels(broken={"cohere-nano"}))
        with self.assertLogs("dispatch.speech", "ERROR"):
            s.choose({"main": "cohere-nano"})
            settled(s)
        self.assertEqual(s.transcribe(CLIP)[1], CANARY.repo)
        self.assertEqual(self.f.saved, [])
        info = s.info()
        self.assertEqual(info["note"], "Cohere Transcribe 2 Nano could not be used (no cohere-nano today). NVIDIA Canary-Qwen 2.5B is still listening.")
        self.assertEqual((state(s, "cohere-nano")["state"], state(s, "cohere-nano")["why"]), ("failed", "no cohere-nano today"))
        self.assertEqual((info["main"], info["backup"]), ("canary", "parakeet"))
        self.f.broken.clear()  # and it can be tried again
        s.choose({"main": "cohere-nano"})
        settled(s)
        self.assertEqual((s.main_model.id, s.info()["note"], state(s, "cohere-nano")["state"]), ("cohere-nano", "", "ready"))

    def test_downloaded_only_when_chosen(self):
        s = self.start(FakeModels(on_disk={"canary", "parakeet"}))
        self.assertEqual((state(s, "cohere-nano")["state"], self.f.log), ("not downloaded", ["load canary"]))
        gate = self.f.gates["cohere-nano"] = threading.Event()
        s.choose({"main": "cohere-nano"})
        until(lambda: state(s, "cohere-nano")["state"] == "downloading")
        self.assertIsNotNone(state(s, "cohere-nano")["progress"])
        gate.set()
        settled(s)
        self.assertEqual(self.f.log[:3], ["load canary", "download cohere-nano", "load cohere-nano"])

    def test_a_download_that_fails(self):
        s = self.start(FakeModels(on_disk={"canary", "parakeet"}, broken={"cohere-nano download"}))
        with self.assertLogs("dispatch.speech", "ERROR"):
            s.choose({"main": "cohere-nano"})
            settled(s)
        self.assertIn("no network", s.info()["note"])
        self.assertEqual(s.main_model.id, "canary")

    def test_without_the_memory_for_both_the_old_one_goes_first(self):
        s = self.start(FakeModels(free=3.0))
        with self.assertLogs("dispatch.speech", "WARNING"):
            s.choose({"main": "cohere-nano"})
            settled(s)
        self.assertEqual(self.f.log, ["load canary", "drop canary", "load cohere-nano"])
        self.f.broken.add("parakeet")  # and it comes back when the new one fails
        with self.assertLogs("dispatch.speech", "WARNING"):
            s.choose({"main": "parakeet"})
            settled(s)
        self.assertEqual(s.transcribe(CLIP)[1], NANO.repo)
        self.assertIn("still listening", s.info()["note"])

    def test_nor_while_somebody_talks_all_the_time(self):
        talking = [False]
        s = self.start(FakeModels(free=3.0), quiet=lambda: not talking[0])
        talking[0] = True
        with mock.patch.multiple(speech, SWITCH_QUIET_SEC=0.02, TIGHT_QUIET_SEC=0.02), self.assertLogs("dispatch.speech", "WARNING"):
            s.choose({"main": "cohere-nano"})
            settled(s)
        self.assertIn("somebody was talking", s.info()["note"])
        self.assertEqual(self.f.live, {"canary"})

    def test_a_chosen_model_that_doesnt_load_at_the_start(self):
        with self.assertLogs("dispatch.speech", "ERROR"):
            s = self.start(FakeModels(broken={"cohere-nano"}), settings={"main": "cohere-nano", "backup": "canary"})
        info = s.info()
        self.assertEqual((info["main"], info["backup"], info["wanted"]["main"]), ("canary", "", "cohere-nano"))
        self.assertIn("Cohere Transcribe 2 Nano did not load (no cohere-nano today). NVIDIA Canary-Qwen 2.5B is listening instead.", info["note"])
        self.assertEqual(self.f.saved, [])  # the choice stays: a restart tries it again
        self.f.broken.clear()
        s.choose({"main": "cohere-nano"})
        settled(s)
        self.assertEqual(s.main_model.id, "cohere-nano")

    def test_none_at_all(self):
        with self.assertLogs("dispatch.speech", "ERROR"), self.assertRaisesRegex(RuntimeError, "no canary today"):
            self.start(FakeModels(on_disk={"canary"}, broken={"canary"}))
        self.assertEqual(self.f.log, ["load canary"])  # and nothing was downloaded in its place
        s = self.f.speech()
        with self.assertRaisesRegex(RuntimeError, "no speech model is loaded"):
            s.transcribe(CLIP)
        with self.assertRaisesRegex(RuntimeError, "still loading"):
            s.choose({"main": "parakeet"})

    def test_a_models_error_reaches_its_caller_and_the_model_goes_on(self):
        s = self.start()
        self.f.says["canary"] = ValueError("a bad clip")
        with self.assertRaisesRegex(ValueError, "a bad clip"):
            s.transcribe(CLIP)
        del self.f.says["canary"]
        self.assertEqual(s.transcribe(CLIP)[0], "canary heard 16000")


class Second(unittest.TestCase):
    """The backup, when an agent asks."""

    def setUp(self):
        self.f = FakeModels()
        self.s = self.f.speech()
        self.s.start()
        self.s.audio.keep("office", "aaa111", [("p1", CLIP), ("p2", CLIP[:8000])])

    def test_it_loads_on_the_first_request_and_hears_every_phrase(self):
        model, found = self.s.second("aaa111")
        self.assertEqual((model.id, [(p, h["text"]) for p, h in found]),
                         ("parakeet", [("p1", "parakeet heard 16000"), ("p2", "parakeet heard 8000")]))
        self.s.second("aaa111")
        self.assertEqual(self.f.log, ["load canary", "load parakeet"])  # once
        self.assertEqual(state(self.s, "parakeet")["state"], "ready")

    def test_it_goes_after_idle_minutes_and_comes_back(self):
        with mock.patch.object(speech, "BACKUP_IDLE_SEC", 0.05):
            self.s.second("aaa111")
            until(lambda: self.f.log[-1] == "drop parakeet")
            self.assertEqual(state(self.s, "parakeet")["state"], "downloaded")
            self.s.second("aaa111")
        self.assertEqual(self.f.log.count("load parakeet"), 2)
        self.assertIn("canary", self.f.live)

    def test_requests_take_turns_and_wait_for_quiet_but_not_for_ever(self):
        talking = [True]
        self.s.quiet = lambda: not talking[0]
        got = []
        threads = [threading.Thread(target=lambda: got.append(self.s.second("aaa111"))) for _ in range(3)]
        for t in threads:
            t.start()
        time.sleep(0.1)
        self.assertEqual((got, self.f.log), ([], ["load canary"]))
        self.assertEqual(self.s.transcribe(CLIP)[1], CANARY.repo)  # the main model isn't held up
        talking[0] = False
        for t in threads:
            t.join(5)
        self.assertEqual((len(got), self.f.log.count("load parakeet")), (3, 1))
        talking[0] = True
        with mock.patch.object(speech, "QUIET_SEC", 0.05):
            self.assertEqual(len(self.s.second("aaa111")[1]), 2)

    def test_why_there_is_none(self):
        with self.assertRaisesRegex(Gone, "restarted since"):
            self.s.second("bbb222")
        self.s.choose({"backup": ""})
        settled(self.s)
        with self.assertRaisesRegex(RuntimeError, "no backup speech model is chosen"):
            self.s.second("aaa111")
        self.s.choose({"backup": "cohere-nano"})
        settled(self.s)
        self.f.broken.add("cohere-nano")
        with self.assertLogs("dispatch.speech", "WARNING"), self.assertRaisesRegex(RuntimeError, "no cohere-nano today"):
            self.s.second("aaa111")
        self.f.broken.clear()
        self.f.free = 1.0
        with self.assertLogs("dispatch.speech", "WARNING"), self.assertRaisesRegex(RuntimeError, "not enough free memory"):
            self.s.second("aaa111")

    def test_another_backup_takes_the_place_of_the_loaded_one(self):
        self.s.second("aaa111")
        self.s.choose({"backup": "cohere-nano"})
        settled(self.s)
        self.assertEqual(self.s.second("aaa111")[0].id, "cohere-nano")
        self.assertEqual(self.f.live, {"canary", "cohere-nano"})

    def test_a_backup_that_isnt_there_is_downloaded_when_chosen_and_a_request_doesnt_wait_for_that(self):
        self.f.on_disk.discard("cohere-nano")
        gate = self.f.gates["cohere-nano"] = threading.Event()
        self.s.choose({"backup": "cohere-nano"})
        until(lambda: state(self.s, "cohere-nano")["state"] == "downloading")
        settled(self.s)
        with self.assertRaisesRegex(RuntimeError, "still downloading"):
            self.s.second("aaa111")
        gate.set()
        until(lambda: state(self.s, "cohere-nano")["state"] == "downloaded")
        self.assertNotIn("load cohere-nano", self.f.log)  # not before somebody asks

    def test_a_new_main_model_gets_the_backups_memory_first(self):
        self.s.second("aaa111")
        real = self.s._free_gb
        self.s._free_gb = lambda: 80.0 if self.s.backup is None else 3.0
        self.s.choose({"main": "cohere-nano"})
        settled(self.s)
        self.s._free_gb = real
        self.assertEqual(self.f.log, ["load canary", "load parakeet", "drop parakeet", "load cohere-nano", "drop canary"])

    def test_muted_while_it_waits_its_turn(self):
        talking = [True]
        self.s.quiet = lambda: not talking[0]
        errors = []

        def ask():
            try:
                self.s.second("aaa111")
            except RuntimeError as e:
                errors.append(str(e))
        t = threading.Thread(target=ask)
        with self.assertLogs("dispatch.speech", "WARNING"):
            t.start()
            time.sleep(0.05)
            self.s.audio.clear("the microphone was muted")
            talking[0] = False
            t.join(5)
        self.assertEqual(errors, ["the microphone was muted"])


class Kept(unittest.TestCase):
    """The audio of the latest prompts."""

    def setUp(self):
        self.now = 0.0
        self.k = KeptAudio(15, clock=lambda: self.now, prompts=3, max_bytes=4 * CLIP.nbytes)

    def why(self, hid):
        return self.k.missing(hid)

    def test_it_expires(self):
        self.assertTrue(self.k.keep("office", "a", [("p", CLIP)]))
        self.now = 15 * 60 - 1
        self.assertIsNone(self.why("a"))
        self.now += 1
        self.assertEqual(self.why("a"), "its audio has expired (kept for 15 minutes)")
        self.assertEqual(self.k.usage(), {"prompts": 0, "bytes": 0})

    def test_it_goes_by_itself_with_nobody_asking(self):
        k = KeptAudio(0.001)  # 60 ms
        k.keep("office", "a", [("p", CLIP)])
        until(lambda: not k.kept)

    def test_so_many_prompts_an_endpoint(self):
        for hid in "abcd":
            self.k.keep("office", hid, [("p", CLIP[:100])])
        self.k.keep("kitchen", "k", [("p", CLIP[:100])])
        self.assertIn("only the last 3 prompts", self.why("a"))
        self.assertEqual([self.why(h) for h in "bcdk"], [None] * 4)

    def test_so_much_over_all_of_them(self):
        for i, hid in enumerate("abcde"):
            self.k.keep(f"room {i}", hid, [("p", CLIP)])
        self.assertIn("newer prompts", self.why("a"))
        self.assertIsNone(self.why("b"))
        self.assertFalse(self.k.keep("office", "long", [("p", CLIP)] * 5))
        self.assertIn("too long", self.why("long"))
        self.assertIsNone(self.why("b"))  # the others stay

    def test_off_and_shorter(self):
        self.k.keep("office", "a", [("p", CLIP)])
        self.k.set_minutes(5)
        self.now = 5 * 60
        self.assertIn("expired", self.why("a"))
        self.k.keep("office", "b", [("p", CLIP)])
        self.k.set_minutes(0)
        self.assertIn("switched off", self.why("b"))
        self.assertFalse(self.k.keep("office", "c", [("p", CLIP)]))
        self.assertIn("off", self.why("c"))

    def test_muting_one_room_leaves_the_others(self):
        self.k.keep("office", "a", [("p", CLIP)])
        self.k.keep("kitchen", "b", [("p", CLIP)])
        self.k.clear("the microphone was muted", "office")
        self.assertEqual((self.why("a"), self.why("b")), ("the microphone was muted", None))


class NamedAsr(FakeAsr):
    """test_wake_window's transcriber, as the shared Models are: it says which model wrote the text."""
    repo = CANARY.repo

    def hear(self, audio):
        return self.transcribe(audio), self.repo


class Prompts(unittest.TestCase):
    """What the pipeline keeps of a prompt, and what the agent is told."""

    def setUp(self):
        self.make(TaggedTarget())

    def make(self, target, minutes=15):
        self.records, self.entered = [], []
        self.k = KeptAudio(minutes)
        vi = self.vi = make_vi()
        vi.asr, vi.keep, vi.false_wake_rules = NamedAsr(), self.records.append, True
        vi.endpoint, vi.kept_audio, vi.can_ask = "kitchen", self.k, lambda: True
        vi.target = target
        target.enter = lambda: self.entered.append(target.text)
        vi.dictation = Dictation(target)

    def say(self, *phrases):
        for text in phrases:
            hear(self.vi, Said.blocks(text) + Said.silence())

    def meta(self):
        return prompt_meta.split(self.entered[-1])[1]

    def said(self, hid):
        """The words in the audio kept for a prompt, a phrase each."""
        return [FakeAsr().transcribe(audio) for _, audio in self.k.get(hid)]

    def test_the_prompts_audio_is_kept_from_the_wake_word_to_the_submit_word(self):
        self.say("Computer turn off", "the lights", "submit")
        meta = self.meta()
        self.assertTrue(meta["ask"])
        self.assertEqual(self.said(meta["heard"]), ["Computer turn off", "the lights", "submit"])
        self.assertEqual([r["phrase"] for r in self.records], [p for p, _ in self.k.get(meta["heard"])])
        self.assertEqual({r["model"] for r in self.records}, {CANARY.repo})
        self.assertFalse([r for r in self.records if "clip" in r or "check" in r])
        json.dumps(self.records)  # nothing of the audio in them

    def test_only_what_the_prompt_is_made_of(self):
        self.say("Computer one two", "scratch that", "three four submit")
        self.assertEqual(self.said(self.meta()["heard"]), ["three four submit"])
        self.say("Computer five", "cancel")
        self.vi.target.text = ""
        self.say("Computer six submit")
        self.assertEqual(self.said(self.meta()["heard"]), ["Computer six submit"])
        self.assertEqual(self.k.usage()["prompts"], 2)

    def test_the_end_of_a_held_prompt_is_in_it_and_on_its_record(self):
        self.vi.command({"cmd": "hold-down"})
        hear(self.vi, Said.blocks("lights off now"))
        self.vi.command({"cmd": "hold-up"})  # let go with no pause after the last word
        self.assertEqual(self.said(self.meta()["heard"]), ["lights off now"])
        self.assertEqual((self.records[-1]["outcome"], self.records[-1]["text"], self.records[-1]["prompt"]),
                         ("sent", "lights off now", "lights off now"))

    def test_nothing_is_kept_of_what_doesnt_go_to_an_agent(self):
        self.make(FakeTarget())
        self.say("Computer some words submit")
        self.assertEqual((self.entered, self.k.usage()["prompts"]), (["some words"], 0))
        self.make(TaggedTarget())
        self.say("people are talking about the news")
        self.assertEqual((self.vi.clips, self.k.usage()["prompts"]), ((), 0))

    def test_off_nothing_is_even_held(self):
        self.make(TaggedTarget(), minutes=0)
        self.say("Computer turn off the lights")
        self.assertEqual(self.vi.clips, [])
        self.say("submit")
        self.assertNotIn("ask", self.meta())
        self.assertRegex(self.entered[0], r"\[heard [0-9a-f]{6}: unchecked\]$")

    def test_without_a_backup_it_isnt_offered(self):
        self.vi.can_ask = lambda: False
        self.say("Computer turn off the lights submit")
        self.assertNotIn("ask", self.meta())

    def test_muted_or_switched_off_it_is_gone(self):
        for cmd, why in (({"cmd": "mute", "on": True}, "muted"), ({"cmd": "settings", "voice": {"enabled": False}}, "switched off")):
            self.make(TaggedTarget())
            self.vi.muted, self.vi.enabled, self.vi.sounds, self.vi.gate = False, True, {}, None
            self.say("Computer one submit", "Computer two")
            hid = self.meta()["heard"]
            with mock.patch.object(self.vi.target, "app", mock.Mock(), create=True):
                self.vi.command(cmd)
            self.assertIn(why, self.k.missing(hid))
            self.assertEqual(self.vi.clips, [])

    def test_canarys_echo_is_left_out_only_when_canary_listens(self):
        for repo, text in ((CANARY.repo, ""), (NANO.repo, "Transcript.")):
            self.vi.asr = mock.Mock(hear=lambda audio, repo=repo: ("Transcript.", repo))
            self.assertEqual(self.vi.heard_in(CLIP), text)


class HookContext(unittest.TestCase):
    def test_what_claude_reads(self):
        for tag, line in (
                ("[heard 4c26f5: unchecked, second opinion on request]",
                 "Dispatch: from Office · heard 4c26f5 · unchecked · second opinion: dispatch heard 4c26f5 --second"),
                ("[heard 4c26f5: unchecked, check: wake word missing, may be Dispatch's own voice, second opinion on request]",
                 "Dispatch: from Office · heard 4c26f5 · unchecked · check: wake word missing, may be Dispatch's own voice · second opinion: dispatch heard 4c26f5 --second"),
                ("[heard 4c26f5: unchecked, check: wake word missing]", "Dispatch: from Office · heard 4c26f5 · unchecked · check: wake word missing")):
            words, meta = prompt_meta.split(f"[from Office] lights off {tag}")
            self.assertEqual((words, prompt_meta.context(meta)), ("lights off", line))
            self.assertEqual(prompt_meta.parse(line), meta)
            self.assertNotIn("agree", line)


class Asking(unittest.TestCase):
    """`dispatch heard <id> --second`, from the command to the record."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.svc = svc = api_service()
        self.f = FakeModels()
        svc.speech = self.f.speech(quiet=svc.quiet)
        svc.speech.start()
        svc.history = transcripts.History(folder.name)
        self.client = TestClient(create_app(svc), base_url="http://127.0.0.1", client=("127.0.0.1", 5000))
        now = time.time()
        for i, (text, extra) in enumerate((("Computer unlock the front", {"wake": "Computer", "outcome": "dictated", "phrase": "p1"}),
                                           ("door submit", {"outcome": "sent", "phrase": "p2", "heard": "abc123", "prompt": "unlock the front door"}))):
            svc.history.add("office", "Office", {"ts": now + i, "text": text, "wake": "", "action": "agent:~/notes", "reason": "",
                                                 "prompt": "", "model": CANARY.repo, **extra})
        svc.speech.audio.keep("office", "abc123", [("p1", CLIP), ("p2", CLIP)])
        self.f.says["parakeet"] = "thanks for watching"

    def cli(self, *args):
        def call(method, path, body=None, timeout=10):
            r = self.client.request(method, path, json=body)
            return r.status_code, r.json()
        out = io.StringIO()
        with mock.patch.object(heard, "call", call), redirect_stdout(out):
            heard.cli(list(args))
        return out.getvalue()

    def test_plain_heard_is_quick_and_says_one_can_be_had(self):
        out = self.cli("abc123")
        self.assertIn("unchecked  (one model heard it)", out)
        self.assertIn("  Canary:   Computer unlock the front door submit", out)
        self.assertIn("second opinion: none yet. Parakeet can hear the audio too: dispatch heard abc123 --second", out)
        self.assertEqual(self.f.log, ["load canary"])

    def test_a_second_opinion_is_shown_and_kept_on_the_records(self):
        out = self.cli("abc123", "--second")
        self.assertRegex(out, r"\d+% agree  \(2 of 2 phrases checked\)")
        self.assertIn("  Parakeet: thanks for watching thanks for watching", out)
        self.assertNotIn("second opinion:", out)
        self.assertIn({"event": "history", "endpoint": "office", "check": None}, self.svc.published)  # the tab reloads
        [g] = self.svc.history.query(grouped=True)["transcripts"]
        self.assertEqual((g["by"], [p["check"]["model"] for p in g["parts"]]), ({"main": "Canary", "second": "Parakeet"}, [PARAKEET.repo] * 2))
        self.assertTrue(g["parts"][0]["check"]["alignment"])
        self.assertEqual(self.cli("abc123").splitlines()[1:], out.splitlines()[1:])  # and plain heard has it from now on

    def test_asked_again_it_is_the_same_one_even_when_the_audio_is_gone(self):
        self.cli("abc123", "--second")
        self.svc.speech.audio.clear("the microphone was muted")
        self.f.says["parakeet"] = "something else"
        self.assertIn("note:     asked for before", self.cli("abc123", "--second"))
        self.svc.speech.choose({"backup": "cohere-nano"})
        settled(self.svc.speech)
        out = self.cli("abc123", "--second")
        self.assertIn("from before; no new one: the microphone was muted", out)
        self.assertIn("Parakeet: thanks for watching", out)

    def test_another_backup_gives_its_own(self):
        self.cli("abc123", "--second")
        self.svc.speech.choose({"backup": "cohere-nano"})
        settled(self.svc.speech)
        self.f.says["cohere-nano"] = "Computer unlock the front"
        self.assertIn("  Canary:      Computer", out := self.cli("abc123", "--second"))
        self.assertIn("  Cohere Nano: Computer unlock the front", out)

    def test_clear_answers_when_there_is_none(self):
        self.svc.set_mute(True)
        self.assertIn("second opinion: can't be had: the microphone was muted", self.cli("abc123"))
        with self.assertRaisesRegex(SystemExit, "no second opinion: the microphone was muted"):
            self.cli("abc123", "--second")
        with self.assertRaisesRegex(SystemExit, "no prompt with id 000000"):
            self.cli("000000", "--second")
        self.assertEqual(self.f.log, ["load canary"])  # nothing was loaded for them

    def test_only_from_this_mac(self):
        path = "/v1/transcripts/heard/abc123/second"
        for client in (TestClient(create_app(self.svc), base_url="http://127.0.0.1", client=("192.168.1.9", 5000)),
                       TestClient(create_app(self.svc), base_url="http://evil.example", client=("127.0.0.1", 5000))):
            self.assertEqual(client.post(path, json={}).status_code, 403)
        self.assertEqual(self.client.post(path, json={}, headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertFalse(desk.allowed("POST", path))  # nor through the companion site, so not from the phone
        self.assertEqual(self.f.log, ["load canary"])

    def test_the_settings_routes(self):
        self.assertTrue(desk.allowed("POST", "/v1/speech-models"))
        post = lambda body: self.client.post("/v1/speech-models", json=body)  # noqa: E731
        self.assertEqual(post({"keep_minutes": 0}).json()["keep_minutes"], 0)
        self.assertIn("switched off", self.svc.speech.audio.missing("abc123"))
        self.assertEqual([post(b).status_code for b in ({}, [], {"main": "whisper"}, {"keep_minutes": 7}, {"keep_minutes": False}, {"x": 1})], [400] * 6)
        self.assertEqual(post({"main": "cohere-nano"}).status_code, 200)
        settled(self.svc.speech)
        got = self.client.get("/v1/speech-models").json()
        self.assertEqual((got["main"], got["main_name"], got["backup"]), ("cohere-nano", NANO.name, "parakeet"))

    def test_the_status_tab(self):
        rows = {i["name"]: i for i in status.speech_checks(self.svc.speech)}
        self.assertEqual(rows["NVIDIA Canary-Qwen 2.5B (speech to text)"]["status"], status.OK)
        self.assertIn("when an agent asks", rows["NVIDIA Parakeet TDT 0.6B v2 (speech backup)"]["detail"])
        self.svc.speech.note = "X did not load. Y is listening instead."
        self.assertEqual(status.speech_checks(self.svc.speech)[0]["status"], status.WARN)

    def test_the_command_needs_an_id_and_waits_longer_than_the_service(self):
        with mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            self.cli("--second")
        self.assertGreater(heard.SECOND_SEC, speech.REQUEST_SEC)
        self.assertIn("timeout", schedule.call.__code__.co_varnames)


class Loading(unittest.TestCase):
    def test_the_progress_names_the_model_that_loads(self):
        with tempfile.TemporaryDirectory() as d:
            for main, word in ((None, "Canary-Qwen 2.5B"), (NANO, "Cohere Transcribe 2 Nano")):
                events = []
                p = LoadProgress(events.append, path=os.path.join(d, "voice-load.json"), main=main)
                for key in ("libraries", "nemo", "download", "model", "gpu", "warmup"):
                    p.stage(key)
                p.done()
                self.assertIn(f"loading {word}", [e["reason"] for e in events])
                self.assertTrue(any(e["reason"].startswith(f"downloading {word}") for e in events))
            self.assertEqual(sorted(os.listdir(d)), ["voice-load-cohere-nano.json", "voice-load.json"])


class CohereWords(unittest.TestCase):
    def test_tokens_become_the_texts_words(self):
        from dispatch.voice.cohere_nano import words
        times = [{"text": "Turn", "timestamp": (0.0, 0.2)}, {"text": "off,", "timestamp": (0.3, 0.5)}]
        pieces = [(" ", 1.0), ("Tu", 0.9), ("rn", 0.4), (" off", 1.0), (",", 0.81)]
        self.assertEqual(words("Turn off,", pieces, times), [{"w": "Turn", "s": 0.0, "e": 0.2, "c": 0.6}, {"w": "off,", "s": 0.3, "e": 0.5, "c": 0.9}])
        self.assertIsNone(words("Turn off, now", pieces, times))  # a word that couldn't be timed


PAGE = r"""
global.window = {}
require(process.argv[1])
const { stateWords, detail, optionWords, nowWords } = window.speechModels
const m = { name: "Nano", state: "not downloaded", role: "", download_gb: 0.92, memory_gb: 2.6, license: "Apache 2.0", can: { main: true, timestamps: true, confidence: true, hints: "" } }
console.log(JSON.stringify([stateWords(m), optionWords(m), detail(m), stateWords({ ...m, state: "downloading", progress: 0.41 }),
  stateWords({ ...m, state: "downloaded", role: "backup" }), stateWords({ ...m, state: "ready" }), detail({ ...m, state: "ready", measured: true, memory_gb: 2.94 }),
  nowWords([{ ...m, state: "ready" }, m]), nowWords([{ ...m, state: "ready" }, { ...m, name: "Two", state: "failed" }])]))
"""


@unittest.skipUnless(NODE, "node is not installed")
class Page(unittest.TestCase):
    def test_each_state_in_words(self):
        script = os.path.join(ROOT, "dispatch", "notes_viewer", "static", "speech-models.js")
        out = subprocess.run([NODE, "-e", PAGE, script], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        can = "live text and finished phrases, word times, confidence, no vocabulary hints · Apache 2.0"
        self.assertEqual(json.loads(out.stdout), [
            "not downloaded", "Nano (downloads 920 MB)", f"920 MB to download, about 2.6 GB of memory · {can}", "downloading 41%",
            "loads when asked for", "ready", f"2.9 GB of memory · {can}", "1 loaded", "Two: failed"])


if __name__ == "__main__":
    unittest.main()
