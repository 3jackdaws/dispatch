#!/usr/bin/python3 -I
"""The schedule: timers, alarms and delayed or recurring requests, each run on the endpoint (room) it was set from.

An entry is one of three kinds:
  timer   a duration ("10m"): when it ends, chimes and "Your 10 minute timer is done" on the endpoint's speaker
  alarm   a clock time, once or recurring: chimes and "It's 7:30 AM. Your alarm." there
  action  a prompt run when it's due, through Dispatch's normal routing as if said on the endpoint: to the house agent
          (target "home", the reply spoken there) or to a Claude Code agent session (target "agent:<dir>", tagged
          [from <endpoint>], whose spoken reply goes to that endpoint). Checked against the endpoint's permissions when
          it's set and again when it runs.

Kept in ~/.config/dispatch/schedule.json, written atomically (a temp file, renamed). Every entry holds its next due
time as wall-clock epoch seconds (absolute, UTC), fixed when it's set, never a time left, so a restart only compares it
to the clock. A recurring entry keeps its rule ({"days": [0-6, Monday 0], "time": "HH:MM"} in local time, or
{"interval": seconds}); after each run the next due time is worked out from the rule in local time, so DST moves with it.
On startup a missed one-off fires at once, saying how late it is; a missed recurring entry runs once if it's less than
GRACE_SEC late, else it skips to its next time (logged).

Ways in: a spoken timer request on a home wake phrase (parse_request: answered by the service, before the house agent
or Assist), the house agent's schedule tools (this file run as an MCP server, `schedule.py mcp`), the HTTP API
(GET/POST /v1/schedule, DELETE /v1/schedule/{id, label or all}), and this file as a command for Claude Code sessions
(bin/dispatch: `dispatch timer 10m tea`, `dispatch schedule add|list|cancel`). Times on the command are explicit;
reading "next Friday after lunch" is the calling agent's job.

Stdlib only and no relative imports, so it runs as a script with the system Python (and tests/ can import it).
"""
import argparse
import datetime
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

PATH = os.environ.get("DISPATCH_SCHEDULE") or os.path.expanduser("~/.config/dispatch/schedule.json")
GRACE_SEC = 3 * 3600  # a recurring entry missed by more than this (the service was down) skips to its next time
MAX_TIMER_SEC = 24 * 3600
MIN_INTERVAL_SEC = 60
KEEP_DONE = 30  # finished one-off entries kept, with their results, for the list

NUMBERS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen".split())}
NUMBERS.update({w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)})
NUMBERS.update({"a": 1, "an": 1, "couple": 2, "few": 3})
UNITS = {"second": 1, "seconds": 1, "sec": 1, "secs": 1, "s": 1,
         "minute": 60, "minutes": 60, "min": 60, "mins": 60, "m": 60,
         "hour": 3600, "hours": 3600, "hr": 3600, "hrs": 3600, "h": 3600,
         "day": 86400, "days": 86400, "d": 86400}
FRACTIONS = {"half": 0.5, "quarter": 0.25}
JOINERS = {"and", "of"}
DURATION_WORDS = set(NUMBERS) | set(UNITS) | set(FRACTIONS) | JOINERS
LABEL_STOP = {"a", "an", "the", "new", "another", "my", "me", "please", "for", "us"}
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAY_SETS = {"daily": list(range(7)), "everyday": list(range(7)), "day": list(range(7)), "weekday": list(range(5)),
            "weekend": [5, 6]}


# -- durations and spoken timer requests

def _tokens(text):
    return re.findall(r"\d+(?:\.\d+)?|[a-z]+", str(text).lower())


def _number(tok):
    if re.fullmatch(r"\d+(?:\.\d+)?", tok):
        return float(tok)
    return NUMBERS.get(tok)


