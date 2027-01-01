"""The files the agents work on (dispatch/notes_viewer/agent_files.py): how one gets on the list, what is never served, and the
routes, asked of a real server on a spare port. A made-up home folder, sessions and secrets; nothing of the user's is read.

Run with `make test`.
"""
import http.client
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from dispatch import config, places
from dispatch.notes_viewer import agent_files as af
from dispatch.notes_viewer import agent_view, files, server, thumbs, voice_control
from dispatch.voice import agent as sessions

TOKEN = "t0ken-of-the-site-0123456789"
SID, OLD, WSID, OSID = (f"{c * 8}-1111-4222-8333-444444444444" for c in "abcd")
WID, OTHER = "1228-1000-aaaa", "1228-1001-bbbb"
STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"
NODE = shutil.which("node")
PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x20\0\0\0\x10" + b"\0" * 20
PEM = "-----BEGIN PRIVATE KEY-----\n" + "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----\n"


def stamp(ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago))


class Case(unittest.TestCase):
    """A home folder with notes, a project, a worker of the notes agent and one of another agent."""

    def setUp(self):
        tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="agent-files-")))
        self.addCleanup(shutil.rmtree, tmp, True)
        self.home = tmp / "home"
        self.notes, self.work, self.projects = self.home / "notes", self.home / "code/site", tmp / "home/.claude/projects"
        self.workers = tmp / "home/.local/state/dispatch/workers"
        for d in (self.notes, self.work, self.projects, self.workers):
            d.mkdir(parents=True)
        for d in (tmp, self.home):
            os.chmod(d, 0o755)
        self.settings = self.home / ".config/dispatch/config.json"
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text("{}")
        self.token = self.home / "code/keep/site-file"
        self.write("code/keep/site-file", TOKEN)
        self.write("notes/todo.md", "# Todo\n")
        self.write("code/site/index.html", "<script src=a.js></script><h1>Hi</h1>")
        self.write("code/site/app.py", "print('hi')\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DISPATCH_", "NOTES_VIEWER_"))}
        env.update(HOME=str(self.home), NOTES_VIEWER_TOKEN_FILE=str(self.token))
        for p in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(files, "NOTES_ROOT", self.notes),
                  mock.patch.object(agent_view, "PROJECTS_ROOT", self.projects), mock.patch.object(sessions, "WORKERS", str(self.workers)),
                  mock.patch.object(config, "PATH", str(self.settings)), mock.patch.object(af, "FRESH_S", 0),
                  mock.patch.dict(places._agent_files, {"stamp": None, "on": False}),
                  mock.patch.dict(places._site_on, {"stamp": None, "on": False}), mock.patch.object(af, "shared", af.Index())):
            p.start()
            self.addCleanup(p.stop)
        af._looks.clear()
        af._scans.clear()

    def write(self, rel, data="x\n", mode=0o644):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())
        os.chmod(path, mode)
        return str(path)

    def session(self, lines, sid=SID, folder=None):
        d = self.projects / agent_view.re.sub(r"[^A-Za-z0-9]", "-", str(folder or self.notes))
        d.mkdir(exist_ok=True)
        with open(d / f"{sid}.jsonl", "a") as f:
            f.writelines(json.dumps(x) + "\n" for x in lines)
        return str(d / f"{sid}.jsonl")

    def said(self, text, ago=60, **more):
        return {"type": "assistant", "timestamp": stamp(ago), "cwd": str(self.notes),
                "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}, **more}

    def edit(self, path, ago=60, tool="Edit", error=False, tid=None, key="file_path"):
        tid = tid or f"t{path}{ago}"
        return [{"type": "assistant", "timestamp": stamp(ago), "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": tid, "name": tool, "input": {key: str(path)}}]}},
                {"type": "user", "timestamp": stamp(ago), "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": tid, "content": "ok", **({"is_error": True} if error else {})}]}}]

    def worker(self, wid, sid, lines, report_to, title="Build the site"):
        (self.workers / wid).mkdir()
        path = self.session(lines, sid, self.work)
        (self.workers / wid / "meta.json").write_text(json.dumps({
            "id": wid, "session": sid, "dir": str(self.work), "report_to": str(report_to), "title": title, "transcript": path}))
        os.utime(self.workers)

    def listed(self, **k):
        return [e.get("path") or f"note:{e['note']}" for e in af.shared.get(**k)[0]]


