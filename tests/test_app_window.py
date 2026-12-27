"""The app's pages are the notes viewer's: Dispatch.app's window opens it with its token (bundle.notes_url, the log
without the token), and the service's "/" sends this Mac's browser there, with the token only for this Mac's own
browser."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from dispatch import web
from dispatch.web import create_app

from test_schedule import fake_service

try:
    from dispatch import bundle
except ImportError:  # no PyObjC: the window isn't tested
    bundle = None


class ServiceRoot(unittest.TestCase):
    def setUp(self):
        self.token = Path(tempfile.mkdtemp()) / "notes-viewer.token"
        self.token.write_text("s3cret token\n")
        for name, value in (("NOTES_TOKEN", self.token), ("NOTES_LOCAL", "http://127.0.0.1:8890")):
            patch = mock.patch.object(web, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.app = create_app(fake_service())

    def get(self, path="/", client=("127.0.0.1", 50000), base="http://127.0.0.1:8881"):
        return TestClient(self.app, base_url=base, client=client).get(path, follow_redirects=False)

    def test_this_macs_browser_goes_to_the_notes_viewer_with_the_token(self):
        for path in ("/", "/ui"):
            r = self.get(path)
            self.assertEqual(r.status_code, 307, path)
            self.assertEqual(r.headers["location"], "http://127.0.0.1:8890/?token=s3cret%20token")
            self.assertEqual(r.headers["cache-control"], "no-store")

    def test_anything_else_goes_there_without_it(self):
        for kw in ({"client": ("192.168.1.20", 50000)}, {"base": "http://evil.example:8881"}):
            r = self.get(**kw)
            self.assertEqual(r.status_code, 307)
            self.assertEqual(r.headers["location"], "http://127.0.0.1:8890/")

    def test_no_token_yet(self):
        self.token.unlink()
        self.assertEqual(self.get().headers["location"], "http://127.0.0.1:8890/")

    def test_the_old_page_is_gone_and_the_hud_stays(self):
        self.assertFalse((Path(web.__file__).parent / "ui.html").exists())
        r = self.get("/hud")
        self.assertEqual(r.status_code, 200)
        self.assertIn("/static/chat.js", r.text)
        for name in ("chat.js", "chat.css", "hud.js", "hud.css"):
            self.assertEqual(self.get(f"/static/{name}").status_code, 200, name)


@unittest.skipUnless(bundle, "PyObjC isn't installed")
class Window(unittest.TestCase):
    def test_the_window_opens_the_notes_viewer_with_its_token(self):
        token = Path(tempfile.mkdtemp()) / "notes-viewer.token"
        token.write_text("s3cret token\n")
        with mock.patch.object(bundle, "NOTES_TOKEN", str(token)), \
                mock.patch.object(bundle, "NOTES_URL", "http://127.0.0.1:8890"):
            self.assertEqual(bundle.notes_url(), "http://127.0.0.1:8890/?token=s3cret%20token")
            token.unlink()
            self.assertEqual(bundle.notes_url(), "http://127.0.0.1:8890/")

    def test_the_log_leaves_the_token_out(self):
        self.assertEqual(bundle._shown("http://127.0.0.1:8890/?token=abc#/agent"), "http://127.0.0.1:8890/")
        self.assertEqual(bundle._shown("http://127.0.0.1:8890/#/agent"), "http://127.0.0.1:8890/#/agent")

    def test_the_same_token_file_as_the_service(self):
        self.assertEqual(Path(bundle.NOTES_TOKEN), web.NOTES_TOKEN)


if __name__ == "__main__":
    unittest.main()
