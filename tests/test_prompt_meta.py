"""Where a prompt came from, told to Claude by a UserPromptSubmit hook instead of typed in (dispatch/prompt_meta.py):
the tags taken off a prompt as Agent.send types it, the record kept for the hook, the hook's answer for that prompt
(once, in that directory, while it's fresh; nothing for a typed one), and the hook's context read back from a
transcript (agent.messages). Nothing is run but the hook script itself, on a temporary record file.

Run with `make test`.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dispatch import prompt_meta  # noqa: E402
from dispatch.voice import agent  # noqa: E402


class Tags(unittest.TestCase):
    def test_the_tags_come_off_the_words(self):
        self.assertEqual(prompt_meta.split("[from Office] what time is it [heard 3fa9c2: 64% agree]"),
                         ("what time is it", {"endpoint": "Office", "heard": "3fa9c2", "agree": 64, "spoken": True}))
        self.assertEqual(prompt_meta.split("[from Kitchen] lights off [heard unchecked]"),
                         ("lights off", {"endpoint": "Kitchen", "heard": None, "agree": None, "spoken": True}))
        self.assertEqual(prompt_meta.split("[from Phone] typed on the page")[1]["spoken"], False)
        self.assertEqual(prompt_meta.split('[from Office] [worker x1 "Check" done] Fine.')[0], '[worker x1 "Check" done] Fine.')
        self.assertEqual(prompt_meta.split("typed at the Mac [heard 3fa9c2: 64% agree]"),
                         ("typed at the Mac [heard 3fa9c2: 64% agree]", None))  # no [from X]: not Dispatch's

    def test_the_context_line_and_back(self):
        for text, line in [("[from Office] a [heard 4c26f5: 94% agree]", "Dispatch: from Office · heard 4c26f5 · 94% agree"),
                           ("[from Office] a [heard unchecked]", "Dispatch: from Office · unchecked"),
                           ("[from Phone] a", "Dispatch: from Phone"),
                           ("[from Kitchen] a [heard 4c26f5: 94% agree, check: wake word mid-sentence]",
                            "Dispatch: from Kitchen · heard 4c26f5 · 94% agree · check: wake word mid-sentence"),
                           ("[from Kitchen] a [heard 4c26f5: unchecked, check: wake word missing]",
                            "Dispatch: from Kitchen · heard 4c26f5 · unchecked · check: wake word missing")]:
            meta = prompt_meta.split(text)[1]
            self.assertEqual(prompt_meta.context(meta), line)
            self.assertEqual(prompt_meta.parse(line), meta)
        self.assertIsNone(prompt_meta.parse("something else"))


class Hook(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        self.addCleanup(os.unlink, self.path)

    def hook(self, prompt, cwd="/Users/me/notes"):
        out = io.StringIO()
        self.assertEqual(prompt_meta.hook(io.StringIO(json.dumps({"prompt": prompt, "cwd": cwd})), out, self.path), 0)
        return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else None

    def write(self, text, directory="/Users/me/notes", now=None):
        words, meta = prompt_meta.split(text)
        prompt_meta.write(words, meta, directory, self.path, now)

    def test_the_prompt_gets_its_context_once(self):
        self.write("[from Office] what time  is it [heard 4c26f5: 94% agree]")
        self.assertIsNone(self.hook("something typed"))
        self.assertEqual(self.hook("what time is it\n"), "Dispatch: from Office · heard 4c26f5 · 94% agree")
        self.assertIsNone(self.hook("what time is it"))  # used up: the same words typed again later get none

    def test_only_in_its_own_directory_and_while_fresh(self):
        self.write("[from Office] hello")
        self.assertIsNone(self.hook("hello", cwd="/Users/me/other"))
        self.write("[from Office] stale", now=0)
        self.assertIsNone(self.hook("stale"))
        self.assertEqual(self.hook("hello"), "Dispatch: from Office")

    def test_a_session_that_moved_into_a_folder_still_gets_it(self):
        self.write("[from Office] hello")
        self.assertIsNone(self.hook("hello", cwd="/Users/me/notes-old"))
        self.assertIsNone(self.hook("hello", cwd="/Users/me"))
        self.assertEqual(self.hook("hello", cwd="/Users/me/notes/designs"), "Dispatch: from Office")

    def test_never_fails_a_prompt(self):
        with open(self.path, "w") as f:
            f.write("not json")
        self.assertIsNone(self.hook("hello"))
        out = io.StringIO()
        self.assertEqual(prompt_meta.hook(io.StringIO("not json"), out, self.path), 0)
        self.assertEqual(out.getvalue(), "")

    def test_the_script_as_claude_code_runs_it(self):
        self.write("[from Kitchen] lights off [heard unchecked]")
        r = subprocess.run(["/usr/bin/python3", "-I", os.path.join(ROOT, "dispatch", "prompt_meta.py"), "hook"],
                           input=json.dumps({"prompt": "lights off", "cwd": "/Users/me/notes"}), capture_output=True,
                           text=True, env={**os.environ, "DISPATCH_PROMPT_META": self.path}, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), {"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": "Dispatch: from Kitchen · unchecked"}})


class Sending(unittest.TestCase):
    def test_only_the_words_are_typed_and_the_tags_kept_for_the_hook(self):
        a = agent.Agent("/Users/me/notes", screen="screen", claude="claude", stamps=tempfile.mkdtemp(),
                        asks=tempfile.mkdtemp())
        typed, kept = [], []
        with mock.patch.object(a, "running", return_value=True), mock.patch.object(a, "holding", return_value=False), \
                mock.patch.object(a, "screen_pid", return_value=1), \
                mock.patch.object(a, "type", lambda text, before_enter=None: typed.append(text) or True), \
                mock.patch.object(prompt_meta, "write", lambda w, m, d: kept.append((w, m["endpoint"], d))):
            a.send("[from Office] what time is it [heard 4c26f5: 94% agree]")
            a.send("typed")
        self.assertEqual(typed, ["what time is it", "typed"])
        self.assertEqual(kept, [("what time is it", "Office", "/Users/me/notes")])


class Transcript(unittest.TestCase):
    def test_the_hooks_context_is_a_context_message(self):
        line = {"type": "attachment", "timestamp": "2026-12-26T10:00:00Z",
                "attachment": {"type": "hook_additional_context", "hookEvent": "UserPromptSubmit",
                               "content": ["Dispatch: from Office · heard 4c26f5 · 94% agree"]}}
        self.assertEqual(agent.messages(line), [{"role": "context", "time": "2026-12-26T10:00:00Z",
                                                 "text": "Dispatch: from Office · heard 4c26f5 · 94% agree"}])
        other = {**line, "attachment": {**line["attachment"], "content": ["another hook's context"]}}
        self.assertEqual(agent.messages(other), [])


if __name__ == "__main__":
    unittest.main()
