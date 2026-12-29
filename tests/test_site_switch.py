"""The companion site's switch (the notes site_on setting): off, the companion site answers this Mac only, whichever way a request
comes; the Mac can always switch it on again; and the settings around it are checked before they are saved."""
import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

from dispatch import config, places, supervisor, web
from dispatch.notes_viewer import desk, files, server

TOKEN = "t0ken"


class SiteOn(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "config.json")
        for p in (mock.patch.object(config, "PATH", self.path), mock.patch.dict(places._site_on, {"stamp": None, "on": False})):
            p.start()
            self.addCleanup(p.stop)

    def write(self, text):
        Path(self.path).write_text(text)
        return places.site_on()

    def test_on_unless_it_is_switched_off(self):
        self.assertTrue(places.site_on(), "no settings yet")
        self.assertTrue(self.write("{}"))
        self.assertTrue(self.write('{"notes": {"folder": "x"}}'))
        self.assertFalse(self.write('{"notes": {"site_on": false}}'))
        self.assertTrue(self.write('{"notes": {"site_on": true}}'))
        self.assertFalse(self.write('{"notes": {"site_on": "false"}}'), "a mistake by hand never opens it")

    def test_a_file_that_cannot_be_read_changes_nothing(self):
        self.assertFalse(self.write("{broken"), "not known yet: off")
        self.assertTrue(self.write("{}"))
        self.assertTrue(self.write("{broken"))
        self.assertFalse(self.write('{"notes": {"site_on": false}}'))
        self.assertFalse(self.write("{broken again"))

    def test_the_default_is_on_and_a_saved_off_is_kept(self):
        self.assertIs(config.Config(self.path).get()["notes"]["site_on"], True)
        config.Config(self.path).update({"notes": {"site_on": False}})
        self.assertIs(config.Config(self.path).get()["notes"]["site_on"], False)
        self.assertFalse(places.site_on())


class Gate(unittest.TestCase):
    """Requests to a real server on a spare port, as they come from the Mac's window, a tunnel, a proxy and the network."""

    @classmethod
    def setUpClass(cls):
        root = Path(tempfile.mkdtemp())
        (root / "a.md").write_text("# A")
        cls.root = mock.patch.object(files, "NOTES_ROOT", root.resolve())
        cls.root.start()
        cls.httpd = server.build("127.0.0.1", 0, TOKEN)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.root.stop()

    def ask(self, on, path="/api/list", method="GET", body=None, **headers):
        headers = {"Host": f"127.0.0.1:{self.port}", "Cookie": f"nv_auth={TOKEN}", "X-Notes-Viewer": "1",
                   **{k.replace("_", "-"): v for k, v in headers.items()}}
        with mock.patch.object(places, "site_on", return_value=on):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                c.request(method, path, body=body, headers=headers)
                r = c.getresponse()
                return r.status, r.read().decode(), r
            finally:
                c.close()

    REMOTE = ({"Host": "notes.example.com", "Cf_Connecting_Ip": "203.0.113.9"}, {"Host": "192.168.1.10:8890"},
              {"Cf_Ray": "x"}, {"X_Forwarded_For": "192.168.1.194"}, {"Via": "1.1 proxy"}, {"Host": "mac.local:8890"})

    def test_the_mac_itself_goes_on_as_before(self):
        self.assertEqual(self.ask(False)[0], 200)
        self.assertEqual(self.ask(False, "/")[0], 200)
        self.assertEqual(self.ask(False, "/healthz")[0], 200, "the watchdog's probe")
        self.assertEqual(self.ask(False, Cookie="")[0], 401, "with its token still")

    def test_off_refuses_everyone_else_even_with_the_token(self):
        for headers in self.REMOTE:
            with self.subTest(headers=headers):
                self.assertEqual(self.ask(True, **headers)[0], 200)
                status, body, _ = self.ask(False, **headers)
                self.assertEqual((status, json.loads(body)), (403, {"error": server.SITE_OFF}))

    def test_off_covers_every_route_and_method(self):
        remote = self.REMOTE[0]
        for method, path in (("GET", "/"), ("HEAD", "/"), ("GET", "/healthz"), ("GET", "/static/app.js"), ("GET", "/sw.js"),
                             ("GET", "/n/pass/a.html"), ("GET", "/api/voice/events"), ("GET", "/download/dispatch.shortcut"),
                             ("POST", "/api/voice/shortcut"), ("POST", "/api/voice/prompt"), ("DELETE", "/api/desk/v1/x"),
                             ("PUT", "/x"), ("OPTIONS", "/")):
            with self.subTest(method=method, path=path):
                status, body, r = self.ask(False, path, method, body=b"x" * 50 if method == "POST" else None, **remote)
                self.assertEqual(status, 403)
                self.assertTrue(r.will_close)
                self.assertNotIn(TOKEN, body)


class Settings(unittest.TestCase):
    """POST /v1/config and /v1/notes/restart, as the settings' Companion site calls them."""

    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "config.json")
        self.cfg = config.Config(self.path)
        svc = SimpleNamespace(config=self.cfg, audio=mock.Mock(), settings_changed=lambda: None)
        self.client = TestClient(web.create_app(svc))
        p = mock.patch.object(web, "restart_notes")
        self.restarts = p.start()
        self.addCleanup(p.stop)

    def post(self, **notes):
        return self.client.post("/v1/config", json={"notes": notes})

    def test_the_switch_is_saved_and_restarts_the_notes_viewer_once(self):
        r = self.post(site_on=False)
        self.assertEqual((r.status_code, r.json()["notes_restarts"]), (200, True))
        self.assertIs(json.loads(Path(self.path).read_text())["notes"]["site_on"], False)
        self.assertFalse(self.post(site_on=False).json()["notes_restarts"], "it was off")
        self.assertEqual(self.restarts.call_count, 1)

    def test_the_files_from_agents_switch_is_saved_and_restarts_nothing(self):
        r = self.post(agent_files_everywhere=False)
        self.assertEqual((r.status_code, r.json()["notes_restarts"]), (200, False))
        self.assertIs(json.loads(Path(self.path).read_text())["notes"]["agent_files_everywhere"], False)
        self.assertEqual(self.post(agent_files_everywhere="no").status_code, 400)

    def test_a_new_folder_restarts_it_and_a_new_address_does_not(self):
        self.assertFalse(self.post(site="https://notes.example.com", folder="").json()["notes_restarts"])
        self.assertTrue(self.post(folder=os.path.dirname(self.path)).json()["notes_restarts"])

    def test_bad_values_are_refused_and_nothing_is_saved(self):
        for notes in ({"site_on": "off"}, {"site_on": None}, {"site_on": 0}, {"folder": "/nonexistent/x", "site_on": False},
                      {"site": "http://x"}):
            with self.subTest(notes=notes):
                self.assertEqual(self.post(**notes).status_code, 400)
        self.assertFalse(os.path.exists(self.path))
        self.restarts.assert_not_called()

    def test_the_restart_button(self):
        self.assertTrue(self.client.post("/v1/notes/restart").json()["ok"])
        self.restarts.assert_called_once()
        self.assertTrue(desk.allowed("POST", "/v1/notes/restart"))

    def test_the_app_is_asked_a_moment_later(self):
        self.addCleanup(mock.patch.stopall)
        done = threading.Event()
        asked = []
        REAL(ask=lambda *a: (asked.append(a), done.set(), {"ok": True})[-1], delay=0.01)
        self.assertTrue(done.wait(3))
        self.assertEqual(asked, [("restart", supervisor.NOTES)])


REAL = web.restart_notes

if __name__ == "__main__":
    unittest.main()
