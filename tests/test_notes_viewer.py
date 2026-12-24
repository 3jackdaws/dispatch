"""Notes viewer: path confinement, listing, transcript reading, token and read-only rules. No audio, no real notes.

Run: .venv/bin/python -m unittest discover -s tests -v
"""
import http.server
import json
import logging
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = Path(tempfile.mkdtemp(prefix="notes-viewer-test-"))
NOTES = TMP / "notes"
PROJECTS = TMP / "projects"
SID = "aaaaaaaa-1111-2222-3333-444444444444"
os.environ["NOTES_VIEWER_ROOT"] = str(NOTES)
os.environ["NOTES_VIEWER_PROJECTS"] = str(PROJECTS)

HOUSE = TMP / "house-projects"  # the house agent's transcripts (its own folder, so the Agent tab can list both)
HSID = "cccccccc-1111-2222-3333-444444444444"
os.environ["NOTES_VIEWER_HOUSE_PROJECTS"] = str(HOUSE)

from dispatch.notes_viewer import agent_view, auth, files, passes, server, voice_control  # noqa: E402


def make_tree():
    (NOTES / "sub").mkdir(parents=True)
    (NOTES / ".claude").mkdir()
    (NOTES / ".claude" / "settings.json").write_text("secret")
    (NOTES / "doc.md").write_text("# Hello\n\n- [x] done\n")
    (NOTES / "sub" / "page.html").write_text("<h1>Page</h1>")
    (NOTES / "sub" / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (NOTES / "sub" / "deep").mkdir()
    (NOTES / "sub" / "deep" / "style.css").write_text("p { color: red }")
    (NOTES / "sub" / "font.woff").write_bytes(b"wOFF fake")
    (NOTES / "blob.bin").write_bytes(b"\x00\x01\x02")
    os.symlink("/etc/hosts", NOTES / "escape")
    os.symlink("/etc/hosts", NOTES / "sub" / "escape")  # out of the folder
    os.symlink("../doc.md", NOTES / "sub" / "up.md")  # inside the folder, but not in sub/
    os.symlink(NOTES / ".claude", NOTES / "hiddenlink")
    PROJECTS.mkdir(exist_ok=True)
    lines = [
        {"type": "ai-title", "aiTitle": "Test session"},
        {"type": "user", "message": {"role": "user", "content": "hi there"}, "timestamp": "2026-12-22T10:00:00Z"},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "Hello **world**"},
            {"type": "tool_use", "id": "x", "name": "Bash", "input": {}}]}, "timestamp": "2026-12-22T10:00:05Z"},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": "ok"}]}},
        {"type": "user", "message": {"role": "user", "content": "<system-reminder>plumbing</system-reminder>"}},
        {"type": "assistant", "isSidechain": True, "message": {"role": "assistant", "content": [{"type": "text", "text": "side"}]}},
    ]
    (PROJECTS / f"{SID}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    HOUSE.mkdir(exist_ok=True)
    house_lines = [
        {"type": "user", "message": {"role": "user", "content": "turn the desk lamp off"}, "timestamp": "2026-12-23T10:00:00Z"},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "The desk lamp is off."}]}, "timestamp": "2026-12-23T10:00:03Z"},
    ]
    (HOUSE / f"{HSID}.jsonl").write_text("\n".join(json.dumps(x) for x in house_lines) + "\n")


make_tree()


