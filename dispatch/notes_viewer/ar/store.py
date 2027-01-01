"""The camera page's settings, ~/.config/dispatch/ar/panels.json (mode 600; NOTES_VIEWER_AR moves the folder): the panels, the codes
that show them, what each role may do, and the guest site. It may be edited by hand; every value is checked when it is used, and what
isn't right counts as not allowed.

  {"guest": {"on": false, "host": "tags.example.com", "bind": "<this Mac's LAN address>", "port": 8443, "cert": "...", "key": "...", "renew": "<command>",
             "old_hosts": [], "subnets": ["192.168.1.0/24"], "refuse": ["192.168.1.2"]},
   "sources": {"prometheus": "http://...", "node": "<instance>", "ssh": "<host>", "printer": "~/.local/bin/bambu-status"},
   "panels": {"desk-lamp": {"title", "type": "home", "entities": [{"id": "light.desk", "name": "Desk"}],
                            "roles": {"guest": {"access": "control", "controls": ["power"]}}},
              "front-door": {..., "entities": [{"id": "lock.front_door", ...}], "unlock": ["lock.front_door"]}},
   "tags": {"<id>": {"panel": "desk-lamp", "on": true}}}

"unlock" names the locks on a panel that the owner can lock and unlock there. It is only ever added by hand: without it a lock just shows its state,
whatever "roles" says, and the Set up page can't add it (it keeps one that is there).
"""
import copy
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
from pathlib import Path

HOME = Path(os.environ.get("NOTES_VIEWER_AR") or os.path.expanduser("~/.config/dispatch/ar"))
log = logging.getLogger("notes_viewer")

TYPES = ("home", "printer", "server", "mac", "note")  # mac: the one this runs on
ACCESS = ("hidden", "view", "control")
CONTROLS = {"power": ("on", "off"), "brightness": ("brightness",), "tone": ("tone",), "color": ("color",), "start": ("start",), "dock": ("dock",),
            "play": ("play", "pause"), "volume": ("volume",)}  # control -> its actions
# What there is for each kind of entity. A lock is in here without a control, as none can be given to a role: see unlocks()
DOMAINS = {"light": ("power", "brightness", "tone", "color"), "switch": ("power",), "vacuum": ("start", "dock"), "media_player": ("power", "play", "volume"), "lock": (), "sensor": (), "binary_sensor": ()}

LOCKING = ("lock", "unlock")  # a lock's actions. There is none to open (unlatch) a door

# A role, and what the settings can't give it. To add one: a line here, and a way to tell who has it (as guest.py and routes.py do)
#   default  what it may do on a panel that doesn't say
#   types    the types of panel it can ever see
#   locks    whether it can see a panel with a lock on it
#   unlocks  whether it can lock and unlock what a panel's "unlock" names
#   risky    whether it can control what risky() names
ROLES = {
    "guest": {"default": "hidden", "types": ("home", "printer", "server"), "locks": False, "unlocks": False, "risky": False},
    "owner": {"default": "control", "types": TYPES, "locks": True, "unlocks": True, "risky": True},
}

