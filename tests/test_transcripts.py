"""The transcript history (voice_agent/transcripts.py): what each endpoint heard and what became of it.

The store is tested on its own, with a fake clock and a temporary directory. The pipeline's records come from the same
fake pipeline as test_wake_window (no models), and the API from test_endpoints' service. Run with `make test`.
"""
import os
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from voice_agent import endpoints, transcripts  # noqa: E402
from voice_agent.voice import pipeline  # noqa: E402
from voice_agent.voice.dictation import Commands, wake_phrase  # noqa: E402
from voice_agent.web import create_app  # noqa: E402
from test_endpoints import api_service  # noqa: E402
from test_wake_window import Speech, hear, make_vi  # noqa: E402

DAY = 86400
NOW = 40 * DAY + 5000.0  # a fake "now", well past the retention window


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.clock = Clock()
        self.h = transcripts.History(path=self.dir.name, clock=self.clock)

    def add(self, eid, ts, text, outcome="dictated", name=None):
        self.h.add(eid, name or eid.title(), {"ts": ts, "outcome": outcome, "text": text, "wake": "", "action": "type",
                                              "seconds": 1.5, "reason": "", "prompt": ""})

    def test_newest_first_across_endpoints_and_filtered_by_endpoint(self):
        self.add("office", NOW - 300, "first")
        self.add("lobby", NOW - 100, "second")
        self.add("office", NOW - 200, "third")
        got = self.h.query()["transcripts"]
        self.assertEqual([r["text"] for r in got], ["second", "third", "first"])
        self.assertEqual([r["text"] for r in self.h.query(endpoint="office")["transcripts"]], ["third", "first"])
        self.assertEqual(got[0]["endpoint"], "lobby")
        self.assertEqual(got[0]["endpoint_name"], "Lobby")

    def test_a_time_range_is_since_inclusive_and_until_exclusive(self):
        for i, text in enumerate(["a", "b", "c"]):
            self.add("office", NOW - 100 * (i + 1), text)
        got = self.h.query(since=NOW - 200, until=NOW - 100)["transcripts"]
        self.assertEqual([r["text"] for r in got], ["b"])

    def test_pages_follow_the_next_cursor_until_the_end(self):
        for i in range(5):
            self.add("office", NOW - 10 * (i + 1), f"t{i}")
        page1 = self.h.query(limit=2)
        self.assertEqual([r["text"] for r in page1["transcripts"]], ["t0", "t1"])
        page2 = self.h.query(limit=2, before=page1["next"])
        self.assertEqual([r["text"] for r in page2["transcripts"]], ["t2", "t3"])
        page3 = self.h.query(limit=2, before=page2["next"])
        self.assertEqual([r["text"] for r in page3["transcripts"]], ["t4"])
        self.assertIsNone(page3["next"])

    def test_records_older_than_thirty_days_are_pruned_when_the_day_changes(self):
        self.add("office", NOW - 31 * DAY, "too old")
        self.add("office", NOW - 10, "recent")
        self.h.prune()
        self.assertEqual([r["text"] for r in self.h.query()["transcripts"]], ["recent"])
        # a new day's first record prunes too
        self.clock.now += DAY
        self.add("office", NOW + DAY, "tomorrow")
        self.assertEqual([r["text"] for r in self.h.query()["transcripts"]], ["tomorrow", "recent"])

    def test_bad_lines_are_skipped_and_endpoint_ids_stay_in_the_directory(self):
        self.add("office", NOW - 5, "good")
        with open(self.h.file("office"), "a", encoding="utf-8") as f:
            f.write("not json\n")
        self.add("../escape", NOW - 4, "odd id")
        self.assertTrue(all(os.path.dirname(os.path.join(self.dir.name, n)) == self.dir.name
                            for n in os.listdir(self.dir.name)))
        self.assertEqual([r["text"] for r in self.h.query(endpoint="office")["transcripts"]], ["good"])
        self.assertEqual([r["text"] for r in self.h.query(endpoint="../escape")["transcripts"]], ["odd id"])