def parse_duration(text):
    """Seconds in a duration as written or said: "10m", "1h30m", "90s", "2d", "1:30" (minutes:seconds), "10"
    (minutes), "ten minutes", "an hour and a half", "half an hour", "two and a half minutes", "1 hour 15 minutes".
    None if there's no duration in it."""
    s = str(text or "").strip().lower()
    m = re.fullmatch(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", s.replace(" ", ""))
    if s and m and any(m.groups()):
        d, h, mi, se = (int(g or 0) for g in m.groups())
        return d * 86400 + h * 3600 + mi * 60 + se or None
    m = re.fullmatch(r"(\d+):(\d{1,2})(?::(\d{1,2}))?", s)
    if m:
        a, b, c = int(m.group(1)), int(m.group(2)), m.group(3)
        return (a * 3600 + b * 60 + int(c) if c is not None else a * 60 + b) or None
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return round(float(s) * 60) or None
    total, num, frac, joined, last_unit, saw_unit = 0.0, None, None, False, None, False
    for tok in _tokens(s):
        n = _number(tok)
        if tok in UNITS:
            amount = num if num is not None else 1
            total += amount * (frac or 1) * UNITS[tok]
            num, frac, joined, last_unit, saw_unit = None, None, False, UNITS[tok], True
        elif tok in FRACTIONS:
            if joined and num is not None:  # "two and a half" minutes
                num += FRACTIONS[tok]
            elif joined and last_unit:  # an hour "and a half"
                total += FRACTIONS[tok] * last_unit
            else:  # "half" an hour
                frac, num = FRACTIONS[tok], None
            joined = False
        elif tok in ("a", "an"):
            if num is None and frac is None and not joined:
                num = 1
        elif n is not None:
            if num is not None and num >= 20 and num % 10 == 0 and n < 10:
                num += n  # twenty five
            else:
                num = n
        elif tok == "and":
            joined = True
    if not saw_unit:
        return None
    return round(total) or None


def describe(seconds, before_noun=False):
    """A duration for speech: "10 minutes", "1 hour 30 minutes", "45 seconds". before_noun: "10 minute" (a 10 minute
    timer). The two largest units only: an hour-long wait's seconds don't matter."""
    seconds = int(round(seconds))
    d, rest = divmod(seconds, 86400)
    h, rest = divmod(rest, 3600)
    m, s = divmod(rest, 60)
    parts = [f"{v} {unit}{'' if v == 1 or before_noun else 's'}"
             for v, unit in ((d, "day"), (h, "hour"), (m, "minute"), (s, "second")) if v]
    return " ".join(parts[:2]) or "0 seconds"


def _duration_span(words):
    """(start, end) of the longest run of duration words in words that has a unit in it, or None."""
    best, i = None, 0
    while i < len(words):
        if words[i] in DURATION_WORDS or _number(words[i]) is not None:
            j = i
            while j < len(words) and (words[j] in DURATION_WORDS or _number(words[j]) is not None):
                j += 1
            run = words[i:j]
            while run and run[-1] in JOINERS | {"a", "an"}:  # "... for ten minutes and a" isn't part of it
                run, j = run[:-1], j - 1
            if any(w in UNITS for w in run) and (best is None or j - i > best[1] - best[0]):
                best = (i, j)
            i = max(j, i + 1)
        else:
            i += 1
    return best


def _label(words):
    out = [w for w in words if w not in LABEL_STOP and w not in UNITS]
    return " ".join(out) or None


def parse_request(text):
    """What a spoken timer request asks, or None if it isn't one (alarms and the rest go to the house agent, which has
    the schedule tools): ("set", seconds, label or None), ("cancel", label or None or "all"), ("list",)."""
    t = re.sub(r"^\[from [^\]]*\]\s*", "", str(text or "")).lower()
    words = re.findall(r"\d+(?:\.\d+)?|[a-z]+", t.replace("-", " "))
    if "timer" not in words and "timers" not in words:
        return None
    joined = " ".join(words)
    if re.search(r"\b(cancel|stop|delete|remove|clear|kill)\b", joined) or "turn off" in joined:
        if re.search(r"\ball\b", joined) or "timers" in words:
            return ("cancel", "all")
        m = re.search(r"\b(?:cancel|stop|delete|remove|clear|kill|turn off)\b(.*?)\btimer\b", joined)
        return ("cancel", _label(m.group(1).split()) if m else None)
    if re.search(r"\b(how (much|long)|left|remaining|check|what|which|any|list)\b", joined) \
            and not re.search(r"\b(set|start|make|create|put)\b", joined):
        return ("list",)
    span = _duration_span(words)
    if span is None:
        return None
    seconds = parse_duration(" ".join(words[span[0]:span[1]]))
    if not seconds:
        return None
    idx = words.index("timer") if "timer" in words else len(words)
    start = 0
    for k, w in enumerate(words[:idx]):
        if w in ("set", "start", "make", "create", "put", "timer"):
            start = k + 1
    label = _label([w for k, w in enumerate(words[start:idx], start) if not span[0] <= k < span[1]])
    if label is None:  # "... for ten minutes called pasta"
        rest = " ".join(w for k, w in enumerate(words[idx + 1:], idx + 1) if not span[0] <= k < span[1])
        m = re.match(r"^(?:for|on)?\s*(?:called|named|labell?ed|for)\s+(.+)$", rest.strip())
        if m:
            label = _label(m.group(1).split())
    return ("set", min(seconds, MAX_TIMER_SEC), label)


# -- clock times and rules (local time)

def _local(day, hh, mm):
    """Epoch seconds of a local wall-clock time on a date. mktime with isdst -1 picks the offset in force that day, so
    08:00 stays 08:00 across a DST change."""
    return time.mktime((day.year, day.month, day.day, hh, mm, 0, 0, 0, -1))


def parse_clock(s):
    """(hour, minute) of "07:30", "7:30am", "7pm", "19", "noon", "midnight"; None if it isn't one."""
    s = str(s).strip().lower().replace(".", "").replace(" ", "")
    if s in ("noon", "midday"):
        return 12, 0
    if s == "midnight":
        return 0, 0
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(am|pm)?", s)
    if not m:
        return None
    hh, mm, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap:
        if not 1 <= hh <= 12:
            return None
        hh = hh % 12 + (12 if ap == "pm" else 0)
    if hh > 23 or mm > 59:
        return None
    return hh, mm


def _day_index(word):
    w = word.strip().lower()
    return DAYS.index(w[:3]) if w[:3] in DAYS and (len(w) == 3 or w.startswith(
        ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "tues", "thur", "thurs"))) else None


