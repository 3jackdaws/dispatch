"""The Artifacts tab (dispatch/notes_viewer/static/artifacts.js) and the previews of its files (previews.py): what a list holds
and how it is grouped, what a preview shows, and that one is never more than its file. Node runs the page's part (skipped without it).

Run with `make test`.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_notes_viewer_agent_files as outside  # noqa: E402 (its made-up home folder and server)

from dispatch.notes_viewer import agent_files as af  # noqa: E402
from dispatch.notes_viewer import previews, server  # noqa: E402

STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"
NODE = shutil.which("node")


def png(w, h):
    def part(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + b"\x20\x90\x60" * w) * h
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + part(b"IDAT", zlib.compress(rows)) + part(b"IEND", b"")


@unittest.skipUnless(NODE, "node is not installed")
class Lists(unittest.TestCase):
    def run_js(self, code):
        out = subprocess.run([NODE, "-e", "const a = require(process.argv[1]), say = x => console.log(JSON.stringify(x));" + code, str(STATIC / "artifacts.js")],
                             capture_output=True, text=True, timeout=20, env={**os.environ, "TZ": "America/New_York", "LANG": "en_US.UTF-8"})
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_days_and_times(self):
        got = self.run_js(r"""
const now = new Date(2027, 0, 1, 0, 30).getTime(), at = (...d) => new Date(...d).getTime() / 1000
const days = [at(2027, 0, 1, 0, 1), at(2026, 11, 31, 23, 59), at(2026, 11, 31), at(2026, 11, 30, 23, 59)]
const noon = new Date(2027, 0, 1, 12).getTime()
say({ days: days.map(t => a.dayOf(t, now)), when: [noon / 1000 - 20, noon / 1000 - 125, noon / 1000 - 7300, at(2026, 11, 31, 12), at(2026, 11, 28), at(2025, 5, 3)].map(t => a.when(t, noon)) })""")
        self.assertEqual(got["days"], ["Today", "Yesterday", "Yesterday", "Earlier"])
        self.assertEqual(got["when"], ["just now", "2 min ago", "2 h ago", "Yesterday", "Dec 28", "Jun 3, 2025"])  # a year only when it is long ago

    def test_a_place_has_its_files_from_every_folder_in_it_newest_first(self):
        got = self.run_js(r"""
const file = (path, mtime) => ({ path, name: path.split('/').pop(), type: 'file', kind: 'markdown', mtime, title: path === 'a/n.md' ? 'A note' : undefined }), dir = path => ({ path, name: path, type: 'dir' })
const lists = { '': { entries: [dir('a'), file('top.md', 3)] }, a: { entries: [dir('a/b'), file('a/n.md', 9)] }, 'a/b': { entries: [dir('a'), file('a/b/deep.md', 1)] } }
const agents = [{ path: 'code/x.py', name: 'x.py', folder: 'code', kind: 'text', mtime: 5, at: 20, from: { kind: 'worker', name: 'Fix it' } }, { note: 'a/n.md', path: null, name: 'n.md', folder: 'notes', kind: 'markdown', mtime: 9, at: 30 }]
const list = p => lists[p] || null, show = (place, ag = agents) => a.itemsOf(place, list, ag).map(e => [e.title, e.href, e.at, e.by || ''])
say({ all: show(a.ALL), a: show(a.folder('a')), agents: show(a.AGENTS), none: show(a.ALL, null).length, gone: show(a.folder('zz')), hrefs: [a.folder('').href, a.folder('a/b').href] })""")
        self.assertEqual(got["all"], [["A note", "#/view/a%2Fn.md", 9, ""], ["x.py", "#/agent-files/code%2Fx.py", 5, "Worker: Fix it"],
                                      ["top.md", "#/view/top.md", 3, ""], ["deep.md", "#/view/a%2Fb%2Fdeep.md", 1, ""]])
        self.assertEqual([x[0] for x in got["a"]], ["A note", "deep.md"])  # with the folder in it, and no others' files
        self.assertEqual([x[:3] for x in got["agents"]], [["x.py", "#/agent-files/code%2Fx.py", 20], ["A note", "#/view/a%2Fn.md", 30]])  # in the server's order
        self.assertEqual((got["none"], got["gone"]), (3, []))
        self.assertEqual(got["hrefs"], ["#/files/", "#/files/a%2Fb"])

    def test_the_next_timer_within_a_day(self):
        got = self.run_js(r"""
