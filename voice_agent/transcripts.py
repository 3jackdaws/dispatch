"""Transcripts: what each audio endpoint heard and what became of it, kept for browsing (the web UI's Transcripts tab).

One append-only JSON Lines file per endpoint (~/.config/voice-agent/transcripts/<endpoint id>.jsonl), one record per
finished phrase: when, what was heard, the wake phrase and its target, the outcome (sent, dropped, refused, ...) and the
speech's length. Records older than RETAIN_DAYS are pruned once a day, when the next one is written. Stdlib only, so
tests/ can import it.
"""
import json
import os
import re
import threading
import time

DIR = os.environ.get("VOICE_AGENT_TRANSCRIPTS") or os.path.expanduser("~/.config/voice-agent/transcripts")
RETAIN_DAYS = 30
DAY = 86400


def _file_name(eid):
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(eid)) + ".jsonl"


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

    def query(self, endpoint=None, since=None, until=None, before=None, limit=50):
        """Records newest first: {"transcripts": [...], "next": ts to pass as before for the next page, or None}.
        endpoint: an endpoint id (None: all); since/until: the time range (since inclusive, until exclusive); before:
        only records older than this, for the next page."""
        with self.lock:
            rows = [r for r in self._rows(endpoint)
                    if (since is None or r["ts"] >= since) and (until is None or r["ts"] < until)
                    and (before is None or r["ts"] < before)]
        rows.sort(key=lambda r: r["ts"], reverse=True)
        page = rows[:limit]
        more = len(rows) > limit
        return {"transcripts": page, "next": page[-1]["ts"] if more and page else None}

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
