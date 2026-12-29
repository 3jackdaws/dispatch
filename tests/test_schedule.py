"""The schedule: durations, times and rules (DST included), entries kept with absolute due times across a restart,
missed one-offs and recurring entries, the service running an entry on the endpoint it was set from (with its
permissions, checked again when it runs), spoken timer requests, the API, and the house agent's MCP tools. Nothing is
played, spoken or sent: the chime, TTS, house agent and agent sessions are fakes.

Run with `make test`.
"""
import datetime
import io
import json
import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

from dispatch import endpoints, schedule, service
from dispatch.config import Config
from dispatch.service import Bus, Service
from dispatch.web import create_app

T0 = 1_766_000_000.0  # a fixed "now" for entries (the clock is passed in)


class DurationTest(unittest.TestCase):
    def test_written_and_said(self):
        for text, sec in [("10m", 600), ("1h30m", 5400), ("90s", 90), ("2d", 172800), ("1:30", 90), ("10", 600),
                          ("ten minutes", 600), ("an hour and a half", 5400), ("half an hour", 1800),
                          ("two and a half minutes", 150), ("a minute and a half", 90), ("twenty five minutes", 1500),
                          ("1 hour 15 minutes", 4500), ("3 days", 259200)]:
            with self.subTest(text=text):
                self.assertEqual(schedule.parse_duration(text), sec)
        for text in ("tea", "", "a", "soon"):
            self.assertIsNone(schedule.parse_duration(text), text)

    def test_described_for_speech(self):
        self.assertEqual(schedule.describe(600), "10 minutes")
        self.assertEqual(schedule.describe(600, before_noun=True), "10 minute")
        self.assertEqual(schedule.describe(5461), "1 hour 31 minutes")  # the two largest units only
        self.assertEqual(schedule.describe(1), "1 second")


class SpokenRequestTest(unittest.TestCase):
    def test_setting_a_timer(self):
        for text, want in [("set a timer for ten minutes", ("set", 600, None)),
                           ("[from Office] set a timer for. Ten minutes", ("set", 600, None)),
                           ("set a pasta timer for 12 minutes", ("set", 720, "pasta")),
                           ("set a 10 minute timer for the pasta", ("set", 600, "pasta")),
                           ("start a timer for an hour and a half", ("set", 5400, None)),
                           ("set a timer for half an hour called laundry", ("set", 1800, "laundry"))]:
            with self.subTest(text=text):
                self.assertEqual(schedule.parse_request(text), want)

    def test_cancelling_and_asking(self):
        self.assertEqual(schedule.parse_request("cancel the pasta timer"), ("cancel", "pasta"))
        self.assertEqual(schedule.parse_request("stop the timer"), ("cancel", None))
        self.assertEqual(schedule.parse_request("cancel all timers"), ("cancel", "all"))
        self.assertEqual(schedule.parse_request("how much time is left on the timer"), ("list",))

    def test_not_a_timer_request(self):
        for text in ("turn on the kitchen lights", "set a pasta timer", "set an alarm for 7"):
            self.assertIsNone(schedule.parse_request(text), text)


class TzCase(unittest.TestCase):
    """Runs in US Pacific time, so the DST dates are known (2026: March 8 and November 1)."""

    def setUp(self):
        self.old = os.environ.get("TZ")
        os.environ["TZ"] = "America/Los_Angeles"
        time.tzset()

    def tearDown(self):
        if self.old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old
        time.tzset()

    def local(self, *args):
        return time.mktime(datetime.datetime(*args).timetuple())


