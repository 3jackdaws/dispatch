"""The camera page (notes_viewer/ar): what each role may see and do, the guest site's checks, the owner's routes and the panels. Against a
stand-in Home Assistant: no real device is touched."""
import http.client
import http.server
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from dispatch import places
from dispatch.notes_viewer import files, server
from dispatch.notes_viewer.ar import guest, house, mac, page, panels, routes, sources, store
import ar_fakes as fake
from ar_fakes import COLOR, DESK, FRONT, HEAT, LAMP, LOCK, NOTE, OFF, PRINTER, SERVER, SPARE, TV, UNKNOWN, VACUUM

TOKEN = "t" * 32
COOKIE, HEADER = {"Cookie": f"nv_auth={TOKEN}"}, {"X-Notes-Viewer": "1"}


def certificate(folder, name="tags.test", stem="site"):
    cert, key = folder / f"{stem}.pem", folder / f"{stem}.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2", "-subj", f"/CN={name}",
                    "-addext", f"subjectAltName=DNS:{name}", "-keyout", key, "-out", cert], check=True, capture_output=True)
    return cert, key


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store, self.panels, self.house = fake.make(self.dir)
        self.addCleanup(self.house.close)
        notes = (self.dir / "notes").resolve()
        notes.mkdir()
        (notes / "todo.md").write_text("# To do\n- one")
        for p in (mock.patch.object(files, "NOTES_ROOT", notes), mock.patch.object(places, "site_on", lambda *_: True)):
            p.start()
            self.addCleanup(p.stop)

    def item(self, panel, entity):
        return panels.item_key(panel, entity)

    def refused(self, status, *args):
        with self.assertRaises(panels.Refused) as e:
            self.panels.act(*args)
        self.assertEqual(e.exception.status, status)


