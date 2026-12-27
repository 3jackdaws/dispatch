"""The iPhone Shortcut (iphone/build_shortcut.py): its three actions, the URL and the token's place. Not signed here."""
import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("build_shortcut", os.path.join(ROOT, "iphone", "build_shortcut.py"))
build_shortcut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_shortcut)


class Workflow(unittest.TestCase):
    def setUp(self):
        self.wf = build_shortcut.workflow("https://notes.example/", "tok-123")
        self.actions = self.wf["WFWorkflowActions"]

    def test_record_then_post_then_show(self):
        self.assertEqual([a["WFWorkflowActionIdentifier"] for a in self.actions],
                         ["is.workflow.actions.recordaudio", "is.workflow.actions.downloadurl",
                          "is.workflow.actions.showresult"])
        rec = self.actions[0]["WFWorkflowActionParameters"]
        self.assertEqual((rec["WFRecordingStart"], rec["WFRecordingEnd"]), ("Immediately", "On Tap"))

    def test_the_recording_is_the_body_and_the_token_a_bearer_header_not_in_the_url(self):
        rec, get = (a["WFWorkflowActionParameters"] for a in self.actions[:2])
        self.assertEqual(get["WFURL"], "https://notes.example/api/voice/shortcut")
        self.assertNotIn("tok-123", get["WFURL"])
        self.assertEqual((get["WFHTTPMethod"], get["WFHTTPBodyType"]), ("POST", "File"))
        self.assertEqual(get["WFRequestVariable"]["Value"]["OutputUUID"], rec["UUID"])
        (item,) = get["WFHTTPHeaders"]["Value"]["WFDictionaryFieldValueItems"]
        self.assertEqual((item["WFKey"]["Value"]["string"], item["WFValue"]["Value"]["string"]),
                         ("Authorization", "Bearer tok-123"))

    def test_the_result_shown_is_the_reply(self):
        get = self.actions[1]["WFWorkflowActionParameters"]
        text = self.actions[2]["WFWorkflowActionParameters"]["Text"]["Value"]
        self.assertEqual(text["attachmentsByRange"]["{0, 1}"]["OutputUUID"], get["UUID"])


if __name__ == "__main__":
    unittest.main()
