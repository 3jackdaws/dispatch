"""The owner's side of the camera page, on the companion site: server.py has checked the token, and for a POST the X-Notes-Viewer header.

  GET  /ar, /ar/t/<id>          the page; with a code's id, that one's panel at once
  GET  /ar/tags                 the codes, to print
  GET  /api/ar/state?t=<key>,.. as on the guest site
  GET  /api/ar/setup            the panels, the codes, and the guest site's state
  GET  /api/ar/choices          the devices and notes a panel can show
  POST /api/ar/act              {tag, item, action, value?, confirm?}
  POST /api/ar/unlock           {tag, item}: the first step of an unlock. {confirm, seconds}: act unlocks with that word, once, within those seconds
  POST /api/ar/panel            {id?, title, type, ..., roles, tag?}: a new panel or a changed one, and the code that is to show it
  POST /api/ar/panel/remove     {id}
  POST /api/ar/tag              {id, panel?, on?}: what a code shows, and whether it works
  POST /api/ar/tag/new          {panel}
  POST /api/ar/tag/replace      {id}: a new id in its place; the printed code stops working
  POST /api/ar/guest            {on}
  POST /api/ar/camera           how a phone's camera frames come (CAMERA), to the site's log
"""
import json
import logging

from .. import files
from . import guest, house, panels, store

BODY = 16 * 1024
CAMERA = {  # what a page may say about its camera: numbers, yes or no, and short names
    **dict.fromkeys(("screenW", "screenH", "innerW", "innerH", "angle", "windowAngle", "videoW", "videoH", "bitmapW", "bitmapH", "setW", "setH", "rate", "turn", "codeLies", "zoom", "zoomMin", "zoomMax", "drawnRate", "drawMs", "lookMs", "lookSize"), float),
    **dict.fromkeys(("installed", "mirrored"), bool), **dict.fromkeys(("why", "shape", "orientation", "facing", "camera", "agent", "turnBy", "shows", "cameras", "zoomBy"), str)}
log = logging.getLogger("notes_viewer")


def _choices(home):
    """{entity id: name}, of what a panel can show: lights, vacuums, TVs and speakers, locks, and the switches that aren't a device's own settings."""
    out = {}
    for s in home.all():
        entity = s.get("entity_id")
        if isinstance(entity, str) and store.ENTITY.fullmatch(entity) and entity.partition(".")[0] in ("light", "switch", "vacuum", "media_player", "lock"):
            out[entity] = str((s.get("attributes") or {}).get("friendly_name") or entity).strip()[:60]
    return out


def _note_ok(path):
    try:
        target = files.resolve(path)
        return target.is_file() and files.kind_of(target) in ("markdown", "text")
    except (OSError, files.Forbidden, files.NotFound):
        return False


