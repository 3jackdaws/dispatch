"""Stand-ins for the camera page's tests: a Home Assistant that keeps what it was asked to do, and settings with every kind of panel.
Nothing here reaches a real device."""
import http.server
import json
import threading
import time

from dispatch.notes_viewer.ar import house, panels, store

LAMP, DESK, LOCK, HEAT, VACUUM, PRINTER, SERVER, NOTE, COLOR = (c * store.ID_LENGTH for c in "abcdefghn")
OFF, SPARE, UNKNOWN, TV, FRONT = "k" * 12, "m" * 12, "z" * 12, "t" * 12, "q" * 12


def states():
    def s(entity, state, **attributes):
        return {"entity_id": entity, "state": state, "attributes": attributes}
    dim = {"supported_color_modes": ["brightness"]}
    both = {"supported_color_modes": ["color_temp", "xy"], "min_color_temp_kelvin": 2202, "max_color_temp_kelvin": 7042}
    return {x["entity_id"]: x for x in [
        s("light.reading", "on", brightness=200, color_mode="color_temp", color_temp_kelvin=2732, hs_color=[28.3, 64.7], friendly_name="Reading", **both),
        s("light.strip", "on", brightness=156, color_mode="hs", hs_color=[29.0, 98.0], supported_color_modes=["hs", "white"], friendly_name="Strip"),
        s("light.lamp", "on", brightness=128, friendly_name="Lamp", **dim), s("light.desk_l", "off", friendly_name="Desk L", **dim),
        s("light.desk_r", "on", brightness=255, friendly_name="Desk R", **dim), s("switch.pendant_light", "on", friendly_name="Pendant"),
        s("switch.lab_heat", "off", friendly_name="Lab heat"), s("lock.front_door", "locked", supported_features=1, friendly_name="Front door"), s("lock.back_door", "locked", supported_features=1, friendly_name="Back door"),
        s("vacuum.robot", "docked", battery=90, friendly_name="Private name"), s("climate.den", "heat"),
        s("media_player.tv", "playing", supported_features=24381, volume_level=0.07, is_volume_muted=False, source="YouTube", source_list=["Secret input"], friendly_name="Private TV",
          entity_picture="/api/media_player_proxy/media_player.tv?token=fake-secret"),  # as the real one: it can't be turned on
        s("media_player.speaker", "off", supported_features=24381 | 128, friendly_name="Speaker"), s("light.gone", "unavailable", **dim)]}