class TimesTest(TzCase):
    def test_a_clock_time_is_the_next_time_it_comes_round(self):
        now = self.local(2026, 12, 24, 14, 0)
        self.assertEqual(schedule.parse_at("19:00", now), self.local(2026, 12, 24, 19, 0))
        self.assertEqual(schedule.parse_at("7:30am", now), self.local(2026, 12, 25, 7, 30))
        self.assertEqual(schedule.parse_at("noon", now), self.local(2026, 12, 25, 12, 0))
        self.assertEqual(schedule.parse_at("tomorrow 06:00", now), self.local(2026, 12, 25, 6, 0))
        self.assertEqual(schedule.parse_at("fri 12:00", now), self.local(2026, 12, 25, 12, 0))
        self.assertEqual(schedule.parse_at("thursday at 13:00", now), self.local(2026, 12, 31, 13, 0))  # a week on
        self.assertEqual(schedule.parse_at("2027-01-02 07:30", now), self.local(2027, 1, 2, 7, 30))
        self.assertEqual(schedule.parse_at("2026-12-25T15:30:00Z", now), 1798212600.0)  # an offset: absolute

    def test_unreadable_times(self):
        for bad in ("soon", "25:00", "someday 7:00", "13pm"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                schedule.parse_at(bad, self.local(2026, 12, 24, 14, 0))

    def test_rules(self):
        self.assertEqual(schedule.parse_rule("daily 08:00")["days"], list(range(7)))
        self.assertEqual(schedule.parse_rule("weekdays 7:30"), {"days": [0, 1, 2, 3, 4], "time": "07:30",
                                                                "text": "weekdays 7:30"})
        self.assertEqual(schedule.parse_rule("weekends 9am")["days"], [5, 6])
        self.assertEqual(schedule.parse_rule("mon,wed,fri 18:00")["days"], [0, 2, 4])
        self.assertEqual(schedule.parse_rule("tuesdays and thursdays 6pm")["days"], [1, 3])
        self.assertEqual(schedule.parse_rule("every 2h")["interval"], 7200)
        for bad in ("daily", "soon 8:00", "every 10s"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                schedule.parse_rule(bad)

    def test_a_daily_time_keeps_its_wall_clock_time_across_dst(self):
        rule = schedule.parse_rule("daily 08:00")
        before = self.local(2026, 3, 7, 8, 0)
        after = schedule.next_due(rule, before)
        self.assertEqual(after, self.local(2026, 3, 8, 8, 0))
        self.assertEqual(after - before, 23 * 3600)  # the night the clocks went forward
        autumn = schedule.next_due(rule, self.local(2026, 10, 31, 8, 0))
        self.assertEqual(autumn - self.local(2026, 10, 31, 8, 0), 25 * 3600)
        self.assertEqual(time.localtime(autumn).tm_hour, 8)

    def test_weekdays_skip_the_weekend(self):
        rule = schedule.parse_rule("weekdays 07:30")
        fri = self.local(2026, 12, 25, 8, 0)  # a Friday, after 7:30
        self.assertEqual(schedule.next_due(rule, fri), self.local(2026, 12, 28, 7, 30))  # Monday


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(prefix="schedule-test-"), "schedule.json")
        self.clock = Clock()

    def make(self):
        return schedule.Schedule(self.path, clock=self.clock)

    def test_an_entry_is_kept_with_its_absolute_due_time(self):
        s = self.make()
        e = s.add("timer", T0 + 600, "tea", "office", "Office", duration=600)
        with open(self.path) as f:
            saved = json.load(f)["entries"][0]
        self.assertEqual(saved["next_due"], T0 + 600)
        self.assertEqual(saved["created_at"], T0)
        self.assertNotIn("left", saved)  # never a countdown
        for key in ("id", "kind", "label", "endpoint", "action", "target", "prompt", "rule", "last_run", "last_result"):
            self.assertIn(key, saved)
        self.assertEqual(e["left"], 600)
        self.clock.t += 200
        self.assertEqual(self.make().list()[0]["left"], 400)  # a restart only compares the due time to the clock

    def test_the_file_is_replaced_atomically(self):
        s = self.make()
        with mock.patch.object(schedule.os, "replace", wraps=os.replace) as replace:
            s.add("timer", T0 + 60, duration=60)
        src, dst = replace.call_args[0]
        self.assertEqual(dst, self.path)
        self.assertNotEqual(src, self.path)
        self.assertFalse(os.path.exists(src))

    def test_a_one_off_runs_once_and_is_kept_with_its_result(self):
        s = self.make()
        e = s.add("timer", T0 + 60, duration=60)
        self.assertEqual(s.due(), [])
        self.clock.t += 61
        [(ran, late)] = s.due()
        self.assertEqual((ran["id"], round(late)), (e["id"], 1))
        self.assertEqual(s.list(), [])
        self.assertEqual(s.due(), [])
        s.record(e["id"], "rang")
        _, done = self.make().list(done=True)
        self.assertEqual((done[0]["id"], done[0]["last_result"], done[0]["last_run"]), (e["id"], "rang", T0 + 61))

    def test_a_one_off_missed_while_down_runs_late_once(self):
        self.make().add("alarm", T0 + 60)
        self.clock.t += 2 * 86400  # the service was off for two days
        [(e, late)] = self.make().due()
        self.assertAlmostEqual(late, 2 * 86400 - 60)
        self.assertIn("went off", schedule.done_text(e, late))

    def test_a_recurring_entry_runs_once_after_a_short_outage(self):
        s = self.make()
        s.add("alarm", T0 + 60, rule={"interval": 600, "text": "10m"})
        self.clock.t += 60 + 3 * 600 + 5  # three occurrences missed, within the grace period
        ran = self.make().due()
        self.assertEqual(len(ran), 1)  # once, not once per missed time
        nxt = self.make().list()[0]["next_due"]
        self.assertGreater(nxt, self.clock.t)

    def test_a_recurring_entry_missed_for_long_skips_to_its_next_time(self):
        self.make().add("alarm", T0 + 60, rule={"interval": 3600, "text": "1h"})
        self.clock.t += schedule.GRACE_SEC + 7200
        s = self.make()
        self.assertEqual(s.due(), [])
        e = s.list()[0]
        self.assertGreater(e["next_due"], self.clock.t)
        self.assertIn("skipped", e["last_result"])

    def test_a_skipped_recurring_entry_is_reported_as_missed(self):
        self.make().add("alarm", T0 + 60, rule={"interval": 3600, "text": "1h"})
        self.clock.t += schedule.GRACE_SEC + 7200
        missed = []
        s = schedule.Schedule(self.path, clock=self.clock, missed=lambda e, late: missed.append((e["kind"], late)))
        self.assertEqual(s.due(), [])
        [(kind, late)] = missed
        self.assertEqual(kind, "alarm")
        self.assertGreater(late, schedule.GRACE_SEC)

    def test_cancel_by_id_label_next_and_all(self):
        s = self.make()
        a = s.add("timer", T0 + 60, "tea", duration=60)
        b = s.add("timer", T0 + 30, "eggs", duration=30)
        c = s.add("alarm", T0 + 90)
        self.assertEqual([e["id"] for e in s.cancel("tea")], [a["id"]])
        self.assertEqual([e["id"] for e in s.cancel(None)], [b["id"]])  # the one due first
        self.assertEqual(s.cancel("nope"), [])
        self.assertEqual(s.cancel("all", kinds=("timer",)), [])  # only timers
        self.assertEqual([e["id"] for e in s.cancel(c["id"])], [c["id"]])

    def test_the_thread_fires_a_due_entry(self):
        fired = threading.Event()
        s = schedule.Schedule(self.path, fire=lambda e, late: fired.set() or "rang")
        s.add("timer", time.time() + 0.2, duration=0.2)
        s.start()
        self.assertTrue(fired.wait(5))


class FakeTTS:
    def __init__(self):
        self.jobs = []

    def submit(self, job):
        self.jobs.append(job)

    def default_voice(self):
        return "bm_george", 1.0


class FakeAgents:
    def __init__(self):
        self.sent = []

    def get(self, path, window, emit):
        return SimpleNamespace(prompt=lambda text: self.sent.append((path, ("send", text))),
                               queue=lambda text: self.sent.append((path, ("send", text))))


def fake_service():
    """A Service with a real schedule and config, and fake audio, TTS and agents: Office (private) and Kitchen (public)."""
    tmp = tempfile.mkdtemp(prefix="schedule-svc-")
    svc = Service.__new__(Service)
    svc.config = Config(os.path.join(tmp, "config.json"))
    svc.config.update({"endpoints": [
        endpoints.new("Office", "Office Mic", "Office Speaker", "private", id="office"),
        endpoints.new("Kitchen", "Kitchen Mic", "Kitchen Speaker", "public", id="kitchen")]})
    svc.bus = Bus()
    svc.published = []
    svc.bus.publish = lambda channel, ev: svc.published.append((channel, ev))
    svc.chimes = []
    svc.audio = SimpleNamespace(chime=lambda sound, output=None: svc.chimes.append((sound, output)))
    svc.tts = FakeTTS()
    svc.asked = None
    svc.agent_targets = FakeAgents()
    svc.browsers = {}
    svc.models, svc.ep_voice, svc.loader, svc.voice_state = None, {}, {}, {}
    svc.schedule_events = service.deque(maxlen=service.SCHEDULE_EVENTS_KEEP)
    svc.schedule = schedule.Schedule(os.path.join(tmp, "schedule.json"))
    return svc


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.svc = fake_service()
        p = mock.patch.object(service.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)

    def test_a_timer_rings_on_the_endpoint_it_was_set_from(self):
        e = self.svc.add_scheduled({"in": "10m", "endpoint": "Kitchen"})
        self.assertEqual((e["kind"], e["endpoint"], e["duration"]), ("timer", "kitchen", 600.0))
        e = {**e, "last_run": e["next_due"]}
        self.assertEqual(self.svc._scheduled(e, 0), "rang")
        self.assertEqual(self.svc.chimes, [(service.RING_SOUND, "Kitchen Speaker")] * service.RINGS)
        [job] = self.svc.tts.jobs
        self.assertEqual((job.text, job.output), ("Your 10 minute timer is done.", "Kitchen Speaker"))

    def test_a_label_never_says_a_wake_phrase(self):
        e = self.svc.add_scheduled({"in": "1m", "label": "computer tea", "endpoint": "office"})
        self.svc._scheduled({**e, "last_run": e["next_due"]}, 0)
        self.assertEqual(self.svc.tts.jobs[0].text, "The tea timer is done.")

    def test_an_alarm_and_a_recurring_alarm(self):
        e = self.svc.add_scheduled({"at": "07:30", "label": "wake up"})
        self.assertEqual((e["kind"], e["endpoint"]), ("alarm", "office"))  # none named: the first
        r = self.svc.add_scheduled({"every": "weekdays 07:30"})
        self.assertEqual(r["rule"]["days"], [0, 1, 2, 3, 4])

    def test_bad_requests(self):
        for body in ({}, {"in": "10m", "at": "7:00"}, {"in": "soon"}, {"at": "never"}, {"every": "sometimes"},
                     {"in": "10m", "endpoint": "Garage"}, {"in": "3d"},
                     {"in": "1m", "prompt": "x", "target": "type"}):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.svc.add_scheduled(body)

    def test_a_public_endpoint_may_only_schedule_home_requests(self):
        with self.assertRaises(PermissionError):
            self.svc.add_scheduled({"in": "1h", "prompt": "summarise my notes", "target": "agent", "endpoint": "Kitchen"})
        e = self.svc.add_scheduled({"in": "1h", "prompt": "turn off the lights", "endpoint": "Kitchen"})
        self.assertEqual((e["kind"], e["target"]), ("action", "home"))  # no target given: home, as it may not use agents

    def test_a_private_endpoint_defaults_to_its_agent(self):
        e = self.svc.add_scheduled({"in": "1h", "prompt": "what's on my todo list", "endpoint": "Office"})
        self.assertEqual(e["target"], "agent:~/notes")

    def test_a_home_request_runs_as_if_said_there_and_the_reply_is_spoken_there(self):
        e = self.svc.add_scheduled({"in": "1h", "prompt": "turn off the porch light", "endpoint": "Kitchen"})
        replied = threading.Event()
        with mock.patch.object(self.svc, "ask_home", return_value="The porch light is off.") as ask, \
                mock.patch.object(self.svc, "_emit_voice"), \
                mock.patch.object(self.svc.schedule, "record", side_effect=lambda eid, r: replied.set()):
            self.assertIsNone(self.svc._scheduled({**e, "last_run": e["next_due"]}, 0))  # recorded when it answers
            self.assertTrue(replied.wait(5))
        ask.assert_called_once_with("turn off the porch light", origin="Kitchen", endpoint="kitchen")
        deadline = time.time() + 5
        while not self.svc.tts.jobs and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual((self.svc.tts.jobs[0].text, self.svc.tts.jobs[0].output),
                         ("The porch light is off.", "Kitchen Speaker"))

    def test_an_agent_request_is_tagged_with_its_endpoint_and_answered_there(self):
        e = self.svc.add_scheduled({"in": "1h", "prompt": "what's on my todo list", "endpoint": "Office"})
        result = self.svc._scheduled({**e, "last_run": e["next_due"]}, 0)
        self.assertTrue(result.startswith("sent to"))
        [(path, job)] = self.svc.agent_targets.sent
        self.assertEqual(path, os.path.expanduser("~/notes"))
        self.assertEqual(job, ("send", "[from Office] what's on my todo list"))
        self.assertEqual(self.svc.asked[0], "office")  # the agent's spoken reply comes back here

    def test_permissions_are_checked_again_when_it_runs(self):
        e = self.svc.add_scheduled({"in": "1h", "prompt": "what's on my todo list", "endpoint": "Office"})
        eps = self.svc.config.get()["endpoints"]
        eps[0]["permissions"] = endpoints.PRESETS["public"]
        self.svc.config.update({"endpoints": eps})
        result = self.svc._scheduled({**e, "last_run": e["next_due"]}, 0)
        self.assertTrue(result.startswith("refused"))
        self.assertEqual(self.svc.agent_targets.sent, [])

    def test_a_spoken_timer_is_set_here_not_by_the_house_agent(self):
        with mock.patch.object(service.house, "ask") as house_ask:
            reply = self.svc.ask_home("set a timer for ten minutes", origin="Kitchen", endpoint="kitchen")
        house_ask.assert_not_called()
        self.assertEqual(reply, "OK, timer set for 10 minutes.")
        [e] = self.svc.schedule.list()
        self.assertEqual(e["endpoint"], "kitchen")
        self.assertEqual(self.svc.ask_home("how long is left on the timer", endpoint="kitchen"),
                         "There's a timer with 10 minutes left.")
        self.assertEqual(self.svc.ask_home("cancel the timer", endpoint="kitchen"), "Cancelled the timer.")
        self.assertEqual(self.svc.schedule.list(), [])

    def test_other_home_requests_go_to_the_house_agent_with_the_endpoint(self):
        with mock.patch.object(service.house, "ask", return_value="Done.") as house_ask:
            self.svc.ask_home("set an alarm for 7", origin="Kitchen", endpoint="kitchen")
        house_ask.assert_called_once_with("set an alarm for 7", origin="Kitchen", endpoint="kitchen", url="")


class EventsTest(unittest.TestCase):
    """The schedule channel's events (the HUD's and the web UI's cards): one per thing that happens to an entry."""

    def setUp(self):
        self.svc = fake_service()
        p = mock.patch.object(service.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)

    def events(self):
        return [(ev["event"], ev["entry"]["id"]) for ch, ev in self.svc.published if ch == "schedule"]

    def test_set_and_cancelled_carry_the_entry_and_are_kept_for_pages_opened_later(self):
        e = self.svc.add_scheduled({"in": "10m", "label": "tea", "endpoint": "Kitchen"})
        self.svc.cancel_scheduled("tea")
        self.assertEqual(self.events(), [("set", e["id"]), ("cancelled", e["id"])])
        ev = self.svc.schedule_events[0]
        self.assertEqual((ev["entry"]["label"], ev["entry"]["endpoint"]), ("tea", "kitchen"))
        self.assertIn("tea", ev["text"])
        self.assertAlmostEqual(ev["at"], time.time(), delta=5)
        self.assertEqual([x["event"] for x in TestClient(create_app(self.svc)).get("/v1/schedule").json()["events"]],
                         ["set", "cancelled"])

    def test_only_the_latest_are_kept(self):
        for _ in range(service.SCHEDULE_EVENTS_KEEP + 5):
            self.svc.add_scheduled({"in": "10m", "endpoint": "Kitchen"})
        self.assertEqual(len(self.svc.schedule_events), service.SCHEDULE_EVENTS_KEEP)

    def test_a_timer_rang(self):
        e = self.svc.add_scheduled({"in": "10m", "endpoint": "Kitchen"})
        self.svc._scheduled({**e, "last_run": e["next_due"]}, 2)
        self.assertEqual(self.events(), [("set", e["id"]), ("rang", e["id"])])
        self.assertEqual(self.svc.schedule_events[-1]["late"], 2)

    def test_a_request_to_an_agent_ran_with_the_agents_directory(self):
        e = self.svc.add_scheduled({"in": "1h", "prompt": "what's on my todo list", "endpoint": "Office"})
        self.svc._scheduled({**e, "last_run": e["next_due"]}, 0)
        ev = self.svc.schedule_events[-1]
        self.assertEqual(ev["event"], "ran")
        self.assertEqual(os.path.expanduser(ev["directory"]), os.path.expanduser("~/notes"))

    def test_a_request_no_longer_allowed_is_refused_with_why(self):
        e = self.svc.add_scheduled({"in": "1h", "prompt": "what's on my todo list", "endpoint": "Office"})
        eps = self.svc.config.get()["endpoints"]
        eps[0]["permissions"] = endpoints.PRESETS["public"]
        self.svc.config.update({"endpoints": eps})
        self.svc._scheduled({**e, "last_run": e["next_due"]}, 0)
        ev = self.svc.schedule_events[-1]
        self.assertEqual(ev["event"], "refused")
        self.assertIn("Office", ev["result"])

    def test_a_skipped_recurring_entry_is_published_as_missed(self):
        self.svc.schedule.missed = lambda e, late: self.svc._schedule_event("missed", e, late)
        e = self.svc.add_scheduled({"every": "day 07:00", "endpoint": "Kitchen"})
        self.svc.schedule.clock = lambda: e["next_due"] + schedule.GRACE_SEC + 3600
        self.assertEqual(self.svc.schedule.due(), [])
        ev = self.svc.schedule_events[-1]
        self.assertEqual((ev["event"], ev["entry"]["id"]), ("missed", e["id"]))
        self.assertGreater(ev["late"], schedule.GRACE_SEC)


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.svc = fake_service()
        self.client = TestClient(create_app(self.svc))

    def test_add_list_cancel(self):
        r = self.client.post("/v1/schedule", json={"in": "10m", "label": "tea", "endpoint": "Kitchen"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["reply"], "OK, tea timer set for 10 minutes.")
        eid = r.json()["entry"]["id"]
        self.assertEqual([e["id"] for e in self.client.get("/v1/schedule").json()["entries"]], [eid])
        self.assertEqual([e["id"] for e in self.client.delete("/v1/schedule/tea").json()["cancelled"]], [eid])
        self.assertEqual(self.client.get("/v1/schedule").json()["entries"], [])

    def test_errors(self):
        self.assertEqual(self.client.post("/v1/schedule", json={"in": "soon"}).status_code, 400)
        self.assertEqual(self.client.post("/v1/schedule", json=["x"]).status_code, 400)
        r = self.client.post("/v1/schedule", json={"in": "1h", "prompt": "x", "target": "agent", "endpoint": "kitchen"})
        self.assertEqual(r.status_code, 403)


class McpTest(unittest.TestCase):
    def serve(self, *messages, endpoint="kitchen"):
        calls = []

        def api(method, path, body):
            calls.append((method, path, body))
            if method == "POST":
                e = {"id": "abc123", "kind": "action", "label": None, "prompt": body.get("prompt"), "action": "prompt",
                     "target": body.get("target"), "endpoint_name": "Kitchen", "next_due": time.time() + 3600,
                     "rule": None}
                return 201, {"entry": e, "reply": "OK, request set for today at 9 PM."}
            return 200, {"entries": [], "cancelled": []}
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"DISPATCH_ENDPOINT": endpoint}):
            schedule.mcp_server(io.StringIO("".join(json.dumps(m) + "\n" for m in messages)), out, api=api)
        return [json.loads(line) for line in out.getvalue().splitlines()], calls

    def test_the_tools_are_listed(self):
        replies, _ = self.serve({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "x"}},
                                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(replies[0]["result"]["protocolVersion"], "x")
        self.assertEqual([t["name"] for t in replies[1]["result"]["tools"]],
                         ["schedule_add", "schedule_list", "schedule_cancel"])

    def test_a_request_is_set_on_the_endpoint_that_asked_and_only_for_home(self):
        replies, calls = self.serve({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "schedule_add", "arguments": {"at": "21:00", "prompt": "lock the front door"}}})
        self.assertFalse(replies[0]["result"]["isError"])
        self.assertEqual(calls[0][2], {"at": "21:00", "prompt": "lock the front door", "endpoint": "kitchen",
                                       "target": "home"})

    def test_one_time_only(self):
        replies, calls = self.serve({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "schedule_add", "arguments": {"in": "10m", "at": "21:00"}}})
        self.assertTrue(replies[0]["result"]["isError"])
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