class OnTheList(Case):
    def test_made_changed_or_named_newest_first_with_who_it_was(self):
        self.write("code/a.py"), self.write("code/b.txt"), self.write("code/site/out/plan.md", "# Plan")
        self.session([*self.edit(self.home / "code/a.py", 300), self.said("I put it in `~/code/b.txt`.", 200)])
        self.worker(WID, WSID, [self.said("The plan is in out/plan.md, for you.", 100)], self.notes)
        got = [af.public(e) for e in af.shared.get()[0]]
        self.assertEqual([(e["path"], e["changed"], e["from"]["kind"], e["from"]["name"], e["folder"]) for e in got], [
            ("code/site/out/plan.md", False, "worker", "Build the site", "~/code/site/out"),
            ("code/b.txt", False, "agent", "notes", "~/code"), ("code/a.py", True, "agent", "notes", "~/code")])
        self.assertEqual((got[0]["from"]["id"], got[1]["from"]["id"]), (WID, None))  # no session's id
        self.assertNotIn("real", got[0])

    def test_only_what_an_agent_said_or_did_counts(self):
        for n in "abcdefghi":
            self.write(f"code/{n}.txt")
        at = str(self.home / "code")
        self.session([
            {"type": "user", "timestamp": stamp(9), "message": {"role": "user", "content": f"look at {at}/a.txt"}},
            {"type": "user", "timestamp": stamp(9), "message": {"role": "user", "content": [{"type": "text", "text": f"`{at}/b.txt`"}]}},
            {"type": "assistant", "timestamp": stamp(9), "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "r", "name": "Read", "input": {"file_path": f"{at}/c.txt"}},
                {"type": "tool_use", "id": "s", "name": "Bash", "input": {"command": f"cat {at}/d.txt"}},
                {"type": "thinking", "thinking": f"{at}/i.txt"}]}},
            {"type": "user", "timestamp": stamp(9), "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "r", "content": f"see {at}/e.txt"}]}},
            *self.edit(f"{at}/f.txt", error=True),  # refused, or it failed
            self.said(f"The page says:\n\n```\n{at}/g.txt\n```\n> {at}/h.txt\n"),
            {"type": "api-request-blob", "message": {"role": "assistant", "content": [{"type": "text", "text": f"{at}/i.txt"}]}}])
        self.assertEqual(self.listed(), [])

    def test_a_call_still_waiting_and_a_line_still_being_written_count_when_they_are_done(self):
        path = self.write("code/a.py")
        use, result = self.edit(path)
        at = self.session([use])
        self.assertEqual(self.listed(), [])
        with open(at, "a") as f:
            f.write(json.dumps(result))
        self.assertEqual(self.listed(), [])
        with open(at, "a") as f:
            f.write("\n")
        self.assertEqual(self.listed(), ["code/a.py"])

    def test_the_workers_of_another_agent_and_old_sessions_are_not_in_it(self):
        self.write("code/a.py"), self.write("code/b.py")
        self.worker(OTHER, OSID, self.edit(self.home / "code/a.py"), self.work)
        old = self.session(self.edit(self.home / "code/b.py"), OLD)
        os.utime(old, (1, 1))
        self.assertEqual(self.listed(), [])
        self.assertEqual(self.listed(directory=str(self.work)), ["code/a.py"])

    def test_a_note_is_listed_as_a_note(self):
        self.session([self.said("Added it to todo.md and `sub/none.md`.")])
        entry, = af.listing(outside=False)["files"]
        self.assertEqual((entry["note"], entry["name"], "path" in entry), ("todo.md", "todo.md", False))

    def test_a_subagents_edits_count_and_its_words_do_not(self):
        self.write("code/a.py"), self.write("code/b.py")
        main = Path(self.session([self.said("Done.")]))
        sub = main.with_suffix("") / "subagents"
        sub.mkdir(parents=True)
        lines = [*self.edit(self.home / "code/a.py"), self.said(f"and {self.home}/code/b.py")]
        (sub / "agent-1.jsonl").write_text("\n".join(map(json.dumps, lines)) + "\n")
        self.assertEqual(self.listed(), ["code/a.py"])