def parse_at(s, now=None):
    """Epoch seconds of an explicit time: "07:30" or "7pm" (the next time it comes round, local), "today 18:00",
    "tomorrow 06:00", "fri 12:00" (the next Friday, or today if it's still ahead), "2026-12-25 07:30" (local), or ISO
    8601 with an offset ("2026-12-25T07:30:00Z"). ValueError if it can't be read."""
    now = time.time() if now is None else now
    s = str(s or "").strip()
    try:  # ISO 8601: with an offset it's absolute; without, local
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.timestamp() if dt.tzinfo else _local(dt.date(), dt.hour, dt.minute) + dt.second
    except ValueError:
        pass
    today = datetime.date.fromtimestamp(now)
    parts = re.sub(r"\s+at\s+", " ", s.lower()).split(None, 1)
    if len(parts) == 2 and parse_clock(parts[1]) is not None and not parse_clock(s):
        day, hm = parts[0], parse_clock(parts[1])
        if day == "today":
            return _local(today, *hm)
        if day == "tomorrow":
            return _local(today + datetime.timedelta(days=1), *hm)
        wd = _day_index(day)
        if wd is None:
            raise ValueError(f"can't read the day in {s!r}")
        for k in range(8):
            d = today + datetime.timedelta(days=k)
            if d.weekday() == wd and _local(d, *hm) > now:
                return _local(d, *hm)
    hm = parse_clock(s)
    if hm is None:
        raise ValueError(f"can't read the time {s!r}: use HH:MM, YYYY-MM-DD HH:MM, tomorrow HH:MM or a weekday and HH:MM")
    t = _local(today, *hm)
    return t if t > now else _local(today + datetime.timedelta(days=1), *hm)


