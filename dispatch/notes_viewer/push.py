"""Notifications on the phone (Web Push): which devices have them on and for what, and what sends one.

A device turns them on in the app (static/push.js): its browser gives an address at its push service and two keys, kept here in
HOME (devices.json, and vapid.pem, this server's own key; both readable only by the user). webpush.py encrypts and sends.

What sends one (EVENTS, each switched on or off by device):
  worker    a dispatch work worker that reports to the notes agent finished or failed
  input     the notes agent, or one of those workers, waits for an answer on its screen (a permission, a question)
  reply     the notes agent finished its reply to a prompt from a phone (a web endpoint), never a room's
  message   dispatch notify (POST /api/voice/push/send, from the Mac itself only)

Watcher finds the first three by looking every POLL_SEC, only while a device has notifications on. What was there when it
started isn't news. A device that has the page it is about on screen (it asks for it every few seconds, with its id) isn't
notified, except of a message.
"""
import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

from .. import asks, places, work
from ..voice import agent as voice_runs
from . import agent_view, files, voice_control

try:
    from . import webpush
except ImportError:  # the package cryptography isn't there: the rest of the companion site works without it
    webpush = None

log = logging.getLogger("notes_viewer.push")

HOME = Path(os.environ.get("NOTES_VIEWER_PUSH") or os.path.expanduser("~/.config/dispatch/push"))
EVENTS = {"worker": "A worker finishes or fails", "input": "The agent needs an answer from you",
          "reply": "A reply to a prompt from your phone", "message": "Messages sent with dispatch notify"}
DEVICES_MAX = 20
TITLE_MAX, BODY_MAX = 60, 160  # characters shown
KEEP_SEC = 6 * 3600  # how long a push service keeps one for a phone that is off
TEST_KEEP_SEC = 300
RETRY_SEC = 4  # a push service that didn't answer, or was busy, is asked once more after this
POLL_SEC = 3
SETTLE_SEC = 2  # the agent has been idle, or waiting, this long: it isn't between two steps
BACKGROUND_SEC = 60  # a reply with a task still running in the background is held this long for the task
SEEN_SEC = 10  # a device that asked for a page this lately has it on screen (it asks every 2 or 4 s)
LOOK_SEC = 7  # how long such a device has to ask again after the event; else it was put away, and is notified
OPEN = re.compile(r"#/[!-~]{0,600}")  # the page a tap opens: the app's own (app.js route)
DEVICE_ID = re.compile(r"[0-9a-f]{16}")


class Refused(Exception):
    """Can't be done, in words for the page."""


def device_id(endpoint):
    return hashlib.sha256(endpoint.encode()).hexdigest()[:16]


def device_name(agent):
    """What kind of device a User-Agent is, for the list and the log."""
    return next((name for mark, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Macintosh", "Mac"),
                                         ("Windows", "Windows"), ("Linux", "Linux")) if mark in (agent or "")), "Browser")


def plain(text, limit):
    """Markdown as a line of plain text, clipped."""
    text = re.sub(r"```.*?(```|$)", " ", str(text or ""), flags=re.S)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"^\s*(#+|[-*+>]|\d+\.)\s+", "", text, flags=re.M)
    return work.clip(re.sub(r"\*\*|__|`", "", text), limit)


