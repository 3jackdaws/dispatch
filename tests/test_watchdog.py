"""The watchdog (dispatch/watchdog.py): the decisions (thresholds, startup grace, backoff, deferral while speaking, audio
restarts, never bringing back a job that was stopped) and the Status tab's line for it. Fakes stand in for the app, the
services' HTTP answers and the clock, so nothing is restarted, nothing is fetched and no audio device opens.
"""
import json
import os
import tempfile
import unittest
from unittest import mock

from dispatch import status, supervisor
from dispatch import watchdog as wd
from dispatch.status import OK, WARN

SERVICE, NOTES, UI = wd.JOBS
HEALTH = SERVICE.probe
STATUS = wd.SERVICE_URL + "/status"
AUDIO_RESTART = wd.SERVICE_URL + "/v1/audio/restart"
NOTES_URL = NOTES.probe


def status_json(speaking=False, queued=0, voice="idle", ready=True, load_error=None, endpoints=None):
    return json.dumps({"tts": {"ready": ready, "speaking": speaking, "queued": queued, "load_error": load_error},
                       "voice": {"state": voice}, "audio": {"endpoints": endpoints or []},
                       "endpoints": [{"id": e.get("id"), "input": "a device name"} for e in endpoints or []]})


HEALTH_OK = (200, '{"ready": true, "queued": 0, "voice": "idle", "muted": false}', None)
NOTES_OK = (200, "ok", None)
REFUSED = (None, "", "not answering (connection refused)")
HUNG = (None, "", "no reply in 5 s")


class Log:
    """Collects the watchdog's log lines as (level, text)."""

    def __init__(self):
        self.lines = []

    def info(self, fmt, *a):
        self.lines.append(("info", fmt % a))

    def warning(self, fmt, *a):
        self.lines.append(("warning", fmt % a))

    def exception(self, fmt, *a):
        self.lines.append(("exception", fmt % a))

    def texts(self, level=None):
        return [t for lv, t in self.lines if level is None or lv == level]


class Fake:
    """The app, HTTP and the clock. Each job's state is set in `jobs` (a missing label is stopped); each URL's
    answer in `answers`; restarts and audio restarts are recorded, not done."""

    def __init__(self):
        self.now = 10_000.0
        self.jobs = {}
        self.answers = {HEALTH: HEALTH_OK, NOTES_URL: NOTES_OK, STATUS: (200, status_json(), None)}
        self.kicks = []  # (label, time)
        self.audio_posts = []  # times
        self.health_calls = 0
        self.quit_on_health_call = None  # the service is quit during this check (after its probe)
        self.quit = set()
        self.kick_result = None

    def running(self, label, pid=100, state="running"):
        self.jobs[label] = wd.Process(True, pid, state)

    def process(self, label):
        if label in self.quit:
            return wd.Process(False, None, "stopped")
        return self.jobs.get(label, wd.Process(False, None, "stopped"))

    def get(self, url, method="GET", data=None, **_):
        if url == HEALTH:
            self.health_calls += 1
            if self.quit_on_health_call == self.health_calls:
                self.quit.add(SERVICE.label)
        if method == "POST" and url == AUDIO_RESTART:
            self.audio_posts.append(self.now)
            return (200, "{}", None)
        return self.answers.get(url, REFUSED)

    def kick(self, label):
        self.kicks.append((label, self.now))
        return self.kick_result

    def watchdog(self, tmp, act=True, jobs=wd.JOBS, events=False):
        return wd.Watchdog(act=act, jobs=jobs, process=self.process, get=self.get, kick=self.kick,
                           now=lambda: self.now, log=Log(), state_path=os.path.join(tmp, "watchdog.json"),
                           events_path=os.path.join(tmp, "events.jsonl") if events else None)

    def tick(self, w, seconds=wd.INTERVAL_SEC):
        self.now += seconds
        w.check()


class TmpMixin:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.f = Fake()
        self.f.running(SERVICE.label, pid=100)
        self.f.running(NOTES.label, pid=200)
        self.f.running(UI.label, pid=300)

    def tearDown(self):
        self._tmp.cleanup()

    def make_watchdog(self, **kw):
        return self.f.watchdog(self.tmp, **kw)

    def run_ticks(self, w, n, seconds=wd.INTERVAL_SEC):
        for _ in range(n):
            self.f.tick(w, seconds)

    def warm(self, w):
        """One healthy check (the watchdog first sees each process then), and the clock past every startup grace."""
        self.f.tick(w)
        self.f.now += 300


