"""The agents of Settings (dispatch/agent_list.py) and what their Claude Code sessions start with (dispatch/claude_options.py): which
session an action goes to, adding, changing and removing agents, the model, effort and prompt cache claude gets, the transcripts of
two sessions in one folder, and the checks. No Claude Code or screen runs. Run with `make test`.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

from dispatch import agent_list as al, asks, claude_options as co, config, endpoints, hold_key, work
from dispatch.voice import agent, claude_info, launch
from dispatch.voice.targets import AgentRegistry, AppTarget
from dispatch.web import create_app

from test_agent_panel import panel_service
from test_typed_prompt import phone_service

MODELS = {"models": [{"value": "sonnet", "name": "Sonnet", "about": "", "efforts": ["low", "high"]},
                     {"value": "haiku", "name": "Haiku", "about": "", "efforts": []}],
          "default": {"value": "default", "name": "Opus 5.5", "about": "", "efforts": list(co.EFFORTS)}}
A, B, C, D = (f"{n}{n}{n}{n}{n}{n}{n}{n}-0000-0000-0000-000000000000" for n in "abcd")


def settings(phrases, agents=(), **eps):
    """The whole settings, with these {phrase: action}, agents, and an endpoint for each of eps (what is its own)."""
    return {"voice": {"wake_phrases": [{"phrase": p, "action": a} for p, a in phrases.items()]}, "agents": {"list": list(agents), "default": ""},
            "endpoints": [endpoints.normalise({**endpoints.new(n, "", "", "private"), **own}) for n, own in (eps or {"office": {}}).items()]}


class Folder(unittest.TestCase):
    """A folder of its own for the state, never the user's."""

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="claude-options-"))
        self.notes = os.path.join(self.dir, "notes")
        os.makedirs(self.notes)
        self.enterContext(mock.patch.object(co, "ROOT", os.path.join(self.dir, "sessions")))
        self.haiku = {"id": "haiku", "name": "Haiku", "folder": self.notes, "model": "haiku", "cache": "1h"}


class Text(unittest.TestCase):
    def test_options_are_read_from_the_end_and_written_in_one_order(self):
        self.assertEqual(co.split("agent:~/my notes [cache=1h model=opus[1m]]"), ("agent:~/my notes", {"cache": "1h", "model": "opus[1m]"}))
        self.assertEqual(co.join("agent:~/n", {"cache": "1h", "model": "sonnet", "effort": ""}), "agent:~/n [model=sonnet cache=1h]")

    def test_other_text_stays_as_it_is(self):
        for text in ("type", "agent:~/notes", "agent:~/notes ", "claude:/x [draft]", "agent:~/x [speed=3]", "agent:~/x[model=y]", "", None):
            self.assertEqual(co.split(text), (text, {}))

    def test_a_folder_with_options_is_found_like_the_folder(self):
        home = os.path.expanduser("~")
        self.assertEqual(launch.in_home("notes [model=haiku]"), f"{home}/notes [model=haiku]")
        self.assertEqual(launch.in_home("~ [model=haiku]"), f"{home} [model=haiku]")
        self.assertEqual(launch.directory("claude:~/code [model=haiku]"), f"{home}/code")
        self.assertEqual(agent.directory("agent:~/code [model=haiku]"), f"{home}/code [model=haiku]")


