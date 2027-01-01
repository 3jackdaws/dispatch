"""Hold to talk from the keyboard: the service's half. While an endpoint's keys are held, its microphone, and no other, listens
at once, with no wake phrase, and letting go sends what was said, as the phone's talk button does (pipeline.py, hold_down).

The keys are watched by the menu bar's process (hold_key_mac.py), which says here only that an endpoint's went down, are still
down or were let go (POST /v1/hold-key/press): which other keys are pressed never leaves it. This module has the settings (each
endpoint's hold_key), what a set of keys may be, where the words go, and the routes.

  "hold_key": {"enabled": false, "keys": ["AltRight"], "action": ""}

keys: one or more modifiers by themselves, or modifiers with one other key, by the browser's names for them (the page's
recorder has them from KeyboardEvent.code); [] until some are chosen, and then suggested() has some that are free. action: what
a wake phrase could start there, or "" for what the endpoint's first agent wake phrase ("Computer") does. Only an endpoint with
a microphone on this Mac has it: a phone has a talk button of its own. No two that are on may have overlapping keys (overlap).
"""
import time

from . import agent_list, endpoints
from .log import get

log = get("hold-key")

SUGGESTED = (["AltRight"], ["MetaRight"], ["ControlRight"], *([f"F{n}"] for n in range(13, 20)))  # do nothing by themselves
LOST_SEC = 5.0  # a press that nothing was said of for this long is over: the menu bar's process is gone or stuck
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


def overlap(a, b):
    """Whether two sets of keys can't both be watched for: they are the same, or one is all in the other, so that pressing one
    begins the other (Right Option, and Option + Command + D). A combination takes either side's modifiers."""
    a, b = frozenset(a), frozenset(b)
    if not (a | b) <= MODIFIERS.keys():
        a, b = frozenset(map(side, a)), frozenset(map(side, b))
    return bool(a and b) and (a <= b or b <= a)


def move_old(data):
    """The one setting there was for the whole Mac ({enabled, keys, endpoint, action}) goes to the endpoint it named (none: the
    first with a microphone here), unless that has its own. data: the settings, changed in place (config.py, as they are
    read; the next save writes them so)."""
    old = data.pop("hold_key", None)
    if not isinstance(old, dict):
        return
    rooms = [ep for ep in data["endpoints"] if not endpoints.is_web(ep)]
    ep = next((ep for ep in rooms if ep["id"] == old.get("endpoint")), None) if old.get("endpoint") else next(iter(rooms), None)
    if ep is None:
        log.warning("hold to talk's endpoint %r is gone, so its keys are too", old.get("endpoint"))
    elif not ep["hold_key"]["enabled"] and not ep["hold_key"]["keys"]:
        ep["hold_key"] = endpoints.hold_setting({"keys": ["AltRight"], **old})


def rooms(cfg):
    """The endpoints that can have it: those with a microphone on this Mac."""
    return [ep for ep in cfg["endpoints"] if not endpoints.is_web(ep)]


def suggested(cfg):
    """{endpoint id: its keys}: the chosen ones, or for an endpoint without, the first of SUGGESTED that is free."""
    out = {ep["id"]: ep["hold_key"]["keys"] for ep in rooms(cfg) if ep["hold_key"]["keys"]}
    for ep in rooms(cfg):
        if ep["id"] not in out:
            out[ep["id"]] = list(next((k for k in SUGGESTED if not any(overlap(k, o) for o in out.values())), []))
    return out


def clash(cfg, ep, keys, others):
    """Why ep can't have these keys, in words that name the other endpoint, or None. others: the ones to look at."""
    for other in others:
        theirs = other["hold_key"]["keys"]
        if other["id"] == ep["id"] or not other["hold_key"]["enabled"] or not overlap(keys, theirs):
            continue
        same = label(keys) == label(theirs)
        return (f"{label(keys)} is already {other['name']}'s hold-to-talk key" if same else
                f"{label(keys)} overlaps {other['name']}'s hold-to-talk keys ({label(theirs)})") + f": choose another for {ep['name']}"
    return None