class FakeHouse:
    def __init__(self):
        self.states, self.calls, self.down = states(), [], False
        self.lag, self.before = 0, {}  # seconds a thing goes on saying its state from before a change
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self, status, obj):
                out = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_GET(self):
                if fake.down or self.headers.get("Authorization") != "Bearer fake-secret":
                    return self.answer(500, {})
                if self.path == "/api/states":
                    return self.answer(200, list(fake.states.values()))
                entity = self.path.removeprefix("/api/states/")
                since, old = fake.before.get(entity, (0, None))
                found = old if time.monotonic() - since < fake.lag else fake.states.get(entity)
                return self.answer(200 if found else 404, found or {})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if fake.down:
                    return self.answer(500, {})
                service = self.path.removeprefix("/api/services/")
                fake.calls.append((service, body))
                s = fake.states[body["entity_id"]]
                fake.before[body["entity_id"]] = time.monotonic(), json.loads(json.dumps(s))
                s["state"] = {"turn_on": "on", "turn_off": "off", "start": "cleaning", "return_to_base": "returning", "media_play": "playing", "media_pause": "paused", "lock": "locked", "unlock": "unlocked"}.get(service.split("/")[1], s["state"])
                if "brightness_pct" in body:
                    s["attributes"]["brightness"] = round(body["brightness_pct"] * 2.55)
                a = s["attributes"]
                if "volume_level" in body:
                    a["volume_level"] = body["volume_level"]
                if "color_temp_kelvin" in body:
                    a.update(color_mode="color_temp", color_temp_kelvin=body["color_temp_kelvin"], hs_color=None)
                if "hs_color" in body:
                    a.update(color_mode="xy" if "xy" in a["supported_color_modes"] else "hs", color_temp_kelvin=None, hs_color=[v + 0.4 for v in body["hs_color"]])
                if "white" in body:
                    a.update(color_mode="white", hs_color=None)
                return self.answer(200, [])
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()

    def client(self, folder):
        token = folder / "ha-token"
        token.write_text("fake-secret\n")
        return house.House(lambda: f"http://127.0.0.1:{self.httpd.server_address[1]}", str(token))

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def settings(guest=None):
    def p(title, kind, guest_access=None, controls=(), **more):
        roles = {} if guest_access is None else {"guest": {"access": guest_access, "controls": list(controls)}}
        return {"title": title, "type": kind, "roles": roles, **more}
    every = ("power", "brightness", "tone", "color", "start", "dock", "play", "volume")
    return {
        "guest": {"on": True, "host": "tags.test", "bind": "127.0.0.1", "port": 443, "cert": "", "key": "", "renew": "", "old_hosts": [], "subnets": ["127.0.0.0/8"], "refuse": [], **(guest or {})},
        "panels": {
            "lamp": p("Lamp", "home", "control", ("power",), entities=["light.lamp"]),
            "desk": p("Desk", "home", "control", every, entities=[{"id": "light.desk_l", "name": "Left"}, {"id": "light.desk_r", "name": "Right"}]),
            "door": p("Door", "home", "control", every, entities=["lock.front_door", "light.lamp"]),  # by a mistake in the file
            "heat": p("Heat", "home", "control", every, entities=["switch.lab_heat", "switch.pendant_light"]),  # another
            "color": p("Reading", "home", "control", every, entities=[{"id": "light.reading", "name": "Reading"}, {"id": "light.strip", "name": "Strip"}, {"id": "light.lamp", "name": "Dim"}]),
            "robot": p("Vacuum", "home", "control", every, entities=["vacuum.robot"]),
            "front": p("Front Door", "home", "control", (*every, "lock", "unlock"), entities=[{"id": "lock.front_door", "name": "Front Door"}, "lock.back_door"], unlock=["lock.front_door"]),  # guests by another
            "tv": p("TV", "home", "control", ("power", "play", "volume"), entities=["media_player.tv"]),
            "printer": p("Printer", "printer", "view"), "server": p("Server", "server"), "note": p("Note", "note", "view", note="todo.md"),
        },
        "tags": {**{t: {"panel": n, "on": True} for t, n in ((LAMP, "lamp"), (DESK, "desk"), (LOCK, "door"), (HEAT, "heat"), (VACUUM, "robot"), (COLOR, "color"), (TV, "tv"), (FRONT, "front"),
                                                             (PRINTER, "printer"), (SERVER, "server"), (NOTE, "note"), (SPARE, None))},
                 OFF: {"panel": "lamp", "on": False}},
    }


class FakeSources:
    def __init__(self):
        class Now:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value, time.time(), False
        self.printer = Now({"gcode_state": "RUNNING", "subtask_name": "bracket", "mc_percent": 42, "mc_remaining_time": 75, "nozzle_temper": 219.6,
                            "nozzle_target_temper": 220, "bed_temper": 60, "bed_target_temper": 60, "print_error": 0})
        self.server = Now({"cpu": 0.07, "memory": 0.25, "disk": 0.51, "up": 200000})
        self.containers = Now([{"name": "web", "ok": True, "status": "Up 3 weeks"}, {"name": "secret-thing", "ok": False, "status": "Exited (1)"}])


def make(folder, guest=None):
    """(store, panels, fake house) with their files in folder."""
    s = store.Store(folder / "ar")
    s.home.mkdir(exist_ok=True)
    s.path.write_text(json.dumps(settings(guest)))
    fake = FakeHouse()
    return s, panels.Panels(s, fake.client(folder), FakeSources()), fake