def parse_rule(s):
    """A recurring rule: "daily 08:00", "weekdays 7:30", "weekends 9am", "mon,wed,fri 18:00", "friday 12:00" ->
    {"days": [...], "time": "HH:MM", "text": s}; "30m", "2h", "every 2h" -> {"interval": seconds, "text": s}."""
    raw = str(s or "").strip()
    t = re.sub(r"^every\s+", "", raw.lower())
    if " " not in t.strip() or re.fullmatch(r"[\d.]+\s*[a-z]+", t):
        sec = parse_duration(t)
        if sec and not re.fullmatch(r"\d+", t):
            if sec < MIN_INTERVAL_SEC:
                raise ValueError(f"an interval is at least {MIN_INTERVAL_SEC} s")
            return {"interval": sec, "text": raw}
    m = re.fullmatch(r"(.*?)\s+(?:at\s+)?(\S+(?:\s*[ap]\.?m\.?)?)", t)
    hm = parse_clock(m.group(2)) if m else None
    if hm is not None:
        days = set()
        for w in re.split(r"[,\s/&]+", m.group(1)):
            if not w or w == "and":
                continue
            key = w[:-1] if w.endswith("s") and w[:-1] in DAY_SETS else w
            if key in DAY_SETS:
                days |= set(DAY_SETS[key])
            elif _day_index(w.rstrip("s")) is not None:
                days.add(_day_index(w.rstrip("s")))
            else:
                raise ValueError(f"can't read the days in {raw!r}")
        if days:
            return {"days": sorted(days), "time": f"{hm[0]:02d}:{hm[1]:02d}", "text": raw}
    raise ValueError(f"can't read {raw!r}: use daily|weekdays|weekends|mon,wed,... HH:MM, or an interval like 2h")


def next_due(rule, after):
    """The first time the rule comes round after the epoch time after: in local time for a day rule, so DST is kept."""
    if "interval" in rule:
        return after + rule["interval"]
    hh, mm = (int(x) for x in rule["time"].split(":"))
    day = datetime.date.fromtimestamp(after)
    for k in range(8):
        d = day + datetime.timedelta(days=k)
        if d.weekday() in rule["days"]:
            t = _local(d, hh, mm)
            if t > after:
                return t
    raise ValueError(f"rule {rule!r} never comes round")


def describe_rule(rule):
    if "interval" in rule:
        return f"every {describe(rule['interval'])}"
    names = {tuple(range(7)): "every day", (0, 1, 2, 3, 4): "weekdays", (5, 6): "weekends"}
    return f"{names.get(tuple(rule['days'])) or ', '.join(DAYS[d] for d in rule['days'])} at {rule['time']}"


# -- the entries

