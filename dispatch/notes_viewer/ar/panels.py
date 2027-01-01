"""A panel as a role sees it, and its actions. Both sites, for every request, come through here: resolve() finds the panel for a code and
checks the role, view() has only what that role may see, and act() does only what it may do, on that panel's own things."""
import hashlib
import hmac
import secrets
import threading
import time

from .. import files
from . import house, mac, sources, store

STALE_S = 20  # a value older than this is marked
NOTE_MAX = 64 * 1024
COLORED = {"hs", "xy", "rgb", "rgbw", "rgbww"}  # Home Assistant's color modes with a color
PLAYER = {"on": 128, "off": 256, "volume": 4, "play": 16384, "pause": 1}  # action -> Home Assistant's feature bit for it (MediaPlayerEntityFeature)
PLAYER_OFF = ("off", "standby")
TURNS = {"lock": ("unlocked", "jammed", "open"), "unlock": ("locked", "jammed")}  # a lock's action -> the states it can be done in
CONFIRM_S = 8  # seconds to say yes to an unlock
UNREACHABLE = {"home": "Home Assistant can’t be reached", "printer": "The printer can’t be reached", "server": "The server can’t be reached", "mac": "The Mac’s figures can’t be read"}


class Refused(Exception):
    def __init__(self, status, text):
        super().__init__(text)
        self.status = status


def item_key(panel_id, entity):
    """What a page calls one of a panel's things. It has no entity id in it, and is no use on another panel."""
    return hashlib.sha256(f"{panel_id}/{entity}".encode()).hexdigest()[:10]


