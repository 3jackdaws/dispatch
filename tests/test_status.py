"""The Status tab's checks (status.py): each check's ok, warn or down from fakes (launchctl, the service's state, the log
file, HTTP), the grouping and counts, and the cache. No network, no launchd, no audio device.
"""
import json
import os
import queue
import tempfile
import time
import unittest
import urllib.error
from types import SimpleNamespace
from unittest import mock

from voice_agent import status
from voice_agent.status import DOWN, OK, WARN


class Result:
    def __init__(self, returncode=0, stdout=""):
        self.returncode, self.stdout = returncode, stdout


LOADED = """gui/501/local.voice-agent = {
	state = running
	pid = 4593
	last exit code = (never exited)
}"""


class LaunchJobs(unittest.TestCase):
    def check(self, stdout, returncode=0):
        return status.launchd_check("local.voice-agent", run=lambda *a, **k: Result(returncode, stdout))

    def test_a_running_job_is_ok_with_its_pid(self):
        it = self.check(LOADED)
        self.assertEqual((it["status"], it["detail"]), (OK, "running, pid 4593"))

    def test_a_loaded_job_that_is_not_running_is_warn(self):
        it = self.check("gui/501/x = {\n\tstate = waiting\n\tlast exit code = 0\n}")
        self.assertEqual(it["status"], WARN)
        self.assertIn("not running", it["detail"])

    def test_a_job_that_failed_last_time_is_flagged(self):
        it = self.check(LOADED.replace("(never exited)", "78"))
        self.assertEqual(it["status"], WARN)
        self.assertIn("last exit code 78", it["detail"])

    def test_a_job_that_is_not_loaded_is_down(self):
        it = self.check("", returncode=113)
        self.assertEqual((it["status"], it["detail"]), (DOWN, "not loaded"))

    def test_launchctl_that_hangs_is_down_not_an_exception(self):
        def hang(*a, **k):
            raise status.subprocess.TimeoutExpired("launchctl", 2)
        it = status.launchd_check("local.x", run=hang)
        self.assertEqual(it["status"], DOWN)


class Jobs(unittest.TestCase):
    def test_the_projects_jobs_are_checked_even_from_the_app_bundle(self):
        with mock.patch.object(status, "LAUNCHD_DIR", "/nonexistent"):
            self.assertEqual(status.launch_jobs(), sorted(status.LAUNCH_LABELS))


class Summary(unittest.TestCase):
    def test_the_worst_status_wins_and_groups_keep_their_order(self):
        items = [status.item("Logs", "a", OK, ""), status.item("Service", "b", WARN, ""),
                 status.item("Service", "c", OK, ""), status.item("Notes viewer", "d", DOWN, "")]
        s = status.summarise(items)
        self.assertEqual(s["status"], DOWN)
        self.assertEqual(s["counts"], {OK: 2, WARN: 1, DOWN: 1})
        self.assertEqual([g["name"] for g in s["groups"]], ["Service", "Notes viewer", "Logs"])
        self.assertEqual(len(s["groups"][0]["items"]), 2)

    def test_nothing_to_report_is_ok(self):
        self.assertEqual(status.summarise([])["status"], OK)


def endpoint_svc(endpoints, audio_eps=(), browsers=None):
    cfg = {"endpoints": endpoints}
    return SimpleNamespace(config=SimpleNamespace(get=lambda: cfg),
                           audio=SimpleNamespace(status=lambda: {"endpoints": list(audio_eps)}),
                           browsers=browsers or {})


def ep(eid, name, kind="local", enabled=True):
    return {"id": eid, "name": name, "kind": kind, "enabled": enabled}


class Endpoints(unittest.TestCase):
    def test_a_local_endpoint_is_ok_listening_and_warn_while_reconnecting(self):
        aud = {"id": "office", "input": {"state": "ok", "message": "listening on EMEET"},
               "output": {"state": "idle", "message": ""}}
        svc = endpoint_svc([ep("office", "Office")], [aud])
        self.assertEqual(status.endpoint_checks(svc)[0]["status"], OK)
        aud["input"] = {"state": "reconnecting", "message": "EMEET: not connected. Retrying."}
        self.assertEqual(status.endpoint_checks(endpoint_svc([ep("office", "Office")], [aud]))[0]["status"], WARN)

    def test_a_speaker_error_is_down(self):
        aud = {"id": "office", "input": {"state": "ok", "message": "x"}, "output": {"state": "error", "message": "gone"}}
        self.assertEqual(status.endpoint_checks(endpoint_svc([ep("office", "Office")], [aud]))[0]["status"], DOWN)

    def test_a_muted_endpoint_is_warn(self):
        out = status.endpoint_checks(endpoint_svc([ep("office", "Office", enabled=False)]))
        self.assertEqual((out[0]["status"], out[0]["detail"]), (WARN, "muted"))

    def test_a_phone_says_whether_its_page_is_connected(self):
        none = status.endpoint_checks(endpoint_svc([ep("phone", "Phone", "web")]))
        self.assertEqual(none[0]["status"], WARN)
        page = SimpleNamespace(session="abc", continuous=True)
        on = status.endpoint_checks(endpoint_svc([ep("phone", "Phone", "web")], browsers={"phone": page}))
        self.assertEqual(on[0]["status"], OK)
        self.assertIn("listening", on[0]["detail"])