class Owner:
    def __init__(self, shown=None, site=None):
        self.shown, self.site = shown or panels.shared, site or guest.shared
        self.store, self.house = self.shown.store, self.shown.house
        self.rates = guest.Rates({"camera": (30, 60)})

    def get(self, path, query):
        """(status, answer)"""
        if path == "/state":
            out = {}
            for key in list(dict.fromkeys(query.get("t", [""])[0].split(",")))[:guest.CODES]:
                if key:
                    out[key] = self._view(key)
            return 200, {"tags": out}
        if path == "/setup":
            data = self.store.read()
            shown = {}
            for pid, p in data["panels"].items():
                roles = {}
                for role in store.ROLES:
                    access, controls = store.grant(p, role)
                    roles[role] = {"access": access, "controls": list(controls)}
                shown[pid] = {**{k: p.get(k) for k in ("title", "type", "note")}, "entities": store.entities(p), "roles": roles}
            return 200, {"panels": shown, "tags": data["tags"], "guest": self.site.status(), "bases": self.store.bases(),
                         "controls": {d: list(c) for d, c in store.DOMAINS.items()}}
        if path == "/choices":
            try:
                known = _choices(self.house)
            except house.Unreachable:
                known = None
            notes = sorted(rel for rel, real, _ in files.walk() if files.kind_by_name(real) in ("markdown", "text"))[:500]
            return 200, {"entities": known and [{"id": e, "name": n, "guests": not store.risky(e) and not e.startswith("lock.")}
                                                for e, n in sorted(known.items(), key=lambda x: x[1].lower())], "notes": notes}
        return 404, {"error": "not found"}

    def _view(self, key):
        try:
            return self.shown.view("owner", key)
        except panels.Refused:
            if not store.ID.fullmatch(key):
                return None
            tag = self.store.read()["tags"].get(key)
            return {"unset": True, "off": bool(tag and tag.get("on") is not True and tag.get("panel"))}

    def post(self, path, raw, client):
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return 400, {"error": "expected JSON"}
        try:
            if path == "/unlock" or body.get("action") in store.LOCKING and path == "/act":
                return self._lock(path, body, client)
            if path == "/act":
                pid, entity = self.shown.act("owner", body.get("tag"), body.get("item"), body.get("action"), body.get("value"))
                log.info("camera page: %s from %s: %s on %s", body["action"], client, entity, pid)
                return 200, {"ok": True}
            if path == "/camera":
                return self._camera(body, client)
            change = {"/panel": self._panel, "/panel/remove": self._remove, "/tag": self._tag, "/tag/new": self._new, "/tag/replace": self._replace,
                      "/guest": self._guest}.get(path)
            if change is None:
                return 404, {"error": "not found"}
            answer = change(body)
            log.info("camera page: %s from %s: %s", path[1:], client, json.dumps(answer))
            return 200, answer
        except panels.Refused as e:
            return e.status, {"error": str(e)}
        except house.Unreachable:
            return 502, {"error": "Home Assistant can’t be reached, so nothing was saved."}
        except store.Bad as e:
            return 400, {"error": str(e)}

    def _lock(self, path, body, client):
        """Locking and unlocking, in two steps (panels.Panels.ask). Each request is logged, also one that is refused, but never the word."""
        what = "unlock asked about" if path == "/unlock" else body["action"]
        tag = body.get("tag") if isinstance(body.get("tag"), str) and store.ID.fullmatch(body["tag"]) else "no code"
        try:
            if path == "/unlock":
                pid, entity, word, seconds = self.shown.ask("owner", body.get("tag"), body.get("item"))
                answer = {"confirm": word, "seconds": seconds}
            else:
                pid, entity = self.shown.act("owner", body.get("tag"), body.get("item"), body["action"], body.get("value"), body.get("confirm"))
                answer = {"ok": True}
        except panels.Refused as e:
            log.warning("camera page: %s from %s: refused, on code %s: %s", what, client, tag, e)
            raise
        log.info("camera page: %s from %s: %s on %s", what, client, entity, pid)
        return 200, answer

    def _camera(self, body, client):
        said = {}
        for k, kind in CAMERA.items():
            v = body.get(k)
            if kind is float and isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e6 or kind is bool and isinstance(v, bool):
                said[k] = v
            elif kind is str and isinstance(v, str):
                said[k] = "".join(c for c in v if " " <= c <= "~")[:300 if k == "agent" else 40]
        if set(body) - set(CAMERA) or not said:
            return 400, {"error": "not camera details"}
        if self.rates.over(client, "camera"):
            return 429, {"error": "too many"}
        log.info("camera: %s", json.dumps(said))
        return 200, {"ok": True}

    # -- changes

    def _panel(self, body):
        old = self.store.read()["panels"].get(body.get("id")) if isinstance(body.get("id"), str) else None
        if body.get("id") is not None and old is None:
            raise store.Bad("That panel isn’t there any more.")
        known = {}
        if body.get("type") == "home":
            known = {**_choices(self.house), **{e["id"]: e["name"] for e in store.entities(old or {})}}  # the names it has stay
        panel = store.clean_panel(body, known, _note_ok)
        kept = [e["id"] for e in store.entities(panel) if e["id"].startswith("lock.") and isinstance((old or {}).get("unlock"), list) and e["id"] in old["unlock"]]
        if kept:
            panel["unlock"] = kept  # this page can't add one
        tag = body.get("tag")
        if tag is not None and not (isinstance(tag, str) and store.ID.fullmatch(tag)):
            raise store.Bad("That isn’t one of our codes.")

        def change(data):
            pid = body.get("id") or store.slug(panel["title"], data["panels"])
            data["panels"][pid] = panel
            if tag:
                data["tags"][tag] = {"panel": pid, "on": True}
            return {"id": pid}
        return self.store.change(change)

    def _remove(self, body):
        def change(data):
            if not isinstance(body.get("id"), str) or data["panels"].pop(body["id"], None) is None:
                raise store.Bad("That panel isn’t there any more.")
            for tag in data["tags"].values():
                if tag.get("panel") == body["id"]:
                    tag["panel"] = None
            return {"ok": True}
        return self.store.change(change)

    def _tag(self, body):
        def change(data):
            tid = body.get("id")
            if not isinstance(tid, str) or not store.ID.fullmatch(tid):
                raise store.Bad("That isn’t one of our codes.")
            tag = data["tags"].setdefault(tid, {"panel": None, "on": True})
            if "panel" in body:
                if body["panel"] is not None and (not isinstance(body["panel"], str) or body["panel"] not in data["panels"]):
                    raise store.Bad("That panel isn’t there any more.")
                tag["panel"] = body["panel"]
            if "on" in body:
                if not isinstance(body["on"], bool):
                    raise store.Bad("On or off.")
                tag["on"] = body["on"]
            return {"id": tid, **tag}
        return self.store.change(change)

    def _new(self, body):
        def change(data):
            if not isinstance(body.get("panel"), str) or body["panel"] not in data["panels"]:
                raise store.Bad("That panel isn’t there any more.")
            tid = store.new_id()
            data["tags"][tid] = {"panel": body["panel"], "on": True}
            return {"id": tid}
        return self.store.change(change)

    def _replace(self, body):
        def change(data):
            old = data["tags"].pop(body["id"], None) if isinstance(body.get("id"), str) else None
            if old is None:
                raise store.Bad("That code isn’t there any more.")
            tid = store.new_id()
            data["tags"][tid] = {**old, "on": True}
            return {"id": tid}
        return self.store.change(change)

    def _guest(self, body):
        if not isinstance(body.get("on"), bool) or len(body) != 1:
            raise store.Bad("On or off.")
        if body["on"]:
            why = self.site.missing(self.store.guest())
            if why:
                raise store.Bad(f"The guest site can’t be switched on. {why}")

        def change(data):
            data["guest"]["on"] = body["on"]
        self.store.change(change)
        self.site.look()
        return self.site.status()


shared = Owner()