def actions(cfg, ep):
    """What a hold may start on an endpoint -> ([{action, phrases}], the usual one or None)."""
    phrases = [w for w in agent_list.phrases_for(cfg, ep)
               if endpoints.allowed(ep["permissions"], w["action"])[0]]
    found = {}
    for w in phrases:
        found.setdefault(w["action"], []).append(f"“{w['phrase']}”")
    for action in ("type", "home", "ask"):
        if endpoints.allowed(ep["permissions"], action)[0]:
            found.setdefault(action, [])
    # the first agent's, as "Computer" is; an endpoint without one: whatever its first wake phrase does
    first = next((w for w in phrases if endpoints.capability(w["action"]) == "agent"), phrases[0] if phrases else None)
    return ([{"action": a, "phrases": said} for a, said in found.items()],
            first["action"] if first else next(iter(found), None))


def target(cfg, ep):
    """The action a hold on ep starts now. ValueError, in words, when it isn't allowed."""
    action = agent_list.settle(cfg, ep["hold_key"]["action"]) or actions(cfg, ep)[1]
    if not action or not endpoints.allowed(ep["permissions"], action)[0]:
        raise ValueError(f"{ep['name']} may not do that: choose another action")
    return action


class HoldKey:
    """The settings and the press under way, for the service (svc)."""

    def __init__(self, svc):
        self.svc = svc
        self.recording_until = 0.0
        self.app = {}  # endpoint id -> {state, message}: what the menu bar's process last said of its keys (hold_key_mac.py)
        self.eid = None  # the endpoint of the press under way
        self.seen = 0.0  # when that was last heard of (time.monotonic())

    def recording(self):
        return time.monotonic() < self.recording_until

    def info(self):
        """For /status: the page's settings, and what the menu bar's process has to watch for: the endpoints that are enabled
        and have no problem."""
        cfg = self.svc.config.get()
        out, before, keys_of = [], [], suggested(cfg)
        for ep in rooms(cfg):
            want, keys, problem = ep["hold_key"], [], None
            try:
                keys = clean_keys(keys_of[ep["id"]])  # (the file may be edited by hand)
                target(cfg, ep)
                if want["enabled"]:
                    problem = clash(cfg, ep, keys, before)
            except ValueError as e:
                problem = str(e)
            if want["enabled"] and not problem:
                before.append(ep)
            choices, usual = actions(cfg, ep)
            chosen = agent_list.settle(cfg, want["action"])
            if chosen and chosen not in [c["action"] for c in choices] and endpoints.allowed(ep["permissions"], chosen)[0]:
                choices.append({"action": chosen, "phrases": []})  # no phrase there goes to it now
            out.append({"id": ep["id"], "name": ep["name"], "enabled": want["enabled"], "keys": keys, "label": label(keys),
                        "alone": all(k in MODIFIERS for k in keys), "action": chosen, "default": usual,
                        "actions": choices, "app": self.app.get(ep["id"]), "problem": problem})
        return {"recording": self.recording(), "endpoints": out}

    def change(self, body):
        """Save changes to an endpoint's setting: {endpoint, enabled?, keys?, action?}. ValueError when one can't be."""
        cfg = self.svc.config.get()
        ep = next((e for e in cfg["endpoints"] if e["id"] == body.get("endpoint")), None)
        if ep is None:
            raise ValueError("that endpoint is gone")
        if endpoints.is_web(ep):
            raise ValueError(f"{ep['name']} has a talk button of its own, on its page")
        new = {**ep["hold_key"]}
        if "enabled" in body:
            new["enabled"] = body["enabled"] is True
        if "keys" in body:
            new["keys"] = clean_keys(body["keys"])
        elif new["enabled"] and not new["keys"]:
            new["keys"] = clean_keys(suggested(cfg)[ep["id"]])
        if "action" in body:
            new["action"] = str(body["action"] or "").strip()
        ep["hold_key"] = new
        if new["enabled"] and ("keys" in body or "enabled" in body) and (why := clash(cfg, ep, new["keys"], rooms(cfg))):
            raise ValueError(why)
        if new["action"] and "action" in body and new["action"] not in [a["action"] for a in actions(cfg, ep)[0]]:
            raise ValueError("choose one of the endpoint's own actions")
        new["action"] = agent_list.written(new["action"])
        self.svc.config.update({"endpoints": cfg["endpoints"]})
        log.info("%s's setting changed: %s", ep["name"], new)
        self.svc.settings_changed()

    def refusal(self, cfg, ep):
        """Why a press starts nothing now, or None."""
        if self.recording():
            return "the keys are being recorded"
        if ep is None or endpoints.is_web(ep):
            return "that endpoint is gone"
        if not ep["hold_key"]["enabled"]:
            return "hold to talk is off"
        if cfg["muted"]:
            return "the microphone is muted"
        if not cfg["voice"]["enabled"]:
            return "voice input is off"
        if self.svc.models is None:
            return "the speech models are still loading"
        if not ep["enabled"] or ep["id"] not in self.svc.pipes:
            return f"{ep['name']} is muted"
        mic = self.svc.audio.inputs.get(ep["input"])  # (not audio.status(), which waits while a device is being opened)
        if mic is not None and mic.state["state"] in ("reconnecting", "error"):
            return f"{ep['name']}'s microphone isn't working ({mic.state['message']})"
        return None

    def press(self, eid, step, at=None, reason=""):
        """What an endpoint's keys did: "down" (at: when they went down, time.time()), "still" every second,
        then "up" or "cancel" (why). One endpoint's at a time: the first. -> why it was refused, or None."""
        if step != "down":
            if eid != self.eid:
                return None  # it is over, or was refused
            self.seen, pipe = time.monotonic(), self.svc.pipes.get(eid)
            if pipe is not None:
                pipe.cmds.put({"cmd": STEPS[step], "reason": reason})
            if step != "still":
                self.eid = None
            return None
        if self.eid not in (None, eid) and time.monotonic() - self.seen < LOST_SEC:
            return "another endpoint's keys are held"
        cfg = self.svc.config.get()
        ep = next((e for e in cfg["endpoints"] if e["id"] == eid), None)
        why, action = self.refusal(cfg, ep), None
        if why is None:
            try:
                action = target(cfg, ep)
            except ValueError as e:
                why = str(e)
        if why is not None:
            self.eid = None
            log.info("hold to talk not started: %s", why)
            if ep is not None and not self.recording() and ep["hold_key"] and ep["hold_key"]["enabled"]:
                self.svc.audio.chime("Bottle", ep["output"])  # heard as the end of listening: it isn't
                self.svc._emit_voice({"event": "error", "message": f"hold to talk: {why}"})
            return why
        self.eid, self.seen, now = eid, time.monotonic(), time.time()
        self.svc.pipes[eid].cmds.put({"cmd": "key-down", "action": action, "at": min(now, max(now - 5.0, float(at or now)))})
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
        """Change an endpoint's setting: {endpoint, enabled?, keys?, action?}."""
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
        """The menu bar's process says what an endpoint's keys did (HoldKey.press). 409 when it starts nothing."""
        body = await read(request)
        if body.get("step") not in STEPS or not isinstance(body.get("at", 0), (int, float)):
            return JSONResponse({"error": "step is down, still, up or cancel"}, status_code=400)
        why = svc.hold_key.press(str(body.get("endpoint") or ""), body["step"], body.get("at"), str(body.get("reason") or "")[:200])
        return JSONResponse({"error": why}, status_code=409) if why else {"ok": True}

    @app.post("/v1/hold-key/app")
    async def state(request: Request):
        """The menu bar's process says whether it can watch the keys: {endpoints: {id: {state: off | ready | permission |
        taken, message}}}."""
        found = (await read(request)).get("endpoints")
        svc.hold_key.app = {str(eid): {"state": str(a.get("state")), "message": str(a.get("message") or "")[:300]}
                            for eid, a in (found if isinstance(found, dict) else {}).items() if isinstance(a, dict)}
        return {"ok": True}
