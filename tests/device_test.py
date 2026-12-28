"""Quick checks that need no audio device to be opened: device lookup, settings, and where "Computer" routes.

Not part of `make test`, as it looks at this Mac's devices. Run: .venv/bin/python tests/device_test.py
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dispatch import devices  # noqa: E402
from dispatch.config import Config, DEFAULTS  # noqa: E402
from dispatch.devices import SYSTEM_DEFAULT  # noqa: E402
from dispatch.voice import agent  # noqa: E402
from dispatch.voice.dictation import Commands, wake_phrase  # noqa: E402

SPEAKERPHONE = "EMEET OfficeCore M0 Plus"


class Devices(unittest.TestCase):
    def test_speakerphone_has_separate_input_and_output(self):
        if not any(d.name == SPEAKERPHONE for d in devices.devices()):
            self.skipTest("speakerphone not connected")
        self.assertIsNotNone(devices.find(SPEAKERPHONE, "inputs"))
        self.assertIsNotNone(devices.find(SPEAKERPHONE, "outputs"))
        self.assertNotEqual(devices.find(SPEAKERPHONE, "inputs").id, devices.find(SPEAKERPHONE, "outputs").id)

    def test_missing_device_is_not_found(self):
        self.assertIsNone(devices.find("No Such Microphone", "inputs"))

    def test_system_default_is_not_a_lookup(self):
        self.assertIsNone(devices.find(SYSTEM_DEFAULT, "inputs"))

    def test_resolve_refuses_another_device(self):
        from dispatch.audio import AudioEngine, DeviceMissing
        with tempfile.TemporaryDirectory() as d:
            cfg = Config(os.path.join(d, "c.json"))
            eng = AudioEngine(cfg, lambda *a: None)
            with self.assertRaises(DeviceMissing):
                eng._resolve("No Such Microphone", "max_input_channels")


class Settings(unittest.TestCase):
    def test_defaults_and_merge(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.json")
            cfg = Config(path)
            self.assertEqual(cfg.get()["endpoints"][0]["input"], DEFAULTS["endpoints"][0]["input"])
            first = {**cfg.get()["endpoints"][0], "input": "System default"}
            cfg.update({"endpoints": [first], "tts": {"speed": 1.5}})
            again = Config(path).get()
            self.assertEqual(again["endpoints"][0]["input"], "System default")
            self.assertEqual(again["tts"], {"voice": "bm_george", "speed": 1.5})
            with open(path) as f:
                self.assertEqual(json.load(f)["endpoints"][0]["output"], SPEAKERPHONE)


class Routing(unittest.TestCase):
    """The wake phrase the user says has a stable session name: ~/notes, screen dispatch-notes-0d19e6."""

    def test_computer_goes_to_notes_session(self):
        cmds = Commands([wake_phrase("Computer=agent:~/notes")], "submit")
        found = cmds.match("Computer, list the open pull requests. Submit.")
        self.assertIsNotNone(found)
        action, _, rest = found
        self.assertEqual(action, "agent:~/notes")
        self.assertTrue(agent.is_agent(action))
        path = agent.directory(action)
        self.assertEqual(path, os.path.join(os.path.expanduser("~"), "notes"))
        self.assertEqual(agent.session_name(path), "dispatch-notes-0d19e6")
        self.assertEqual(rest.strip(), "list the open pull requests. Submit.")

    def test_submit_is_recognised(self):
        cmds = Commands([wake_phrase("Computer=agent:~/notes")], "submit")
        self.assertEqual(cmds.parse("list the open pull requests. Submit."), ("submit", "list the open pull requests."))


if __name__ == "__main__":
    unittest.main()
