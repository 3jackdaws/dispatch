"""Hold to talk from the keyboard: the service's half. While the chosen keys are held, an endpoint's microphone listens at
once, with no wake phrase, and letting go sends what was said, as the phone's talk button does (pipeline.py, hold_down).

The keys are watched by the menu bar's process (hold_key_mac.py), which says here only that they went down, are still down
or were let go (POST /v1/hold-key/press): which other keys are pressed never leaves it. This module has the setting (the
config's hold_key), what a set of keys may be, where the words go, and the routes.

  "hold_key": {"enabled": false, "keys": ["AltRight"], "endpoint": "", "action": ""}

keys: one or more modifiers by themselves, or modifiers with one other key, by the browser's names for them (the page's
recorder has them from KeyboardEvent.code). endpoint: a room's id, or "" for the first. action: what a wake phrase could
start there, or "" for what the endpoint's first agent wake phrase ("Computer") does.
"""
import time

from . import endpoints
from .log import get

log = get("hold-key")

DEFAULT = {"enabled": False, "keys": ["AltRight"], "endpoint": "", "action": ""}
RECORDING_SEC = 15.0  # while the page records new keys, a press starts nothing; this long after it last said so
STEPS = {"down": "key-down", "still": "key-still", "up": "key-up", "cancel": "key-cancel"}  # press -> the pipeline's command

# name -> (macOS virtual keycode, its bit in an event's flags (IOLLEvent.h's NX_DEVICE... masks), as shown). The order is macOS's.
MODIFIERS = {
    "Fn": (63, 0x800000, "Fn"),
    "ControlLeft": (59, 0x1, "Left Control"), "ControlRight": (62, 0x2000, "Right Control"),
    "AltLeft": (58, 0x20, "Left Option"), "AltRight": (61, 0x40, "Right Option"),
    "ShiftLeft": (56, 0x2, "Left Shift"), "ShiftRight": (60, 0x4, "Right Shift"),
    "MetaLeft": (55, 0x8, "Left Command"), "MetaRight": (54, 0x10, "Right Command"),
}
CARBON = {"Control": 0x1000, "Alt": 0x800, "Shift": 0x200, "Meta": 0x100}  # a shortcut's modifiers: either side
SHOWN = {"Control": "Control", "Alt": "Option", "Shift": "Shift", "Meta": "Command"}

FUNCTION = {f"F{n}": code for n, code in enumerate(
    (122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113, 106, 64, 79, 80, 90), 1)}
KEYS = {  # the other keys, by where they are on a US keyboard
    **{f"Key{c}": code for c, code in zip("ASDFHGZXCVBQWERYTOUIPLJKNM", (
        0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17, 31, 32, 34, 35, 37, 38, 40, 45, 46))},
    **{f"Digit{c}": code for c, code in zip("1234567890", (18, 19, 20, 21, 23, 22, 26, 28, 25, 29))},
    "Equal": 24, "Minus": 27, "BracketRight": 30, "BracketLeft": 33, "Quote": 39, "Semicolon": 41, "Backslash": 42,
    "Comma": 43, "Slash": 44, "Period": 47, "Backquote": 50, "Space": 49, "Enter": 36, "Tab": 48, "Backspace": 51,
    "ArrowLeft": 123, "ArrowRight": 124, "ArrowDown": 125, "ArrowUp": 126, "Home": 115, "End": 119, "PageUp": 116,
    "PageDown": 121, "Delete": 117, **FUNCTION}
NAMES = {"Equal": "=", "Minus": "-", "BracketRight": "]", "BracketLeft": "[", "Quote": "'", "Semicolon": ";",
         "Backslash": "\\", "Comma": ",", "Slash": "/", "Period": ".", "Backquote": "`", "Enter": "Return",
         "Backspace": "Delete", "Delete": "Forward Delete", "ArrowLeft": "Left Arrow", "ArrowRight": "Right Arrow",
         "ArrowUp": "Up Arrow", "ArrowDown": "Down Arrow", "PageUp": "Page Up", "PageDown": "Page Down"}


def side(name):
    """"AltRight" -> "Alt"."""
    return name.removesuffix("Left").removesuffix("Right")