class Push:
    """The devices, and sending to them. home: the folder of its files. send: webpush.send, or a test's stand-in."""

    def __init__(self, home=None, send=None, clock=time.time, sleep=time.sleep, site=places.site):
        self.home, self._send = Path(home or HOME), send
        self.clock, self.sleep, self.site = clock, sleep, site
        self.lock = threading.Lock()  # the files
        self._devices = self._vapid = None  # read when first needed
        self.looks = {}  # device id -> (when it last asked for a page, which: "agent" or a worker's id)

    # -- the files

    def _folder(self):
        self.home.mkdir(parents=True, exist_ok=True)
        os.chmod(self.home, 0o700)

    def devices(self):
        """{id: device}, as they are now (a copy)."""
        with self.lock:
            return {k: dict(d) for k, d in self._read().items()}

    def _read(self):
        if self._devices is None:
            try:
                with open(self.home / "devices.json", encoding="utf-8") as f:
                    self._devices = json.load(f)
            except FileNotFoundError:
                self._devices = {}
            except ValueError:  # they turn it on again
                log.error("can't read %s: starting with no devices", self.home / "devices.json")
                self._devices = {}
        return self._devices

    def _change(self, change):
        """change(devices) under the lock, then saved."""
        with self.lock:
            devices = {k: dict(d) for k, d in self._read().items()}
            out = change(devices)
            self._folder()
            tmp = self.home / "devices.json.tmp"
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                json.dump(devices, f, indent=1)
            os.replace(tmp, self.home / "devices.json")
            self._devices = devices
            return out

    def vapid(self):
        with self.lock:
            if self._vapid is None:
                self._folder()
                self._vapid = webpush.Vapid.load(self.home / "vapid.pem")
            return self._vapid

    def contact(self):
        """The address the push services get for this server: the site's own. Refused when there is none."""
        if webpush is None:
            raise Refused("The Mac is missing a package: run uv pip install -r requirements.txt, then make notes-restart.")
        try:
            site = self.site()
        except ValueError:
            site = ""
        if not site:
            raise Refused("The companion site's address isn't set: set it on the Mac, in Settings, Companion and phone.")
        return site

    # -- the page's calls: (HTTP status, answer)

    def info(self):
        """What the page needs before it can turn them on: the public key, and the kinds of event."""
        events = [{"id": k, "label": v} for k, v in EVENTS.items()]
        try:
            self.contact()
            return 200, {"key": self.vapid().public, "events": events}
        except Refused as e:
            return 200, {"key": None, "reason": str(e), "events": events}
        except (OSError, ValueError) as e:
            log.error("push key: %s", e)
            return 200, {"key": None, "reason": "The Mac can't read its notification key.", "events": events}

    def control(self, action, body, agent=""):
        """on, state, events, off or test, for the device whose address is in the body."""
        body = body if isinstance(body, dict) else {}
        try:
            if action == "on":
                return 200, self.turn_on(body, agent)
            endpoint = body.get("endpoint")
            did = device_id(endpoint) if isinstance(endpoint, str) else None
            if action == "off":
                self.forget(did)
                return 200, {"on": False}
            if did not in self.devices():
                return (200, {"on": False}) if action == "state" else (404, {"error": "Notifications are off on this device."})
            if action == "events":
                events = self._events(body.get("events"))
                self._change(lambda ds: ds[did]["events"].update(events) if did in ds else None)
            elif action == "test":
                self.test(did)
            elif action != "state":
                return 404, {"error": "not found"}
            return 200, self.view(did)
        except Refused as e:
            return 400, {"error": str(e)}

    def view(self, did):
        d = self.devices().get(did)
        return {"on": True, "id": did, "events": {**dict.fromkeys(EVENTS, True), **d["events"]}} if d else {"on": False}

    @staticmethod
    def _events(events):
        if not isinstance(events, dict) or not all(k in EVENTS and isinstance(v, bool) for k, v in events.items()):
            raise Refused("expected which events, on or off")
        return events

    def turn_on(self, body, agent):
        """{subscription: {endpoint, keys: {p256dh, auth}}, old?}: old, the address this device had before, whose switches it keeps."""
        self.contact()
        sub = body.get("subscription") if isinstance(body.get("subscription"), dict) else {}
        keys = sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
        endpoint = sub.get("endpoint")
        try:
            host = webpush.check_endpoint(endpoint)
            webpush.check_keys(keys.get("p256dh"), keys.get("auth"))
        except ValueError as e:
            raise Refused(f"Can't use this subscription: {e}.") from None
        did, old = device_id(endpoint), body.get("old")

        def add(devices):
            before = devices.pop(device_id(old), None) if isinstance(old, str) else None
            before = devices.get(did) or before or {}
            if did not in devices and len(devices) >= DEVICES_MAX:
                raise Refused("Too many devices have notifications on.")
            devices[did] = {"endpoint": endpoint, "p256dh": keys["p256dh"], "auth": keys["auth"], "name": device_name(agent),
                            "events": before.get("events") or dict.fromkeys(EVENTS, True), "added": self.clock()}
        self._change(add)
        log.info("notifications on: %s %s (%s)", device_name(agent), did, host)
        return self.view(did)

    def forget(self, did, why="turned off"):
        if did in self.devices():
            name = self._change(lambda ds: ds.pop(did, {}).get("name"))
            log.info("notifications off: %s %s (%s)", name, did, why)

    def test(self, did):
        status, said = self._to(did, self.message("Dispatch", "Notifications work on this device.", "#/voice", "test"), TEST_KEEP_SEC)
        if status in (404, 410):
            raise Refused("This device's subscription has ended. Turn notifications on again.")
        if not 200 <= status < 300:
            raise Refused(f"The push service didn't take it ({said or status}).")

    # -- sending

    def message(self, title, body, open_, tag):
        """The message a browser gets, as Safari's Declarative Web Push has it: iOS 18.4 and later can show it, and open its
        page, without the service worker; anywhere else sw.js reads the same words."""
        words = {"title": plain(title, TITLE_MAX) or "Dispatch", "body": plain(body, BODY_MAX), "tag": tag, "lang": "en",
                 "navigate": f"{self.contact()}/{open_}"}
        return json.dumps({"web_push": 8030, "notification": words}, ensure_ascii=False).encode()

    def _to(self, did, payload, ttl):
        """Send to one device -> (HTTP status, what the push service said); 0 when it can't be reached. One it says is gone is
        forgotten."""
        device = self.devices().get(did)
        if not device:
            return 410, ""
        for left in (1, 0):
            try:
                status, said = (self._send or webpush.send)(self.vapid(), self.contact(), device, payload, ttl)
            except (OSError, ValueError) as e:
                status, said = 0, f"{type(e).__name__}: {e}"
            if not left or not (status == 0 or status == 429 or status >= 500):
                break
            self.sleep(RETRY_SEC)
        reason = re.search(r'"reason"\s*:\s*"(\w+)"', said)
        said = reason[1] if reason else plain(said, 120)
        if status in (404, 410):
            self.forget(did, f"the push service says it is gone: {status}")
        elif not 200 <= status < 300:
            log.warning("push to %s %s: %s %s", device["name"], did, status or "not reached", said)
        return status, said

    def seen(self, did, page):
        """A device asked for page, so it has it on screen (server.py; its id is in the request's header)."""
        if did and DEVICE_ID.fullmatch(did) and did in self.devices():
            self.looks[did] = (self.clock(), page)

    def _looking(self, did, pages, since):
        at, page = self.looks.get(did, (0, None))
        return at > since and page in pages

    def notify(self, event, title, body, open_="#/agent", tag=None):
        """Send to every device that has this event on -> (devices sent to, devices that failed). One with the page on screen gets it
        only if it was put away just then: it is looked at again, for LOOK_SEC."""
        now = self.clock()
        payload = self.message(title, body, open_, tag or f"{event}-{int(now * 1000)}")
        left = [did for did, d in self.devices().items() if d["events"].get(event, True)]
        pages = () if event == "message" else ("agent", open_.rsplit("/", 1)[-1])  # the Agent page shows its workers too
        looking = [did for did in left if self._looking(did, pages, now - SEEN_SEC)]
        done = []
        for group in ([d for d in left if d not in looking], looking):
            if group is looking and group:
                until = now + LOOK_SEC
                while self.clock() < until and not all(self._looking(d, pages, now) for d in group):
                    self.sleep(0.5)
                group = [d for d in group if not self._looking(d, pages, now)]
            done += [200 <= self._to(did, payload, KEEP_SEC)[0] < 300 for did in group]
        log.info("push %s: sent to %d of %d device(s)", event, sum(done), len(left))
        return sum(done), len(done) - sum(done)

    def send(self, body):
        """POST /api/voice/push/send: {text, title?, open?} from the Mac itself (dispatch notify) -> (HTTP status, answer)."""
        body = body if isinstance(body, dict) else {}
        text, title, open_ = body.get("text"), body.get("title") or "Dispatch", body.get("open") or "#/agent"
        if not set(body) <= {"text", "title", "open"} or not isinstance(text, str) or not text.strip() or not isinstance(title, str):
            return 400, {"error": "expected {text, title?, open?}"}
        if not isinstance(open_, str) or not OPEN.fullmatch(open_):
            return 400, {"error": "open is a page of the app, such as #/agent"}
        try:
            sent, failed = self.notify("message", title, text, open_)
        except Refused as e:
            return 400, {"error": str(e)}
        return 200, {"sent": sent, "failed": failed}


