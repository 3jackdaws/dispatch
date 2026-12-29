"""The phone setup QR code in Settings: GET /v1/phone-setup gives the companion site's link with its token, to this Mac's
own browser only."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from dispatch import web
from dispatch.web import create_app

from test_schedule import fake_service


class PhoneSetup(unittest.TestCase):
    def setUp(self):
        self.token = Path(tempfile.mkdtemp()) / "notes-viewer.token"
        self.token.write_text("s3cret-token\n")
        patch = mock.patch.object(web, "NOTES_TOKEN", self.token)
        patch.start()
        self.addCleanup(patch.stop)
        # a new notes folder restarts the companion site: without this, the one of the Dispatch that runs on this Mac
        restart = mock.patch.object(web, "restart_notes")
        restart.start()
        self.addCleanup(restart.stop)
        self.svc = fake_service()
        self.svc.config.update({"notes": {"site": "https://notes.example.com"}})
        self.app = create_app(self.svc)

    def get(self, client=("127.0.0.1", 50000), base="http://127.0.0.1:8881", **headers):
        return TestClient(self.app, base_url=base, client=client).get("/v1/phone-setup", headers=headers)

    def test_this_macs_browser_gets_the_link(self):
        for base in ("http://127.0.0.1:8881", "http://localhost:8881", "http://[::1]:8881"):
            r = self.get(base=base)
            self.assertEqual(r.status_code, 200, base)
            self.assertEqual(r.json(), {"link": "https://notes.example.com/?token=s3cret-token"})
            self.assertEqual(r.headers["cache-control"], "no-store")

    def test_not_from_another_machine_or_another_host_name(self):
        self.assertEqual(self.get(client=("192.168.1.20", 50000)).status_code, 403)  # the LAN, were the port open
        self.assertEqual(self.get(base="http://evil.example:8881").status_code, 403)  # DNS rebinding to 127.0.0.1
        self.assertEqual(self.get(base="http://mac.local:8881").status_code, 403)
        r = self.get(client=("192.168.1.20", 50000))
        self.assertNotIn("s3cret", r.text)

    def test_no_site_no_link_and_the_token_isnt_read(self):
        for site, says in (("", "isn't set"), ("http://notes.example.com", "https://"), (7, "https://")):
            self.svc.config.update({"notes": {"site": site}})
            with mock.patch.object(web, "NOTES_TOKEN", None):  # reading it would raise
                r = self.get()
            self.assertEqual(r.status_code, 404, site)
            self.assertIn(says, r.json()["error"])

    def save(self, site):
        with self.assertLogs("dispatch.service") as log:
            r = TestClient(self.app, client=("127.0.0.1", 50000)).post("/v1/config", json={"notes": {"site": site}})
        self.assertNotIn("s3cret", r.text + "".join(log.output))
        return r

    def test_the_address_is_saved_or_refused(self):
        self.svc.settings_changed, self.svc.audio.poke = mock.Mock(), mock.Mock()
        r = self.save(" https://Notes.Example.com:443/ ")
        self.assertEqual((r.status_code, r.json()["config"]["notes"]["site"]), (200, "https://notes.example.com"))
        r = self.save("https://other.example.com/?token=s3cret-token")  # the whole link, pasted: said, never logged
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.svc.config.get()["notes"]["site"], "https://notes.example.com")
        self.assertEqual(self.save("").json()["config"]["notes"]["site"], "")
        self.assertEqual(self.get().status_code, 404)

    def test_the_folder_and_home_assistants_address(self):
        self.svc.settings_changed, self.svc.audio.poke = mock.Mock(), mock.Mock()
        client = TestClient(self.app, client=("127.0.0.1", 50000))
        folder = tempfile.mkdtemp()
        r = client.post("/v1/config", json={"notes": {"folder": folder, "site": ""}, "home": {"url": "http://HA.example:8123/"}})
        cfg = r.json()["config"]
        self.assertEqual((cfg["notes"]["folder"], cfg["notes"]["site"], cfg["home"]["url"]), (folder, "", "http://ha.example:8123"))
        r = client.post("/v1/config", json={"notes": {"folder": "/no/such/notes"}, "home": {"url": "ha.example"}})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(r.json()["errors"]), 2)
        self.assertEqual(self.svc.config.get()["notes"]["folder"], folder)

    def test_no_token_yet(self):
        os.remove(self.token)
        r = self.get()
        self.assertEqual(r.status_code, 404)
        self.assertNotIn("token=", r.text)


if __name__ == "__main__":
    unittest.main()
