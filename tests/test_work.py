"""Worker agents (dispatch/work.py): the worker's claude arguments and screen name, the report pasted into the notes
session (tag, title, follow-up, clipping, the task), a worker run from its start (ready, the trust question, the task
pasted in) through its turns (each reported once nothing more is queued and no background task is out, follow-ups
marked), the background tasks a session has out (from its transcript and its footer), cancelling with Escape, closing
(by hand, idle, its session gone), dismissing, follow-ups told, workers whose supervisor is gone, finding a worker by id,
prefix or label, the latest activity and reply from its transcript, titles, the CLI, and the front agent's transcript
reader leaving workers' sessions out. Nothing is started: the worker's screen session, the notes session and the
title model are fakes; the transcripts are files in a temporary projects folder, read by the real agent.Transcript.
"""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from dispatch import claude_options, work
from dispatch.voice import agent as agents


class FakeSession:
    """A worker's screen session: records what's typed and pressed; screens are what its window shows, in turn."""

    def __init__(self, screens=("Claude Code v2", ), up=True):
        self.screens, self.up = list(screens), up
        self.typed, self.started, self.stopped, self.interrupted = [], 0, 0, 0
        self.on_type = None

    def running(self):
        return self.up

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1
        self.up = False

    def screen_text(self):
        return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]

    def type(self, text):
        self.typed.append(text)
        if self.on_type:
            self.on_type(text)

    def interrupt(self):
        self.interrupted += 1

    def holding(self):
        return False


class FakeAgent:
    """The notes session: records what was sent to it."""

    sent = []

    def __init__(self, path, fail=None):
        self.path, self.fail = path, fail

    def send(self, text, on_held=None):
        if self.fail:
            raise OSError(self.fail)
        FakeAgent.sent.append((self.path, text))


def prompt_line(text):
    return {"type": "user", "message": {"role": "user", "content": text}, "timestamp": "2026-12-26T12:00:00Z"}


def reply_line(text, stop="end_turn"):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}], "stop_reason": stop},
            "timestamp": "2026-12-26T12:00:01Z"}


def tool_line(name, **args):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": args}],
                                             "stop_reason": "tool_use"}}


def background_bash(tid):
    """A Bash command run in the background: its result, with the task's id."""
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": f"Command running in background with ID: {tid}."}]},
        "toolUseResult": {"stdout": "", "stderr": "", "interrupted": False, "backgroundTaskId": tid}}


def background_agent(aid):
    """An Agent run in the background: its result, with the agent's id."""
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_2", "content": "Async agent launched successfully."}]},
        "toolUseResult": {"isAsync": True, "status": "async_launched", "agentId": aid, "description": "Look it up"}}


def notification(tid, status="completed", queued=False):
    """A background task's notification: queued (a queue-operation line) or as the prompt of the turn it starts."""
    text = (f"<task-notification>\n<task-id>{tid}</task-id>\n<status>{status}</status>\n"
            f"<summary>Background command done</summary>\n</task-notification>")
    if queued:
        return {"type": "queue-operation", "operation": "enqueue", "content": text}
    return {"type": "user", "message": {"role": "user", "content": text}, "origin": {"kind": "task-notification"}}


class AliveTest(unittest.TestCase):
    def test_ps_is_spawned_not_forked(self):
        """The service holds gigabytes of models: forking it for each open worker took 170 ms and stopped its threads."""
        with mock.patch("subprocess.Popen._posix_spawn", autospec=True, side_effect=subprocess.Popen._posix_spawn) as spawn:
            self.assertFalse(work.alive(os.getpid()))  # up, and not a worker
        self.assertEqual(spawn.call_count, 1)
        self.assertFalse(work.alive(None))


class WorkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = work.Store(os.path.join(self.tmp, "workers"))
        self.projects = os.path.join(self.tmp, "projects")
        self.notes = os.path.join(self.tmp, "notes")
        self.folder = os.path.join(self.tmp, "repo")
        os.makedirs(self.notes)
        os.makedirs(self.folder)
        FakeAgent.sent = []
        self.spawned, self.titled, self.title = [], [], "Summarise the log errors"
        self.now = 1_766_000_000.0
        self.session = FakeSession()
        self.steps = []  # run at each of the supervisor's sleeps, in turn (what happens meanwhile)

    def clock(self):
        return self.now

    def sleep(self, sec):
        self.now += sec
        if self.steps:
            self.steps.pop(0)()

    def titler(self, claude, prompt, directory, env):
        self.titled.append(prompt)
        if isinstance(self.title, Exception):
            raise self.title
        return self.title

    def workers(self, make_agent=None):
        return work.Workers(store=self.store, spawn=lambda wid, folder: self.spawned.append((wid, folder)),
                            make_worker=lambda meta: self.session, make_agent=make_agent or (lambda path: FakeAgent(path)),
                            claude="/usr/bin/claude", clock=self.clock, sleep=self.sleep, environ={"PATH": "/bin"},
                            titler=self.titler, projects=self.projects)

    def started(self, prompt="Summarise the log", label="log", endpoint=None, title=None, **kw):
        w = self.workers()
        return w, w.start(prompt, self.folder, label=label, endpoint=endpoint, report_to=self.notes, title=title, **kw)

    def write(self, meta, *entries):
        """Lines Claude Code adds to the worker's transcript."""
        d = agents.transcript_dirs(meta["dir"], self.projects)[0]
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{meta['session']}.jsonl"), "a", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

    def wait(self, n):
        """n polls where nothing happens."""
        return [lambda: None] * n