class Shown(Case):
    """What the Artifacts tab shows of the list (for_viewing.py), which decides nothing about what opens."""

    def shown(self):
        return sorted(e.get("path") or f"note:{e['note']}" for e in af.listing()["files"])

    def create(self, path, ago=60):
        use, result = self.edit(path, ago, tool="Write")
        return [use, {**result, "toolUseResult": {"type": "create", "filePath": str(path)}}]

    def point(self, *rels):
        for rel in rels:
            self.write(rel, "# x\n" if rel.endswith("md") else "x")
        self.session([self.said(" and ".join(f"`~/{r}`" for r in rels))])

    def old(self, rel):
        """A file, and its folder, from long before the session."""
        path = self.write(rel, "# x\n")
        for p in (path, os.path.dirname(path)):
            subprocess.run(["/usr/bin/SetFile", "-d", "01/02/2020 10:00:00", p], check=True)
            self.assertLess(os.stat(p).st_birthtime, time.time() - 9e6)
        return path

    def test_what_was_made_to_be_looked_at(self):
        good = ["ai/a/report.md", "ai/b/page.html", "ai/c/paper.pdf", "ai/d/drawing.png", "ai/e/part.stl", "ai/f/voice.wav", "ai/g/costs.csv", "ai/h/README.md"]
        self.point(*good)
        self.assertEqual(self.shown(), good)

    def test_code_and_a_projects_own_things_are_not_but_still_open(self):
        bad = ["code/site/app.js", "code/site/run.sh", "code/site/a.css", "code/site/settings.json", "code/site/Makefile", "code/site/a.patch", "code/site/requirements.txt",
               "code/site/docs/api.md", "code/site/README.md", "code/site/skills/x/SKILL.md", "code/site/CHANGELOG.md", "code/site/static/index.html",
               "code/site/test_page.html", "code/site/icons/icon.png", "ai/x-shots/phone.png", "ai/x/screenshot-2.png", "ai/x/run.log"]
        (self.work / ".git").mkdir()
        self.point(*bad)
        self.assertEqual(self.shown(), [])
        self.assertEqual(sorted(self.listed()), sorted(bad))
        self.assertEqual(len(af.links(SID)["links"]), len(bad))
        for rel in bad:
            f = af.opened(rel)[1]
            f.close()

    def test_only_what_an_agent_pointed_to(self):
        self.write("ai/a/quiet.md", "# x\n"), self.write("ai/b/linked.md", "# x\n")
        self.session([*self.create(self.home / "ai/a/quiet.md"), *self.create(self.home / "ai/b/linked.md"),
                      self.said("See https://notes.example.com/#/agent-files/ai%2Fb%2Flinked.md.")])
        self.assertEqual(self.shown(), ["ai/b/linked.md"])

    @unittest.skipUnless(os.path.exists("/usr/bin/SetFile"), "SetFile isn't installed")
    def test_a_file_from_before_is_not_one_it_made(self):
        named, changed = self.old("ai/a/old.md"), self.old("ai/b/cv.md")
        again, shell = self.old("ai/c/made.md"), self.old("ai/d/made.html")
        self.session([{"type": "assistant", "timestamp": stamp(90), "message": {"role": "assistant", "content": [
                          {"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": f"cat > {shell} <<'E'\nx\nE"}}]}},
                      *self.edit(changed), *self.create(again), *self.edit(again, 50), *self.edit(shell),
                      self.said(f"{named}, {changed}, {again} and {shell}")])
        self.assertEqual(self.shown(), ["ai/c/made.md", "ai/d/made.html"])

    def test_in_downloads_only_what_a_command_put_there(self):
        self.write("Downloads/invoice.pdf"), self.write("Downloads/map.pdf")
        self.session([{"type": "assistant", "timestamp": stamp(90), "message": {"role": "assistant", "content": [
                          {"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "cp out/map.pdf ~/Downloads/map.pdf && ls ~/Downloads/invoice.pdf"}}]}},
                      self.said("~/Downloads/invoice.pdf and ~/Downloads/map.pdf")])
        self.assertEqual(self.shown(), ["Downloads/map.pdf"])

    def test_a_set_has_one_entry(self):
        self.point("ai/m/index.html", "ai/m/a.html", "ai/m/b.html", "ai/m/parts/c.html", "ai/m/two/index.html", "ai/m/two/d.html",
                   "ai/r/REPORT.md", "ai/r/samples/one.wav", "ai/r/chart.png", "ai/r/other.html")
        self.assertEqual(self.shown(), ["ai/m/index.html", "ai/m/two/index.html", "ai/r/REPORT.md", "ai/r/other.html"])

    def test_an_index_stands_for_a_part_that_was_named(self):
        for n in ("index", "a"):
            self.write(f"ai/m/{n}.html", f"<title>{n} page</title>x")
        self.session([*self.create(self.home / "ai/m/index.html", 90), self.said("Look at ~/ai/m/a.html", 30)])
        entry, = af.listing()["files"]
        self.assertEqual((entry["path"], entry["title"]), ("ai/m/index.html", "index page"))
        self.assertAlmostEqual(entry["at"], time.time() - 30, delta=5)
        self.assertFalse({"born", "pointed", "real"} & set(entry))

    def test_one_made_later_and_a_folder_of_many_things_are_no_set(self):
        self.session([self.said("On it.", 20000)])
        self.point("ai/r/REPORT.md", "ai/r/new.png", "pics/index.html", "pics/x.html")
        os.utime(self.home / "ai/r/REPORT.md", (time.time() - 9000,) * 2)
        self.assertEqual(self.shown(), ["ai/r/REPORT.md", "ai/r/new.png", "pics/index.html", "pics/x.html"])

    def test_notes_stay_whatever_they_are(self):
        self.write("notes/app.js")
        self.session([self.said("todo.md and app.js")])
        self.assertEqual(self.shown(), ["note:app.js", "note:todo.md"])

    def test_what_a_shell_command_writes(self):
        for command, names in (("cat > a/x.md <<E", ["x.md"]), ("x 2>/dev/null; y 2>&1", []), ("echo >> log.md", []), ("tool -o out.pdf in.md", ["out.pdf"]),
                               ("tool --out=b.png", ["b.png"]), ("cp a.md '~/c d/b.md'; ls z.md", ["b.md"]), ("grep x a.md | tee y.txt", ["y.txt"])):
            found = [os.path.basename(m.group(1) or m.group(2)) for m in af._WRITTEN.finditer(command)]
            self.assertEqual(found, names, command)


class NeverServed(Case):
    """Whatever an agent did with them."""

    REFUSED = (
        ".ssh/id_rsa", ".ssh/config", ".env", "code/site/.env", "code/site/.env.local", "code/site/prod.env", "code/id_ed25519", "code/server.pem",
        "code/tls.key", "code/api.token", "code/api-token.txt", "code/clientSecret.json", "code/credentials.json", "code/my passwords.txt",
        "code/secrets/a.txt", "code/api_key.txt", "code/vault.kdbx", "code/login.keychain-db", ".password-store/bank.gpg", ".claude/x.md",
        ".config/dispatch/voices.json", ".config/dispatch/transcripts/day.json", "code/voices.json", "Library/Messages/chat.db", "code/chat.db",
        "Library/Application Support/Google/Chrome/Default/History.txt", "Library/Logs/dispatch.txt", "library/Notes/a.txt", ".hidden.txt",
        "code/.git/config.txt", "code/node_modules/x/index.js", "code/__pycache__/a.txt", "code/.venv/a.py", "code/tmp/a.txt", "code/a.swp",
        "code/cookies.txt", "code/id_rsa.txt", "code/recovery-codes.md")

    def test_by_its_name_or_its_folder(self):
        for rel in self.REFUSED:
            self.write(rel)
        self.session([x for rel in self.REFUSED for x in self.edit(self.home / rel)] + [self.said(f"`~/{rel}`") for rel in self.REFUSED])
        self.assertEqual(self.listed(), [])
        for rel in self.REFUSED:
            with self.subTest(rel=rel):
                self.assertIsNotNone(af.refused(str(self.home / rel)))
                with self.assertRaises(files.Forbidden):
                    af.open_file(str(self.home / rel))

    def test_names_that_only_look_like_one(self):
        for rel in ("code/tokenizer.py", "code/environment.md", "code/keyboard.js", "code/secretary.txt", "code/template.html", "code/Library/a.md"):
            self.assertIsNone(af.refused(str(self.home / rel)), rel)

    def test_by_what_it_says(self):
        jwt = ".".join(("eyJhbGciOiJIUzI1NiJ9", "eyJpc3MiOiJhYmNkZWYifQ", "c2lnbmF0dXJlLXNpZ25hdHVyZQ"))
        for i, text in enumerate((PEM, "key = sk-ant-" + "a1B2" * 10, "ghp_" + "a" * 36, "AKIA" + "ABCD" * 4, jwt, f"open /?token={TOKEN}")):
            path = self.write(f"code/n{i}.md", "# Notes\n" + text)
            with self.subTest(i=i):
                with self.assertRaises(af.Refused):
                    af.look(path)
                with self.assertRaises(af.Refused):
                    af.open_file(path)
        af.look(self.write("code/how.md", "a file that starts with -----BEGIN PRIVATE KEY----- is a key"))

    def test_a_link_to_one_a_second_name_for_one_and_special_files(self):
        self.write(".ssh/id_rsa", "x")
        os.symlink(self.home / ".ssh/id_rsa", self.work / "readme.txt")
        os.symlink(self.home / ".ssh", self.work / "docs")
        os.symlink("/etc/hosts", self.work / "hosts.txt")
        os.link(self.write(".ssh/config"), self.work / "conf.txt")
        os.mkfifo(self.work / "pipe.txt")
        for name in ("readme.txt", "docs/id_rsa", "hosts.txt", "conf.txt", "pipe.txt", "."):
            with self.subTest(name=name):
                for get in (af.look, af.open_file):
                    with self.assertRaises((files.Forbidden, files.NotFound)):
                        get(str(self.work / name))

    def test_a_private_file_or_folder_a_browsers_profile_and_a_password_store(self):
        self.write("code/mine.txt", mode=0o600)
        self.write("clips/voice.wav")
        os.chmod(self.home / "clips", 0o700)
        self.write("profile/Default/notes.txt"), self.write("profile/Local State")
        self.write("pass/mail.txt"), self.write("pass/.gpg-id")
        for rel in ("code/mine.txt", "clips/voice.wav", "profile/Default/notes.txt", "pass/mail.txt"):
            with self.subTest(rel=rel), self.assertRaises(af.Refused):
                af.look(str(self.home / rel))

    def test_kinds_it_cannot_show_and_files_too_large(self):
        for rel, data, why in (("code/a.zip", b"PK\0\0", "kind"), ("code/a.bin", b"\0\1", "kind"), ("code/big.txt", b"x" * 200, "large")):
            path = self.write(rel, data)
            with mock.patch.object(af, "TEXT_MAX", 100), self.assertRaises(af.Refused) as e:
                af.look(path)
            self.assertEqual(e.exception.why, why)

    def test_a_3d_model_is_one_it_can_show_and_may_be_large(self):
        path = self.write("code/part.stl", b"\0" * 200)
        with mock.patch.object(af, "TEXT_MAX", 100):
            self.assertEqual(af.look(path)["kind"], "model")

    def test_dispatchs_own_folders_wherever_a_setting_has_them(self):
        path = self.write("heard/day.md")
        af.look(path)
        with mock.patch.dict(os.environ, DISPATCH_TRANSCRIPTS=str(self.home / "heard")), self.assertRaises(af.Refused):
            af.look(path)
        with self.assertRaises(af.Refused):
            af.look(str(self.token))

    def test_nothing_in_documents_is_read_before_it_is_opened(self):
        """macOS would ask the user, for a list nobody opened."""
        path = self.write("Documents/plan.md", PEM)
        with mock.patch("builtins.open", side_effect=AssertionError("read")):
            self.assertEqual(af.look(path)["path"], "Documents/plan.md")
        with self.assertRaises(af.Refused):
            af.open_file(path)


class InReplies(unittest.TestCase):
    def test_what_may_be_a_path(self):
        text = ("Made /Users/me/a.py, ~/b/c.md:12 and sub/d.js:3:7. See `my notes/e f.txt` and [the chart](out/g%20h.png \"Chart\"), "
                "![p](<i j.png>) [k](file:///Users/me/k.md#L9) **l.md**; not https://x.example/m.md, [n](https://x.example/n.md), "
                "and/or, `ls -la`, 3.5, e.g. or me@x.example/o.")
        self.assertEqual({w: (p, n) for w, p, n in af.mentions(text) if w not in ("e.g", "me@x.example/o")}, {
            "/Users/me/a.py": ("/Users/me/a.py", None), "~/b/c.md:12": ("~/b/c.md", 12), "sub/d.js:3:7": ("sub/d.js", 3),
            "my notes/e f.txt": ("my notes/e f.txt", None), "out/g h.png": ("out/g h.png", None), "i j.png": ("i j.png", None),
            "file:///Users/me/k.md#L9": ("/Users/me/k.md", 9), "l.md": ("l.md", None)})

    def test_a_long_reply_takes_no_time(self):
        for text in ("a." * 40_000, "/a" * 40_000, "[" * 40_000, "`a" * 40_000, "../" * 20_000, "a:1" * 20_000):
            start = time.monotonic()
            af.mentions(text)
            self.assertLess(time.monotonic() - start, 2, text[:4])


class Routes(Case):
    LOCAL = {}
    PHONE = {"Host": "notes.example.com", "X-Forwarded-For": "203.0.113.7"}

    def setUp(self):
        super().setUp()
        self.httpd = server.build("127.0.0.1", 0, TOKEN)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        for name, value in (("agent", (SID, False, None)),
                            ("agents", (200, {"agents": [{"directory": str(self.notes)}, {"directory": str(self.work)}]}))):
            p = mock.patch.object(voice_control, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def ask(self, path, method="GET", **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            c.request(method, path, headers={"Host": f"127.0.0.1:{self.port}", "Cookie": f"nv_auth={TOKEN}", **headers})
            r = c.getresponse()
            return r.status, r.read(), r.headers
        finally:
            c.close()

    def raw(self, rel, extra="", **headers):
        return self.ask(f"/api/agent-files/raw?path={quote(rel, safe='')}{extra}", **headers)

    def test_a_listed_file_and_its_headers(self):
        self.session([self.said("See ~/code/site/index.html and ~/code/site/app.py")])
        status, body, h = self.raw("code/site/app.py")
        self.assertEqual((status, body, h["Content-Type"], h["X-Content-Type-Options"]), (200, b"print('hi')\n", "text/plain; charset=utf-8", "nosniff"))
        self.assertTrue(h["Content-Security-Policy"].startswith("sandbox; default-src 'none'"))
        status, _, h = self.raw("code/site/index.html")
        self.assertEqual((status, h["Content-Security-Policy"]), (200, server.CSP_HTML))
        self.assertNotIn("allow-same-origin", h["Content-Security-Policy"])
        self.assertIn("attachment", self.raw("code/site/app.py", "&download=1")[2]["Content-Disposition"])
        self.assertEqual(self.raw("code/site/app.py", method="HEAD")[:2], (200, b""))

    def test_an_svg_runs_nothing(self):
        self.write("code/a.svg", "<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>")
        self.session([self.said("~/code/a.svg")])
        _, _, h = self.raw("code/a.svg")
        self.assertEqual(h["Content-Type"], "image/svg+xml")
        self.assertTrue(h["Content-Security-Policy"].startswith("sandbox; default-src 'none'"))
        self.assertNotIn("script-src", h["Content-Security-Policy"])

    def test_no_token_nothing(self):
        self.session([self.said("~/code/site/app.py")])
        for path in ("", "/links", "/info?path=code%2Fsite%2Fapp.py", "/raw?path=code%2Fsite%2Fapp.py"):
            for cookie in ("", "nv_auth=wrong"):
                with self.subTest(path=path, cookie=cookie):
                    status, body, _ = self.ask(f"/api/agent-files{path}", Cookie=cookie)
                    self.assertEqual((status, json.loads(body)), (401, {"error": "not authorised"}))

    def test_a_path_that_is_not_on_the_list(self):
        self.write(".ssh/id_rsa", "x"), self.write("code/other.txt")
        self.session([self.said("~/code/site/app.py and ~/.ssh/id_rsa")])
        for path in ("code/other.txt", "code/site", "code", "", "/", ".ssh/id_rsa", "~/code/site/app.py", str(self.work / "app.py"), "/etc/hosts",
                     "../../etc/hosts", "code/site/../../.ssh/id_rsa", "code/site/../site/app.py", "./code/site/app.py", "code//site/app.py",
                     "code\\site\\app.py", "code/site/app.py\0", "code%2Fsite%2Fapp.py", "..%2f..%2fetc%2fhosts", "CODE/site/app.py"):
            for what in ("raw", "info"):
                with self.subTest(path=path, what=what):
                    status, body, _ = self.ask(f"/api/agent-files/{what}?path={quote(path, safe='')}")
                    self.assertEqual(status, 403)
                    self.assertNotIn(b"print", body)
        for path in ("/api/agent-files/code/site/app.py", "/api/agent-files/raw/../../x", "/api/agent-filesx"):
            self.assertEqual(self.ask(path)[0], 404)

    def test_the_notes_routes_open_nothing_more(self):
        self.session([self.said("~/code/site/app.py")])
        for path in ("/api/raw?path=../code/site/app.py", f"/api/raw?path={quote(str(self.work / 'app.py'))}", "/api/list?path=..%2Fcode"):
            self.assertIn(self.ask(path)[0], (403, 404))

    def test_one_that_changed_since_it_was_listed(self):
        path = Path(self.write("code/a.txt"))
        self.write(".ssh/key.txt", "s3cret")
        self.session([self.said("~/code/a.txt")])
        entry = af.find("code/a.txt")
        path.unlink()
        status, body, _ = self.raw("code/a.txt")
        self.assertEqual((status, json.loads(body)["error"]), (404, af.GONE))
        path.symlink_to(self.home / ".ssh/key.txt")
        self.assertEqual(self.raw("code/a.txt")[0], 403)
        with mock.patch.object(af, "find", return_value=entry):  # put there between the list and the opening
            self.assertEqual(self.raw("code/a.txt")[0], 403)
            path.unlink()
            path.write_text(PEM)
            self.assertEqual(self.raw("code/a.txt")[0], 403)
            shutil.move(self.home / "code", self.home / "moved")
            (self.home / "code").symlink_to(self.home / "moved")
            self.assertEqual(self.raw("code/a.txt")[0], 403)

    def test_too_large_is_said(self):
        self.write("code/a.txt", "x" * 200)
        self.session([self.said("~/code/a.txt")])
        with mock.patch.object(af, "TEXT_MAX", 100):
            status, body, _ = self.raw("code/a.txt")
        self.assertEqual((status, json.loads(body)["error"]), (403, af.WHY["large"]))

    def test_ranges_of_audio(self):
        self.write("code/a.mp3", bytes(range(100)))
        self.session([self.said("~/code/a.mp3")])
        for asked, status, want, where in (("bytes=0-", 206, bytes(range(100)), "bytes 0-99/100"), ("bytes=10-19", 206, bytes(range(10, 20)), "bytes 10-19/100"),
                                           ("bytes=-5", 206, bytes(range(95, 100)), "bytes 95-99/100"), ("bytes=90-500", 206, bytes(range(90, 100)), "bytes 90-99/100"),
                                           ("bytes=100-", 416, b"", "bytes */100"), ("bytes=0-1,5-6", 200, bytes(range(100)), None),
                                           ("bytes=-", 200, bytes(range(100)), None)):
            with self.subTest(asked=asked):
                got, body, h = self.raw("code/a.mp3", Range=asked)
                self.assertEqual((got, body, h["Content-Range"], h["Content-Type"]), (status, want, where, "audio/mpeg"))
        self.assertEqual(self.raw("code/a.mp3", Range="bytes=0-1", **{"If-Range": '"old"'})[0], 200)
        (self.notes / "b.mp3").write_bytes(b"abcdef")  # and of a note's
        self.assertEqual(self.ask("/api/raw?path=b.mp3", Range="bytes=2-3")[:2], (206, b"cd"))

    def test_a_phone_has_the_same_list_unless_it_is_kept_on_the_mac(self):
        self.write("code/plan.md", "# Plan\n")
        self.session([self.said("~/code/site/app.py, ~/code/plan.md and todo.md")])
        names = lambda **h: [e["name"] for e in json.loads(self.ask("/api/agent-files", **h)[1])["files"]]  # noqa: E731
        self.assertEqual(sorted(names(**self.PHONE)), ["plan.md", "todo.md"])  # app.py opens, but isn't shown
        self.assertEqual(self.raw("code/site/app.py", **self.PHONE)[0], 200)
        self.settings.write_text('{"notes": {"agent_files_everywhere": false}}')
        self.assertEqual(names(**self.PHONE), ["todo.md"])
        status, body, _ = self.raw("code/site/app.py", **self.PHONE)
        self.assertEqual((status, json.loads(body)["error"]), (403, af.MAC_ONLY))
        self.assertEqual(list(json.loads(self.ask("/api/agent-files/links", **self.PHONE)[1])["links"]), ["todo.md"])
        self.assertEqual((sorted(names()), self.raw("code/site/app.py")[0]), (["plan.md", "todo.md"], 200))
        self.settings.write_text("{broken")
        self.assertEqual(self.raw("code/site/app.py", **self.PHONE)[0], 403)

    def test_another_agents_list_is_for_the_mac_and_an_agent_dispatch_knows(self):
        self.write("code/a.py")
        self.write("code/plan.md", "# Plan\n")
        self.session([*self.edit(self.home / "code/a.py"), self.said("~/code/plan.md")], OSID, self.work)
        where = "?dir=" + quote(str(self.work))
        self.assertEqual([e["path"] for e in json.loads(self.ask("/api/agent-files" + where)[1])["files"]], ["code/plan.md"])
        self.assertEqual(self.ask("/api/agent-files" + where, **self.PHONE)[0], 403)
        self.assertEqual(self.ask("/api/agent-files?dir=" + quote(str(self.home)))[0], 403)
        self.assertEqual(self.raw("code/a.py")[0], 403)

    def test_the_links_of_a_conversation_and_of_a_worker(self):
        self.write("code/site/pic.png", PNG)
        self.session([self.said("See `~/code/site/app.py:12`, ~/code/none.py and ~/.ssh/id_rsa")])
        self.session([self.said("todo.md")], OLD)
        self.worker(WID, WSID, [self.said("![x](pic.png)")], self.notes)
        self.worker(OTHER, OSID, [self.said("app.py")], self.work)
        links = lambda q="": json.loads(self.ask("/api/agent-files/links" + q)[1])["links"]  # noqa: E731
        found = links()
        self.assertEqual(list(found), ["~/code/site/app.py:12"])
        self.assertEqual({k: found["~/code/site/app.py:12"][k] for k in ("path", "line", "kind")}, {"path": "code/site/app.py", "line": 12, "kind": "text"})
        self.assertEqual({k: links(f"?worker={WID}")["pic.png"][k] for k in ("path", "width", "height")}, {"path": "code/site/pic.png", "width": 32, "height": 16})
        self.assertEqual(links(f"?worker={OTHER}"), {})

    def test_a_pages_thumbnail_runs_nothing_and_asks_no_other_site(self):
        self.write("code/site/index.html", "<title>Hi</title><link rel=preconnect href=//o.test><meta http-equiv=refresh content='0;url=//o.test'><h1>Hi</h1><script>1</script>")
        self.write("notes/sub/a page.html", "<link rel=stylesheet href=a.css><h1>Note</h1>")
        self.session([self.said("~/code/site/index.html and `sub/a page.html`")])
        thumb = lambda q, **h: self.ask("/api/agent-files/thumb?" + q, **h)  # noqa: E731
        status, body, h = thumb("path=code%2Fsite%2Findex.html")
        self.assertEqual((status, h["Content-Type"]), (200, "text/html; charset=utf-8"))
        csp = h["Content-Security-Policy"].split("; ")
        self.assertIn("sandbox", csp)  # no allow-...: no script, no form, no going elsewhere, no cookie
        self.assertIn("default-src 'none'", csp)
        self.assertIn("base-uri 'none'", csp)
        self.assertEqual([x for x in csp if "-src" in x and re.search(r"self|http|\*", x)], [])  # only what is in the file
        self.assertEqual(h["X-DNS-Prefetch-Control"], "off")
        self.assertNotIn(b"<link", body)
        self.assertNotIn(b"http-equiv", body)
        status, _, h = thumb("note=sub%2Fa%20page.html")
        self.assertEqual(status, 302)
        self.assertRegex(h["Location"], r"^/n/[^/]+/sub/a%20page\.html\?thumb=1$")
        status, body, h = self.ask(h["Location"], Cookie="")
        self.assertEqual((status, body), (200, b'<link rel="stylesheet" href="a.css"><h1>Note</h1>'))
        self.assertIn("sandbox; default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:", h["Content-Security-Policy"])

    def test_a_thumbnail_has_the_checks_of_opening_the_file(self):
        self.write("code/unlisted.html", "<h1>x</h1>"), self.write("code/key.html", PEM), self.write("Documents/a.html", "<h1>x</h1>")
        self.write("code/site/index.html", "<h1>A page with enough words that show without any script</h1><script>1</script>")
        self.write("code/big.html", b"<h1>x</h1>" + b"x" * thumbs.MAX)
        self.session([self.said("~/code/key.html ~/Documents/a.html ~/code/big.html ~/code/site/index.html ~/code/site/app.py")])
        for q in ("code/unlisted.html", "code/key.html", "Documents/a.html", "code/big.html", "code/site/app.py", "../x.html", ""):
            self.assertEqual(self.ask(f"/api/agent-files/thumb?path={quote(q, safe='')}")[0], 403, q)
        self.assertEqual(self.ask("/api/agent-files/thumb?note=..%2Fcode%2Fsite%2Findex.html")[0], 403)
        self.assertEqual(self.ask("/api/agent-files/thumb?note=todo.md")[0], 404)
        ok = "/api/agent-files/thumb?path=code%2Fsite%2Findex.html"
        self.assertEqual((self.ask(ok)[0], self.ask(ok, Cookie="")[0], self.ask(ok, **self.PHONE)[0]), (200, 401, 200))
        self.settings.write_text('{"notes": {"agent_files_everywhere": false}}')
        self.assertEqual((self.ask(ok)[0], self.ask(ok, **self.PHONE)[0]), (200, 403))
        found = json.loads(self.ask("/api/agent-files/links")[1])["links"]
        self.assertEqual({k: (e["folder"], e["thumb"]) for k, e in found.items() if e["kind"] == "html"}, {
            "~/Documents/a.html": ("~/Documents", False), "~/code/big.html": ("~/code", False), "~/code/site/index.html": ("~/code/site", True)})

    def test_it_is_only_ever_read(self):
        self.session([self.said("~/code/site/app.py")])
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertEqual(self.ask("/api/agent-files/raw?path=code%2Fsite%2Fapp.py", method, **{"X-Notes-Viewer": "1"})[0], 405)
        self.assertEqual((self.work / "app.py").read_text(), "print('hi')\n")


class Thumbnails(unittest.TestCase):
    def test_what_a_csp_does_not_stop_is_taken_out(self):
        for tag in ("<LINK rel=preconnect href=//o>", '<link title=">" rel="pre&#99;onnect" href=//o>', "<link/rel=preconnect href=//o>", "<link\nrel='dns-prefetch' href=//o",
                    "<link rel='stylesheet preconnect' href=//o>", "<link rel=preconnect rel=stylesheet href=//o>"):
            for own in (True, False):
                self.assertNotRegex(thumbs.still(tag.encode(), own).lower(), rb"<link", tag)
        self.assertEqual(thumbs.still(b"<META HTTP-Equiv='refresh'>"), b"<META x-equiv='refresh'>")
        self.assertEqual(thumbs.still(b"<link rel=stylesheet media=print href='a.css'>", True), b'<link rel="stylesheet" href="a.css" media="print">')
        self.assertNotIn(b"<link", thumbs.still(b"<link rel=stylesheet href=a.css>"))
        for utf16 in ("utf-16-le", "utf-16-be"):  # its mark goes over the header's charset
            self.assertEqual(thumbs.still(("\ufeff" + "<link rel=preconnect href=//o>\u00e9").encode(utf16)), "<x-link rel=preconnect href=//o>\u00e9".encode())

    def test_the_title_and_whether_there_is_something_to_see(self):
        for page, title, seen in (
                ("<title> A &amp;\n b </title><h1>Hi</h1>", "A & b", True), ("<h1>Hi", None, True), ("", None, False),
                ("<svg><title>No</title><path d=M0/></svg>", None, True), ("<head><title>T</title><h1>no end of head</h1>", "T", True),
                ("<title>App</title><body><div id=root></div><script>x</script>", "App", False),
                ("<div id=root>Loading…</div><script src=a.js></script>", None, False), ("<script>1</script><p>" + "words " * 9, None, True),
                ("<noscript>Please turn on JavaScript to see any of this page</noscript><canvas></canvas><script>1</script>", None, False),
                ("<div style='display: none'><div>a</div>b</div><p hidden>c</p>", None, False), ("<title>" + "x" * 500, "x" * 120, False),
                ("<img src='data:image/png;base64," + "x" * 9000 + "'>", None, True), ("<script>if (a<b) '<h1>no</h1>'</script><title>T</title>", "T", False)):
            self.assertEqual(thumbs.facts(page.encode()), {"title": title, "thumb": seen}, page[:60])
        self.assertFalse(thumbs.facts(b"<h1>Hi</h1>", whole=False)["thumb"])

    def test_an_odd_page_takes_no_time(self):
        started = time.monotonic()
        for odd in (b"<", b"<!--", b"<a ", b"<link ", b"&", b"<script>", b"<div hidden>", b"</"):
            thumbs.facts(odd * (300_000 // len(odd)))
            thumbs.still(odd * (300_000 // len(odd)), True)
        self.assertLess(time.monotonic() - started, 5)


@unittest.skipUnless(NODE, "node is not installed")
class Page(unittest.TestCase):
    def run_js(self, code):
        out = subprocess.run([NODE, "-e", code, str(STATIC / "agent-files.js"), str(STATIC / "moves.js")], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_paths_in_words_addresses_and_lines(self):
        got = self.run_js(r"""
const f = require(process.argv[1]), m = require(process.argv[2])
const links = new Map([['~/a b.py', {}], ['src/x.py:12', { path: 'code/src/x.py', line: 12 }], ['todo.md', { note: 'sub/todo.md' }]])
const text = f.pieces('See src/x.py:12, (todo.md). Not src/x.py or xtodo.md!', links).map(p => p.entry ? [p.text, f.hrefOf(p.entry)] : p)
const toks = [{ type: 'heading', raw: '# A\n\n' }, { type: 'paragraph', raw: 'b\nc' }, { type: 'space', raw: '\n\n' }, { type: 'code', raw: '```\nd\n```' }]
console.log(JSON.stringify({ text, refs: ['a.md', '/a', '~/a', 'file:///a', 'https://a', '//a', '#a', 'mailto:a', ''].map(f.isFileRef),
  langs: ['a.py', 'a.txt', 'a.zsh', 'Makefile', 'LICENSE'].map(f.langOf), blocks: [1, 3, 4, 6, 7, 99].map(n => f.blockAt(toks, n)),
  clock: [f.clock(75.4), f.clock(NaN)],
  moves: [m.kind('#/agent', '#/agent-files/a'), m.kind('#/files/', '#/agent-files'), m.kind('#/agent-files', '#/agent-files/a%2Fb?line=3'), m.kind('#/agent-files/a%2Fb', '#/agent-files', { back: true })] }))""")
        self.assertEqual(got["text"], ["See ", ["src/x.py:12", "#/agent-files/code%2Fsrc%2Fx.py?line=12"], ", (", ["todo.md", "#/view/sub%2Ftodo.md"],
                                       "). Not src/x.py or xtodo.md!"])
        self.assertEqual(got["refs"], [True, True, True, True, False, False, False, False, False])
        self.assertEqual(got["langs"], ["py", None, "bash", "makefile", None])
        self.assertEqual(got["blocks"], [0, 1, 1, 2, 2, 2])
        self.assertEqual(got["clock"], ["1:15", ""])
        self.assertEqual(got["moves"], ["tab", None, "in", "out"])

    def test_which_cards_have_a_live_thumbnail(self):
        got = self.run_js(r"""
const { toShow } = require(process.argv[1])
const cards = (gaps, live = []) => gaps.map((gap, i) => ({ i, gap, mid: gap + i, live: live.includes(i) }))
const ask = (...a) => toShow(cards(...a)).map(c => c.i)
console.log(JSON.stringify([ask([0, 200, 400, 2000]), ask([0, 200, 400, 2000], [2, 3]), ask([900, 100, 0, 0, 0, 0, 0, 50], [0, 1]), ask([Infinity], [0])]))""")
        self.assertEqual(got, [[0, 1], [0, 1, 2], [2, 3, 4, 5, 6, 7], []])


if __name__ == "__main__":
    unittest.main()
