"""One rotating log for the service (~/Library/Logs/voice-agent.log), plus the last lines in memory for the UI."""
import collections
import logging
import logging.handlers
import os

LOG_PATH = os.environ.get("VOICE_AGENT_LOG") or os.path.expanduser("~/Library/Logs/voice-agent.log")  # a test instance: its own
RECENT = collections.deque(maxlen=400)  # formatted lines, newest last

_fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")


class _Ring(logging.Handler):
    def emit(self, record):
        RECENT.append(self.format(record))


def setup(path=LOG_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    root = logging.getLogger("voice_agent")
    root.setLevel(logging.INFO)
    root.handlers.clear()
    # 5 MB per file, 4 kept: the file never grows past about 25 MB
    file = logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=4, encoding="utf-8")
    ring = _Ring()
    for h in (file, ring):
        h.setFormatter(_fmt)
        root.addHandler(h)
    root.propagate = False
    return root


def get(name):
    return logging.getLogger(f"voice_agent.{name}")


def tail(n=200):
    return list(RECENT)[-n:]
