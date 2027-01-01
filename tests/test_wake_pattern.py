"""Wake phrases as patterns (dispatch/voice/wake_pattern.py): "(hey|okay) claude", "[hey] claude", "hey * claude". What they
hear, what is refused and why, that they stay fast, and that they work where a wake phrase does: the pipeline and what is sent,
the false-wake rules, the Haiku check, Dispatch's own voice, a held key, an endpoint's own target, what is said aloud, and the
settings. The pipeline is test_wake_window's. Run with `make test`.
"""
import os
import sys
import time
import types
import unittest
from unittest import mock

from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dispatch import asks, echo, endpoints, held, hold_key, prompt_meta, rules, service  # noqa: E402
from dispatch.notes_viewer import voice_control  # noqa: E402
from dispatch.voice import wake_pattern  # noqa: E402
from dispatch.voice.dictation import Commands, Dictation  # noqa: E402
from dispatch.web import check_voice, create_app  # noqa: E402
from test_endpoints import api_service  # noqa: E402
from test_schedule import fake_service  # noqa: E402
from test_wake_window import Speech, TaggedTarget, hear, make_vi  # noqa: E402

HEY = "(hey|okay) claude"


def said(phrase, text, anywhere=True):
    """(the wake phrase as said, the rest) or None."""
    found = Commands([(phrase, "type")]).match(text, anywhere)
    return found and found[1:]


class Hears(unittest.TestCase):
    def test_one_of_several_words(self):
        for text in ("Hey Claude, lights off", "okay claude lights off", "Okay, Cloud. lights off"):  # misheard too
            self.assertEqual(said(HEY, text)[1], "lights off", text)
        for text in ("claude lights off", "hey okay lights off", "they claude lights off", "hey claudette"):
            self.assertIsNone(said(HEY, text), text)
        self.assertEqual(said("(hey|good morning) claude", "Good morning, Claude. What's new")[1], "What's new")
        self.assertEqual(said("computer|hey claude", "hey claude stop")[1], "stop")

    def test_words_that_may_be_left_out(self):
        self.assertEqual(said("[hey] computer", "Hey, computer. Stop"), ("Hey, computer", "Stop"))
        self.assertEqual(said("[hey] computer", "Computer stop"), ("Computer", "stop"))
        self.assertEqual(said("[hey|okay] computer [please]", "okay computer please stop"), ("okay computer please", "stop"))
        self.assertEqual(said("hey [[big] old] computer", "hey old computer stop")[1], "stop")

    def test_any_one_word(self):
        self.assertEqual(said("hey * claude", "Hey there, Claude, stop"), ("Hey there, Claude", "stop"))
        self.assertEqual(said("hey * claude", "hey it's claude stop"), ("hey it's claude", "stop"))
        self.assertEqual(said("hey *", "Hey Jarvis, stop"), ("Hey Jarvis", "stop"))
        for text in ("hey claude stop", "hey my old claude stop"):
            self.assertIsNone(said("hey * claude", text), text)
        self.assertEqual(said("hey [*] claude", "hey claude stop")[1], "stop")

    def test_only_at_the_start_while_dictating(self):
        self.assertEqual(said(HEY, "okay claude stop", anywhere=False), ("okay claude", "stop"))
        self.assertIsNone(said(HEY, "tell them hey claude stop", anywhere=False))

    def test_the_first_in_the_text_and_then_in_the_list_counts(self):
        c = Commands([(HEY, "home"), ("hey claude", "type"), ("computer", "ask")])
        self.assertEqual(c.match("hey claude stop")[0], "home")
        self.assertEqual(c.match("computer say hey claude")[0], "ask")

    def test_a_plain_phrase_is_as_it_was(self):
        c = Commands([("Hey, Claude!", "type")])
        self.assertEqual(c.match("so hey. clawed, run it"), ("type", "hey. clawed", "run it"))
        self.assertEqual(c.wake_words, {"hey", "claude"})
        self.assertIsNone(c.match("claude run it"))
        self.assertEqual(wake_pattern.spoken("Hey, Claude!"), ["Hey, Claude!"])

    def test_nearly_a_wake_phrase(self):
        self.assertEqual(Commands([("(hey|okay) * computer", "type")]).near_wake("oh computers are slow"), ["computers"])


