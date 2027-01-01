"""Companion site: path confinement, listing, transcript reading, token and read-only rules. No audio, no real notes.

Run: .venv/bin/python -m unittest discover -s tests -v
"""
import http.server
import io
import json
import logging
import os
import re
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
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

from dispatch.notes_viewer import agent_view, auth, desk, files, passes, server, shortcut, voice_control  # noqa: E402
from dispatch import places, prompt_meta  # noqa: E402


def make_tree():
    (NOTES / "sub").mkdir(parents=True)
    (NOTES / ".claude").mkdir()
    (NOTES / ".claude" / "settings.json").write_text("secret")
    (NOTES / "doc.md").write_text("# Hello\n\n- [x] done\n")
    (NOTES / "sub" / "page.html").write_text("<h1>Page</h1>")
    (NOTES / "sub" / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (NOTES / "sub" / "deep").mkdir()
    (NOTES / "sub" / "deep" / "style.css").write_text("p { color: red }")
    (NOTES / "sub" / "font.woff").write_bytes(b"wOFF fake")
    (NOTES / "blob.bin").write_bytes(b"\x00\x01\x02")
    os.symlink("/etc/hosts", NOTES / "escape")
    os.symlink("/etc/hosts", NOTES / "sub" / "escape")  # out of the folder
    os.symlink("../doc.md", NOTES / "sub" / "up.md")  # inside the folder, but not in sub/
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


class NoteTitles(unittest.TestCase):
    """The Files list and a note's page show a markdown note's title, not its file name, when it has one."""

    def test_front_matter_then_the_first_heading(self):
        self.assertEqual(files.title_from("---\ntitle: 'Groceries'\ntags: [a]\n---\n# Other\n"), "Groceries")
        self.assertEqual(files.title_from("---\ndate: 2026-12-26\n---\nintro\n## Sub\n# Main #\n"), "Main")
        self.assertEqual(files.title_from("```\n# a comment in code\n```\n# After the code\n"), "After the code")
        self.assertEqual(files.title_from("\ufeff# With a BOM"), "With a BOM")
        for none in ("", "just text", "#hashtag", "---\ntitle:\n---\nno heading"):
            with self.subTest(text=none):
                self.assertIsNone(files.title_from(none))

    def test_the_listing_has_each_notes_title(self):
        entries = {e["name"]: e for e in files.list_dir("")["entries"]}
        self.assertEqual(entries["doc.md"]["title"], "Hello")
        self.assertIsNone(entries["blob.bin"]["title"])  # only markdown notes have one
        self.assertIsNone(entries["sub"]["title"])

    def test_a_changed_note_is_read_again(self):
        note = NOTES / "titled.md"
        note.write_text("# First\n")
        try:
            self.assertEqual(files.note_title(note), "First")
            note.write_text("# Second title\n")
            os.utime(note, (time.time() + 5, time.time() + 5))
            self.assertEqual(files.note_title(note), "Second title")
        finally:
            note.unlink()


class SearchAndBacklinks(unittest.TestCase):
    """The Files search box, and the notes that link to the one open beside it."""

    def setUp(self):
        self.made = []

    def tearDown(self):
        for p in self.made:
            p.unlink()

    def write(self, rel, text):
        p = NOTES / rel
        p.write_text(text)
        self.made.append(p)
        return p

    def test_search_finds_names_and_titles_first_then_content(self):
        self.write("garden-plan.md", "# Raised beds\n\nTomatoes by the fence.\n")
        self.write("sub/shopping.md", "# Shopping\n\n- seeds for the raised beds\n")
        paths = [r["path"] for r in files.search("raised beds")["results"]]
        self.assertEqual(paths, ["garden-plan.md", "sub/shopping.md"])
        found = files.search("seeds raised")["results"]
        self.assertEqual([(r["path"], r["match"]) for r in found], [("sub/shopping.md", "- seeds for the raised beds")])
        self.assertEqual(files.search("   ")["results"], [])

    def test_search_never_reaches_hidden_files_or_outside(self):
        self.assertEqual(files.search("secret")["results"], [])  # .claude/settings.json
        self.assertNotIn("escape", [r["name"] for r in files.search("escape")["results"]])

    def test_backlinks_by_relative_link_folder_link_and_wiki_link(self):
        self.write("links-a.md", "See [the doc](doc.md#hello) for more.\n")
        self.write("sub/links-b.md", "Up: [doc](../doc.md)\n")
        self.write("links-c.md", "Also [[doc]] and [[doc.md|the doc]].\n")
        self.write("links-d.md", "Not a link: doc.md, and [web](https://example.com/doc.md)\n")
        self.write("sub/links-e.md", "[elsewhere](doc.md)\n")  # sub/doc.md, which isn't this one
        notes = files.backlinks("doc.md")["notes"]
        self.assertEqual(sorted(n["path"] for n in notes), ["links-a.md", "links-c.md", "sub/links-b.md"])
        self.assertEqual({n["path"]: n["match"] for n in notes}["links-a.md"], "See [the doc](doc.md#hello) for more.")
        with self.assertRaises(files.NotFound):
            files.backlinks("sub")


class PictureSizes(unittest.TestCase):
    """The page leaves a picture's room before it has loaded."""

    def test_from_the_first_bytes_of_each_kind(self):
        u = struct.pack
        tiff = b"MM\x00*" + u(">IH", 8, 1) + u(">HHIHH", 0x0112, 3, 1, 6, 0)
        exif = b"\xff\xe1" + u(">H", 8 + len(tiff)) + b"Exif\0\0" + tiff
        frame = b"\xff\xc0" + u(">HBHH", 11, 8, 300, 400) + b"\0" * 6
        for data, want in ((b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + u(">II", 2240, 1427), (2240, 1427)),
                           (b"GIF89a" + u("<HH", 30, 20), (30, 20)),
                           (b"RIFF\0\0\0\0WEBPVP8X" + b"\0" * 8 + b"\x1f\x03\0\x57\x02\0", (800, 600)),
                           (b"\xff\xd8" + frame, (400, 300)), (b"\xff\xd8" + exif + frame, (300, 400)),
                           (b"\xff\xd8\xff\xe1", None), (b"\x89PNG", None), (b"<svg/>", None), (b"", None)):
            path = TMP / "picture"
            path.write_bytes(data)
            files._sizes.clear()
            with self.subTest(data=data[:12]):
                self.assertEqual(files.picture_size(path, path.stat()), want)

    def test_the_listing_has_it(self):
        path = NOTES / "sub" / "real.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", 64, 48))
        try:
            entries = {e["name"]: e for e in files.list_dir("sub")["entries"]}
            self.assertEqual((entries["real.png"]["width"], entries["real.png"]["height"]), (64, 48))
            self.assertNotIn("width", entries["pic.png"])  # not a real one
        finally:
            path.unlink()


class Tree(unittest.TestCase):
    """The whole folder at once (/api/tree), under the same rules as a listing."""

    def test_every_folder_and_the_notes_texts(self):
        got = files.tree()
        self.assertEqual(set(got["folders"]), {"", "sub", "sub/deep"})
        self.assertTrue(got["complete"])
        self.assertEqual(got["folders"]["sub"], files.list_dir("sub"))
        texts = files.tree_texts(got["folders"])
        self.assertEqual(texts["doc.md"], "# Hello\n\n- [x] done\n")
        self.assertEqual(set(texts), {"doc.md", "sub/up.md", "sub/deep/style.css", "sub/font.woff"})  # this font has only text in it; no HTML, image or binary

    def test_hidden_files_and_links_out_of_the_folder_stay_out(self):
        got = files.tree()
        text = json.dumps({**got, "texts": files.tree_texts(got["folders"])})
        for word in ("secret", "escape", "hiddenlink", ".claude", "localhost"):
            self.assertNotIn(word, text)

    def test_a_link_to_a_folder_above_does_not_go_round(self):
        os.symlink("..", NOTES / "sub" / "loop")
        try:
            self.assertEqual(set(files.tree()["folders"]), {"", "sub", "sub/deep"})
        finally:
            os.unlink(NOTES / "sub" / "loop")

    def test_the_limits(self):
        folders = files.tree()["folders"]
        with mock.patch.object(files, "TREE_FILE", 18):
            self.assertEqual(set(files.tree_texts(folders)), {"sub/deep/style.css", "sub/font.woff"})
        with mock.patch.object(files, "TREE_TOTAL", 23):
            self.assertEqual(len(files.tree_texts(folders)), 1)
        with mock.patch.object(files, "TREE_FOLDERS", 1):
            got = files.tree()
        self.assertEqual((set(got["folders"]), got["complete"]), ({""}, False))


