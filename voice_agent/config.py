"""The service's settings (~/.config/voice-agent/config.json): audio endpoints, TTS defaults, voice input settings.

Devices are stored by name, never by index, and resolved again every time a stream opens. "System default" is an
explicit choice, not a fallback. An endpoint is a microphone and a speaker with the permissions it has (endpoints.py).
A settings file from before endpoints had one input and output at the top level: those become the endpoint Office,
with every permission, so what it did before still happens.
"""
import copy
import json
import os
import threading

from . import endpoints

PATH = os.environ.get("VOICE_AGENT_CONFIG") or os.path.expanduser("~/.config/voice-agent/config.json")
SPEAKERPHONE = "EMEET OfficeCore M0 Plus"

DEFAULTS = {
    # The first endpoint is the one the older routes use (POST /v1/config input and output, the dial's commands, speech
    # without an endpoint).
    "endpoints": [endpoints.new("Office", SPEAKERPHONE, SPEAKERPHONE, "private", id="office")],
    "muted": False,
    "tts": {"voice": "bm_george", "speed": 1.1},
    # Voice input, edited in the web UI. terminal: where claude: wake phrases open Claude Code (a bundle ID from
    # voice/launch.py's TERMINALS), None for the system's default terminal.
    "voice": {
        "enabled": True, "wake": True,
        "wake_phrases": [{"phrase": "Input", "action": "type"}, {"phrase": "Computer", "action": "agent:~/notes"}],
        "submit_word": "submit", "auto_submit": "smart", "agent_window": 30, "submit_sound": "Blow",
        "on_wake": "/Users/ian/.local/bin/speak --stop", "terminal": None,
        # home_mode: what a home wake phrase asks. "agent": the house agent (house.py), which falls back to "assist"
        # (Home Assistant's Assist, the older path) when it can't answer. "assist": Assist only.
        "home_mode": "agent",
    },
    # The HUD (the menu bar app's panel at the top right of the screen) while dictating to an agent.
    # height: the tallest it grows, in % of the screen, before the oldest messages go off the top.
    "hud": {"enabled": True, "height": 50},
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def migrate(raw):
    """A settings file from before endpoints -> the same file with endpoints: one, Office, from its input and output."""
    if "endpoints" not in raw:
        raw["endpoints"] = [endpoints.new("Office", raw.get("input") or SPEAKERPHONE,
                                          raw.get("output") or SPEAKERPHONE, "private", id="office")]
    raw.pop("input", None)
    raw.pop("output", None)
    return raw


class Config:
    def __init__(self, path=PATH):
        self.path = path
        self.lock = threading.Lock()
        self.data = copy.deepcopy(DEFAULTS)
        try:
            with open(path) as f:
                self.data = _merge(DEFAULTS, migrate(json.load(f)))
            self.data.pop("filler", None)  # retired: a settings file saved while the thinking filler existed
        except (OSError, ValueError):
            pass  # first run, or unreadable: the defaults (the next save rewrites the file)
        self.data["endpoints"] = [endpoints.normalise(e) for e in self.data["endpoints"]]

    def get(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def update(self, changes):
        """Merge changes into the settings and save them; returns the new settings. A list (the endpoints) is replaced."""
        with self.lock:
            self.data = _merge(self.data, changes)
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.data, f, indent=2)
            os.replace(tmp, self.path)
            return copy.deepcopy(self.data)