def clean_keys(keys):
    """The keys to save, in macOS's order, from the ones pressed together. ValueError, in words for the page, for keys that
    can't be held to talk."""
    if not isinstance(keys, list) or not keys:
        raise ValueError("press one or more keys")
    keys = list(dict.fromkeys(str(k) for k in keys))
    mods, others = [m for m in MODIFIERS if m in keys], [k for k in keys if k not in MODIFIERS]
    if "Escape" in others or "CapsLock" in others or any(k not in KEYS for k in others):
        raise ValueError("that key can't be used: try a modifier such as Right Option, or a combination such as Control Option Space")
    if not others:
        return mods
    if len(others) > 1:
        raise ValueError("use modifiers with only one other key")
    if "Fn" in mods:
        raise ValueError("Fn works only by itself or with other modifiers")
    sides = {side(m) for m in mods}
    if others[0] not in FUNCTION:
        if not sides & {"Control", "Meta"}:
            raise ValueError("that types something: add Control or Command")
        if not sides & {"Control", "Alt"}:
            raise ValueError("Command with one key is how apps do copy, paste and the like: add Control or Option")
    return mods + others


def label(keys):
    """How a set of keys is written: "Right Option", "Control + Option + Space" (a shortcut takes either side)."""
    if all(k in MODIFIERS for k in keys):
        return " + ".join(MODIFIERS[k][2] for k in keys)
    out = [SHOWN[side(k)] if k in MODIFIERS else NAMES.get(k, k.removeprefix("Key").removeprefix("Digit")) for k in keys]
    return " + ".join(dict.fromkeys(out))


def places(cfg):
    """Where hold to talk may go: each endpoint with a microphone on this Mac, and what it may start -> [{id, name,
    default, actions: [{action, label}]}]. A phone's microphone is only there while its page is open."""
    out = []
    for ep in cfg["endpoints"]:
        if endpoints.is_web(ep):
            continue
        phrases = [w for w in endpoints.wake_phrases_for(ep, cfg["voice"]["wake_phrases"])
                   if endpoints.allowed(ep["permissions"], w["action"])[0]]
        actions = {}
        for w in phrases:
            actions.setdefault(w["action"], []).append(f"“{w['phrase']}”")
        for action in ("type", "home", "ask"):
            if endpoints.allowed(ep["permissions"], action)[0]:
                actions.setdefault(action, [])
        # the first agent's, as "Computer" is; an endpoint without one: whatever its first wake phrase does
        first = next((w for w in phrases if endpoints.capability(w["action"]) == "agent"), phrases[0] if phrases else None)
        out.append({"id": ep["id"], "name": ep["name"], "default": first["action"] if first else next(iter(actions), None),
                    "actions": [{"action": a, "phrases": said} for a, said in actions.items()]})
    return out


def target(cfg):
    """(endpoint id, action) that the setting names now. ValueError, in words, when it names what is gone or not allowed:
    another room is never used in its place."""
    want, found = cfg["hold_key"], places(cfg)
    if not found:
        raise ValueError("no endpoint has a microphone on this Mac")
    place = next((p for p in found if p["id"] == want["endpoint"]), None) if want["endpoint"] else found[0]
    if place is None:
        raise ValueError("its endpoint is gone: choose another")
    action = want["action"] or place["default"]
    ep = next(e for e in cfg["endpoints"] if e["id"] == place["id"])
    if not action or not endpoints.allowed(ep["permissions"], action)[0]:
        raise ValueError(f"{place['name']} may not do that: choose another action")
    return place["id"], action