class App(unittest.TestCase):
    """What the app answers on its socket (supervisor.Supervisor.status), as the watchdog reads it."""

    def state(self, label=SERVICE.label, quitting=False, **child):
        children = [{"name": SERVICE.label, "wanted": True, "pid": 4593, "state": "running", **child}]
        return wd.process_state(label, ask=lambda *a, **k: {"ok": True, "pid": 9, "quitting": quitting, "children": children})

    def test_a_running_job_has_its_pid_and_state(self):
        self.assertEqual(self.state(), wd.Process(True, 4593, "running"))

    def test_one_that_waits_to_be_started_again_is_not_running(self):
        self.assertEqual(self.state(pid=None, state="waiting"), wd.Process(True, None, "waiting"))

    def test_one_that_was_stopped_is_left_alone(self):
        self.assertFalse(self.state(wanted=False, pid=None, state="stopped").loaded)
        self.assertFalse(self.state("local.unknown").loaded)

    def test_the_app_itself_runs_when_it_answers(self):
        self.assertEqual(self.state(UI.label), wd.Process(True, 9, "running"))

    def test_an_app_that_does_not_answer_or_is_quitting_is_not_judged(self):
        def gone(*a, **k):
            raise ConnectionRefusedError
        self.assertIsNone(wd.process_state(SERVICE.label, ask=gone))
        self.assertIsNone(self.state(quitting=True))

    def test_a_restart_is_asked_of_the_app(self):
        asked = []
        self.assertIsNone(wd.restart(NOTES.label, ask=lambda *a: asked.append(a) or {"ok": True}))
        self.assertEqual(asked, [("restart", NOTES.label)])
        self.assertEqual(wd.restart(NOTES.label, ask=lambda *a: {"ok": False, "error": "no"}), "no")


class Probes(unittest.TestCase):
    def test_the_service_must_answer_with_its_health_json(self):
        spec = SERVICE
        self.assertEqual(wd.probe(spec, lambda *a, **k: HEALTH_OK), (True, "answering"))
        ok, detail = wd.probe(spec, lambda *a, **k: (200, "<html>not dispatch</html>", None))
        self.assertFalse(ok)
        self.assertIn("not with /health", detail)

    def test_a_hung_or_refused_probe_is_a_failure_with_the_reason(self):
        self.assertEqual(wd.probe(SERVICE, lambda *a, **k: HUNG), (False, "no reply in 5 s"))
        self.assertEqual(wd.probe(NOTES, lambda *a, **k: REFUSED), (False, "not answering (connection refused)"))

    def test_an_http_error_is_a_failure(self):
        self.assertEqual(wd.probe(NOTES, lambda *a, **k: (500, "", None)), (False, "HTTP 500"))

    def test_the_menu_bar_app_has_no_probe(self):
        self.assertIsNone(wd.probe(UI, lambda *a, **k: HUNG))

    def test_fetch_turns_a_timeout_into_no_reply(self):
        import socket
        import urllib.error

        def timeout(req, timeout):
            raise urllib.error.URLError(socket.timeout("timed out"))
        self.assertEqual(wd.fetch("http://x/", timeout=5, opener=timeout), (None, "", "no reply in 5 s"))

    def test_busy_means_speaking_queued_or_in_a_voice_session(self):
        self.assertEqual(wd.busy_reason({"tts": {"speaking": True}}), "speaking")
        self.assertEqual(wd.busy_reason({"tts": {"queued": 2}}), "speech queued")
        self.assertEqual(wd.busy_reason({"voice": {"state": "listening"}}), "in a voice session")
        self.assertIsNone(wd.busy_reason({"tts": {"speaking": False, "queued": 0}, "voice": {"state": "idle"}}))
        self.assertIsNone(wd.busy_reason(None), "an unknown status counts as not busy (a hung service is restarted)")