class Which(Folder):
    """Which session an action goes to, and what it starts with."""

    def go(self, cfg, n=0):
        return {w["phrase"]: w["action"] for w in al.phrases_for(cfg, cfg["endpoints"][n])}

    def test_with_no_agents_defined_everything_is_as_written(self):
        phrases = {"Input": "type", "Computer": f"agent:{self.notes}", "Code": "claude:~", "House": "home"}
        cfg = settings(phrases)
        self.assertEqual(self.go(cfg), phrases)
        self.assertEqual(al.for_place(cfg, self.notes), {})
        self.assertEqual([(r["name"], r["folder"], r["found"]) for r in al.rows(cfg)], [("notes", self.notes, True)])

    def test_two_agents_in_one_folder_are_two_sessions(self):
        cfg = settings({"Computer": f"agent:{self.notes}", "Fast": "agent:@haiku", "Window": "claude:@haiku"}, [self.haiku])
        go = self.go(cfg)
        other = f"{self.notes} [agent=haiku]"
        self.assertEqual(go, {"Computer": f"agent:{self.notes}", "Fast": f"agent:{other}", "Window": f"claude:{self.notes} [model=haiku cache=1h]"})
        self.assertNotEqual(agent.session_name(other), agent.session_name(self.notes))
        self.assertEqual((al.for_place(cfg, self.notes), al.for_place(cfg, other)), ({}, {"model": "haiku", "cache": "1h"}))

    def test_the_agent_with_the_folders_session(self):
        cfg = settings({"Computer": f"agent:{self.notes}", "Named": "agent:@haiku"}, [{**self.haiku, "main": True}])
        self.assertEqual(self.go(cfg), dict.fromkeys(("Computer", "Named"), f"agent:{self.notes}"))
        self.assertEqual(al.for_place(cfg, self.notes), {"model": "haiku", "cache": "1h"})
        self.assertEqual([r["id"] for r in al.rows(cfg)], ["haiku"])  # the folder isn't listed beside it

    def test_an_endpoint_picks_its_agent(self):
        phrases = {"Computer": f"agent:{self.notes}", "Code": "claude:~", "Input": "type", "Own": f"agent:{self.notes}"}
        cfg = settings(phrases, [self.haiku], office={}, kitchen={"agent": "agent:@haiku", "wake_phrases": [
            "Computer", "Code", "Input", {"phrase": "Own", "action": f"agent:{self.notes}"}]}, gone={"agent": "agent:@gone"})
        other = f"agent:{self.notes} [agent=haiku]"
        self.assertEqual(self.go(cfg, 0), phrases)
        self.assertEqual(self.go(cfg, 1), {**phrases, "Computer": other})  # not a new window, nor a phrase with its own there
        self.assertEqual(self.go(cfg, 2), phrases)
        self.assertEqual(hold_key.target(cfg, cfg["endpoints"][1]), other)

    def test_the_default_agent(self):
        cfg = settings({"Computer": f"agent:{self.notes}", "Any": "agent:@"}, [self.haiku])
        self.assertEqual(self.go(cfg)["Any"], f"agent:{self.notes}")
        cfg["agents"]["default"] = "agent:@haiku"
        self.assertEqual(self.go(cfg)["Any"], f"agent:{self.notes} [agent=haiku]")
        self.assertIsNone(al.default(settings({"Input": "type"})))

    def test_a_phones_hold_to_talk(self):
        cfg = settings({"Computer": f"agent:{self.notes}"}, [self.haiku])
        for over, want in (({}, f"agent:{self.notes}"), ({"agent": "agent:@haiku"}, f"agent:{self.notes} [agent=haiku]"),
                           ({"agent": "agent:@haiku", "talk_action": "home"}, "home"), ({"talk_action": "agent:@haiku"}, f"agent:{self.notes} [agent=haiku]")):
            phone = endpoints.normalise({**endpoints.new("Phone", "", "", "private", kind="web"), **over})
            self.assertEqual(al.talk_target(cfg, phone), want)

    def test_hold_to_talk_keeps_an_agent_by_its_name(self):
        cfg = settings({"Fast": "agent:@haiku"}, [self.haiku])
        cfg["endpoints"][0]["hold_key"]["action"] = al.written(hold_key.actions(cfg, cfg["endpoints"][0])[1])
        self.assertEqual(cfg["endpoints"][0]["hold_key"]["action"], "agent:@haiku")
        self.assertEqual(hold_key.target(cfg, cfg["endpoints"][0]), f"agent:{self.notes} [agent=haiku]")

    def test_the_saved_settings_are_read_for_the_workers_supervisor(self):
        path = os.path.join(self.dir, "config.json")
        with open(path, "w") as f:
            json.dump({"agents": {"list": [self.haiku]}}, f)
        with mock.patch.object(config, "PATH", path):
            self.assertEqual(al.saved(f"{self.notes} [agent=haiku]"), {"model": "haiku", "cache": "1h"})
            self.assertEqual(al.saved(self.notes), {})
        with mock.patch.object(config, "PATH", path + ".none"):
            self.assertEqual(al.saved(self.notes), {})

    def test_a_list_spoilt_by_hand(self):
        for wrong in (None, [], {"list": "x"}, {"list": [None, {"id": 1}, {"id": "a", "name": "A"}], "default": 3}):
            cfg = {**settings({"Computer": f"agent:{self.notes}"}), "agents": wrong}
            if wrong != {"list": "x"}:
                self.assertEqual([r["name"] for r in al.rows(cfg)], ["notes"])