class Grouping(unittest.TestCase):
    """Each voice session on an endpoint is one entry, read back from the raw records."""

    def rec(self, eid, ts, text, outcome="dictated", action="type", wake=""):
        return {"endpoint": eid, "endpoint_name": eid.title(), "ts": ts, "text": text, "outcome": outcome,
                "action": action, "wake": wake, "seconds": 1.0, "reason": "", "prompt": ""}

    def test_a_wake_then_cancel_is_one_group_and_the_next_wake_starts_another(self):
        groups = transcripts.group([self.rec("office", 100, "Computer do a thing", wake="Computer"),
                                    self.rec("office", 103, "cancel", outcome="cancelled"),
                                    self.rec("office", 104, "Computer again", wake="Computer"),
                                    self.rec("office", 106, "more words"),
                                    self.rec("office", 108, "", outcome="sent")])
        self.assertEqual([[p["text"] for p in g["parts"]] for g in groups],
                         [["Computer do a thing", "cancel"], ["Computer again", "more words", ""]])

    def test_an_ending_outcome_closes_the_group_even_within_the_gap(self):
        groups = transcripts.group([self.rec("office", 100, "a", outcome="sent"), self.rec("office", 101, "b")])
        self.assertEqual([g["text"] for g in groups], ["a", "b"])

    def test_speech_ignored_between_sessions_is_an_entry_of_its_own(self):
        groups = transcripts.group([self.rec("office", 100, "Computer hi", wake="Computer"),
                                    self.rec("office", 102, "computers", outcome="ignored", action=None),
                                    self.rec("office", 104, "Computer hello", wake="Computer")])
        self.assertEqual([g["text"] for g in groups], ["Computer hi", "computers", "Computer hello"])

    def test_phrases_each_within_the_gap_of_the_last_are_one_group(self):
        groups = transcripts.group([self.rec("office", 100, "a"), self.rec("office", 105, "b"),
                                    self.rec("office", 114, "c")])  # 5 s, then 9 s: 14 s in all, one group
        self.assertEqual(len(groups), 1)
        self.assertEqual((groups[0]["text"], groups[0]["start"], groups[0]["end"]), ("a b c", 100, 114))
        self.assertEqual(len(groups[0]["parts"]), 3)

    def test_a_gap_of_the_constant_or_more_starts_a_new_group(self):
        gap = transcripts.GROUP_GAP_SEC
        groups = transcripts.group([self.rec("office", 100, "a"), self.rec("office", 100 + gap, "b")])
        self.assertEqual([g["text"] for g in groups], ["a", "b"])

    def test_endpoints_are_grouped_apart(self):
        groups = transcripts.group([self.rec("office", 100, "a"), self.rec("lobby", 101, "b"),
                                    self.rec("office", 102, "c")])
        self.assertEqual(sorted((g["endpoint"], g["text"]) for g in groups), [("lobby", "b"), ("office", "a c")])

    def test_outcomes_and_targets_are_counted_per_part(self):
        groups = transcripts.group([self.rec("office", 100, "a", action="agent:/x"),
                                    self.rec("office", 102, "b", outcome="held", action=None),
                                    self.rec("office", 104, "c", outcome="sent")])
        self.assertEqual(groups[0]["outcomes"], {"dictated": 1, "held": 1, "sent": 1})
        self.assertEqual(groups[0]["targets"], ["agent:/x", "type"])

    def test_grouped_pages_never_split_a_group(self):
        dir = tempfile.TemporaryDirectory()
        self.addCleanup(dir.cleanup)
        h = transcripts.History(path=dir.name, clock=Clock())
        for eid, ts, text in [("office", 100, "a"), ("office", 103, "b"), ("lobby", 150, "x"),
                              ("office", 200, "c"), ("office", 202, "d"), ("office", 205, "e"), ("office", 300, "f")]:
            h.add(eid, eid.title(), self.rec(eid, NOW + ts, text))  # (near the fake clock: older would be pruned)
        seen, before, pages = [], None, 0
        while True:
            page = h.query(before=before, limit=2, grouped=True)
            pages += 1
            seen += [[p["text"] for p in g["parts"]] for g in page["transcripts"]]
            if page["next"] is None:
                break
            before = page["next"]
        self.assertEqual(seen, [["f"], ["c", "d", "e"], ["x"], ["a", "b"]])  # each group whole, newest first
        self.assertEqual(pages, 2)