class ArgsTest(unittest.TestCase):
    def test_the_front_agents_command_with_the_workers_rules_and_session(self):
        args = work.worker_args("11111111-2222-4333-8444-555555555555")
        self.assertEqual(args[:2], ["--permission-mode", "auto"])
        self.assertIn(work.RULES, args)
        self.assertNotIn(agents.SPOKEN, args)
        self.assertEqual(args[-2:], ["--session-id", "11111111-2222-4333-8444-555555555555"])
        self.assertIn("Never run `say`", work.RULES)

    def test_each_worker_has_its_own_screen_even_in_one_folder(self):
        a = work.worker_agent({"id": "1226-1200-aaaa", "dir": "/tmp", "session": "s1"})
        b = work.worker_agent({"id": "1226-1200-bbbb", "dir": "/tmp", "session": "s2"})
        self.assertEqual(a.name, "dispatch-worker-1226-1200-aaaa")
        self.assertNotEqual(a.name, b.name)
        self.assertNotEqual(a.name, agents.session_name("/tmp"))
        self.assertEqual(a.args, work.worker_args("s1"))
        self.assertEqual(agents.Agent("/tmp").args, agents.COMMAND[1:])  # the front agent's own stays as it was

    def test_a_worker_keeps_its_prompt_cache_for_5_minutes_and_the_front_agent_as_it_is_set(self):
        a = work.worker_agent({"id": "1226-1200-aaaa", "dir": "/tmp", "session": "s1"})
        self.assertEqual(claude_options.settings(a.options(a.place)), {"promptCacheTtl": "5m"})
        front = agents.Agent("/tmp")
        self.assertEqual(claude_options.settings(front.options(front.place)), {})

    def test_a_worker_runs_on_the_model_and_effort_it_was_started_with(self):
        a = work.worker_agent({"id": "1226-1200-aaaa", "dir": "/tmp", "session": "s1", "model": "opus", "effort": "high"})
        self.assertEqual(claude_options.args(a.options(a.place)), ["--model", "opus", "--effort", "high"])
        self.assertEqual(claude_options.settings(a.options(a.place)), {"promptCacheTtl": "5m"})
        b = work.worker_agent({"id": "1226-1200-bbbb", "dir": "/tmp", "session": "s2"})  # none asked for: Claude Code's own
        self.assertEqual(claude_options.args(b.options(b.place)), [])
        self.assertEqual(claude_options.settings(b.options(b.place)), {"promptCacheTtl": "5m"})


class ReportTest(unittest.TestCase):
    def test_report_has_status_result_task_and_pointer(self):
        meta = {"id": "1226-1432-a3f9", "title": "Check the log", "label": "log", "prompt": "Summarise\nthe   log",
                "endpoint": None}
        text = work.report_text(meta, "done", "All clear.")
        self.assertEqual(text, '[worker 1226-1432-a3f9 "Check the log" done] All clear. (Task: Summarise the log. '
                               "Full result: dispatch work show 1226-1432-a3f9)")

    def test_a_follow_up_is_marked_and_says_what_was_asked(self):
        meta = {"id": "x1", "title": "Check", "prompt": "p", "endpoint": "Office", "last_tell": "and the disk?"}
        text = work.report_text(meta, "done", "Fine.", follow_up=True)
        self.assertTrue(text.startswith('[from Office] [worker x1 "Check" done (follow-up)] Fine.'))
        self.assertIn("Follow-up: and the disk? Full result", text)

    def test_a_task_ending_in_a_full_stop_gets_just_one(self):
        meta = {"id": "x1", "label": None, "prompt": "Reply PING.", "endpoint": None}
        self.assertIn("(Task: Reply PING. Full result", work.report_text(meta, "done", "PING"))

    def test_endpoint_tag_first_and_no_title(self):
        meta = {"id": "x1", "label": None, "prompt": "p", "endpoint": "Office"}
        self.assertTrue(work.report_text(meta, "failed", "boom").startswith("[from Office] [worker x1 failed] boom"))

    def test_result_and_task_are_clipped(self):
        meta = {"id": "x1", "label": None, "prompt": "t" * 1000, "endpoint": None}
        text = work.report_text(meta, "done", "r" * 5000)
        self.assertLess(len(text), work.RESULT_CLIP + work.TASK_CLIP + 200)
        self.assertIn("…", text)


class StartTest(WorkTest):
    def test_start_records_the_worker_and_spawns_its_supervisor(self):
        w = self.workers()
        meta = w.start("Check the disk", self.folder, label="disk", endpoint="Office", report_to=self.notes)
        self.assertEqual(meta["status"], work.RUNNING)
        self.assertEqual((meta["report_to"], meta["endpoint"]), (self.notes, "Office"))
        self.assertEqual(meta["screen"], f"dispatch-worker-{meta['id']}")
        self.assertRegex(meta["session"], r"^[0-9a-f-]{36}$")
        self.assertEqual(meta["close_after"], work.CLOSE_AFTER)
        self.assertEqual(self.spawned, [(meta["id"], self.store.folder(meta["id"]))])
        self.assertEqual(self.store.load(meta["id"])["prompt"], "Check the disk")

    def test_defaults_and_rejects(self):
        w = self.workers()
        meta = w.start("x", self.folder)
        self.assertEqual(meta["report_to"], work.places.folder())
        self.assertIsNone(meta["label"])
        with self.assertRaises(ValueError):
            w.start("   ", self.folder)
        with self.assertRaises(ValueError):
            w.start("x", os.path.join(self.tmp, "missing"))

    def test_start_keeps_the_model_and_rejects_a_bad_one(self):
        w = self.workers()
        meta = w.start("x", self.folder, model="opus", effort="high")
        self.assertEqual((meta["model"], meta["effort"]), ("opus", "high"))
        self.assertIsNone(w.start("y", self.folder)["model"])  # none asked for: Claude Code's own
        with self.assertRaisesRegex(ValueError, "there is no model"):
            w.start("x", self.folder, model="not a model!")
        with self.assertRaisesRegex(ValueError, "there is no effort"):
            w.start("x", self.folder, effort="loud")