class Changing(Folder):
    """Adding, changing and removing agents."""

    def setUp(self):
        super().setUp()
        self.cfg = settings({"Computer": f"agent:{self.notes}"})

    def change(self, aid=None, **body):
        self.cfg["agents"], row = al.change(self.cfg, aid, body, MODELS)
        return row

    def refused(self, what, *args, **body):
        with self.assertRaises(ValueError) as e:
            what(*args, **body)
        return str(e.exception)

    def test_an_agent_beside_the_one_of_the_wake_phrase(self):
        row = self.change(name="  Deep  Thought ", folder=self.notes, model="sonnet", effort="high", cache="1h")
        self.assertEqual((row["id"], row["name"], row["main"]), ("deep-thought", "Deep Thought", False))
        got = al.info(self.cfg)
        self.assertEqual([(a["name"], a["default"], a["used"], a["target"]) for a in got["agents"]], [
            ("notes", True, ["“Computer”"], f"agent:{self.notes}"), ("Deep Thought", False, [], "agent:@deep-thought")])
        self.assertEqual(got["targets"], {f"agent:{self.notes}": got["agents"][0]["id"]})
        self.assertEqual(self.cfg["agents"]["default"], f"agent:{self.notes}")  # it stays the default
        self.assertEqual(self.change(name="deep thought!", folder=self.dir)["id"], "deep-thought-2")

    def test_the_wake_phrases_agent_is_written_when_it_is_edited(self):
        found = al.rows(self.cfg)[0]
        row = self.change(found["id"], model="haiku")
        self.assertEqual((row["id"], row["main"], al.for_place(self.cfg, self.notes)), ("notes", True, {"model": "haiku"}))
        self.assertEqual(self.cfg["voice"]["wake_phrases"], [{"phrase": "Computer", "action": f"agent:{self.notes}"}])
        self.assertEqual([(a["name"], a["default"], a["used"]) for a in al.info(self.cfg)["agents"]], [("notes", True, ["“Computer”"])])
        self.assertEqual(self.change("notes", name="Assistant")["id"], "notes")  # a new name is the same agent

    def test_the_default(self):
        self.change(name="Deep", folder=self.notes)
        self.change("deep", default=True)
        self.assertEqual([a["default"] for a in al.info(self.cfg)["agents"]], [False, True])
        self.assertEqual(self.refused(al.remove, self.cfg, "deep"), "Deep is the default agent: make another one the default first")

    def test_the_first_agent_of_a_folder_has_its_session(self):
        cfg = self.cfg = settings({"Input": "type"})
        self.assertTrue(self.change(name="A", folder=self.notes)["main"])
        self.assertFalse(self.change(name="B", folder=self.notes)["main"])
        self.assertTrue(self.change("b", folder=self.dir)["main"])
        self.assertEqual(al.default(cfg)["id"], "a")

    def test_what_is_refused_and_how_it_is_said(self):
        self.change(name="Deep", folder=self.notes)
        for body, want in (({"name": " "}, "the agent needs a name"), ({"name": "Notes"}, "another agent is called Notes"),
                           ({"name": "x" * 41}, "an agent's name has at most 40 characters"), ({"folder": ""}, "the agent needs a folder to work in"),
                           ({"folder": "/no/such"}, "there is no folder /no/such: create it first"), ({"agent": "x"}, "an agent has a name, folder, model, effort and cache"),
                           ({"model": "sonnet", "effort": "max"}, "Sonnet has no max effort: choose low or high"), ({"model": 5}, "the model, effort and cache are text")):
            with self.subTest(body):
                self.assertEqual(self.refused(self.change, "deep", **body), want)
        with self.assertRaises(LookupError):
            self.change("gone", name="x")
        found = al.rows(self.cfg)[0]["id"]
        self.assertIn("“Computer” goes to the folder", self.refused(self.change, found, folder=self.dir))

    def test_one_in_use_is_not_removed(self):
        self.change(name="Deep", folder=self.notes)
        self.cfg["voice"]["wake_phrases"].append({"phrase": "Think", "action": "claude:@deep"})
        self.cfg["endpoints"][0].update(agent="agent:@deep", hold_key={"enabled": True, "keys": [], "action": "agent:@deep"})
        want = "Deep is in use: “Think”, office, hold to talk on office and 1 more. Choose another agent there first"
        self.assertEqual(self.refused(al.remove, self.cfg, "deep", [{"id": "s1", "label": "news", "target": "agent:@deep"}]), want)
        self.cfg["voice"]["wake_phrases"].pop()
        self.cfg["endpoints"][0].update(agent="", hold_key=None)
        self.cfg["agents"] = al.remove(self.cfg, "deep")
        self.assertEqual([r["name"] for r in al.rows(self.cfg)], ["notes"])
        self.assertIn("is in use: “Computer”", self.refused(al.remove, self.cfg, al.rows(self.cfg)[0]["id"]))