class Roles(Base):
    def sees(self, role, key):
        try:
            return self.panels.view(role, key)
        except panels.Refused:
            return None

    def test_what_a_guest_sees(self):
        for key in (LOCK, SERVER, NOTE, OFF, SPARE, UNKNOWN, "p:lamp", "", None, "../x"):
            self.assertIsNone(self.sees("guest", key), key)
        for key in (LAMP, DESK, HEAT, VACUUM, PRINTER):
            self.assertIsNotNone(self.sees("guest", key), key)

    def test_what_the_owner_sees(self):
        for key in (LAMP, LOCK, SERVER, NOTE, PRINTER):
            self.assertIsNotNone(self.sees("owner", key), key)
        self.assertIsNone(self.sees("owner", "p:door"))
        self.assertIsNone(self.sees("owner", OFF))
        self.assertIsNone(self.sees("someone", LAMP))

    def test_a_guests_view_has_no_entity_ids_or_private_names(self):
        seen = json.dumps([self.sees("guest", k) for k in (LAMP, DESK, HEAT, VACUUM, PRINTER, TV)])
        for secret in ("media_player.", "Private TV", "Secret input", "light.", "switch.", "vacuum.", "Private name", "fake-secret", "\"panel\""):
            self.assertNotIn(secret, seen)
        self.assertIn("Left", seen)

    def test_controls_follow_the_role(self):
        self.assertEqual(self.sees("guest", LAMP)["items"][0]["controls"], ["power"])
        self.assertEqual(self.sees("owner", LAMP)["items"][0]["controls"], ["power", "brightness"])
        self.assertEqual([i["controls"] for i in self.sees("guest", HEAT)["items"]], [[], ["power"]])  # the heating never, whatever the file says
        self.assertEqual([i["controls"] for i in self.sees("owner", LOCK)["items"]], [[], ["power", "brightness"]])

    def test_a_panel_that_says_nothing_or_nonsense_is_hidden_from_guests(self):
        for roles in ({}, None, [], {"guest": {}}, {"guest": {"access": "all"}}, {"guest": "control"}):
            self.assertEqual(store.grant({"type": "home", "roles": roles, "entities": ["light.a"]}, "guest"), ("hidden", ()), roles)
        self.assertEqual(store.grant({"type": "home", "roles": {"guest": {"access": "view", "controls": ["power"]}}}, "guest"), ("view", ()))

    def test_risky_switches(self):
        for e in ("switch.lab_heat", "switch.kettle", "switch.electric_panel", "switch.garage_lights", "switch.monitor_camera", "switch.front_water", "switch.office_plug_1",
                  "switch.anything", "light.air_filter", "switch.fan_led", "switch.router_light", "switch.cam4_detect"):
            self.assertTrue(store.risky(e), e)
        for e in ("switch.kitchen_pendant_light", "switch.bedroom_overhead", "switch.living_room_fan", "light.lamp", "vacuum.garage"):
            self.assertFalse(store.risky(e), e)

    def test_actions(self):
        lamp = self.item("lamp", "light.lamp")
        self.panels.act("guest", LAMP, lamp, "off")
        self.panels.act("owner", LAMP, lamp, "brightness", 40)
        self.panels.act("guest", VACUUM, self.item("robot", "vacuum.robot"), "dock")
        self.assertEqual(self.house.calls, [("light/turn_off", {"entity_id": "light.lamp"}), ("light/turn_on", {"entity_id": "light.lamp", "brightness_pct": 40}),
                                            ("vacuum/return_to_base", {"entity_id": "vacuum.robot"})])

    def test_what_is_refused(self):
        lamp, left, door, robot = self.item("lamp", "light.lamp"), self.item("desk", "light.desk_l"), self.item("door", "lock.front_door"), self.item("robot", "vacuum.robot")
        self.refused(403, "guest", LAMP, lamp, "brightness", 40)  # not one of its controls
        self.refused(404, "guest", LAMP, left, "on")  # another panel's
        self.refused(404, "guest", LAMP, "light.desk_l", "on")
        self.refused(404, "guest", LAMP, None, "on")
        for tag in (LOCK, OFF, UNKNOWN, SERVER, "p:lamp"):
            self.refused(404, "guest", tag, lamp, "on")
        self.refused(403, "guest", PRINTER, lamp, "on")
        self.refused(403, "guest", HEAT, self.item("heat", "switch.lab_heat"), "on")
        for action in ("unlock", "lock", "on", "off", "open", None, ["on"]):
            self.refused(403, "owner", LOCK, door, action)
        for action in ("on", "toggle", "stop", "clean_spot"):
            self.refused(403, "owner", VACUUM, robot, action)
        for value in (0, 101, 5.5, "50", True, None):
            self.refused(400, "owner", LAMP, lamp, "brightness", value)
        self.refused(400, "owner", LAMP, lamp, "on", 5)
        self.assertEqual(self.house.calls, [])

    def test_a_lights_tone_and_color(self):
        reading, strip, dim = self.sees("guest", COLOR)["items"]
        self.assertEqual((reading["controls"], reading["mode"], reading["kelvin"], reading["kelvins"], reading["white"]), (["power", "brightness", "tone", "color"], "tone", 2732, [2202, 7042], False))
        self.assertEqual((strip["controls"], strip["mode"], strip["hs"], strip["kelvins"], strip["white"]), (["power", "brightness", "tone", "color"], "color", [29, 98], None, True))
        self.assertEqual((dim["controls"], "mode" in dim), (["power", "brightness"], False))
        r, s, d = (self.item("color", f"light.{n}") for n in ("reading", "strip", "lamp"))
        self.panels.act("guest", COLOR, r, "tone", 2202)
        self.panels.act("owner", COLOR, r, "color", [360, 0])
        self.panels.act("guest", COLOR, s, "tone", "white")
        self.assertEqual(self.house.calls, [("light/turn_on", {"entity_id": "light.reading", "color_temp_kelvin": 2202}), ("light/turn_on", {"entity_id": "light.reading", "hs_color": [360, 0]}),
                                            ("light/turn_on", {"entity_id": "light.strip", "white": True})])
        self.house.calls.clear()
        for item, action, values in ((r, "tone", (2201, 7043, 3000.5, "3000", "white", True, None, [3000], {})), (s, "tone", (3000, "White", None, True)),
                                     (r, "color", (None, 5, "red", [], [1], [1, 2, 3], [361, 50], [-1, 50], [10, 101], [1.5, 2], [True, 5], ["1", 2], {"0": 1, "1": 2}))):
            for value in values:
                self.refused(400, "owner", COLOR, item, action, value)
        self.refused(403, "owner", COLOR, d, "tone", 3000)  # it only dims
        self.refused(403, "owner", COLOR, d, "color", [1, 2])
        lamp = self.item("lamp", "light.lamp")
        self.refused(403, "guest", LAMP, lamp, "color", [1, 2])  # not one of its controls
        self.refused(404, "guest", LAMP, r, "color", [1, 2])  # another panel's
        self.refused(403, "owner", HEAT, self.item("heat", "switch.pendant_light"), "tone", 3000)
        self.assertEqual(self.house.calls, [])

    def tv(self, state=None, entity="media_player.tv", **attributes):
        """The TV as a guest sees it, after its state is changed in the house."""
        s = self.house.states[entity]
        s["state"] = state or s["state"]
        s["attributes"].update(attributes)
        if entity in self.panels.house.kept:
            self.panels.house.kept[entity].again()
        return self.sees("guest", TV)["items"][0]

    def test_a_tv(self):
        seen = self.tv()
        self.assertEqual({k: seen[k] for k in ("state", "source", "volume", "muted", "remote", "controls")},
                         {"state": "playing", "source": "YouTube", "volume": 7, "muted": False, "remote": True, "controls": ["power", "play", "volume"]})
        self.assertEqual(self.tv(media_title=" A  film " + "x" * 200)["playing"], ("A film " + "x" * 200)[:80])
        tv = self.item("tv", "media_player.tv")
        for action, value in (("pause", None), ("play", None), ("volume", 0), ("volume", 12), ("volume", 100), ("off", None)):
            self.panels.act("guest", TV, tv, action, value)
        on = {"entity_id": "media_player.tv"}
        self.assertEqual(self.house.calls, [("media_player/media_pause", on), ("media_player/media_play", on), ("media_player/volume_set", {**on, "volume_level": 0}),
                                            ("media_player/volume_set", {**on, "volume_level": 0.12}), ("media_player/volume_set", {**on, "volume_level": 1}), ("media_player/turn_off", on)])

    def test_a_tv_that_is_off_has_no_dead_button(self):
        seen = self.tv("off")
        self.assertEqual((seen["controls"], seen["remote"], "source" in seen, "volume" in seen), ([], True, False, False))
        tv = self.item("tv", "media_player.tv")
        for action, value in (("on", None), ("off", None), ("play", None), ("volume", 5)):
            self.refused(409, "owner", TV, tv, action, value)
        self.assertEqual(self.tv("unavailable")["controls"], [])
        self.refused(409, "guest", TV, tv, "off")
        self.assertEqual(self.tv("on", supported_features=0)["controls"], [])
        self.assertEqual(self.house.calls, [])
        self.store.change(lambda d: d["panels"]["tv"].update(entities=["media_player.speaker"]))
        seen = self.tv(entity="media_player.speaker")  # one that can be turned on
        self.assertEqual((seen["controls"], "remote" in seen), (["power"], False))
        self.panels.act("guest", TV, self.item("tv", "media_player.speaker"), "on")
        self.assertEqual(self.house.calls, [("media_player/turn_on", {"entity_id": "media_player.speaker"})])

    def test_what_a_tv_refuses(self):
        tv = self.item("tv", "media_player.tv")
        for value in (-1, 101, 5.5, "50", True, None, [5], {"volume_level": 1}):
            self.refused(400, "guest", TV, tv, "volume", value)
        self.refused(400, "guest", TV, tv, "pause", "YouTube")
        for action in ("select_source", "play_media", "volume_set", "media_pause", "source", "brightness", "start", "toggle", None, ["play"]):
            self.refused(403, "owner", TV, tv, action, "YouTube")
        for given, no in ((["play"], ("off", "volume")), (["volume"], ("off", "pause", "play")), (["power"], ("pause", "volume")), ([], ("off", "play", "volume"))):
            self.store.change(lambda d, given=given: d["panels"]["tv"]["roles"]["guest"].update(controls=given))
            self.assertEqual(self.sees("guest", TV)["items"][0]["controls"], given)
            for action in no:
                self.refused(403, "guest", TV, tv, action, 5 if action == "volume" else None)
        self.store.change(lambda d: d["panels"]["tv"]["roles"]["guest"].update(access="view", controls=["play"]))
        self.assertEqual(self.sees("guest", TV)["items"][0]["controls"], [])
        self.refused(403, "guest", TV, tv, "play")
        self.assertEqual(self.house.calls, [])

    def test_a_lock_can_be_locked_and_unlocked_and_never_opened(self):
        self.assertEqual({c: s for c, s in house.CALLS.items() if "lock" in (c[0], s[0])}, {("lock", "lock"): ("lock", "lock"), ("lock", "unlock"): ("lock", "unlock")})
        self.assertEqual((store.DOMAINS["lock"], store.LOCKING), ((), ("lock", "unlock")))
        self.assertFalse(set(store.LOCKING) & {a for c in store.CONTROLS.values() for a in c})
        self.assertFalse(store.ROLES["guest"]["locks"] or store.ROLES["guest"]["unlocks"])

    def door(self, state="locked", entity="lock.front_door"):
        self.house.states[entity]["state"] = state
        self.panels.house.again(entity)
        return self.item("front", entity)

    def test_the_owner_unlocks_in_two_steps_and_locks_in_one(self):
        front = self.door()
        self.assertEqual([i["controls"] for i in self.sees("owner", FRONT)["items"]], [["lock", "unlock"], []])  # only the one that is named
        word = self.panels.ask("owner", FRONT, front)[2]
        self.assertEqual(self.house.calls, [])
        self.panels.act("owner", FRONT, front, "unlock", confirm=word)
        self.assertEqual(self.house.calls, [("lock/unlock", {"entity_id": "lock.front_door"})])
        self.door("locked")
        self.refused(409, "owner", FRONT, front, "unlock", None, word)  # used
        self.door("unlocked")
        self.panels.act("owner", FRONT, front, "lock")
        self.assertEqual(self.house.calls[1:], [("lock/lock", {"entity_id": "lock.front_door"})])

    def test_an_unlock_without_its_confirmation(self):
        front = self.door()
        for confirm in (None, "", "x", True, 5, ["x"]):
            self.refused(409, "owner", FRONT, front, "unlock", None, confirm)
        word = self.panels.ask("owner", FRONT, front)[2]
        self.refused(409, "owner", FRONT, front, "unlock", None, "wrong")
        self.refused(409, "owner", FRONT, front, "unlock", None, word)  # the wrong one used it up
        first, second = (self.panels.ask("owner", FRONT, front)[2] for _ in "12")
        self.refused(409, "owner", FRONT, front, "unlock", None, first)  # a new question ends the one before
        word = self.panels.ask("owner", FRONT, front)[2]
        now = time.monotonic()
        with mock.patch.object(panels.time, "monotonic", lambda: now + panels.CONFIRM_S + 1):
            self.refused(409, "owner", FRONT, front, "unlock", None, word)
        self.store.change(lambda d: (d["panels"].update(other=json.loads(json.dumps(d["panels"]["front"]))), d["tags"][SPARE].update(panel="other")))
        word = self.panels.ask("owner", FRONT, front)[2]
        self.refused(409, "owner", SPARE, self.item("other", "lock.front_door"), "unlock", None, word)  # another panel's
        self.assertEqual(self.house.calls, [])

    def test_which_locks_and_which_actions(self):
        front, back = self.door(), self.door(entity="lock.back_door")
        for action in ("open", "unlatch", "toggle", "on", None, ["unlock"], {"a": 1}):
            self.refused(403, "owner", FRONT, front, action)
        for key, item in ((FRONT, back), (LOCK, self.item("door", "lock.front_door"))):  # not named, and a panel that names none
            for call in (lambda key=key, item=item: self.panels.ask("owner", key, item), lambda key=key, item=item: self.panels.act("owner", key, item, "lock")):
                with self.assertRaises(panels.Refused) as e:
                    call()
                self.assertEqual(e.exception.status, 403)
        for named in (None, "lock.front_door", {"lock.front_door": 1}, [], ["lock.back_door", 5], True):
            self.store.change(lambda d, named=named: d["panels"]["front"].update(unlock=named))
            self.refused(403, "owner", FRONT, front, "lock")
        self.store.change(lambda d: d["panels"]["front"].update(unlock=["lock.front_door"], roles={"owner": {"access": "view", "controls": ["lock"]}}))
        self.refused(403, "owner", FRONT, front, "lock")
        self.assertEqual(self.house.calls, [])

    def test_a_guest_gets_no_lock_whatever_the_file_says(self):
        front = self.door("unlocked")
        for roles in ({"guest": {"access": "control", "controls": ["lock", "unlock", "power"]}}, {"guest": {"access": "view"}}):
            for named in (["lock.front_door"], ["lock.front_door", "light.lamp"]):
                self.store.change(lambda d, roles=roles, named=named: d["panels"]["front"].update(roles=roles, unlock=named))
                self.assertIsNone(self.sees("guest", FRONT))
                self.assertFalse(store.unlocks(self.store.read()["panels"]["front"], "guest", "lock.front_door"))
                self.refused(404, "guest", FRONT, front, "lock")
                with self.assertRaises(panels.Refused):
                    self.panels.ask("guest", FRONT, front)
        with mock.patch.dict(store.ROLES["guest"], locks=True):  # each of the two is enough
            self.assertFalse(store.unlocks(self.store.read()["panels"]["front"], "guest", "lock.front_door"))
        self.assertEqual(self.house.calls, [])

    def test_a_lock_whose_state_isnt_right_or_known(self):
        for state, no in (("unlocked", ["unlock"]), ("locked", ["lock"]), ("locking", ["lock", "unlock"]), ("unlocking", ["lock", "unlock"]), ("unavailable", ["lock", "unlock"]), ("unknown", ["lock", "unlock"])):
            front = self.door(state)
            seen = self.sees("owner", FRONT)["items"][0]
            self.assertEqual((seen["state"], seen["controls"]), (state, [] if state.startswith("un") and state.endswith(("able", "known")) else ["lock", "unlock"]))
            for action in no:
                with self.assertRaises(panels.Refused) as e:
                    self.panels.ask("owner", FRONT, front) if action == "unlock" else self.panels.act("owner", FRONT, front, "lock")
                self.assertEqual(e.exception.status, 409, state)
        front = self.door("jammed")
        word = self.panels.ask("owner", FRONT, front)[2]
        self.house.down = True
        self.panels.house.again("lock.front_door")
        self.refused(502, "owner", FRONT, front, "unlock", None, word)  # its state can't be read any more
        self.refused(502, "owner", FRONT, front, "lock")
        self.house.down = False
        self.assertEqual(self.house.calls, [])

    def test_an_unlock_that_fails_isnt_tried_again(self):
        front = self.door()
        word = self.panels.ask("owner", FRONT, front)[2]
        with mock.patch.object(self.panels.house, "call", side_effect=house.Unreachable("no answer")) as call:
            self.refused(502, "owner", FRONT, front, "unlock", None, word)
            self.refused(409, "owner", FRONT, front, "unlock", None, word)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(self.sees("owner", FRONT)["items"][0]["state"], "locked")

    def test_unreachable_and_stale(self):
        first = self.sees("guest", LAMP)
        self.assertEqual((first["state"], first["items"][0]["brightness"]), ("ok", 50))
        self.house.down = True
        self.panels.house.kept["light.lamp"].again()
        late = self.sees("guest", LAMP)
        self.assertEqual((late["state"], late["items"][0]["state"]), ("stale", "on"))
        self.assertIn("can’t be reached", late["said"])
        self.assertEqual(self.sees("guest", DESK)["state"], "error")
        self.refused(502, "guest", LAMP, self.item("lamp", "light.lamp"), "on")

    def test_a_printer_a_server_and_a_note(self):
        rows = {r["label"]: r["value"] for r in self.sees("guest", PRINTER)["rows"]}
        self.assertEqual((rows["State"], rows["Progress"], rows["Time left"], rows["Nozzle"]), ("Printing", "42%", "1 h 15 min", "220 °C of 220"))
        self.assertIn("secret-thing", json.dumps(self.sees("owner", SERVER)))
        self.store.change(lambda d: d["panels"]["server"]["roles"].update(guest={"access": "view"}))
        self.assertNotIn("secret-thing", json.dumps(self.sees("guest", SERVER)))
        self.assertEqual(self.sees("owner", NOTE)["note"], {"text": "# To do\n- one", "path": "todo.md", "markdown": True, "cut": False})
        self.store.change(lambda d: d["panels"]["note"].update(note="../ha-token"))
        self.assertEqual(self.sees("owner", NOTE)["state"], "error")