class Transcripts(unittest.TestCase):
    def test_conversation_is_reduced_to_prompts_and_replies(self):
        found = agent_view.current(SID)
        self.assertIsNotNone(found)
        _, body = found
        self.assertEqual(body["title"], "Test session")
        self.assertEqual([t["role"] for t in body["turns"]], ["user", "assistant"])
        self.assertEqual(body["turns"][0]["text"], "hi there")
        self.assertEqual(body["turns"][1]["text"], "Hello **world**")
        self.assertEqual(body["turns"][1]["tools"], 1)
        self.assertEqual(body["turns"][1]["calls"], [{"text": "Bash", "time": "2026-12-22T10:00:05Z", "command": "",
                                                       "output": "ok", "error": False}])
        self.assertNotIn("calls", body["turns"][0])

    def test_a_turns_tool_calls_and_a_bash_calls_output(self):
        # the Agent page opens a turn's calls; a Bash call to its command and output, which comes on a later line
        sid = "66666666-6666-4666-8666-666666666666"
        path = PROJECTS / f"{sid}.jsonl"

        def call(tid, name, args, ts):
            return {"type": "assistant", "timestamp": ts, "message": {"role": "assistant", "stop_reason": "tool_use",
                    "content": [{"type": "tool_use", "id": tid, "name": name, "input": args}]}}

        def result(tid, text, error=False):
            return {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text", "text": text}], "is_error": error}]}}

        lines = [{"type": "user", "message": {"role": "user", "content": "what changed"}},
                 call("t1", "Bash", {"command": "git status --short", "description": "Show changes"}, "2026-12-22T10:00:01Z"),
                 result("t1", " M doc.md"),
                 call("t2", "Read", {"file_path": "/x/doc.md"}, "2026-12-22T10:00:02Z"),
                 result("t2", "# Hello"),
                 call("t3", "Bash", {"command": "false"}, "2026-12-22T10:00:03Z"),
                 result("t3", "Exit code 1", error=True),
                 call("t4", "Bash", {"command": "sleep 60"}, "2026-12-22T10:00:04Z")]
        path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
        try:
            _, body = agent_view.current(sid)
            turn = body["turns"][1]
            self.assertEqual((turn["role"], turn["text"], turn["tools"]), ("assistant", "", 4))
            self.assertEqual([(c["text"], c.get("command"), c.get("output"), c.get("error")) for c in turn["calls"]],
                             [("Bash Show changes", "git status --short", "M doc.md", False),
                              ("Read /x/doc.md", None, None, None),  # only a Bash call opens to its output
                              ("Bash false", "false", "Exit code 1", True),
                              ("Bash sleep 60", "sleep 60", None, False)])  # still running
            with path.open("a") as f:  # its result is written: the next read has it
                f.write(json.dumps(result("t4", "done")) + "\n")
            os.utime(path, (time.time() + 5, time.time() + 5))
            _, body = agent_view.current(sid)
            self.assertEqual(body["turns"][1]["calls"][-1]["output"], "done")
        finally:
            path.unlink()

    def test_a_prompt_queued_while_claude_was_busy_is_shown(self):
        # what is typed (or said) while Claude answers is written as a queued_command attachment, not a user line
        sid = "33333333-3333-4333-8333-333333333333"
        path = PROJECTS / f"{sid}.jsonl"
        lines = [{"type": "user", "message": {"role": "user", "content": "first"}, "timestamp": "2026-12-22T10:00:00Z"},
                 {"type": "attachment", "timestamp": "2026-12-22T10:00:02Z",
                  "attachment": {"type": "queued_command", "prompt": "[from Phone] and then", "commandMode": "prompt"}},
                 {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Done."}]},
                  "timestamp": "2026-12-22T10:00:05Z"}]
        path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
        try:
            _, body = agent_view.current(sid)
            self.assertEqual([(t["role"], t["text"]) for t in body["turns"]],
                             [("user", "first"), ("user", "[from Phone] and then"), ("assistant", "Done.")])
        finally:
            path.unlink()

    def test_the_endpoint_a_prompt_came_from(self):
        # from the UserPromptSubmit hook's context after it (prompt_meta), or the tag an older prompt was typed with
        sid = "55555555-5555-4555-8555-555555555555"
        path = PROJECTS / f"{sid}.jsonl"
        lines = [{"type": "user", "message": {"role": "user", "content": "what time is it"}},
                 {"type": "attachment", "attachment": {"type": "hook_additional_context", "hookEvent": "UserPromptSubmit",
                                                       "content": ["Dispatch: from iPhone · heard 4c26f5 · 94% agree"]}},
                 {"type": "user", "message": {"role": "user", "content": "[from Phone] and the date"}},
                 {"type": "user", "message": {"role": "user", "content": "typed"}},
                 {"type": "attachment", "attachment": {"type": "hook_additional_context", "content": ["other context"]}}]
        path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
        try:
            _, body = agent_view.current(sid)
            self.assertEqual([(t["text"], t.get("endpoint")) for t in body["turns"]],
                             [("what time is it", "iPhone"), ("[from Phone] and the date", "Phone"), ("typed", None)])
        finally:
            path.unlink()

    def test_a_workers_report_is_marked_for_its_card(self):
        # the supervisor's report (work.report_text) is a prompt; its card opens the worker's own view, by id
        sid = "44444444-4444-4444-8444-444444444444"
        tail = " (Task: Count the errors. Full result: dispatch work show 1226-1219-7295)"
        texts = ['[from Office] [worker 1226-1219-7295 "Count errors" done] There are 3.' + tail,
                 '[worker 1226-1219-7295 "Count errors" done (follow-up)] Now 4.' + tail,
                 "what did [worker 1 done] say"]
        lines = [{"type": "user", "message": {"role": "user", "content": t}, "timestamp": "2026-12-22T10:00:00Z"}
                 for t in texts]
        (PROJECTS / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
        try:
            _, body = agent_view.current(sid)
            reports = [t.get("report") for t in body["turns"]]
            self.assertEqual(reports[0], {"id": "1226-1219-7295", "title": "Count errors", "status": "done",
                                          "result": "There are 3."})
            self.assertEqual((reports[1]["status"], reports[1]["result"]), ("follow-up", "Now 4."))
            self.assertIsNone(reports[2])
            self.assertEqual(body["turns"][0]["text"], texts[0])  # the full text, for the card opened
        finally:
            (PROJECTS / f"{sid}.jsonl").unlink()

    def test_only_the_session_dispatch_names_is_read(self):
        self.assertEqual(agent_view.current(SID)[1]["session"], SID)
        for bad in (None, "", "../../etc/passwd", "00000000-0000-0000-0000-000000000000", f"{SID}/../x"):
            with self.subTest(sid=bad):
                self.assertIsNone(agent_view.current(bad))

    def test_a_workers_session_is_never_the_agents(self):
        with mock.patch.object(agent_view.voice_runs, "worker_sessions", lambda: frozenset({SID})):
            self.assertIsNone(agent_view.current(SID))

    def test_there_is_no_list_of_sessions(self):
        for name in ("list_sessions", "session", "session_path", "projects", "HOUSE_PROJECTS_DIR"):
            self.assertFalse(hasattr(agent_view, name), name)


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

    def test_screen_numbers_go_to_the_log_as_numbers_only(self):
        def send(body, headers):
            req = urllib.request.Request(self.base + "/api/voice/screen", json.dumps(body).encode(), headers)
            try:
                with urllib.request.urlopen(req) as res:
                    return res.status
            except urllib.error.HTTPError as e:
                return e.code
        ok = {**self.cookie(), "X-Notes-Viewer": "1"}
        with self.assertLogs("notes_viewer", "INFO") as logs:
            self.assertEqual(send({"innerH": 669, "insetTop": 82, "scrollY": "x\ny", "other": 5}, ok), 200)
        self.assertTrue(any('screen numbers: {"innerH": 669, "insetTop": 82}' in line for line in logs.output))
        self.assertEqual(send({"other": 5}, ok), 400)
        self.assertEqual(send({"innerH": 669}, self.cookie()), 403)
        self.assertEqual(send({"innerH": 669}, {"X-Notes-Viewer": "1"}), 401)

    def test_everything_else_needs_the_token(self):
        for path in ("/", "/api/list?path=", "/api/raw?path=doc.md", "/api/agent"):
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

    def test_search_and_backlinks_need_the_token(self):
        for path in ("/api/search?q=hello", "/api/backlinks?path=doc.md"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 401)
                status, _, body = self.request(path, headers=self.cookie())
                self.assertEqual(status, 200)
        self.assertEqual(self.request("/api/backlinks?path=../etc/hosts", headers=self.cookie())[0], 403)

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

    def test_the_voice_tabs_summary_needs_the_token(self):
        self.assertEqual(self.request("/api/voice/summary")[0], 401)
        with mock.patch("dispatch.notes_viewer.summary.reader") as reader:
            reader.get.return_value = {"checks": None, "load": None}
            status, headers, body = self.request("/api/voice/summary", headers=self.cookie())
        self.assertEqual((status, json.loads(body), headers["Cache-Control"]), (200, {"checks": None, "load": None}, "no-store"))

    def test_a_file_is_a_304_until_it_changes_and_keeps_its_policy(self):
        status, headers, body = self.request("/api/raw?path=sub/pic.png", headers=self.cookie())
        self.assertEqual((status, int(headers["Content-Length"])), (200, len(body)))
        again = {**self.cookie(), "If-None-Match": "W/" + headers["ETag"]}
        status, after, body = self.request("/api/raw?path=sub/pic.png", headers=again)
        self.assertEqual((status, body, after["Content-Security-Policy"]), (304, b"", headers["Content-Security-Policy"]))
        os.utime(NOTES / "sub" / "pic.png", (1, 1))
        self.assertEqual(self.request("/api/raw?path=sub/pic.png", headers=again)[0], 200)
        self.assertEqual(self.request("/api/raw?path=sub/pic.png", headers={"If-None-Match": headers["ETag"]})[0], 401)

    def test_the_tree_needs_the_token_and_answers_304_until_something_changes(self):
        self.assertEqual(self.request("/api/tree")[0], 401)
        status, headers, body = self.request("/api/tree", headers=self.cookie())
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["texts"]["doc.md"], "# Hello\n\n- [x] done\n")
        etag = headers["ETag"]
        for given in (etag, "W/" + etag):  # Cloudflare makes it weak when it compresses
            status, _, body = self.request("/api/tree", headers={**self.cookie(), "If-None-Match": given})
            self.assertEqual((status, body), (304, b""))
        (NOTES / "sub" / "more.md").write_text("more")
        try:
            status, headers, body = self.request("/api/tree", headers={**self.cookie(), "If-None-Match": etag})
            self.assertEqual((status, json.loads(body)["texts"]["sub/more.md"]), (200, "more"))
            self.assertNotEqual(headers["ETag"], etag)
        finally:
            (NOTES / "sub" / "more.md").unlink()

    def test_traversal_over_http_is_refused(self):
        for path in ("../../etc/passwd", "..%2F..%2Fetc%2Fpasswd", ".claude/settings.json", "escape"):
            with self.subTest(path=path):
                self.assertEqual(self.request(f"/api/raw?path={path}", headers=self.cookie())[0], 403)

    def test_writes_are_refused(self):
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            with self.subTest(method=method):
                self.assertEqual(self.request("/api/raw?path=doc.md", method=method, headers=self.cookie())[0], 405)

    def test_the_agent_page_serves_the_current_session_only(self):
        with mock.patch.object(voice_control, "agent", lambda directory=None: (SID, False, None)):
            status, headers, body = self.request("/api/agent", headers=self.cookie())
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["session"], SID)
            status, _, _ = self.request("/api/agent", headers={**self.cookie(), "If-None-Match": headers["ETag"]})
            self.assertEqual(status, 304)
        with mock.patch.object(voice_control, "agent", lambda directory=None: (SID, True, None)):  # it started working: a new ETag
            status, _, body = self.request("/api/agent", headers={**self.cookie(), "If-None-Match": headers["ETag"]})
            self.assertEqual((status, json.loads(body)["busy"]), (200, True))
        with mock.patch.object(voice_control, "agent", lambda directory=None: (None, False, "no session yet")):
            status, _, body = self.request("/api/agent", headers=self.cookie())
            self.assertEqual(json.loads(body), {"session": None, "busy": False, "reason": "no session yet",
                                                "title": None, "turns": [], "subagents": []})

    def test_the_agent_page_has_the_session_commands(self):
        def command(kind, session, at, state="done"):
            return {"id": kind, "command": kind, "state": state, "title": kind, "detail": "", "said": kind, "session": session,
                    "at": at, "endpoint": "office"}

        def get(sid, commands, headers=None):
            with mock.patch.object(voice_control, "agent", lambda directory=None: (sid, False, None)), \
                    mock.patch.object(voice_control, "commands", lambda directory=None: commands):
                status, got, body = self.request("/api/agent", headers={**self.cookie(), **(headers or {})})
                return status, got, json.loads(body) if body else None
        waiting = command("compact", None, 1, "waiting")
        _, headers, body = get(SID, [command("model", SID, 1), command("effort", "another", 1), waiting])
        self.assertEqual([c["id"] for c in body["commands"]], ["model", "compact"])  # one of another session is left out
        self.assertTrue(body["turns"])
        status, _, _ = get(SID, [command("model", SID, 1)], {"If-None-Match": headers["ETag"]})
        self.assertEqual(status, 200)  # a command moved on: a new ETag, though the transcript is the same
        new = command("new", "s2", 4e9)
        _, _, body = get(SID, [new])  # just started, with no transcript yet: Dispatch still names the old session
        self.assertEqual((body["session"], body["turns"], body["commands"]), ("s2", [], [new]))
        _, _, body = get(SID, [command("new", "s2", 1)])  # the session named has been active since
        self.assertEqual((body["session"], body.get("commands")), (SID, None))

    def test_no_route_serves_another_session(self):
        # the session list, a session by id and the house agent's sessions are gone; the request names no session
        for path in ("/api/sessions", f"/api/session/{SID}", "/api/sessions?source=house", f"/api/session/{SID}?source=house",
                     f"/api/agent/{SID}"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path, headers=self.cookie())[0], 404)
        with mock.patch.object(voice_control, "agent", lambda directory=None: (None, False, "no session yet")):
            _, _, body = self.request(f"/api/agent?session={SID}&source=house", headers=self.cookie())
            self.assertIsNone(json.loads(body)["session"])

    def test_the_sections_are_a_tab_bar_and_a_menu(self):
        # the phone's tab bar (Calm Well), the sidebar on a wide screen, and the menu the Mac's own tabs are in
        _, _, body = self.request("/", headers=self.cookie())
        page = body.decode()
        tabbar = page[page.index('id="tabbar"'):page.index('</nav>', page.index('id="tabbar"'))]
        menu = page[page.index('id="menu" class="menu"'):]
        for href, tab in (("#/files/", "artifacts"), ("#/agent", "agent"), ("#/voice", "voice")):
            for part in (tabbar, menu):
                self.assertIn(f'href="{href}" data-tab="{tab}"', part)
        for part in (tabbar, menu):  # Artifacts has both, with a switch of its own
            self.assertNotIn('data-tab="files"', part)
            self.assertNotIn('data-tab="schedule"', part)
        self.assertIn('id="mac-tab"', tabbar)
        self.assertIn('id="menu-btn"', page)
        self.assertIn('aria-expanded="false" aria-controls="menu"', page)
        self.assertIn('maxlength="2000"', page)  # the text box, as long as voice_control.PROMPT_MAX allows
        self.assertEqual(voice_control.PROMPT_MAX, 2000)

    def test_the_android_app_downloads_with_the_token_only(self):
        apk = TMP / "android" / "dispatch-assistant.apk"
        with mock.patch.object(server, "APK_PATH", apk):
            self.assertEqual(self.request(server.APK_ROUTE, headers=self.cookie())[0], 404)  # not built yet
            apk.parent.mkdir(exist_ok=True)
            apk.write_bytes(b"PK\x03\x04fake apk")
            self.assertEqual(self.request(server.APK_ROUTE)[0], 401)
            self.assertEqual(self.request(server.APK_ROUTE + "?token=wrong")[0], 401)
            status, headers, body = self.request(server.APK_ROUTE, headers=self.cookie())
            self.assertEqual((status, body), (200, b"PK\x03\x04fake apk"))
            self.assertEqual(headers["Content-Type"], "application/vnd.android.package-archive")
            self.assertIn("attachment", headers["Content-Disposition"])
            self.assertIn("private", headers["Cache-Control"])  # Cloudflare keeps no copy
            status, headers, body = self.request(server.APK_ROUTE, method="HEAD", headers=self.cookie())
            self.assertEqual((status, headers["Content-Length"], body), (200, "12", b""))
            # one fixed file: nothing next to it or in the notes folder comes out under the route
            for path in (server.APK_ROUTE + "/../doc.md", "/download/doc.md", "/download/", server.APK_ROUTE + "?path=doc.md"):
                with self.subTest(path=path):
                    status, _, body = self.request(path, headers=self.cookie())
                    self.assertNotIn(b"# Hello", body)
            self.assertEqual(self.request(server.APK_ROUTE, method="POST", headers=self.cookie())[0], 405)

    def test_static_files_stay_in_the_static_folder(self):
        self.assertEqual(self.request("/static/app.js", headers=self.cookie())[0], 200)
        self.assertEqual(self.request("/static/../files.py", headers=self.cookie())[0], 404)
        status, headers, _ = self.request("/manifest.webmanifest", headers=self.cookie())
        self.assertEqual(status, 200)
        self.assertIn(f"token={self.token}", json.loads(self.request("/manifest.webmanifest", headers=self.cookie())[2])["start_url"])