class Starting(Folder):
    """What claude gets."""

    def make(self, place, options=None, **more):
        self.ran = []
        self.up, self.text, self.state = False, "", "idle"

        def run(cmd, **_):
            self.ran.append(cmd)
            if "-dmS" in cmd:
                self.up = True
            if "quit" in cmd:
                self.up = False
            name = cmd[cmd.index("-ls") + 1] if "-ls" in cmd else ""
            return SimpleNamespace(stdout=f"\t49.{name}\t(Detached)\n" if name and self.up else "")
        a = agent.Agent(place, run=run, sleep=lambda s: None, screen="screen", claude="claude", stamps=self.dir, asks=self.dir,
                        options=options, **more)
        a.screen_text, a.status = lambda: self.text, lambda: self.state
        return a

    def started(self):
        return next(c for c in reversed(self.ran) if "-dmS" in c)[2:]

    def test_with_nothing_set_the_command_is_as_before(self):
        a = self.make(self.notes)
        a.start()
        self.assertEqual(self.started(), [a.name, "claude", *agent.COMMAND[1:], *asks.claude_args(a.name)])
        self.assertEqual(json.loads(self.started()[-1]).keys(), {"hooks"})
        self.assertEqual(sorted(os.listdir(self.dir)), ["notes"])  # and nothing is kept
        self.assertEqual(launch.command_line({}), "claude")

    def test_the_model_the_effort_and_the_cache(self):
        a = self.make(self.notes, lambda place: {"model": "sonnet", "effort": "high", "cache": "1h"})
        a.start()
        cmd = self.started()
        self.assertEqual(cmd[len(agent.COMMAND) + 1:-2], ["--model", "sonnet", "--effort", "high"])
        self.assertEqual(cmd.count("--settings"), 1)  # claude takes it once
        got = json.loads(cmd[-1])
        self.assertEqual((got["promptCacheTtl"], list(got["hooks"])), ("1h", ["PermissionRequest"]))
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "auto")

    def test_a_new_window_gets_them_too(self):
        self.assertEqual(launch.command_line({"model": "opus[1m]", "cache": "5m"}),
                         """claude --model 'opus[1m]' --settings '{"promptCacheTtl": "5m"}'""")
        opened = []
        target = AppTarget(lambda ev: None, "com.apple.Terminal")
        target.launch = SimpleNamespace(is_launch=launch.is_launch, directory=launch.directory, open_session=lambda *a: opened.append(a))
        target.aim(f"claude:{self.notes} [model=sonnet]")
        target.aim(f"claude:{self.notes}")
        self.assertEqual(opened, [(self.notes, "com.apple.Terminal", {"model": "sonnet"}), (self.notes, "com.apple.Terminal")])
        self.assertIn("claude --model sonnet", launch.applescript("com.apple.Terminal", "/x", {"model": "sonnet"}))

    def test_a_session_of_its_own_runs_in_the_folder_and_keeps_its_ids(self):
        place = f"{self.notes} [agent=haiku]"
        a = self.make(place, lambda place: {})
        a.start()
        self.assertEqual((a.path, a.place, co.place_of(a.name)), (self.notes, place, place))
        self.assertLess(len(agent.session_name(f"/x/{'long' * 20} [agent={'long' * 20}]")), 60)
        command = json.loads(self.started()[-1])["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        out = subprocess.run(command.replace("/usr/bin/python3", sys.executable), shell=True, capture_output=True, text=True,
                             input=json.dumps({"session_id": A, "source": "clear"}))
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "", ""))
        self.assertEqual((co.sessions(a.name), co.sessions()), ([A], [A]))

    def test_the_hook_never_fails(self):
        for text in ("", "[]", '{"session_id": "../../x"}', '{"session_id": null}'):
            self.assertEqual(co.started("dispatch-x", co.ROOT, io.StringIO(text)), 0)
        self.assertEqual(co.sessions(), [])

    def test_a_changed_setting_starts_the_session_anew_after_the_pause(self):
        now = {}
        a = self.make(self.notes, lambda place: dict(now))
        a.holding = lambda: False
        typed = []
        a.type = lambda text, before_enter=None: typed.append(text) or True
        for change, state, footer, want in (({}, "idle", "", "cleared"), ({"model": "haiku"}, "busy", "", "cleared"),
                                            ({"model": "haiku"}, "idle", "⏵⏵ auto mode on · 1 shell", "cleared"),
                                            ({"model": "haiku"}, "idle", "", "anew"), ({"model": "haiku"}, "idle", "", "cleared"),
                                            ({}, "idle", "", "anew")):
            with self.subTest(change=change, state=state, footer=footer):
                if not self.up:
                    a.start()
                now.clear()
                now.update(change)
                self.state, self.text = state, footer
                a.send("one")
                os.utime(a.stamp, (1, 1))  # a long pause
                del typed[:], self.ran[:]
                a.send("two")
                anew = any("-dmS" in c for c in self.ran)
                self.assertEqual((typed, anew), ((["/clear", "two"], False) if want == "cleared" else (["two"], True)))

    def test_a_change_waits_while_the_conversation_goes_on(self):
        now = {}
        a = self.make(self.notes, lambda place: dict(now))
        a.holding, a.type = lambda: False, lambda text, before_enter=None: True
        a.send("one")
        now["model"] = "haiku"
        del self.ran[:]
        a.send("two")
        self.assertFalse(any("-dmS" in c or "quit" in c for c in self.ran))

    def test_two_places_of_a_folder_have_a_target_each(self):
        registry = AgentRegistry(lambda place: {"model": "x"})
        one, other = (registry.get(p, 60, print).agent for p in (self.notes, f"{self.notes} [agent=haiku]"))
        self.assertNotEqual((one.name, one.stamp), (other.name, other.stamp))
        self.assertEqual((one.path, one.options("")), (other.path, {"model": "x"}))