class Settings(Base):
    def test_a_file_with_a_mistake_switches_the_guests_off_and_isnt_written_over(self):
        self.store.read()
        self.store.path.write_text("{oops")
        self.assertFalse(self.store.guest()["on"])
        self.assertIn("lamp", self.store.read()["panels"])
        with self.assertRaises(store.Bad):
            self.store.change(lambda d: None)
        self.assertEqual(self.store.path.read_text(), "{oops")

    def test_it_is_private_and_kept(self):
        self.store.change(lambda d: d["tags"].update({UNKNOWN: {"panel": "lamp", "on": True}}))
        self.assertEqual(os.stat(self.store.path).st_mode & 0o777, 0o600)
        self.assertIn(UNKNOWN, store.Store(self.store.home).read()["tags"])

    def test_no_file_is_no_guest_site(self):
        s = store.Store(self.dir / "none")
        self.assertEqual((s.guest()["on"], s.bases()), (False, []))

    def test_ids_and_addresses(self):
        self.assertTrue(all(store.ID.fullmatch(store.new_id()) for _ in range(50)))
        self.store.change(lambda d: d["guest"].update(port=8443, old_hosts=["old.test", "bad host/", 5]))
        self.assertEqual(self.store.bases(), ["https://tags.test:8443", "https://old.test"])
        for host in ("a b", "x/y", "-a.com", "", 5):
            self.store.change(lambda d, host=host: d["guest"].update(host=host))
            self.assertEqual(self.store.guest()["host"], "", host)