class Schedule:
    """The entries, kept in a file. fire(entry, late_seconds) is called in this module's thread when one is due, and
    returns what became of it (a short result), or None if it will tell record() later. A one-off entry is off the list
    by then (in done); a recurring one already has its next due time. missed(entry, late_seconds) is called for a
    recurring entry skipped because it was too late (see due). Thread-safe."""

    def __init__(self, path=PATH, fire=None, clock=time.time, log=None, missed=None):
        self.path, self.fire, self.clock, self.missed = path, fire, clock, missed
        self.log = log or (lambda msg: None)
        self.cond = threading.Condition()
        self.items, self.done = [], []
        try:
            with open(path) as f:
                data = json.load(f)
            self.items = [e for e in data.get("entries", []) if isinstance(e, dict) and "next_due" in e and "id" in e]
            self.done = [e for e in data.get("done", []) if isinstance(e, dict)][-KEEP_DONE:]
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        self.thread = None

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = f"{self.path}.{os.getpid()}.tmp"
            with open(tmp, "w") as f:
                json.dump({"entries": self.items, "done": self.done}, f, indent=2)
            os.replace(tmp, self.path)  # atomic: a crash leaves the old file or the new one
        except OSError:
            pass  # they still run; they just won't survive a restart

    def start(self):
        self.thread = threading.Thread(target=self._run, name="schedule", daemon=True)
        self.thread.start()

    def list(self, done=False):
        now = self.clock()
        with self.cond:
            items = sorted(self.items, key=lambda e: e["next_due"])
            finished = [dict(e) for e in self.done]
        out = [{**e, "left": max(0.0, round(e["next_due"] - now, 1))} for e in items]
        return (out, finished[::-1]) if done else out

    def add(self, kind, due, label=None, endpoint=None, endpoint_name=None, rule=None, action="announce", target=None,
            prompt=None, duration=None):
        """A new entry; due is its first due time (epoch seconds). Returns it."""
        now = self.clock()
        if kind not in ("timer", "alarm", "action"):
            raise ValueError(f"unknown kind {kind!r}")
        if due < now - 1:
            raise ValueError("that time has passed")
        e = {"id": uuid.uuid4().hex[:6], "kind": kind, "label": (str(label).strip() or None) if label else None,
             "endpoint": endpoint, "endpoint_name": endpoint_name, "action": action, "target": target,
             "prompt": prompt, "rule": rule, "duration": duration, "created_at": now, "next_due": float(due),
             "last_run": None, "last_result": None, "runs": 0}
        with self.cond:
            self.items.append(e)
            self._save()
            self.cond.notify_all()
        return {**e, "left": max(0.0, due - now)}

    def cancel(self, ref=None, kinds=None):
        """Remove entries: by id, by label, "all", or (ref None or "next") the one due first. kinds limits it
        (("timer",) for "cancel the timer"). Returns the removed ones."""
        with self.cond:
            items = sorted((e for e in self.items if not kinds or e["kind"] in kinds), key=lambda e: e["next_due"])
            if ref in ("all", "*"):
                gone = items
            elif not ref or ref == "next":
                gone = items[:1]
            else:
                r = str(ref).strip().lower()
                gone = [e for e in items if e["id"] == r] or [e for e in items if (e.get("label") or "").lower() == r]
            ids = {e["id"] for e in gone}
            self.items = [e for e in self.items if e["id"] not in ids]
            if gone:
                self._save()
                self.cond.notify_all()
        return gone

    def record(self, eid, result):
        """What became of an entry's last run (a reply, "refused: ...", an error), when it's known after fire returned."""
        with self.cond:
            for e in self.items + self.done:
                if e["id"] == eid:
                    e["last_result"] = str(result)[:300]
            self._save()

    def due(self):
        """Take the entries that are due: [(entry, seconds late)]. A one-off goes to done; a recurring one gets its next
        due time, and is skipped (not returned) if it's more than GRACE_SEC late, so a long outage runs it at most once."""
        now = self.clock()
        out, skipped = [], []
        with self.cond:
            for e in sorted(self.items, key=lambda e: e["next_due"]):
                if e["next_due"] > now:
                    continue
                late = now - e["next_due"]
                if e.get("rule"):
                    e["next_due"] = next_due(e["rule"], now)
                    if late > GRACE_SEC:
                        e["last_result"] = f"skipped: missed by {describe(late)}"
                        self.log(f"schedule {e['id']}: missed by {describe(late)}, next {time.ctime(e['next_due'])}")
                        skipped.append((dict(e), late))
                        continue
                else:
                    self.items = [x for x in self.items if x["id"] != e["id"]]
                    self.done = (self.done + [e])[-KEEP_DONE:]
                e["last_run"], e["runs"] = now, e.get("runs", 0) + 1
                out.append((dict(e), late))
            if out or skipped:
                self._save()
        for e, late in skipped:
            if self.missed:
                self.missed(e, late)
        return out

    def _run(self):
        while True:
            for e, late in self.due():
                try:
                    result = self.fire(e, late) if self.fire else None
                except Exception as x:  # noqa: BLE001 -- the next entry still runs
                    result = f"error: {x}"
                if result is not None:
                    self.record(e["id"], result)
            with self.cond:
                nxt = min((e["next_due"] for e in self.items), default=None)
                wait = 3600 if nxt is None else nxt - self.clock()
                if wait > 0:
                    self.cond.wait(min(wait, 30))  # woken early by add and cancel; 30 s caps clock jumps (sleep)