class Transcripts(Folder):
    def test_each_session_of_a_folder_has_its_own(self):
        projects = os.path.join(self.dir, "projects")
        folder = agent.transcript_dirs(self.notes, projects)[0]
        os.makedirs(folder)
        for n, sid in enumerate((A, B, C)):
            with open(os.path.join(folder, f"{sid}.jsonl"), "w") as f:
                f.write(json.dumps({"type": "user", "timestamp": f"2026-12-29T10:0{n}:00Z", "message": {"role": "user", "content": sid[0]}}) + "\n")
        place = f"{self.notes} [agent=haiku]"
        name = agent.session_name(place)
        for n, sid in enumerate((B, C, D)):  # D: after a /clear, nothing said yet
            co.started(name, co.ROOT, io.StringIO(json.dumps({"session_id": sid})))
            os.utime(os.path.join(co.ROOT, name, sid), (n, n))
        got = {p: agent.Transcript(p, projects) for p in (self.notes, place, f"{self.notes} [agent=opus]")}
        for t in got.values():
            t.poll()
        self.assertEqual([t.session for t in got.values()], [A, C, None])


class Workers(Folder):
    def start(self, environ, **more):
        w = work.Workers(store=work.Store(os.path.join(self.dir, "workers")), spawn=lambda *a: None, environ=environ)
        return w.start("Look", self.notes, **more)["report_to"]

    def test_a_worker_reports_to_the_session_that_started_it(self):
        place = f"{self.notes} [agent=haiku]"
        name = agent.session_name(place)
        co.keep(name, place)
        self.assertEqual(self.start({"STY": f"123.{name}"}), place)
        self.assertEqual(self.start({"STY": f"123.{name}"}, report_to="~/notes"), os.path.expanduser("~/notes"))
        for environ in ({}, {"STY": "1.other"}, {"STY": f"1.{agent.session_name(self.notes)}"}):
            self.assertEqual(self.start(environ), work.in_home(work.places.folder()))

    def test_only_that_sessions_workers_are_its(self):
        self.assertTrue(work.same_dir(f"{self.notes} [agent=haiku]", f"{self.notes}/ [agent=haiku]"))
        self.assertFalse(work.same_dir(f"{self.notes} [agent=haiku]", self.notes))

    def test_slash_work_runs_in_the_folder(self):
        ran = []

        def run(cmd, **_):
            ran.append(cmd)
            return SimpleNamespace(stdout="", stderr="no", returncode=1)
        with self.assertRaises(ValueError):
            work.launch("Look", f"{self.notes} [agent=haiku]", run=run)
        self.assertEqual(ran[0][3:7], ["--dir", self.notes, "--report-to", f"{self.notes} [agent=haiku]"])


