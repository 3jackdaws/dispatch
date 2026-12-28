"""The Mac's own tabs (dispatch/notes_viewer/static/desk.js), run in node: the Status tab's headline from the counts of
the checks (warnings are not "All systems running"), and the service each check is shown under, a group it doesn't know
going under Other with the group's name on each check. Skipped when node isn't installed.

Run with `make test`.
"""
import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DESK = os.path.join(ROOT, "dispatch", "notes_viewer", "static", "desk.js")
NODE = shutil.which("node")

SCRIPT = r"""
global.window = {}
require(process.argv[1])
const d = window.deskView
const head = c => d.statusHeadline({ ok: 0, warn: 0, down: 0, ...c })
const of = (group, name) => d.serviceOf(group, { name })
console.log(JSON.stringify({
  heads: [head({ ok: 9 }), head({ ok: 9, warn: 1 }), head({ ok: 9, warn: 3 }), head({ ok: 9, warn: 2, down: 1 }), head({ down: 2 })],
  of: [of("Service", "Endpoint Office"), of("Service", "Kokoro (speech)"), of("Service", "Version"),
       of("Launch agents", "local.dispatch"), of("Launch agents", "local.dispatch-notes"), of("Logs", "Service log, last hour"),
       of("Notes viewer", "On this Mac (port 8890)"), of("Home Assistant", "http://homeassistant.local:8123"),
       of("GPU", "Metal memory"), of("Backups", "Backups")],
}))
"""


@unittest.skipUnless(NODE, "node is not installed")
class DeskStatus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", SCRIPT, DESK], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def test_the_headline_says_what_is_down_then_what_warns(self):
        self.assertEqual(self.out["heads"], ["All systems running", "Running, with 1 warning", "Running, with 3 warnings",
                                             "1 check is down", "2 checks are down"])

    def test_each_check_is_under_its_service(self):
        self.assertEqual(self.out["of"][:8], [
            ["Audio endpoints", "Office"], ["Speech in and out", "Kokoro (speech)"], ["Dispatch", "Version"],
            ["Dispatch", "local.dispatch"], ["Notes viewer", "local.dispatch-notes"], ["Dispatch", "Service log, last hour"],
            ["Notes viewer", "On this Mac (port 8890)"], ["Home control", "http://homeassistant.local:8123"]])

    def test_a_group_it_does_not_know_goes_under_other_with_its_name(self):
        self.assertEqual(self.out["of"][8:], [["Other", "GPU · Metal memory"], ["Other", "Backups"]])


if __name__ == "__main__":
    unittest.main()
