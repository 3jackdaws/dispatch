"""Progress while voice input loads (stdlib only, so tests/ can import it).

Loading takes half a minute in a few long steps that report nothing themselves, so progress is by stage:
each stage's share of the bar comes from how long it took last time (remembered in CACHE). The app
animates the bar across a stage over its expected time, so it moves smoothly but never runs ahead.
"""
import json
import os
import time

CACHE = os.path.expanduser("~/Library/Caches/com.ian.dispatch/voice-load.json")

# (key, label, seconds it usually takes): measured on an M3 Ultra
STAGES = [
    ("libraries", "loading PyTorch", 1),
    ("detector", "loading the voice detector", 0.5),
    ("nemo", "loading NeMo", 4),
    ("model", "loading Canary-Qwen 2.5B", 27),
    ("gpu", "moving the model to the GPU", 1.5),
    ("parakeet", "loading Parakeet (the second opinion)", 3),
    ("speaker", "loading the speaker model", 2),
    ("warmup", "warming up", 0.5),
]
LABELS = {key: label for key, label, _ in STAGES}
DOWNLOAD = "download"  # instead of "model" the first time: no telling how long it takes
LABELS[DOWNLOAD] = "downloading Canary-Qwen 2.5B (5 GB, first time only)"


class LoadProgress:
    def __init__(self, emit, path=CACHE, clock=time.monotonic):
        self.emit, self.path, self.clock = emit, path, clock
        self.expected = {key: secs for key, _, secs in STAGES}
        try:
            with open(path) as f:
                self.expected.update({k: float(v) for k, v in json.load(f).items() if k in self.expected})
        except (OSError, ValueError, AttributeError):
            pass
        self.took = {}
        self.current = self.started = None

    def stage(self, key):
        """Start a stage (a key of STAGES, or DOWNLOAD)."""
        self.finish_stage()
        self.current, self.started = key, self.clock()
        keys = [k for k, _, _ in STAGES]
        i = keys.index("model" if key == DOWNLOAD else key)
        total = sum(self.expected.values()) or 1
        before = sum(self.expected[k] for k in keys[:i])
        event = {"event": "voice", "state": "loading", "reason": LABELS[key]}
        if key == DOWNLOAD:
            event["progress"] = None  # indeterminate
        else:
            event.update(progress=round(before / total, 3), next=round((before + self.expected[key]) / total, 3),
                         eta=round(self.expected[key], 1), left=round(total - before))
        self.emit(event)

    def finish_stage(self):
        if self.current in self.expected:
            self.took[self.current] = round(self.clock() - self.started, 1)
        self.current = None

    def done(self):
        """Loading finished: remember how long each stage took, for next time."""
        self.finish_stage()
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w") as f:
                json.dump({**self.expected, **self.took}, f)
        except OSError:
            pass
