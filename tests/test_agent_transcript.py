"""Following an agent's conversation (dispatch/voice/agent.py Transcript): turns, prompts Claude Code queued while it
was busy, and whether it's still working, read from a session's transcript as it's written. Nothing is run.

Run with `make test`.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dispatch.voice import agent  # noqa: E402


def user(text, ts="2026-12-24T10:00:00Z"):
    return {"type": "user", "timestamp": ts, "message": {"role": "user", "content": text}}


def reply(text, stop="end_turn", ts="2026-12-24T10:00:01Z"):
    return {"type": "assistant", "timestamp": ts,
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}], "stop_reason": stop}}


def tool(name="Bash", ts="2026-12-24T10:00:01Z"):
    return {"type": "assistant", "timestamp": ts,
            "message": {"role": "assistant", "stop_reason": "tool_use",
                        "content": [{"type": "tool_use", "id": "t1", "name": name, "input": {"command": "ls"}}]}}


def result(output, tid="t1", error=False, ts="2026-12-24T10:00:02Z"):
    return {"type": "user", "timestamp": ts,
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text", "text": output}],
                 "is_error": error}]}}


def queued(prompt, mode="prompt", ts="2026-12-24T10:00:02Z"):
    return {"type": "attachment", "timestamp": ts,
            "attachment": {"type": "queued_command", "prompt": prompt, "commandMode": mode, "timestamp": ts}}


NOTICE = "<task-notification><status>completed</status></task-notification>"


class TurnLines(unittest.TestCase):
    def test_a_queued_prompt_is_the_user_line_it_stands_for(self):
        got = agent.queued(queued("[from Office] set a timer"))
        self.assertEqual(got["type"], "user")
        self.assertEqual(got["message"]["content"], "[from Office] set a timer")
        self.assertEqual(agent.turn_start(got), "prompt")
        self.assertIsNone(agent.queued(user("hi")))
        self.assertIsNone(agent.queued({"type": "attachment", "attachment": {"type": "edited_text_file"}}))

    def test_a_turn_ends_on_a_final_reply_or_an_interruption_not_a_tool_call(self):
        self.assertTrue(agent.turn_end(reply("done")))
        self.assertFalse(agent.turn_end(tool()))
        self.assertFalse(agent.turn_end(reply("streaming", stop=None)))
        self.assertFalse(agent.turn_end({**reply("done"), "isSidechain": True}))
        self.assertTrue(agent.turn_end(user("[Request interrupted by user]")))
        self.assertIsNone(agent.turn_start(user("[Request interrupted by user]")))
        self.assertFalse(agent.turn_end(user("go on")))


class FollowingATranscript(unittest.TestCase):
    def setUp(self):
        self.projects = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.projects)
        self.dir = "/tmp/some-project"
        folder = agent.transcript_dirs(self.dir, self.projects)[0]
        os.makedirs(folder)
        self.file = os.path.join(folder, "abc123.jsonl")
        open(self.file, "w").close()
        self.t = agent.Transcript(self.dir, self.projects)
        self.assertEqual(self.t.poll(), (True, []))

    def write(self, *entries):
        with open(self.file, "a") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")
        return self.t.poll()

    def texts(self, got):
        return [(m["role"], m["text"]) for m in got[1]] if got else []  # None: nothing to show

    def test_busy_from_the_prompt_until_the_turn_ends_even_through_tool_calls(self):
        got = self.write(user("list the files"))
        self.assertTrue(self.t.busy)
        self.assertEqual(self.texts(got), [("user", "list the files")])
        self.write(tool())
        self.assertTrue(self.t.busy)
        self.write(reply("Here they are."))
        self.assertFalse(self.t.busy)
        self.assertIsNone(self.t.poll())

    def test_a_turn_ending_with_nothing_new_to_show_still_reports_the_change(self):
        self.write(user("go"), tool())
        got = self.write(reply("", stop="end_turn"))  # no text: no message, but the turn is over
        self.assertEqual(got, (False, []))
        self.assertFalse(self.t.busy)

    def test_the_reply_to_a_task_notification_is_left_out(self):
        got = self.write(user(NOTICE), reply("Spoken."))
        self.assertNotIn(("assistant", "Spoken."), self.texts(got))

    def test_a_prompt_queued_during_a_notice_turn_gets_its_reply_shown(self):
        # the stuck "thinking" HUD: the voice prompt came while Claude answered its own background task's
        # notification, so it was written as a queued_command attachment and its reply was dropped with the notice's
        self.write(user(NOTICE))
        got = self.write(queued("[from Office] what time is it"), reply("It's ten."))
        self.assertEqual(self.texts(got), [("user", "[from Office] what time is it"), ("assistant", "It's ten.")])
        self.assertFalse(self.t.busy)

    def test_a_task_notification_during_a_prompt_turn_does_not_hide_the_reply(self):
        # Claude Code queues a background task's notification as a queued_command attachment while a prompt's turn is
        # under way; it must not make the rest of that turn a notice (its reply was dropped, then, up to the next prompt)
        self.write(user("list the files"), tool())
        got = self.write(queued(NOTICE, mode="task-notification"), reply("Here they are."))
        self.assertFalse(self.t.notice)
        self.assertIn(("assistant", "Here they are."), self.texts(got))
        self.assertFalse(self.t.busy)

    def test_a_queued_task_notification_still_starts_a_notice(self):
        self.write(user("hello"), reply("Hi."))
        got = self.write(queued(NOTICE, mode="task-notification"), reply("Spoken."))
        self.assertNotIn(("assistant", "Spoken."), self.texts(got))

    def test_a_prompt_queued_during_a_prompt_turn_is_shown(self):
        self.write(user("first"), tool())
        got = self.write(queued("second"), reply("Both done."))
        self.assertEqual(self.texts(got), [("user", "second"), ("assistant", "Both done.")])

    def test_a_bash_calls_output_arrives_with_its_result_on_a_later_poll(self):
        got = self.write(user("list the files"), tool())
        call = got[1][-1]
        self.assertIsNone(call["output"])  # still running
        self.assertEqual(call["id"], "t1")  # the app fills a call it has already by its id
        got = self.write(result("a.txt"))
        self.assertEqual(call["output"], "a.txt")
        self.assertEqual(got, (False, []))  # nothing new to show, but there is a change: the call's output
        self.assertEqual(self.t.filled, [call])
        self.assertIsNone(self.t.poll())
        self.assertEqual(self.t.filled, [])
        # read again from the start (a worker's view is), the call has its output at once
        fresh = agent.Transcript(self.dir, self.projects).poll()[1]
        self.assertEqual([(m["role"], m["text"], m.get("output")) for m in fresh],
                         [("user", "list the files", None), ("tool", "Bash ls", "a.txt")])

    def test_compacting_is_not_a_prompt_and_leaves_the_turn_as_it_was(self):
        compacted = [{"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted", "isMeta": False,
                      "compactMetadata": {"trigger": "auto"}},
                     {**user("This session is being continued from a previous conversation that ran out of context."),
                      "isSidechain": False, "isVisibleInTranscriptOnly": True, "isCompactSummary": True}]
        self.write(user("go"), reply("done"))
        self.assertIsNone(self.write(*compacted))  # idle: nothing changed, nothing to show
        self.write(user("more"), tool())
        self.assertIsNone(self.write(*compacted))
        self.assertTrue(self.t.busy)  # in a turn: still in it
        self.assertEqual(self.texts(self.write(reply("all of it"))), [("assistant", "all of it")])
        self.assertFalse(self.t.busy)

    def test_what_a_session_says_of_itself_by_its_id(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(agent, "SESSIONS", d):
            for pid, sid in ((os.getpid(), "ours"), (99999999, "died")):
                with open(os.path.join(d, f"{pid}.json"), "w", encoding="utf-8") as f:
                    json.dump({"pid": pid, "sessionId": sid, "status": "idle"}, f)
            self.assertEqual(agent.session_info("ours")["status"], "idle")
            self.assertIsNone(agent.session_info("died"))
            self.assertIsNone(agent.session_info("another"))

    def test_interrupting_ends_the_turn(self):
        self.write(user("long job"), tool())
        self.write(user("[Request interrupted by user for tool use]"))
        self.assertFalse(self.t.busy)


class BashOutput(unittest.TestCase):
    """A Bash call carries its command and, once its result is read, its output: the companion site's worker view opens
    the call to show them."""

    def test_a_call_gets_its_output_from_the_result_line(self):
        calls = {}
        [call] = agent.messages(tool(), calls)
        self.assertEqual((call["text"], call["command"], call["output"], call["error"]), ("Bash ls", "ls", None, False))
        self.assertEqual(agent.messages(result("a.txt\nb.txt"), calls), [])  # the result is not a message of its own
        self.assertEqual(call["output"], "a.txt\nb.txt")
        self.assertEqual(calls, {})

    def test_only_bash_calls_and_a_failed_one_is_marked(self):
        calls = {}
        [read] = agent.messages(tool("Read"), calls)
        self.assertNotIn("output", read)
        self.assertEqual(calls, {})
        [call] = agent.messages(tool(), calls)
        agent.messages(result("ls: nope: No such file", error=True), calls)
        self.assertTrue(call["error"])

    def test_long_output_is_clipped_with_its_lines(self):
        calls = {}
        [call] = agent.messages(tool(), calls)
        agent.messages(result("line\n" * 2000), calls)
        self.assertEqual(len(call["output"]), agent.OUTPUT_MAX)
        self.assertTrue(call["output"].startswith("line\nline\n"))
        self.assertTrue(call["output"].endswith("…"))

    def test_pasted_prompts_lose_their_tags_and_a_report_is_a_message_of_its_own(self):
        tail = " (Task: Count. Full result: dispatch work show w1)"
        text = f'\n\n<pasted_content id="ab12">\n[worker w1 "Count" done] 3{tail}\n</pasted_content id="ab12">\n\nand the date'
        self.assertEqual([(m["role"], m["text"]) for m in agent.messages(user(text))],
                         [("user", f'[worker w1 "Count" done] 3{tail}'), ("user", "and the date")])
        html = '<pasted_content id="ab12">\n<p>hi</p>\n</pasted_content id="ab12">'
        self.assertEqual([m["text"] for m in agent.messages(user(html))], ["<p>hi</p>"])
        self.assertEqual(agent.messages(user("<system-reminder>x</system-reminder>")), [])


if __name__ == "__main__":
    unittest.main()
