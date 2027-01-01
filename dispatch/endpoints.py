"""Audio endpoints: a microphone and a speaker, each with the permissions it has.

An endpoint listens for wake phrases on its own microphone and answers on its own speaker. What it may do is a set of
capabilities, one per kind of action a wake phrase can start. check() is what the voice pipeline asks before anything
runs, so the rule holds in the service, not only in the web UI. Two kinds exist. "local" is a device on this Mac, chosen
by name. "web" is a phone: the companion site's page in the phone's browser is its microphone and speaker (browser.py), so it
has no device here, and its input and output are web_device(id). Stdlib only, so tests/ can import it.

The global wake phrases (voice.wake_phrases) are the phrases there are, each with its default action. An endpoint picks
which of them it listens to, and may give a phrase its own action here (its target): the same phrase can go to home on
the kitchen's speaker and to an agent on the office's. The target has to be one of the endpoint's permissions.

An endpoint can pick an agent ("agent", an action that names one): its wake phrases' prompts go to that one here (agent_list.py).

A web endpoint also has a talk action: where hold-to-talk on the phone goes (talk_target). Unset, it is the first of its
wake phrases' targets that its permissions allow, so a hold goes where the phone's first wake phrase goes.
"""
import re

SYSTEM_DEFAULT = "System default"  # the same name devices.SYSTEM_DEFAULT has (not imported, so this stays light)
KINDS = ("local", "web")
WEB_PREFIX = "browser:"  # a web endpoint's input and output: browser:<id>, never a CoreAudio device name
CAPABILITIES = {
    "agent": "Claude Code agents (agent: wake phrases)",
    "terminal": "new Claude Code windows (claude: wake phrases)",
    "type": "typing into the app in front (type)",
    "home": "home control (Home Assistant, home wake phrases)",
    "ask": "quick questions (answered aloud, with web search: ask wake phrases)",
}
PRESETS = {
    "private": {"agent": True, "terminal": True, "type": True, "home": True, "ask": True},
    "public": {"agent": False, "terminal": False, "type": False, "home": True, "ask": True},  # ask can only answer
}
# Said aloud on the endpoint that was refused, so it names only what it can't do.
REFUSALS = {
    "agent": "This speaker can't use Claude Code agents.",
    "terminal": "This speaker can't open Claude Code windows.",
    "type": "This speaker can't type into apps.",
    "home": "This speaker can't control the house.",
    "ask": "This speaker can't take quick questions.",
    None: "I can't do that from this speaker.",
}


def capability(action):
    """The capability an action needs: a wake phrase's action ("type", "agent:~/x", "claude:~/x", "home",
    "ask").
    None for an action nothing knows, which is refused."""
    spec = (action or "type").strip().lower()
    if spec == "type":
        return "type"
    if spec == "home":
        return "home"
    if spec == "ask":
        return "ask"
    if spec.startswith("agent:"):
        return "agent"
    if spec.startswith("claude:"):
        return "terminal"
    return None


def allowed(permissions, action):
    """(allowed, capability) for an action under these permissions, whether or not the endpoint is listening. The
    settings check (target_errors) asks this before a change is saved; check adds the enabled flag at runtime."""
    cap = capability(action)
    return cap is not None and permissions.get(cap) is True, cap


def check(endpoint, action):
    """(allowed, capability) for an action heard on this endpoint. Allowed only if the endpoint is enabled and has
    the capability; an action with no capability is never allowed."""
    ok, cap = allowed(endpoint["permissions"], action)
    return ok and bool(endpoint.get("enabled")), cap


def wake_entry(w):
    """One of an endpoint's wake phrases, as stored or sent: a plain phrase, which uses the global default action, or
    {"phrase", "action"}, which uses its own. -> {"phrase", "action"}, with action None for the default. "type",
    "home" and "ask" are lower-cased; an agent:/claude: directory is kept as written (web.py checks that it exists)."""
    if isinstance(w, dict):
        phrase, action = w.get("phrase"), str(w.get("action") or "").strip()
    else:
        phrase, action = w, ""
    if action.lower() in ("type", "home", "ask"):
        action = action.lower()
    return {"phrase": " ".join(str(phrase or "").split()), "action": action or None}


