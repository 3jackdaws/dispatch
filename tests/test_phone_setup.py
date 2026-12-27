"""The Status tab's phone setup QR code: GET /v1/phone-setup gives the notes site's link with its token, to this Mac's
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
        self.app = create_app(fake_service())

    def get(self, client=("127.0.0.1", 50000), base="http://127.0.0.1:8881", **headers):
        return TestClient(self.app, base_url=base, client=client).get("/v1/phone-setup", headers=headers)

    def test_this_macs_browser_gets_the_link(self):
        for base in ("http://127.0.0.1:8881", "http://localhost:8881", "http://[::1]:8881"):
            r = self.get(base=base)
            self.assertEqual(r.status_code, 200, base)
            self.assertEqual(r.json(), {"link": "https://notes.isogen.net/?token=s3cret-token"})
            self.assertEqual(r.headers["cache-control"], "no-store")

    def test_not_from_another_machine_or_another_host_name(self):
        self.assertEqual(self.get(client=("192.168.1.20", 50000)).status_code, 403)  # the LAN, were the port open
        self.assertEqual(self.get(base="http://evil.example:8881").status_code, 403)  # DNS rebinding to 127.0.0.1
        self.assertEqual(self.get(base="http://mac.local:8881").status_code, 403)
        r = self.get(client=("192.168.1.20", 50000))
        self.assertNotIn("s3cret", r.text)

    def test_the_same_file_as_the_notes_viewer(self):
        from dispatch.notes_viewer import auth
        if "NOTES_VIEWER_TOKEN_FILE" not in os.environ and auth.PROJECT == Path(os.path.expanduser("~/ai/dispatch")):
            self.assertEqual(Path(os.path.expanduser("~/ai/dispatch/notes-viewer.token")), auth.TOKEN_PATH)

    def test_no_token_yet(self):
        os.remove(self.token)
        r = self.get()
        self.assertEqual(r.status_code, 404)
        self.assertNotIn("token=", r.text)


if __name__ == "__main__":
    unittest.main()