class ClientsThatLeave(unittest.TestCase):
    def test_only_a_real_error_is_printed(self):
        server_ = server.build("127.0.0.1", 0, "t")
        self.addCleanup(server_.server_close)
        for error, printed in ((BrokenPipeError(), False), (ConnectionResetError(), False), (ValueError("a bug"), True)):
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                try:
                    raise error
                except Exception:  # noqa: BLE001
                    server_.handle_error(None, ("127.0.0.1", 1))
            self.assertEqual("Traceback" in err.getvalue(), printed, error)


class FakeService(http.server.BaseHTTPRequestHandler):
    """Stands in for Dispatch on 127.0.0.1:8881: /health, /status, POST /v1/endpoints/<id>, and the schedule (a1b2c3)."""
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
            return self._send({"ready": True, "voice": "idle", "muted": False, "speaking_muted": True})
        if self.path == "/status":
            return self._send({"voice": {"state": "idle", "reason": "", "enabled": True, "muted": False, "loaded": True},
                               "endpoints": [{"id": "office", "name": "Office", "enabled": True, "input": "Mic",
                                              "output": "Speaker", "running": True,
                                              "voice": {"state": "idle"},
                                              "state": {"input": {"message": "listening on Mic"}}}],
                               "audio": {"devices": {"inputs": ["Mic"], "outputs": ["Speaker"]}}})
        if self.path == "/v1/audio/levels":
            return self._send({"levels": {"office": {"rms": 0.02, "peak": 0.1, "age": 0.05, "extra": 1},
                                          "kitchen": {"rms": "loud", "peak": 0.0, "age": None}}})
        if self.path == "/v1/schedule":
            return self._send({"entries": [{"id": "a1b2c3", "kind": "timer", "label": "tea", "endpoint": "office",
                                            "endpoint_name": "Office", "action": "announce", "target": None,
                                            "prompt": None, "rule": None, "next_due": 1.0e9, "left": 300.0,
                                            "duration": 600, "created_at": 1.0e9, "last_result": "private"}],
                               "done": [{"id": "ffffff"}]})
        if self.path == "/v1/agents":
            return self._send({"agents": [
                {"directory": "/elsewhere", "session": "99999999-1111-2222-3333-444444444444", "busy": True},
                {"directory": str(files.NOTES_ROOT) + "/", "session": SID, "busy": True, "messages": []}],
                "places": [{"directory": str(NOTES), "phrase": "hey notes"}, {"directory": "/Users/x/elsewhere", "phrase": "hey there"},
                           {"directory": f"{NOTES} [agent=haiku]", "name": "Haiku", "phrase": None}]})
        if self.path.startswith("/v1/log"):  # the path it was asked for, so a test sees the query that came
            return self._send({"lines": [self.path]})
        if self.path == "/v1/events":  # the whole stream (the desktop's tabs): two events, then the end
            events = [{"channel": "voice", "event": "voice", "state": "idle"},
                      {"channel": "agent", "event": "agent-transcript", "directory": "/elsewhere", "messages": []}]
            body = "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/v1/web/iphone/said?since="):
            since = int(self.path.split("=", 1)[1])
            said = [{"seq": 1, "text": "first"}, {"seq": 2, "text": "second"}]
            return self._send({"said": [x for x in said if x["seq"] > since], "next": 2})
        if self.path.startswith("/v1/web/phone/prompt?expect="):
            expect = urllib.parse.unquote(self.path.split("=", 1)[1])
            return self._send({"allowed": expect == str(files.NOTES_ROOT), "reason": None, "directory": expect,
                               "session": "s-1"})
        if self.path.startswith("/v1/workers?directory="):
            return self._send({"workers": [{k: v for k, v in w.items() if k != "messages"} for w in WORKERS.values()]})
        if self.path.startswith("/v1/workers/"):
            ref = self.path[len("/v1/workers/"):]
            w = WORKERS.get(ref) or next((w for w in WORKERS.values() if w["label"] == ref), None)
            return self._send(w) if w else self._send({"error": f"no worker {ref!r}"}, 404)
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

    def do_DELETE(self):
        FakeService.seen.append(("DELETE " + self.path, None))
        return self._send({"cancelled": [{"id": "a1b2c3"}] if self.path == "/v1/schedule/a1b2c3" else []})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/v1/web/iphone/recording?"):  # raw PCM, not JSON
            FakeService.seen.append((self.path, len(raw)))
            return self._send({"sent": "what time is it", "name": "iPhone"})
        body = json.loads(raw or b"{}")
        FakeService.seen.append((self.path, body))
        if self.path.startswith("/v1/endpoints/office"):
            return self._send({"ok": True})
        if self.path == "/v1/web/phone/prompt":
            if body.get("text") == "muted":
                return self._send({"error": "Phone is muted"}, 403)
            return self._send({"sent": True, "allowed": True, "directory": body.get("expect"), "session": "s-1"})
        if self.path.startswith("/v1/workers/") and self.path.endswith("/tell"):
            return self._send({"sent": True, "id": self.path.split("/")[3], "status": "running"})
        if self.path.startswith("/v1/workers/") and self.path.endswith("/dismiss"):
            return self._send({"dismissed": True, "id": self.path.split("/")[3], "status": "closed"})
        if self.path == "/v1/agents/prompt":
            return self._send({"sent": True, "directory": body.get("directory"), "session": "s-2"})
        if self.path in ("/v1/audio/stop", "/v1/config"):
            return self._send({"ok": True})
        self._send({"errors": ["no"]}, 404)


def _worker(wid, status, report_to, label):
    return {"id": wid, "title": f"Task {wid}", "label": label, "status": status, "prompt": "the secret task",
            "dir": "/Users/x/project", "endpoint": "Kitchen", "report_to": report_to, "started": 1.0e9,
            "ended": None, "delivered": True, "error": None, "session": "d0aba298-fd2d-459a-ae16-0d0def714dc1",
            "screen": "dispatch-worker-x", "tells": 0, "reports": 0, "dismissed": None, "doing": "Bash Run the tests",
            "busy": status == "running",
            "messages": [{"role": "user", "text": "the task", "time": "2026-12-26T10:00:00Z"},
                         {"role": "tool", "text": "Bash Run the tests", "time": "2026-12-26T10:00:01Z",
                          "command": "make test", "output": "OK", "error": False, "id": "x"},
                         {"role": "command", "text": "/clear", "time": None},
                         {"role": "assistant", "text": "Done.", "time": "2026-12-26T10:00:02Z", "extra": "x"}]}


# the service's workers (FakeService): two report to the notes agent (one still taking follow-ups, one closed), and one
# to another agent, which the phone must never reach
WORKERS = {w["id"]: w for w in (
    _worker("1226-1500-abcd", "idle", str(NOTES), "fix-x"),
    _worker("1226-1400-beef", "closed", str(NOTES) + "/", "old"),
    _worker("1226-1300-cafe", "running", "/Users/x/elsewhere", "other"),
)}


class _Relay(unittest.TestCase):
    """The companion site in front of a fake Dispatch (FakeService), with a request helper."""

    @classmethod
    def setUpClass(cls):
        cls.token = auth.load_or_create(TMP / "control-token")
        cls.voice = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeService)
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


