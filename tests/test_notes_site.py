"""The notes site's address (dispatch/notes_site.py): what counts as one, and where it is read from."""
import json
import os
import tempfile
import unittest
from unittest import mock

from dispatch import config, notes_site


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


if __name__ == "__main__":
    unittest.main()
