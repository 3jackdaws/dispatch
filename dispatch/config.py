"""The service's settings (~/.config/dispatch/config.json): audio endpoints, TTS defaults, voice input settings.

Devices are stored by name, never by index, and resolved again every time a stream opens. "System default" is an
explicit choice, not a fallback. An endpoint is a microphone and a speaker with the permissions it has (endpoints.py).
"""
import copy
import json
import os
import shutil
import threading

from . import endpoints, hold_key, speech_models
from .log import get as get_log

log = get_log("config")

PATH = os.environ.get("DISPATCH_CONFIG") or os.path.expanduser("~/.config/dispatch/config.json")
SPEAKERPHONE = "EMEET OfficeCore M0 Plus"

NOTES_FOLDER = "~/notes"  # unless notes.folder is set


def default_phrases(folder):
    """The wake phrases of someone who hasn't chosen any."""
    return [{"phrase": "Input", "action": "type"}, {"phrase": "Computer", "action": f"agent:{folder or NOTES_FOLDER}"}]


DEFAULTS = {
    # The first endpoint is the one the dial's commands, the menu bar's devices and speech without an endpoint use.
    "endpoints": [endpoints.new("Office", SPEAKERPHONE, SPEAKERPHONE, "private", id="office")],
    "muted": False,  # the microphones
    # Speaking output is paused, on every endpoint: nothing is spoken (tts.TTS.submit). Not the microphones' mute above, nor an
    # endpoint's (its enabled): Dispatch goes on listening and working, and chimes still play.
    "speaking_muted": False,
    "tts": {"voice": "bm_george", "speed": 1.1},
    # Voice input, edited in the web UI. terminal: where claude: wake phrases open Claude Code (a bundle ID from
    # voice/launch.py's TERMINALS), None for the system's default terminal.
    "voice": {
        "enabled": True, "wake": True,
        "wake_phrases": default_phrases(NOTES_FOLDER),
        "submit_word": "submit", "auto_submit": "smart", "agent_window": 30, "submit_sound": "Blow",
        # stop_on_wake: what Dispatch is saying stops when listening starts (Service.stop_speaking)
        "stop_on_wake": True, "terminal": None,
        # home_mode: what a home wake phrase asks. "agent": the house agent (house.py), which falls back to "assist"
        # (Home Assistant's Assist) when it can't answer. "assist": Assist only.
        "home_mode": "agent",
        # Speaker recognition (voice/speaker.py): once a prompt has started, speech in a voice that isn't enrolled counts
        # as silence. Nothing changes until a voice is enrolled. speaker_threshold: the lowest similarity that counts as
        # an enrolled voice. speaker_wake: a wake phrase must be in an enrolled voice too. speaker_wake_threshold: the
        # same for a wake phrase judged against wake-word samples (their own scale, higher).
        "speaker_check": True, "speaker_threshold": 0.30, "speaker_wake": False, "speaker_wake_threshold": 0.60,
        # Drop or mark prompts that look like false wakes on the rooms' microphones (rules.py). Phones are exempt.
        "false_wake_rules": True,
        # Claude Haiku's check of the prompts those rules mark (judge.py): "off", "log" (only recorded) or "drop".
        "haiku_check": "log",
    },
    # The agents defined in Settings, and the default one, an action (agent_list.py). None: those the wake phrases' folders make.
    "agents": {"list": [], "default": ""},
    # The speech models (speech_models.py): main listens, backup ("" for none) gives an agent a second opinion when it asks.
    # keep_minutes: how long a prompt's audio is kept for that, in memory only; 0: not at all.
    "speech": speech_models.SETTINGS,
    # The HUD (the menu bar app's panel at the top right of the screen) while dictating to an agent.
    # height: the tallest it grows, in % of the screen, before the oldest messages go off the top.
    "hud": {"enabled": True, "height": 50},
    # The companion site. folder: the notes; empty: NOTES_FOLDER. site: its public https address, which the phone opens (places.py); empty: no phone setup.
    # site_on: whether anything but this Mac can open it (places.site_on).
    # agent_files_everywhere: whether other devices get the files agents work on outside the folder (places.agent_files_everywhere).
    # token_file: where its token is kept; empty: notes-viewer.token in the checkout.
    "notes": {"folder": "", "site": "", "site_on": True, "agent_files_everywhere": True, "token_file": ""},
    "home": {"url": ""},  # Home Assistant's address; empty: places.HOME_URL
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
        self.own_phrases = False  # the user's wake phrases, or a new user's: those follow notes.folder and aren't saved
        try:
            with open(path) as f:
                found = json.load(f)
            self.data = _merge(DEFAULTS, found)
            self.own_phrases = "wake_phrases" in (found.get("voice") or {})
        except FileNotFoundError:
            pass  # first run: the defaults
        except (OSError, ValueError) as e:  # a mistake in an edit by hand, say: the next save rewrites the file, so keep it
            self._keep_unreadable(e)
        self.data["endpoints"] = [endpoints.normalise(e) for e in self.data["endpoints"]]
        hold_key.move_old(self.data)
        self.data["voice"].pop("on_wake", None)  # a command it ran on a wake phrase, `speak --stop` at first: stop_on_wake now
        self._follow_folder()

    def _follow_folder(self):
        if not self.own_phrases:
            self.data["voice"]["wake_phrases"] = default_phrases((self.data.get("notes") or {}).get("folder"))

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
            self.own_phrases = self.own_phrases or "wake_phrases" in (changes.get("voice") or {})
            self._follow_folder()
            saved = self.data if self.own_phrases else {**self.data, "voice": {k: v for k, v in self.data["voice"].items()
                                                                               if k != "wake_phrases"}}
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(saved, f, indent=2)
            os.replace(tmp, self.path)
            return copy.deepcopy(self.data)