def wake_list(wake):
    """An endpoint's wake phrases in the stored form: None (all of them), or one entry per phrase. A phrase said twice
    (case aside) keeps its first entry."""
    if wake is None:
        return None
    out = {}
    for w in map(wake_entry, wake):
        if w["phrase"]:
            out.setdefault(w["phrase"].lower(), w)
    return list(out.values())


def resolve(wake, phrases):
    """An endpoint's wake phrases (its stored list, None for all) against the global list of {phrase, action}: the ones
    it responds to, each with the action it uses here (its own, else the global default), in the global order. A phrase
    it doesn't list is not heard by it at all; a listed phrase the global list doesn't have is left out."""
    if wake is None:
        return list(phrases)
    own = {}
    for w in map(wake_entry, wake):
        own.setdefault(w["phrase"].lower(), w["action"])  # said twice: the first one counts
    return [{"phrase": w["phrase"], "action": own[w["phrase"].lower()] or w["action"]}
            for w in phrases if w["phrase"].lower() in own]


def wake_phrases_for(endpoint, phrases):
    """The wake phrases this endpoint responds to, each with its action here (see resolve)."""
    return resolve(endpoint.get("wake_phrases"), phrases)


def target_errors(wake, phrases, permissions):
    """What an endpoint's wake phrases would do that its permissions don't allow, said before the change is saved: one
    message for each listed phrase whose action (its own, or the global default) needs a permission it doesn't have.
    All phrases (None) is not checked here: a phrase that can't be used is refused when it is heard, as check() does."""
    out = []
    for w in resolve(wake, phrases) if wake is not None else []:
        ok, cap = allowed(permissions, w["action"])
        if not ok:
            why = f"the {cap} permission is off" if cap else "nothing knows that action"
            out.append(f"{w['phrase']!r} goes to {w['action']!r}, and {why}: pick another action or leave it out")
    return out


def web_device(eid):
    """The input and output of the web endpoint with this id (its page is the device)."""
    return WEB_PREFIX + str(eid)


def is_web(ep_or_device):
    """True for a web endpoint: an endpoint dict of kind "web", or the device name web_device() makes."""
    if isinstance(ep_or_device, dict):
        return ep_or_device.get("kind") == "web"
    return str(ep_or_device or "").startswith(WEB_PREFIX)


def web_id(device):
    """The id of the web endpoint a device name (web_device) belongs to."""
    return str(device)[len(WEB_PREFIX):]


def talk_target(ep, phrases):
    """The action hold-to-talk on a web endpoint goes to: its talk_action if set, else the first action of its wake
    phrases (in the global order, see resolve) that its permissions allow. None if there is none, and then a hold is
    refused like the dial's talk button. Local endpoints have no talk action (their talk button types, see pipeline)."""
    if not is_web(ep):
        return None
    if ep.get("talk_action"):
        return ep["talk_action"]
    for w in wake_phrases_for(ep, phrases):
        if allowed(ep["permissions"], w["action"])[0]:
            return w["action"]
    return None


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-") or "endpoint"


def new(name, input, output, preset="private", id=None, enabled=True, kind="local"):
    """A new endpoint with a preset's permissions. A web endpoint has no devices: its input and output are its page."""
    eid = id or slug(name)
    if kind == "web":
        input = output = web_device(eid)
    return normalise({"id": eid, "name": name, "kind": kind, "enabled": enabled,
                      "input": input, "output": output, "permissions": PRESETS[preset], "wake_phrases": None})


def hold_setting(value):
    """A local endpoint's hold to talk from the keyboard (hold_key.py has its rules): {enabled, keys, action}, off at first."""
    v = value if isinstance(value, dict) else {}
    keys = v.get("keys")
    return {"enabled": v.get("enabled") is True, "keys": [str(k) for k in keys] if isinstance(keys, list) else [],
            "action": str(v.get("action") or "").strip()}