class Panels:
    def __init__(self, settings=None, home=None, where=None):
        self.store = settings or store.shared
        self.house = home or house.shared
        self.sources = where or sources.Sources(lambda: self.store.read()["sources"])
        self.mac = house.Kept(mac.Mac().read, 5, 2.5)
        self.asked, self.asking = {}, threading.Lock()  # lock -> (the word for the one unlock that was asked about, the panel, until when)

    # -- what a code leads to

    def resolve(self, role, key):
        """(panel id, panel) for a code's id. Refused, always in the same way, when there is no such code, it is switched off, or the role may not see its panel: a guest isn't told which."""
        data = self.store.read()
        tag = data["tags"].get(key) if isinstance(key, str) and store.ID.fullmatch(key) else None
        if tag is None or tag.get("on") is not True:
            raise Refused(404, "not available")
        pid = tag.get("panel")
        panel = data["panels"].get(pid) if isinstance(pid, str) else None
        if panel is None or store.grant(panel, role)[0] == "hidden":
            raise Refused(404, "not available")
        return pid, panel

    def view(self, role, key):
        pid, panel = self.resolve(role, key)
        out = {"title": str(panel.get("title") or "")[:60], "type": panel["type"], "items": [], "rows": []}
        if role == "owner":
            out["panel"] = pid
        status = getattr(self, "_" + panel["type"])(role, pid, panel, out)  # (when the oldest value was read, whether reading failed)
        if status:
            at, failed = status
            if at is None:
                out["state"], out["said"] = ("error", UNREACHABLE[panel["type"]]) if failed else ("loading", "Reading…")
            else:
                age = max(0, time.time() - at)
                out["age"] = round(age)
                out["state"] = "stale" if age > STALE_S or failed else "ok"
                if out["state"] == "stale":
                    out["said"] = f"{UNREACHABLE[panel['type']]}. From {ago(age)} ago" if failed else f"From {ago(age)} ago"
        return out

    def _home(self, role, pid, panel, out):
        oldest, failed, entities = None, False, store.entities(panel)
        missing = False
        for e in entities:
            state, at, bad = self.house.state(e["id"])
            failed = failed or bad
            if at:
                oldest = at if oldest is None else min(oldest, at)
            else:
                missing = True
            state = state or {}
            attributes = state.get("attributes") or {}
            domain = e["id"].partition(".")[0]
            word = state.get("state") if isinstance(state.get("state"), str) else "unavailable" if at else None
            gone = word in ("unavailable", "unknown")
            item = {"key": item_key(pid, e["id"]), "kind": domain, "name": "" if len(entities) == 1 else e["name"] or domain, "state": word,
                    "controls": [] if gone or word is None else list(store.controls(panel, role, e["id"]))}
            if domain == "lock" and not gone and word is not None and store.unlocks(panel, role, e["id"]):
                item["controls"] = list(store.LOCKING)
            if domain == "light":
                can = able(attributes)
                item["controls"] = [c for c in item["controls"] if c == "power" or c in can]
                item.update(colors(attributes, can, word))
                if isinstance(attributes.get("brightness"), (int, float)):
                    item["brightness"] = max(1, round(attributes["brightness"] / 2.55))
            if domain == "media_player":
                can = playable(attributes, word)
                item["controls"] = [c for c in item["controls"] if can & set(store.CONTROLS[c])]
                item.update(playing(attributes, word))
            if isinstance(attributes.get("battery_level", attributes.get("battery")), (int, float)) and domain == "vacuum":
                item["battery"] = round(attributes.get("battery_level", attributes.get("battery")))
            if domain in ("sensor", "binary_sensor") and isinstance(attributes.get("unit_of_measurement"), str):
                item["unit"] = attributes["unit_of_measurement"]
            out["items"].append(item)
        if not entities:
            return None, True
        return (None if missing else oldest), failed

    def _printer(self, role, pid, panel, out):
        p, at, failed = self.sources.printer.get()
        if p:
            state = p.get("gcode_state")
            busy = state in ("RUNNING", "PAUSE", "PREPARE")
            out["rows"].append({"label": "State", "value": sources.PRINTING.get(state, str(state or "Unknown").capitalize()),
                                "tone": "bad" if state == "FAILED" or p.get("print_error") else "ok" if busy else ""})
            if p.get("subtask_name"):
                out["rows"].append({"label": "Job", "value": str(p["subtask_name"])[:80]})
            if busy or state == "FINISH":
                done = number(p.get("mc_percent"))
                out["rows"].append({"label": "Progress", "value": f"{done:.0f}%", "bar": done / 100})
            if busy:
                out["rows"].append({"label": "Time left", "value": ago(number(p.get("mc_remaining_time")) * 60)})
            for label, k in (("Nozzle", "nozzle"), ("Bed", "bed")):
                target = number(p.get(f"{k}_target_temper"))
                out["rows"].append({"label": label, "value": f"{number(p.get(f'{k}_temper')):.0f} °C" + (f" of {target:.0f}" if target else "")})
        return at or None, failed

    def _server(self, role, pid, panel, out):
        s, at, failed = self.sources.server.get()
        if s:
            for label, k in (("CPU", "cpu"), ("Memory", "memory"), ("Disk", "disk")):
                out["rows"].append({"label": label, "value": f"{s[k]:.0%}", "bar": s[k], "tone": "bad" if s[k] > 0.92 else ""})
            out["rows"].append({"label": "Up for", "value": ago(s["up"])})
        boxes, _, lost = self.sources.containers.get()
        if boxes is not None:
            bad = [b for b in boxes if not b["ok"]]
            out["rows"].append({"label": "Containers", "value": f"{len(boxes) - len(bad)} of {len(boxes)} running" + (" (old)" if lost else ""),
                                "tone": "bad" if bad else "ok"})
            if role == "owner":
                out["list"] = [{"name": b["name"], "value": b["status"], "tone": "ok" if b["ok"] else "bad"} for b in sorted(boxes, key=lambda b: (b["ok"], b["name"]))]
        elif lost:
            out["rows"].append({"label": "Containers", "value": "can’t be read", "tone": "bad"})
        return at or None, failed

    def _mac(self, role, pid, panel, out):
        m, at, failed = self.mac.get()
        if m:
            out["rows"] = mac.rows(m, ago)
        return at or None, failed

    def _note(self, role, pid, panel, out):
        try:
            target = files.resolve(str(panel.get("note") or ""))
            kind = files.kind_of(target) if target.is_file() else ""
            if kind not in ("markdown", "text"):
                raise files.NotFound("not a note")
            with open(target, encoding="utf-8", errors="replace") as f:
                text = f.read(NOTE_MAX + 1)
        except (OSError, files.Forbidden, files.NotFound):
            out["state"], out["said"] = "error", "The note isn’t there any more"
            return None
        out["note"] = {"text": text[:NOTE_MAX], "path": files.rel_of(target), "markdown": kind == "markdown", "cut": len(text) > NOTE_MAX}
        out["state"] = "ok"
        return None

    # -- the actions

    def ask(self, role, key, item):
        """The first step of an unlock: (panel id, lock, word, seconds). The word is good for one unlock of that lock within those seconds; a new one ends it."""
        pid, panel, entity = self._thing(role, key, item)
        self._can_turn(role, panel, entity, "unlock")
        word = secrets.token_urlsafe(24)
        with self.asking:
            self.asked[entity] = word, pid, time.monotonic() + CONFIRM_S
        return pid, entity, word, CONFIRM_S

    def _can_turn(self, role, panel, entity, action):
        """Refused unless this role may do this to this lock, and its state was just read and is one that it can be done in."""
        if action not in store.LOCKING or not store.unlocks(panel, role, entity):
            raise Refused(403, "That isn’t allowed here.")
        state, at, failed = self.house.state(entity)
        if not at or failed or time.time() - at > STALE_S:
            raise Refused(502, "The lock’s state can’t be read now, so nothing was done.")
        word = (state or {}).get("state")
        if word not in TURNS[action]:
            raise Refused(409, f"The lock says “{word if isinstance(word, str) else 'unknown'}”, so nothing was done.")

    def _turn(self, role, pid, panel, entity, action, value, confirm):
        """Locks, or unlocks with the word from ask(). Once: nothing here tries again."""
        if action == "unlock":
            with self.asking:  # the word is used up, whatever comes of it
                word, where, until = self.asked.pop(entity, ("", None, 0))
            if not (word and isinstance(confirm, str) and hmac.compare_digest(word.encode(), confirm.encode()) and where == pid and time.monotonic() < until):
                raise Refused(409, "That took too long, or wasn’t confirmed. Nothing was unlocked.")
        if value is not None:
            raise Refused(400, "That takes no value.")
        self._can_turn(role, panel, entity, action)
        try:
            self.house.call(entity, action)
        except house.Unreachable:
            self.house.again(entity)
            raise Refused(502, f"Home Assistant didn’t confirm the {action}. Look at the lock before you try again.") from None

    def _thing(self, role, key, item):
        """(panel id, panel, entity) of a thing on a code's panel that this role may control, or Refused."""
        pid, panel = self.resolve(role, key)
        if panel["type"] != "home" or store.grant(panel, role)[0] != "control":
            raise Refused(403, "This can only be looked at.")
        entity = next((e["id"] for e in store.entities(panel) if item_key(pid, e["id"]) == item), None)
        if entity is None:
            raise Refused(404, "That isn’t on this panel.")
        return pid, panel, entity

    def act(self, role, key, item, action, value=None, confirm=None):
        """Does one action, or Refused. The panel, the thing and the action are looked up here and never taken from the page. confirm: ask()'s word, for an unlock."""
        pid, panel, entity = self._thing(role, key, item)
        if entity.startswith("lock."):
            if not isinstance(action, str) or action not in store.LOCKING or not store.unlocks(panel, role, entity):
                raise Refused(403, "That isn’t allowed here.")
            self._turn(role, pid, panel, entity, action, value, confirm)
            return pid, entity
        if not any(action in store.CONTROLS[c] for c in store.controls(panel, role, entity)):
            raise Refused(403, "That isn’t allowed here.")
        if entity.startswith("media_player."):
            state, at, _ = self.house.state(entity)
            if not at:
                raise Refused(502, "Home Assistant can’t be reached.")
            state = state or {}
            if action not in playable(state.get("attributes") or {}, state.get("state")):
                raise Refused(409, "It can’t do that now.")
        if action == "volume":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
                raise Refused(400, "The volume is 0 to 100.")
        elif action == "brightness":
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 100:
                raise Refused(400, "The brightness is 1 to 100.")
        elif action in ("tone", "color"):
            state, at, _ = self.house.state(entity)
            if not at:
                raise Refused(502, "Home Assistant can’t be reached.")
            value = checked(action, value, (state or {}).get("attributes") or {})
        elif value is not None:
            raise Refused(400, "That takes no value.")
        try:
            self.house.call(entity, action, value)
        except house.Unreachable:
            raise Refused(502, "Home Assistant didn’t do it.") from None
        return pid, entity