class Notes(unittest.TestCase):
    def test_the_local_viewer_is_ok_when_it_answers(self):
        self.assertEqual(status.notes_local_check(lambda *a, **k: (200, None))["status"], OK)
        self.assertEqual(status.notes_local_check(lambda *a, **k: (None, "refused"))["status"], DOWN)

    def test_the_public_site_is_ok_with_401_and_down_when_unreachable(self):
        it = status.notes_public_check(lambda *a, **k: (401, None))
        self.assertEqual(it["status"], OK)
        self.assertIn("401", it["detail"])
        self.assertEqual(status.notes_public_check(lambda *a, **k: (None, "timed out"))["status"], DOWN)
        self.assertEqual(status.notes_public_check(lambda *a, **k: (502, None))["status"], WARN)


class House(unittest.TestCase):
    def test_the_house_agent_reports_claude_the_mcp_entry_and_its_last_request(self):
        with tempfile.TemporaryDirectory() as d:
            cj = os.path.join(d, "claude.json")
            with open(cj, "w") as f:
                json.dump({"mcpServers": {"home-assistant": {}}}, f)
            with mock.patch.object(status.house, "LAST", {"at": time.time() - 120, "ok": False, "detail": "no answer"}):
                out = status.house_checks(find_claude=lambda: "/usr/local/bin/claude", claude_json=cj)
        by = {i["name"]: i for i in out}
        self.assertEqual(by["claude command"]["status"], OK)
        self.assertEqual(by["Home Assistant MCP server"]["status"], OK)
        self.assertEqual(by["Last request"]["status"], WARN)
        self.assertIn("no answer", by["Last request"]["detail"])

    def test_no_claude_and_no_entry_are_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            cj = os.path.join(d, "claude.json")
            with open(cj, "w") as f:
                json.dump({"mcpServers": {}}, f)
            out = status.house_checks(find_claude=lambda: None, claude_json=cj)
        by = {i["name"]: i for i in out}
        self.assertEqual(by["claude command"]["status"], DOWN)
        self.assertEqual(by["Home Assistant MCP server"]["status"], WARN)


class HomeAssistant(unittest.TestCase):
    def test_the_token_is_sent_and_the_answer_decides(self):
        seen = {}

        def probe(url, method="GET", timeout=0, headers=None):
            seen.update(url=url, headers=headers, timeout=timeout)
            return 200, None
        with tempfile.TemporaryDirectory() as d:
            tok = os.path.join(d, "token.txt")
            with open(tok, "w") as f:
                f.write("abc\n")
            it = status.home_check(probe=probe, token_file=tok, url="http://ha.local:8123/")
        self.assertEqual(it["status"], OK)
        self.assertEqual(seen["headers"], {"Authorization": "Bearer abc"})
        self.assertLessEqual(seen["timeout"], 5)
        self.assertEqual(seen["url"], "http://ha.local:8123/api/")

    def test_a_refused_token_and_no_token_are_warn_and_no_answer_is_down(self):
        with tempfile.TemporaryDirectory() as d:
            tok = os.path.join(d, "token.txt")
            with open(tok, "w") as f:
                f.write("x")
            self.assertEqual(status.home_check(lambda *a, **k: (401, None), tok, "http://h")["status"], WARN)
            self.assertEqual(status.home_check(lambda *a, **k: (None, "down"), tok, "http://h")["status"], DOWN)
            self.assertEqual(status.home_check(lambda *a, **k: (200, None), os.path.join(d, "none"), "http://h")["status"], WARN)


class Log(unittest.TestCase):
    def test_errors_and_warnings_of_the_last_hour_are_counted_and_the_last_three_shown(self):
        now = time.time()
        fresh = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 60))
        old = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 7200))
        lines = [
            f"{old} ERROR   voice_agent.x: ancient",
            f"{fresh} INFO    voice_agent.x: fine",
            f"{fresh} WARNING voice_agent.audio: input reconnecting: Mic disconnected",
            f"{fresh} ERROR   voice_agent.tts: job failed",
            f"{fresh} ERROR   voice_agent.web: boom",
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "voice-agent.log")
            with open(path, "w") as f:
                f.write("\n".join(lines) + "\n")
            it = status.log_check(path, now=now)
        self.assertEqual(it["status"], WARN)
        self.assertIn("2 errors, 1 warning in the last hour", it["detail"])
        self.assertEqual(len(it["recent"]), 3)
        self.assertIn("boom", it["recent"][-1])

    def test_no_errors_is_ok(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "l.log")
            open(path, "w").close()
            self.assertEqual(status.log_check(path)["status"], OK)

    def test_an_unreadable_log_is_warn(self):
        self.assertEqual(status.log_check("/nonexistent/voice.log")["status"], WARN)


class Build(unittest.TestCase):
    def test_a_check_that_raises_is_one_down_line_and_the_cache_is_reused(self):
        svc = SimpleNamespace(started=time.time())
        with mock.patch.object(status, "launch_jobs", return_value=[]), \
                mock.patch.object(status, "service_checks", side_effect=RuntimeError("bad state")), \
                mock.patch.object(status, "notes_local_check", return_value=status.item("Notes viewer", "l", OK, "")), \
                mock.patch.object(status, "notes_public_check", return_value=status.item("Notes viewer", "p", OK, "")), \
                mock.patch.object(status, "house_checks", return_value=[]), \
                mock.patch.object(status, "home_check", return_value=status.item("Home Assistant", "h", OK, "")), \
                mock.patch.object(status, "log_check", return_value=status.item("Logs", "log", OK, "")):
            status._cache.update(at=0.0, value=None)
            first = status.collect(svc)
            again = status.collect(svc)
        self.assertIs(first, again, "a fresh result is reused")
        broken = [i for g in first["groups"] for i in g["items"] if i["name"] == "service"]
        self.assertEqual(broken[0]["status"], DOWN)
        self.assertIn("bad state", broken[0]["detail"])
        self.assertEqual(first["status"], DOWN)


if __name__ == "__main__":
    unittest.main()