class Refused(unittest.TestCase):
    def test_in_words(self):
        for phrase, why in {
                "(hey|okay claude": "never closed", "[hey claude": "never closed", "hey) claude": "closes nothing",
                "(hey|okay] claude": "never closed", "(hey|) claude": "nothing on one side", "() claude": "nothing on one side",
                "hey claude|": "nothing on one side", "(,) claude": "nothing on one side",
                "[hey]": "match nothing", "[hey] [claude]": "match nothing", "(claude|[hey])": "match nothing",
                "*": "any word at all", "* *": "any word at all", "(claude|*)": "any word at all", "[hey] *": "any word at all",
                "* claude": "start with", "[hey] * claude": "start with",
                "claude [*]": "at the end", "hey claude [* *]": "at the end",
                "comput*": "a space around", "claude(s)": "a space around", "(hey|okay)claude": "a space around", "**": "a space around",
                "(hey|okay)? claude": "“?”", "hey .* claude": "“.”", "(hé|hey) claude": "“é”", "[hey] claude=home": "“=”",
                "one two three four five six seven eight [nine]": "8 words",
                "a " + "(a|b) " * 7: "100 wordings", "[a] " * 60: "longer than 200", "!?": "no word to listen for"}.items():
            self.assertIn(why, wake_pattern.problem(phrase) or "accepted", phrase)

    def test_these_are_fine(self):
        for phrase in ("Computer", "Hey, Claude!", HEY, "[hey] claude", "hey * claude", "hey *", "computer|claude",
                       "(hey|okay) [there|big *] claude", "((hey|hi) there|okay) claude", "[the] e-mail's box"):
            self.assertIsNone(wake_pattern.problem(phrase), phrase)

    def test_the_settings_say_why_and_keep_the_rest(self):
        errors = check_voice({"wake_phrases": [{"phrase": "(hey|okay claude", "action": "type"}]})[1]
        self.assertEqual(errors, ["wake phrase '(hey|okay claude': “(” is never closed"])
        self.assertEqual(check_voice({"wake_phrases": [{"phrase": " (hey|okay)   claude", "action": "type"}]}),
                         ({"wake_phrases": [{"phrase": HEY, "action": "type"}]}, []))
        self.assertTrue(check_voice({"wake_phrases": [{"phrase": HEY}, {"phrase": "(Hey|OKAY) Claude"}]})[1])  # there twice

    def test_one_written_by_hand_is_its_words(self):
        self.assertEqual(said("computer (kitchen", "computer kitchen stop")[1], "stop")
        Commands([("*", "type"), ("(", "type")])  # nothing to listen for, and nothing breaks
        vi = make_vi()
        vi.target.app, vi.sounds, vi.enabled = types.SimpleNamespace(terminal=None), {}, True
        with self.assertLogs("dispatch.pipeline", "WARNING") as logs:
            vi.apply({"wake_phrases": [{"phrase": "computer (kitchen", "action": "type"}]})
        self.assertIn("never closed", logs.output[0])


class Fast(unittest.TestCase):
    def test_reading_and_matching_the_worst_ones(self):
        began = time.perf_counter()
        for phrase in ("[a] " * 50, "(a|b) " * 33, "(" * 200, "(" * 99 + "a" + ")" * 99, "[" * 66 + "a" + "]" * 66, "(a|(a|(a|a))) " * 14):
            wake_pattern.problem(phrase.strip())
        c = Commands([("a [a|*] [a|*] [a|*] [a|*] a", "type"), ("a * * * * * * b", "type")])
        for text in ("a " * 2000, "a" * 20000, "a " + "." * 20000, "a'" * 5000, "a" + " " * 20000 + "!"):
            c.match(text)
            c.wake_spans(text)
        self.assertLess(time.perf_counter() - began, 2)


class Everywhere(unittest.TestCase):
    def setUp(self):
        self.kept, self.entered = [], []
        vi = self.vi = make_vi()
        vi.false_wake_rules = True
        vi.keep, vi.chime, vi.heard_wake = self.kept.append, lambda name: None, lambda: None
        vi.target = TaggedTarget()
        vi.target.enter = lambda: self.entered.append(vi.target.text)
        vi.dictation = Dictation(vi.target)
        self.phrase("(hey|okay) [there] computer")

    def phrase(self, phrase, action="type"):
        self.vi.args.wake = [f"{phrase}={action}"]
        self.vi.commands = Commands([(phrase, action)])

    def hear(self, text):
        hear(self.vi, Speech.blocks(text) + Speech.silence())

    def test_the_wording_said_is_on_record_and_not_in_the_prompt(self):
        self.hear("okay there computer turn off the lights submit")
        words, meta = prompt_meta.split(self.entered[0])
        self.assertEqual((words, meta.get("check")), ("turn off the lights", None))
        self.assertEqual([(r["outcome"], r["wake"]) for r in self.kept], [("sent", "okay there computer")])

    def test_the_word_a_star_stood_for_goes_too(self):
        self.phrase("hey * computer")
        self.hear("hey big computer turn off the lights submit")
        self.assertEqual(prompt_meta.split(self.entered[0])[0], "turn off the lights")

    def test_mid_sentence_it_is_marked(self):
        self.hear("I said hey computer to the old thing submit")
        self.assertEqual(prompt_meta.split(self.entered[0])[1]["check"], "wake word mid-sentence")
        spans = Commands([("hey * computer", "type")]).wake_spans
        self.assertEqual(rules.wake_place(["Good. Hey big computer, stop"], spans), "start")

    def test_dispatchs_own_voice_does_not_wake_it(self):
        self.vi.spoken = lambda at: ["You can say okay there computer to start."]
        self.hear("can say okay there computer to start")
        self.assertFalse(self.vi.listening)
        self.assertEqual([(r["outcome"], r["reason"]) for r in self.kept], [("rejected", rules.OWN_VOICE)])

    def test_nor_with_the_word_for_a_star_misheard(self):
        self.phrase("hey * computer")
        self.vi.spoken = lambda at: ["You can say hey there computer to start it."]
        self.hear("you can say hey zebra computer to start it")
        self.assertFalse(self.vi.listening)
        self.assertEqual([r["outcome"] for r in self.kept], ["rejected"])
        self.assertEqual(echo.Match("hey zebra computer", ["nothing of the kind"]).wake(0, 3, {1}), "")
        self.assertTrue(held.Match("Office", "hey zebra computer stop it now", "hey there computer").wake(0, 3, {1}))

    def test_haiku_is_told_the_wordings(self):
        self.phrase("(hey|okay) * computer")
        self.vi.haiku, self.vi.haiku_check = mock.Mock(), "log"
        self.hear("okay big computer stop")
        self.assertEqual(self.vi.haiku.start.call_args.args[2], ["hey <any word> computer", "okay <any word> computer"])

    def test_the_wake_race_goes_by_the_wording_heard(self):
        race = self.vi.race = mock.Mock()
        race.claim.return_value = types.SimpleNamespace(lost=False)
        race.settling.return_value = False
        self.hear("okay computer stop")
        self.assertEqual(race.claim.call_args.args[2], "okay computer")


