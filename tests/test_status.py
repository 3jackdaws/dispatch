"""The Status tab's checks (status.py): each check's ok, warn or down from fakes (launchctl, the service's state, the log
file, HTTP), the grouping and counts, and the cache. No network, no launchd, no audio device.
"""
import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from dispatch import status
from dispatch.status import DOWN, OK, WARN


class Result:
    def __init__(self, returncode=0, stdout=""):
        self.returncode, self.stdout = returncode, stdout


LOADED = """gui/501/local.dispatch = {
	state = running
	pid = 4593
	last exit code = (never exited)
}"""


class LaunchJobs(unittest.TestCase):
    def check(self, stdout, returncode=0):
        return status.launchd_check("local.dispatch", run=lambda *a, **k: Result(returncode, stdout))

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

    def test_a_job_that_is_not_loaded_is_warn_as_the_app_runs_without_it(self):
        it = self.check("", returncode=113)
        self.assertEqual(it["status"], WARN)
        self.assertIn("not loaded", it["detail"])

    def test_launchctl_that_hangs_is_down_not_an_exception(self):
        def hang(*a, **k):
            raise status.subprocess.TimeoutExpired("launchctl", 2)
        it = status.launchd_check("local.x", run=hang)
        self.assertEqual(it["status"], DOWN)


class Children(unittest.TestCase):
    """The app's children, from what it answers on its socket."""

    def check(self, **fields):
        c = {"name": "local.dispatch", "state": "running", "wanted": True, "pid": 7, "started": 900.0, "crashes": 0,
             "last_exit": None, "last_exit_at": None, "next_at": None, "error": None, **fields}
        it, = status.children_checks(now=1000.0, ask=lambda *a, **k: {"children": [c]})
        self.assertEqual((it["group"], it["name"]), ("App", "local.dispatch"))
        return it["status"], it["detail"]

    def test_running(self):
        self.assertEqual(self.check(), (OK, "running, pid 7, up 1 min"))

    def test_one_that_ended_by_itself_is_a_warning_for_an_hour(self):
        self.assertEqual(self.check(last_exit=-9, last_exit_at=950.0),
                         (WARN, "running, pid 7, up 1 min; ended by itself 50 s ago, last exit code -9"))
        self.assertEqual(self.check(last_exit=-9, last_exit_at=950.0 - status.EXIT_SHOWN_SEC)[0], OK)

    def test_stopped_and_waiting(self):
        got = self.check(state="stopped", wanted=False, pid=None)
        self.assertEqual(got[0], DOWN)
        self.assertIn("stopped by hand", got[1])
        self.assertEqual(self.check(state="waiting", pid=None, next_at=1008.0), (DOWN, "not running, starting again in 8 s"))

    def test_no_app(self):
        def gone(*a, **k):
            raise ConnectionRefusedError("refused")
        it, = status.children_checks(ask=gone)
        self.assertEqual(it["status"], WARN)


class NotesSiteOff(unittest.TestCase):
    """Switched off (notes.site_on), the companion site isn't a failure, whatever its address answers."""

    def check(self, code, on=False):
        settings = {"notes": {"site": "https://notes.example.com", "site_on": on}}
        it, = status.notes_public_checks(settings, probe=lambda *a, **k: (code, None if code else "timed out"))
        return it["status"], it["detail"]

    def test_refused_or_unreachable_is_as_it_should_be(self):
        for code in (403, 502, 530, None):
            self.assertEqual(self.check(code), (OK, "switched off: only this Mac can open it"))
        self.assertEqual(self.check(None, on=True)[0], DOWN)

    def test_a_site_that_still_answers_is_said(self):
        for code in (200, 401):
            self.assertEqual(self.check(code)[0], WARN)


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


