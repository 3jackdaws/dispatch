"""The iPhone Shortcut (iphone/build_shortcut.py): its actions, the URLs and the token's place. Not signed here."""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("build_shortcut", os.path.join(ROOT, "iphone", "build_shortcut.py"))
build_shortcut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_shortcut)


class Workflow(unittest.TestCase):
    def setUp(self):
        self.wf = build_shortcut.workflow("https://notes.example/", "tok-123")
        self.actions = self.wf["WFWorkflowActions"]

    def test_record_then_post_then_notify_and_open_the_agent_page(self):
        self.assertEqual([a["WFWorkflowActionIdentifier"] for a in self.actions],
                         ["is.workflow.actions.recordaudio", "is.workflow.actions.downloadurl",
                          "is.workflow.actions.notification", "is.workflow.actions.url",
                          "is.workflow.actions.openurl"])
        rec = self.actions[0]["WFWorkflowActionParameters"]
        self.assertEqual((rec["WFRecordingStart"], rec["WFRecordingEnd"]), ("Immediately", "On Tap"))

    def test_the_recording_is_the_body_and_the_token_a_bearer_header_not_in_the_url(self):
        rec, get = (a["WFWorkflowActionParameters"] for a in self.actions[:2])
        self.assertEqual(get["WFURL"], "https://notes.example/api/voice/shortcut?wait=0")  # answers once it's sent
        self.assertNotIn("tok-123", get["WFURL"])
        self.assertEqual((get["WFHTTPMethod"], get["WFHTTPBodyType"]), ("POST", "File"))
        self.assertEqual(get["WFRequestVariable"]["Value"]["OutputUUID"], rec["UUID"])
        (item,) = get["WFHTTPHeaders"]["Value"]["WFDictionaryFieldValueItems"]
        self.assertEqual((item["WFKey"]["Value"]["string"], item["WFValue"]["Value"]["string"]),
                         ("Authorization", "Bearer tok-123"))

    def test_the_notification_says_what_was_sent_and_the_agent_page_opens_without_the_token(self):
        get, note, url, opened = (a["WFWorkflowActionParameters"] for a in self.actions[1:])
        body = note["WFNotificationActionBody"]["Value"]
        self.assertEqual(body["attachmentsByRange"]["{0, 1}"]["OutputUUID"], get["UUID"])
        self.assertEqual(url["WFURLActionURL"], "https://notes.example/#/agent")
        self.assertEqual(opened["WFInput"]["Value"]["OutputUUID"], url["UUID"])

    def test_show_result_waits_for_the_reply_and_shows_it(self):
        actions = build_shortcut.workflow("https://notes.example", "tok-123", show_result=True)["WFWorkflowActions"]
        get, shown = (a["WFWorkflowActionParameters"] for a in actions[1:])
        self.assertEqual([a["WFWorkflowActionIdentifier"] for a in actions][-1], "is.workflow.actions.showresult")
        self.assertEqual(get["WFURL"], "https://notes.example/api/voice/shortcut")
        self.assertEqual(shown["Text"]["Value"]["attachmentsByRange"]["{0, 1}"]["OutputUUID"], get["UUID"])


class Site(unittest.TestCase):
    def run_main(self, args, settings):
        token = Path(tempfile.mkdtemp()) / "token"
        token.write_text("tok-123\n")
        with mock.patch.object(sys, "argv", ["build_shortcut", *args]), mock.patch.object(build_shortcut.auth, "TOKEN_PATH", token), \
                mock.patch.object(build_shortcut.notes_site, "_notes", return_value=settings), \
                mock.patch.object(build_shortcut, "build", side_effect=SystemExit("built")) as build, \
                self.assertRaises(SystemExit) as stop:
            build_shortcut.main()
        return build.call_args and build.call_args.args[0], str(stop.exception)

    def test_the_site_is_the_setting_or_the_argument(self):
        self.assertEqual(self.run_main([], {"site": "https://notes.example.com/"})[0], "https://notes.example.com")
        self.assertEqual(self.run_main(["--site", "https://b.example.com"], {"site": "https://a.example.com"})[0], "https://b.example.com")

    def test_without_a_usable_site_nothing_is_built(self):
        site, said = self.run_main([], {})
        self.assertIsNone(site)
        self.assertIn("isn't set", said)
        self.assertIsNone(self.run_main(["--site", "http://notes.example.com"], {})[0])


if __name__ == "__main__":
    unittest.main()
