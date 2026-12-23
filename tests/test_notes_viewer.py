"""Notes viewer: path confinement, listing, transcript reading, token and read-only rules. No audio, no real notes.

Run: .venv/bin/python -m unittest discover -s tests -v
"""
import http.server
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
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

from voice_agent.notes_viewer import agent_view, auth, files, server, voice_control  # noqa: E402


def make_tree():
    (NOTES / "sub").mkdir(parents=True)
    (NOTES / ".claude").mkdir()
    (NOTES / ".claude" / "settings.json").write_text("secret")
    (NOTES / "doc.md").write_text("# Hello\n\n- [x] done\n")
    (NOTES / "sub" / "page.html").write_text("<h1>Page</h1>")
    (NOTES / "sub" / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (NOTES / "blob.bin").write_bytes(b"\x00\x01\x02")
    os.symlink("/etc/hosts", NOTES / "escape")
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


class FakeVoiceAgent(http.server.BaseHTTPRequestHandler):
    """Stands in for the voice agent on 127.0.0.1:8881: /health, /status, and POST /v1/endpoints/<id>."""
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

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        FakeVoiceAgent.seen.append((self.path, body))
        if self.path.startswith("/v1/endpoints/office"):
            return self._send({"ok": True})
        self._send({"errors": ["no"]}, 404)


class VoiceControl(unittest.TestCase):
    """The Voice tab's routes: token, the header, the allowlist, and the calls to the voice agent (faked)."""

    @classmethod
    def setUpClass(cls):
        cls.token = auth.load_or_create(TMP / "control-token")
        cls.voice = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeVoiceAgent)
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

    def test_mute_goes_to_the_endpoint_as_enabled_only(self):
        FakeVoiceAgent.seen.clear()
        status, _ = self.call("/api/voice/endpoints/office", headers=self.ok_headers(), body={"enabled": False})
        self.assertEqual(status, 200)
        self.assertEqual(FakeVoiceAgent.seen, [("/v1/endpoints/office", {"enabled": False})])

    def test_devices_go_through_as_names(self):
        FakeVoiceAgent.seen.clear()
        status, _ = self.call("/api/voice/endpoints/office", headers=self.ok_headers(), body={"output": "Fosi"})
        self.assertEqual(status, 200)
        self.assertEqual(FakeVoiceAgent.seen[-1][1], {"output": "Fosi"})

    def test_other_fields_and_bad_ids_are_refused_without_a_call(self):
        FakeVoiceAgent.seen.clear()
        for path, body in (("/api/voice/endpoints/office", {"permissions": {"type": True}}),
                           ("/api/voice/endpoints/office", {"enabled": False, "name": "x"}),
                           ("/api/voice/endpoints/office", {"input": ""}),
                           ("/api/voice/endpoints/..%2Fstatus", {"enabled": False}),
                           ("/api/voice/endpoints/Bad%20Id", {"enabled": False}),
                           ("/api/voice/endpoints/office", [1, 2])):
            with self.subTest(path=path, body=body):
                status, _ = self.call(path, headers=self.ok_headers(), body=body)
                self.assertEqual(status, 400)
        self.assertEqual(FakeVoiceAgent.seen, [])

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
            self.assertEqual(run.call_args[0][0][1:], ["kickstart", "-k", f"gui/{os.getuid()}/local.voice-agent"])
            run.reset_mock()
            voice_control.service_action("stop")
            self.assertEqual(run.call_args[0][0][1], "bootout")
            run.reset_mock()
            run.return_value = subprocess.CompletedProcess([], 113, "", "not loaded")
            self.assertEqual(voice_control.service_action("stop")["output"], "already stopped")
            run.reset_mock()
            voice_control.service_action("start")
            self.assertEqual(run.call_args[0][0][1], "bootstrap")

    def test_the_transcription_stream_relays_only_transcripts(self):
        status, _, body = self.raw("/api/voice/events", headers={"Cookie": f"nv_auth={self.token}"})
        self.assertEqual(status, 200)
        events = [json.loads(line[len("data: "):]) for line in body.decode().splitlines() if line.startswith("data: ")]
        # only the transcript crosses over; the stream then ends (its end is reported as offline, so the page can say so)
        self.assertEqual(events, [{"event": "transcript", "text": "turn the", "partial": "lights off"}, {"event": "offline"}])
        self.assertIn(": keepalive", body.decode())
        self.assertEqual(self.raw("/api/voice/events")[0], 401)

    def test_the_stream_says_offline_when_the_voice_agent_is_down(self):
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


if __name__ == "__main__":
    unittest.main()