def notes_workers():
    """The workers whose report goes to the notes agent, as recorded (work.Store): the ones the app can open."""
    return [m for m in work.Store().all() if work.same_dir(m.get("report_to"), files.NOTES_ROOT)]


def notes_session():
    """The notes agent's session now, or None."""
    return voice_control.prompt_info()[1].get("session")


def phone_names():
    """The names of the endpoints that are phones: what a prompt from one is marked with."""
    return {e["name"] for e in voice_control._endpoints_from_file() if e.get("kind") == "web"}


def transcript(sid):
    """(the session's turns, its transcript file), or ([], None)."""
    if not agent_view.SESSION_ID.match(sid or ""):
        return [], None
    path = agent_view.projects_dir() / f"{sid}.jsonl"
    try:
        return agent_view._load(path)["turns"], str(path)
    except OSError:
        return [], None


def phone_reply(turns, phones):
    """The last prompt from a phone and Claude's answer to it, up to the next prompt: ((when, words), (when, text)); None when
    there is none, or no answer yet. A worker's report is a prompt from where its task was given, but not one of the user's."""
    last = next((i for i in range(len(turns) - 1, -1, -1) if turns[i]["role"] == "user" and turns[i].get("endpoint") in phones
                 and not turns[i].get("report")), None)
    answer = next((t for t in turns[last + 1:] if t["role"] == "assistant"), None) if last is not None else None
    return ((turns[last]["time"], turns[last]["text"]), (answer["time"], answer["text"])) if answer else None