def able(attributes):
    """What a light can do, by its supported_color_modes: brightness, tone (a white from warm to cool, or its own white lamps) and color."""
    modes = attributes.get("supported_color_modes")
    modes = {m for m in modes if isinstance(m, str)} if isinstance(modes, (list, tuple)) else set()
    out = {"brightness"} if modes - {"onoff", "unknown"} else set()
    if modes & {"color_temp", "white"}:
        out.add("tone")
    if modes & COLORED:
        out.add("color")
    return out


def playable(attributes, word):
    """The actions a TV or speaker can do as it is now. Many a TV can't be turned on through Home Assistant, and then "on" is never there."""
    if word in (None, "unavailable", "unknown"):
        return set()
    features = attributes.get("supported_features")
    features = features if isinstance(features, int) else 0
    can = {a for a, bit in PLAYER.items() if features & bit}
    can -= {"on"} if word not in PLAYER_OFF else set(PLAYER) - {"on"}
    return can if {"play", "pause"} <= can else can - {"play", "pause"}


def playing(attributes, word):
    """What a TV or speaker shows: what is playing, its source and its volume, and whether only its own remote can turn it on. Never its picture's
    address, which has a token in it, nor the list of its sources."""
    out = {}
    features = attributes.get("supported_features")
    if isinstance(features, int) and features & PLAYER["off"] and not features & PLAYER["on"]:
        out["remote"] = True
    if word in (None, "unavailable", "unknown", *PLAYER_OFF):
        return out
    for k, name in (("playing", "media_title"), ("source", "source")):
        if isinstance(attributes.get(name), str) and attributes[name].strip():
            out[k] = " ".join(attributes[name].split())[:80]
    if "source" not in out and isinstance(attributes.get("app_name"), str) and attributes["app_name"].strip():
        out["source"] = " ".join(attributes["app_name"].split())[:80]
    if isinstance(attributes.get("volume_level"), (int, float)):
        out["volume"] = min(100, max(0, round(number(attributes["volume_level"]) * 100)))
        out["muted"] = attributes.get("is_volume_muted") is True
    return out