def normalise(ep):
    """A stored endpoint with every field. A file that leaves some out gets them off (least privilege), except that
    the endpoint is enabled unless it says otherwise. Its wake phrases come out in the one stored form (wake_list). An
    unknown kind is a local endpoint. A web endpoint's input and output are always its page's (web_device), and only
    it has a talk_action (see talk_target). Only a local one has a hold_key: None on a web one. echo_cancel (echo_cancel.py) is off unless it says so, and
    always on a web one, whose page has the browser's own."""
    perms = ep.get("permissions") or {}
    eid = str(ep.get("id") or slug(ep.get("name", "")))
    kind = ep.get("kind") if ep.get("kind") in KINDS else "local"
    if kind == "web":
        device_in = device_out = web_device(eid)
        talk = str(ep.get("talk_action") or "").strip() or None
    else:
        device_in = str(ep.get("input") or SYSTEM_DEFAULT)
        device_out = str(ep.get("output") or SYSTEM_DEFAULT)
        talk = None
    return {"id": eid, "name": str(ep.get("name") or "Endpoint"), "kind": kind, "enabled": bool(ep.get("enabled", True)),
            "input": device_in, "output": device_out, "permissions": {k: perms.get(k) is True for k in CAPABILITIES},
            "talk_action": talk, "hold_key": None if kind == "web" else hold_setting(ep.get("hold_key")),
            "echo_cancel": kind != "web" and ep.get("echo_cancel") is True,
            "agent": str(ep.get("agent") or "").strip(),
            "wake_phrases": wake_list(ep.get("wake_phrases"))}


def clean(changes):
    """The fields of an API change, checked: (the ones to set, errors). A preset sets every permission; explicit
    permissions then change the ones they name. Wake phrases are checked for a repeat here; that they exist, and that
    their targets are allowed, needs the settings and is checked by the web API (web.py)."""
    out, errors = {}, []
    if "name" in changes:
        name = " ".join(str(changes["name"] or "").split())
        if name:
            out["name"] = name
        else:
            errors.append("the endpoint needs a name")
    for key in ("input", "output"):
        if key in changes:
            device = str(changes[key] or "").strip()
            if device:
                out[key] = device
            else:
                errors.append(f"{key}: choose a device or System default")
    if "enabled" in changes:
        out["enabled"] = bool(changes["enabled"])
    if "echo_cancel" in changes:
        out["echo_cancel"] = bool(changes["echo_cancel"])
    if "agent" in changes:
        out["agent"] = str(changes["agent"] or "").strip()
    if "kind" in changes:
        if changes["kind"] in KINDS:
            out["kind"] = changes["kind"]
        else:
            errors.append("kind is local (a device on this Mac) or web (a phone's page)")
    if "talk_action" in changes:
        out["talk_action"] = str(changes["talk_action"] or "").strip() or None
    if "preset" in changes:
        if changes["preset"] in PRESETS:
            out["permissions"] = dict(PRESETS[changes["preset"]])
        else:
            errors.append(f"no preset {changes['preset']!r}")
    if "permissions" in changes:
        perms = changes["permissions"] or {}
        unknown = [k for k in perms if k not in CAPABILITIES]
        if unknown:
            errors.append(f"no permission {unknown[0]!r}")
        out["permissions"] = {**out.get("permissions", {}), **{k: bool(v) for k, v in perms.items() if k in CAPABILITIES}}
    if "wake_phrases" in changes:
        wake = changes["wake_phrases"]
        entries = [wake_entry(w) for w in wake] if wake is not None else []
        for i, w in enumerate(entries):
            if w["phrase"] and any(x["phrase"].lower() == w["phrase"].lower() for x in entries[:i]):
                errors.append(f"wake phrase {w['phrase']!r} is there twice")
        out["wake_phrases"] = wake_list(wake)
    return out, errors