def endpoint_svc(endpoints, audio_eps=(), browsers=None, trouble=None):
    cfg = {"endpoints": endpoints}
    return SimpleNamespace(config=SimpleNamespace(get=lambda: cfg),
                           audio=SimpleNamespace(status=lambda: {"endpoints": list(audio_eps)}),
                           browsers=browsers or {}, pipe_trouble=lambda eid: trouble)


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

    def test_failed_voice_input_says_why_and_when_it_starts_again(self):
        for kind in ("local", "web"):
            it, = status.endpoint_checks(endpoint_svc([ep("k", "Kitchen", kind)], trouble={"reason": "KeyError: 'x'", "retry_in": 7.6}))
            self.assertEqual((it["status"], it["detail"]), (DOWN, "voice input failed (KeyError: 'x'): starting again in 8 s"))
            it, = status.endpoint_checks(endpoint_svc([ep("k", "Kitchen", kind)], trouble={"reason": "KeyError: 'x'", "retry_in": None}))
            self.assertEqual(it["status"], WARN)
            self.assertIn("running again", it["detail"])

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

    def public(self, site, *answer):
        self.asked = []
        return status.notes_public_checks({"notes": {"site": site}}, lambda url, **k: self.asked.append(url) or answer)

    def test_the_public_site_is_ok_with_401_and_down_when_unreachable(self):
        it, = self.public("https://notes.example.com", 401, None)
        self.assertEqual((it["name"], it["status"]), ("Public (notes.example.com)", OK))
        self.assertIn("401", it["detail"])
        self.assertEqual(self.asked, ["https://notes.example.com/"])
        self.assertEqual(self.public("https://notes.example.com", None, "timed out")[0]["status"], DOWN)
        self.assertEqual(self.public("https://notes.example.com", 502, None)[0]["status"], WARN)

    def test_a_notes_folder_that_isnt_there_is_said(self):
        with mock.patch.dict(os.environ, {"NOTES_VIEWER_ROOT": ""}):
            it, = status.folder_checks({"notes": {"folder": "/no/such/notes"}})
            self.assertIn("/no/such/notes", it["detail"])
            self.assertEqual(status.folder_checks({"notes": {"folder": "/tmp"}}), [])

    def test_the_public_site_is_left_out_when_unset_and_not_asked_when_unusable(self):
        self.assertEqual((self.public("", 401, None), self.asked), ([], []))
        it, = self.public("http://notes.example.com", 401, None)
        self.assertEqual((it["status"], self.asked), (WARN, []))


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
            it = status.home_check({"home": {"url": "http://ha.local:8123/"}}, probe=probe, token_file=tok)
        self.assertEqual(it["status"], OK)
        self.assertEqual(seen["headers"], {"Authorization": "Bearer abc"})
        self.assertLessEqual(seen["timeout"], 5)
        self.assertEqual(seen["url"], "http://ha.local:8123/api/")

    def test_a_refused_token_and_no_token_are_warn_and_no_answer_is_down(self):
        with tempfile.TemporaryDirectory() as d:
            tok = os.path.join(d, "token.txt")
            with open(tok, "w") as f:
                f.write("x")
            self.assertEqual(status.home_check({"home": {"url": "http://h"}}, lambda *a, **k: (401, None), tok)["status"], WARN)
            self.assertEqual(status.home_check({"home": {"url": "http://h"}}, lambda *a, **k: (None, "down"), tok)["status"], DOWN)
            self.assertEqual(status.home_check({"home": {"url": "http://h"}}, lambda *a, **k: (200, None), os.path.join(d, "none"))["status"], WARN)


    def test_the_usual_address_when_none_is_set_and_an_unusable_one_is_said(self):
        with mock.patch.dict(os.environ, {"DISPATCH_HOME_URL": ""}):
            self.assertEqual(status.home_check({}, lambda *a, **k: (200, None), "/none")["name"], "http://homeassistant.local:8123")
            it = status.home_check({"home": {"url": "ha.local"}}, None, "/none")
        self.assertEqual(it["status"], WARN)
        self.assertIn("http:// or https://", it["detail"])


class Log(unittest.TestCase):
    def test_errors_and_warnings_of_the_last_hour_are_counted_and_the_last_three_shown(self):
        now = time.time()
        fresh = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 60))
        old = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 7200))
        lines = [
            f"{old} ERROR   dispatch.x: ancient",
            f"{fresh} INFO    dispatch.x: fine",
            f"{fresh} WARNING dispatch.audio: input reconnecting: Mic disconnected",
            f"{fresh} ERROR   dispatch.tts: job failed",
            f"{fresh} ERROR   dispatch.web: boom",
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "dispatch.log")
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
        svc = SimpleNamespace(started=time.time(), config=SimpleNamespace(get=dict))
        with mock.patch.object(status, "launchd_check", return_value=status.item("App", "x", OK, "")), \
                mock.patch.object(status, "children_checks", return_value=[]), \
                mock.patch.object(status, "service_checks", side_effect=RuntimeError("bad state")), \
                mock.patch.object(status, "notes_local_check", return_value=status.item("Notes viewer", "l", OK, "")), \
                mock.patch.object(status, "notes_public_checks", return_value=[status.item("Notes viewer", "p", OK, "")]), \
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