class RunTest(WorkTest):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(work, "alive", lambda pid: True)  # the supervisor is this test (tell, cancel)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_turn_then_a_follow_up_each_reported(self):
        w, meta = self.started(endpoint="Office", title="Count errors")
        self.session.on_type = lambda text: self.write(meta, prompt_line(text))
        self.steps = [lambda: self.write(meta, tool_line("Bash", command="grep -c ERROR log")),
                      lambda: self.write(meta, reply_line("There are 4 errors.")),
                      *self.wait(work.SETTLE_SEC + 1),
                      lambda: w.tell(meta["id"], "Which is the oldest?"),
                      lambda: self.write(meta, reply_line("The one at 9:02.")),
                      *self.wait(work.SETTLE_SEC + 1),
                      lambda: setattr(self.session, "up", False)]
        out = self.workers().run(meta["id"])
        self.assertEqual(self.session.started, 1)
        self.assertEqual(self.session.typed[0], work.BACKGROUND + "Summarise the log")
        self.assertEqual(self.session.typed[1], "Which is the oldest?")
        self.assertEqual([t for _, t in FakeAgent.sent], [
            f'[from Office] [worker {meta["id"]} "Count errors" done] There are 4 errors. (Task: Summarise the log. '
            f'Full result: dispatch work show {meta["id"]})',
            f'[from Office] [worker {meta["id"]} "Count errors" done (follow-up)] The one at 9:02. (Task: Summarise '
            f'the log. Follow-up: Which is the oldest? Full result: dispatch work show {meta["id"]})'])
        self.assertEqual({p for p, _ in FakeAgent.sent}, {self.notes})
        self.assertEqual((out["status"], out["reports"], out["tells"], out["delivered"]), (work.CLOSED, 2, 1, True))
        self.assertTrue(out["transcript"].endswith(f"{meta['session']}.jsonl"))

    def test_idle_in_between_and_its_last_reply_shown(self):
        w, meta = self.started()
        self.session.on_type = lambda text: self.write(meta, prompt_line(text))
        seen = {}
        self.steps = [lambda: self.write(meta, reply_line("Done: 4.")), *self.wait(work.SETTLE_SEC + 1),
                      lambda: seen.update(w.show(meta["id"])), lambda: setattr(self.session, "up", False)]
        self.workers().run(meta["id"])
        self.assertEqual((seen["status"], seen["result"], seen["doing"]), (work.IDLE, "Done: 4.", "Done: 4."))
        self.assertIn("result:\nDone: 4.", work.format_show(seen))

    def test_a_message_queued_as_a_turn_ends_is_one_report(self):
        w, meta = self.started()
        self.session.on_type = lambda text: self.write(meta, prompt_line(text))
        self.steps = [lambda: self.write(meta, reply_line("First part.")),
                      lambda: self.write(meta, prompt_line("and more")),  # Claude Code takes up what was queued
                      lambda: self.write(meta, reply_line("All of it.")),
                      *self.wait(work.SETTLE_SEC + 1), lambda: setattr(self.session, "up", False)]
        self.workers().run(meta["id"])
        self.assertEqual(len(FakeAgent.sent), 1)
        self.assertIn("] All of it. (Task", FakeAgent.sent[0][1])

    def test_an_untrusted_folder_fails_clearly_and_is_reported(self):
        self.session = FakeSession(screens=["", "Is this a project you trust?\n❯ No, exit\n  Yes, I trust this folder"])
        w, meta = self.started(title="Summarise the log")
        out = self.workers().run(meta["id"])
        self.assertEqual(out["status"], work.FAILED)
        self.assertIn("trust", out["error"])
        self.assertEqual(self.session.typed, [])
        self.assertEqual(self.session.stopped, 1)
        self.assertIn(f"[worker {meta['id']} \"Summarise the log\" failed] Claude Code asks whether to trust",
                      FakeAgent.sent[0][1])

    def test_claude_code_that_never_comes_up_fails(self):
        self.session = FakeSession(screens=["loading"])
        w, meta = self.started()
        out = self.workers().run(meta["id"])
        self.assertEqual(out["status"], work.FAILED)
        self.assertIn("didn't start", out["error"])

    def test_claude_code_exiting_in_a_turn_fails_and_is_reported(self):
        w, meta = self.started()
        self.session.on_type = lambda text: self.write(meta, prompt_line(text))
        self.steps = [lambda: setattr(self.session, "up", False)]
        out = self.workers().run(meta["id"])
        self.assertEqual((out["status"], out["error"]), (work.FAILED, "Claude Code exited before it finished"))
        self.assertIn("failed] Claude Code exited", FakeAgent.sent[0][1])

    def test_a_report_that_cannot_be_sent_is_recorded(self):
        w, meta = self.started()
        self.session.on_type = lambda text: self.write(meta, prompt_line(text))
        self.steps = [lambda: self.write(meta, reply_line("ok")), *self.wait(work.SETTLE_SEC + 1),
                      lambda: setattr(self.session, "up", False)]
        out = self.workers(make_agent=lambda path: FakeAgent(path, fail="trust prompt")).run(meta["id"])
        self.assertIs(out["delivered"], False)
        self.assertIn("report not delivered: trust prompt", out["error"])

    def test_cancelled_turn_is_not_reported_and_the_session_stays(self):
        w, meta = self.started()
        self.session.on_type = lambda text: self.write(meta, prompt_line(text))
        self.steps = [lambda: w.cancel(meta["id"]),
                      lambda: self.write(meta, prompt_line("[Request interrupted by user]")),
                      *self.wait(work.SETTLE_SEC + 1), lambda: setattr(self.session, "up", False)]
        out = self.workers().run(meta["id"])
        self.assertEqual(self.session.interrupted, 1)
        self.assertEqual(FakeAgent.sent, [])
        self.assertEqual(out["status"], work.CLOSED)  # closed when its session went, not before

    def test_idle_for_close_after_closes_the_session(self):
        w, meta = self.started(close_after=60)
        self.session.on_type = lambda text: self.write(meta, prompt_line(text))
        self.steps = [lambda: self.write(meta, reply_line("ok"))]
        out = self.workers().run(meta["id"])
        self.assertEqual(self.session.stopped, 1)
        self.assertEqual((out["status"], out["closed"]), (work.CLOSED, "idle for 1 min"))
        self.assertEqual(len(FakeAgent.sent), 1)


    def test_a_turn_that_ends_waiting_on_a_background_task_is_not_its_answer(self):
        """The worker ends its turn to wait for a background command: no report until the notification's turn ends."""
        w, meta = self.started()
        self.session.on_type = lambda text: self.write(meta, prompt_line(text))
        seen = {}
        self.steps = [lambda: self.write(meta, tool_line("Bash", command="make test", run_in_background=True)),
                      lambda: self.write(meta, background_bash("b1"), reply_line("Waiting for the tests.")),
                      *self.wait(work.SETTLE_SEC + 5),
                      lambda: seen.update(w.show(meta["id"])),
                      lambda: self.write(meta, notification("b1", queued=True)),
                      lambda: self.write(meta, notification("b1"), reply_line("All 502 tests pass.")),
                      *self.wait(work.SETTLE_SEC + 1), lambda: setattr(self.session, "up", False)]
        out = self.workers().run(meta["id"])
        self.assertEqual((seen["status"], seen["background"]), (work.RUNNING, 1))
        self.assertIn("waiting on 1 background task", work.format_show(seen))
        self.assertEqual(len(FakeAgent.sent), 1)
        self.assertIn("done] All 502 tests pass. (Task", FakeAgent.sent[0][1])
        self.assertEqual((out["reports"], out.get("background")), (1, None))

    def test_the_footers_count_holds_the_report_too(self):
        """A background task the transcript doesn't show (a kind it doesn't know): Claude Code's footer counts it."""
        w, meta = self.started()
        self.session.on_type = lambda text: self.write(meta, prompt_line(text))
        self.session.screens = ["Claude Code v2", "❯ \n  ⏵⏵ auto mode on · 1 shell"]
        self.steps = [lambda: self.write(meta, reply_line("Started it.")), *self.wait(work.SETTLE_SEC + 5),
                      lambda: self.assertEqual(FakeAgent.sent, []),
                      lambda: self.session.screens.__setitem__(0, "❯ \n  ⏵⏵ auto mode on"),
                      *self.wait(2), lambda: setattr(self.session, "up", False)]
        self.workers().run(meta["id"])
        self.assertEqual(len(FakeAgent.sent), 1)
        self.assertIn("done] Started it.", FakeAgent.sent[0][1])

    def test_a_background_task_that_never_reports_is_given_up_on(self):
        """Out by the transcript, but not in the footer, and nothing new for BACKGROUND_STALE: reported after all."""
        w, meta = self.started()
        self.session.on_type = lambda text: self.write(meta, prompt_line(text))
        self.steps = [lambda: self.write(meta, background_bash("b1"), reply_line("Waiting.")),
                      *self.wait(work.SETTLE_SEC + 2), lambda: self.assertEqual(FakeAgent.sent, []),
                      *self.wait(10), lambda: setattr(self.session, "up", False)]
        with mock.patch.object(work, "BACKGROUND_STALE", 8):
            self.workers().run(meta["id"])
        self.assertEqual(len(FakeAgent.sent), 1)


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def compaction(t, idle=True):
    """What Claude Code 2.1.352 writes as it compacts a session by itself (idle: while nobody was using it)."""
    base = {"isSidechain": False, "timestamp": iso(t), "userType": "external", "entrypoint": "cli"}
    lines = [{"type": "derived-from", "v": 1, "sessions": [{"type": "claude_code_session", "via": "compact"}]},
             {**base, "parentUuid": None, "logicalParentUuid": "e03f6216", "type": "system", "subtype": "compact_boundary",
              "content": "Conversation compacted", "isMeta": False, "level": "info",
              "compactMetadata": {"trigger": "auto", "preTokens": 364798, "durationMs": 36195}},
             {**base, "parentUuid": "e3df9feb", "promptId": "4ab2e6aa", "type": "user", "isVisibleInTranscriptOnly": True,
              "isCompactSummary": True, "turnPosition": {"promptIndex": 2, "turnIndex": 2},
              "message": {"role": "user", "content": "This session is being continued from a previous conversation that "
                          "ran out of context. The summary below covers the earlier portion of the conversation."}},
             {**base, "type": "attachment", "renderedRole": "user",
              "attachment": {"type": "compact_file_reference", "filename": "/x/app.css", "displayPath": "app.css"}}]
    if idle:
        lines.append({**base, "type": "system", "subtype": "informational", "isMeta": False, "level": "notice",
                      "content": "Compacted while idle, before the prompt cache expired", "tag": "compacted_while_away"})
    return lines + [{"type": "last-prompt", "lastPrompt": "The user looked at the mock-up"}, {"type": "mode", "mode": "normal"}]