class Confinement(unittest.TestCase):
    def test_plain_paths_resolve_inside_the_folder(self):
        self.assertEqual(files.resolve("doc.md"), (NOTES / "doc.md").resolve())
        self.assertEqual(files.resolve(""), NOTES.resolve())

    def test_traversal_is_refused(self):
        for bad in ("..", "../etc/passwd", "sub/../../etc", "sub/..", "a\0b", "sub\\page.html"):
            with self.subTest(bad=bad):
                with self.assertRaises(files.Forbidden):
                    files.resolve(bad)

    def test_absolute_paths_stay_inside_the_folder(self):
        # a leading slash is just a separator here, so /etc/hosts means notes/etc/hosts
        self.assertEqual(files.resolve("/etc/hosts"), (NOTES / "etc" / "hosts").resolve())

    def test_hidden_paths_are_refused(self):
        for bad in (".claude", ".claude/settings.json", "hiddenlink", "hiddenlink/settings.json"):
            with self.subTest(bad=bad):
                with self.assertRaises(files.Forbidden):
                    files.resolve(bad)

    def test_symlink_out_of_the_folder_is_refused(self):
        with self.assertRaises(files.Forbidden):
            files.resolve("escape")

    def test_listing_hides_dotfiles_and_escaping_links(self):
        names = {e["name"] for e in files.list_dir("")["entries"]}
        self.assertEqual(names, {"doc.md", "sub", "blob.bin"})

    def test_listing_is_newest_first(self):
        now = os.path.getmtime(NOTES / "doc.md")
        os.utime(NOTES / "blob.bin", (now + 100, now + 100))
        self.assertEqual(files.list_dir("")["entries"][0]["name"], "blob.bin")
        os.utime(NOTES / "blob.bin", (now - 100, now - 100))

    def test_kinds(self):
        self.assertEqual(files.kind_of(NOTES / "doc.md"), "markdown")
        self.assertEqual(files.kind_of(NOTES / "sub" / "page.html"), "html")
        self.assertEqual(files.kind_of(NOTES / "sub" / "pic.png"), "image")
        self.assertEqual(files.kind_of(NOTES / "blob.bin"), "binary")


class Token(unittest.TestCase):
    def test_created_once_with_private_mode(self):
        path = TMP / "token"
        first = auth.load_or_create(path)
        self.assertEqual(auth.load_or_create(path), first)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertGreaterEqual(len(first), 32)

    def test_compare(self):
        self.assertTrue(auth.matches("abc", "abc"))
        self.assertFalse(auth.matches("abd", "abc"))
        self.assertFalse(auth.matches("", "abc"))