class HoldKey:
    """The setting and the press under way, for the service (svc)."""

    def __init__(self, svc):
        self.svc = svc
        self.recording_until = 0.0
        self.app = None  # {state, message}: what the menu bar's process last said of the keys (hold_key_mac.py)
        self.eid = None  # the endpoint of the press under way

    def recording(self):
        return time.monotonic() < self.recording_until

    def info(self):
        """For /status: the page's settings, and what the menu bar's process has to watch for."""
        cfg = self.svc.config.get()
        want, keys, problem = cfg["hold_key"], [], None
        try:
            keys = clean_keys(want["keys"])  # (the file may be edited by hand)
            target(cfg)
        except ValueError as e:
            problem = str(e)
        return {"enabled": want["enabled"] is True, "keys": keys, "label": label(keys), "endpoint": want["endpoint"],
                "action": want["action"], "alone": all(k in MODIFIERS for k in keys), "recording": self.recording(),
                "app": self.app, "places": places(cfg), "problem": problem}

    def change(self, body):
        """Save changes to the setting: {enabled?, keys?, endpoint?, action?}. ValueError when one can't be."""
        cfg, new = self.svc.config.get(), {}
        if "enabled" in body:
            new["enabled"] = body["enabled"] is True
        if "keys" in body:
            new["keys"] = clean_keys(body["keys"])
        for key in ("endpoint", "action"):
            if key in body:
                new[key] = str(body[key] or "").strip()
        if "endpoint" in new and "action" not in new and new["endpoint"] != cfg["hold_key"]["endpoint"]:
            new["action"] = ""  # another room may not have it
        merged = {**cfg, "hold_key": {**cfg["hold_key"], **new}}
        if "endpoint" in new or "action" in new:
            eid, action = target(merged)
            if action not in [a["action"] for p in places(cfg) if p["id"] == eid for a in p["actions"]]:
                raise ValueError("choose one of the endpoint's own actions")
        self.svc.config.update({"hold_key": new})
        log.info("setting changed: %s", new)
        self.svc.settings_changed()

    def refusal(self, cfg):
        """Why a press starts nothing now, or None."""
        if self.recording():
            return "the keys are being recorded"
        if not cfg["hold_key"]["enabled"]:
            return "hold to talk is off"
        if cfg["muted"]:
            return "the microphone is muted"
        if not cfg["voice"]["enabled"]:
            return "voice input is off"
        if self.svc.models is None:
            return "the speech models are still loading"
        return None

    def press(self, step, at=None, reason=""):
        """What the keys did: "down" (held past a tap; at: when they went down, time.time()), "still" every second, then
        "up" or "cancel" (why). -> why it was refused, or None."""
        if step != "down":
            pipe = self.svc.pipes.get(self.eid)
            if pipe is not None:
                pipe.cmds.put({"cmd": STEPS[step], "reason": reason})
            if step != "still":
                self.eid = None
            return None
        cfg, action, why = self.svc.config.get(), None, None
        try:
            self.eid, action = target(cfg)
        except ValueError as e:
            self.eid, why = None, str(e)
        why = self.refusal(cfg) or why
        ep, pipe = self.svc.endpoint(self.eid), self.svc.pipes.get(self.eid)
        if why is None and (pipe is None or not ep["enabled"]):
            why = f"{ep['name']} is muted"
        if why is not None:
            self.eid = None
            log.info("hold to talk not started: %s", why)
            if not self.recording() and cfg["hold_key"]["enabled"]:  # heard as the end of listening: it isn't
                self.svc.audio.chime("Bottle", ep["output"] if ep else None)
                self.svc._emit_voice({"event": "error", "message": f"hold to talk: {why}"})
            return why
        now = time.time()
        pipe.cmds.put({"cmd": "key-down", "action": action, "at": min(now, max(now - 5.0, float(at or now)))})
        return None


def add_routes(app, svc):
    """The routes, for web.py."""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    async def read(request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        return body if isinstance(body, dict) else {}

    @app.get("/v1/hold-key")
    def hold_key():
        return svc.hold_key.info()

    @app.post("/v1/hold-key")
    async def change(request: Request):
        """Change the setting: {enabled?, keys?, endpoint?, action?}."""
        try:
            svc.hold_key.change(await read(request))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return svc.hold_key.info()

    @app.post("/v1/hold-key/record")
    async def record(request: Request):
        """The page starts or stops recording new keys ({on}): meanwhile a press starts nothing."""
        on = (await read(request)).get("on") is True
        svc.hold_key.recording_until = time.monotonic() + RECORDING_SEC if on else 0.0
        return {"recording": on}

    @app.post("/v1/hold-key/press")
    async def press(request: Request):
        """The menu bar's process says what the keys did (HoldKey.press). 409 when it starts nothing."""
        body = await read(request)
        if body.get("step") not in STEPS or not isinstance(body.get("at", 0), (int, float)):
            return JSONResponse({"error": "step is down, still, up or cancel"}, status_code=400)
        why = svc.hold_key.press(body["step"], body.get("at"), str(body.get("reason") or "")[:200])
        return JSONResponse({"error": why}, status_code=409) if why else {"ok": True}

    @app.post("/v1/hold-key/app")
    async def state(request: Request):
        """The menu bar's process says whether it can watch the keys: {state: off | ready | permission | taken, message}."""
        body = await read(request)
        svc.hold_key.app = {"state": str(body.get("state")), "message": str(body.get("message") or "")[:300]}
        return {"ok": True}