class Thresholds(TmpMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.w = self.make_watchdog()
        self.warm(self.w)

    def test_nothing_is_restarted_before_the_fourth_failed_check(self):
        self.f.answers[HEALTH] = HUNG
        self.run_ticks(self.w, wd.FAILS_BEFORE_RESTART - 1)
        self.assertEqual(self.f.kicks, [])
        self.run_ticks(self.w, 1)
        self.assertEqual([label for label, _ in self.f.kicks], [SERVICE.label])

    def test_one_good_check_starts_the_count_again(self):
        self.f.answers[HEALTH] = HUNG
        self.run_ticks(self.w, 3)
        self.f.answers[HEALTH] = HEALTH_OK
        self.run_ticks(self.w, 1)
        self.f.answers[HEALTH] = HUNG
        self.run_ticks(self.w, 3)
        self.assertEqual(self.f.kicks, [])

    def test_a_job_that_is_not_running_is_restarted_after_the_same_count(self):
        self.f.jobs[NOTES.label] = wd.Process(True, None, "waiting")
        self.run_ticks(self.w, wd.FAILS_BEFORE_RESTART - 1)
        self.assertEqual(self.f.kicks, [])
        self.run_ticks(self.w, 1)
        self.assertEqual([label for label, _ in self.f.kicks], [NOTES.label])

    def test_the_notes_viewer_is_probed_at_healthz(self):
        self.f.answers[NOTES_URL] = REFUSED
        self.run_ticks(self.w, wd.FAILS_BEFORE_RESTART)
        self.assertEqual([label for label, _ in self.f.kicks], [NOTES.label])

    def test_a_healthy_job_is_never_restarted(self):
        self.run_ticks(self.w, 50)
        self.assertEqual(self.f.kicks, [])
        self.assertEqual(self.w.states[SERVICE.label].summary, "ok")


class Grace(TmpMixin, unittest.TestCase):
    def test_failures_inside_the_startup_grace_are_logged_but_not_counted(self):
        w = self.make_watchdog()
        self.f.answers[HEALTH] = HUNG
        start = self.f.now
        # the service's grace is 120 s: checks at 15 s steps inside it, then the count starts
        self.run_ticks(w, 7)  # 105 s, all inside the grace
        self.assertEqual(self.f.kicks, [])
        self.assertEqual(w.states[SERVICE.label].fails, 0)
        self.assertTrue(any("starting: inside its 120 s grace" in t for t in w.log.texts("warning")))
        self.run_ticks(w, 12)
        self.assertTrue(self.f.kicks, "a hang after the grace is restarted")
        restarted_at = self.f.kicks[0][1]
        self.assertGreaterEqual(restarted_at - start, 120 + (wd.FAILS_BEFORE_RESTART - 1) * wd.INTERVAL_SEC)

    def test_a_new_process_gets_its_own_grace(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.run_ticks(w, 3)  # counted: 3 of 4
        self.f.running(SERVICE.label, pid=555)  # someone restarted it: a new process
        self.run_ticks(w, 6)  # inside the new process's grace: nothing counted
        self.assertEqual(self.f.kicks, [])
        self.assertEqual(w.states[SERVICE.label].fails, 0)


class Backoff(TmpMixin, unittest.TestCase):
    def test_repeated_restarts_wait_longer_each_time(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[HEALTH] = HUNG  # the fake's process never changes, so each restart is followed by failures again
        self.run_ticks(w, 400)
        times = [t for _, t in self.f.kicks]
        self.assertGreaterEqual(len(times), 3)
        gaps = [b - a for a, b in zip(times, times[1:])]
        for i, gap in enumerate(gaps[:4]):
            expected = min(wd.BACKOFF_MAX_SEC, wd.BACKOFF_BASE_SEC * 2 ** i)
            self.assertGreaterEqual(gap, expected - wd.INTERVAL_SEC, f"gap {i} is {gap} s")
        self.assertEqual(gaps, sorted(gaps), "each wait is at least as long as the last")
        self.assertTrue(any("restart held until" in t for t in w.log.texts("info")))

    def test_the_backoff_is_reset_after_the_job_has_been_healthy(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART)
        self.assertEqual(w.states[SERVICE.label].restarts, 1)
        self.f.answers[HEALTH] = HEALTH_OK
        self.run_ticks(w, int(wd.STABLE_SEC // wd.INTERVAL_SEC) + 2)
        self.assertEqual(w.states[SERVICE.label].restarts, 0)


class Deferral(TmpMixin, unittest.TestCase):
    def test_a_service_that_is_speaking_is_not_restarted_until_the_cap(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.f.answers[STATUS] = (200, status_json(speaking=True), None)
        start = self.f.now
        self.run_ticks(w, 40)  # 10 min
        self.assertEqual(self.f.kicks, [], "not restarted while speaking")
        self.assertTrue(any("restart deferred while speaking" in t for t in w.log.texts("info")))
        self.run_ticks(w, 60)  # past the 20 min cap
        self.assertTrue(self.f.kicks)
        self.assertGreaterEqual(self.f.kicks[0][1] - start, wd.DEFER_MAX_SEC)
        self.assertTrue(any("restarting anyway" in t for t in w.log.texts("warning")))

    def test_a_voice_session_defers_the_restart(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.f.answers[STATUS] = (200, status_json(voice="listening"), None)
        self.run_ticks(w, 10)
        self.assertEqual(self.f.kicks, [])

    def test_a_status_that_does_not_answer_is_a_hung_service_and_is_restarted(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.f.answers[STATUS] = HUNG
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART)
        self.assertEqual([label for label, _ in self.f.kicks], [SERVICE.label])


class Speech(TmpMixin, unittest.TestCase):
    def test_a_kokoro_that_failed_to_load_is_a_failure(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[STATUS] = (200, status_json(ready=False, load_error="no network"), None)
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART)
        self.assertEqual([label for label, _ in self.f.kicks], [SERVICE.label])
        self.assertIn("Kokoro failed to load", w.states[SERVICE.label].detail)

    def test_a_kokoro_still_loading_long_after_start_is_a_failure_but_a_slow_start_is_not(self):
        w = self.make_watchdog()  # no warm-up here: the first check is the start
        self.f.answers[STATUS] = (200, status_json(ready=False), None)
        self.run_ticks(w, 10)  # 150 s after the first sight: still loading, under the 5 min limit
        self.assertEqual(self.f.kicks, [])
        self.run_ticks(w, 20)  # past 5 min
        self.assertTrue(self.f.kicks)


class Audio(TmpMixin, unittest.TestCase):
    def endpoints(self, state, message):
        return [{"id": "office", "input": {"selected": "USB Mic", "state": state, "message": message},
                 "output": {"selected": "Speaker", "state": "ok", "message": "playing"}}]

    def test_a_mic_stuck_reconnecting_gets_an_audio_restart_not_a_service_restart(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[STATUS] = (200, status_json(endpoints=self.endpoints("reconnecting",
                                                                            "USB Mic: no audio callback. Retrying.")), None)
        self.run_ticks(w, 10)  # 150 s stuck: past the 120 s limit
        self.assertEqual(len(self.f.audio_posts), 1)
        self.assertEqual(self.f.kicks, [])
        self.run_ticks(w, 20)  # still stuck, but the next audio restart waits for its backoff
        self.assertEqual(len(self.f.audio_posts), 1)
        self.run_ticks(w, 60)  # 15 min on: the backoff has passed, and it is still stuck
        self.assertGreaterEqual(len(self.f.audio_posts), 2)
        self.assertEqual(self.f.kicks, [])

    def test_a_mic_that_is_not_connected_is_logged_and_not_restarted(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[STATUS] = (200, status_json(endpoints=self.endpoints(
            "reconnecting", "EMEET OfficeCore M0 Plus not connected. Retrying.")), None)
        self.run_ticks(w, 30)
        self.assertEqual(self.f.audio_posts, [])
        self.assertEqual(self.f.kicks, [])
        self.assertTrue(any("is missing" in t for t in w.log.texts("warning")))

    def test_a_recovered_device_clears_its_timer(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[STATUS] = (200, status_json(endpoints=self.endpoints("reconnecting", "x. Retrying.")), None)
        self.run_ticks(w, 6)  # 90 s: under the limit
        self.f.answers[STATUS] = (200, status_json(endpoints=self.endpoints("ok", "listening")), None)
        self.run_ticks(w, 2)
        self.f.answers[STATUS] = (200, status_json(endpoints=self.endpoints("reconnecting", "x. Retrying.")), None)
        self.run_ticks(w, 6)  # a new episode: 90 s again, no restart yet
        self.assertEqual(self.f.audio_posts, [])


class Quit(TmpMixin, unittest.TestCase):
    def test_jobs_that_were_stopped_are_never_started(self):
        w = self.make_watchdog()
        for label in (SERVICE.label, NOTES.label, UI.label):
            self.f.quit.add(label)
        self.f.answers[HEALTH] = HUNG
        self.f.answers[NOTES_URL] = REFUSED
        self.run_ticks(w, 200)  # about 50 min
        self.assertEqual(self.f.kicks, [])
        self.assertEqual(self.f.audio_posts, [])
        loaded_lines = [t for t in w.log.texts("info") if "was stopped by hand" in t]
        self.assertEqual(len(loaded_lines), 3, "one line per job, not one per check")

    def test_a_job_quit_during_the_check_is_not_brought_back(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        # The service is quit in the middle of the fourth failed check (after its probe): the restart is decided,
        # then the app says it is stopped, and the watchdog must not have it restarted.
        self.f.health_calls = 0
        self.f.quit_on_health_call = wd.FAILS_BEFORE_RESTART
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART)
        self.assertEqual(self.f.kicks, [])
        self.assertTrue(any("stopped since the check" in t for t in w.log.texts("info")))

    def test_a_job_that_is_started_again_is_watched_again(self):
        w = self.make_watchdog()
        self.f.quit.add(NOTES.label)
        self.run_ticks(w, 2)
        self.f.quit.discard(NOTES.label)
        self.warm(w)
        self.f.answers[NOTES_URL] = REFUSED
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART)
        self.assertEqual([label for label, _ in self.f.kicks], [NOTES.label])


class Actions(TmpMixin, unittest.TestCase):
    def test_a_dry_run_logs_the_restart_and_restarts_nothing(self):
        w = self.make_watchdog(act=False)
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART)
        self.assertEqual(self.f.kicks, [])
        self.assertTrue(any(t.startswith("dry run: would restart local.dispatch") for t in w.log.texts("warning")))
        with open(os.path.join(self.tmp, "watchdog.json")) as f:
            self.assertTrue(json.load(f)["dry_run"])

    def test_every_action_is_logged_and_the_state_is_written(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART)
        self.assertTrue(any(t.startswith("restarting local.dispatch: ") for t in w.log.texts("warning")))
        state = wd.read_state(os.path.join(self.tmp, "watchdog.json"))
        self.assertEqual(state["last_action"]["what"], "restart")
        self.assertEqual(state["last_action"]["label"], SERVICE.label)
        self.assertEqual(state["jobs"][SERVICE.label]["summary"], "failing")

    def test_a_restart_the_app_refuses_is_logged(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.f.kick_result = "Dispatch is quitting"
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART)
        self.assertTrue(any("restart of local.dispatch failed" in t for t in w.log.texts("warning")))

    def test_summary_for_make_status(self):
        w = self.make_watchdog()
        self.f.now += 300
        self.run_ticks(w, 1)
        text = wd.summary(os.path.join(self.tmp, "watchdog.json"), now=self.f.now)
        self.assertIn("watchdog: checked 0 s ago", text)
        self.assertIn("local.dispatch ok", text)
        self.assertEqual(wd.summary(os.path.join(self.tmp, "missing.json")), "watchdog: not reporting (make watchdog-restart)")


class StatusLine(unittest.TestCase):
    def write(self, tmp, **fields):
        path = os.path.join(tmp, "watchdog.json")
        with open(path, "w") as f:
            json.dump({"checked": 1000.0, "interval": wd.INTERVAL_SEC, "dry_run": False,
                       "jobs": {"local.dispatch": {"summary": "ok"}}, "last_action": None, **fields}, f)
        return path

    def test_no_file_is_a_warning_with_the_fix(self):
        it = status.watchdog_check(path="/nonexistent/watchdog.json", now=1000.0)
        self.assertEqual((it["group"], it["status"]), ("Watchdog", WARN))
        self.assertIn("make watchdog-restart", it["detail"])

    def test_a_fresh_check_with_every_job_fine_is_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            it = status.watchdog_check(path=self.write(tmp), now=1005.0)
        self.assertEqual(it["status"], OK)
        self.assertIn("checks every 15 s, last 5 s ago", it["detail"])

    def test_a_check_that_is_too_old_means_it_has_stopped(self):
        with tempfile.TemporaryDirectory() as tmp:
            it = status.watchdog_check(path=self.write(tmp), now=1000.0 + 3 * wd.INTERVAL_SEC + 1)
        self.assertEqual(it["status"], WARN)
        self.assertIn("it has stopped", it["detail"])

    def test_a_failing_job_and_the_last_action_are_shown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, jobs={"local.dispatch": {"summary": "failing"}},
                              last_action={"at": 900.0, "what": "restart", "label": "local.dispatch",
                                           "reason": "not answering: no reply in 5 s"})
            it = status.watchdog_check(path=path, now=1005.0)
        self.assertEqual(it["status"], WARN)
        self.assertIn("local.dispatch failing", it["detail"])
        self.assertIn("last 1 min ago: restart local.dispatch (not answering: no reply in 5 s)", it["detail"])


class Events(TmpMixin, unittest.TestCase):
    """The events file the Activity tab reads: what each check, action and recovery is, and the status report (written on
    a change, and as an hourly heartbeat, not on every check)."""

    def events(self):
        return wd.read_events(os.path.join(self.tmp, "events.jsonl"))

    def of(self, kind):
        return [e for e in self.events() if e["kind"] == kind]

    def test_each_failed_check_and_the_restart_are_events_of_their_kind(self):
        w = self.make_watchdog(events=True)
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART)
        self.assertEqual(sum(1 for e in self.of("check") if e["level"] == "warning"), wd.FAILS_BEFORE_RESTART)
        restarts = self.of("action")
        self.assertEqual(len(restarts), 1)
        self.assertEqual((restarts[0]["what"], restarts[0]["label"], restarts[0]["level"]),
                         ("restart", SERVICE.label, "warning"))

    def test_a_recovery_is_an_event(self):
        w = self.make_watchdog(events=True)
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.run_ticks(w, 2)
        self.f.answers[HEALTH] = HEALTH_OK
        self.run_ticks(w, 1)
        self.assertTrue(any("fine again after 2 failed check(s)" in e["text"] for e in self.of("recovery")))

    def test_a_status_report_on_change_and_a_heartbeat_not_every_check(self):
        w = self.make_watchdog(events=True)
        self.warm(w)  # the first check writes the first report
        reports = self.of("report")
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["text"].startswith("status: local.dispatch ok; local.dispatch-notes ok"))
        self.run_ticks(w, 10)  # nothing changed: no report
        self.assertEqual(len(self.of("report")), 1)
        self.f.answers[HEALTH] = HUNG
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART - 1)  # local.dispatch goes failing: a report
        self.assertEqual(len(self.of("report")), 2)
        self.assertIn("local.dispatch failing (not answering: no reply in 5 s)", self.of("report")[-1]["text"])
        self.f.now += wd.HEARTBEAT_SEC
        self.run_ticks(w, 1)
        self.assertEqual(len(self.of("report")), 3)
        self.assertTrue(self.of("report")[-1]["text"].startswith("status (heartbeat): "))

    def test_a_failed_restart_is_an_error_event(self):
        w = self.make_watchdog(events=True)
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.f.kick_result = "Dispatch is quitting"
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART)
        errors = self.of("error")
        self.assertEqual(len(errors), 1)
        self.assertIn("restart of local.dispatch failed: Dispatch is quitting", errors[0]["text"])

    def test_an_audio_restart_is_an_action_with_its_own_what(self):
        w = self.make_watchdog(events=True)
        self.warm(w)
        self.f.answers[STATUS] = (200, status_json(endpoints=[{"id": "office", "input": {
            "state": "reconnecting", "message": "USB Mic: no audio callback. Retrying.", "selected": "USB Mic"}}]), None)
        self.run_ticks(w, 10)
        actions = self.of("action")
        self.assertEqual([(e["what"], e["label"]) for e in actions], [("audio restart", SERVICE.label)])

    def test_a_watchdog_without_an_events_file_writes_none(self):
        w = self.make_watchdog()
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "events.jsonl")))
        self.assertTrue(self.f.kicks)

    def test_the_events_file_is_trimmed_to_the_last_days_and_lines(self):
        path = os.path.join(self.tmp, "events.jsonl")
        with mock.patch.object(wd, "EVENTS_TRIM_BYTES", 1), mock.patch.object(wd, "EVENTS_MAX", 3):
            wd.record(path, "info", "state", "old", now=1000.0)
            later = 1000.0 + 3 * 86400
            for i in range(5):
                wd.record(path, "info", "state", f"new {i}", now=later + i)
        self.assertEqual([e["text"] for e in wd.read_events(path)], ["new 2", "new 3", "new 4"])

    def test_read_events_skips_lines_that_do_not_parse(self):
        path = os.path.join(self.tmp, "events.jsonl")
        with open(path, "w") as f:
            f.write('{"t": 1, "kind": "check", "text": "ok"}\nnot json\n5\n{"no": "time"}\n')
        self.assertEqual([e["text"] for e in wd.read_events(path)], ["ok"])
        self.assertEqual(wd.read_events(os.path.join(self.tmp, "missing.jsonl")), [])

    def test_restarts_are_counted_per_job_over_the_last_day(self):
        now = 200_000.0
        events = [
            {"t": now - 86400 - 5, "kind": "action", "what": "restart", "label": SERVICE.label},  # a day and more ago
            {"t": now - 100, "kind": "action", "what": "restart", "label": SERVICE.label},
            {"t": now - 90, "kind": "action", "what": "audio restart", "label": SERVICE.label},
            {"t": now - 80, "kind": "action", "what": "restart", "label": NOTES.label},
            {"t": now - 70, "kind": "check", "what": "restart", "label": SERVICE.label},  # not an action
        ]
        self.assertEqual(wd.restart_counts(events, now), {
            SERVICE.label: {"restart": 1, "audio restart": 1}, NOTES.label: {"restart": 1, "audio restart": 0}})


