"""Transcripts: what each audio endpoint heard and what became of it, kept for browsing (the web UI's Transcripts tab).

One append-only JSON Lines file per endpoint (~/.config/dispatch/transcripts/<endpoint id>.jsonl), one record per
finished phrase: when, what was heard, the wake phrase and its target, the outcome (sent, dropped, refused, ...) and the
speech's length. Records older than RETAIN_DAYS are pruned once a day, when the next one is written. Stdlib only, so
tests/ can import it.
"""
import json
import os
import re
import threading
import time

from . import check as compare, speech_models

DIR = os.environ.get("DISPATCH_TRANSCRIPTS") or os.path.expanduser("~/.config/dispatch/transcripts")
RETAIN_DAYS = 30
DAY = 86400
GROUP_GAP_SEC = 60.0  # a session's phrases are this close together at most (listening ends after 20 s idle)
ENDS = {"sent", "cancelled", "dropped", "refused", "clear", "new", "command", "ignored", "answered", "rejected"}  # outcomes that end a session
DROPPED = {"rejected", "own-voice"}  # what Dispatch dropped by itself: a false wake, or its own voice (rules.py)
WEAK = 0.5  # a part of a group that agrees with Parakeet less than this, on its own, is counted as weak


def _file_name(eid):
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(eid)) + ".jsonl"


def group(rows, gap=GROUP_GAP_SEC):
    """Records (any order) merged into groups, one per voice session: a record with a wake phrase starts a group, and
    an outcome in ENDS (sent, cancelled, ...) ends it, so "Computer ... cancel" is one entry. Records with no wake go
    with the open group of their endpoint, if the last one is less than gap seconds before; a typed prompt (the phone
    app's text box) is a group of its own, and so is Dispatch's own voice left out of a prompt ("own-voice"). A quick question's answer ("answered", which comes after the question was sent)
    goes with the endpoint's last group, if it's less than gap seconds before. A group is {endpoint, endpoint_name, start, end, parts (oldest first), text (the
    parts' texts joined), targets (the distinct actions), outcomes (outcome -> how many parts)}. The records stay as
    they are, in parts. Returns the groups oldest first. How well the two models agree is scored apart (score), as that is
    slow for a month of them."""
    open_, last, out = {}, {}, []  # endpoint -> the group still open for it, and its last group
    for r in sorted(rows, key=lambda r: r["ts"]):
        if r["outcome"] == "own-voice":  # apart: it isn't part of the prompt, which goes on
            out.append({"endpoint": r["endpoint"], "endpoint_name": r.get("endpoint_name") or r["endpoint"],
                        "start": r["ts"], "end": r["ts"], "parts": [r]})
            continue
        g = (last if r["outcome"] == "answered" else open_).get(r["endpoint"])
        if g is not None and not r.get("wake") and not r.get("typed") and r["outcome"] != "ignored" \
                and r["ts"] - g["end"] < gap:
            g["parts"].append(r)
            g["end"] = r["ts"]
        else:
            g = {"endpoint": r["endpoint"], "endpoint_name": r.get("endpoint_name") or r["endpoint"],
                 "start": r["ts"], "end": r["ts"], "parts": [r]}
            out.append(g)
        open_[r["endpoint"]] = None if r["outcome"] in ENDS else g
        last[r["endpoint"]] = g
    for g in out:
        parts = g["parts"]
        g["text"] = " ".join(p["text"] for p in parts if p.get("text"))
        g["targets"] = list(dict.fromkeys(p.get("action") or "type" for p in parts))
        g["outcomes"] = {}
        for p in parts:
            g["outcomes"][p["outcome"]] = g["outcomes"].get(p["outcome"], 0) + 1
    return out


def score(g):
    """A group with who heard it (by, speech_models.names), its agreement over the whole of it (the main model's texts against
    the backup's, for the parts it has heard: check.py on the names), how many
    parts disagree badly on their own (weak), so one short miss doesn't make the whole group look wrong, and in how many
    the backup heard nothing (silent)."""
    checked = [p for p in g["parts"] if "text" in (p.get("check") or {})]
    return {**g, "by": speech_models.names(g["parts"]),
            "agreement": round(compare.agreement(" ".join(p.get("text") or "" for p in checked),
                                                 " ".join(p["check"]["text"] for p in checked)), 3) if checked else None,
            "weak": sum(1 for p in checked if not p["check"].get("heard_nothing")
                        and compare.agreement(p.get("text"), p["check"]["text"]) < WEAK),
            "silent": sum(1 for p in g["parts"] if (p.get("check") or {}).get("heard_nothing") and p.get("text", "").strip())}