class Shared(unittest.TestCase):
    PHRASES = [{"phrase": "Input", "action": "type"}, {"phrase": HEY, "action": "agent:/tmp"}]

    def test_an_endpoints_own_target_and_what_a_hold_does(self):
        ep = endpoints.normalise({"id": "k", "permissions": endpoints.PRESETS["private"],
                                  "wake_phrases": [{"phrase": "(Hey|Okay)  claude", "action": "home"}]})
        self.assertEqual(endpoints.wake_phrases_for(ep, self.PHRASES), [{"phrase": HEY, "action": "home"}])
        ep["wake_phrases"] = None
        self.assertEqual(hold_key.actions({"voice": {"wake_phrases": self.PHRASES}}, ep)[1], "agent:/tmp")

    def test_the_api_saves_it_and_says_what_it_hears(self):
        svc = api_service()
        svc.sync_pipelines = lambda: None
        client = TestClient(create_app(svc))
        r = client.post("/v1/voice/settings", json={"voice": {"wake_phrases": self.PHRASES}})
        self.assertEqual(r.status_code, 200, r.text)
        r = client.post("/v1/endpoints", json={"name": "Den", "preset": "public", "wake_phrases": [{"phrase": HEY, "action": "home"}]})
        self.assertEqual(r.status_code, 201, r.text)
        r = client.post("/v1/voice/settings", json={"voice": {"wake_phrases": [{"phrase": "[hey]", "action": "type"}]}})
        self.assertEqual(r.status_code, 400)
        self.assertIn("everything in it is optional", r.json()["errors"][0])
        self.assertEqual(svc.config.get()["voice"]["wake_phrases"], self.PHRASES)

    def test_it_is_never_said_aloud(self):
        ask = {"kind": "permission", "worker": {"id": "1", "title": "okay claude"}}
        self.assertEqual(asks.sentence(ask, [HEY]), "A worker needs your permission.")
        self.assertEqual(asks.sentence({**ask, "worker": {"title": "claude"}}, [HEY]), "The claude worker needs your permission.")
        svc = fake_service()
        cfg = svc.config.get()
        cfg = {**cfg, "voice": {**cfg["voice"], "wake_phrases": [{"phrase": "(hey|okay) computer", "action": "home"}]}}
        svc.config.get = lambda: cfg
        e = svc.add_scheduled({"in": "1m", "label": "okay computer tea", "endpoint": "office"})
        with mock.patch.object(service.time, "sleep", lambda s: None):
            svc._scheduled({**e, "last_run": e["next_due"]}, 0)
        self.assertEqual(svc.tts.jobs[0].text, "The tea timer is done.")

    def test_a_wording_to_say(self):
        self.assertEqual([wake_pattern.example(p) for p in ("Computer", HEY, "hey [*] claude", "hey * claude")],
                         ["Computer", "hey claude", "hey claude", "hey … claude"])
        calls = {"/v1/agents": {"agents": [], "places": [{"directory": "/x", "phrase": HEY}]}}
        with mock.patch.object(voice_control, "_call", lambda method, path: (200, calls[path])):
            found = voice_control.agents(True)[1]["agents"]
        self.assertIn("hey claude", [a.get("wake") for a in found])


if __name__ == "__main__":
    unittest.main()
