"""What was heard, for the agent a spoken prompt went to: the [heard <id>: N% agree] that ends a prompt to Claude
(pipeline.heard_tail, check.Pending and prompt_agreement), the store's lookup by that id and its ignore mark
(transcripts.History.heard and ignore), the API (GET /v1/transcripts/heard, POST .../ignore) and `dispatch heard`'s text
(heard.describe). Parakeet is a fake (test_check's), and the pipeline test_wake_window's. Run with `make test`.
"""
import os
import re
import sys
import tempfile
import threading
import unittest
from unittest import mock

from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dispatch import check, heard, transcripts  # noqa: E402
from dispatch.voice import pipeline  # noqa: E402
from dispatch.voice.dictation import Dictation  # noqa: E402
from dispatch.voice.parakeet import Checker  # noqa: E402
from dispatch.web import create_app  # noqa: E402
from test_check import FakeParakeet  # noqa: E402
from test_endpoints import api_service  # noqa: E402
from test_transcripts import NOW, Clock  # noqa: E402
from test_wake_window import Speech, TaggedTarget, hear, make_vi  # noqa: E402

TAIL = re.compile(r" \[heard ([0-9a-f]{6}): (\d+)% agree\]$")


class PendingCheck(unittest.TestCase):
    def test_then_is_called_once_the_check_is_in_or_at_once_after(self):
        p, got = check.Pending("hello"), []
        p.then(got.append)
        self.assertEqual(got, [])
        p.set({"text": "hello"})
        p.then(got.append)
        self.assertEqual(got, [{"text": "hello"}, {"text": "hello"}])
        self.assertEqual(p.wait(0), {"text": "hello"})

    def test_the_prompts_agreement_is_over_its_checked_phrases(self):
        a, b, skipped = check.Pending("turn off"), check.Pending("the lights"), check.Pending("x")
        a.set({"text": "turn off"})
        b.set({"text": "the lights"})
        skipped.set({"skipped": "busy"})
        self.assertEqual(check.prompt_agreement([a, b, skipped], 0), 1.0)
        b2 = check.Pending("the lights")
        b2.set({"text": "a whole other thing"})
        self.assertLess(check.prompt_agreement([a, b2], 0), 0.5)

    def test_none_when_no_check_is_in_time(self):
        late = check.Pending("hello")
        self.assertIsNone(check.prompt_agreement([late], 0.01))
        self.assertIsNone(check.prompt_agreement([], 0.01))


