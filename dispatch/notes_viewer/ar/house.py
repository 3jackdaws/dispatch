"""Home Assistant for the camera page: states, and the service calls in CALLS, which are all there are. The address is Dispatch's setting and
the token is read from its file each time; neither is ever in an answer, the settings or a log."""
import json
import threading
import time
import urllib.error
import urllib.request

from ... import home, places

TIMEOUT = 6
LOCK_TIMEOUT = 15  # a lock turns before Home Assistant answers
CALLS = {  # (kind of entity, action) -> the service
    ("light", "on"): ("light", "turn_on"), ("light", "off"): ("light", "turn_off"), ("light", "brightness"): ("light", "turn_on"),
    ("light", "tone"): ("light", "turn_on"), ("light", "color"): ("light", "turn_on"),
    ("switch", "on"): ("switch", "turn_on"), ("switch", "off"): ("switch", "turn_off"),
    ("vacuum", "start"): ("vacuum", "start"), ("vacuum", "dock"): ("vacuum", "return_to_base"),
    ("lock", "lock"): ("lock", "lock"), ("lock", "unlock"): ("lock", "unlock"),  # and never lock.open, which unlatches the door
    ("media_player", "on"): ("media_player", "turn_on"), ("media_player", "off"): ("media_player", "turn_off"), ("media_player", "volume"): ("media_player", "volume_set"),
    ("media_player", "play"): ("media_player", "media_play"), ("media_player", "pause"): ("media_player", "media_pause"),
}

FIELDS = {  # action -> its value as the service wants it: a percentage, kelvin or "white" (the light's own white lamps), [hue, saturation]
    "brightness": lambda v: {"brightness_pct": v}, "tone": lambda v: {"white": True} if v == "white" else {"color_temp_kelvin": v}, "color": lambda v: {"hs_color": v},
    "volume": lambda v: {"volume_level": v / 100},
}


class Unreachable(Exception):
    pass


class Kept:
    """A value that is read when it is asked for, at most once every ttl seconds, in a thread of its own: get() waits a little for it and
    then goes on with the last one. (value or None, when it was read, whether the last reading failed)"""

    def __init__(self, fetch, ttl, wait):
        self.fetch, self.ttl, self.wait = fetch, ttl, wait
        self.lock = threading.Lock()
        self.value, self.at, self.failed, self.tried = None, 0.0, False, -1e9
        self.done = None  # an Event while it is being read

    def get(self):
        with self.lock:
            if self.done is None and time.monotonic() - self.tried >= self.ttl:
                self.done = threading.Event()
                threading.Thread(target=self._read, args=(self.done,), daemon=True).start()
            done = self.done
        if done:
            done.wait(self.wait)
        with self.lock:
            return self.value, self.at, self.failed

    def _read(self, done):
        try:
            value, failed = self.fetch(), False
        except Exception:  # noqa: BLE001 -- whatever it is, the page is told that it can't be reached
            value, failed = None, True
        with self.lock:
            if not failed:
                self.value, self.at = value, time.time()
            self.failed, self.tried, self.done = failed, time.monotonic(), None
        done.set()

    def again(self):
        with self.lock:
            self.tried = -1e9


class House:
    def __init__(self, url=None, token_file=None):
        self.url, self.token_file = url or places.home_url, token_file or home.TOKEN_FILE
        self.kept, self.lock = {}, threading.Lock()

    def _ask(self, path, body=None, timeout=TIMEOUT):
        try:
            with open(self.token_file, encoding="utf-8") as f:
                token = f.read().strip()
            req = urllib.request.Request(self.url().rstrip("/") + path, None if body is None else json.dumps(body).encode(),
                                         {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise Unreachable(f"HTTP {e.code}") from None
        except (OSError, ValueError):
            raise Unreachable("no answer") from None

    def state(self, entity):
        """({"state", "attributes"} or None, when, failed): None also for an entity Home Assistant doesn't have."""
        with self.lock:
            kept = self.kept.get(entity) or self.kept.setdefault(entity, Kept(lambda: self._ask(f"/api/states/{entity}"), 1.5, 2.5))
        return kept.get()

    def call(self, entity, action, value=None):
        """One of CALLS on one entity. KeyError for anything else."""
        domain, service = CALLS[(entity.partition(".")[0], action)]
        self._ask(f"/api/services/{domain}/{service}", {"entity_id": entity, **FIELDS.get(action, lambda _: {})(value)}, LOCK_TIMEOUT if domain == "lock" else TIMEOUT)
        self.again(entity)

    def again(self, entity):
        """Its state is read anew when it is next asked for."""
        with self.lock:
            if entity in self.kept:
                self.kept[entity].again()

    def all(self):
        return self._ask("/api/states") or []


shared = House()