class Pipeline(unittest.TestCase):
    """What each finished phrase records, by what happened to it on the endpoint."""

    def setUp(self):
        self.kept = []
        self.said = []
        self.allowed = {"agent", "type", "home", "terminal"}
        self.vi = make_vi()
        self.vi.commands = Commands([wake_phrase("Computer=type")], "submit")
        self.vi.name = "Lobby"
        self.vi.say = self.said.append
        self.vi.keep = self.kept.append
        self.vi.permit = lambda action: endpoints.check(
            endpoints.normalise({"id": "lobby", "name": "Lobby",
                                 "permissions": {k: k in self.allowed for k in endpoints.CAPABILITIES}}), action)

    def phrase(self, text):
        hear(self.vi, Speech.blocks(text) + Speech.silence())

    def test_a_wake_phrase_then_words_is_dictated(self):
        self.phrase("Computer list the pull requests")
        self.assertEqual([r["outcome"] for r in self.kept], ["dictated"])
        r = self.kept[0]
        self.assertEqual(r["text"], "Computer list the pull requests")
        self.assertEqual((r["wake"], r["action"]), ("Computer", "type"))
        self.assertGreater(r["seconds"], 0)
        self.assertIsInstance(r["ts"], float)

    def test_speech_without_a_wake_phrase_is_not_recorded(self):
        self.phrase("the weather looks fine today")
        self.assertEqual(self.kept, [])

    def test_speech_near_a_wake_phrase_is_recorded_as_not_for_us(self):
        self.phrase("the computers look fine today")
        self.assertEqual([(r["outcome"], r["reason"]) for r in self.kept], [("ignored", "no wake phrase")])
        self.assertTrue(self.kept[0]["text"].endswith("computers look fine today"), self.kept[0]["text"])

    def test_a_refused_wake_phrase_is_recorded_with_what_it_needed(self):
        self.allowed = {"home"}
        self.vi.commands = Commands([wake_phrase("Computer=agent:/tmp")], "submit")
        self.phrase("Computer list the pull requests")
        self.assertEqual([(r["outcome"], r["reason"], r["action"]) for r in self.kept],
                         [("refused", "agent", "agent:/tmp")])
        self.assertEqual(self.said, [endpoints.REFUSALS["agent"]])

    def test_submitting_records_what_was_sent_with_the_phrase_that_sent_it(self):
        self.phrase("Computer hello there submit")
        self.assertEqual([r["outcome"] for r in self.kept], ["sent"])
        self.assertEqual(self.kept[0]["prompt"], "hello there")
        self.assertEqual(self.kept[0]["text"], "Computer hello there submit")

    def test_a_submit_that_cannot_type_is_recorded_as_dropped_with_the_text(self):
        self.vi.target.ready = lambda: False
        self.vi.listening = True
        self.phrase("Computer hello there submit")
        self.assertEqual([(r["outcome"], r["prompt"]) for r in self.kept], [("dropped", "hello there")])
        self.assertIn("app in front", self.kept[0]["reason"])

    def test_cancel_keeps_what_was_cancelled(self):
        self.phrase("Computer some words")
        self.phrase("cancel")  # a command only as a phrase of its own, and only while listening
        cancelled = [r for r in self.kept if r["outcome"] == "cancelled"]
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0]["prompt"], "some words")

    def test_a_keep_that_fails_does_not_stop_listening(self):
        def broken(entry):
            raise OSError("disk full")
        self.vi.keep = broken
        with self.assertLogs("voice_agent.pipeline", "ERROR"):
            self.phrase("Computer list the pull requests")
        self.assertTrue(self.vi.listening)

    def test_a_pipeline_without_a_history_records_nothing(self):
        vi = make_vi()
        vi.commands = Commands([wake_phrase("Computer=type")], "submit")
        vi.permit = lambda action: (True, None)
        hear(vi, Speech.blocks("Computer list the pull requests") + Speech.silence())
        self.assertTrue(vi.listening)


class Api(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.svc = api_service()
        self.svc.history = transcripts.History(path=self.dir.name, clock=Clock())
        self.client = TestClient(create_app(self.svc))
        self.svc.config.update({"endpoints": [*self.svc.config.get()["endpoints"],
                                              endpoints.new("Lobby", "Fosi", "Fosi", "public", id="lobby")]})
        for i, (eid, name, text) in enumerate([("office", "Office", "a"), ("lobby", "Lobby", "b"),
                                              ("office", "Office", "c")]):
            self.svc.history.add(eid, name, {"ts": NOW - 100 + i, "outcome": "dictated", "text": text, "wake": "",
                                             "action": "type", "seconds": None, "reason": "", "prompt": ""})

    def texts(self, **params):
        params.setdefault("group", 0)  # the records themselves; grouping is in test_grouped_by_default
        body = self.client.get("/v1/transcripts", params=params).json()
        return [r["text"] for r in body["transcripts"]], body["next"]

    def test_grouped_by_default_and_group_zero_is_each_phrase(self):
        body = self.client.get("/v1/transcripts").json()
        # office's a and c are two seconds apart: one entry with two parts; lobby's b is an entry of its own
        self.assertEqual([[p["text"] for p in g["parts"]] for g in body["transcripts"]], [["a", "c"], ["b"]])
        self.assertEqual(body["transcripts"][0]["text"], "a c")
        self.assertEqual(body["transcripts"][0]["outcomes"], {"dictated": 2})

    def test_all_endpoints_newest_first(self):
        self.assertEqual(self.texts()[0], ["c", "b", "a"])
        self.assertEqual(self.texts(endpoint="all")[0], ["c", "b", "a"])

    def test_an_endpoint_by_id_or_name(self):
        self.assertEqual(self.texts(endpoint="lobby")[0], ["b"])
        self.assertEqual(self.texts(endpoint="Office")[0], ["c", "a"])

    def test_paging_with_limit_and_before(self):
        texts, nxt = self.texts(limit=2)
        self.assertEqual(texts, ["c", "b"])
        self.assertIsNotNone(nxt)
        self.assertEqual(self.texts(limit=2, before=nxt)[0], ["a"])

    def test_bad_numbers_are_refused(self):
        self.assertEqual(self.client.get("/v1/transcripts", params={"since": "yesterday"}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
