"""The notes site's settings (dispatch/notes_site.py): what counts as an address, and where the token's file is."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dispatch import config, notes_site
from dispatch.notes_viewer import auth

ROOT = Path(__file__).resolve().parents[1]


class Address(unittest.TestCase):
    def test_a_plain_https_address(self):
        for text, want in (("https://notes.example.com", "https://notes.example.com"),
                           (" https://Notes.Example.com/ ", "https://notes.example.com"),
                           ("https://notes.example.com:443", "https://notes.example.com"),
                           ("https://notes.example.com:8443/", "https://notes.example.com:8443"),
                           ("", ""), (None, "")):
            self.assertEqual(notes_site.clean_site(text), want, text)

    def test_anything_else_is_refused_without_repeating_it(self):
        for text in ("http://notes.example.com", "notes.example.com", "//notes.example.com", "javascript:alert(1)", "https://",
                     "https://me:pw@notes.example.com", "https://@notes.example.com", "https://notes.example.com/app",
                     "https://notes.example.com/?token=s3cret", "https://notes.example.com?", "https://notes.example.com/#/agent",
                     "https://notes.example.com#", "https://notes.example.com:0", "https://notes.example.com:99999",
                     "https://notes.example.com:x", "https://no tes.example.com", "https://notes.example.com\\@evil.example",
                     "https://a..example", "https://[::1", "https://n\u00f6tes.example", 7, ["https://notes.example.com"]):
            with self.assertRaises(ValueError, msg=text) as e:
                notes_site.clean_site(text)
            self.assertNotIn("s3cret", str(e.exception))


class Settings(unittest.TestCase):
    def site(self, text):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            if text is not None:
                with open(path, "w") as f:
                    f.write(text)
            with mock.patch.object(config, "PATH", path):
                return notes_site.site()

    def test_the_settings_file(self):
        self.assertEqual(self.site(json.dumps({"notes": {"site": "https://notes.example.com/"}})), "https://notes.example.com")
        for text in (None, "{", "[]", "{}", '{"notes": null}', '{"notes": "x"}', '{"notes": {}}', '{"notes": {"site": ""}}'):
            self.assertEqual(self.site(text), "", text)

    def test_no_address_unless_one_is_set(self):
        self.assertEqual(notes_site.site(config.DEFAULTS), "")


class TokenFile(unittest.TestCase):
    def path(self, setting=None, env=None):
        with mock.patch.dict(os.environ, {"NOTES_VIEWER_TOKEN_FILE": env or "", "HOME": "/Users/me"}):
            return str(notes_site.token_file({"notes": {"token_file": setting}}))

    def test_the_variable_then_the_setting_then_the_checkout(self):
        default = str(ROOT / "notes-viewer.token")
        for unset in (None, "", "  ", 7):
            self.assertEqual(self.path(unset), default)
        self.assertEqual(self.path("~/keys/notes token"), "/Users/me/keys/notes token")
        self.assertEqual(self.path("/etc/notes"), "/etc/notes")
        self.assertEqual(self.path("keys/notes"), str(ROOT / "keys/notes"))
        self.assertEqual(self.path("~/setting", env="~/variable"), "/Users/me/variable")

    def test_the_apps_copy_of_the_code_finds_the_same_file(self):
        """As app/build.sh copies it: no notes_viewer, and checkout.txt beside it. Run from elsewhere, as Finder does."""
        with tempfile.TemporaryDirectory() as d:
            copy, checkout = Path(d) / "Dispatch.app", Path(d) / "my code" / "dispatch"
            shutil.copytree(ROOT / "dispatch", copy / "dispatch", ignore=shutil.ignore_patterns("notes_viewer", "__pycache__"))
            (copy / "checkout.txt").write_text(f"{checkout}\n")
            settings = Path(d) / "config.json"
            env = {**os.environ, "PYTHONPATH": str(copy), "DISPATCH_CONFIG": str(settings), "NOTES_VIEWER_TOKEN_FILE": ""}

            def ask():
                return subprocess.run([sys.executable, "-m", "dispatch.notes_site"], cwd="/", env=env, capture_output=True,
                                      text=True, check=True).stdout.strip()
            self.assertEqual(ask(), str(checkout / "notes-viewer.token"))
            settings.write_text(json.dumps({"notes": {"token_file": "/keys/notes"}}))
            self.assertEqual(ask(), "/keys/notes")

    def test_a_missing_file_is_made_by_the_notes_viewer_and_kept(self):
        path = Path(tempfile.mkdtemp()) / "keys" / "notes.token"
        token = auth.load_or_create(path)
        self.assertEqual((path.read_text().strip(), path.stat().st_mode & 0o777), (token, 0o600))
        self.assertEqual(auth.load_or_create(path), token)


if __name__ == "__main__":
    unittest.main()
