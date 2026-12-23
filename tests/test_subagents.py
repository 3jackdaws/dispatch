"""The sub-agents panel's data (voice_agent/voice/agent.py): a Claude Code session's Agent tool runs, read from its
transcript and the sub-agents' own transcripts, as they are written. Nothing is loaded and nothing is run.

Run with `make test`.
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from voice_agent.voice import agent  # noqa: E402


def line(obj):
    return (json.dumps(obj) + "\n").encode()


def launch(ts, tool_id, description, **extra):
    """The parent's Agent tool_use (a sub-agent starting)."""
    args = {"description": description, "prompt": "Do the thing.", **extra}
    return line({"type": "assistant", "timestamp": ts,
                 "message": {"role": "assistant", "content": [{"type": "tool_use", "id": tool_id, "name": "Agent", "input": args}]}})


def result(ts, tool_id, text, is_error=False):
    """The tool_result for an Agent call: the launch's text for a background run, the report for a foreground one."""
    return line({"type": "user", "timestamp": ts,
                 "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id,
                                                           "content": [{"type": "text", "text": text}], "is_error": is_error}]}})


def async_result(ts, tool_id, agent_id):
    return result(ts, tool_id, f"Async agent launched successfully.\nagentId: {agent_id} (internal ID)\n"
                               "The agent is working in the background.")


def notification(ts, tool_id, agent_id, status="completed"):
    """A background run's task notification, queued into the parent's transcript."""
    body = (f"<task-notification>\n<task-id>{agent_id}</task-id>\n<tool-use-id>{tool_id}</tool-use-id>\n"
            f"<output-file>/tmp/x.output</output-file>\n<status>{status}</status>\n"
            f"<summary>Agent \"x\" finished</summary>\n</task-notification>")
    return line({"type": "queue-operation", "operation": "enqueue", "timestamp": ts, "content": body})


def sub_line(ts, *blocks):
    """A line of a sub-agent's own transcript: an assistant message with these blocks."""
    return line({"type": "assistant", "isSidechain": True, "timestamp": ts,
                 "message": {"role": "assistant", "content": list(blocks)}})


def tool_use(name, **args):
    return {"type": "tool_use", "id": "toolu_sub", "name": name, "input": args}


def text(s):
    return {"type": "text", "text": s}


class SubagentsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.session = os.path.join(self.tmp.name, "s1.jsonl")
        self.folder = os.path.join(self.tmp.name, "s1", "subagents")
        os.makedirs(self.folder)

    def tearDown(self):
        self.tmp.cleanup()

    def append(self, path, data):
        with open(path, "ab") as f:
            f.write(data)

    def test_background_run_is_running_then_completed(self):
        self.append(self.session, launch("2026-12-23T17:00:00.000Z", "toolu_bg", "Check voice agent activity",
                                         subagent_type="Explore", run_in_background="true")
                    + async_result("2026-12-23T17:00:01.000Z", "toolu_bg", "a1b2c3"))
        subs = agent.Subagents()
        [run] = subs.poll(self.session)
        self.assertEqual({k: run[k] for k in ("id", "description", "type", "background", "status", "started", "ended", "doing", "calls")},
                         {"id": "toolu_bg", "description": "Check voice agent activity", "type": "Explore", "background": True,
                          "status": "running", "started": "2026-12-23T17:00:00.000Z", "ended": None, "doing": "", "calls": 0})
        self.assertNotIn("agent", run)  # the agentId stays internal

        with open(os.path.join(self.folder, "agent-a1b2c3.jsonl"), "wb") as f:
            f.write(sub_line("2026-12-23T17:00:02.000Z", tool_use("Bash", description="Check recent voice agent activity")))
            f.write(line({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}}))
            f.write(sub_line("2026-12-23T17:00:03.000Z", text("Reading audio.py now")))
            f.write(sub_line("2026-12-23T17:00:04.000Z", tool_use("Read", file_path="/Users/ian/ai/voice-agent/voice_agent/audio.py")))
        [run] = subs.poll(self.session)
        self.assertEqual((run["status"], run["doing"], run["calls"]), ("running", "Read /Users/ian/ai/voice-agent/voice_agent/audio.py", 2))

        self.append(os.path.join(self.folder, "agent-a1b2c3.jsonl"), sub_line("2026-12-23T17:04:59.000Z", text("Found 3 issues.")))
        self.append(self.session, notification("2026-12-23T17:05:00.000Z", "toolu_bg", "a1b2c3"))
        [run] = subs.poll(self.session)
        self.assertEqual((run["status"], run["ended"]), ("completed", "2026-12-23T17:05:00.000Z"))
        self.assertEqual(run["report"], "Found 3 issues.")  # the sub-agent's last text is its report
        self.assertEqual(run["doing"], "Found 3 issues.")  # its last words stay as what it was doing

    def test_a_finished_run_resumed_by_send_message_is_running_again(self):
        sub = os.path.join(self.folder, "agent-a1b2c3.jsonl")
        self.append(self.session, launch("2026-12-23T17:00:00.000Z", "toolu_bg", "Build transcripts", run_in_background="true")
                    + async_result("2026-12-23T17:00:01.000Z", "toolu_bg", "a1b2c3"))
        self.append(sub, sub_line("2026-12-23T17:04:59.000Z", text("Done.")))
        self.append(self.session, notification("2026-12-23T17:05:00.000Z", "toolu_bg", "a1b2c3"))
        subs = agent.Subagents()
        self.assertEqual(subs.poll(self.session)[0]["status"], "completed")

        send = {"type": "tool_use", "id": "toolu_msg", "name": "SendMessage",
                "input": {"to": "a1b2c3", "summary": "Add Parakeet", "message": "New task: add Parakeet."}}
        self.append(self.session, line({"type": "assistant", "timestamp": "2026-12-23T17:10:00.000Z",
                                        "message": {"role": "assistant", "content": [send]}})
                    + result("2026-12-23T17:10:01.000Z", "toolu_msg",
                             '{"success":true,"message":"Resuming agent a1b2c3","resumedAgentId":"a1b2c3"}'))
        self.append(sub, sub_line("2026-12-23T17:10:02.000Z", tool_use("Read", file_path="/x/parakeet.py")))
        [run] = subs.poll(self.session)
        self.assertEqual({k: run[k] for k in ("id", "description", "status", "started", "ended", "doing", "report")},
                         {"id": "toolu_bg", "description": "Add Parakeet", "status": "running", "started": "2026-12-23T17:10:01.000Z",
                          "ended": None, "doing": "Read /x/parakeet.py", "report": None})

        self.append(sub, sub_line("2026-12-23T17:20:00.000Z", text("Parakeet added.")))
        self.append(self.session, notification("2026-12-23T17:20:01.000Z", "toolu_bg", "a1b2c3"))
        [run] = subs.poll(self.session)
        self.assertEqual((run["status"], run["report"]), ("completed", "Parakeet added."))

    def test_a_message_that_resumes_nothing_changes_nothing(self):
        self.append(self.session, launch("2026-12-23T17:00:00.000Z", "toolu_bg", "Build transcripts", run_in_background="true")
                    + async_result("2026-12-23T17:00:01.000Z", "toolu_bg", "a1b2c3")
                    + notification("2026-12-23T17:05:00.000Z", "toolu_bg", "a1b2c3"))
        send = {"type": "tool_use", "id": "toolu_msg", "name": "SendMessage", "input": {"to": "voice-mode-38", "message": "hi"}}
        self.append(self.session, line({"type": "assistant", "timestamp": "2026-12-23T17:10:00.000Z",
                                        "message": {"role": "assistant", "content": [send]}})
                    + result("2026-12-23T17:10:01.000Z", "toolu_msg", '{"success":true,"message":"Delivered"}'))
        [run] = agent.Subagents().poll(self.session)
        self.assertEqual((run["status"], run["description"]), ("completed", "Build transcripts"))

    def test_a_line_still_being_written_waits_for_the_rest(self):
        data = launch("2026-12-23T17:00:00.000Z", "toolu_bg", "Half written")
        self.append(self.session, data[:40])
        self.assertEqual(agent.Subagents().poll(self.session), [])
        subs = agent.Subagents()
        subs.poll(self.session)
        self.append(self.session, data[40:])
        self.assertEqual([r["description"] for r in subs.poll(self.session)], ["Half written"])

    def test_foreground_and_failed_runs_and_other_tools_notifications(self):
        self.append(self.session, launch("2026-12-23T17:00:00.000Z", "toolu_fg", "Look at the logs")
                    + result("2026-12-23T17:00:30.000Z", "toolu_fg", "Here is what the logs say.")
                    + launch("2026-12-23T17:01:00.000Z", "toolu_err", "Broken run")
                    + result("2026-12-23T17:01:02.000Z", "toolu_err", "Error: the tool failed", is_error=True)
                    + notification("2026-12-23T17:02:00.000Z", "toolu_bash", "zzz"))  # a background Bash, not an agent
        runs = {r["id"]: r for r in agent.Subagents().poll(self.session)}
        self.assertEqual(sorted(runs), ["toolu_err", "toolu_fg"])
        self.assertEqual((runs["toolu_fg"]["status"], runs["toolu_fg"]["ended"]), ("completed", "2026-12-23T17:00:30.000Z"))
        self.assertEqual(runs["toolu_err"]["status"], "failed")

    def test_running_runs_come_first_then_the_latest_finished_ones(self):
        data = launch("2026-12-23T17:00:00.000Z", "toolu_run", "Still going") + async_result("2026-12-23T17:00:00.500Z", "toolu_run", "r1")
        for i in range(10):
            ts = f"2026-12-23T17:1{i}:00.000Z"
            data += launch(ts, f"toolu_{i}", f"Run {i}") + result(ts, f"toolu_{i}", "done")
        self.append(self.session, data)
        runs = agent.Subagents().poll(self.session)
        self.assertEqual([r["description"] for r in runs], ["Still going"] + [f"Run {i}" for i in range(9, 1, -1)])
        self.assertEqual(len(runs), 1 + agent.SUBAGENT_KEEP)

    def test_a_new_session_starts_from_nothing(self):
        self.append(self.session, launch("2026-12-23T17:00:00.000Z", "toolu_bg", "Old session's run"))
        subs = agent.Subagents()
        self.assertEqual(len(subs.poll(self.session)), 1)
        newer = os.path.join(self.tmp.name, "s2.jsonl")
        open(newer, "wb").close()
        self.assertEqual(subs.poll(newer), [])
        self.assertEqual(subs.poll(False), [])  # the transcript isn't there (yet)

    def test_a_missing_sub_agent_file_is_running_with_nothing_to_show(self):
        self.append(self.session, launch("2026-12-23T17:00:00.000Z", "toolu_bg", "No file yet")
                    + async_result("2026-12-23T17:00:01.000Z", "toolu_bg", "nofile"))
        [run] = agent.Subagents().poll(self.session)
        self.assertEqual((run["status"], run["doing"], run["calls"]), ("running", "", 0))

    def test_tool_labels_in_the_chat_are_unchanged(self):
        out = agent.messages({"type": "assistant", "timestamp": "t",
                              "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls  -la"}}]}})
        self.assertEqual([(m["role"], m["text"]) for m in out], [("tool", "Bash ls -la")])


if __name__ == "__main__":
    unittest.main()