class Tail(unittest.TestCase):
    """A prompt to Claude ends with Parakeet's agreement and the id of its record; nothing else does."""

    def setUp(self):
        self.kept, self.lock = [], threading.Lock()
        self.vi = make_vi()
        self.vi.keep = self.keep
        self.vi.permit = lambda action: (True, None)
        self.vi.target = TaggedTarget()
        self.vi.dictation = Dictation(self.vi.target)

    def keep(self, entry):
        with self.lock:
            self.kept.append(entry)

    def say(self, *phrases):
        for text in phrases:
            hear(self.vi, Speech.blocks(text) + Speech.silence())

    def sent(self):
        for _ in range(100):
            with self.lock:
                rows = [r for r in self.kept if r["outcome"] == "sent"]
            if rows:
                return rows[0]
            threading.Event().wait(0.02)
        self.fail("no sent record")

    def test_a_prompt_to_claude_ends_with_the_agreement_and_its_records_id(self):
        self.vi.checker = Checker(lambda: FakeParakeet("Computer turn off the lights submit"))
        self.say("Computer turn off the lights submit")
        m = TAIL.search(self.vi.target.text)
        self.assertIsNotNone(m, self.vi.target.text)
        self.assertTrue(self.vi.target.text.startswith("[from Kitchen] turn off the lights"))
        self.assertEqual(m.group(2), "100")
        r = self.sent()
        self.assertEqual(r["heard"], m.group(1))
        self.assertEqual(r["check"]["text"], "Computer turn off the lights submit")  # checked once, kept on the record
        self.assertEqual(r["prompt"], "turn off the lights")  # the tail isn't part of what was said

    def test_low_agreement_over_all_the_prompts_phrases(self):
        fake = FakeParakeet("thanks for watching")
        self.vi.checker = Checker(lambda: fake)
        self.say("Computer unlock the front door", "submit")
        self.assertLess(int(TAIL.search(self.vi.target.text).group(2)), 30)
        self.assertEqual(len(fake.calls), 2)  # both phrases, each checked once

    def test_unchecked_when_parakeet_is_too_slow_or_missing(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.vi.checker = Checker(lambda: FakeParakeet("x", gate))
        with mock.patch.object(pipeline, "CHECK_WAIT_SEC", 0.05):
            self.say("Computer turn off the lights submit")
        self.assertEqual(self.vi.target.text, "[from Kitchen] turn off the lights [heard unchecked]")
        gate.set()
        self.assertNotIn("heard", self.sent())

    def test_without_a_checker_unchecked(self):
        self.say("Computer turn off the lights submit")
        self.assertEqual(self.vi.target.text, "[from Kitchen] turn off the lights [heard unchecked]")

    def test_typing_into_an_app_gets_no_tail(self):
        vi = make_vi()
        vi.keep, vi.permit = self.keep, (lambda action: (True, None))
        vi.checker = Checker(lambda: FakeParakeet("Computer hello there submit"))
        hear(vi, Speech.blocks("Computer hello there submit") + Speech.silence())
        self.assertEqual(vi.target.text, "hello there")

    def test_a_cancelled_prompt_does_not_count_toward_the_next(self):
        self.vi.checker = Checker(lambda: FakeParakeet("thanks for watching"))
        self.say("Computer some words")
        self.say("cancel")
        self.vi.checker = Checker(lambda: FakeParakeet("Computer turn off the lights submit"))
        self.say("Computer turn off the lights submit")
        self.assertEqual(TAIL.search(self.vi.target.text).group(2), "100")


def row(ts, outcome, text, check_text=None, **extra):
    r = {"ts": ts, "outcome": outcome, "text": text, "wake": "", "action": "agent:/n", "seconds": 1.0, "reason": "",
         "prompt": "", **extra}
    if check_text is not None:
        r["check"] = check.summary(text, check_text)
    return r


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.h = transcripts.History(path=self.dir.name, clock=Clock())
        add = self.h.add
        add("kitchen", "Kitchen", row(NOW - 50, "dictated", "Computer unlock the", "thanks for", wake="Computer"))
        add("kitchen", "Kitchen", row(NOW - 48, "sent", "front door. Submit.", "watching", heard="a1b2c3",
                                      prompt="unlock the front door."))
        add("kitchen", "Kitchen", row(NOW - 20, "ignored", "the computers are fine", reason="no wake phrase"))
        add("office", "Office", row(NOW - 10, "sent", "Computer what time is it submit",
                                    "computer what time is it submit", wake="Computer", heard="0d0e0f",
                                    prompt="what time is it"))

    def test_by_id_both_texts_the_agreement_and_the_weak_sentences(self):
        [h] = self.h.heard(hid="a1b2c3")
        self.assertEqual((h["id"], h["endpoint_name"], h["outcome"]), ("a1b2c3", "Kitchen", "sent"))
        self.assertEqual(h["canary"], "Computer unlock the front door. Submit.")
        self.assertEqual(h["parakeet"], "thanks for watching")
        self.assertLess(h["agreement"], 0.3)
        self.assertEqual((h["checked"], h["parts"]), (2, 2))
        self.assertEqual(h["prompt"], "unlock the front door.")
        self.assertTrue(h["weak"])
        self.assertIsNone(h["ignored"])
        self.assertEqual(self.h.heard(hid="ffffff"), [])

    def test_the_latest_sent_prompts_by_endpoint_and_everything(self):
        self.assertEqual([h["id"] for h in self.h.heard(limit=5)], ["0d0e0f", "a1b2c3"])
        self.assertEqual([h["id"] for h in self.h.heard(endpoint="kitchen")], ["a1b2c3"])
        self.assertEqual([h["outcome"] for h in self.h.heard(endpoint="kitchen", everything=True)], ["ignored", "sent"])

    def test_what_dispatch_dropped_is_listed_with_why(self):
        add = self.h.add
        add("office", "Office", row(NOW - 8, "dictated", "my computer some music", "sun music", wake="computer"))
        add("office", "Office", row(NOW - 6, "own-voice", "the shed report is done", "the shed report is done", reason="own voice"))
        add("office", "Office", row(NOW - 5, "rejected", "", heard="0a0a0a", prompt="some music", reason="only 12%"))
        dropped, own, _ = self.h.heard(endpoint="office")
        self.assertEqual((dropped["id"], dropped["outcome"], dropped["dropped"], dropped["prompt"]),
                         ("0a0a0a", "rejected", "only 12%", "some music"))
        self.assertEqual((dropped["canary"], dropped["parakeet"]), ("my computer some music", "sun music"))
        self.assertEqual((own["outcome"], own["dropped"], own["canary"]), ("own-voice", "own voice", "the shed report is done"))
        self.assertIsNone(self.h.heard(hid="0d0e0f")[0]["dropped"])
        text = heard.describe(dropped)
        self.assertIn("dropped by Dispatch", text)
        self.assertIn("  not sent: some music\n  dropped:  only 12%", text)
        self.assertNotIn(" sent: ", text.replace("not sent:", ""))

    def test_ignore_marks_the_prompt_and_keeps_the_rest(self):
        self.assertEqual(self.h.ignore("a1b2c3", "false wake"), "kitchen")
        [h] = self.h.heard(hid="a1b2c3")
        self.assertEqual(h["ignored"]["reason"], "false wake")
        self.assertEqual(len(self.h.query(endpoint="kitchen", grouped=False)["transcripts"]), 3)
        self.assertIsNone(self.h.ignore("ffffff"))


class Api(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.svc = api_service()
        self.svc.history = transcripts.History(path=self.dir.name, clock=Clock())
        self.client = TestClient(create_app(self.svc))
        self.svc.history.add("office", "Office", row(NOW - 10, "sent", "Computer lights off submit", "lights of",
                                                     wake="Computer", heard="abc123", prompt="lights off"))

    def test_by_id_by_endpoint_and_unknown(self):
        body = self.client.get("/v1/transcripts/heard", params={"id": "abc123"}).json()
        self.assertEqual(body["heard"][0]["parakeet"], "lights of")
        self.assertEqual(len(self.client.get("/v1/transcripts/heard", params={"endpoint": "Office"}).json()["heard"]),
                         1)
        self.assertEqual(self.client.get("/v1/transcripts/heard", params={"id": "000000"}).status_code, 404)

    def test_ignore_marks_it_and_the_transcripts_tab_reloads(self):
        r = self.client.post("/v1/transcripts/heard/abc123/ignore", json={"reason": "false wake"})
        self.assertEqual(r.json(), {"ignored": "abc123"})
        self.assertIn({"event": "history", "endpoint": "office", "check": None}, self.svc.published)
        body = self.client.get("/v1/transcripts/heard", params={"id": "abc123"}).json()
        self.assertEqual(body["heard"][0]["ignored"]["reason"], "false wake")
        self.assertEqual(self.client.post("/v1/transcripts/heard/000000/ignore").status_code, 404)


class Describe(unittest.TestCase):
    def test_the_command_shows_both_texts_side_by_side(self):
        h = {"id": "abc123", "endpoint_name": "Kitchen", "ts": NOW, "outcome": "sent", "typed": False,
             "agreement": 0.25, "checked": 2, "parts": 2, "canary": "Computer unlock the front door.",
             "parakeet": "thanks for watching", "silent": 0, "prompt": "unlock the front door.",
             "weak": [{"canary": "unlock the front door.", "parakeet": "watching", "agreement": 0.1}],
             "ignored": {"ts": NOW, "reason": "false wake"}}
        text = heard.describe(h)
        self.assertIn("abc123  Kitchen", text)
        self.assertIn("25% agree  (2 of 2 phrases checked)", text)
        self.assertIn("Canary:   Computer unlock the front door.", text)
        self.assertIn("Parakeet: thanks for watching", text)
        self.assertIn('weak:     "unlock the front door." / "watching" (10% agree)', text)
        self.assertIn("ignored by the agent: false wake", text)


if __name__ == "__main__":
    unittest.main()