class FakeAgent:
    """An agent's session for closing it."""
    state, stopped = "idle", 0

    def status(self):
        return self.state

    def stop(self):
        self.stopped += 1


class Service(Folder):
    def setUp(self):
        super().setUp()
        self.svc = panel_service(self.notes)
        self.svc.config.update({"voice": {"wake_phrases": [{"phrase": "Computer", "action": f"agent:{self.notes}"}, {"phrase": "Fast", "action": "agent:@haiku"}]},
                                "agents": {"list": [self.haiku]}})
        self.svc.sync_pipelines = lambda: None
        self.client = TestClient(create_app(self.svc))

    def call(self, method, path, **body):
        r = self.client.request(method, path, **({"json": body} if body else {}))
        return r.status_code, r.json()

    def test_the_agent_page_has_both_sessions(self):
        other = f"{self.notes} [agent=haiku]"
        self.assertEqual(self.svc.agent_places(), [{"directory": self.notes, "name": "notes", "phrase": "Computer"},
                                                   {"directory": other, "name": "Haiku", "phrase": "Fast"}])
        for d in (self.notes, other):
            self.assertEqual(self.svc.desk_prompt(d, "hello")["directory"], d)
        self.assertEqual([d for d, _ in self.svc.agent_targets.sent], [self.notes, other])
        with self.assertRaises(LookupError):
            self.svc.desk_prompt(f"{self.notes} [agent=opus]", "hello")

    def test_an_agent_no_phrase_goes_to_can_be_typed_to(self):
        self.svc.config.update({"voice": {"wake_phrases": [{"phrase": "Input", "action": "type"}]}})
        self.assertEqual([p["phrase"] for p in self.svc.agent_places()], [None])
        self.svc.desk_prompt(f"{self.notes} [agent=haiku]", "hello")

    def test_a_scheduled_request_names_its_agent(self):
        ep = self.svc.primary()
        self.assertEqual(self.svc._prompt_target(ep, "agent"), f"agent:{self.notes}")
        self.assertEqual(self.svc._prompt_target({**ep, "agent": "agent:@haiku"}, "agent"), "agent:@haiku")
        self.assertEqual(self.svc._prompt_target(ep, "agent:@haiku"), "agent:@haiku")
        for wrong in ("agent:@gone", f"agent:{self.dir}/none"):
            with self.assertRaises(ValueError):
                self.svc._prompt_target(ep, wrong)
        self.svc.config.update({"voice": {"wake_phrases": []}})
        self.assertEqual(self.svc._prompt_target(ep, "agent"), "agent:@haiku")  # the default agent

    def test_a_phone_with_another_agent_than_its_page_shows(self):
        svc, folder = phone_service()
        svc.config.update({"agents": {"list": [{**self.haiku, "folder": folder}]}, "voice": {"wake_phrases": [{"phrase": "Computer", "action": f"agent:{folder}"}]},
                           "endpoints": [{**e, "agent": "agent:@haiku"} if e["id"] == "phone" else e for e in svc.config.get()["endpoints"]]})
        self.assertEqual(svc.typed_target("phone")[2], f"{folder} [agent=haiku]")
        self.assertEqual(svc.typed_info("phone", folder)["reason"], "Phone's agent is Haiku, not the one shown here")

    def test_the_routes(self):
        status, body = self.call("GET", "/v1/agent-list")
        self.assertEqual((status, [a["name"] for a in body["agents"]]), (200, ["notes", "Haiku"]))
        status, body = self.call("POST", "/v1/agent-list", name="Deep", folder=self.notes, effort="high", default=True)
        self.assertEqual((status, [(a["id"], a["default"]) for a in body["agents"]][1:]), (200, [("haiku", False), ("deep", True)]))
        self.assertEqual(self.call("POST", "/v1/agent-list/deep", effort="huge"),
                         (400, {"error": "there is no effort 'huge': choose low, medium, high, xhigh or max"}))
        self.assertEqual(self.call("POST", "/v1/agent-list/gone", name="x")[0], 404)
        self.assertEqual(self.call("DELETE", "/v1/agent-list/gone"), (404, {"error": "that agent is gone"}))
        self.assertEqual(self.call("DELETE", "/v1/agent-list/haiku"), (409, {"error": "Haiku is in use: “Fast”. Choose another agent there first"}))

    def test_removing_one_closes_its_session_but_not_while_it_works(self):
        fake, asked = FakeAgent(), []
        self.svc._agent_target = lambda d, emit: asked.append(d) or SimpleNamespace(agent=fake)
        self.svc.config.update({"voice": {"wake_phrases": [{"phrase": "Computer", "action": f"agent:{self.notes}"}]}})
        fake.state = "busy"
        self.assertEqual(self.call("DELETE", "/v1/agent-list/haiku"), (409, {"error": "Haiku is working: stop it first, or wait until it is done"}))
        self.assertEqual(len(self.svc.config.get()["agents"]["list"]), 1)
        fake.state = "idle"
        self.assertEqual(self.call("DELETE", "/v1/agent-list/haiku")[0], 200)
        self.assertEqual((asked[-1], fake.stopped, self.svc.config.get()["agents"]["list"]), (f"{self.notes} [agent=haiku]", 1, []))

    def test_the_phrases_and_the_endpoints_take_only_agents_there_are(self):
        self.svc.voice_settings = lambda changes: self.svc.config.update({"voice": changes})["voice"]
        self.assertEqual(self.call("POST", "/v1/voice/settings", voice={"wake_phrases": [{"phrase": "Fast", "action": "claude:@haiku"}]})[0], 200)
        self.assertEqual(self.call("POST", "/v1/voice/settings", voice={"wake_phrases": [{"phrase": "Fast", "action": "agent:@gone"}]}),
                         (400, {"errors": ["wake phrase 'Fast': there is no agent @gone: choose one from Settings, Agents"]}))
        for agent_, want in (("agent:@gone", "the endpoint's agent: there is no agent @gone: choose one from Settings, Agents"),
                             ("home", "an endpoint's agent is one of those in Settings, Agents")):
            self.assertEqual(self.call("POST", "/v1/endpoints/office", agent=agent_), (400, {"errors": [want]}))
        self.svc.endpoints_changed = self.svc.audio.poke = lambda *a: None
        self.assertEqual(self.call("POST", "/v1/endpoints/office", agent="agent:@haiku")[0], 200)
        self.assertEqual(self.svc.endpoint("office")["agent"], "agent:@haiku")