def kelvins(attributes):
    """[warmest, coolest] of a light that can change its white's tone, else None."""
    if "color_temp" not in (attributes.get("supported_color_modes") or ()):
        return None
    low, high = (round(number(attributes.get(f"{k}_color_temp_kelvin"))) for k in ("min", "max"))
    return [low, high] if 1000 <= low < high <= 12000 else [2000, 6500]


def colors(attributes, can, word):
    """A light's color or tone now, and the range of its tones."""
    out = {}
    if "tone" in can:
        out["kelvins"], out["white"] = kelvins(attributes), "white" in attributes["supported_color_modes"]
    mode = attributes.get("color_mode")
    if word != "on" or not can & {"tone", "color"}:
        return out
    out["mode"] = "tone" if mode == "color_temp" else "white" if mode == "white" else "color" if mode in COLORED else None
    if mode == "color_temp" and number(attributes.get("color_temp_kelvin")):
        out["kelvin"] = round(number(attributes["color_temp_kelvin"]))
    hs = attributes.get("hs_color")
    if isinstance(hs, (list, tuple)) and len(hs) == 2:
        out["hs"] = [round(number(v)) for v in hs]
    return out


def checked(action, value, attributes):
    """The value of a tone or color for a light with these attributes, or Refused."""
    if action not in able(attributes):
        raise Refused(403, "That light can’t do that.")
    if action == "tone":
        if value == "white" and "white" in attributes["supported_color_modes"]:
            return value
        limits = kelvins(attributes)
        if limits is None:
            raise Refused(400, "That light has one white.")
        if isinstance(value, bool) or not isinstance(value, int) or not limits[0] <= value <= limits[1]:
            raise Refused(400, f"The tone is {limits[0]} to {limits[1]} kelvin.")
        return value
    if not isinstance(value, list) or len(value) != 2 or any(isinstance(v, bool) or not isinstance(v, int) for v in value) or not (0 <= value[0] <= 360 and 0 <= value[1] <= 100):
        raise Refused(400, "A color is a hue of 0 to 360 and a saturation of 0 to 100.")
    return value


def number(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def ago(seconds):
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60} min"
    return f"{s // 86400} d {s % 86400 // 3600} h"


shared = Panels()