def heard(g):
    """A group (see group, score) as an agent reads it back (`dispatch heard`, GET /v1/transcripts/heard): its id (the one in
    the prompt's heard id, pipeline.heard_tail; "" for a prompt without one), when, where, the
    outcome, what was sent (or would have been), dropped: why Dispatch dropped it (DROPPED), else None, canary: what the main model heard (the text that was used), parakeet: what the second model heard, models: which they were, {main, second}, their agreement,
    the sentences that agree less than WEAK, each with both texts, ignored: the agent's note when it dropped the
    prompt (History.ignore), else None, haiku: Claude Haiku's check of a prompt the rules flagged (judge.py), else None, and voices: each phrase's speaker match ({voice, score, enrolled, cut}), in
    order, for the phrases that have one. parakeet and agreement are None when no part was heard by a second
    model (nobody asked, or it was typed); checked says how many of the parts were."""
    parts = g["parts"]
    checked = [p for p in parts if "text" in (p.get("check") or {})]
    weak = [s for p in checked if not p["check"].get("heard_nothing")
            for s in compare.sentences(p.get("text"), p["check"]["text"]) if s["agreement"] < WEAK]
    sent = [p.get("prompt") for p in parts if p["outcome"] in ("sent", "rejected") and p.get("prompt")]
    tagged = [p for p in parts if p.get("heard")]
    return {"id": tagged[-1]["heard"] if tagged else "",
            "ignored": next((p["ignored"] for p in reversed(tagged) if p.get("ignored")), None),
            "haiku": next((p["haiku"] for p in reversed(tagged) if p.get("haiku")), None), "ts": g["end"], "endpoint": g["endpoint"], "endpoint_name": g["endpoint_name"],
            "outcome": parts[-1]["outcome"], "dropped": parts[-1].get("reason") if parts[-1]["outcome"] in DROPPED else None, "typed": any(p.get("typed") for p in parts),
            "prompt": sent[-1] if sent else "", "canary": g["text"],
            "parakeet": " ".join(p["check"]["text"] for p in checked) if checked else None,
            "models": speech_models.names(parts), "agreement": g["agreement"], "checked": len(checked), "parts": len(parts),
            "silent": g["silent"], "weak": [{k: s[k] for k in ("canary", "parakeet", "agreement")} for s in weak],
            "voices": [p["speaker"] for p in parts if p.get("speaker")]}


def _shown(r):
    """A record as the page shows it: who heard it (by, speech_models.names), and its check with the alignment of the two texts (check.align), each sentence's score
    (check.sentences), and the agreement worked out again from that alignment, so records stored before a change to how
    it's scored show the current score. When the check has Parakeet's words, each column of the alignment ends with
    its words' [canary confidence, parakeet confidence, volume] (check.signals); a record without them has 4 columns."""
    c, r = r.get("check"), {**r, "by": speech_models.names([r])}
    if not isinstance(c, dict) or "text" not in c:
        return r
    text, parakeet = r.get("text"), c["text"]
    cols = compare.align(text, parakeet)
    sig = compare.signals(text, parakeet, c.get("words"))
    if sig is not None:
        cols = [(*col, s) for col, s in zip(cols, sig)]
    return {**r, "check": {**c, "agreement": round(compare.agreement(text, parakeet), 3), "alignment": cols,
                           "sentences": compare.sentences(text, parakeet)}}