# -- what's said

def clock_words(epoch):
    """A local time for speech: "7:30 AM", "7 AM"."""
    lt = time.localtime(epoch)
    return time.strftime("%-I:%M %p" if lt.tm_min else "%-I %p", lt)


def done_text(e, late=0):
    """What's said when a timer or alarm is due (its last_run is when it was taken off the schedule)."""
    due = (e.get("last_run") or time.time()) - late
    if e["kind"] == "timer":
        what = f"The {e['label']} timer" if e.get("label") else f"Your {describe(e['duration'], True)} timer"
        on_time = f"{what} is done."
    else:
        what = f"Your {e['label']} alarm" if e.get("label") else "Your alarm"
        on_time = f"It's {clock_words(due)}. {what}."
    if late >= 60:
        return f"{what} went off {describe(round(late / 60) * 60)} ago, while I was off."
    return on_time


def when_text(e, now=None):
    now = time.time() if now is None else now
    if e["kind"] == "timer":
        return f"for {describe(e['duration'])}"
    if e.get("rule"):
        return describe_rule(e["rule"])
    days = (datetime.date.fromtimestamp(e["next_due"]) - datetime.date.fromtimestamp(now)).days
    day = "today" if days == 0 else "tomorrow" if days == 1 else time.strftime("%A %B %-d", time.localtime(e["next_due"]))
    return f"for {day} at {clock_words(e['next_due'])}"


def set_reply(e):
    """What's said (or returned) when an entry is set."""
    name = {"timer": "timer", "alarm": "alarm", "action": "request"}[e["kind"]]
    label = e.get("label") if e["kind"] != "action" else None
    return f"OK, {label + ' ' if label else ''}{name} set {when_text(e, e['created_at'])}."


def list_reply(items):
    """Spoken: the timers running and how long each has left."""
    items = [e for e in items if e["kind"] == "timer"]
    if not items:
        return "There are no timers running."
    parts = [f"{e['label'] + ' timer' if e.get('label') else 'a timer'} with {describe(max(1, round(e['left'])))} left"
             for e in items]
    lead = "There's " if len(parts) == 1 else f"There are {len(parts)} timers: "
    return lead + (parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]) + "."


def cancel_reply(gone, ref):
    if not gone:
        return f"There's no {ref} timer." if ref and ref != "all" else "There are no timers running."
    if len(gone) == 1:
        return f"Cancelled the {gone[0]['label'] + ' ' if gone[0].get('label') else ''}{gone[0]['kind']}."
    return f"Cancelled {len(gone)} timers."


def summary(e, now=None):
    """One line for the command and the house agent's list."""
    now = time.time() if now is None else now
    what = e.get("label") or (e.get("prompt") if e["kind"] == "action" else e["kind"])
    left = describe(max(1, round(e["next_due"] - now)))
    target = f" -> {e['target']}" if e.get("action") == "prompt" else ""
    where = f" on {e['endpoint_name']}" if e.get("endpoint_name") else ""
    rule = f", {describe_rule(e['rule'])}" if e.get("rule") else ""
    at = time.strftime("%a %H:%M", time.localtime(e["next_due"]))
    return f"{e['id']}  {e['kind']}: {what}{target}{where}, in {left} ({at}{rule})"


# -- the command (bin/dispatch) and the house agent's MCP server

def _base():
    return os.environ.get("DISPATCH_URL") or f"http://127.0.0.1:{os.environ.get('DISPATCH_PORT', '8881')}"