ID_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # none that look alike
ID_LENGTH = 12  # 59 bits
ID = re.compile(rf"[{ID_LETTERS}]{{{ID_LENGTH}}}")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
ENTITY = re.compile(r"([a-z_]+)\.[a-z0-9_]{1,120}")
HOST = re.compile(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*")
DEFAULT = {"guest": {"on": False, "host": "", "bind": "", "port": 8443, "cert": "", "key": "", "renew": "", "old_hosts": [], "subnets": [], "refuse": []},
           "sources": {}, "panels": {}, "tags": {}}

RISKY = re.compile(r"heat|boiler|furnace|thermostat|climate|kettle|oven|stove|grill|iron|dryer|washer|fridge|freezer|pump|water|valve|"
                   r"electric|panel|breaker|relay|plug|outlet|socket|garage|door_opener|gate|lock|alarm|siren|camera|cam\d|detect|motion|"
                   r"record|snapshot|router|modem|network|wifi|poe|server|filter|charger|sensor|_led$|child|dnd")
SAFE_SWITCH = re.compile(r"light|lamp|pendant|overhead|chandelier|lantern|(^|_)fan($|_)")


class Bad(ValueError):
    """A change that can't be made; its text is for the page."""


def risky(entity):
    """True for what a guest may never switch. A switch can be anything, so it has to look like a light or a fan as well."""
    domain, _, name = entity.partition(".")
    if domain == "vacuum":
        return False
    return bool(RISKY.search(name)) or (domain == "switch" and not SAFE_SWITCH.search(name))


def new_id():
    return "".join(secrets.choice(ID_LETTERS) for _ in range(ID_LENGTH))


# ---- reading a panel


def entities(panel):
    """[{"id", "name"}] of a panel, without those of a kind there is nothing for."""
    out = []
    for e in panel.get("entities") or [] if isinstance(panel.get("entities"), list) else []:
        e = e if isinstance(e, dict) else {"id": e}
        m = ENTITY.fullmatch(e.get("id")) if isinstance(e.get("id"), str) else None
        if m and m[1] in DOMAINS:
            out.append({"id": e["id"], "name": str(e.get("name") or "")[:60]})
    return out


def grant(panel, role):
    """(access, controls) of a role on a panel: what the settings say, within what the role can ever have. Anything unclear is hidden."""
    can = ROLES.get(role)
    if can is None or not isinstance(panel, dict) or panel.get("type") not in can["types"]:
        return "hidden", ()
    if not can["locks"] and any(e["id"].startswith("lock.") for e in entities(panel)):
        return "hidden", ()
    roles = panel.get("roles")
    said = roles.get(role) if isinstance(roles, dict) else None
    if said is None:
        return can["default"], tuple(CONTROLS) if can["default"] == "control" else ()
    access = said.get("access") if isinstance(said, dict) else None
    if access not in ACCESS:
        return "hidden", ()
    given = said.get("controls")
    return access, tuple(c for c in CONTROLS if isinstance(given, list) and c in given) if access == "control" else ()


def controls(panel, role, entity):
    """The controls a role has on one entity of a panel."""
    if not ROLES.get(role, {}).get("risky") and risky(entity):
        return ()
    domain = entity.partition(".")[0]
    return tuple(c for c in grant(panel, role)[1] if c in DOMAINS.get(domain, ()))


def unlocks(panel, role, entity):
    """Whether a role may lock and unlock this lock on this panel: the panel has to name it, and the role has to be one that ever can."""
    can, named = ROLES.get(role) or {}, panel.get("unlock")
    return can.get("locks") is True and can.get("unlocks") is True and entity.startswith("lock.") and isinstance(named, list) and entity in named and \
        any(e["id"] == entity for e in entities(panel)) and grant(panel, role)[0] == "control"


# ---- the file


class Store:
    def __init__(self, home=None):
        self.home = Path(home or HOME)
        self.path = self.home / "panels.json"
        self.lock = threading.RLock()
        self._stamp, self._data = None, copy.deepcopy(DEFAULT)

    def read(self):
        """The settings as they are in the file now; not to be changed. A file that can't be read leaves them as they were, but with the
        guest site off."""
        with self.lock:
            try:
                st = os.stat(self.path)
                stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
            except FileNotFoundError:
                stamp = "none"
            except OSError:
                stamp = "unreadable"
            if stamp == self._stamp:
                return self._data
            if stamp == "none":
                self._data = copy.deepcopy(DEFAULT)
            else:
                try:
                    with open(self.path, encoding="utf-8") as f:
                        self._data = self._tidy(json.load(f))
                except (OSError, ValueError) as e:
                    log.error("can't read %s: %s", self.path, e)
                    self._data = {**self._data, "guest": {**self._data["guest"], "on": False}}
            self._stamp = stamp
            return self._data

    @staticmethod
    def _tidy(data):
        if not isinstance(data, dict):
            raise ValueError("not an object")
        out = {k: {**v, **(data[k] if isinstance(data.get(k), dict) else {})} for k, v in copy.deepcopy(DEFAULT).items()}
        for group in ("panels", "tags"):
            out[group] = {k: v for k, v in out[group].items() if isinstance(v, dict)}
        return out

    def change(self, change):
        """change(data) on a copy, then saved. Raises Bad for a file that can't be read, so that a mistake made by hand isn't lost."""
        with self.lock:
            self._stamp = None
            data = copy.deepcopy(self.read())
            if self.path.exists():
                try:
                    json.loads(self.path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    raise Bad("panels.json on the Mac has a mistake in it, so nothing can be saved. Correct it first.") from None
            out = change(data)
            self.home.mkdir(parents=True, exist_ok=True)
            os.chmod(self.home, 0o700)
            tmp = self.path.with_suffix(".tmp")
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1, ensure_ascii=False)
            os.replace(tmp, self.path)
            self._stamp = None
            return out

    # -- the address in the codes

    def guest(self):
        """The guest site's settings, each checked: a wrong one is left out (and without a host it doesn't run)."""
        g = self.read()["guest"]
        host = g["host"].strip().lower() if isinstance(g["host"], str) else ""
        port = g["port"] if isinstance(g["port"], int) and not isinstance(g["port"], bool) and 0 < g["port"] < 65536 else 8443
        olds = [h.strip().lower() for h in g["old_hosts"] if isinstance(h, str)] if isinstance(g["old_hosts"], list) else []
        name = re.compile(HOST.pattern + r"(:\d{1,5})?")
        try:
            bind = ipaddress.IPv4Address(g["bind"]) if isinstance(g["bind"], str) else None
        except ValueError:
            bind = None
        return {"on": g["on"] is True, "host": host if HOST.fullmatch(host) else "", "port": port,
                "bind": str(bind) if bind and not bind.is_unspecified else "",  # one address of this Mac, never all of them
                "renew": os.path.expanduser(g["renew"]) if isinstance(g["renew"], str) else "",
                "cert": os.path.expanduser(g["cert"]) if isinstance(g["cert"], str) else "",
                "key": os.path.expanduser(g["key"]) if isinstance(g["key"], str) else "",
                "old_hosts": [h for h in olds if name.fullmatch(h)],
                "subnets": _nets(g["subnets"]), "refuse": _nets(g["refuse"])}

    def bases(self):
        """The addresses our codes start with: the one for new codes first, then the ones of before."""
        g = self.guest()
        now = [f"https://{authority(g)}"] if g["host"] else []
        return now + [f"https://{h}" for h in g["old_hosts"]]


def authority(g):
    return g["host"] + ("" if g["port"] == 443 else f":{g['port']}")


def _nets(given):
    out = []
    for n in given if isinstance(given, list) else []:
        try:
            out.append(ipaddress.ip_network(n, strict=False))
        except (ValueError, TypeError):
            log.warning("camera page: %r isn't a network", n)
    return out


# ---- changes from the owner's page


def _title(value):
    title = re.sub(r"\s+", " ", value).strip() if isinstance(value, str) else ""
    if not 0 < len(title) <= 60:
        raise Bad("Give it a name of at most 60 characters.")
    return title


def clean_panel(body, known, note_ok):
    """A panel as the page sent it, checked. known: {entity id: name} from Home Assistant; note_ok(path) whether that note can be shown."""
    kind = body.get("type")
    if kind not in TYPES:
        raise Bad("Choose what it shows.")
    panel = {"title": _title(body.get("title")), "type": kind}
    if kind == "home":
        ids = body.get("entities")
        if not isinstance(ids, list) or not 0 < len(ids) <= 8 or not all(isinstance(i, str) for i in ids):
            raise Bad("Choose one to eight devices.")
        if any(i not in known for i in ids):
            raise Bad("Home Assistant has no such device to show here.")
        panel["entities"] = [{"id": i, "name": known[i]} for i in dict.fromkeys(ids)]
    if kind == "note":
        if not isinstance(body.get("note"), str) or not note_ok(body["note"]):
            raise Bad("Choose a note.")
        panel["note"] = body["note"]
    roles = body.get("roles")
    if not isinstance(roles, dict) or set(roles) - set(ROLES):
        raise Bad("Say what each role may do.")
    panel["roles"] = {}
    for role, said in roles.items():
        if not isinstance(said, dict) or said.get("access") not in ACCESS or not isinstance(said.get("controls", []), list) or \
                any(c not in CONTROLS for c in said.get("controls", [])):
            raise Bad("Say what each role may do.")
        panel["roles"][role] = {"access": said["access"], "controls": [c for c in CONTROLS if c in said.get("controls", [])]}
        got = grant(panel, role)
        if said["access"] != "hidden" and got[0] == "hidden":
            raise Bad("Notes, locks and this Mac can't be shown to guests.")
        if role != "owner" and said["access"] == "control":
            no = [e["name"] or e["id"] for e in entities(panel) if DOMAINS[e["id"].partition(".")[0]] and risky(e["id"])]
            if no:
                raise Bad(f"Guests can't control {', '.join(no)}. Let them view only, or leave it out.")
    return panel


def slug(title, taken):
    base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "panel"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


shared = Store()
