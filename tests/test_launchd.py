"""The LaunchAgent (launchd/): filled in for whoever installs them, wherever the repo is."""
import importlib.util
import plistlib
import tempfile
import unittest
from pathlib import Path

from dispatch import supervisor

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("install", ROOT / "launchd" / "install.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
LABELS = sorted(p.stem for p in (ROOT / "launchd").glob("*.plist"))


class Plists(unittest.TestCase):
    def test_no_folder_of_anyones_is_in_the_templates(self):
        self.assertEqual(LABELS, ["local.dispatch-ui"], "the app is the only one: the rest are its children")
        for label in LABELS:
            self.assertNotIn("/Users/", (ROOT / "launchd" / f"{label}.plist").read_text())

    def test_another_home_and_a_checkout_with_awkward_characters(self):
        with tempfile.TemporaryDirectory() as d:
            home, checkout = Path(d) / "Jo & Al", "/Volumes/My <Code> & more/dis|patch\\1"
            installer.install(LABELS, home, checkout)  # plutil checks each
            agents = home / "Library/LaunchAgents"
            self.assertEqual(sorted(p.name for p in agents.iterdir()), sorted(f"{label}.plist" for label in LABELS))
            for label in LABELS:
                p = plistlib.loads((agents / f"{label}.plist").read_bytes())
                self.assertEqual(p["Label"], label)
                self.assertEqual(p["WorkingDirectory"], checkout)
                self.assertEqual(p["ProgramArguments"][0], f"{home}/Applications/Dispatch.app/Contents/MacOS/Dispatch")
                self.assertEqual(p["KeepAlive"], {"SuccessfulExit": False}, "again after a crash, not after a quit")
                self.assertGreater(p["ExitTimeOut"], supervisor.GRACE_SEC + 2, "time to stop its children")
                self.assertTrue(p["StandardErrorPath"].startswith(f"{home}/Library/Logs/"))
                self.assertNotIn("@", str(p))


class Retired(unittest.TestCase):
    def test_the_former_plists_are_put_away_and_what_they_set_is_told(self):
        with tempfile.TemporaryDirectory() as d:
            agents = Path(d) / "Library/LaunchAgents"
            agents.mkdir(parents=True)
            for label, env in (("local.dispatch", {"PATH": "x"}), ("local.dispatch-notes", {"PATH": "x", "DISPATCH_NOTES_TLS_KEY": "k"}),
                               ("local.dispatch-ui", {}), ("other.app", {})):
                (agents / f"{label}.plist").write_bytes(plistlib.dumps({"Label": label, "EnvironmentVariables": env}))
            said = "\n".join(installer.retire(d))
            self.assertEqual(sorted(p.name for p in agents.iterdir()), ["local.dispatch-ui.plist", "other.app.plist"])
            self.assertEqual(sorted(p.name for p in (Path(d) / ".config/dispatch/old-launchagents").iterdir()),
                             ["local.dispatch-notes.plist", "local.dispatch.plist"])
            self.assertIn("DISPATCH_NOTES_TLS_KEY", said)
            self.assertEqual(installer.retire(d), [])


if __name__ == "__main__":
    unittest.main()