class ActivityRoute(TmpMixin, unittest.TestCase):
    """GET /v1/watchdog, which the Activity tab reads: the state, the events and the restarts of the last day."""

    def test_the_record_is_served_with_its_events_and_restart_counts(self):
        from types import SimpleNamespace
        from fastapi.testclient import TestClient
        from dispatch.web import create_app

        w = self.make_watchdog(events=True)
        self.warm(w)
        self.f.answers[HEALTH] = HUNG
        self.run_ticks(w, wd.FAILS_BEFORE_RESTART)
        events_path = os.path.join(self.tmp, "events.jsonl")
        state_path = os.path.join(self.tmp, "watchdog.json")
        with mock.patch.object(wd, "EVENTS_PATH", events_path), mock.patch.object(wd, "STATE_PATH", state_path):
            body = TestClient(create_app(SimpleNamespace())).get("/v1/watchdog?limit=2").json()
        self.assertEqual(body["state"]["jobs"][SERVICE.label]["summary"], "failing")
        self.assertEqual(len(body["events"]), 2, "the limit keeps the newest")
        self.assertEqual(body["restarts"], {SERVICE.label: {"restart": 1, "audio restart": 0}})

    def test_no_record_yet_is_no_state_and_no_events(self):
        from types import SimpleNamespace
        from fastapi.testclient import TestClient
        from dispatch.web import create_app

        with mock.patch.object(wd, "EVENTS_PATH", os.path.join(self.tmp, "none.jsonl")), \
                mock.patch.object(wd, "STATE_PATH", os.path.join(self.tmp, "none.json")):
            body = TestClient(create_app(SimpleNamespace())).get("/v1/watchdog").json()
        self.assertIsNone(body["state"])
        self.assertEqual((body["events"], body["restarts"]), ([], {}))


class Config(unittest.TestCase):
    def test_the_watchdog_does_not_watch_itself(self):
        self.assertEqual([s.label for s in wd.JOBS], [supervisor.SERVICE, supervisor.NOTES, supervisor.APP])


if __name__ == "__main__":
    unittest.main()