class CompactionTest(WorkTest):
    """A session Claude Code compacts by itself, and a worker left "running" that isn't."""

    def setUp(self):
        super().setUp()
        self.info = {"status": "busy", "statusUpdatedAt": self.now * 1000}
        for patch in (mock.patch.object(work, "alive", lambda pid: True),
                      mock.patch.object(agents, "session_info", lambda session: self.info)):
            patch.start()
            self.addCleanup(patch.stop)
        self.session.on_type = lambda text: self.write(self.meta, {**prompt_line(text), "timestamp": iso(self.now)})

    def say(self, text, stop="end_turn"):
        self.write(self.meta, {**reply_line(text, stop), "timestamp": iso(self.now)})

    def idle(self):
        self.info = {"status": "idle", "statusUpdatedAt": self.now * 1000}

    def done(self, text):
        self.say(text)
        self.idle()

    def look(self, seen):
        """Keep the worker as recorded and as listed now."""
        seen.append((self.store.load(self.meta["id"]), self.w.listing()[0]))

    def test_compacted_while_idle_it_stays_idle_and_closes_on_time(self):
        self.w, self.meta = self.started(close_after=600)
        seen = []
        self.steps = [lambda: self.done("All done."), *self.wait(300),
                      lambda: self.write(self.meta, *compaction(self.now)), *self.wait(10), lambda: self.look(seen)]
        out = self.workers().run(self.meta["id"])
        (stored, _), = seen
        self.assertEqual((stored["status"], stored["ended"], stored["reports"]), (work.IDLE, out["ended"], 1))
        self.assertEqual((out["status"], out["closed"]), (work.CLOSED, "idle for 10 min"))
        self.assertLess(self.now - out["ended"], 602)  # counted from the end of the turn, not from the compaction
        self.assertEqual(len(FakeAgent.sent), 1)
        messages, busy = self.w.conversation(stored)
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"])
        self.assertFalse(busy)

    def test_compacted_in_a_turn_it_stays_running_and_reports(self):
        self.w, self.meta = self.started()
        seen = []
        self.steps = [lambda: self.say("Looking.", "tool_use"), lambda: self.write(self.meta, *compaction(self.now, idle=False)),
                      *self.wait(work.STUCK_SEC + 60), lambda: self.look(seen), lambda: self.done("Found it."),
                      *self.wait(work.SETTLE_SEC + 1), lambda: setattr(self.session, "up", False)]
        out = self.workers().run(self.meta["id"])
        self.assertEqual([m["status"] for m in seen[0]], [work.RUNNING] * 2)
        self.assertEqual((len(FakeAgent.sent), out["reports"]), (1, 1))
        self.assertIn("done] Found it.", FakeAgent.sent[0][1])

    def test_running_with_no_turn_goes_back_to_idle_without_a_second_report(self):
        """A slash command told to it starts no turn, so no end comes."""
        self.w, self.meta = self.started()
        self.idle()
        seen, told = [], []
        self.steps = [lambda: self.done("All done."), *self.wait(10),
                      lambda: (setattr(self.session, "on_type", None), self.w.tell(self.meta["id"], "/compact"),
                               told.append(self.now)),
                      *self.wait(20), lambda: self.look(seen), *self.wait(work.STUCK_SEC), lambda: self.look(seen),
                      lambda: setattr(self.session, "up", False)]
        out = self.workers().run(self.meta["id"])
        self.assertEqual([s["status"] for s, _ in seen], [work.RUNNING, work.IDLE])
        self.assertEqual(seen[0][1]["status"], work.RUNNING)  # just told: given time to start
        self.assertEqual(seen[1][0]["ended"], told[0])
        self.assertEqual((len(FakeAgent.sent), out["reports"]), (1, 1))

    def test_a_turn_whose_end_was_not_seen_is_reported_once(self):
        self.w, self.meta = self.started()
        self.steps = [lambda: (self.say("The answer.", None), self.idle()), *self.wait(work.STUCK_SEC + 20),
                      lambda: setattr(self.session, "up", False)]
        self.workers().run(self.meta["id"])
        self.assertEqual(len(FakeAgent.sent), 1)
        self.assertIn("done] The answer.", FakeAgent.sent[0][1])

    def stuck(self):
        """As a supervisor from before the fix leaves it: replied, reported, compacted, recorded as running."""
        self.w, self.meta = self.started()
        self.write(self.meta, {**prompt_line("go"), "timestamp": iso(self.now)})
        self.done("All done.")
        ended = self.now
        self.now += 3300
        self.write(self.meta, *compaction(self.now))
        self.store.update(self.meta["id"], pid=1, reports=1)
        return ended

    def test_one_an_older_supervisor_left_running_is_shown_idle(self):
        ended = self.stuck()
        self.assertEqual(self.w.listing()[0]["status"], work.RUNNING)  # only just compacted
        self.now += work.STUCK_SEC + 1
        m = self.w.listing()[0]
        self.assertEqual((m["status"], round(m["ended"])), (work.IDLE, round(ended)))
        self.assertEqual(self.store.load(m["id"])["status"], work.RUNNING)  # its supervisor's to write
        self.assertEqual(self.w.dismiss(m["id"])["status"], work.CLOSED)  # and it can be dismissed

    def test_it_stays_running_while_busy_unknown_or_waiting_on_the_background(self):
        self.stuck()
        self.now += work.STUCK_SEC + 1
        idle = self.info
        for info in (None, {}, {**idle, "status": "busy"}, {**idle, "status": "waiting"},
                     {**idle, "statusUpdatedAt": self.now * 1000}):
            self.info = info
            self.assertEqual(self.w.listing()[0]["status"], work.RUNNING, info)
        self.info = idle
        self.session.screens = ["❯ \n  ⏵⏵ auto mode on · 1 shell"]
        self.assertEqual(self.w.listing()[0]["status"], work.RUNNING)
        self.session.screens = ["❯ \n  ⏵⏵ auto mode on"]
        self.write(self.meta, background_bash("b1"))
        self.assertEqual(self.workers().listing()[0]["status"], work.RUNNING)
        self.write(self.meta, notification("b1", queued=True))
        self.assertEqual(self.workers().listing()[0]["status"], work.IDLE)

    def test_a_worker_that_never_replied_is_not_called_done(self):
        self.w, self.meta = self.started()
        self.write(self.meta, {**prompt_line("go"), "timestamp": iso(self.now)})
        self.store.update(self.meta["id"], pid=1)
        self.idle()
        self.now += 3600
        self.assertEqual(self.w.listing()[0]["status"], work.RUNNING)


