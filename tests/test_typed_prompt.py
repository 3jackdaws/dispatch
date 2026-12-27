"""A prompt typed on a web endpoint's page (the phone app's text box): sent to the endpoint's hold-to-talk agent as a
spoken one would be, only where the endpoint may send, and recorded as typed. No agent runs (they are fakes); run with
`make test`.
"""
import os
import tempfile
import unittest
from types import SimpleNamespace

from fastapi.testclient import TestClient

from dispatch import endpoints, service, transcripts
from dispatch.web import create_app

from test_schedule import fake_service


def phone_service(**phone):
    """fake_service with a phone (a web endpoint) whose hold-to-talk agent runs in a folder of its own."""
    svc = fake_service()
    folder = tempfile.mkdtemp(prefix="typed-notes-")
    ep = endpoints.new("Phone", "", "", phone.pop("preset", "private"), id="phone", kind="web")
    svc.config.update({"endpoints": svc.config.get()["endpoints"] + [
        {**ep, "talk_action": f"agent:{folder}", **phone}]})
    svc.history = transcripts.History(path=tempfile.mkdtemp(prefix="typed-history-"))
    svc.transcripts = {}
    return svc, folder


class TypedPrompt(unittest.TestCase):
    def test_it_goes_to_the_talk_agent_tagged_and_the_reply_comes_back_to_the_phone(self):
        svc, folder = phone_service()
        out = svc.typed_prompt("phone", "  what's on   my list ", expect=folder)
        self.assertEqual(svc.agent_targets.sent, [(folder, ("send", "[from Phone] what's on my list"))])
        self.assertEqual(svc.asked[0], "phone", "the spoken reply goes to the phone, as for a voice prompt")
        self.assertEqual((out["allowed"], out["directory"], out["session"]), (True, folder, None))
        [row] = svc.history.query("phone")["transcripts"]
        self.assertEqual((row["typed"], row["text"], row["outcome"], row["action"]),
                         (True, "what's on my list", "sent", f"agent:{folder}"))
        self.assertIn({"event": "history", "endpoint": "phone", "check": None}, [ev for _, ev in svc.published])

    def test_the_session_is_the_agents_current_one(self):
        svc, folder = phone_service()
        svc.transcripts[folder] = SimpleNamespace(session="abc-123")
        self.assertEqual(svc.typed_info("phone", folder)["session"], "abc-123")

    def test_refused_where_a_spoken_prompt_would_be(self):
        cases = {"muted": (dict(enabled=False), PermissionError),
                 "no agent permission": (dict(preset="public"), PermissionError),
                 "talk target not an agent": (dict(talk_action="home"), PermissionError)}
        for name, (over, error) in cases.items():
            with self.subTest(name):
                svc, folder = phone_service(**over)
                with self.assertRaises(error):
                    svc.typed_prompt("phone", "hello", expect=folder)
                self.assertEqual(svc.agent_targets.sent, [])
                self.assertFalse(svc.typed_info("phone", folder)["allowed"])

    def test_only_a_web_endpoint_and_only_the_expected_folder(self):
        svc, folder = phone_service()
        for eid in ("office", "nobody"):
            with self.subTest(eid), self.assertRaises(LookupError):
                svc.typed_prompt(eid, "hello")
        with self.assertRaises(PermissionError):
            svc.typed_prompt("phone", "hello", expect=tempfile.mkdtemp())
        self.assertEqual(svc.agent_targets.sent, [])

    def test_empty_or_too_long(self):
        svc, folder = phone_service()
        for text in ("", "   \n ", "x" * (service.TYPED_MAX + 1)):
            with self.subTest(len(text)), self.assertRaises(ValueError):
                svc.typed_prompt("phone", text, expect=folder)
        svc.typed_prompt("phone", "x" * service.TYPED_MAX, expect=folder)
        self.assertEqual(len(svc.agent_targets.sent), 1)


class Api(unittest.TestCase):
    def setUp(self):
        self.svc, self.folder = phone_service()
        self.client = TestClient(create_app(self.svc))

    def test_info_and_send(self):
        r = self.client.get("/v1/web/phone/prompt", params={"expect": self.folder})
        self.assertEqual((r.status_code, r.json()["allowed"]), (200, True))
        r = self.client.post("/v1/web/phone/prompt", json={"text": "hello", "expect": self.folder})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["sent"])
        self.assertEqual(len(self.svc.agent_targets.sent), 1)

    def test_errors(self):
        post = lambda eid, body: self.client.post(f"/v1/web/{eid}/prompt", json=body).status_code  # noqa: E731
        self.assertEqual(post("nobody", {"text": "hi"}), 404)
        self.assertEqual(post("office", {"text": "hi"}), 404)
        self.assertEqual(post("phone", {"text": "hi", "expect": "/somewhere/else"}), 403)
        self.assertEqual(post("phone", {"text": " "}), 400)
        self.assertEqual(post("phone", {"words": "hi"}), 400)
        self.assertEqual(post("phone", ["hi"]), 400)
        self.svc.config.update({"endpoints": [{**e, "enabled": e["id"] != "phone" and e["enabled"]}
                                              for e in self.svc.config.get()["endpoints"]]})
        self.assertEqual(post("phone", {"text": "hi"}), 403)
        self.assertEqual(self.svc.agent_targets.sent, [])


class Grouping(unittest.TestCase):
    def test_a_typed_prompt_is_a_group_of_its_own(self):
        rows = [{"endpoint": "phone", "ts": 100.0, "outcome": "heard", "text": "Computer", "wake": "Computer"},
                {"endpoint": "phone", "ts": 101.0, "outcome": "sent", "text": "hello", "typed": True}]
        self.assertEqual([[p["text"] for p in g["parts"]] for g in transcripts.group(rows)], [["Computer"], ["hello"]])


if __name__ == "__main__":
    unittest.main()
