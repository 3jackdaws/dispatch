"""The service's settings (~/.config/dispatch/config.json): audio endpoints, TTS defaults, voice input settings.

Devices are stored by name, never by index, and resolved again every time a stream opens. "System default" is an
explicit choice, not a fallback. An endpoint is a microphone and a speaker with the permissions it has (endpoints.py).
"""
import copy
import json
import os
import shlex
import shutil
import threading

from . import endpoints
from .log import get as get_log

log = get_log("config")

PATH = os.environ.get("DISPATCH_CONFIG") or os.path.expanduser("~/.config/dispatch/config.json")
SPEAK = os.path.expanduser("~/.local/bin/speak")  # the speech command, if it is installed: a wake phrase stops it
SPEAKERPHONE = "EMEET OfficeCore M0 Plus"

DEFAULTS = {
    # The first endpoint is the one the dial's commands, the menu bar's devices and speech without an endpoint use.
    "endpoints": [endpoints.new("Office", SPEAKERPHONE, SPEAKERPHONE, "private", id="office")],
    "muted": False,
    "tts": {"voice": "bm_george", "speed": 1.1},
    # Voice input, edited in the web UI. terminal: where claude: wake phrases open Claude Code (a bundle ID from
    # voice/launch.py's TERMINALS), None for the system's default terminal.
    "voice": {
        "enabled": True, "wake": True,
        "wake_phrases": [{"phrase": "Input", "action": "type"}, {"phrase": "Computer", "action": "agent:~/notes"}],
        "submit_word": "submit", "auto_submit": "smart", "agent_window": 30, "submit_sound": "Blow",
        "on_wake": f"{shlex.quote(SPEAK)} --stop" if os.access(SPEAK, os.X_OK) else "", "terminal": None,
        # home_mode: what a home wake phrase asks. "agent": the house agent (house.py), which falls back to "assist"
        # (Home Assistant's Assist) when it can't answer. "assist": Assist only.
        "home_mode": "agent",
        # Speaker recognition (voice/speaker.py): once a prompt has started, speech in a voice that isn't enrolled counts
        # as silence. Nothing changes until a voice is enrolled. speaker_threshold: the lowest similarity that counts as
        # an enrolled voice. speaker_wake: a wake phrase must be in an enrolled voice too. speaker_wake_threshold: the
        # same for a wake phrase judged against wake-word samples (their own scale, higher).
        "speaker_check": True, "speaker_threshold": 0.30, "speaker_wake": False, "speaker_wake_threshold": 0.60,
    },
    # The HUD (the menu bar app's panel at the top right of the screen) while dictating to an agent.
    # height: the tallest it grows, in % of the screen, before the oldest messages go off the top.
    "hud": {"enabled": True, "height": 50},
    # The notes viewer. site: its public https address, which the phone opens (notes_site.py); empty: no phone setup.
    # token_file: where its token is kept; empty: notes-viewer.token in the checkout.
    "notes": {"site": "", "token_file": ""},
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


class Config:
    def __init__(self, path=PATH):
        self.path = path
        self.lock = threading.Lock()
        self.data = copy.deepcopy(DEFAULTS)
        try:
            with open(path) as f:
                self.data = _merge(DEFAULTS, json.load(f))
        except FileNotFoundError:
            pass  # first run: the defaults
        except (OSError, ValueError) as e:  # a mistake in an edit by hand, say: the next save rewrites the file, so keep it
            self._keep_unreadable(e)
        self.data["endpoints"] = [endpoints.normalise(e) for e in self.data["endpoints"]]

    def _keep_unreadable(self, error):
        kept = self.path + ".bad"
        try:
            shutil.copy2(self.path, kept)
        except OSError:
            kept = None
        log.error("can't read %s (%s): starting with the defaults%s", self.path, error, f"; it is kept as {kept}" if kept else "")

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