class Transcripts(unittest.TestCase):
    def test_conversation_is_reduced_to_prompts_and_replies(self):
        found = agent_view.session(SID)
        self.assertIsNotNone(found)
        _, body = found
        self.assertEqual(body["title"], "Test session")
        self.assertEqual([t["role"] for t in body["turns"]], ["user", "assistant"])
        self.assertEqual(body["turns"][0]["text"], "hi there")
        self.assertEqual(body["turns"][1]["text"], "Hello **world**")
        self.assertEqual(body["turns"][1]["tools"], 1)

    def test_sessions_list_and_ids_are_checked(self):
        listed = agent_view.list_sessions()["sessions"]
        self.assertEqual([s["id"] for s in listed], [SID])
        self.assertIsNone(agent_view.session("../../etc/passwd"))
        self.assertIsNone(agent_view.session("00000000-0000-0000-0000-000000000000"))


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.token = auth.load_or_create(TMP / "http-token")
        cls.httpd = server.build("127.0.0.1", 0, cls.token)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def request(self, path, method="GET", headers=None):
        req = urllib.request.Request(self.base + path, method=method, headers=headers or {})
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(req) as res:
                return res.status, dict(res.headers), res.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def cookie(self):
        return {"Cookie": f"nv_auth={self.token}"}

    def test_health_needs_no_token(self):
        self.assertEqual(self.request("/healthz")[0], 200)

    def test_everything_else_needs_the_token(self):
        for path in ("/", "/api/list?path=", "/api/raw?path=doc.md", "/api/sessions", f"/api/session/{SID}"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 401)
        self.assertEqual(self.request("/api/list?path=&token=wrong")[0], 401)

    def test_token_in_query_sets_long_lived_cookie(self):
        status, headers, _ = self.request(f"/?token={self.token}")
        self.assertEqual(status, 200)
        cookie = headers.get("Set-Cookie", "")
        self.assertIn(f"nv_auth={self.token}", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("Max-Age=", cookie)

    def test_cookie_works_without_the_query(self):
        self.assertEqual(self.request("/api/list?path=", headers=self.cookie())[0], 200)

    def test_listing_and_raw_files(self):
        status, _, body = self.request("/api/list?path=", headers=self.cookie())
        self.assertEqual(status, 200)
        self.assertIn(b"doc.md", body)
        status, headers, body = self.request("/api/raw?path=doc.md", headers=self.cookie())
        self.assertEqual(status, 200)
        self.assertIn("text/plain", headers["Content-Type"])
        self.assertIn(b"# Hello", body)
        status, headers, _ = self.request("/api/raw?path=sub/page.html", headers=self.cookie())
        self.assertIn("text/html", headers["Content-Type"])
        self.assertIn("frame-ancestors", headers["Content-Security-Policy"])
        status, headers, _ = self.request("/api/raw?path=blob.bin", headers=self.cookie())
        self.assertIn("attachment", headers["Content-Disposition"])

    def test_traversal_over_http_is_refused(self):
        for path in ("../../etc/passwd", "..%2F..%2Fetc%2Fpasswd", ".claude/settings.json", "escape"):
            with self.subTest(path=path):
                self.assertEqual(self.request(f"/api/raw?path={path}", headers=self.cookie())[0], 403)

    def test_writes_are_refused(self):
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            with self.subTest(method=method):
                self.assertEqual(self.request("/api/raw?path=doc.md", method=method, headers=self.cookie())[0], 405)

    def test_session_etag(self):
        status, headers, _ = self.request(f"/api/session/{SID}", headers=self.cookie())
        self.assertEqual(status, 200)
        status, _, _ = self.request(f"/api/session/{SID}", headers={**self.cookie(), "If-None-Match": headers["ETag"]})
        self.assertEqual(status, 304)

    def test_static_files_stay_in_the_static_folder(self):
        self.assertEqual(self.request("/static/app.js", headers=self.cookie())[0], 200)
        self.assertEqual(self.request("/static/../files.py", headers=self.cookie())[0], 404)
        status, headers, _ = self.request("/manifest.webmanifest", headers=self.cookie())
        self.assertEqual(status, 200)
        self.assertIn(f"token={self.token}", json.loads(self.request("/manifest.webmanifest", headers=self.cookie())[2])["start_url"])


class FakeService(http.server.BaseHTTPRequestHandler):
    """Stands in for Dispatch on 127.0.0.1:8881: /health, /status, POST /v1/endpoints/<id>, and the schedule (a1b2c3)."""
    seen = []

    def log_message(self, *args):
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self._send({"ready": True, "voice": "idle", "muted": False})
        if self.path == "/status":
            return self._send({"voice": {"state": "idle", "reason": "", "enabled": True, "muted": False, "loaded": True},
                               "endpoints": [{"id": "office", "name": "Office", "enabled": True, "input": "Mic",
                                              "output": "Speaker", "running": True,
                                              "voice": {"state": "idle"},
                                              "state": {"input": {"message": "listening on Mic"}}}],
                               "audio": {"devices": {"inputs": ["Mic"], "outputs": ["Speaker"]}}})
        if self.path == "/v1/schedule":
            return self._send({"entries": [{"id": "a1b2c3", "kind": "timer", "label": "tea", "endpoint": "office",
                                            "endpoint_name": "Office", "action": "announce", "target": None,
                                            "prompt": None, "rule": None, "next_due": 1.0e9, "left": 300.0,
                                            "duration": 600, "created_at": 1.0e9, "last_result": "private"}],
                               "done": [{"id": "ffffff"}]})
        if self.path == "/v1/voice/events":  # a stream: transcripts mixed with other events, then the end
            events = [{"channel": "voice", "event": "settings", "config": {}},
                      {"channel": "voice", "event": "transcript", "text": "turn the", "partial": "lights off"},
                      {"channel": "voice", "event": "voice", "state": "listening"},
                      {"channel": "voice", "event": "submitted", "text": "x"}]
            body = (": keepalive\n\n" + "".join(f"data: {json.dumps(e)}\n\n" for e in events)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(body)
            return
        self._send({"error": "not found"}, 404)

    def do_DELETE(self):
        FakeService.seen.append(("DELETE " + self.path, None))
        return self._send({"cancelled": [{"id": "a1b2c3"}] if self.path == "/v1/schedule/a1b2c3" else []})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        FakeService.seen.append((self.path, body))
        if self.path.startswith("/v1/endpoints/office"):
            return self._send({"ok": True})
        self._send({"errors": ["no"]}, 404)


class VoiceControl(unittest.TestCase):
    """The Voice tab's routes: token, the header, the allowlist, and the calls to Dispatch (faked)."""

    @classmethod
    def setUpClass(cls):
        cls.token = auth.load_or_create(TMP / "control-token")
        cls.voice = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeService)
        threading.Thread(target=cls.voice.serve_forever, daemon=True).start()
        cls.voice_patch = mock.patch.object(voice_control, "VOICE_URL", f"http://127.0.0.1:{cls.voice.server_address[1]}")
        cls.voice_patch.start()
        cls.httpd = server.build("127.0.0.1", 0, cls.token)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.voice_patch.stop()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.voice.shutdown()
        cls.voice.server_close()

    def call(self, path, method="POST", headers=None, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers or {})
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(req) as res:
                return res.status, res.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def ok_headers(self):
        return {"Cookie": f"nv_auth={self.token}", "X-Notes-Viewer": "1", "Content-Type": "application/json"}

    def test_control_needs_the_token(self):
        status, _ = self.call("/api/voice/endpoints/office", headers={"X-Notes-Viewer": "1"}, body={"enabled": False})
        self.assertEqual(status, 401)
        status, _ = self.call("/api/voice/service/restart", headers={"X-Notes-Viewer": "1"}, body={})
        self.assertEqual(status, 401)

    def test_control_needs_the_header_a_form_cannot_send(self):
        headers = {"Cookie": f"nv_auth={self.token}", "Content-Type": "application/x-www-form-urlencoded"}
        status, body = self.call("/api/voice/endpoints/office", headers=headers, body={"enabled": False})
        self.assertEqual(status, 403, body)

    def test_other_posts_are_still_refused(self):
        status, _ = self.call("/api/raw?path=doc.md", headers=self.ok_headers(), body={})
        self.assertEqual(status, 405)
        status, _ = self.call("/api/voice/nothing", headers=self.ok_headers(), body={})
        self.assertEqual(status, 404)

    def test_status_is_read_only_and_summarised(self):
        status, body = self.call("/api/voice/status", method="GET", headers={"Cookie": f"nv_auth={self.token}"})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["service"]["answering"])
        self.assertEqual(data["endpoints"][0]["name"], "Office")
        self.assertEqual(data["devices"]["outputs"], ["Speaker"])
        self.assertEqual(self.call("/api/voice/status", method="GET")[0], 401)

    def test_the_schedule_is_listed_with_only_what_the_page_shows(self):
        status, body = self.call("/api/voice/schedule", method="GET", headers={"Cookie": f"nv_auth={self.token}"})
        self.assertEqual(status, 200)
        [e] = json.loads(body)["entries"]
        self.assertEqual((e["id"], e["label"], e["endpoint_name"], e["left"], e["every"]), ("a1b2c3", "tea", "Office", 300.0, None))
        self.assertNotIn("last_result", e)  # what a request answered stays off the phone
        self.assertEqual(self.call("/api/voice/schedule", method="GET")[0], 401)

    def test_cancel_is_a_control_and_by_id_only(self):
        FakeService.seen.clear()
        self.assertEqual(self.call("/api/voice/schedule/cancel", headers={"X-Notes-Viewer": "1"},
                                   body={"id": "a1b2c3"})[0], 401)
        headers = {"Cookie": f"nv_auth={self.token}", "Content-Type": "application/x-www-form-urlencoded"}
        self.assertEqual(self.call("/api/voice/schedule/cancel", headers=headers, body={"id": "a1b2c3"})[0], 403)
        self.assertEqual(self.call("/api/voice/schedule/cancel", method="GET",
                                   headers={"Cookie": f"nv_auth={self.token}"})[0], 404)
        for body in ({"id": "all"}, {"id": "tea"}, {"id": "../x"}, {"id": "a1b2c3", "x": 1}, {}, [1]):
            with self.subTest(body=body):
                self.assertEqual(self.call("/api/voice/schedule/cancel", headers=self.ok_headers(), body=body)[0], 400)
        self.assertEqual(FakeService.seen, [])  # nothing refused reached the service
        status, body = self.call("/api/voice/schedule/cancel", headers=self.ok_headers(), body={"id": "a1b2c3"})
        self.assertEqual(status, 200, body)
        self.assertEqual(FakeService.seen, [("DELETE /v1/schedule/a1b2c3", None)])
        self.assertEqual(self.call("/api/voice/schedule/cancel", headers=self.ok_headers(), body={"id": "abcdef"})[0], 404)

    def test_mute_goes_to_the_endpoint_as_enabled_only(self):
        FakeService.seen.clear()
        status, _ = self.call("/api/voice/endpoints/office", headers=self.ok_headers(), body={"enabled": False})
        self.assertEqual(status, 200)
        self.assertEqual(FakeService.seen, [("/v1/endpoints/office", {"enabled": False})])

    def test_devices_go_through_as_names(self):
        FakeService.seen.clear()
        status, _ = self.call("/api/voice/endpoints/office", headers=self.ok_headers(), body={"output": "Fosi"})
        self.assertEqual(status, 200)
        self.assertEqual(FakeService.seen[-1][1], {"output": "Fosi"})

    def test_other_fields_and_bad_ids_are_refused_without_a_call(self):
        FakeService.seen.clear()
        for path, body in (("/api/voice/endpoints/office", {"permissions": {"type": True}}),
                           ("/api/voice/endpoints/office", {"enabled": False, "name": "x"}),
                           ("/api/voice/endpoints/office", {"input": ""}),
                           ("/api/voice/endpoints/..%2Fstatus", {"enabled": False}),
                           ("/api/voice/endpoints/Bad%20Id", {"enabled": False}),
                           ("/api/voice/endpoints/office", [1, 2])):
            with self.subTest(path=path, body=body):
                status, _ = self.call(path, headers=self.ok_headers(), body=body)
                self.assertEqual(status, 400)
        self.assertEqual(FakeService.seen, [])

    def test_only_the_three_service_actions_exist(self):
        for action in ("status", "bootout", "../stop"):
            with self.subTest(action=action):
                status, _ = self.call(f"/api/voice/service/{action}", headers=self.ok_headers(), body={})
                self.assertEqual(status, 404)

    def test_service_actions_map_to_launchctl(self):
        run = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
        loaded = subprocess.CompletedProcess([], 0, "\tstate = running\n\tpid = 42\n", "")
        with mock.patch.object(voice_control.subprocess, "run", run):
            run.return_value = loaded
            self.assertEqual(voice_control.loaded(), (True, "running", 42))
            run.return_value = subprocess.CompletedProcess([], 0, "", "")
            run.reset_mock()
            voice_control.service_action("restart")
            self.assertEqual(run.call_args[0][0][1:], ["kickstart", "-k", f"gui/{os.getuid()}/local.dispatch"])
            run.reset_mock()
            voice_control.service_action("stop")
            self.assertEqual(run.call_args[0][0][1], "bootout")
            run.reset_mock()
            run.return_value = subprocess.CompletedProcess([], 113, "", "not loaded")
            self.assertEqual(voice_control.service_action("stop")["output"], "already stopped")
            run.reset_mock()
            voice_control.service_action("start")
            self.assertEqual(run.call_args[0][0][1], "bootstrap")

    def test_the_transcription_stream_relays_only_what_the_dictation_bubble_needs(self):
        status, _, body = self.raw("/api/voice/events", headers={"Cookie": f"nv_auth={self.token}"})
        self.assertEqual(status, 200)
        events = [json.loads(line[len("data: "):]) for line in body.decode().splitlines() if line.startswith("data: ")]
        # the transcript, the voice state and the submit cross over, with only their own fields; the stream then ends
        # (its end is reported as offline, so the page can say so)
        self.assertEqual(events, [{"event": "transcript", "text": "turn the", "partial": "lights off"},
                                  {"event": "voice", "state": "listening", "agent": ""},
                                  {"event": "submitted", "text": "x"}, {"event": "offline"}])
        self.assertIn(": keepalive", body.decode())
        self.assertEqual(self.raw("/api/voice/events")[0], 401)

    def test_the_stream_says_offline_when_dispatch_is_down(self):
        with mock.patch.object(voice_control, "VOICE_URL", "http://127.0.0.1:9"):
            self.assertEqual(list(voice_control.transcripts()), [{"event": "offline"}])

    def raw(self, path, headers=None):
        """(status, headers, body) of a GET that may stream (read until the server closes it)."""
        req = urllib.request.Request(self.base + path, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, dict(res.headers), res.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_the_service_action_route_is_token_gated_and_reports_failure(self):
        fail = subprocess.CompletedProcess([], 5, "", "boom")
        with mock.patch.object(voice_control.subprocess, "run", return_value=fail):
            status, body = self.call("/api/voice/service/restart", headers=self.ok_headers(), body={})
        self.assertEqual(status, 500)
        self.assertFalse(json.loads(body)["ok"])


class Passes(unittest.TestCase):
    """passes.py on its own: the signature, the directory it names, and the expiry."""

    token = "unit-token"

    def test_round_trip_names_the_directory(self):
        segment, expires = passes.make(self.token, "sub/deep")
        self.assertEqual(passes.check(segment, self.token), "sub/deep")
        self.assertAlmostEqual(expires - time.time(), passes.LIFETIME_S, delta=5)
        self.assertEqual(passes.LIFETIME_S, 12 * 3600)

    def test_the_folder_itself_is_a_directory_too(self):
        segment, _ = passes.make(self.token, "")
        self.assertEqual(passes.check(segment, self.token), "")

    def test_another_token_does_not_pass(self):
        segment, _ = passes.make(self.token, "sub")
        with self.assertRaises(passes.Invalid):
            passes.check(segment, "other-token")

    def test_altered_passes_are_refused(self):
        segment, _ = passes.make(self.token, "sub")
        other, _ = passes.make(self.token, "")
        payload, _, _ = segment.partition(".")
        other_payload, _, _ = other.partition(".")
        _, _, mac = segment.partition(".")
        first = "B" if mac[0] == "A" else "A"
        for bad in (f"{payload}.{first}{mac[1:]}",  # the signature changed
                    f"{other_payload}.{mac}",  # the directory changed, with the old signature
                    f"{payload[:-1]}{'A' if payload[-1] != 'A' else 'B'}.{mac}",
                    "", "x", "no-dot", ".", "a.", ".b", "!!!.???", "%2e%2e.%2e"):
            with self.subTest(bad=bad[:30]):
                with self.assertRaises(passes.Invalid):
                    passes.check(bad, self.token)

    def test_expiry(self):
        segment, expires = passes.make(self.token, "sub")
        with mock.patch.object(passes, "_now", lambda: float(expires - 1)):
            self.assertEqual(passes.check(segment, self.token), "sub")
        with mock.patch.object(passes, "_now", lambda: float(expires)):
            with self.assertRaises(passes.Expired):
                passes.check(segment, self.token)


class NoteFrames(unittest.TestCase):
    """HTML notes: the sandbox header, the URLs of their passes, and what a pass may and may not reach."""

    request = Http.request

    @classmethod
    def setUpClass(cls):
        cls.token = auth.load_or_create(TMP / "note-token")
        cls.httpd = server.build("127.0.0.1", 0, cls.token)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def cookie(self):
        return {"Cookie": f"nv_auth={self.token}"}

    def mint(self, path):
        """(URL, pass segment, expiry) for an HTML note, from the app's own route."""
        status, _, body = self.request(f"/api/pass?path={path}", headers=self.cookie())
        self.assertEqual(status, 200, body)
        found = json.loads(body)
        return found["url"], found["url"].split("/")[2], found["expires"]

    def pass_for(self, dir_rel):
        segment, _ = passes.make(self.token, dir_rel)
        return segment

    def sandbox_tokens(self, headers):
        csp = headers["Content-Security-Policy"]
        directive = next(d.strip() for d in csp.split(";") if d.strip().startswith("sandbox"))
        return directive.split()[1:]

    def test_html_is_sandboxed_without_same_origin(self):
        status, headers, _ = self.request("/api/raw?path=sub/page.html", headers=self.cookie())
        self.assertEqual(status, 200)
        tokens = self.sandbox_tokens(headers)
        self.assertIn("allow-scripts", tokens)
        self.assertNotIn("allow-same-origin", tokens)
        self.assertNotIn("allow-top-navigation", tokens)
        self.assertIn("frame-ancestors 'self'", headers["Content-Security-Policy"])

    def test_non_html_keeps_its_own_csp(self):
        _, headers, _ = self.request("/api/raw?path=sub/pic.png", headers=self.cookie())
        self.assertTrue(headers["Content-Security-Policy"].startswith("default-src 'none'"))
        self.assertNotIn("sandbox", headers["Content-Security-Policy"])

    def test_pass_urls_need_the_token_and_only_html(self):
        self.assertEqual(self.request("/api/pass?path=sub/page.html")[0], 401)
        self.assertEqual(self.request("/api/pass?path=doc.md", headers=self.cookie())[0], 404)
        self.assertEqual(self.request("/api/pass?path=../etc", headers=self.cookie())[0], 403)
        url, _, expires = self.mint("sub/page.html")
        self.assertTrue(url.startswith("/n/"))
        self.assertTrue(url.endswith("/sub/page.html"))
        self.assertAlmostEqual(expires - time.time(), passes.LIFETIME_S, delta=5)

    def test_the_note_loads_through_its_pass_without_a_cookie(self):
        url, _, _ = self.mint("sub/page.html")
        status, headers, body = self.request(url)
        self.assertEqual(status, 200)
        self.assertIn(b"<h1>Page</h1>", body)
        self.assertIn("sandbox", headers["Content-Security-Policy"])
        self.assertNotIn("allow-same-origin", self.sandbox_tokens(headers))

    def test_sibling_and_subfolder_files_load_through_the_pass(self):
        _, seg, _ = self.mint("sub/page.html")
        status, headers, body = self.request(f"/n/{seg}/sub/pic.png")
        self.assertEqual(status, 200)
        self.assertIn("image/png", headers["Content-Type"])
        self.assertTrue(body.startswith(b"\x89PNG"))
        status, headers, body = self.request(f"/n/{seg}/sub/deep/style.css")
        self.assertEqual(status, 200)
        self.assertIn(b"color: red", body)
        status, _, body = self.request(f"/n/{seg}/sub/pic.png", method="HEAD")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")

    def test_a_font_may_be_fetched_across_origins_and_nothing_else(self):
        _, seg, _ = self.mint("sub/page.html")
        _, headers, _ = self.request(f"/n/{seg}/sub/font.woff")
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")
        _, headers, _ = self.request(f"/n/{seg}/sub/pic.png")
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_a_pass_does_not_reach_the_parent_folder(self):
        _, seg, _ = self.mint("sub/page.html")
        self.assertEqual(self.request(f"/n/{seg}/doc.md")[0], 403)
        self.assertEqual(self.request(f"/n/{seg}/blob.bin")[0], 403)

    def test_traversal_through_a_pass_is_refused(self):
        _, seg, _ = self.mint("sub/page.html")
        for rest in ("../doc.md", "%2e%2e/doc.md", "%2E%2E%2Fdoc.md", "sub/../../doc.md", "./../doc.md",
                     "..%5Cdoc.md", "%2e%2e%2f.claude%2fsettings.json", "sub/%00x"):
            with self.subTest(rest=rest):
                self.assertEqual(self.request(f"/n/{seg}/{rest}")[0], 403)

    def test_symlinks_out_of_the_folder_or_the_pass_are_refused(self):
        _, seg, _ = self.mint("sub/page.html")
        self.assertEqual(self.request(f"/n/{seg}/escape")[0], 403)  # out of the notes folder
        self.assertEqual(self.request(f"/n/{seg}/up.md")[0], 403)  # inside the folder, but in its parent
        self.assertEqual(self.request(f"/n/{seg}/hiddenlink/settings.json")[0], 403)
        self.assertEqual(self.request(f"/n/{seg}/.claude/settings.json")[0], 403)

    def test_a_pass_reaches_no_other_route(self):
        root = self.pass_for("")
        self.assertEqual(self.request(f"/n/{root}/api/voice/status")[0], 404)
        self.assertEqual(self.request(f"/n/{root}/api/list?path=")[0], 404)
        self.assertEqual(self.request(f"/n/{root}/api/voice/events")[0], 404)
        for path in (f"/api/voice/status?token={root}", f"/api/list?path=&token={root}",
                     f"/api/session/{SID}?token={root}", f"/api/raw?path=doc.md&token={root}",
                     f"/api/voice/status?pass={root}"):
            with self.subTest(path=path[:40]):
                self.assertEqual(self.request(path)[0], 401)
        self.assertEqual(self.request("/api/voice/status", headers={"Cookie": f"nv_auth={root}"})[0], 401)

    def test_a_pass_is_read_only(self):
        _, seg, _ = self.mint("sub/page.html")
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            with self.subTest(method=method):
                headers = {**self.cookie(), "X-Notes-Viewer": "1"}
                self.assertEqual(self.request(f"/n/{seg}/sub/pic.png", method=method, headers=headers)[0], 405)
                self.assertEqual(self.request(f"/n/{seg}/sub/page.html", method=method)[0], 405)

    def test_an_expired_pass_is_refused_with_a_notice(self):
        url, seg, expires = self.mint("sub/page.html")
        with mock.patch.object(passes, "_now", lambda: float(expires)):
            status, headers, body = self.request(url)
            self.assertEqual(status, 410)
            self.assertIn(b"expired", body)
            self.assertIn("sandbox", headers["Content-Security-Policy"])
            self.assertEqual(self.request(f"/n/{seg}/sub/pic.png")[0], 410)

    def test_a_tampered_or_foreign_pass_is_refused(self):
        _, seg, _ = self.mint("sub/page.html")
        payload, _, mac = seg.partition(".")
        first = "B" if mac[0] == "A" else "A"
        root_payload, _, _ = self.pass_for("").partition(".")
        foreign, _ = passes.make("someone-elses-token", "sub")
        for bad in (f"{payload}.{first}{mac[1:]}", f"{root_payload}.{mac}", foreign):
            with self.subTest(bad=bad[:30]):
                self.assertEqual(self.request(f"/n/{bad}/sub/pic.png")[0], 403)
                self.assertEqual(self.request(f"/n/{bad}/sub/page.html")[0], 403)
        self.assertEqual(self.request("/n/not-a-pass/sub/pic.png")[0], 403)
        self.assertEqual(self.request(f"/n/{seg}")[0], 404)

    def test_the_access_log_keeps_the_token_and_the_pass_out(self):
        url, seg, _ = self.mint("sub/page.html")
        log_lines = []

        class Capture(logging.Handler):
            def emit(self, record):
                log_lines.append(self.format(record))

        handler = Capture()
        logger = logging.getLogger("notes_viewer.http")
        level = logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            self.request(f"/?token={self.token}")
            self.request(url)
            self.request(f"/n/{seg}/sub/pic.png")
        finally:
            logger.removeHandler(handler)
            logger.setLevel(level)
        text = "\n".join(log_lines)
        self.assertNotIn(self.token, text)
        self.assertNotIn(seg, text)
        self.assertIn("/n/<pass>/sub/pic.png", text)

    def test_redaction_of_a_request_line(self):
        self.assertEqual(server.redact('"GET /api/list?path=&token=abc HTTP/1.1" 200 -'),
                         '"GET /api/list HTTP/1.1" 200 -')
        self.assertEqual(server.redact('"GET /n/abc.def/sub/x.png?t=1 HTTP/1.1" 200 -'),
                         '"GET /n/<pass>/sub/x.png HTTP/1.1" 200 -')


class HouseSessions(unittest.TestCase):
    """The Agent tab's House list: the house agent's transcripts, read-only, kept apart from the notes' sessions."""

    request = Http.request

    @classmethod
    def setUpClass(cls):
        cls.token = auth.load_or_create(TMP / "house-token")
        cls.httpd = server.build("127.0.0.1", 0, cls.token)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def cookie(self):
        return {"Cookie": f"nv_auth={self.token}"}

    def ids(self, path):
        status, _, body = self.request(path, headers=self.cookie())
        self.assertEqual(status, 200, body)
        return [s["id"] for s in json.loads(body)["sessions"]]

    def test_the_house_list_is_its_own(self):
        self.assertEqual(self.ids("/api/sessions?source=house"), [HSID])
        notes = self.ids("/api/sessions")
        self.assertIn(SID, notes)
        self.assertNotIn(HSID, notes)
        self.assertEqual(self.ids("/api/sessions?source=anything-else"), notes)  # anything but "house" is the notes

    def test_a_house_session_reads_and_only_reads(self):
        status, _, body = self.request(f"/api/session/{HSID}?source=house", headers=self.cookie())
        self.assertEqual(status, 200)
        turns = json.loads(body)["turns"]
        self.assertEqual([t["text"] for t in turns], ["turn the desk lamp off", "The desk lamp is off."])
        self.assertEqual(self.request(f"/api/session/{HSID}", headers=self.cookie())[0], 404)
        self.assertEqual(self.request(f"/api/session/{SID}?source=house", headers=self.cookie())[0], 404)
        self.assertEqual(self.request(f"/api/session/{HSID}?source=house", method="POST",
                                      headers={**self.cookie(), "X-Notes-Viewer": "1"})[0], 405)

    def test_the_house_list_needs_the_token(self):
        self.assertEqual(self.request("/api/sessions?source=house")[0], 401)
        self.assertEqual(self.request(f"/api/session/{HSID}?source=house")[0], 401)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


if __name__ == "__main__":
    unittest.main()