class BackgroundTest(WorkTest):
    def follow(self, *entries):
        """A Background reading a transcript with entries, written and read in two halves."""
        meta = self.started()[1]
        bg = work.Background(self.clock)
        self.write(meta, prompt_line("go"))
        file = agents.session_transcript(meta["dir"], meta["session"], self.projects)
        half = len(entries) // 2
        self.write(meta, *entries[:half])
        bg.poll(file)
        self.write(meta, *entries[half:])
        return bg.poll(file)

    def test_launched_and_done(self):
        self.assertEqual(self.follow(background_bash("b1"), background_agent("a1"), background_bash("b2")),
                         {"b1", "a1", "b2"})
        self.assertEqual(self.follow(background_bash("b1"), background_agent("a1"), notification("b1", queued=True),
                                     notification("a1")), set())

    def test_a_background_agents_hand_back_and_task_stop(self):
        handback = {"type": "user", "message": {"role": "user", "content": "Another Claude session sent a message"},
                    "origin": {"kind": "peer", "from": "a1", "senderTaskId": "a1", "handback": True}}
        stop = {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "stopped"}]},
                "toolUseResult": {"message": "Successfully stopped task: b1", "task_id": "b1", "task_type": "local_bash"}}
        self.assertEqual(self.follow(background_agent("a1"), background_bash("b1"), handback, stop), set())

    def test_what_only_mentions_a_notification_is_not_one(self):
        quoted = notification("b1")["message"]["content"]
        self.assertEqual(self.follow(background_bash("b1"), reply_line(quoted), prompt_line("it said " + quoted),
                                     {**notification("b1"), "isSidechain": True}), {"b1"})

    def test_an_event_without_a_status_leaves_it_out(self):
        event = {"type": "user", "message": {"role": "user", "content": "<task-notification>\n<task-id>m1</task-id>\n"
                                             "<event>ERROR in log</event>\n</task-notification>"}}
        monitor = {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]},
                   "toolUseResult": {"taskId": "m1"}}
        self.assertEqual(self.follow(monitor, event), {"m1"})

    def test_a_line_written_in_two_reads(self):
        meta = self.started()[1]
        bg = work.Background(self.clock)
        self.write(meta, prompt_line("go"))
        file = agents.session_transcript(meta["dir"], meta["session"], self.projects)
        line = json.dumps(background_bash("b1"))
        with open(file, "a") as f:
            f.write(line[:20])
        self.assertEqual(bg.poll(file), set())
        with open(file, "a") as f:
            f.write(line[20:] + "\n")
        self.assertEqual(bg.poll(file), {"b1"})

    def test_the_footers_count(self):
        self.assertEqual(work.footer_tasks("❯ \n───\n  ⏵⏵ auto mode on · 1 shell"), 1)
        self.assertEqual(work.footer_tasks("  ⏵⏵ auto mode on · 2 shells · 1 agent"), 3)
        self.assertEqual(work.footer_tasks("  ⏵⏵ auto mode on"), 0)
        self.assertEqual(work.footer_tasks("I ran · 3 shells earlier\n" + "x\n" * 5), 0)  # not the footer
        self.assertEqual(work.footer_tasks(None), 0)