const e = (id, due) => ({ id, due }), h = 3600_000
say([[e('b', 5 * h), e('a', 2 * h), e('gone', -1)], [e('far', 30 * h)], [], null].map(l => (a.nextUp(l, 0) || {}).id || null))""")
        self.assertEqual(got, ["a", None, None, None])

    def test_a_notes_text_without_its_front_matter(self):
        got = self.run_js(r"""say(['---\ntitle: x\n---\n# Hi\n', '# Hi\n---\nx', '---\nnever closed', '---\r\na: b\r\n---\r\nText'].map(a.bodyOf))""")
        self.assertEqual(got, ["# Hi", "# Hi\n---\nx", "---\nnever closed", "Text"])

    def test_the_page_has_it_and_keeps_it_for_offline(self):
        page, worker = (STATIC / "index.html").read_text(), (STATIC / "sw.js").read_text()
        for name in ("artifacts.js", "artifacts.css"):
            self.assertIn(f"/static/{name}", page)
            self.assertIn(f"'/static/{name}'", worker)
        self.assertLess(page.index("/static/artifacts.js"), page.index("/static/app.js"))


class Stills(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="previews-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(previews._kept.clear)
        previews._kept.clear()

    def still(self, path, size=None):
        with open(path, "rb") as f:
            return previews.still(str(path), f, os.fstat(f.fileno()), size)

    def test_the_start_of_a_text(self):
        self.assertEqual(previews.start(b"\xef\xbb\xbfhello\n"), "hello\n")
        long = previews.start(("a line of words\n" * 1000).encode())
        self.assertTrue(previews.START - 20 < len(long) <= previews.START and long.endswith("\n"))
        self.assertEqual(len(previews.start("é".encode() * 5000)), previews.START)

    @unittest.skipUnless(os.path.exists(previews.SIPS), "macOS's sips")
    def test_a_picture_is_made_small_once(self):
        pic = self.dir / "a.png"
        pic.write_bytes(png(1200, 900))
        got = self.still(pic, (1200, 900))
        self.assertTrue(got.startswith(b"\xff\xd8"))
        with mock.patch.object(previews, "_make", side_effect=AssertionError("made again")):
            self.assertEqual(self.still(pic, (1200, 900)), got)

    def test_what_is_no_picture_gets_none_and_is_not_tried_again(self):
        bad = self.dir / "b.png"
        bad.write_bytes(b"not a picture")
        self.assertIsNone(self.still(bad))
        with mock.patch.object(previews, "_make", side_effect=AssertionError("tried again")):
            self.assertIsNone(self.still(bad))

    def test_one_too_large_is_not_read(self):
        big = self.dir / "c.png"
        big.write_bytes(png(4, 4))
        with mock.patch.object(previews, "SOURCE_MAX", 10), mock.patch.object(previews, "_make", side_effect=AssertionError("read")):
            self.assertIsNone(self.still(big))

    def test_what_is_kept_has_a_limit(self):
        with mock.patch.object(previews, "_make", return_value=b"x" * 10), mock.patch.object(previews, "KEPT", 25):
            for i in range(4):
                (self.dir / f"{i}.png").write_bytes(b"x")
                self.still(self.dir / f"{i}.png")
            self.assertEqual(len(previews._kept), 2)


class Previews(outside.Routes):
    """The two routes, asked of a real server. Only what is here is run, not the other file's tests again."""

    def note(self, rel, **headers):
        return self.ask(f"/api/preview?path={quote(rel, safe='')}", **headers)

    def other(self, rel, **headers):
        return self.ask(f"/api/agent-files/preview?path={quote(rel, safe='')}", **headers)

    def test_a_notes_start_and_its_headers(self):
        status, body, h = self.note("todo.md")
        self.assertEqual((status, json.loads(body)), (200, {"text": "# Todo\n"}))
        self.assertTrue(h["Content-Security-Policy"].startswith("sandbox; default-src 'none'"))
        self.assertEqual((h["X-Content-Type-Options"], h["Cross-Origin-Resource-Policy"]), ("nosniff", "same-origin"))

    def test_no_token_nothing(self):
        for path in ("/api/preview?path=todo.md", "/api/agent-files/preview?path=code%2Fsite%2Fapp.py"):
            for cookie in ("", "nv_auth=wrong"):
                self.assertEqual(self.ask(path, Cookie=cookie)[0], 401)

    def test_hidden_files_and_ways_out_of_the_notes(self):
        self.write("notes/.env", "A=1\n")
        os.symlink(self.home / "code/site/app.py", self.notes / "link.py")
        for rel in (".env", "../code/site/app.py", "link.py", "/etc/hosts", "none.md", "", "."):
            with self.subTest(rel=rel):
                status, body, _ = self.note(rel)
                self.assertIn(status, (403, 404))
                self.assertNotIn(b"print", body)

    def test_what_has_no_preview(self):
        self.write("notes/a.stl", b"solid\0" * 9)
        self.write("notes/a.mp3", b"\0" * 9)
        self.write("notes/long.md", "x" * (previews.TEXT_MAX + 1))
        self.write("notes/big.svg", "<svg>" + " " * previews.SVG_MAX)
        for rel in ("a.stl", "a.mp3", "long.md", "big.svg"):
            self.assertEqual(self.note(rel)[0], 404, rel)

    def test_a_web_page_gives_no_page_only_that_it_has_a_thumbnail(self):
        self.write("notes/p.html", "<title>Mine</title><script>alert(1)</script><p>Hi")
        status, body, h = self.note("p.html")
        self.assertEqual((status, h["Content-Type"].split(";")[0]), (200, "application/json"))
        self.assertNotIn(b"alert", body)
        self.assertIn("thumb", json.loads(body))

    def test_an_svg_runs_nothing(self):
        self.write("notes/a.svg", "<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>")
        _, _, h = self.note("a.svg")
        self.assertEqual(h["Content-Type"], "image/svg+xml")
        self.assertEqual(h["Content-Security-Policy"], server.CSP_AGENT_FILE)
        self.assertNotIn("script-src", h["Content-Security-Policy"])

    @unittest.skipUnless(os.path.exists(previews.SIPS), "macOS's sips")
    def test_a_picture_and_when_it_has_not_changed(self):
        self.write("notes/a.png", png(900, 60))
        status, body, h = self.note("a.png")
        self.assertEqual((status, h["Content-Type"], body[:2]), (200, "image/jpeg", b"\xff\xd8"))
        self.assertEqual(self.note("a.png", **{"If-None-Match": h["ETag"]})[:2], (304, b""))
        self.write("notes/a.png", png(901, 60))
        self.assertEqual(self.note("a.png", **{"If-None-Match": h["ETag"]})[0], 200)

    def test_files_outside_have_the_checks_for_opening_them(self):
        self.write("code/site/keys.txt", "some words\n" + outside.PEM)
        self.write("code/site/long.txt", "x" * (previews.TEXT_MAX + 1))
        self.write("code/site/other.py", "print('not named')\n")
        self.session([self.said("~/code/site/app.py, ~/code/site/keys.txt, ~/code/site/long.txt and ~/code/keep/site-file")])
        self.assertEqual(json.loads(self.other("code/site/app.py")[1]), {"text": "print('hi')\n"})
        for rel in ("code/site/keys.txt", "code/site/long.txt", "code/site/other.py", "code/keep/site-file", "../../etc/hosts"):
            with self.subTest(rel=rel):
                status, body, _ = self.other(rel)
                self.assertIn(status, (403, 404, 413))
                self.assertNotIn(b"print", body)
                self.assertNotIn(b"PRIVATE", body)
        with mock.patch.object(af, "asks_first", return_value=True):  # a folder macOS would ask about: not by itself
            self.assertEqual(self.other("code/site/app.py")[0], 403)
        self.assertEqual(self.other("code/site/app.py", **self.PHONE)[0], 403 if self.raw("code/site/app.py", **self.PHONE)[0] == 403 else 200)

    def test_the_listings_alone(self):
        whole, lists = (self.ask(p) for p in ("/api/tree", "/api/tree?texts=0"))
        a, b = json.loads(whole[1]), json.loads(lists[1])
        self.assertEqual((a["folders"], a["texts"], b["texts"]), (b["folders"], {"todo.md": "# Todo\n"}, {}))
        self.assertNotEqual(whole[2]["ETag"], lists[2]["ETag"])
        self.assertEqual(self.ask("/api/tree?texts=0", **{"If-None-Match": lists[2]["ETag"]})[0], 304)


def load_tests(loader, _tests, _pattern):
    suite = unittest.TestSuite()
    for case in (Lists, Stills):
        suite.addTests(loader.loadTestsFromTestCase(case))
    suite.addTests(Previews(name) for name in vars(Previews) if name.startswith("test"))
    return suite


if __name__ == "__main__":
    unittest.main()
