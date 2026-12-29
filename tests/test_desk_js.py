"""The Mac's own tabs (dispatch/notes_viewer/static/desk.js), run in node: the Status tab's headline from the counts of
the checks (warnings are not "All systems running"), and the service each check is shown under, a group it doesn't know
going under Other with the group's name on each check. And the Settings page: every setting is in its group, once, and the
links to the tabs that were there before lead to the right one. Skipped when node isn't installed.

Run with `make test`.
"""
import json
import os
import re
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
  site: [[{ name: "On this Mac (port 8890)", detail: "answering" }, { name: "Public (x)", detail: "switched off" }],
         [{ name: "On this Mac (port 8890)", detail: "answering" }]].map(items => d.notesState([{ name: "Notes viewer", items }])),
  groups: Object.keys(d.GROUPS), sections: Object.keys(d.SECTIONS), markup: d.MARKUP,
  moved: ['voice-input', 'endpoints', 'audio', 'status', 'transcripts', 'constructor', ''].map(d.movedTo),
  of: [of("Service", "Endpoint Office"), of("Service", "Kokoro (speech)"), of("Service", "Version"),
       of("App", "local.dispatch"), of("App", "local.dispatch-notes"), of("Logs", "Service log, last hour"),
       of("Notes viewer", "On this Mac (port 8890)"), of("Home Assistant", "http://homeassistant.local:8123"),
       of("GPU", "Metal memory"), of("Backups", "Backups")],
}))
"""


@unittest.skipUnless(NODE, "node is not installed")
class Desk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", SCRIPT, DESK], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)


class DeskStatus(Desk):
    def test_the_headline_says_what_is_down_then_what_warns(self):
        self.assertEqual(self.out["heads"], ["All systems running", "Running, with 1 warning", "Running, with 3 warnings",
                                             "1 check is down", "2 checks are down"])

    def test_the_notes_sites_state_is_its_public_addresss_if_it_has_one(self):
        self.assertEqual(self.out["site"], ["switched off · port 8890", "answering, with no public address · port 8890"])

    def test_each_check_is_under_its_service(self):
        self.assertEqual(self.out["of"][:8], [
            ["Audio endpoints", "Office"], ["Speech in and out", "Kokoro (speech)"], ["Dispatch", "Version"],
            ["Dispatch", "local.dispatch"], ["Companion site", "local.dispatch-notes"], ["Dispatch", "Service log, last hour"],
            ["Companion site", "On this Mac (port 8890)"], ["Home control", "http://homeassistant.local:8123"]])

    def test_a_group_it_does_not_know_goes_under_other_with_its_name(self):
        self.assertEqual(self.out["of"][8:], [["Other", "GPU · Metal memory"], ["Other", "Backups"]])


# Every setting, by the group it is in. One that is missing here or on the page, or there twice, fails
SETTINGS = {
    "listening": "vEnabled vWakeOn wake addWake vSubmit vAuto vSound vSoundPlay vOnWake",
    "endpoints": "endpoints addEndpoint epName epIn epOut epEcho epTest epEnabled epPerms epPrivate epPublic epPhrases holdKey epSave epDelete",
    "speech": "speechModels tReady ttsVoice ttsSpeed saveTts",
    "voices": "voices vEnrollName vEnrollEp vEnroll vTry vEnrollWake vTryWake vSpkOn vSpkWake vSpkThr vSpkWakeThr vSpkInfo",
    "agents": "vWindow vTerminal hudOn hudHeight vHome homeUrl homeSave",
    "notes": "notesOn notesState notesSite notesFolder agentFilesOn notesSave notesRestart phoneQrShow phoneQr",
}
# What stays on the Status page: live, or done at once
STATUS = "vText vPill vProgress summary tSpeaking tQueued listen mute stop restartAudio restart statusRefresh statusList"


@unittest.skipUnless(NODE, "node is not installed")
class Settings(Desk):
    def pages(self):
        """{group, or tab: its markup}"""
        parts = re.split(r'<section class="desk-page" data-(?:group|tab)="([a-z-]+)">', self.out["markup"])
        return dict(zip(parts[1::2], parts[2::2]))

    def test_every_setting_is_in_its_group_and_nowhere_else(self):
        self.assertEqual(self.out["groups"], list(SETTINGS))
        pages = self.pages()
        for page, ids in {**SETTINGS, "status": STATUS}.items():
            for one in ids.split():
                with self.subTest(page=page, id=one):
                    self.assertEqual(self.out["markup"].count(f'id="{one}"'), 1)
                    self.assertIn(f'id="{one}"', pages[page])

    def test_no_field_or_button_is_missing_from_the_lists_here(self):
        known = " ".join([*SETTINGS.values(), STATUS]).split() + ["epCancel"]
        pages = self.pages()
        for page in [*SETTINGS, "status"]:
            for one in re.findall(r'<(?:input|select|button)\b[^>]*\bid="(\w+)"', pages[page].split('<nav class="set-nav"')[0]):
                self.assertIn(one, known)

    def test_a_name_belongs_to_a_field_that_is_there(self):
        for one in re.findall(r'<label for="(\w+)"', self.out["markup"]):
            self.assertIn(f'id="{one}"', self.out["markup"])

    def test_links_to_the_tabs_from_before_lead_to_their_group(self):
        self.assertEqual(self.out["moved"], ["#/settings/listening", "#/settings/endpoints", "#/settings/endpoints", None, None, None, None])

    def test_links_among_the_pages_lead_somewhere(self):
        links = set(re.findall(r'href="#/([^"]*)"', self.out["markup"]))
        there = {*self.out["sections"], *(f"settings/{g}" for g in SETTINGS)}
        self.assertEqual(links - there, set())
        self.assertEqual({f"settings/{g}" for g in SETTINGS} - links, set())

    def test_the_menu_has_settings_last_and_not_the_tabs_from_before(self):
        with open(os.path.join(os.path.dirname(DESK), "index.html"), encoding="utf-8") as f:
            menu = f.read().split('<nav id="menu"')[1].split("</nav>")[0]
        self.assertEqual(re.findall(r'data-tab="([a-z-]+)"', menu),
                         ["files", "agent", "voice", "schedule", "transcripts", "activity", "status", "settings"])


if __name__ == "__main__":
    unittest.main()