class DismissTest(WorkTest):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(work, "alive", lambda pid: True)
        patch.start()
        self.addCleanup(patch.stop)

    def test_an_idle_worker_is_closed_dismissed_and_kept(self):
        w, meta = self.started()
        self.store.update(meta["id"], status=work.IDLE, ended=self.now)
        out = w.dismiss("log")
        self.assertEqual(self.session.stopped, 1)
        self.assertEqual((out["status"], out["closed"], out["dismissed"], out["dismissed_at"]),
                         (work.CLOSED, "dismissed", True, self.now))
        self.assertEqual(w.listing(), [])
        self.assertEqual([m["id"] for m in w.listing(dismissed=True)], [meta["id"]])
        self.assertEqual(w.reporting_to(self.notes), [])
        self.assertTrue(os.path.isdir(self.store.folder(meta["id"])))
        self.assertIn("dismissed: ", work.format_show(w.show(meta["id"])))
        self.assertEqual(w.dismiss(meta["id"])["dismissed"], True)  # again: nothing more
        self.assertEqual(self.session.stopped, 1)

    def test_a_running_worker_is_never_dismissed(self):
        w, meta = self.started()
        with self.assertRaisesRegex(ValueError, "is running"):
            w.dismiss(meta["id"])
        self.assertEqual((self.store.load(meta["id"]).get("dismissed"), self.session.stopped), (None, 0))
        with self.assertRaises(LookupError):
            w.dismiss("nope")

    def test_finished_ones_keep_their_status_and_a_closed_session_is_left_alone(self):
        w, meta = self.started()
        self.store.update(meta["id"], status=work.FAILED, error="Rate limited")
        self.session.up = False
        out = w.dismiss(meta["id"])
        self.assertEqual((out["status"], out["dismissed"], self.session.stopped), (work.FAILED, True, 0))

    def test_a_failed_worker_whose_session_is_still_up_is_closed(self):
        w, meta = self.started()
        self.store.update(meta["id"], status=work.FAILED)
        out = w.dismiss(meta["id"])
        self.assertEqual((out["status"], out["closed"], self.session.stopped), (work.FAILED, "dismissed", 1))

    def test_all_finished(self):
        w, running = self.started(label="a")
        _, idle = self.started(label="b")
        _, closed = self.started(label="c")
        self.store.update(idle["id"], status=work.IDLE)
        self.store.update(closed["id"], status=work.CLOSED)
        gone = w.dismiss_finished()
        self.assertEqual(sorted(m["id"] for m in gone), sorted([idle["id"], closed["id"]]))
        self.assertEqual([m["id"] for m in w.listing()], [running["id"]])


class TellCloseTest(WorkTest):
    def test_tell_pastes_and_marks_it_running(self):
        w, meta = self.started()
        self.store.update(meta["id"], status=work.IDLE, ended=self.now)
        with mock.patch.object(work, "alive", lambda pid: True):
            out = w.tell(meta["id"][:9], "  and the disk?  ")
        self.assertEqual(self.session.typed, ["and the disk?"])
        self.assertEqual((out["status"], out["tells"], out["last_tell"], out["ended"]),
                         (work.RUNNING, 1, "and the disk?", None))

    def test_tell_refuses_empty_ended_and_gone(self):
        w, meta = self.started()
        with self.assertRaises(ValueError):
            w.tell(meta["id"], " ")
        self.session.up = False
        with self.assertRaisesRegex(ValueError, "session has ended"):
            w.tell(meta["id"], "more")
        self.store.update(meta["id"], status=work.CLOSED)
        with self.assertRaisesRegex(ValueError, "is closed"):
            w.tell(meta["id"], "more")
        with self.assertRaises(LookupError):
            w.tell("nope", "more")

    def test_close_quits_the_session(self):
        w, meta = self.started()
        out = w.close(meta["id"])
        self.assertEqual(self.session.stopped, 1)
        self.assertEqual((out["status"], out["closed"]), (work.CLOSED, "closed"))
        self.assertEqual(w.close(meta["id"])["status"], work.CLOSED)
        self.assertEqual(self.session.stopped, 1)

    def test_cancel_of_an_idle_worker_changes_nothing(self):
        w, meta = self.started()
        self.store.update(meta["id"], status=work.IDLE)
        with mock.patch.object(work, "alive", lambda pid: True):
            self.assertEqual(w.cancel(meta["id"])["status"], work.IDLE)
        self.assertEqual(self.session.interrupted, 0)


class StatusTest(WorkTest):
    def test_a_worker_whose_supervisor_is_gone(self):
        w, meta = self.started()
        self.now += work.STARTUP_SEC + 1
        self.assertEqual(w.status(self.store.load(meta["id"]))["status"], work.FAILED)
        w, meta = self.started()
        self.store.update(meta["id"], status=work.IDLE)
        self.now += work.STARTUP_SEC + 1
        out = w.status(self.store.load(meta["id"]))
        self.assertEqual((out["status"], out["closed"]), (work.CLOSED, "its supervisor stopped"))

    def test_a_new_worker_has_a_minute_to_start(self):
        w, meta = self.started()
        self.assertEqual(w.status(meta)["status"], work.RUNNING)


class FindTest(WorkTest):
    def test_by_id_prefix_or_label(self):
        w, m = self.started(label="tea")
        self.assertEqual(self.store.find(m["id"])["id"], m["id"])
        self.assertEqual(self.store.find(m["id"][:6])["id"], m["id"])
        self.assertEqual(self.store.find("tea")["id"], m["id"])
        with self.assertRaises(LookupError):
            self.store.find("nope")


