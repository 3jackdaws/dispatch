"""Audio endpoints: a microphone and a speaker, each with the permissions it has.

An endpoint listens for wake phrases on its own microphone and answers on its own speaker. What it may do is a set of
capabilities, one per kind of action a wake phrase can start. check() is what the voice pipeline asks before anything
runs, so the rule holds in the service, not only in the web UI. Only endpoints on this Mac exist for now (KINDS); a
remote one would be another kind. Stdlib only, so tests/ can import it.
"""
import re

SYSTEM_DEFAULT = "System default"  # the same name devices.SYSTEM_DEFAULT has (not imported, so this stays light)
KINDS = ("local",)
CAPABILITIES = {
    "agent": "Claude Code agents (agent: wake phrases)",
    "terminal": "new Claude Code windows (claude: wake phrases)",
    "type": "typing into the app in front (type)",
    "home": "home control (Home Assistant, home wake phrases)",
}
PRESETS = {
    "private": {"agent": True, "terminal": True, "type": True, "home": True},
    "public": {"agent": False, "terminal": False, "type": False, "home": True},
}
# Said aloud on the endpoint that was refused, so it names only what it can't do.
REFUSALS = {
    "agent": "This speaker can't use Claude Code agents.",
    "terminal": "This speaker can't open Claude Code windows.",
    "type": "This speaker can't type into apps.",
    "home": "This speaker can't control the house.",
    None: "I can't do that from this speaker.",
}


def capability(action):
    """The capability an action needs: a wake phrase's action ("type", "agent:~/x", "claude:~/x", "home").
    None for an action nothing knows, which is refused."""
    spec = (action or "type").strip().lower()
    if spec == "type":
        return "type"
    if spec == "home":
        return "home"
    if spec.startswith("agent:"):
        return "agent"
    if spec.startswith("claude:"):
        return "terminal"
    return None


def check(endpoint, action):
    """(allowed, capability) for an action heard on this endpoint. Allowed only if the endpoint is enabled and has
    the capability; an action with no capability is never allowed."""
    cap = capability(action)
    allowed = cap is not None and bool(endpoint.get("enabled")) and endpoint["permissions"].get(cap) is True
    return allowed, cap


def wake_phrases_for(endpoint, phrases):
    """The wake phrases (the voice settings' list of {phrase, action}) this endpoint responds to: all, unless it keeps
    its own list. A phrase it doesn't respond to is not heard by it at all."""
    if endpoint.get("wake_phrases") is None:
        return list(phrases)
    keep = {p.lower() for p in endpoint["wake_phrases"]}
    return [w for w in phrases if w["phrase"].lower() in keep]


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-") or "endpoint"


def new(name, input, output, preset="private", id=None, enabled=True):
    """A new endpoint with a preset's permissions."""
    return normalise({"id": id or slug(name), "name": name, "kind": "local", "enabled": enabled,
                      "input": input, "output": output, "permissions": PRESETS[preset], "wake_phrases": None})


def normalise(ep):
    """A stored endpoint with every field. A file that leaves some out gets them off (least privilege), except that
    the endpoint is enabled unless it says otherwise."""
    perms = ep.get("permissions") or {}
    wake = ep.get("wake_phrases")
    return {"id": str(ep.get("id") or slug(ep.get("name", ""))), "name": str(ep.get("name") or "Endpoint"),
            "kind": ep.get("kind") or "local", "enabled": bool(ep.get("enabled", True)),
            "input": str(ep.get("input") or SYSTEM_DEFAULT), "output": str(ep.get("output") or SYSTEM_DEFAULT),
            "permissions": {k: perms.get(k) is True for k in CAPABILITIES},
            "wake_phrases": None if wake is None else [str(p) for p in wake]}


def clean(changes):
    """The fields of an API change, checked: (the ones to set, errors). A preset sets every permission; explicit
    permissions then change the ones they name."""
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
    if changes.get("kind", "local") not in KINDS:
        errors.append("only endpoints on this Mac are supported for now")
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
        phrases = changes["wake_phrases"]
        out["wake_phrases"] = None if phrases is None else [" ".join(str(p).split()) for p in phrases if str(p).strip()]
    return out, errors