class Checks(unittest.TestCase):
    def test_what_is_refused_and_how_it_is_said(self):
        cases = [({"model": "gpt"}, "there is no model 'gpt': choose sonnet or haiku"),
                 ({"model": "a b"}, "there is no model 'a b': choose sonnet or haiku"),
                 ({"effort": "extreme"}, "there is no effort 'extreme': choose low, medium, high, xhigh or max"),
                 ({"cache": "2h"}, "the prompt cache is kept 5m or 1h, not '2h'"),
                 ({"model": "sonnet", "effort": "xhigh"}, "Sonnet has no extra high effort: choose low or high"),
                 ({"model": "haiku", "effort": "low"}, "Haiku has no effort levels: leave the effort at Claude Code's default"),
                 ({"effort": "max"}, None), ({"model": "claude-opus-4-6", "effort": "max"}, None), ({}, None), ({"model": None, "cache": ""}, None)]
        for options, want in cases:
            with self.subTest(options):
                self.assertEqual(co.problem(options, MODELS), want)
        self.assertIsNone(co.problem({"model": "newest"}))  # Claude Code's list isn't known


class Models(unittest.TestCase):
    ROWS = [{"value": "default", "displayName": "Default (recommended)", "description": "Opus 5.5 · For complex work", "supportsEffort": True,
             "supportedEffortLevels": ["low", "max"]},
            {"value": "haiku", "displayName": "Haiku", "description": "Haiku 5.5", "supportsEffort": False}, {"no": "value"}]

    def models(self, answer, default=""):
        self.now, self.asked = 0, 0

        def ask(directory, *requests):
            self.asked += 1
            if isinstance(answer[0], Exception):
                raise answer[0]
            return [{"models": answer[0]}]
        self.enterContext(mock.patch("dispatch.voice.session_commands.default_model", lambda: default))
        return claude_info.Models(ask, lambda: self.now)

    def test_claude_code_says_the_models_and_their_efforts(self):
        models = self.models([self.ROWS])
        self.assertIsNone(models.known())
        got = models()
        self.assertEqual([(m["value"], m["name"], m["efforts"]) for m in (*got["models"], got["default"])],
                         [("haiku", "Haiku", []), ("default", "Opus 5.5", ["low", "max"])])
        models()
        self.assertEqual((self.asked, models.known()), (1, got))

    def test_the_default_is_the_one_in_the_users_settings(self):
        self.assertEqual(self.models([self.ROWS], "haiku")()["default"]["name"], "Haiku")

    def test_no_answer(self):
        answer = [OSError("no claude")]
        models = self.models(answer)
        with self.assertRaises(OSError):
            models()
        answer[0] = self.ROWS
        got = models()
        answer[0], self.now = OSError("gone"), 10 ** 6
        self.assertEqual(models(), got)  # the last list is kept

    def test_the_route(self):
        client = TestClient(create_app(phone_service()[0]))
        with mock.patch.object(claude_info, "models", lambda: MODELS):
            self.assertEqual(client.get("/v1/claude/models").json(), MODELS)
        with mock.patch.object(claude_info, "models", mock.Mock(side_effect=OSError("no claude"))):
            r = client.get("/v1/claude/models")
        self.assertEqual((r.status_code, r.json()), (503, {"error": "no claude"}))


if __name__ == "__main__":
    unittest.main()