class TranscriptReadingTest(WorkTest):
    def test_progress_latest_and_reply_from_the_transcript(self):
        w, meta = self.started(title="Look at the log")
        self.write(meta, prompt_line("go"), reply_line("Reading the log.", stop="tool_use"),
                   tool_line("Bash", command="grep -c ERROR log"),
                   {"type": "user", "message": {"content": [{"type": "tool_result", "content": "4"}]}},
                   {**tool_line("Read", file_path="/x"), "isSidechain": True})
        path = w.transcript_of(meta)
        self.assertEqual(work.latest(path), "Bash grep -c ERROR log")
        self.assertEqual(work.reply(path), "Reading the log.")
        row = w.row(meta)
        self.assertEqual((row["title"], row["doing"], row["status"]), ("Look at the log", "Bash grep -c ERROR log",
                                                                       work.RUNNING))
        self.assertEqual(row["screen"], meta["screen"])
        shown = w.show(meta["id"])
        self.assertEqual(shown["progress"], ["Reading the log.", "Bash grep -c ERROR log"])
        self.assertIn("latest activity: Bash grep -c ERROR log", work.format_show(shown))

    def test_further_back_than_the_tail_and_none(self):
        w, meta = self.started()
        self.write(meta, tool_line("Edit", file_path="/x/b.py"), prompt_line("x" * (work.TAIL_BYTES * 2)))
        self.assertEqual(work.latest(w.transcript_of(meta)), "Edit /x/b.py")
        self.assertEqual(work.latest(os.path.join(self.tmp, "missing")), "")
        self.assertEqual(work.latest(None), "")
        _, other = self.started()
        self.assertEqual(w.row(other)["doing"], "")

    def test_the_conversation_is_read_as_the_front_agents(self):
        w, meta = self.started()
        self.write(meta, prompt_line("go"), tool_line("Bash", description="Count errors"))
        messages, busy = w.conversation(meta)
        self.assertEqual([(m["role"], m["text"]) for m in messages], [("user", "go"), ("tool", "Bash Count errors")])
        self.assertTrue(busy)
        old = {k: v for k, v in meta.items() if k != "session"}  # a worker from before sessions
        self.assertEqual(w.conversation(old)[0][0]["text"], "Summarise the log")


class FrontTranscriptTest(unittest.TestCase):
    """The front agent follows the newest session of its folder, never a worker's there."""

    def test_workers_sessions_are_left_out(self):
        tmp = tempfile.mkdtemp()
        projects, folder = os.path.join(tmp, "projects"), os.path.join(tmp, "notes")
        os.makedirs(folder)
        d = agents.transcript_dirs(folder, projects)[0]
        os.makedirs(d)
        for i, sid in enumerate(("front", "worker")):
            with open(os.path.join(d, f"{sid}.jsonl"), "w") as f:
                f.write("{}\n")
            os.utime(os.path.join(d, f"{sid}.jsonl"), (1000 + i, 1000 + i))
        self.assertTrue(agents.latest_transcript(folder, projects, workers=set()).endswith("worker.jsonl"))
        self.assertTrue(agents.latest_transcript(folder, projects, workers={"worker"}).endswith("front.jsonl"))
        pinned = agents.Transcript(folder, projects, session="worker")
        pinned.poll()
        self.assertTrue(pinned.file.endswith("worker.jsonl"))
        self.assertIsNone(agents.session_transcript(folder, "nope", projects))

    def test_an_old_session_touched_without_a_timestamp_is_not_the_newest(self):
        """Claude Code appends untimestamped lines (permission mode, title) to an old session still open elsewhere: its
        mtime moves, but it isn't the session in use."""
        tmp = tempfile.mkdtemp()
        projects, folder = os.path.join(tmp, "projects"), os.path.join(tmp, "notes")
        os.makedirs(folder)
        d = agents.transcript_dirs(folder, projects)[0]
        os.makedirs(d)
        lines = {"old": [{"type": "user", "timestamp": "2026-12-24T19:52:48Z", "message": {"content": "x" * 100000}},
                         {"type": "permission-mode", "permissionMode": "auto"}],
                 "current": [{"type": "user", "timestamp": "2026-12-27T05:02:00Z", "message": {"content": "hi"}}]}
        for i, sid in enumerate(("old", "current")):
            with open(os.path.join(d, f"{sid}.jsonl"), "w") as f:
                f.writelines(json.dumps(line) + "\n" for line in lines[sid])
            os.utime(os.path.join(d, f"{sid}.jsonl"), (2000 - i, 2000 - i))  # the old one written last
        self.assertTrue(agents.latest_transcript(folder, projects, workers=set()).endswith("current.jsonl"))

    def test_worker_sessions_from_the_workers_folder(self):
        store = work.Store(os.path.join(tempfile.mkdtemp(), "workers"))
        self.assertEqual(agents.worker_sessions(store.root), frozenset())
        w = work.Workers(store=store, spawn=lambda *a: None)
        a = w.start("a", tempfile.gettempdir())
        self.assertEqual(agents.worker_sessions(store.root), {a["session"]})
        b = w.start("b", tempfile.gettempdir())  # a new worker's folder is seen at once
        self.assertEqual(agents.worker_sessions(store.root), {a["session"], b["session"]})


class TitleTest(WorkTest):
    def test_the_first_sentence_clipped_at_a_word(self):
        self.assertEqual(work.fallback_title("Check the disk. Then report."), "Check the disk")
        self.assertEqual(work.fallback_title("  Fix it:  the HUD\n is off"), "Fix it")
        long = work.fallback_title("In the Dispatch project at ~/ai/dispatch make the HUD match the web UI's Agent tab")
        self.assertLessEqual(len(long), work.TITLE_CLIP)
        self.assertTrue(long.endswith("…"))
        self.assertNotIn("  ", long)
        self.assertEqual(work.fallback_title("~/a/b"), "~/a/b")

    def test_a_models_reply_as_a_title(self):
        self.assertEqual(work.clean_title('"Match the HUD to the Agent tab."\n'), "Match the HUD to the Agent tab")
        self.assertEqual(work.clean_title("Title: Count log errors"), "Count log errors")
        self.assertIsNone(work.clean_title(""))
        self.assertIsNone(work.clean_title(None))
        self.assertIsNone(work.clean_title("I can't name this because the task is not clear enough to me right now"))

    def test_the_title_run_is_a_cheap_one_shot(self):
        cmd = work.title_command("/usr/bin/claude", "x" * 5000)
        self.assertEqual(cmd[:4], ["/usr/bin/claude", "-p", "--model", "haiku"])
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertIn("--no-session-persistence", cmd)
        self.assertEqual(len(cmd[-1]), 2000)

    def run_quietly(self, meta):
        self.session.up = False  # it ends as soon as it's followed
        return self.workers().run(meta["id"])

    def test_a_given_title_is_kept_and_the_model_not_asked(self):
        w, meta = self.started(title="Tidy the notes")
        out = self.run_quietly(meta)
        self.assertEqual((out["title"], out["title_auto"]), ("Tidy the notes", False))
        self.assertEqual(self.titled, [])

    def test_with_none_given_the_first_sentence_then_the_models(self):
        w, meta = self.started(prompt="Summarise the errors in the log. Be brief.")
        self.assertEqual((meta["title"], meta["title_auto"]), ("Summarise the errors in the log", True))
        self.run_quietly(meta)
        self.assertEqual(self.titled, ["Summarise the errors in the log. Be brief."])
        self.assertEqual(self.store.load(meta["id"])["title"], "Summarise the log errors")

    def test_the_first_sentence_stays_when_the_model_fails(self):
        for reply in (OSError("no claude"), None, "a reply that is far too long to be any kind of short title at all"):
            with self.subTest(reply=reply):
                self.title = reply
                w, meta = self.started(prompt="Check the disk.")
                self.run_quietly(meta)
                self.assertEqual(self.store.load(meta["id"])["title"], "Check the disk")


