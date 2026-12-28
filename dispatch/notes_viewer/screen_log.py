"""The screen log: what an installed app on a phone says about its screen at each transition (launch, opened, closed,
turned, to the background and back, and glass.js's repairs), sent by static/screen-log.js to POST /api/voice/screens.
Only the names and numbers listed here are taken, anything else refuses the whole request, so nothing a page could say
about notes, words typed or the token can end up in it. Kept as JSON lines, at most MAX_BYTES in KEEP + 1 files.

Read it with: python -m dispatch.notes_viewer.screen_log [--launches 5] [--raw] (make screen-log)
"""
import argparse
import collections
import json
import logging
import logging.handlers
import os
import re
import threading
import time

PATH = os.environ.get("NOTES_VIEWER_SCREEN_LOG", os.path.expanduser("~/Library/Logs/dispatch-screen.jsonl"))
MAX_BYTES = 1_000_000
KEEP = 2  # older files kept
BODY_LIMIT = 32 * 1024  # bytes of one POST
ENTRIES_MAX = 20  # entries in one POST (screen-log.js sends 15)
POSTS, WINDOW_S = 40, 60  # so many POSTs in so many seconds

EVENTS = {"launch", "reload", "open", "close", "turn", "resize", "background", "return", "heal", "heal-ok", "heal-failed",
          "heal-turned", "stuck", "tap", "finger", "keys-up", "keys-down"}
STATES = {f"{fold} {way}" for fold in ("open", "closed") for way in ("upright", "landscape")}
MARKS = {"glass", "wash", "solid", "more", "inset", "adrift", "high", "short", "strip-left", "strip-right",
         "in-prompt", "in-search", "in-other", "kb"}  # what kind of text box has the focus; the page is fitted to a keyboard
# glass.js readings(): also what POST /api/voice/screen writes to the notes log
NUMBERS = ("installed", "turned", "screenW", "screenH", "innerW", "innerH", "visualW", "visualH", "visualTop", "pageTop",
           "scrollY", "layoutW", "layoutH", "largeH", "bodyTop", "bodyH", "insetTop", "insetRight", "insetBottom",
           "insetLeft", "fingerTop", "repairs", "outerW", "outerH", "availW", "availH", "dpr", "vh", "svh", "dvh", "lost",
           "missing", "adrift", "short")
TAP_NUMBERS = ("tapX", "tapY", "offX", "offY", "tapInnerH", "click", "cancelled", "went")  # with the event tap only
FINGER_NUMBERS = ("offX", "offY")  # with the event finger: the first touch after a change, the screen's place less the page's
TAP = {"want", "target", "hit"}  # what was there: the button drawn there, what the touch went to, what a tap test finds
KINDS = {"back", "tab", "action", "topbar", "tabbar", "composer", "scrim", "menu", "panel", "toast", "list", "page", "body",
         "root", "other", "none"}
EXTRA = ("age", "ios", "safari", "build")  # ms since the page started, what the browser says it is, app.js's version
FIELDS = {"event", "launch", "n", "t", "after", "before", "state", "marks", "numbers"}
LAUNCH = re.compile(r"[0-9a-f]{8}")


def is_number(v, limit=1e5):
    return type(v) in (int, float) and abs(v) < limit  # not a bool, NaN or an infinity


def check(body, now=None):
    """The entries of a POST ({"entries": [...]}), or None when anything in it isn't as it should be."""
    now = time.time() if now is None else now
    entries = body.get("entries") if isinstance(body, dict) and set(body) == {"entries"} else None
    if not isinstance(entries, list) or not 1 <= len(entries) <= ENTRIES_MAX:
        return None
    for e in entries:
        tap = isinstance(e, dict) and e.get("event") == "tap"
        if not isinstance(e, dict) or set(e) != (FIELDS | {"tap"} if tap else FIELDS):
            return None
        if tap and not (isinstance(e["tap"], dict) and set(e["tap"]) == TAP
                        and all(isinstance(k, str) and k in KINDS for k in e["tap"].values())):
            return None
        words = (e["event"], e["launch"], e["before"], e["state"])
        if not all(isinstance(w, str) for w in words):
            return None
        if (e["event"] not in EVENTS or not LAUNCH.fullmatch(e["launch"]) or e["state"] not in STATES
                or e["before"] not in STATES | {""}):
            return None
        if type(e["n"]) is not int or not 0 <= e["n"] < 1e6 or not is_number(e["after"], 1e6):
            return None
        if not is_number(e["t"], 1e14) or not now - 90 * 86400 < e["t"] / 1000 < now + 86400:  # ms, by the phone's clock
            return None
        if (not isinstance(e["marks"], list) or len(e["marks"]) > len(MARKS)
                or not all(isinstance(m, str) and m in MARKS for m in e["marks"])):
            return None
        numbers = e["numbers"]
        if not isinstance(numbers, dict) or not numbers:
            return None
        for k, v in numbers.items():
            if k not in NUMBERS + EXTRA + (TAP_NUMBERS if tap else FINGER_NUMBERS if e["event"] == "finger" else ()) or not is_number(v, 1e11 if k == "build" else 1e5):
                return None
    return entries


