"""The companion site's page (static/index.html) and its service worker's list of files (static/sw.js) go together: a file in
one and not the other is missing offline, and a script loaded after one that needs it breaks the page.

Run with `make test`.
"""
import re
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"
SHARED = STATIC.parents[1] / "static"  # the files that are the HUD\'s too (server.py)
# (first, then): the second one uses the first as it loads, or its rules go over the first's
ORDER = [("app.css", "mac-window.css"), ("app.css", "glass.css"), ("glass.js", "screen-log.js"), ("glass.js", "moves.js"),
         ("moves.js", "viewer.js"), *((name, "app.js") for name in ("agent.js", "desk.js", "glass.js", "dismiss.js", "hold-key.js", "memory.js", "viewer.js", "agent-files.js"))]


class PageFiles(unittest.TestCase):
    def setUp(self):
        self.page = re.findall(r'(?:src|href)="/static/([^"]+\.(?:js|css))"', (STATIC / "index.html").read_text())
        self.shell = re.findall(r"'/static/([^']+)'", (STATIC / "sw.js").read_text().split("];")[0])

    def test_every_file_of_the_page_is_kept_for_offline_and_exists(self):
        self.assertEqual(set(self.page) - set(self.shell), set())
        self.assertEqual([name for name in self.shell if not (STATIC / name).is_file() and not (SHARED / name).is_file()], [])

    def test_the_order_they_load_in(self):
        for first, then in ORDER:
            self.assertLess(self.page.index(first), self.page.index(then), f"{first} before {then}")


if __name__ == "__main__":
    unittest.main()