class CliTest(WorkTest):
    def capture(self, argv, workers):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = work.cli(argv, workers=workers)
        return code, out.getvalue()

    def test_start_prints_the_id_and_screen(self):
        w = self.workers()
        code, text = self.capture(["do it", "-d", self.folder, "-l", "tea", "-e", "Office", "--report-to", self.notes,
                                   "--close-after", "30"], w)
        self.assertEqual(code, 0)
        meta = self.store.load(self.spawned[0][0])
        self.assertTrue(text.startswith(f"started worker {meta['id']} (tea)"))
        self.assertIn(f"screen -r dispatch-worker-{meta['id']}", text)
        self.assertEqual((meta["endpoint"], meta["close_after"]), ("Office", 1800))

    def test_show_and_list(self):
        w = self.workers()
        meta = w.start("count", self.folder, label="count", report_to=self.notes)
        self.store.update(meta["id"], status=work.IDLE, ended=1_766_000_100.0, pid=os.getpid())
        self.write(meta, prompt_line("count"), reply_line("Four."))
        with mock.patch.object(work, "alive", lambda pid: True):
            code, text = self.capture(["show", "count"], w)
            self.assertEqual(code, 0)
            self.assertIn("result:\nFour.", text)
            self.assertIn("task: count", text)
            self.assertIn(f"screen -r dispatch-worker-{meta['id']}", text)
            code, text = self.capture(["list"], w)
        self.assertIn(meta["id"], text)
        self.assertIn("idle", text)

    def test_show_of_a_worker_from_before_sessions(self):
        w = self.workers()
        meta = w.start("count", self.folder, label="old")
        self.store.update(meta["id"], status="done", session=None)
        with open(os.path.join(self.store.folder(meta["id"]), "result.txt"), "w") as f:
            f.write("Four.")
        self.assertIn("result:\nFour.", self.capture(["show", "old"], w)[1])

    def test_title_flag(self):
        w = self.workers()
        self.capture(["do it", "-d", self.folder, "--title", "Do the thing", "--report-to", self.notes], w)
        meta = self.store.load(self.spawned[0][0])
        self.assertEqual((meta["title"], meta["title_auto"]), ("Do the thing", False))

    def test_model_flag_and_show_says_it(self):
        w = self.workers()
        self.capture(["do it", "-d", self.folder, "-m", "sonnet", "--effort", "low", "--report-to", self.notes], w)
        meta = self.store.load(self.spawned[0][0])
        self.assertEqual((meta["model"], meta["effort"]), ("sonnet", "low"))
        code, text = self.capture(["show", meta["id"]], w)
        self.assertEqual(code, 0)
        self.assertIn("model: sonnet  (low effort)", text)

    def test_tell_close_and_cancel(self):
        w = self.workers()
        meta = w.start("t", self.folder, label="t")
        code, text = self.capture(["tell", "t", "and", "more"], w)
        self.assertEqual((code, self.session.typed), (0, ["and more"]))
        self.assertIn(f"told worker {meta['id']}", text)
        code, text = self.capture(["cancel", "t"], w)
        self.assertEqual((code, text.strip()), (0, f"{meta['id']} cancelled"))
        self.assertEqual(self.session.interrupted, 1)
        code, text = self.capture(["close", "t"], w)
        self.assertEqual(text.strip(), f"{meta['id']} closed")
        with self.assertRaises(SystemExit):
            self.capture(["tell", "t", "again"], w)

    def test_dismiss_and_list_all(self):
        w = self.workers()
        meta = w.start("count", self.folder, label="count", report_to=self.notes)
        other = w.start("more", self.folder, label="more", report_to=self.notes)
        with mock.patch.object(work, "alive", lambda pid: True):
            with self.assertRaises(SystemExit):  # running
                self.capture(["dismiss", "count"], w)
            self.store.update(meta["id"], status=work.CLOSED)
            code, text = self.capture(["dismiss", "count"], w)
            self.assertEqual((code, text.strip()), (0, f"{meta['id']} closed, dismissed"))
            self.assertNotIn(meta["id"], self.capture(["list"], w)[1])
            text = self.capture(["list", "--all"], w)[1]
            self.assertIn(f"{meta['id']}  closed", text)
            self.assertIn("(dismissed)", text)
            self.assertIn("task: count", self.capture(["show", meta["id"]], w)[1])
            self.store.update(other["id"], status=work.IDLE)
            code, text = self.capture(["dismiss", "--all-finished"], w)
            self.assertEqual(text.strip(), f"dismissed 1 worker: {other['id']}")
            self.assertEqual(self.capture(["dismiss", "--all-finished"], w)[1].strip(), "dismissed 0 workers")
            self.assertEqual(self.capture(["list"], w)[1].strip(), "no workers")

    def test_a_missing_worker_exits(self):
        for argv in (["show", "nope"], ["tell", "nope", "x"], ["close", "nope"], ["tell", "x"], ["dismiss", "nope"],
                     ["dismiss"], ["list", "--everything"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                self.capture(argv, self.workers())


if __name__ == "__main__":
    unittest.main()
