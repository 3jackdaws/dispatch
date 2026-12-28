"""The LaunchAgents (launchd/): filled in for whoever installs them, wherever the repo is."""
import importlib.util
import plistlib
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("install", ROOT / "launchd" / "install.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
LABELS = sorted(p.stem for p in (ROOT / "launchd").glob("*.plist"))


class Plists(unittest.TestCase):
    def test_no_folder_of_anyones_is_in_the_templates(self):
        self.assertEqual(len(LABELS), 4)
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
                app = label in ("local.dispatch", "local.dispatch-ui")
                self.assertEqual(p["Label"], label)
                self.assertEqual(p["WorkingDirectory"], checkout)
                self.assertEqual(p["ProgramArguments"][0], f"{home}/Applications/Dispatch.app/Contents/MacOS/Dispatch" if app
                                 else f"{checkout}/.venv/bin/python")
                self.assertTrue(p["StandardErrorPath"].startswith(f"{home}/Library/Logs/"))
                self.assertNotIn("@", str(p))


if __name__ == "__main__":
    unittest.main()
