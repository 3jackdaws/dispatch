"""What a file's card on the Artifacts tab shows of it (static/artifacts.js): a small still of a picture or of a PDF's first page,
the start of a text, and for a web page whether it has a thumbnail (thumbs.py, which draws that one).

Cards load by themselves, so a preview is never more than its file: the caller has opened that with the checks for opening it
(files.resolve, agent_files.open_file), and only what it read is given on. Pictures and PDFs are read by macOS's own sips, in a
process of its own, from a copy; nothing of theirs is given to the page but the JPEG made of them.
"""
import os
import shutil
import subprocess
import tempfile
import threading
from collections import OrderedDict

from . import thumbs

SIPS = "/usr/bin/sips"
SIDE = 480  # px of a still's width: a card is at most 300 pt wide, a row's tile 46
TALL = 1600  # px of its height at most: a card shows the top
SOURCE_MAX = 40 * 1024 * 1024  # bytes of a picture or PDF that gets one
SVG_MAX = 512 * 1024  # an SVG is given as it is: in an <img> it runs nothing and loads nothing
TEXT_MAX = thumbs.MAX  # bytes of a text that gets one: all of it is read for secrets first (agent_files.py)
START = 1800  # characters of a text's start
KEPT = 24 * 1024 * 1024  # bytes of stills kept in memory
PATIENCE = 10  # s that making one may take

_kept = OrderedDict()  # (path, its stat's mark) -> the JPEG, or None for one that can't be made
_lock = threading.Lock()
_few = threading.BoundedSemaphore(2)  # made at once


def mark(st) -> tuple:
    return st.st_mtime_ns, st.st_size, st.st_ino


def start(data: bytes) -> str:
    """The start of a text, to the end of a line where it can be."""
    text = data[:START * 4].decode("utf-8", "replace").removeprefix("\ufeff")
    if len(text) <= START:
        return text
    text = text[:START]
    return text[:text.rfind("\n") + 1] or text


def still(path: str, f, st, size=None):
    """A JPEG of the picture or PDF open as f, or None when there is none to be had. size: (width, height), when it is known."""
    if st.st_size > SOURCE_MAX:
        return None
    key = (path, mark(st))
    with _few:
        with _lock:
            if key in _kept:
                _kept.move_to_end(key)
                return _kept[key]
        made = _make(f, size)
        with _lock:
            _kept[key] = made
            while len(_kept) > 2000 or sum(len(v or b"") for v in _kept.values()) > KEPT:
                _kept.popitem(last=False)
        return made


def _make(f, size):
    if size:
        w, h = size
        w, h = min(w, SIDE), h * min(w, SIDE) / w
        by = ["--resampleWidth", str(max(1, round(w * min(1, TALL / h))))]
    else:
        by = ["-Z", str(SIDE * 3 // 2)]
    with tempfile.TemporaryDirectory(prefix="dispatch-preview-") as d:  # only this user can read it
        given, out = os.path.join(d, "in"), os.path.join(d, "out.jpg")
        try:
            with open(given, "wb") as copy:
                f.seek(0)
                shutil.copyfileobj(f, copy)
            subprocess.run([SIPS, *by, "-s", "format", "jpeg", "-s", "formatOptions", "70", given, "--out", out],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=PATIENCE, check=True)
            with open(out, "rb") as made:
                return made.read() or None
        except (OSError, subprocess.SubprocessError):
            return None
