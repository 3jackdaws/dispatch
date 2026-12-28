"""The folders and addresses a user sets (dispatch/places.py): what counts as one, and what is used when none is set."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dispatch import config, places
from dispatch.notes_viewer import auth

ROOT = Path(__file__).resolve().parents[1]


class Address(unittest.TestCase):
    def test_a_plain_https_address(self):
        for text, want in (("https://notes.example.com", "https://notes.example.com"),
                           (" https://Notes.Example.com/ ", "https://notes.example.com"),
                           ("https://notes.example.com:443", "https://notes.example.com"),
                           ("https://notes.example.com:8443/", "https://notes.example.com:8443"),
                           ("", ""), (None, "")):
            self.assertEqual(places.clean_site(text), want, text)

    def test_anything_else_is_refused_without_repeating_it(self):
        for text in ("http://notes.example.com", "notes.example.com", "//notes.example.com", "javascript:alert(1)", "https://",
                     "https://me:pw@notes.example.com", "https://@notes.example.com", "https://notes.example.com/app",
                     "https://notes.example.com/?token=s3cret", "https://notes.example.com?", "https://notes.example.com/#/agent",
                     "https://notes.example.com#", "https://notes.example.com:0", "https://notes.example.com:99999",
                     "https://notes.example.com:x", "https://no tes.example.com", "https://notes.example.com\\@evil.example",
                     "https://a..example", "https://[::1", "https://n\u00f6tes.example", 7, ["https://notes.example.com"]):
            with self.assertRaises(ValueError, msg=text) as e:
                places.clean_site(text)
            self.assertNotIn("s3cret", str(e.exception))


class HomeAssistant(unittest.TestCase):
    def url(self, setting=None, env=""):
        with mock.patch.dict(os.environ, {"DISPATCH_HOME_URL": env}):
            return places.home_url({"home": {"url": setting}})

    def test_the_variable_then_the_setting_then_the_usual_address(self):
        self.assertEqual(self.url(), "http://homeassistant.local:8123")
        self.assertEqual(self.url("http://192.0.2.7:8123/"), "http://192.0.2.7:8123")
        self.assertEqual(self.url("https://ha.example.com"), "https://ha.example.com")
        self.assertEqual(self.url("http://a:8123", env="http://b:8123"), "http://b:8123")
        for bad in ("ha.local:8123", "http://me:pw@ha.local", "http://ha.local:8123/lovelace", "ftp://ha.local"):
            with self.assertRaises(ValueError):
                self.url(bad)


class Folder(unittest.TestCase):
    def test_the_variable_then_the_setting_then_notes_at_home(self):
        def folder(setting=None, env=""):
            with mock.patch.dict(os.environ, {"NOTES_VIEWER_ROOT": env, "HOME": "/Users/me"}):
                return places.folder({"notes": {"folder": setting}})
        for unset in (None, "", " ", 7):
            self.assertEqual(folder(unset), "/Users/me/notes")
        self.assertEqual(folder("~/My notes"), "/Users/me/My notes")
        self.assertEqual(folder("Documents/notes"), "/Users/me/Documents/notes")
        self.assertEqual(folder("/Volumes/x", env="/tmp/n"), "/tmp/n")

    def test_the_notes_viewer_and_workers_read_the_setting_and_a_missing_folder_is_said(self):
        with tempfile.TemporaryDirectory() as d:
            settings, missing = Path(d) / "config.json", os.path.join(os.path.realpath(d), "none")
            settings.write_text(json.dumps({"notes": {"folder": missing}}))
            code = ("from dispatch.notes_viewer import files, agent_view\nfrom dispatch import work\n"
                    "print(files.NOTES_ROOT, work.places.folder(), agent_view.projects_dir().name, files.tree())\n"
                    "try: files.list_dir('')\nexcept files.NotFound as e: print(e)")
            env = {**os.environ, "DISPATCH_CONFIG": str(settings), "NOTES_VIEWER_ROOT": "", "NOTES_VIEWER_PROJECTS": ""}
            out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=True).stdout
        first, said = out.strip().splitlines()
        self.assertEqual(first.split(" ", 3)[:2], [missing, missing])
        self.assertTrue(first.split(" ", 3)[2].endswith("-none"))
        self.assertIn(f"no notes folder at {missing}", said)


class Settings(unittest.TestCase):
    def site(self, text):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            if text is not None:
                with open(path, "w") as f:
                    f.write(text)
            with mock.patch.object(config, "PATH", path):
                return places.site()

    def test_the_settings_file(self):
        self.assertEqual(self.site(json.dumps({"notes": {"site": "https://notes.example.com/"}})), "https://notes.example.com")
        for text in (None, "{", "[]", "{}", '{"notes": null}', '{"notes": "x"}', '{"notes": {}}', '{"notes": {"site": ""}}'):
            self.assertEqual(self.site(text), "", text)

    def test_no_address_unless_one_is_set(self):
        self.assertEqual(places.site(config.DEFAULTS), "")


class TokenFile(unittest.TestCase):
    def path(self, setting=None, env=None):
        with mock.patch.dict(os.environ, {"NOTES_VIEWER_TOKEN_FILE": env or "", "HOME": "/Users/me"}):
            return str(places.token_file({"notes": {"token_file": setting}}))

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
                return subprocess.run([sys.executable, "-m", "dispatch.places"], cwd="/", env=env, capture_output=True,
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