class History:
    def __init__(self, path=DIR, retain_days=RETAIN_DAYS, clock=time.time):
        self.path, self.retain, self.clock = path, retain_days * DAY, clock
        self.lock = threading.Lock()
        self.pruned_day = None
        self.prune()

    def file(self, eid):
        return os.path.join(self.path, _file_name(eid))

    def add(self, eid, name, entry):
        """Append one record: entry holds ts, outcome, text and the rest (see pipeline.VoiceInput.record)."""
        row = {"endpoint": eid, "endpoint_name": name, **entry}
        day = int(entry["ts"] // DAY)
        with self.lock:
            os.makedirs(self.path, exist_ok=True)
            with open(self.file(eid), "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            if day != self.pruned_day:
                self.prune()

    def _rows(self, eid=None):
        """Every stored record (of one endpoint, or all), oldest first in each file. Bad lines are skipped."""
        if eid is not None:
            names = [_file_name(eid)]
        else:
            names = sorted(n for n in os.listdir(self.path) if n.endswith(".jsonl")) if os.path.isdir(self.path) else []
        for name in names:
            try:
                with open(os.path.join(self.path, name), encoding="utf-8") as f:
                    lines = f.readlines()
            except OSError:
                continue
            for line in lines:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and "ts" in row:
                    yield row

    def query(self, endpoint=None, since=None, until=None, before=None, limit=50, grouped=False):
        """Newest first: {"transcripts": [...], "next": the before for the next page, or None}.
        endpoint: an endpoint id (None: all); since/until: the time range (since inclusive, until exclusive); before:
        only entries older than this, for the next page. grouped: the entries are groups (see group), each with its
        parts, and a group is never split between pages: its end is what before compares with. Otherwise the entries are
        the records themselves, compared by their time."""
        with self.lock:
            rows = [r for r in self._rows(endpoint)
                    if (since is None or r["ts"] >= since) and (until is None or r["ts"] < until)
                    and (grouped or before is None or r["ts"] < before)]
        if grouped:
            rows = [g for g in group(rows) if before is None or g["end"] < before]
            key = "end"
        else:
            key = "ts"
        rows.sort(key=lambda r: r[key], reverse=True)
        page = rows[:limit]
        more = len(rows) > limit
        if grouped:
            page = [{**score(g), "parts": [_shown(p) for p in g["parts"]]} for g in page]
        else:
            page = [_shown(r) for r in page]
        return {"transcripts": page, "next": page[-1][key] if more and page else None}

    def heard(self, endpoint=None, limit=5, everything=False, hid=None):
        """The latest voice sessions (groups), newest first, as heard() gives them: only the ones that sent a prompt
        or that Dispatch dropped, unless everything. hid: only the one whose prompt has that heard id, on any endpoint."""
        with self.lock:
            rows = list(self._rows(endpoint))
        groups = [g for g in group(rows) if everything or hid or "sent" in g["outcomes"] or DROPPED & set(g["outcomes"])]
        if hid:
            groups = [g for g in groups if any(p.get("heard") == hid for p in g["parts"])]
        groups.sort(key=lambda g: g["end"], reverse=True)
        return [heard(score(g)) for g in groups[:limit]]

    def parts(self, hid):
        """The records of the voice session whose prompt has this heard id, oldest first; [] when there is none."""
        with self.lock:
            rows = list(self._rows())
        return next((g["parts"] for g in group(rows) if any(p.get("heard") == hid for p in g["parts"])), [])

    def add_checks(self, eid, checks):
        """Put a second opinion on an endpoint's records: {phrase id: check (check.summary)}. The file is rewritten in place."""
        full = self.file(eid)
        with self.lock:
            with open(full, encoding="utf-8") as f:
                lines = f.readlines()
            for i, line in enumerate(lines):
                if '"phrase": "' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("phrase") in checks:
                    lines[i] = json.dumps({**row, "check": checks[row["phrase"]]}, ensure_ascii=False) + "\n"
            tmp = full + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.writelines(lines)
            os.replace(tmp, full)

    def ignore(self, hid, reason=""):
        """Mark the prompt with this id (its "sent" record) as dropped by the agent it went to: it judged the prompt
        wasn't really said (a false wake, or words Canary invented). -> the record's endpoint id, or None if no record
        has that id. The file is rewritten in place, as prune does."""
        return self.mark(hid, "ignored", {"ts": round(self.clock(), 2), "reason": str(reason or "")})

    def mark(self, hid, key, value):
        """Add key: value to the record with this heard id. -> its endpoint id, or None if no record has that id."""
        with self.lock:
            names = sorted(n for n in os.listdir(self.path) if n.endswith(".jsonl")) if os.path.isdir(self.path) else []
            for name in names:
                full = os.path.join(self.path, name)
                try:
                    with open(full, encoding="utf-8") as f:
                        lines = f.readlines()
                except OSError:
                    continue
                for i, line in enumerate(lines):
                    if f'"heard": "{hid}"' not in line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict) or row.get("heard") != hid:
                        continue
                    lines[i] = json.dumps({**row, key: value}, ensure_ascii=False) + "\n"
                    tmp = full + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        f.writelines(lines)
                    os.replace(tmp, full)
                    return row["endpoint"]
        return None

    def prune(self):
        """Drop records older than RETAIN_DAYS. Each file is rewritten in place, through a temporary file."""
        cutoff = self.clock() - self.retain
        self.pruned_day = int(self.clock() // DAY)
        if not os.path.isdir(self.path):
            return
        for name in os.listdir(self.path):
            if not name.endswith(".jsonl"):
                continue
            full = os.path.join(self.path, name)
            try:
                with open(full, encoding="utf-8") as f:
                    lines = f.readlines()
                kept = [line for line in lines if _ts(line) >= cutoff]
                if len(kept) != len(lines):
                    tmp = full + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        f.writelines(kept)
                    os.replace(tmp, full)
            except OSError:
                continue


def _ts(line):
    try:
        return float(json.loads(line)["ts"])
    except (ValueError, KeyError, TypeError):
        return 0.0  # a line that isn't a record goes