class GuestSite(Base):
    def setUp(self):
        super().setUp()
        self.cert, self.key = certificate(self.dir)
        self.log = []
        for p in (mock.patch.object(guest.acts, "info", lambda line: self.log.append(json.loads(line))), mock.patch.object(guest.log, "info", lambda *_: None)):
            p.start()
            self.addCleanup(p.stop)
        self.site = guest.Server(("127.0.0.1", 0), self.store, self.panels, guest.Certificate(str(self.cert), str(self.key)))
        threading.Thread(target=self.site.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.site.server_close)
        self.addCleanup(self.site.shutdown)
        self.port = self.site.server_address[1]
        self.trust = ssl.create_default_context(cafile=str(self.cert))

    def ask(self, method, path, body=None, headers=None, host="tags.test"):
        raw = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            with self.trust.wrap_socket(raw, server_hostname="tags.test") as s:
                c = http.client.HTTPConnection("tags.test")
                c.sock = s
                c.putrequest(method, path, skip_host=True)
                for k, v in {**({"Host": host} if host else {}), **({"Content-Length": str(len(body))} if body is not None else {}), **(headers or {})}.items():
                    c.putheader(k, v)
                c.endheaders(body)
                r = c.getresponse()
                return r.status, r.read().decode("utf-8", "replace"), r.headers
        finally:
            raw.close()

    def act(self, tag, item, action, value=None, headers=None, **more):
        body = {"tag": tag, "item": item, "action": action, **({} if value is None else {"value": value})}
        return self.ask("POST", "/api/act", json.dumps(body).encode(), {"Origin": "https://tags.test", "Content-Type": "application/json", **(headers or {})}, **more)

    def test_the_page_for_any_code_is_the_same(self):
        pages = {self.ask("GET", f"/t/{t}")[1].replace(t, "") for t in (LAMP, LOCK, OFF, UNKNOWN)}
        self.assertEqual(len(pages), 1)
        text = pages.pop()
        self.assertIn("&quot;role&quot;: &quot;guest&quot;", text)
        self.assertNotIn("owner.js", text)
        self.assertNotIn(TOKEN, text)
        _, _, headers = self.ask("GET", f"/t/{LAMP}")
        self.assertEqual(headers["Content-Security-Policy"], page.CSP)
        self.assertIsNone(headers["Set-Cookie"])

    def test_state(self):
        status, body, _ = self.ask("GET", f"/api/state?t={LAMP},{LOCK},{OFF},{UNKNOWN},p:door,{SERVER}")
        tags = json.loads(body)["tags"]
        self.assertEqual((status, tags[LAMP]["title"]), (200, "Lamp"))
        self.assertEqual({k: v for k, v in tags.items() if k != LAMP}, {LOCK: None, OFF: None, UNKNOWN: None, SERVER: None})

    def test_nothing_else_is_served(self):
        for path in ("/", "/ar", "/t/", "/t/x", f"/t/{LAMP}/", "/api/list", "/api/tree", "/api/agent", "/api/voice/status", "/api/ar/setup", "/api/setup", "/api/tags", "/api/identify",
                     "/static/app.js", "/static/ar/owner.js", "/static/ar/../app.js", "/static/ar/%2e%2e/app.js", "/n/x/y", "/healthz", "/sw.js", "/manifest.webmanifest"):
            self.assertEqual(self.ask("GET", path)[0], 404, path)
        for path in ("/api/identify", "/api/panel", "/api/tag", "/api/guest", "/api/voice/prompt", f"/t/{LAMP}"):
            self.assertEqual(self.ask("POST", path, b"{}", {"Origin": "https://tags.test"})[0], 404, path)
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
            self.assertEqual(self.ask(method, "/api/act")[0], 405)

    def test_its_files(self):
        for name in page.GUEST_FILES:
            self.assertEqual(self.ask("GET", f"/static/{name}")[0], 200, name)

    def test_an_action_and_its_log(self):
        self.assertEqual(self.act(LAMP, self.item("lamp", "light.lamp"), "off")[0], 200)
        self.assertEqual(self.house.calls, [("light/turn_off", {"entity_id": "light.lamp"})])
        self.assertEqual({k: v for k, v in self.log[0].items() if k != "time"},
                         {"client": "127.0.0.1", "tag": LAMP, "action": "off", "panel": "lamp", "entity": "light.lamp", "result": "done"})

    def test_what_a_guest_cant_do(self):
        lamp = self.item("lamp", "light.lamp")
        for status, args in ((403, (LAMP, lamp, "brightness", 40)), (404, (LAMP, self.item("desk", "light.desk_l"), "on")), (403, (LOCK, self.item("door", "lock.front_door"), "unlock")),
                             (404, (LOCK, self.item("door", "light.lamp"), "on")), (404, (OFF, lamp, "on")), (404, (UNKNOWN, lamp, "on")), (404, ("p:lamp", lamp, "on")),
                             (403, (HEAT, self.item("heat", "switch.lab_heat"), "on")), (403, (LAMP, lamp, "homeassistant.restart"))):
            self.assertEqual(self.act(*args)[0], status, args)
        self.assertEqual(self.ask("POST", "/api/act", json.dumps({"tag": LAMP, "item": lamp, "action": "on", "entity_id": "lock.front_door"}).encode(),
                                  {"Origin": "https://tags.test", "Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.house.calls, [])
        self.assertTrue(all(e["result"].startswith("refused") for e in self.log))

    def test_a_guest_cant_reach_the_lock_by_a_changed_file(self):
        self.store.change(lambda d: d["panels"]["front"]["roles"].update(guest={"access": "control", "controls": ["lock", "unlock"]}, owner={"access": "control", "controls": ["lock"]}))
        front = self.item("front", "lock.front_door")
        for action in ("lock", "unlock", "open"):
            self.assertEqual(self.act(FRONT, front, action)[0], 403)
            self.assertEqual(self.act(LAMP, self.item("lamp", "light.lamp"), action)[0], 403)
        word = self.panels.ask("owner", FRONT, front)[2]  # even with the owner's
        head = {"Origin": "https://tags.test", "Content-Type": "application/json"}
        self.assertEqual(self.ask("POST", "/api/act", json.dumps({"tag": FRONT, "item": front, "action": "unlock", "confirm": word}).encode(), head)[0], 400)
        for path in ("/api/unlock", "/api/ar/unlock", "/api/ar/act"):
            self.assertEqual(self.ask("POST", path, json.dumps({"tag": FRONT, "item": front, "action": "lock"}).encode(), head)[0], 404)
        self.assertIn(b"null", self.ask("GET", f"/api/state?t={FRONT}")[1] if isinstance(self.ask("GET", f"/api/state?t={FRONT}")[1], bytes) else json.dumps(self.ask("GET", f"/api/state?t={FRONT}")[1]).encode())
        self.assertEqual(self.house.calls, [])

    def test_origin_type_and_size(self):
        lamp = self.item("lamp", "light.lamp")
        for origin in ("https://evil.test", "http://tags.test", "null", "", "https://tags.test.evil.test", "https://tags.test:444"):
            self.assertEqual(self.act(LAMP, lamp, "on", headers={"Origin": origin})[0], 403, origin)
        self.assertEqual(self.act(LAMP, lamp, "on", headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.act(LAMP, lamp, "on", headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.act(LAMP, lamp, "on", headers={"Content-Length": "5000"})[0], 413)
        self.assertEqual(self.ask("POST", "/api/act", b"[]", {"Origin": "https://tags.test", "Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.house.calls, [])

    def test_host(self):
        for host in ("evil.test", "127.0.0.1", "localhost", "tags.test:1", "notes.example.com", "", None):
            self.assertIn(self.ask("GET", f"/t/{LAMP}", host=host)[0], (421, 400), host)
        self.assertEqual(self.ask("GET", f"/t/{LAMP}", host="TAGS.test")[0], 200)

    def test_forwarding_headers(self):
        for name in guest.FORWARDING:
            self.assertEqual(self.ask("GET", f"/t/{LAMP}", headers={name: "192.168.1.5"})[0], 403, name)
            self.assertEqual(self.act(LAMP, self.item("lamp", "light.lamp"), "on", headers={name: ""})[0], 403, name)
        self.assertEqual(self.house.calls, [])

    def test_addresses(self):
        g = {**self.store.guest(), "subnets": store._nets(["192.168.1.0/24"]), "refuse": store._nets(["192.168.1.194"])}
        for address in ("127.0.0.1", "192.168.2.5", "8.8.8.8", "192.168.1.194", "::1", "::ffff:192.168.1.5", "10.0.0.1", ""):
            self.assertFalse(guest.admitted(address, g), address)
        self.assertTrue(guest.admitted("192.168.1.50", g))
        for change in ({"subnets": ["192.168.1.0/24"]}, {"refuse": ["127.0.0.1"]}, {"subnets": []}, {"subnets": "all"}):
            self.store.path.write_text(json.dumps(fake.settings(change)))
            with self.assertRaises(OSError, msg=change):  # closed before TLS
                self.ask("GET", f"/t/{LAMP}")

    def test_the_switches(self):
        self.store.change(lambda d: d["guest"].update(on=False))
        self.assertEqual(self.ask("GET", f"/t/{LAMP}")[0], 503)
        self.store.change(lambda d: d["guest"].update(on=True))
        with mock.patch.object(places, "site_on", lambda *_: False):
            self.assertEqual(self.act(LAMP, self.item("lamp", "light.lamp"), "on")[0], 503)
        self.assertEqual(self.house.calls, [])

    def test_rates(self):
        with mock.patch.dict(guest.LIMITS, {"act": (3, 60)}):
            got = [self.act(LAMP, self.item("lamp", "light.lamp"), "on")[0] for _ in range(5)]
        self.assertEqual(got, [200, 200, 200, 429, 429])
        with mock.patch.dict(guest.LIMITS, {"miss": (4, 60)}):  # guessing at ids
            got = [self.ask("GET", f"/api/state?t={store.new_id()},{store.new_id()}")[0] for _ in range(4)]
        self.assertEqual(got[-1], 429)

    def test_a_renewed_certificate_is_read_again(self):
        def served():
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as raw:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
                with context.wrap_socket(raw) as s:
                    return s.getpeercert(True)
        first = served()
        self.key.write_text("half written")
        with mock.patch.object(guest.log, "warning"):
            self.assertEqual(served(), first)
        certificate(self.dir)
        self.assertNotEqual(served(), first)

    def test_a_silent_connection_holds_nobody_up(self):
        with socket.create_connection(("127.0.0.1", self.port)):
            self.assertEqual(self.ask("GET", f"/t/{LAMP}")[0], 200)


class Listener(Base):
    def test_it_runs_only_when_all_is_set(self):
        cert, key = certificate(self.dir)
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
        site = guest.Guest(self.store, self.panels)
        self.addCleanup(site._stop)
        site.look()
        self.assertEqual((site.status()["running"], site.status()["why"]), (False, "It has no certificate yet."))
        self.store.change(lambda d: d["guest"].update(cert=str(cert), key=str(key), port=port))
        with mock.patch.object(guest.log, "info"):
            site.look()
            self.assertTrue(site.status()["running"])
            self.store.change(lambda d: d["guest"].update(on=False))
            site.look()
        self.assertFalse(site.status()["running"])
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1)


    def test_it_listens_on_one_address_only(self):
        for bind in ("0.0.0.0", "", "tags.test", "::", None):
            self.store.path.write_text(json.dumps(fake.settings({"bind": bind})))
            self.assertIn("no address", guest.Guest(self.store, self.panels).missing(self.store.guest()), bind)

    def test_the_certificate_is_renewed_once_a_day_and_the_owner_warned(self):
        cert, key = certificate(self.dir)  # with two days left
        count, script = self.dir / "count", self.dir / "renew"
        script.write_text(f"#!/bin/sh\necho x >> '{count}'\nexit $(cat '{self.dir}/code')\n")
        script.chmod(0o755)
        (self.dir / "code").write_text("0")
        self.store.change(lambda d: d["guest"].update(on=False, cert=str(cert), key=str(key), renew=str(script)))
        site = guest.Guest(self.store, self.panels)
        with mock.patch.object(guest.log, "info"), mock.patch.object(guest.log, "warning"):
            site.renew()
            site.renew()
            self.assertEqual(count.read_text(), "x\n")
            self.assertRegex(site.status()["warning"], r"has 1 day left\.$")
            with mock.patch.object(guest, "SOON", 0):
                self.assertEqual(site.status()["warning"], "")
                (self.dir / "code").write_text("1")
                with mock.patch.object(guest, "RENEW_EVERY", 0):
                    site.renew()
                self.assertIn("renewal failed", site.status()["warning"])
        cert.write_text("")
        self.assertIn("can’t be read", site.status()["warning"])


class OwnerRoutes(Base):
    def setUp(self):
        super().setUp()
        self.site = guest.Guest(self.store, self.panels)
        for p in (mock.patch.object(routes, "shared", routes.Owner(self.panels, self.site)), mock.patch.object(store, "shared", self.store)):
            p.start()
            self.addCleanup(p.stop)
        httpd = server.build("127.0.0.1", 0, TOKEN)
        threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.port = httpd.server_address[1]

    def ask(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(c.close)
        c.request(method, path, body if body is None or isinstance(body, bytes) else json.dumps(body), {**COOKIE, **(HEADER if method == "POST" else {})} if headers is None else headers)
        r = c.getresponse()
        text = r.read()
        return r.status, json.loads(text) if "json" in (r.headers["Content-Type"] or "") else text.decode("utf-8", "replace"), r.headers

    PATHS = (("GET", "/ar"), ("GET", f"/ar/t/{LAMP}"), ("GET", "/ar/tags"), ("GET", "/api/ar/setup"), ("GET", f"/api/ar/state?t={LAMP}"), ("GET", "/static/ar/ar.js"),
             ("POST", "/api/ar/act"), ("POST", "/api/ar/guest"), ("POST", "/api/ar/camera"))

    def test_nothing_without_the_token_and_the_header(self):
        for method, path in self.PATHS:
            self.assertEqual(self.ask(method, path, b"{}" if method == "POST" else None, HEADER)[0], 401, path)
            if method == "POST":
                self.assertEqual(self.ask(method, path, b"{}", COOKIE)[0], 403, path)

    def test_nothing_from_elsewhere_with_the_site_switched_off(self):
        with mock.patch.object(places, "site_on", lambda *_: False):
            for method, path in self.PATHS:
                self.assertEqual(self.ask(method, path, b"{}" if method == "POST" else None, {**COOKIE, **HEADER, "Host": "notes.example.com"})[0], 403, path)

    def test_the_guest_routes_arent_here(self):
        for path in (f"/t/{LAMP}", f"/api/state?t={LAMP}"):
            self.assertEqual(self.ask("GET", path)[0], 404)
        self.assertEqual(self.ask("POST", "/api/act", {})[0], 405)

    def test_no_picture_is_taken(self):
        self.assertEqual(self.ask("POST", "/api/ar/identify", b"\xff\xd8\xff" + b"x" * 1000)[0], 400)  # nothing but JSON is read
        self.assertEqual(self.ask("POST", "/api/ar/identify", {})[0], 404)
        self.assertEqual(self.ask("POST", "/api/ar/act", b"x" * (routes.BODY + 1))[0], 413)

    def test_the_page(self):
        status, text, headers = self.ask("GET", f"/ar/t/{LAMP}")
        self.assertEqual((status, headers["Content-Security-Policy"]), (200, page.CSP))
        self.assertRegex(text, r'src="/static/ar/owner.js\?v=\d+"')
        self.assertRegex(text, r'data-wasm="/static/ar/vendor/zxing_reader.wasm\?v=\d+"')
        self.assertNotIn(TOKEN, text)
        self.assertEqual(self.ask("GET", "/ar/t/x")[0], 404)
        self.assertEqual(self.ask("GET", "/static/ar/scan.js")[2]["Content-Security-Policy"], page.CSP)
        self.assertIn('href="/ar"', self.ask("GET", "/")[1])

    def test_state_and_setup(self):
        tags = self.ask("GET", f"/api/ar/state?t={LAMP},{OFF},{UNKNOWN},{SPARE},{LOCK},p:door")[1]["tags"]
        self.assertEqual((tags[LAMP]["panel"], tags[LOCK]["items"][0]["state"]), ("lamp", "locked"))
        self.assertEqual([tags[t] for t in (OFF, UNKNOWN, SPARE, "p:door")], [{"unset": True, "off": True}, {"unset": True, "off": False}, {"unset": True, "off": False}, None])
        status, setup, _ = self.ask("GET", "/api/ar/setup")
        self.assertEqual((status, setup["bases"], setup["panels"]["server"]["roles"]["guest"]["access"]), (200, ["https://tags.test"], "hidden"))
        self.assertNotIn("fake-secret", json.dumps(setup))
        choices = self.ask("GET", "/api/ar/choices")[1]
        by = {e["id"]: e["guests"] for e in choices["entities"]}
        self.assertEqual((by["light.lamp"], by["switch.lab_heat"], by["lock.front_door"], by["media_player.tv"], "climate.den" in by), (True, False, False, True, False))
        self.assertEqual(choices["notes"], ["todo.md"])

    def test_an_unknown_code_is_set_up(self):
        new = {"title": " Reading  lamp ", "type": "home", "entities": ["light.desk_l"], "tag": UNKNOWN,
               "roles": {"guest": {"access": "hidden", "controls": []}, "owner": {"access": "control", "controls": ["power"]}}}
        self.assertEqual(self.ask("POST", "/api/ar/panel", new)[1], {"id": "reading-lamp"})
        self.assertEqual(self.ask("GET", f"/api/ar/state?t={UNKNOWN}")[1]["tags"][UNKNOWN]["items"][0]["controls"], ["power"])
        with self.assertRaises(panels.Refused):
            self.panels.view("guest", UNKNOWN)

    def test_panels_that_arent_taken(self):
        good = {"title": "X", "type": "home", "entities": ["light.lamp"], "roles": {"guest": {"access": "control", "controls": ["power"]}}}
        self.assertEqual(self.ask("POST", "/api/ar/panel", good)[0], 200)
        before = self.store.path.read_text()
        for change in ({"title": ""}, {"title": "x" * 61}, {"type": "shell"}, {"entities": []}, {"entities": ["climate.den"]}, {"entities": ["light.nope"]}, {"entities": "light.lamp"},
                       {"entities": ["lock.front_door"]}, {"entities": ["switch.lab_heat"]}, {"type": "note", "note": "todo.md"}, {"type": "note", "note": "../x", "roles": {}},
                       {"roles": {"admin": {"access": "view"}}}, {"roles": None}, {"roles": {"guest": {"access": "control", "controls": ["unlock"]}}}, {"tag": "x"}, {"id": "nope"}):
            self.assertEqual(self.ask("POST", "/api/ar/panel", {**good, **change})[0], 400, change)
        self.assertEqual(self.store.path.read_text(), before)

    def test_codes_are_switched_off_replaced_and_added(self):
        self.ask("POST", "/api/ar/tag", {"id": LAMP, "on": False})
        with self.assertRaises(panels.Refused):
            self.panels.view("guest", LAMP)
        new = self.ask("POST", "/api/ar/tag/replace", {"id": LAMP})[1]["id"]
        self.assertEqual(self.panels.view("guest", new)["title"], "Lamp")
        self.assertNotIn(LAMP, self.store.read()["tags"])
        self.assertTrue(store.ID.fullmatch(self.ask("POST", "/api/ar/tag/new", {"panel": "desk"})[1]["id"]))
        self.ask("POST", "/api/ar/panel/remove", {"id": "lamp"})
        with self.assertRaises(panels.Refused):
            self.panels.view("owner", new)
        for path, body in (("/tag", {"id": "x"}), ("/tag", {"id": DESK, "panel": "nope"}), ("/tag", {"id": DESK, "on": 1}), ("/tag/new", {}), ("/tag/replace", {"id": UNKNOWN}), ("/guest", {"on": 1}),
                           ("/guest", {"on": True}), ("/act", {}), ("/panel", [])):
            self.assertIn(self.ask("POST", f"/api/ar{path}", body)[0], (400, 404), path)

    def test_the_guest_site_is_switched_off(self):
        self.assertEqual(self.ask("POST", "/api/ar/guest", {"on": False})[1]["on"], False)
        self.assertFalse(self.store.guest()["on"])

    def test_actions(self):
        self.assertEqual(self.ask("POST", "/api/ar/act", {"tag": LAMP, "item": self.item("lamp", "light.lamp"), "action": "brightness", "value": 20})[0], 200)
        self.assertEqual(self.house.calls, [("light/turn_on", {"entity_id": "light.lamp", "brightness_pct": 20})])

    def test_the_front_door(self):
        front = {"tag": FRONT, "item": self.item("front", "lock.front_door")}
        for path, body in (("unlock", front), ("act", {**front, "action": "lock"}), ("act", {**front, "action": "unlock"})):  # signed in, and not from another site
            self.assertEqual(self.ask("POST", f"/api/ar/{path}", body, HEADER)[0], 401)
            self.assertEqual(self.ask("POST", f"/api/ar/{path}", body, {**COOKIE, "Origin": "https://evil.example", "Content-Type": "text/plain"})[0], 403)
            status, _, headers = self.ask("OPTIONS", f"/api/ar/{path}", None, {"Origin": "https://evil.example", "Access-Control-Request-Headers": "x-notes-viewer"})
            self.assertTrue(status >= 400 and not headers["Access-Control-Allow-Origin"])
            self.assertEqual(self.ask("GET", f"/api/ar/{path}")[0], 404)
        with self.assertLogs("notes_viewer", "INFO") as logged:
            self.assertEqual(self.ask("POST", "/api/ar/act", {**front, "action": "unlock"})[0], 409)
            self.assertEqual(self.ask("POST", "/api/ar/act", {**front, "action": "open"})[0], 403)
            status, said, _ = self.ask("POST", "/api/ar/unlock", front)
            self.assertEqual((status, said["seconds"], self.house.calls), (200, panels.CONFIRM_S, []))
            self.assertEqual([self.ask("POST", "/api/ar/act", {**front, "action": "unlock", "confirm": said["confirm"]})[0] for _ in "12"], [200, 409])
        self.assertEqual(self.house.calls, [("lock/unlock", {"entity_id": "lock.front_door"})])
        text = "\n".join(logged.output)
        self.assertNotIn(said["confirm"], text)
        for line in ("unlock from 127.0.0.1: refused", "unlock asked about from 127.0.0.1: lock.front_door on front", "unlock from 127.0.0.1: lock.front_door on front"):
            self.assertIn(line, text)

    def test_set_up_keeps_a_locks_grant_and_cant_give_one(self):
        owner = {"access": "control", "controls": ["power"]}
        body = {"id": "front", "title": "Door", "type": "home", "entities": ["lock.front_door", "lock.back_door"], "unlock": ["lock.back_door"], "roles": {"guest": {"access": "hidden"}, "owner": owner}}
        self.assertEqual(self.ask("POST", "/api/ar/panel", body)[0], 200)
        self.assertEqual(self.store.read()["panels"]["front"]["unlock"], ["lock.front_door"])
        self.ask("POST", "/api/ar/panel", {**body, "entities": ["lock.back_door"]})
        self.assertNotIn("unlock", self.store.read()["panels"]["front"])
        new = self.ask("POST", "/api/ar/panel", {k: v for k, v in {**body, "unlock": ["lock.front_door"]}.items() if k != "id"})[1]["id"]
        self.assertNotIn("unlock", self.store.read()["panels"][new])
        for roles in ({"guest": {"access": "control", "controls": []}}, {"guest": {"access": "view", "controls": []}}, {"owner": {"access": "control", "controls": ["unlock"]}}):
            self.assertEqual(self.ask("POST", "/api/ar/panel", {**body, "roles": roles})[0], 400)

    def test_camera_details_go_to_the_log_as_numbers_and_short_names(self):
        with mock.patch.object(routes.log, "info") as info:
            self.assertEqual(self.ask("POST", "/api/ar/camera", {"videoW": 1920, "turn": 1, "turnBy": "code", "codeLies": 90, "shows": "canvas", "zoom": 2.5, "zoomBy": "crop", "mirrored": False, "installed": True, "agent": "iPhone\nFAKE LINE" + "x" * 400, "videoH": "1080", "why": "start"})[0], 200)
        said = json.loads(info.call_args.args[1])
        self.assertEqual((said["videoW"], said["turn"], said["installed"], len(said["agent"]), "videoH" in said), (1920, 1, True, 300, False))
        self.assertNotIn("\n", said["agent"])
        for body in ({}, {"picture": "data:"}, {"videoW": True}):
            self.assertEqual(self.ask("POST", "/api/ar/camera", body)[0], 400, body)


VM = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                              244977.
Pages wired down:                        100.
Pages purgeable:                         50.
"Translation faults":                9057608833.
Anonymous pages:                         350.
Pages occupied by compressor:            100.
"""


class ThisMac(Base):
    FIGURES = {"cpu": 0.12, "memory": 0.5, "pressure": 1, "gpu": 30, "free": 100e9, "disk": 995e9, "up": 90000, "voice": True}

    def test_for_the_owner_only(self):
        self.panels.mac = house.Kept(lambda: self.FIGURES, 60, 1)
        self.store.change(lambda d: (d["panels"].update(k={"title": "Kronos", "type": "mac", "roles": {"guest": {"access": "view", "controls": []}}}), d["tags"][SPARE].update(panel="k")))
        with self.assertRaises(panels.Refused):  # whatever the file says
            self.panels.view("guest", SPARE)
        got = self.panels.view("owner", SPARE)
        self.assertEqual({r["label"]: r["value"] for r in got["rows"]}, {"CPU": "12%", "GPU": "30%", "Memory": "50%", "Memory pressure": "Normal", "Disk free": "100 GB of 995",
                                                                        "Up for": "1 d 1 h", "Voice service": "Running", "Companion site": "Running"})
        self.refused(403, "owner", SPARE, "x", "on")
        with self.assertRaises(store.Bad):
            store.clean_panel({"title": "K", "type": "mac", "roles": {"guest": {"access": "view"}}}, {}, None)
        self.assertEqual(store.clean_panel({"title": "K", "type": "mac", "roles": {"guest": {"access": "hidden"}}}, {}, None)["type"], "mac")

    def test_unreadable(self):
        self.panels.mac = house.Kept(lambda: 1 / 0, 60, 1)
        self.store.change(lambda d: (d["panels"].update(k={"title": "Kronos", "type": "mac"}), d["tags"][SPARE].update(panel="k")))
        got = self.panels.view("owner", SPARE)
        self.assertEqual((got["state"], got["rows"]), ("error", []))

    def test_memory_as_activity_monitor_counts_it(self):
        self.assertEqual(mac.memory(VM, 16384 * 1000), 0.5)

    @unittest.skipUnless(os.uname().sysname == "Darwin", "a Mac's commands")
    def test_real_figures_with_a_short_path(self):
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}), mock.patch.object(mac, "ask", lambda url: None):
            m = mac.Mac().read()
        self.assertTrue(0 <= m["cpu"] <= 1 and 0 < m["memory"] < 1.2 and 0 < m["free"] < m["disk"] and m["up"] > 0, m)


class Reading(unittest.TestCase):
    def test_prometheus_else_ssh(self):
        s = sources.Sources(lambda: {"prometheus": "http://127.0.0.1:9", "ssh": "box"})
        with mock.patch.object(sources, "_ssh", lambda host, command: "4\n2.0\n1000\n250\n0.5\n86400\n"):
            self.assertEqual(s._server(), {"cpu": 0.5, "memory": 0.75, "disk": 0.5, "up": 86400.0})
        with mock.patch.object(sources, "_ssh", lambda host, command: "a|running|Up 2 days (unhealthy)\nb|exited|Exited (0)\nc|running|Up\n"):
            self.assertEqual([c["ok"] for c in s._containers()], [False, False, True])
        for host in ("-oProxyCommand=x", "a b", ""):
            with self.assertRaises(ValueError):
                sources._ssh(host, "true")

    def test_a_slow_source_is_waited_for_once(self):
        n = []
        k = house.Kept(lambda: n.append(1) or time.sleep(0.2) or 5, 60, 0.02)
        self.assertEqual(k.get()[0], None)
        time.sleep(0.4)
        self.assertEqual((k.get()[0], len(n)), (5, 1))

    def test_the_service_worker_keeps_none_of_it(self):
        self.assertTrue(re.search(r"startsWith\('/api/ar/'\)", (server.STATIC / "sw.js").read_text()))


if __name__ == "__main__":
    unittest.main()