def call(method, path, body=None, timeout=10):
    """The service's API: (status, JSON body). Status 0 if it isn't answering."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(_base() + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except ValueError:
            return e.code, {"error": str(e)}
    except OSError as e:
        return 0, {"error": f"Dispatch isn't answering on {_base()} ({e})"}


def _error(body):
    return body.get("error") or "; ".join(body.get("errors") or []) or str(body.get("detail") or "failed")


def _ok(status, body):
    if status == 404 and body.get("detail") == "Not Found":
        sys.exit("dispatch: the running service has no schedule yet: rebuild it (make app in Dispatch's folder)")
    if not 200 <= status < 300:
        sys.exit(f"dispatch: {_error(body)}")
    return body


def _add(body):
    e = _ok(*call("POST", "/v1/schedule", {k: v for k, v in body.items() if v is not None}))["entry"]
    print(f"set {summary(e)}")
    return 0


def cli(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["mcp"]:
        return mcp_server()
    if argv[:1] == ["timer"]:
        rest = argv[1:]
        if rest[:1] in (["list"], ["ls"]):
            return cli(["schedule", "list"])
        if rest[:1] in (["cancel"], ["rm"]):
            return cli(["schedule", "cancel", *rest[1:]])
        p = argparse.ArgumentParser(prog="dispatch timer", description="A timer that rings on an endpoint's speaker.")
        p.add_argument("duration", help="10m, 1h30m, 90s, 1:30")
        p.add_argument("label", nargs="*", help="what it's for, said when it ends")
        p.add_argument("--endpoint", "-e", help="the endpoint (room) by name or id (default: the first)")
        a = p.parse_args(rest)
        return _add({"in": a.duration, "label": " ".join(a.label) or None, "endpoint": a.endpoint})
    if argv[:1] == ["schedule"]:
        argv = argv[1:]
    p = argparse.ArgumentParser(prog="dispatch schedule", description="Timers, alarms and scheduled requests.")
    sub = p.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add", help="add an entry")
    when = add.add_mutually_exclusive_group(required=True)
    when.add_argument("--in", dest="in_", metavar="DURATION", help="after a duration: 10m, 1h30m, 3d")
    when.add_argument("--at", help='a time: "07:30", "tomorrow 06:00", "fri 12:00", "2026-12-25 07:30", ISO 8601')
    when.add_argument("--every", help='"daily 08:00", "weekdays 7:30", "mon,wed,fri 18:00", or an interval "2h"')
    add.add_argument("--endpoint", "-e", help="the endpoint (room) by name or id: where it rings, or runs as if said")
    add.add_argument("--label", "-l", help="what it's for (said when it rings)")
    add.add_argument("--prompt", "-p", help="a request to run when it's due, instead of ringing")
    add.add_argument("--target", "-t", help="where --prompt goes: home, agent (the endpoint's agent session), or "
                                            "agent:<dir>, agent:@<agent> (default: agent if the endpoint may use one, else home)")
    lst = sub.add_parser("list", help="the entries")
    lst.add_argument("--done", action="store_true", help="also the finished ones, with their results")
    lst.add_argument("--json", action="store_true")
    cn = sub.add_parser("cancel", help="remove entries: an id, a label, or all (default: the one due first)")
    cn.add_argument("ref", nargs="*")
    a = p.parse_args(argv)
    if a.cmd == "add":
        return _add({"in": a.in_, "at": a.at, "every": a.every, "endpoint": a.endpoint, "label": a.label,
                     "prompt": a.prompt, "target": a.target})
    if a.cmd == "list":
        body = _ok(*call("GET", "/v1/schedule"))
        if a.json:
            print(json.dumps(body, indent=2))
            return 0
        print("\n".join(summary(e) for e in body["entries"]) or "nothing scheduled")
        if a.done:
            for e in body.get("done", []):
                ran = time.strftime("%a %H:%M", time.localtime(e.get("last_run") or 0))
                print(f"done {e['id']}  {e['kind']}: {e.get('label') or e.get('prompt') or ''} at {ran}: {e.get('last_result')}")
        return 0
    ref = " ".join(a.ref) or "next"
    gone = _ok(*call("DELETE", "/v1/schedule/" + urllib.parse.quote(ref, safe="")))["cancelled"]
    print("\n".join(f"cancelled {e['id']} {e['kind']} {e.get('label') or e.get('prompt') or ''}".rstrip()
                    for e in gone) or "nothing to cancel")
    return 0 if gone else 1


MCP_TOOLS = [
    {"name": "schedule_add",
     "description": "Set a timer, an alarm, or a home request to run later, in the room the request came from. Give "
                    "exactly one of in, at, every. Without prompt it rings and says the label; with prompt, the prompt "
                    "is run then as a home request (as if said in this room) and the reply is spoken there.",
     "inputSchema": {"type": "object", "properties": {
         "in": {"type": "string", "description": "a duration: 10m, 1h30m, 3d"},
         "at": {"type": "string", "description": "local time: HH:MM (the next time it comes round), tomorrow HH:MM, "
                                                 "a weekday and HH:MM (fri 12:00), or YYYY-MM-DD HH:MM"},
         "every": {"type": "string", "description": "recurring: daily HH:MM, weekdays HH:MM, weekends HH:MM, "
                                                    "mon,wed,fri HH:MM, or an interval like 2h"},
         "label": {"type": "string", "description": "a few words: what it's for"},
         "prompt": {"type": "string", "description": "a home request to run when it's due, e.g. turn off the porch light"}},
         "additionalProperties": False}},
    {"name": "schedule_list", "description": "The timers, alarms and scheduled requests, soonest first.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "schedule_cancel", "description": "Cancel entries by id, by label, or all; without ref, the one due first.",
     "inputSchema": {"type": "object", "properties": {"ref": {"type": "string"}}, "additionalProperties": False}},
]


def mcp_call(name, args, endpoint, api=call):
    """One of the house agent's schedule tools -> (text, is_error). The endpoint is the one the request came from (set by
    house.py), and a prompt always goes to home: the house agent can't reach a Claude Code agent session."""
    if name == "schedule_add":
        keys = [k for k in ("in", "at", "every") if args.get(k)]
        if len(keys) != 1:
            return "give exactly one of in, at, every", True
        body = {k: args[k] for k in ("in", "at", "every", "label", "prompt") if args.get(k)}
        body["endpoint"] = endpoint
        if args.get("prompt"):
            body["target"] = "home"
        status, res = api("POST", "/v1/schedule", body)
        if status != 201:
            return _error(res), True
        return f"{res['reply']} ({summary(res['entry'])})", False
    if name == "schedule_list":
        status, res = api("GET", "/v1/schedule", None)
        if status != 200:
            return _error(res), True
        return "\n".join(summary(e) for e in res["entries"]) or "nothing scheduled", False
    if name == "schedule_cancel":
        status, res = api("DELETE", "/v1/schedule/" + urllib.parse.quote(args.get("ref") or "next", safe=""), None)
        if status != 200:
            return _error(res), True
        return "\n".join(f"cancelled {summary(e)}" for e in res["cancelled"]) or "nothing matched", False
    return f"no tool {name}", True


def mcp_server(stdin=sys.stdin, stdout=sys.stdout, api=call):
    """A minimal MCP server on stdio (JSON-RPC, one message per line) with the schedule tools, for the house agent."""
    endpoint = os.environ.get("DISPATCH_ENDPOINT") or None
    for line in stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict) or "id" not in msg:
            continue  # a notification
        method, params = msg.get("method"), msg.get("params") or {}
        reply = {"jsonrpc": "2.0", "id": msg["id"]}
        if method == "initialize":
            reply["result"] = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                               "capabilities": {"tools": {}}, "serverInfo": {"name": "dispatch-schedule", "version": "1"}}
        elif method == "tools/list":
            reply["result"] = {"tools": MCP_TOOLS}
        elif method == "tools/call":
            text, bad = mcp_call(params.get("name"), params.get("arguments") or {}, endpoint, api)
            reply["result"] = {"content": [{"type": "text", "text": text}], "isError": bad}
        elif method == "ping":
            reply["result"] = {}
        else:
            reply["error"] = {"code": -32601, "message": f"no method {method}"}
        stdout.write(json.dumps(reply) + "\n")
        stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(cli())