class SpeakingOutput(_Relay):
    """The top bar's speaker button (static/speaking.js): whether speaking output is muted, for every device."""

    def test_it_is_read_and_changed(self):
        headers = {"Cookie": f"nv_auth={self.token}"}
        status, body = self.call("/api/voice/speaking", method="GET", headers=headers)
        self.assertEqual((status, json.loads(body)), (200, {"muted": True, "answering": True}))
        FakeService.seen.clear()
        status, body = self.call("/api/voice/speaking", headers=self.ok_headers(), body={"muted": False})
        self.assertEqual((status, json.loads(body)), (200, {"muted": False, "answering": True}))
        self.assertEqual(FakeService.seen, [("/v1/config", {"speaking_muted": False})])  # and never the microphones' muted

    def test_nothing_else_and_nobody_else(self):
        FakeService.seen.clear()
        for body in ({}, {"muted": 1}, {"muted": True, "tts": {}}, [True]):
            self.assertEqual(self.call("/api/voice/speaking", headers=self.ok_headers(), body=body)[0], 400, body)
        self.assertEqual(self.call("/api/voice/speaking", headers={"X-Notes-Viewer": "1"}, body={"muted": True})[0], 401)
        self.assertEqual(self.call("/api/voice/speaking", headers={"Cookie": f"nv_auth={self.token}"}, body={"muted": True})[0], 403)
        self.assertEqual(self.call("/api/voice/speaking", method="GET")[0], 401)
        self.assertEqual(FakeService.seen, [])

    def test_while_the_service_is_down_it_is_the_settings_file(self):
        saved = TMP / "speaking-config.json"
        saved.write_text(json.dumps({"speaking_muted": True}))
        with mock.patch.object(voice_control, "VOICE_URL", "http://127.0.0.1:9"), mock.patch.object(voice_control.config, "PATH", str(saved)):
            self.assertEqual(voice_control.speaking(), {"muted": True, "answering": False})
            self.assertEqual(voice_control.speaking_change({"muted": False})[0], 503)


class VoiceControl(_Relay):
    """The Voice tab's routes: token, the header, the allowlist, and the calls to Dispatch (faked)."""

    def test_the_agent_is_the_notes_folders_as_dispatch_has_it(self):
        self.assertEqual(voice_control.agent(), (SID, True, None))  # not the other folder's agent
        status, body = self.call("/api/agent", method="GET", headers=self.ok_headers())
        self.assertEqual((status, json.loads(body)["session"], json.loads(body)["busy"]), (200, SID, True))
        self.assertEqual(self.call("/api/agent", method="GET")[0], 401)
        with mock.patch.object(voice_control, "VOICE_URL", "http://127.0.0.1:9"):
            self.assertEqual(voice_control.agent(), (None, False, "Dispatch is not answering"))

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

    def test_the_schedule_is_listed_with_only_what_the_page_shows(self):
        status, body = self.call("/api/voice/schedule", method="GET", headers={"Cookie": f"nv_auth={self.token}"})
        self.assertEqual(status, 200)
        [e] = json.loads(body)["entries"]
        self.assertEqual((e["id"], e["label"], e["endpoint_name"], e["left"], e["every"]), ("a1b2c3", "tea", "Office", 300.0, None))
        self.assertNotIn("last_result", e)  # what a request answered stays off the phone
        self.assertEqual(self.call("/api/voice/schedule", method="GET")[0], 401)

    def test_cancel_is_a_control_and_by_id_only(self):
        FakeService.seen.clear()
        self.assertEqual(self.call("/api/voice/schedule/cancel", headers={"X-Notes-Viewer": "1"},
                                   body={"id": "a1b2c3"})[0], 401)
        headers = {"Cookie": f"nv_auth={self.token}", "Content-Type": "application/x-www-form-urlencoded"}
        self.assertEqual(self.call("/api/voice/schedule/cancel", headers=headers, body={"id": "a1b2c3"})[0], 403)
        self.assertEqual(self.call("/api/voice/schedule/cancel", method="GET",
                                   headers={"Cookie": f"nv_auth={self.token}"})[0], 404)
        for body in ({"id": "all"}, {"id": "tea"}, {"id": "../x"}, {"id": "a1b2c3", "x": 1}, {}, [1]):
            with self.subTest(body=body):
                self.assertEqual(self.call("/api/voice/schedule/cancel", headers=self.ok_headers(), body=body)[0], 400)
        self.assertEqual(FakeService.seen, [])  # nothing refused reached the service
        status, body = self.call("/api/voice/schedule/cancel", headers=self.ok_headers(), body={"id": "a1b2c3"})
        self.assertEqual(status, 200, body)
        self.assertEqual(FakeService.seen, [("DELETE /v1/schedule/a1b2c3", None)])
        self.assertEqual(self.call("/api/voice/schedule/cancel", headers=self.ok_headers(), body={"id": "abcdef"})[0], 404)

    def test_a_typed_prompt_is_a_control_with_only_text(self):
        FakeService.seen.clear()
        self.assertEqual(self.call("/api/voice/prompt", headers={"X-Notes-Viewer": "1"}, body={"text": "hi"})[0], 401)
        headers = {"Cookie": f"nv_auth={self.token}", "Content-Type": "application/x-www-form-urlencoded"}
        self.assertEqual(self.call("/api/voice/prompt", headers=headers, body={"text": "hi"})[0], 403)
        for body in ({}, {"text": ""}, {"text": "  "}, {"text": 5}, {"text": "x" * 2001}, [1],
                     {"text": "hi", "endpoint": "office"}, {"text": "hi", "expect": "/"}):
            with self.subTest(body=body):
                self.assertEqual(self.call("/api/voice/prompt", headers=self.ok_headers(), body=body)[0], 400)
        self.assertEqual(self.call("/api/voice/prompt", headers=self.ok_headers(), body={"text": "x" * 20000})[0], 413)
        self.assertEqual(FakeService.seen, [])  # nothing refused reached the service
        with self.assertLogs("notes_viewer", "INFO") as logs:
            status, body = self.call("/api/voice/prompt", headers=self.ok_headers(), body={"text": " secret words "})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body), {"sent": True, "session": "s-1"})
        # the endpoint and the folder are fixed here, not by the request
        self.assertEqual(FakeService.seen, [("/v1/web/phone/prompt", {"text": "secret words", "expect": str(files.NOTES_ROOT)})])
        self.assertTrue(any("typed prompt" in m and "14 characters" in m for m in logs.output), logs.output)
        self.assertFalse(any("secret" in m for m in logs.output), "the text isn't logged")

    def test_a_refused_prompt_says_why(self):
        status, body = self.call("/api/voice/prompt", headers=self.ok_headers(), body={"text": "muted"})
        self.assertEqual((status, json.loads(body)), (403, {"error": "Phone is muted"}))

    def test_prompt_info_asks_for_the_notes_folders_agent(self):
        status, body = self.call("/api/voice/prompt", method="GET", headers={"Cookie": f"nv_auth={self.token}"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"allowed": True, "reason": None, "session": "s-1"})  # no directory
        self.assertEqual(self.call("/api/voice/prompt", method="GET")[0], 401)
        with mock.patch.object(voice_control, "VOICE_URL", "http://127.0.0.1:9"):
            self.assertEqual(voice_control.prompt_info()[0], 503)
            self.assertEqual(voice_control.prompt_send({"text": "hi"})[0], 503)

    def test_mute_goes_to_the_endpoint_as_enabled_only(self):
        FakeService.seen.clear()
        status, _ = self.call("/api/voice/endpoints/office", headers=self.ok_headers(), body={"enabled": False})
        self.assertEqual(status, 200)
        self.assertEqual(FakeService.seen, [("/v1/endpoints/office", {"enabled": False})])

    def test_devices_go_through_as_names(self):
        FakeService.seen.clear()
        status, _ = self.call("/api/voice/endpoints/office", headers=self.ok_headers(), body={"output": "Fosi"})
        self.assertEqual(status, 200)
        self.assertEqual(FakeService.seen[-1][1], {"output": "Fosi"})

    def test_other_fields_and_bad_ids_are_refused_without_a_call(self):
        FakeService.seen.clear()
        for path, body in (("/api/voice/endpoints/office", {"permissions": {"type": True}}),
                           ("/api/voice/endpoints/office", {"enabled": False, "name": "x"}),
                           ("/api/voice/endpoints/office", {"input": ""}),
                           ("/api/voice/endpoints/..%2Fstatus", {"enabled": False}),
                           ("/api/voice/endpoints/Bad%20Id", {"enabled": False}),
                           ("/api/voice/endpoints/office", [1, 2])):
            with self.subTest(path=path, body=body):
                status, _ = self.call(path, headers=self.ok_headers(), body=body)
                self.assertEqual(status, 400)
        self.assertEqual(FakeService.seen, [])

    def test_only_the_three_service_actions_exist(self):
        for action in ("status", "bootout", "../stop"):
            with self.subTest(action=action):
                status, _ = self.call(f"/api/voice/service/{action}", headers=self.ok_headers(), body={})
                self.assertEqual(status, 404)

    def test_service_actions_are_asked_of_the_app(self):
        asked = []

        def ask(do, name=None, timeout=None):
            asked.append((do, name))
            return {"ok": True, "children": [{"name": "local.dispatch", "wanted": True, "state": "running", "pid": 42}]}
        self.assertEqual(voice_control.loaded(ask), (True, "running", 42))
        for action in ("restart", "stop", "start"):
            self.assertTrue(voice_control.service_action(action, ask)["ok"])
        self.assertEqual(asked[1:], [(a, "local.dispatch") for a in ("restart", "stop", "start")])

        def gone(*a, **k):
            raise ConnectionRefusedError
        self.assertEqual(voice_control.loaded(gone), (False, None, None))
        self.assertFalse(voice_control.service_action("start", gone)["ok"])

    def test_the_phone_can_only_switch_the_notes_site_off(self):
        with mock.patch.object(voice_control, "_call", return_value=(200, {"ok": True})) as call:
            for body in ({"on": True}, {}, {"on": False, "folder": "/"}, [1]):
                self.assertEqual(self.call("/api/voice/site", headers=self.ok_headers(), body=body)[0], 400)
            call.assert_not_called()
            self.assertEqual(self.call("/api/voice/site", body={"on": False})[0], 401)
            self.assertEqual(self.call("/api/voice/site", headers=self.ok_headers(), body={"on": False})[0], 200)
            call.assert_called_once_with("POST", "/v1/config", {"notes": {"site_on": False}})

    def test_the_transcription_stream_relays_only_what_the_dictation_bubble_needs(self):
        status, _, body = self.raw("/api/voice/events", headers={"Cookie": f"nv_auth={self.token}"})
        self.assertEqual(status, 200)
        events = [json.loads(line[len("data: "):]) for line in body.decode().splitlines() if line.startswith("data: ")]
        # the transcript, the voice state and the submit cross over, with only their own fields; the stream then ends
        # (its end is reported as offline, so the page can say so)
        self.assertEqual(events, [{"event": "transcript", "text": "turn the", "partial": "lights off"},
                                  {"event": "voice", "state": "listening", "agent": "", "endpoint": ""},
                                  {"event": "submitted", "text": "x"}, {"event": "offline"}])
        self.assertIn(": keepalive", body.decode())
        self.assertEqual(self.raw("/api/voice/events")[0], 401)

    def test_levels_pass_on_only_the_numbers(self):
        status, body = self.call("/api/voice/levels", method="GET", headers={"Cookie": f"nv_auth={self.token}"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"levels": {"office": {"rms": 0.02, "peak": 0.1, "age": 0.05},
                                                       "kitchen": {"rms": None, "peak": 0.0, "age": None}}})
        self.assertEqual(self.call("/api/voice/levels", method="GET")[0], 401)
        with mock.patch.object(voice_control, "VOICE_URL", "http://127.0.0.1:9"):
            self.assertEqual(voice_control.levels(), (503, {"error": "Dispatch is not answering", "levels": {}}))

    def test_the_stream_says_offline_when_dispatch_is_down(self):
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
        with mock.patch.object(voice_control, "service_action", return_value={"ok": False, "action": "restart", "output": "x"}):
            status, body = self.call("/api/voice/service/restart", headers=self.ok_headers(), body={})
        self.assertEqual(status, 500)
        self.assertFalse(json.loads(body)["ok"])