class Tasks(work.Background):
    """The background tasks a session has out, and when each was started: one that an earlier prompt left isn't this one's."""

    def __init__(self, clock=time.time):
        super().__init__(clock)
        self.at = {}

    def see(self, raw):
        before = set(self.out)
        super().see(raw)
        for task in self.out - before:
            self.at[task] = voice_runs._epoch(json.loads(raw).get("timestamp")) or self.clock()

    def since(self, file, when):
        return any(self.at.get(task, 0) >= (when or 0) for task in self.poll(file))


class Watcher:
    """Looks for what is worth a notification. The collaborators are given for tests."""

    def __init__(self, push, workers=notes_workers, session=notes_session, info=voice_runs.session_info, read=transcript,
                 phones=phone_names, clock=time.time, asked=asks.opened):
        self.push, self.workers, self.session, self.info, self.read = push, workers, session, info, read
        self.phones, self.clock, self.open_asks = phones, clock, asked
        self.tasks = Tasks(clock)
        self.jobs = None  # worker id -> (its reports, whether it failed) as last seen; None: not looked yet
        self.asked = {}  # session -> since when it has been waiting for an answer, already told
        self.told = None  # the last phone prompt whose answer was told, and what was told: (prompt, answer, still working)

    def start(self):
        threading.Thread(target=self.run, name="push", daemon=True).start()

    def run(self):
        while True:
            try:
                for event in self.poll():
                    # one that waits for a phone to look away doesn't hold up the next
                    threading.Thread(target=self.tell, args=event, daemon=True).start()
            except Exception:  # noqa: BLE001 -- the next look may work
                log.exception("looking for what to notify of")
            time.sleep(POLL_SEC)

    def tell(self, *event):
        try:
            self.push.notify(*event)
        except Refused as e:
            log.warning("no notification: %s", e)
        except Exception:  # noqa: BLE001
            log.exception("sending a notification")

    def poll(self):
        """The events since the last look: [(event, title, body, page to open, tag)]."""
        if not self.push.devices():
            self.jobs = self.told = None
            return []
        first = self.jobs is None
        jobs, out = self.workers(), []
        now = {m["id"]: (m.get("reports") or 0, m.get("status") == work.FAILED) for m in jobs}
        for m in [] if first else jobs:
            reports, failed = self.jobs.get(m["id"], (0, False))
            page, name = f"#/agent/worker/{m['id']}", m.get("title") or work.fallback_title(m.get("prompt"))
            if now[m["id"]][1] and not failed:
                out.append(("worker", "Worker failed", f"{name}: {m.get('error') or 'no reason given'}", page, f"worker-{m['id']}-failed"))
            elif now[m["id"]][0] > reports:
                said = work.reply(m.get("transcript"))
                out.append(("worker", "Worker finished", f"{name}: {said}" if said else name, page, f"worker-{m['id']}-{now[m['id']][0]}"))
        self.jobs = now
        sid = self.session()
        waiting = {}
        for m in jobs:
            if m.get("status") == work.RUNNING and m.get("session"):
                waiting[m["session"]] = ("Worker needs an answer", m.get("title") or "", f"#/agent/worker/{m['id']}")
        if sid:
            waiting[sid] = ("Dispatch needs an answer", "Open the conversation to answer.", "#/agent")
        infos = {s: self.info(s) or {} for s in waiting}
        opened = {a.get("session"): a["at"] for a in reversed(self.open_asks())}  # a background sub-agent's leaves the session busy
        for s, words in waiting.items():
            since = self.since(infos[s], "waiting") or opened.get(s)
            if since is None:
                self.asked.pop(s, None)
            elif s not in self.asked and self.clock() - since >= SETTLE_SEC:
                self.asked[s] = since
                if not first:
                    out.append(("input", *words, f"input-{s[:8]}-{int(since)}"))
        self.asked = {s: t for s, t in self.asked.items() if s in waiting}
        out += self.reply(sid, infos.get(sid) or {}, first)
        return out

    @staticmethod
    def since(info, status):
        """When Claude Code went to this status (epoch s), or None when it isn't in it."""
        at = info.get("statusUpdatedAt")
        return at / 1000 if info.get("status") == status and at else None

    def reply(self, sid, info, first):
        """The answer to the last prompt from a phone, once Claude is idle. With a task still running in the background the answer
        may be only "I'm on it": it is held for a while, told as it is, and what comes after the task is told too."""
        idle = self.since(info, "idle")
        if not first and (idle is None or self.clock() - idle < SETTLE_SEC):
            return []
        turns, path = self.read(sid)
        found = phone_reply(turns, self.phones())
        if not found:
            return []
        prompt, (at, text) = (sid, *found[0]), found[1]
        if first:
            under_way = idle is None and turns[-1]["role"] == "assistant" and turns[-1]["time"] == at  # still to be told
            self.told = None if under_way else (prompt, at, False)
            return []
        working = self.tasks.since(path, prompt[1])
        before = self.told if self.told and self.told[0] == prompt else None
        if before and (not before[2] or working or before[1] == at):
            return []
        if working and self.clock() - idle < BACKGROUND_SEC:
            return []
        self.told = (prompt, at, working)
        return [("reply", "Dispatch replied", text or "The reply is in the conversation.", "#/agent", f"reply-{int(at or 0)}")]


shared = Push()
