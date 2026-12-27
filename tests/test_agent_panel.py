"""The service's routes behind the Agent page on the Mac (relayed by the notes viewer): the text box under the conversation (POST /v1/agents/prompt,
Service.desk_prompt: tagged with the Mac's first endpoint, only where that endpoint may use an agent), the workers
dispatch work started for an agent (GET /v1/workers, /v1/workers/{id}: their sessions' transcripts as messages; POST
/v1/workers/{id}/tell, a follow-up; POST /v1/workers/{id}/dismiss; the workers event, Service.check_workers), a sub-agent's own transcript (GET /v1/subagents/{id}/messages), and what a new event
stream starts with (every agent's sub-agents and workers, for a HUD opened later). The agent sessions are fakes and nothing is sent.
Run with `make test`.
"""
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

from dispatch import work
from dispatch.voice import agent
from dispatch.web import create_app, replay

from test_schedule import fake_service


def panel_service(folder, **office):
    """fake_service with a wake phrase for the agent in folder, and Office (the first endpoint) changed as given."""
    svc = fake_service()
    eps = svc.config.get()["endpoints"]
    eps[0] = {**eps[0], **office}
    svc.config.update({"endpoints": eps,
                       "voice": {**svc.config.get()["voice"],
                                 "wake_phrases": [{"phrase": "Computer", "action": f"agent:{folder}"}]}})
    svc.transcripts = {}
    svc.subagents = {}
    svc.subagent_events = {}
    return svc


class DeskPromptTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="panel-notes-")

    def test_sent_as_if_said_on_the_first_endpoint(self):
        svc = panel_service(self.folder)
        out = svc.desk_prompt(self.folder, "  what's   on my list ")
        self.assertEqual(svc.agent_targets.sent, [(os.path.realpath(self.folder), ("send", "[from Office] what's on my list"))])
        self.assertEqual(out["directory"], os.path.realpath(self.folder))

    def test_refused_where_an_endpoint_may_not_use_the_agent(self):
        for name, office in {"muted": dict(enabled=False), "no agent permission": dict(permissions={
                "agent": False, "terminal": False, "type": True, "home": True})}.items():
            with self.subTest(name):
                svc = panel_service(self.folder, **office)
                with self.assertRaises(PermissionError):
                    svc.desk_prompt(self.folder, "hello")
                self.assertEqual(svc.agent_targets.sent, [])

    def test_only_a_directory_an_agent_runs_in(self):
        svc = panel_service(self.folder)
        with self.assertRaises(LookupError):
            svc.desk_prompt(tempfile.mkdtemp(prefix="other-"), "hello")
        self.assertEqual(svc.agent_targets.sent, [])

    def test_empty_and_too_long_text(self):
        svc = panel_service(self.folder)
        with self.assertRaises(ValueError):
            svc.desk_prompt(self.folder, "   ")
        with self.assertRaises(ValueError):
            svc.desk_prompt(self.folder, "x" * 5000)


class PanelRoutesTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="panel-notes-")
        self.state = tempfile.mkdtemp(prefix="panel-workers-")
        self.svc = panel_service(self.folder)
        self.client = TestClient(create_app(self.svc))
        self.projects = tempfile.mkdtemp(prefix="panel-projects-")
        self.patches = [mock.patch.object(work, "STATE", self.state), mock.patch.object(agent, "PROJECTS", self.projects)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_prompt_route(self):
        r = self.client.post("/v1/agents/prompt", json={"directory": self.folder, "text": "hi"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["sent"])
        self.assertEqual(self.client.post("/v1/agents/prompt", json={"directory": self.folder, "text": " "}).status_code, 400)
        self.assertEqual(self.client.post("/v1/agents/prompt", json={"directory": "/nope", "text": "x"}).status_code, 404)
        self.assertEqual(self.client.post("/v1/agents/prompt", json={"text": "x"}).status_code, 404)
        self.assertEqual(self.client.post("/v1/agents/prompt", json=[1]).status_code, 400)

    def test_workers_of_this_agent_only(self):
        mine = work.Workers(store=work.Store(self.state), spawn=lambda *a: None).start(
            "Check the log", self.folder, label="log", report_to=self.folder)
        work.Workers(store=work.Store(self.state), spawn=lambda *a: None).start(
            "Other", self.folder, report_to=tempfile.mkdtemp(prefix="elsewhere-"))
        rows = self.client.get("/v1/workers", params={"directory": self.folder}).json()["workers"]
        self.assertEqual([r["id"] for r in rows], [mine["id"]])
        self.assertEqual(rows[0]["label"], "log")
        self.assertEqual(rows[0]["title"], "Check the log")
        self.assertEqual(rows[0]["doing"], "")
        self.assertNotIn("output", rows[0])

    def test_a_worker_as_a_conversation(self):
        """Its own session's transcript, read as the front agent's is."""
        meta = work.Workers(store=work.Store(self.state), spawn=lambda *a: None).start(
            "Count the errors", self.folder, label="errors", report_to=self.folder)
        write_transcript(self.projects, meta, [
            {"type": "user", "message": {"role": "user", "content": "Count the errors"}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "grep ERROR log"}}],
                "stop_reason": "tool_use"}},
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "ERROR a\nERROR b\nERROR c"}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Three."}], "stop_reason": "end_turn"}}])
        r = self.client.get(f"/v1/workers/{meta['id']}")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual((body["status"], body["busy"], body["screen"]), (work.RUNNING, False, meta["screen"]))
        self.assertEqual([(m["role"], m["text"]) for m in body["messages"]],
                         [("user", "Count the errors"), ("tool", "Bash grep ERROR log"), ("assistant", "Three.")])
        tool = body["messages"][1]  # the Bash call opens to its command and output
        self.assertEqual((tool["command"], tool["output"], tool["error"]), ("grep ERROR log", "ERROR a\nERROR b\nERROR c", False))
        self.assertEqual(body["doing"], "Three.")
        self.assertEqual(self.client.get("/v1/workers/nope").status_code, 404)

    def test_a_follow_up_to_a_worker(self):
        meta = work.Workers(store=work.Store(self.state), spawn=lambda *a: None).start(
            "Count the errors", self.folder, report_to=self.folder)
        session = mock.Mock()
        session.running.return_value = True
        with mock.patch.object(work, "worker_agent", lambda m: session):
            r = self.client.post(f"/v1/workers/{meta['id']}/tell", json={"text": " Which is oldest? "})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json(), {"sent": True, "id": meta["id"], "status": work.RUNNING})
            session.type.assert_called_once_with("Which is oldest?")
            self.assertEqual(work.Store(self.state).load(meta["id"])["tells"], 1)
            tell = lambda body: self.client.post(f"/v1/workers/{meta['id']}/tell", json=body).status_code
            self.assertEqual(tell({"text": " "}), 400)
            self.assertEqual(tell({"text": "x" * 9000}), 400)
            self.assertEqual(tell([1]), 400)
            self.assertEqual(self.client.post("/v1/workers/nope/tell", json={"text": "x"}).status_code, 404)
            session.running.return_value = False
            self.assertEqual(tell({"text": "more"}), 409)

    def test_dismissing_a_finished_worker(self):
        """It leaves the list, its session is closed, and the workers event goes out at once; a running one is refused."""
        self.svc.transcripts = {self.folder: None}
        self.svc.worker_events = {}
        w = work.Workers(store=work.Store(self.state), spawn=lambda *a: None)
        meta = w.start("Count the errors", self.folder, report_to=self.folder)
        session = mock.Mock()
        session.running.return_value = True
        with mock.patch.object(work, "worker_agent", lambda m: session), mock.patch.object(work, "alive", lambda pid: True):
            dismiss = lambda wid: self.client.post(f"/v1/workers/{wid}/dismiss")
            self.assertEqual(dismiss(meta["id"]).status_code, 409)  # running
            self.assertEqual(dismiss("nope").status_code, 404)
            work.Store(self.state).update(meta["id"], status=work.IDLE)
            r = dismiss(meta["id"])
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json(), {"dismissed": True, "id": meta["id"], "status": work.CLOSED})
            session.stop.assert_called_once_with()
            self.assertEqual(self.client.get("/v1/workers", params={"directory": self.folder}).json()["workers"], [])
            [ev] = [ev for _, ev in self.svc.published if ev.get("event") == "workers"]
            self.assertEqual((ev["directory"], ev["workers"]), (self.folder, []))
            got = self.client.get(f"/v1/workers/{meta['id']}").json()  # still there, marked
            self.assertEqual((got["dismissed"], got["status"]), (True, work.CLOSED))

    def test_a_sub_agents_own_transcript(self):
        session = os.path.join(tempfile.mkdtemp(prefix="panel-session-"), "s1.jsonl")
        os.makedirs(os.path.join(session[:-len(".jsonl")], "subagents"))
        with open(session, "w") as f:
            f.write("")
        sub_file = os.path.join(session[:-len(".jsonl")], "subagents", "agent-abc123.jsonl")
        lines = [{"type": "user", "isSidechain": True, "message": {"role": "user", "content": "Find the config"}},
                 {"type": "assistant", "isSidechain": True, "message": {"content": [
                     {"type": "tool_use", "name": "Read", "input": {"file_path": "/x/config.json"}}]}},
                 {"type": "assistant", "isSidechain": True, "message": {"content": [
                     {"type": "text", "text": "It is in /x."}], "stop_reason": "end_turn"}}]
        with open(sub_file, "w") as f:
            f.write("\n".join(json.dumps(x) for x in lines) + "\n")
        sub = agent.Subagents()
        sub.file = session
        sub.runs = {"tool1": {"id": "tool1", "agent": "abc123", "status": "completed", "description": "Find it"}}
        self.svc.subagents = {self.folder: sub}
        r = self.client.get("/v1/subagents/tool1/messages", params={"directory": self.folder})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "completed")
        self.assertEqual([(m["role"], m["text"]) for m in r.json()["messages"]],
                         [("user", "Find the config"), ("tool", "Read /x/config.json"), ("assistant", "It is in /x.")])
        self.assertEqual(self.client.get("/v1/subagents/nope/messages", params={"directory": self.folder}).status_code, 404)


class WorkersEventTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="panel-notes-")
        self.svc = panel_service(self.folder)
        self.svc.transcripts = {self.folder: None, "/elsewhere": None}
        self.svc.worker_events = {}
        self.workers = work.Workers(store=work.Store(tempfile.mkdtemp(prefix="panel-workers-")), spawn=lambda *a: None,
                                    projects=tempfile.mkdtemp(prefix="panel-projects-"))

    def events(self, directory=None):
        return [ev for channel, ev in self.svc.published
                if ev.get("event") == "workers" and directory in (None, ev["directory"])]

    def test_published_when_the_workers_change_and_only_then(self):
        meta = self.workers.start("Count the errors", self.folder, report_to=self.folder, title="Count errors")
        self.svc.check_workers(self.workers)
        [ev] = self.events(self.folder)
        self.assertEqual((ev["directory"], [(w["id"], w["title"], w["doing"]) for w in ev["workers"]]),
                         (self.folder, [(meta["id"], "Count errors", "")]))
        self.svc.check_workers(self.workers)
        self.assertEqual(len(self.events()), 2)  # nothing changed: the first look's two only
        write_transcript(self.workers.projects, meta, [{"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": "grep -c ERROR log"}}]}}])
        self.svc.check_workers(self.workers)
        self.assertEqual(len(self.events()), 3)
        self.assertEqual(self.events()[-1]["workers"][0]["doing"], "Bash grep -c ERROR log")
        self.assertEqual(self.svc.worker_events[self.folder], self.events()[-1])

    def test_an_agent_with_no_workers_has_an_empty_list_and_a_gone_one_is_dropped(self):
        self.svc.check_workers(self.workers)
        self.assertEqual(sorted(ev["directory"] for ev in self.events()), ["/elsewhere", self.folder])
        self.assertTrue(all(ev["workers"] == [] for ev in self.events()))
        self.svc.transcripts = {self.folder: None}
        self.svc.check_workers(self.workers)
        self.assertEqual(list(self.svc.worker_events), [self.folder])

    def test_a_new_stream_starts_with_every_agents_lists(self):
        self.svc.subagent_events = {d: {"event": "subagents", "directory": d, "subagents": []} for d in ("/a", "/b")}
        self.svc.worker_events = {"/a": {"event": "workers", "directory": "/a", "workers": []}}
        got = [(ev["event"], ev.get("directory")) for ev in replay(self.svc, lists=True)]
        self.assertEqual(got[0], ("settings", None))
        self.assertEqual(got[1:], [("subagents", "/a"), ("subagents", "/b"), ("workers", "/a")])
        self.assertEqual([ev["event"] for ev in replay(self.svc)], ["settings"])  # the voice-only stream: no lists


def write_transcript(projects, meta, entries):
    """A worker's session transcript, where Claude Code writes it."""
    d = agent.transcript_dirs(meta["dir"], projects)[0]
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f"{meta['session']}.jsonl"), "a") as f:
        f.write("".join(json.dumps(e) + "\n" for e in entries))


if __name__ == "__main__":
    unittest.main()