def _wav(seconds, rate=16000, channels=1):
    """A WAV of a quiet tone, as bytes."""
    import io
    import wave
    n = int(seconds * rate)
    frames = b"".join(int(3000 * (1 if (i // 20) % 2 else -1)).to_bytes(2, "little", signed=True) * channels
                      for i in range(n))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return buf.getvalue()


def _m4a(seconds):
    """An AAC m4a, as an iPhone's Record Audio makes, of a quiet tone (made with afconvert)."""
    d = Path(tempfile.mkdtemp(dir=TMP))
    (d / "in.wav").write_bytes(_wav(seconds, 44100))
    subprocess.run(["/usr/bin/afconvert", "-f", "m4af", "-d", "aac", str(d / "in.wav"), str(d / "out.m4a")], check=True,
                   capture_output=True)
    return (d / "out.m4a").read_bytes()


class Shortcut(_Relay):
    """POST /api/voice/shortcut: the token as a Bearer header only, the type, size and rate limits, the decoding, and
    the reply read from the notes agent's transcript."""

    ROUTE = server.SHORTCUT_ROUTE

    def post(self, data, headers=None, bearer=True):
        h = {"Authorization": f"Bearer {self.token}"} if bearer else {}
        req = urllib.request.Request(self.base + self.ROUTE, data=data, method="POST", headers={**h, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                return res.status, dict(res.headers), res.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode()

    def test_only_the_bearer_token_opens_it_and_nothing_reaches_dispatch_without_it(self):
        FakeService.seen.clear()
        wav = _wav(0.5)
        with mock.patch.object(shortcut, "ask") as ask:
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {self.token}"},
                            {"Authorization": self.token}, {"Cookie": f"nv_auth={self.token}", "X-Notes-Viewer": "1"}):
                with self.subTest(headers=list(headers)):
                    status, h, _ = self.post(wav, headers, bearer=False)
                    self.assertEqual(status, 401)
                    self.assertEqual(h.get("WWW-Authenticate"), "Bearer")
            req = urllib.request.Request(f"{self.base}{self.ROUTE}?token={self.token}", data=wav, method="POST")
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req)
            self.assertEqual(e.exception.code, 401)  # never in the URL, where logs keep it
            ask.assert_not_called()
        self.assertEqual(FakeService.seen, [])

    def test_a_recording_is_decoded_to_16k_mono_and_the_reply_comes_back_as_text(self):
        got = []

        def ask(pcm, wait):
            got.append(len(pcm))
            return "what time is it", "It's **noon**."
        for name, data, seconds in (("m4a", _m4a(1.0), 1.0), ("wav", _wav(1.5, 44100, 2), 1.5)):
            with self.subTest(kind=name), mock.patch.object(shortcut, "ask", ask):
                status, headers, body = self.post(data, {"Content-Type": "audio/m4a"})
                self.assertEqual((status, body), (200, "It's **noon**.\n"))
                self.assertTrue(headers["Content-Type"].startswith("text/plain"))
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertAlmostEqual(got.pop() / 32000, seconds, delta=0.1)  # 16-bit samples at 16 kHz, one channel

    def test_wait_0_answers_as_soon_as_it_is_sent(self):
        got = []

        def ask(pcm, wait):
            got.append(wait)
            return "what time is it", "Sent: “what time is it”"
        with mock.patch.object(shortcut, "ask", ask):
            self.ROUTE = server.SHORTCUT_ROUTE + "?wait=0"
            self.assertEqual(self.post(_wav(0.5))[::2], (202, "Sent: “what time is it”\n"))
            self.ROUTE = server.SHORTCUT_ROUTE
            self.assertEqual(self.post(_wav(0.5))[0], 200)
        self.assertEqual(got, [0.0, shortcut.WAIT])

    def test_the_wait_asked_for_is_kept_within_bounds(self):
        for query, wait in (({}, shortcut.WAIT), ({"wait": ["0"]}, 0.0), ({"wait": ["5"]}, 5.0),
                            ({"wait": ["999"]}, shortcut.WAIT), ({"wait": ["-3"]}, 0.0), ({"wait": ["soon"]}, shortcut.WAIT)):
            with self.subTest(query=query):
                self.assertEqual(shortcut.wait_for(query), wait)

    def test_other_types_too_large_too_long_or_empty_are_refused_before_dispatch(self):
        with mock.patch.object(shortcut, "ask") as ask:
            for data in (b"<html>not audio</html>" * 4, b"\x00\x00\x00\x18ftypM4A garbage after" * 4,
                         b"RIFF\x00\x00\x00\x00AVI LIST"):
                with self.subTest(data=data[:12]):
                    self.assertEqual(self.post(data)[0], 415)
            with mock.patch.object(shortcut, "BODY_LIMIT", 1000):
                self.assertEqual(self.post(b"\0" * 1001)[0], 413)
            with mock.patch.object(shortcut, "RECORDING_MAX_SEC", 1):
                status, _, body = self.post(_wav(1.5))
                self.assertEqual(status, 413)
                self.assertIn("seconds", body)
            self.assertEqual(self.post(b"")[0], 400)
            ask.assert_not_called()

    def test_one_at_a_time_and_a_few_in_ten_minutes(self):
        now = [0.0]
        lim = shortcut.Limiter(count=2, window=600, clock=lambda: now[0])
        lim.take()
        with self.assertRaises(shortcut.Refused) as e:
            lim.take()  # the first is still going
        self.assertEqual(e.exception.status, 429)
        lim.done()
        lim.take()
        lim.done()
        with self.assertRaises(shortcut.Refused):
            lim.take()  # two in the window
        now[0] = 601
        lim.take()

    def test_a_refusal_from_dispatch_says_why_as_text(self):
        with mock.patch.object(shortcut, "ask", side_effect=shortcut.Refused(403, "Dispatch: iPhone is muted")):
            self.assertEqual(self.post(_wav(0.5))[::2], (403, "Dispatch: iPhone is muted\n"))

    def test_what_was_said_is_read_from_the_iphone_endpoint(self):
        self.assertEqual(voice_control.said(1), (["second"], 2))
        with mock.patch.object(voice_control, "VOICE_URL", "http://127.0.0.1:9"):
            self.assertEqual(voice_control.said(3), ([], 3))

    def test_the_recording_goes_to_the_iphone_endpoint_for_the_notes_folders_agent(self):
        FakeService.seen.clear()
        self.assertEqual(voice_control.recording(b"\0\0" * 100), (200, {"sent": "what time is it", "name": "iPhone"}))
        path, size = FakeService.seen[0]
        self.assertEqual(path, f"/v1/web/iphone/recording?expect={urllib.parse.quote(str(files.NOTES_ROOT))}")
        self.assertEqual(size, 200)

    def test_the_shortcut_downloads_with_the_token_only(self):
        f = TMP / "iphone" / "Dispatch.shortcut"
        with mock.patch.object(server, "SHORTCUT_PATH", f):
            cookie = {"Cookie": f"nv_auth={self.token}"}
            self.assertEqual(self.call(server.SHORTCUT_DOWNLOAD, "GET", cookie)[0], 404)
            f.parent.mkdir(exist_ok=True)
            f.write_bytes(b"AEA1signed")
            self.assertEqual(self.call(server.SHORTCUT_DOWNLOAD, "GET")[0], 401)
            self.assertEqual(self.call(server.SHORTCUT_DOWNLOAD, "GET", {"Authorization": f"Bearer {self.token}"})[0], 401)
            self.assertEqual(self.call(server.SHORTCUT_DOWNLOAD, "GET", cookie), (200, b"AEA1signed"))


class ShortcutReply(unittest.TestCase):
    """shortcut.ask: the reply to this prompt, read from the notes agent's transcript once it's done."""

    def turns(self, *pairs):
        """("user", "[from iPhone] words") is the user turn agent_view makes of words sent from the iPhone endpoint."""
        out = []
        for r, t in pairs:
            words, meta = prompt_meta.split(t)
            out.append({"role": r, "text": words, **({"endpoint": meta["endpoint"]} if meta else {})})
        return out

    def run_ask(self, states, sent="what time is it", wait=10, said=()):
        """states: (session, busy, turns) as the agent is on each read; the first is before the recording. said: what
        Dispatch has said on the endpoint by each read (the first before the recording)."""
        reads = iter(states)
        current = {}
        said_reads = iter(said)

        def spoken(since=0):
            texts = next(said_reads, said[-1] if said else [])
            return texts[since:], len(texts)

        def agent():
            sid, busy, turns = next(reads, states[-1])  # the last state stays
            current["turns"] = turns
            return sid, busy, None
        clock = [0.0]
        with mock.patch.object(voice_control, "agent", agent), \
                mock.patch.object(voice_control, "recording", return_value=(200, {"sent": sent, "name": "iPhone"})), \
                mock.patch.object(voice_control, "said", spoken), \
                mock.patch.object(agent_view, "current", lambda sid: ("e", {"turns": current["turns"]})):
            return shortcut.ask(b"pcm", wait=wait, poll=1, clock=lambda: clock[0],
                                sleep=lambda s: clock.__setitem__(0, clock[0] + s))

    def test_the_reply_after_this_prompt_once_the_agent_is_done(self):
        before = self.turns(("user", "[from iPhone] what day is it"), ("assistant", "Friday."))
        asked = before + self.turns(("user", "[from iPhone] what time is it"))
        states = [("s1", False, before), ("s1", True, before), ("s1", True, asked),
                  ("s1", True, asked + self.turns(("assistant", "Let me check."))),
                  ("s1", False, asked + self.turns(("assistant", "Let me check.\n\nIt's noon.")))]
        self.assertEqual(self.run_ask(states), ("what time is it", "Let me check.\n\nIt's noon."))

    def test_what_the_agent_said_aloud_comes_first_and_earlier_speech_is_left_out(self):
        asked = self.turns(("user", "[from iPhone] what time is it"))
        done = asked + self.turns(("assistant", "It's **noon**, Friday."))
        states = [("s1", False, []), ("s1", True, asked), ("s1", False, done)]
        said = [["an old answer"], ["an old answer"], ["an old answer", "It's noon."]]
        self.assertEqual(self.run_ask(states, said=said)[1], "It's noon.\n\n---\n\nIt's **noon**, Friday.")
        only_spoken = [("s1", False, []), ("s1", False, asked)]
        self.assertEqual(self.run_ask(only_spoken, said=[[], ["It's noon."]])[1], "It's noon.")

    def test_a_house_agent_answer_is_its_speech(self):
        states = [("s1", False, [])] * 3
        self.assertEqual(self.run_ask(states, said=[[], [], ["The lights are off."]])[1], "The lights are off.")

    def test_an_earlier_iphone_prompt_is_not_this_ones(self):
        before = self.turns(("user", "[from iPhone] what day is it"), ("assistant", "Friday."))
        states = [("s1", False, before)] * 3 + [("s1", False, before + self.turns(
            ("user", "[from iPhone] what time is it"), ("assistant", "Noon.")))]
        self.assertEqual(self.run_ask(states)[1], "Noon.")

    def test_a_new_session_is_read_from_its_start(self):
        old = self.turns(("user", "[from iPhone] a"), ("assistant", "b"), ("user", "c"))
        states = [("s1", False, old), ("s2", False, self.turns(("user", "[from iPhone] what time is it"),
                                                              ("assistant", "Noon.")))]
        self.assertEqual(self.run_ask(states)[1], "Noon.")

    def test_still_working_at_the_deadline_returns_what_is_there(self):
        asked = self.turns(("user", "[from iPhone] what time is it"), ("assistant", "Looking."))
        heard, reply = self.run_ask([("s1", False, [])] + [("s1", True, asked)] * 20, wait=3)
        self.assertTrue(reply.startswith("Looking.\n\n"))
        self.assertIn("Still working", reply)
        _, reply = self.run_ask([("s1", False, [])] + [("s1", True, [])] * 20, wait=3)
        self.assertIn("what time is it", reply)
        self.assertIn("Still working", reply)

    def test_with_no_wait_it_says_what_was_sent(self):
        self.assertEqual(self.run_ask([("s1", False, [])], wait=0), ("what time is it", "Sent: “what time is it”"))

    def test_nothing_heard_waits_for_nothing(self):
        self.assertEqual(self.run_ask([("s1", False, [])], sent=""), ("", "Nothing was heard."))

    def test_dispatch_refusing_it_is_a_refusal(self):
        with mock.patch.object(voice_control, "agent", return_value=(None, False, "x")), \
                mock.patch.object(voice_control, "recording", return_value=(409, {"error": "voice input is off"})):
            with self.assertRaises(shortcut.Refused) as e:
                shortcut.ask(b"pcm")
        self.assertEqual((e.exception.status, str(e.exception)), (409, "Dispatch: voice input is off"))


class Workers(_Relay):
    """The workers in the Agent page's Sub-agents panel: the notes agent's workers only, a few fields, and a follow-up as a control."""

    def get(self, path):
        status, body = self.call(path, method="GET", headers={"Cookie": f"nv_auth={self.token}"})
        return status, json.loads(body)

    def test_only_the_notes_agents_workers_with_only_what_the_page_shows(self):
        status, body = self.get("/api/voice/workers")
        self.assertEqual(status, 200, body)
        self.assertEqual([w["id"] for w in body["workers"]], ["1226-1500-abcd", "1226-1400-beef"])
        self.assertEqual(set(body["workers"][0]), set(voice_control.WORKER_FIELDS))  # no task, folder, screen, session
        self.assertEqual(self.call("/api/voice/workers", method="GET")[0], 401)

    def test_one_worker_as_a_conversation(self):
        status, w = self.get("/api/voice/workers/1226-1500-abcd")
        self.assertEqual(status, 200, w)
        self.assertEqual((w["status"], w["busy"], w["can_tell"], w["reason"]), ("idle", False, True, None))
        self.assertEqual([m["role"] for m in w["messages"]], ["user", "tool", "assistant"])  # no slash commands
        self.assertEqual(set(w["messages"][2]), {"role", "text", "time"})
        self.assertEqual({k: w["messages"][1].get(k) for k in ("command", "output", "error", "id")},
                         {"command": "make test", "output": "OK", "error": False, "id": None})  # a Bash call opens to these
        for key in ("prompt", "dir", "session", "screen", "endpoint", "report_to"):
            self.assertNotIn(key, w)
        self.assertEqual(self.call("/api/voice/workers/1226-1500-abcd", method="GET")[0], 401)
        _, closed = self.get("/api/voice/workers/1226-1400-beef")
        self.assertFalse(closed["can_tell"])
        self.assertIn("closed", closed["reason"])

    def test_another_agents_worker_a_label_or_a_bad_id_is_not_found(self):
        for ref in ("1226-1300-cafe", "fix-x", "1226-1500", "..%2F..%2Fstatus", "1226-1500-abcd%2Ftell", "nope"):
            with self.subTest(ref=ref):
                self.assertEqual(self.get(f"/api/voice/workers/{ref}")[0], 404)

    def test_a_follow_up_is_a_control_with_only_text(self):
        url = "/api/voice/workers/1226-1500-abcd/tell"
        FakeService.seen.clear()
        self.assertEqual(self.call(url, headers={"X-Notes-Viewer": "1"}, body={"text": "hi"})[0], 401)
        headers = {"Cookie": f"nv_auth={self.token}", "Content-Type": "application/x-www-form-urlencoded"}
        self.assertEqual(self.call(url, headers=headers, body={"text": "hi"})[0], 403)
        for body in ({}, {"text": ""}, {"text": 5}, {"text": "x" * 2001}, {"text": "hi", "id": "1226-1300-cafe"}, [1]):
            with self.subTest(body=body):
                self.assertEqual(self.call(url, headers=self.ok_headers(), body=body)[0], 400)
        self.assertEqual(self.call(url, headers=self.ok_headers(), body={"text": "x" * 20000})[0], 413)
        self.assertEqual(FakeService.seen, [])
        with self.assertLogs("notes_viewer", "INFO") as logs:
            status, body = self.call(url, headers=self.ok_headers(), body={"text": " secret words "})
        self.assertEqual((status, json.loads(body)), (200, {"sent": True, "status": "running"}))
        self.assertEqual(FakeService.seen, [("/v1/workers/1226-1500-abcd/tell", {"text": "secret words"})])
        self.assertTrue(any("1226-1500-abcd" in m and "14 characters" in m for m in logs.output), logs.output)
        self.assertFalse(any("secret" in m for m in logs.output), "the text isn't logged")

    def test_a_phone_dismisses_a_finished_notes_worker_only(self):
        FakeService.seen.clear()
        url = lambda wid: f"/api/voice/workers/{wid}/dismiss"
        self.assertEqual(self.call(url("1226-1500-abcd"), headers={"X-Notes-Viewer": "1"}, body={})[0], 401)
        self.assertEqual(self.call(url("1226-1500-abcd"), headers={"Cookie": f"nv_auth={self.token}"}, body={})[0], 403)
        for wid, body, code in (("1226-1300-cafe", {}, 404), ("fix-x", {}, 404), ("1226-1500-abcd", {"a": 1}, 400)):
            with self.subTest(wid=wid):
                self.assertEqual(self.call(url(wid), headers=self.ok_headers(), body=body)[0], code)
        with mock.patch.object(voice_control, "prompt_info", return_value=(200, {"allowed": False, "reason": "Phone is muted"})):
            self.assertEqual(self.call(url("1226-1500-abcd"), headers=self.ok_headers(), body={})[0], 409)
        with mock.patch.object(voice_control, "_worker", return_value=(200, {"status": "running"})):
            self.assertEqual(self.call(url("1226-1500-abcd"), headers=self.ok_headers(), body={})[0], 409)
        self.assertFalse(any(p.endswith("/dismiss") for p, _ in FakeService.seen))
        status, body = self.call(url("1226-1500-abcd"), headers=self.ok_headers(), body={})
        self.assertEqual((status, json.loads(body)), (200, {"dismissed": True}))
        self.assertEqual([p for p, _ in FakeService.seen if p.endswith("/dismiss")], ["/v1/workers/1226-1500-abcd/dismiss"])

    def test_a_follow_up_only_to_an_open_notes_worker_and_only_while_the_phone_may_type(self):
        FakeService.seen.clear()
        for wid, code in (("1226-1400-beef", 409), ("1226-1300-cafe", 404), ("fix-x", 404)):
            with self.subTest(wid=wid):
                status, _ = self.call(f"/api/voice/workers/{wid}/tell", headers=self.ok_headers(), body={"text": "hi"})
                self.assertEqual(status, code)
        with mock.patch.object(voice_control, "prompt_info", return_value=(200, {"allowed": False, "reason": "Phone is muted"})):
            status, body = self.call("/api/voice/workers/1226-1500-abcd/tell", headers=self.ok_headers(), body={"text": "hi"})
            self.assertEqual(status, 409)
            self.assertIn("Phone is muted", json.loads(body)["error"])
            self.assertFalse(self.get("/api/voice/workers/1226-1500-abcd")[1]["can_tell"])
        self.assertFalse(any(p.endswith("/tell") for p, _ in FakeService.seen))

    def test_dispatch_down(self):
        with mock.patch.object(voice_control, "VOICE_URL", "http://127.0.0.1:9"):
            self.assertEqual(voice_control.workers()[0], 503)
            self.assertEqual(voice_control.worker("1226-1500-abcd")[0], 503)
            self.assertEqual(voice_control.worker_tell("1226-1500-abcd", {"text": "hi"})[0], 503)


class FromTheMac(_Relay):
    """Other agents than the notes agent, and typing as Dispatch's own page did: only for a request from the Mac itself
    (a loopback client addressing a loopback name, with no proxy's forwarding header), on top of the token."""
    ELSEWHERE = "/Users/x/elsewhere"
    REMOTE = ({"Host": "notes.example.com"}, {"X-Forwarded-For": "203.0.113.9"}, {"Cf-Connecting-Ip": "203.0.113.9"},
              {"Host": "mac.local:8890"}, {"Forwarded": "for=203.0.113.9"})

    def get(self, path, headers=None):
        status, body = self.call(path, method="GET", headers={"Cookie": f"nv_auth={self.token}", **(headers or {})})
        return status, json.loads(body)

    def test_the_agents_listed_from_the_mac_and_from_elsewhere(self):
        status, body = self.get("/api/agents")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["local"])
        dirs = [a["directory"] for a in body["agents"]]
        self.assertEqual(dirs[0], str(files.NOTES_ROOT))  # the notes agent first, once
        self.assertEqual(len(dirs), 4)
        self.assertEqual(set(dirs[1:]), {"/Users/x/elsewhere", "/elsewhere", f"{files.NOTES_ROOT} [agent=haiku]"})  # another agent in that folder
        self.assertEqual([a["title"] for a in body["agents"] if a.get("title")], ["Haiku"])
        self.assertEqual([a.get("wake") for a in body["agents"]][0], "hey notes")  # the message box's "say “hey notes”"
        for headers in self.REMOTE:
            with self.subTest(headers=headers):
                status, body = self.get("/api/agents", headers)
                self.assertEqual(body, {"agents": [{"directory": str(files.NOTES_ROOT), "name": None, "notes": True}],
                                        "local": False})
        self.assertEqual(self.call("/api/agents", method="GET")[0], 401)  # the Mac still needs the token

    def test_the_page_knows_it_is_on_the_mac(self):
        cookie = {"Cookie": f"nv_auth={self.token}"}
        site = mock.patch.object(places, "site", return_value="")  # not the user's own
        site.start()
        self.addCleanup(site.stop)
        _, page = self.call("/", method="GET", headers=cookie)
        self.assertIn(b'<body class="on-mac">', page)
        self.assertIn(b'src="/static/agent.js?v=', page)  # the Agent view, before app.js
        self.assertLess(page.index(b"/static/agent.js"), page.index(b"/static/app.js"))
        for headers in self.REMOTE:
            with self.subTest(headers=headers):
                _, page = self.call("/", method="GET", headers={**cookie, **headers})
                self.assertIn(b"<body>", page)
                self.assertNotIn(b"on-mac", page)

    def test_the_page_knows_the_sites_address(self):
        cookie = {"Cookie": f"nv_auth={self.token}"}
        with mock.patch.object(places, "site", return_value="https://notes.example.com"):
            self.assertIn(b'<body class="on-mac" data-site="https://notes.example.com">', self.call("/", method="GET", headers=cookie)[1])
            self.assertIn(b'<body data-site="https://notes.example.com">', self.call("/", method="GET", headers={**cookie, **self.REMOTE[0]})[1])
        with mock.patch.object(places, "site", side_effect=ValueError):  # not one that can be used
            page = self.call("/", method="GET", headers=cookie)[1]
            self.assertIn(b'<body class="on-mac">', page)
        self.assertRegex(page, rb'data-model="/static/model\.js\?v=\d+" data-stl="/static/stl\.js\?v=\d+"')

    def test_a_model_is_given_as_one_and_only_as_a_download(self):
        (NOTES / "part.STL").write_bytes(b"solid x\n")
        self.addCleanup((NOTES / "part.STL").unlink)
        self.assertEqual(files.kind_of(NOTES / "part.STL"), "model")
        req = urllib.request.Request(self.base + "/api/raw?path=part.STL", headers={"Cookie": f"nv_auth={self.token}"})
        with urllib.request.urlopen(req) as got:
            self.assertEqual((got.status, got.headers["Content-Type"], got.read()), (200, "model/stl", b"solid x\n"))
            self.assertTrue(got.headers["Content-Disposition"].startswith("attachment"))

    def test_another_agents_conversation_only_from_the_mac(self):
        status, body = self.get("/api/agent?dir=/elsewhere")
        self.assertEqual(status, 200, body)
        self.assertIsNone(body["session"])  # Dispatch has one, but no transcript is here: nothing else is read
        for headers in self.REMOTE:
            with self.subTest(headers=headers):
                self.assertEqual(self.get("/api/agent?dir=/elsewhere", headers)[0], 403)
        # the notes folder by name is the notes agent: anyone with the token
        self.assertEqual(self.get(f"/api/agent?dir={urllib.parse.quote(str(NOTES))}", self.REMOTE[0])[0], 200)

    def test_another_agents_workers_only_from_the_mac(self):
        q = "?dir=" + urllib.parse.quote(self.ELSEWHERE)
        status, body = self.get("/api/voice/workers" + q)
        self.assertEqual([w["id"] for w in body["workers"]], ["1226-1300-cafe"])
        status, w = self.get("/api/voice/workers/1226-1300-cafe" + q)
        self.assertEqual((status, w["can_tell"]), (200, True))
        self.assertEqual(self.get("/api/voice/workers/1226-1300-cafe")[0], 404)  # without the dir: the notes agent's
        self.assertEqual(self.get("/api/voice/workers/1226-1500-abcd" + q)[0], 404)  # a notes worker isn't elsewhere's
        status, _ = self.call("/api/voice/workers/1226-1300-cafe/tell" + q, headers=self.ok_headers(), body={"text": "go"})
        self.assertEqual(status, 200)
        for headers in self.REMOTE:
            with self.subTest(headers=headers):
                self.assertEqual(self.get("/api/voice/workers" + q, headers)[0], 403)
                self.assertEqual(self.get("/api/voice/workers/1226-1300-cafe" + q, headers)[0], 403)
                status, _ = self.call("/api/voice/workers/1226-1300-cafe/tell" + q,
                                      headers={**self.ok_headers(), **headers}, body={"text": "go"})
                self.assertEqual(status, 403)

    def test_typing_as_dispatchs_own_page_only_from_the_mac(self):
        FakeService.seen.clear()
        body = {"directory": self.ELSEWHERE, "text": " hello "}
        status, raw = self.call("/api/voice/desk-prompt", headers=self.ok_headers(), body=body)
        self.assertEqual((status, json.loads(raw)), (200, {"sent": True, "session": "s-2"}))
        self.assertEqual(FakeService.seen, [("/v1/agents/prompt", {"directory": self.ELSEWHERE, "text": "hello"})])
        for headers in self.REMOTE:
            with self.subTest(headers=headers):
                status, _ = self.call("/api/voice/desk-prompt", headers={**self.ok_headers(), **headers}, body=body)
                self.assertEqual(status, 403)
        self.assertEqual(self.call("/api/voice/desk-prompt", headers={"X-Notes-Viewer": "1"}, body=body)[0], 401)
        self.assertEqual(self.call("/api/voice/desk-prompt", headers={**self.ok_headers(), "X-Notes-Viewer": "0"},
                                   body=body)[0], 403)
        for bad in ({"text": "x"}, {"directory": self.ELSEWHERE, "text": ""}, {**body, "endpoint": "office"}):
            self.assertEqual(self.call("/api/voice/desk-prompt", headers=self.ok_headers(), body=bad)[0], 400)
        self.assertEqual(len(FakeService.seen), 1)


class Desk(_Relay):
    """The desktop's tabs (desk.py): Dispatch's own calls relayed, for the paths it lists, from the Mac itself only, and
    a write with the header."""
    REMOTE = FromTheMac.REMOTE
    get = FromTheMac.get

    def test_a_read_is_relayed_from_the_mac_only(self):
        status, body = self.get("/api/desk/status")
        self.assertEqual((status, body["endpoints"][0]["name"]), (200, "Office"))
        status, body = self.get(f"/api/desk/v1/log?lines=120&token={self.token}")
        self.assertEqual(body, {"lines": ["/v1/log?lines=120"]})  # the query as it came, less the token
        for headers in self.REMOTE:
            with self.subTest(headers=headers):
                self.assertEqual(self.get("/api/desk/status", headers), (403, {"error": server.LOCAL_ONLY}))
        self.assertEqual(self.call("/api/desk/status", method="GET")[0], 401)  # the Mac still needs the token

    def test_only_the_listed_paths(self):
        for path in ("/api/desk/v1/web/phone/said", "/api/desk/", "/api/desk/hud", "/api/desk/v1/voices/%2E%2E",
                     "/api/desk/v1/status/x", "/api/desk/../v1/status"):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 404)
        FakeService.seen.clear()
        for path in ("/api/desk/v1/debug/event", "/api/desk/v1/web/phone/control", "/api/desk/v1/voices/a%2Fb/x"):
            with self.subTest(path=path):
                self.assertEqual(self.call(path, headers=self.ok_headers(), body={})[0], 404)
        self.assertEqual(self.call("/api/desk/v1/status", method="DELETE", headers=self.ok_headers())[0], 404)
        self.assertEqual(FakeService.seen, [])  # none of them reached the service

    def test_a_write_needs_the_header_and_the_mac(self):
        FakeService.seen.clear()
        status, raw = self.call("/api/desk/v1/audio/stop", headers=self.ok_headers(), body={})
        self.assertEqual((status, json.loads(raw)), (200, {"ok": True}))
        status, _ = self.call("/api/desk/v1/voices/Ann%20B/enrollments/2", method="DELETE", headers=self.ok_headers())
        self.assertEqual(status, 200)
        self.assertEqual(FakeService.seen, [("/v1/audio/stop", {}), ("DELETE /v1/voices/Ann%20B/enrollments/2", None)])
        refused = [({"X-Notes-Viewer": "1"}, 401), ({**self.ok_headers(), "X-Notes-Viewer": "0"}, 403)]
        refused += [({**self.ok_headers(), **headers}, 403) for headers in self.REMOTE]
        for headers, code in refused:
            with self.subTest(headers=headers):
                self.assertEqual(self.call("/api/desk/v1/config", headers=headers, body={"muted": True})[0], code)
                self.assertEqual(self.call("/api/desk/v1/schedule/a1b2c3", method="DELETE", headers=headers)[0], code)
        self.assertEqual(len(FakeService.seen), 2)

    def test_delete_is_refused_everywhere_else(self):
        for path in ("/api/voice/schedule/a1b2c3", "/api/raw?path=doc.md", "/"):
            with self.subTest(path=path):
                self.assertEqual(self.call(path, method="DELETE", headers=self.ok_headers())[0], 405)

    def test_the_event_stream_from_the_mac_only(self):
        req = urllib.request.Request(self.base + "/api/desk/events", headers={"Cookie": f"nv_auth={self.token}"})
        with urllib.request.urlopen(req, timeout=5) as res:
            self.assertEqual(res.headers["Content-Type"], "text/event-stream; charset=utf-8")
            body = res.read().decode()
        self.assertIn('"event": "voice"', body)
        self.assertIn('"agent-transcript"', body)  # all of it: the Mac's own page
        for headers in self.REMOTE:
            with self.subTest(headers=headers):
                self.assertEqual(self.get("/api/desk/events", headers)[0], 403)

    def test_every_call_the_page_makes_is_listed(self):
        """desk.js's calls (api(path[, body[, method]])) are ones desk.py relays: none is refused once it's out."""
        source = (server.STATIC / "desk.js").read_text()
        calls = re.findall(r'api\((["`])(/[^"`?]*)[^"`]*\1(,[^\n]*)?', source)
        self.assertGreater(len(calls), 20)
        for _, path, rest in calls:
            path = re.sub(r"\$\{[^}]*\}", "x", path)
            method = "DELETE" if rest and '"DELETE"' in rest else "POST" if rest else "GET"
            with self.subTest(call=f"{method} {path}"):
                self.assertTrue(desk.allowed(method, path))

    def test_the_agent_pages_dismiss_is_listed(self):
        """app.js's one call of its own (the X on a finished worker's card, on the Mac) is one desk.py relays."""
        source = (server.STATIC / "app.js").read_text()
        calls = re.findall(r"fetch\(`/api/desk(/[^`?]*)`, \{ method: '(\w+)'", source)
        self.assertEqual([(re.sub(r"\$\{[^}]*\}", "x", p), m) for p, m in calls], [("/v1/workers/x/dismiss", "POST")])
        self.assertTrue(desk.allowed("POST", "/v1/workers/x/dismiss"))

    def test_the_desk_sections_are_in_the_page(self):
        _, page = self.call("/", method="GET", headers={"Cookie": f"nv_auth={self.token}"})
        for name in (b"/static/desk.js", b"/static/desk.css", b"/static/vendor/qrcode.js", b'href="#/status"'):
            self.assertIn(name, page)
        self.assertLess(page.index(b"/static/desk.js"), page.index(b"/static/app.js"))


class Passes(unittest.TestCase):
    """passes.py on its own: the signature, the directory it names, and the expiry."""

    token = "unit-token"

    def test_round_trip_names_the_directory(self):
        segment, expires = passes.make(self.token, "sub/deep")
        self.assertEqual(passes.check(segment, self.token), "sub/deep")
        self.assertAlmostEqual(expires - time.time(), passes.LIFETIME_S, delta=5)
        self.assertEqual(passes.LIFETIME_S, 12 * 3600)

    def test_the_folder_itself_is_a_directory_too(self):
        segment, _ = passes.make(self.token, "")
        self.assertEqual(passes.check(segment, self.token), "")

    def test_another_token_does_not_pass(self):
        segment, _ = passes.make(self.token, "sub")
        with self.assertRaises(passes.Invalid):
            passes.check(segment, "other-token")

    def test_altered_passes_are_refused(self):
        segment, _ = passes.make(self.token, "sub")
        other, _ = passes.make(self.token, "")
        payload, _, _ = segment.partition(".")
        other_payload, _, _ = other.partition(".")
        _, _, mac = segment.partition(".")
        first = "B" if mac[0] == "A" else "A"
        for bad in (f"{payload}.{first}{mac[1:]}",  # the signature changed
                    f"{other_payload}.{mac}",  # the directory changed, with the old signature
                    f"{payload[:-1]}{'A' if payload[-1] != 'A' else 'B'}.{mac}",
                    "", "x", "no-dot", ".", "a.", ".b", "!!!.???", "%2e%2e.%2e"):
            with self.subTest(bad=bad[:30]):
                with self.assertRaises(passes.Invalid):
                    passes.check(bad, self.token)

    def test_expiry(self):
        segment, expires = passes.make(self.token, "sub")
        with mock.patch.object(passes, "_now", lambda: float(expires - 1)):
            self.assertEqual(passes.check(segment, self.token), "sub")
        with mock.patch.object(passes, "_now", lambda: float(expires)):
            with self.assertRaises(passes.Expired):
                passes.check(segment, self.token)


class NoteFrames(unittest.TestCase):
    """HTML notes: the sandbox header, the URLs of their passes, and what a pass may and may not reach."""

    request = Http.request

    @classmethod
    def setUpClass(cls):
        cls.token = auth.load_or_create(TMP / "note-token")
        cls.httpd = server.build("127.0.0.1", 0, cls.token)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def cookie(self):
        return {"Cookie": f"nv_auth={self.token}"}

    def mint(self, path):
        """(URL, pass segment, expiry) for an HTML note, from the app's own route."""
        status, _, body = self.request(f"/api/pass?path={path}", headers=self.cookie())
        self.assertEqual(status, 200, body)
        found = json.loads(body)
        return found["url"], found["url"].split("/")[2], found["expires"]

    def pass_for(self, dir_rel):
        segment, _ = passes.make(self.token, dir_rel)
        return segment

    def sandbox_tokens(self, headers):
        csp = headers["Content-Security-Policy"]
        directive = next(d.strip() for d in csp.split(";") if d.strip().startswith("sandbox"))
        return directive.split()[1:]

    def test_html_is_sandboxed_without_same_origin(self):
        status, headers, _ = self.request("/api/raw?path=sub/page.html", headers=self.cookie())
        self.assertEqual(status, 200)
        tokens = self.sandbox_tokens(headers)
        self.assertIn("allow-scripts", tokens)
        self.assertNotIn("allow-same-origin", tokens)
        self.assertNotIn("allow-top-navigation", tokens)
        self.assertIn("frame-ancestors 'self'", headers["Content-Security-Policy"])

    def test_non_html_keeps_its_own_csp(self):
        _, headers, _ = self.request("/api/raw?path=sub/pic.png", headers=self.cookie())
        self.assertTrue(headers["Content-Security-Policy"].startswith("default-src 'none'"))
        self.assertNotIn("sandbox", headers["Content-Security-Policy"])

    def test_pass_urls_need_the_token_and_only_html(self):
        self.assertEqual(self.request("/api/pass?path=sub/page.html")[0], 401)
        self.assertEqual(self.request("/api/pass?path=doc.md", headers=self.cookie())[0], 404)
        self.assertEqual(self.request("/api/pass?path=../etc", headers=self.cookie())[0], 403)
        url, _, expires = self.mint("sub/page.html")
        self.assertTrue(url.startswith("/n/"))
        self.assertTrue(url.endswith("/sub/page.html"))
        self.assertAlmostEqual(expires - time.time(), passes.LIFETIME_S, delta=5)

    def test_the_note_loads_through_its_pass_without_a_cookie(self):
        url, _, _ = self.mint("sub/page.html")
        status, headers, body = self.request(url)
        self.assertEqual(status, 200)
        self.assertIn(b"<h1>Page</h1>", body)
        self.assertIn("sandbox", headers["Content-Security-Policy"])
        self.assertNotIn("allow-same-origin", self.sandbox_tokens(headers))

    def test_sibling_and_subfolder_files_load_through_the_pass(self):
        _, seg, _ = self.mint("sub/page.html")
        status, headers, body = self.request(f"/n/{seg}/sub/pic.png")
        self.assertEqual(status, 200)
        self.assertIn("image/png", headers["Content-Type"])
        self.assertTrue(body.startswith(b"\x89PNG"))
        status, headers, body = self.request(f"/n/{seg}/sub/deep/style.css")
        self.assertEqual(status, 200)
        self.assertIn(b"color: red", body)
        status, _, body = self.request(f"/n/{seg}/sub/pic.png", method="HEAD")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")

    def test_a_font_may_be_fetched_across_origins_and_nothing_else(self):
        _, seg, _ = self.mint("sub/page.html")
        _, headers, _ = self.request(f"/n/{seg}/sub/font.woff")
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")
        _, headers, _ = self.request(f"/n/{seg}/sub/pic.png")
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_a_pass_does_not_reach_the_parent_folder(self):
        _, seg, _ = self.mint("sub/page.html")
        self.assertEqual(self.request(f"/n/{seg}/doc.md")[0], 403)
        self.assertEqual(self.request(f"/n/{seg}/blob.bin")[0], 403)

    def test_traversal_through_a_pass_is_refused(self):
        _, seg, _ = self.mint("sub/page.html")
        for rest in ("../doc.md", "%2e%2e/doc.md", "%2E%2E%2Fdoc.md", "sub/../../doc.md", "./../doc.md",
                     "..%5Cdoc.md", "%2e%2e%2f.claude%2fsettings.json", "sub/%00x"):
            with self.subTest(rest=rest):
                self.assertEqual(self.request(f"/n/{seg}/{rest}")[0], 403)

    def test_symlinks_out_of_the_folder_or_the_pass_are_refused(self):
        _, seg, _ = self.mint("sub/page.html")
        self.assertEqual(self.request(f"/n/{seg}/escape")[0], 403)  # out of the notes folder
        self.assertEqual(self.request(f"/n/{seg}/up.md")[0], 403)  # inside the folder, but in its parent
        self.assertEqual(self.request(f"/n/{seg}/hiddenlink/settings.json")[0], 403)
        self.assertEqual(self.request(f"/n/{seg}/.claude/settings.json")[0], 403)

    def test_a_pass_reaches_no_other_route(self):
        root = self.pass_for("")
        self.assertEqual(self.request(f"/n/{root}/api/voice/status")[0], 404)
        self.assertEqual(self.request(f"/n/{root}/api/list?path=")[0], 404)
        self.assertEqual(self.request(f"/n/{root}/api/voice/events")[0], 404)
        for path in (f"/api/voice/status?token={root}", f"/api/list?path=&token={root}",
                     f"/api/agent?token={root}", f"/api/raw?path=doc.md&token={root}",
                     f"/api/voice/status?pass={root}"):
            with self.subTest(path=path[:40]):
                self.assertEqual(self.request(path)[0], 401)
        self.assertEqual(self.request("/api/voice/status", headers={"Cookie": f"nv_auth={root}"})[0], 401)

    def test_a_pass_is_read_only(self):
        _, seg, _ = self.mint("sub/page.html")
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            with self.subTest(method=method):
                headers = {**self.cookie(), "X-Notes-Viewer": "1"}
                self.assertEqual(self.request(f"/n/{seg}/sub/pic.png", method=method, headers=headers)[0], 405)
                self.assertEqual(self.request(f"/n/{seg}/sub/page.html", method=method)[0], 405)

    def test_an_expired_pass_is_refused_with_a_notice(self):
        url, seg, expires = self.mint("sub/page.html")
        with mock.patch.object(passes, "_now", lambda: float(expires)):
            status, headers, body = self.request(url)
            self.assertEqual(status, 410)
            self.assertIn(b"expired", body)
            self.assertIn("sandbox", headers["Content-Security-Policy"])
            self.assertEqual(self.request(f"/n/{seg}/sub/pic.png")[0], 410)

    def test_a_tampered_or_foreign_pass_is_refused(self):
        _, seg, _ = self.mint("sub/page.html")
        payload, _, mac = seg.partition(".")
        first = "B" if mac[0] == "A" else "A"
        root_payload, _, _ = self.pass_for("").partition(".")
        foreign, _ = passes.make("someone-elses-token", "sub")
        for bad in (f"{payload}.{first}{mac[1:]}", f"{root_payload}.{mac}", foreign):
            with self.subTest(bad=bad[:30]):
                self.assertEqual(self.request(f"/n/{bad}/sub/pic.png")[0], 403)
                self.assertEqual(self.request(f"/n/{bad}/sub/page.html")[0], 403)
        self.assertEqual(self.request("/n/not-a-pass/sub/pic.png")[0], 403)
        self.assertEqual(self.request(f"/n/{seg}")[0], 404)

    def test_the_access_log_keeps_the_token_and_the_pass_out(self):
        url, seg, _ = self.mint("sub/page.html")
        log_lines = []

        class Capture(logging.Handler):
            def emit(self, record):
                log_lines.append(self.format(record))

        handler = Capture()
        logger = logging.getLogger("notes_viewer.http")
        level = logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            self.request(f"/?token={self.token}")
            self.request(url)
            self.request(f"/n/{seg}/sub/pic.png")
        finally:
            logger.removeHandler(handler)
            logger.setLevel(level)
        text = "\n".join(log_lines)
        self.assertNotIn(self.token, text)
        self.assertNotIn(seg, text)
        self.assertIn("/n/<pass>/sub/pic.png", text)

    def test_redaction_of_a_request_line(self):
        self.assertEqual(server.redact('"GET /api/list?path=&token=abc HTTP/1.1" 200 -'),
                         '"GET /api/list HTTP/1.1" 200 -')
        self.assertEqual(server.redact('"GET /n/abc.def/sub/x.png?t=1 HTTP/1.1" 200 -'),
                         '"GET /n/<pass>/sub/x.png HTTP/1.1" 200 -')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


if __name__ == "__main__":
    unittest.main()
