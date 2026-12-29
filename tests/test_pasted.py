"""What a prompt in a transcript says (dispatch/pasted.py): the tags Claude Code puts around pasted text taken off, a long
paste's pieces joined, and workers' reports and scheduled requests told from the user's own words; and the Agent page's
turns made of them (notes_viewer/agent_view.py). Made-up text throughout.

Run with `make test`.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dispatch import pasted, work  # noqa: E402
from dispatch.notes_viewer import agent_view  # noqa: E402

LONG = 800  # characters of a last piece from which Claude Code wraps it too


def wrap(text, tag="9c5a"):
    """text pasted, as Claude Code writes it: in pieces of 1022 bytes, a block each, a short last one bare."""
    data, blocks = text.encode(), []
    while data:
        piece = data[:pasted.PIECE].decode("utf-8", "ignore")
        blocks.append(piece)
        data = data[len(piece.encode()):]
    bare = blocks.pop() if len(blocks) > 1 and len(blocks[-1]) < LONG else None
    out = "\n".join(f'\n\n<pasted_content id="{tag}">\n{b}\n</pasted_content id="{tag}">' for b in blocks) + "\n"
    return out + (f"\n{bare}" if bare is not None else "")


def report(result="All 12 files are fine.", status="done", follow_up=False, wid="1201-1000-ab12", title="Check the files"):
    meta = {"id": wid, "title": title, "prompt": "Check the files in the folder", "last_tell": "And the pictures?"}
    return work.report_text(meta, status, result, follow_up)


WORDS = "The café log has 3 errors – all on Tuesday. "  # characters of more than a byte too


class PastedTest(unittest.TestCase):
    def one(self, raw):
        [part] = pasted.split(raw)
        return part

    def test_a_single_block(self):
        part = self.one(wrap(report()))
        self.assertEqual(part["text"], report())
        self.assertEqual(part["report"], {"id": "1201-1000-ab12", "title": "Check the files", "status": "done",
                                          "result": "All 12 files are fine."})

    def test_a_split_one_is_joined_as_it_was(self):
        # every length, so that the cut falls in words, at spaces and in characters, and the last piece is wrapped or bare
        for n in range(700, 1500, 7):
            text = report((WORDS * 40)[:n].strip())
            self.assertEqual(self.one(wrap(text))["text"], text)
        three = "[worker w1 done] " + WORDS * 60 + "(Task: x. Full result: dispatch work show w1)"
        self.assertEqual(self.one(wrap(three))["text"], three)

    def test_failed_and_follow_up(self):
        self.assertEqual(self.one(wrap(report("Claude Code exited", "failed")))["report"]["status"], "failed")
        part = self.one(wrap(report("No pictures.", follow_up=True)))
        self.assertEqual((part["report"]["status"], part["report"]["result"]), ("follow-up", "No pictures."))
        self.assertIn("Follow-up: And the pictures?", part["text"])

    def test_without_tags_as_before(self):
        self.assertEqual(self.one(report())["report"]["title"], "Check the files")
        self.assertEqual(self.one("[from Office] " + report())["report"]["title"], "Check the files")

    def test_words_sent_with_a_report_stay_the_users(self):
        for raw in (wrap(report(WORDS * 20)) + "\n\nwhat does that mean?", report() + "what does that mean?"):
            card, words = pasted.split(raw)
            self.assertIn("report", card)
            self.assertTrue(card["text"].endswith("dispatch work show 1201-1000-ab12)"))
            self.assertEqual(words, {"text": "what does that mean?"})

    def test_two_reports_are_two_cards(self):
        got = pasted.split(wrap(report()) + wrap(report("Nope", "failed", wid="w2", title="Other")))
        self.assertEqual([(p["report"]["title"], p["report"]["status"]) for p in got],
                         [("Check the files", "done"), ("Other", "failed")])
        got = pasted.split(report() + report("Again", follow_up=True))
        self.assertEqual([p["report"]["status"] for p in got], ["done", "follow-up"])

    def test_a_quoted_report_is_not_one(self):
        for raw in ("why did this fail? " + report("x", "failed"), "why?\n\n" + wrap(report()).strip(),
                    '[worker 1 "x" done] is all it said', "what did [worker 1 done] say"):
            part = self.one(raw)
            self.assertEqual(list(part), ["text"], raw)
            self.assertNotIn("<pasted_content", part["text"])
        quoting = report('It printed [worker w9 "Other" done] fine (Task: y. Full result: dispatch work show w9) and stopped')
        self.assertEqual(self.one(quoting)["text"], quoting)

    def test_a_scheduled_request(self):
        text = "Scheduled by Alex: check the backups. " + WORDS * 30
        part = self.one(wrap(text))
        self.assertEqual(part["text"], text.strip())
        self.assertEqual(part["scheduled"], {"by": "Alex", "request": text.strip()[len("Scheduled by Alex: "):]})
        self.assertEqual(self.one("Scheduled by Alex: lights off")["scheduled"]["request"], "lights off")
        self.assertNotIn("scheduled", self.one("what was Scheduled by Alex: anything?"))

    def test_what_the_user_pasted_keeps_its_text(self):
        code = "def f():\n    return 1\n\n\nprint(f())"
        self.assertEqual(self.one(f"what does this do?\n\n{wrap(code).strip()}\n\nin short")["text"],
                         f"what does this do?\n\n{code}\n\nin short")
        self.assertEqual(self.one(wrap("one") + wrap("two"))["text"], "one\n\ntwo")  # two pastes aren't run together
        self.assertEqual(self.one("just words")["text"], "just words")
        self.assertEqual(self.one('a <pasted_content id="1"> of mine')["text"], 'a <pasted_content id="1"> of mine')
        self.assertEqual(pasted.split(""), [])

    def test_a_line_for_a_title(self):
        self.assertEqual(pasted.brief(self.one(wrap(report()))), "Worker report: Check the files")
        self.assertEqual(pasted.brief(self.one("Scheduled by Alex: lights off")), "Scheduled request: lights off")
        self.assertEqual(pasted.brief({"text": "one\ntwo"}), "one")


class AgentPageTest(unittest.TestCase):
    def test_the_turns_and_the_title(self):
        texts = [wrap(report(WORDS * 30)) + "\n\nthanks", wrap("Scheduled by Alex: " + WORDS * 30), wrap("<p>a page</p>")]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "s.jsonl"
            before = "\n".join(json.dumps({"type": "user", "timestamp": "2026-12-01T10:00:00Z",
                                           "message": {"role": "user", "content": t}}) for t in texts) + "\n"
            path.write_text(before)
            got = agent_view._parse(path)
            self.assertEqual(path.read_text(), before)
        self.assertEqual([next((k for k in ("report", "scheduled") if k in t), t["text"]) for t in got["turns"]],
                         ["report", "thanks", "scheduled", "<p>a page</p>"])
        self.assertNotIn("pasted_content", json.dumps(got))
        self.assertEqual(got["title"], "Worker report: Check the files")


if __name__ == "__main__":
    unittest.main()