class Log:
    """The file, and how often it may be written."""

    def __init__(self, path=None, clock=time.monotonic):
        self.path, self.clock = path, clock
        self._posts = collections.deque()
        self._lock = threading.Lock()
        self._file = None

    def allowed(self):
        with self._lock:
            now = self.clock()
            while self._posts and now - self._posts[0] >= WINDOW_S:
                self._posts.popleft()
            if len(self._posts) >= POSTS:
                return False
            self._posts.append(now)
            return True

    def write(self, entries):
        with self._lock:
            if self._file is None:
                path = self.path or PATH
                os.makedirs(os.path.dirname(path), exist_ok=True)
                self._file = logging.handlers.RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=KEEP, encoding="utf-8")
                self._file.setFormatter(logging.Formatter("%(message)s"))
            for e in entries:
                line = json.dumps(e, separators=(",", ":"))
                self._file.handle(logging.makeLogRecord({"msg": line}))

    def close(self):
        if self._file:
            self._file.close()


# ---- reading it

def read(path=None):
    """Every entry in the files, oldest first, once each (one sent again after a lost answer is there twice)."""
    path = path or PATH
    found = {}
    for name in [f"{path}.{i}" for i in range(KEEP, 0, -1)] + [path]:
        try:
            with open(name, encoding="utf-8") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                        found[e["launch"], e["n"]] = e
                    except (ValueError, KeyError, TypeError):
                        continue
        except OSError:
            continue
    return sorted(found.values(), key=lambda e: (e["t"], e["n"]))


def timeline(entries, launches=5):
    """The last launches as lines to read: one per sample, the event named on its first."""
    groups = {}
    for e in entries:
        groups.setdefault(e["launch"], []).append(e)
    out = []
    for launch, rows in list(groups.items())[-launches:]:
        first = rows[0]
        v = first["numbers"]
        out.append(f"{time.strftime('%a %b %d %H:%M:%S', time.localtime(first['t'] / 1000))}  launch {launch}  {first['state']}"
                   f"  (Safari {v.get('safari', '?')}, app.js {v.get('build', '?')})")
        for e in sorted(rows, key=lambda e: e["n"]):
            v = collections.defaultdict(lambda: "?", e["numbers"])
            name = e["event"] if not e["after"] else ""
            if e["before"] and e["before"] != e["state"]:
                name = f"{e['event']}: {e['before']} -> {e['state']}"
            clock = time.strftime("%H:%M:%S", time.localtime(e["t"] / 1000)) + f".{int(e['t']) % 1000:03}"
            if e["event"] == "tap":
                k = e["tap"]
                out.append(f"  {clock} tap at {v['tapX']},{v['tapY']} (screen +{v['offX']},+{v['offY']}) on {k['want']}: went to"
                           f" {k['target']}, test finds {k['hit']}, {'click' if v['click'] else 'NO CLICK'}"
                           f"{', cancelled' if v['cancelled'] else ''}{', page changed' if v['went'] else ''}"
                           f"  [{e['state']}, inner {v['innerW']}x{v['innerH']}, {' '.join(e['marks'])}]")
                continue
            short = "" if "?" in (v["innerH"], v["layoutH"]) or not 1 < v["innerH"] - v["layoutH"] < 200 else f"  ROOT {v['innerH'] - v['layoutH']:.0f} SHORT"
            offset = "" if v["pageTop"] in (0, "?") and v["scrollY"] in (0, "?") else f"  PAGE OFF ITS PLACE by {v['pageTop']}"
            if e["event"] == "finger":
                miss = "where it is drawn" if v["offX"] == v["offY"] == 0 else f"BESIDE IT by {v['offX']},{v['offY']}"
                out.append(f"  {clock} first finger, {e['after'] / 1000:.1f} s after: {miss}{short}{offset}"
                           f"  [{e['state']}, inner {v['innerW']}x{v['innerH']}, insets {v['insetTop']} {v['insetRight']}]")
                continue
            bar = ""
            if not set(e["marks"]) & {"in-prompt", "in-search", "in-other"} and "?" not in (v["outerH"], v["bodyH"], v["bodyTop"], v["innerW"]):
                left = v["outerH"] - v["bodyH"] - v["bodyTop"]
                bar = f"  {left:.0f} EMPTY UNDER THE PAGE" if left > 1 and v["innerW"] == v["outerW"] and v["bodyH"] else ""
            out.append(f"  {clock} +{int(e['after']):<5}{name or '...'}{short}{offset}{bar}")
            out.append(f"      screen {v['screenW']}x{v['screenH']} avail {v['availW']}x{v['availH']} outer {v['outerW']}x{v['outerH']}"
                       f" inner {v['innerW']}x{v['innerH']} visual {v['visualW']}x{v['visualH']}@{v['visualTop']}/{v['pageTop']}"
                       f" layout {v['layoutW']}x{v['layoutH']} body {v['bodyH']}@{v['bodyTop']} turned {v['turned']}")
            out.append(f"      vh {v['vh']} lvh {v['largeH']} svh {v['svh']} dvh {v['dvh']}  insets {v['insetTop']} {v['insetRight']}"
                       f" {v['insetBottom']} {v['insetLeft']}  finger {v['fingerTop']}  lost {v['lost']} missing {v['missing']}"
                       f"  repairs {v['repairs']}  adrift {v['adrift']} short {v['short']}  marks {' '.join(e['marks']) or 'none'}")
        out.append("")
    return "\n".join(out).rstrip() or "Nothing yet: open the app from the phone's home screen."


def main(argv=None):
    parser = argparse.ArgumentParser(description="The phone's screen log, as a timeline.")
    parser.add_argument("--launches", type=int, default=5, help="how many of the last launches (5)")
    parser.add_argument("--raw", action="store_true", help="the entries as JSON lines, all of them")
    args = parser.parse_args(argv)
    entries = read()
    print("\n".join(json.dumps(e) for e in entries) if args.raw else timeline(entries, max(1, args.launches)))


if __name__ == "__main__":
    main()
