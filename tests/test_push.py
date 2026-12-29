"""Notifications on the phone: the standard's own encryption example and what a push service checks (webpush.py), which
addresses are posted to, the devices and their switches, the routes, what is worth a notification and what isn't
(push.py), dispatch notify, the page's card (static/push.js) and the service worker's part (static/sw.js), both in node.
Nothing is sent: the push service is a stand-in, and the files are in a temporary folder.

Run with `make test`.
"""
import contextlib
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from dispatch import notify, work
from dispatch.notes_viewer import agent_view, push, server, webpush

STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"
NODE = shutil.which("node")
SITE = "https://notes.example.com"
APPLE = "https://web.push.apple.com/QOabc"
UA_PUBLIC = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
UA_AUTH = "BTBZMqHH6r4Tts7J_aSIgg"
IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X)"


def subscription(url=APPLE):
    return {"endpoint": url, "keys": {"p256dh": UA_PUBLIC, "auth": UA_AUTH}}


class Standard(unittest.TestCase):
    def test_the_example_of_rfc_8291(self):
        private = int.from_bytes(webpush.unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big")
        got = webpush.encrypt(b"When I grow up, I want to be a watermelon", UA_PUBLIC, UA_AUTH,
                              key=ec.derive_private_key(private, ec.SECP256R1()), salt=webpush.unb64("DGv6ra1nlYgDCS1FRnbzlw"))
        self.assertEqual(webpush.b64(got), "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocIn"
                         "mYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")

    def test_a_message_never_goes_over_the_4096_bytes_all_push_services_take(self):
        self.assertEqual(len(webpush.encrypt(b"x" * webpush.PAYLOAD_MAX, UA_PUBLIC, UA_AUTH)), 4096)
        with self.assertRaises(ValueError):
            webpush.encrypt(b"x" * (webpush.PAYLOAD_MAX + 1), UA_PUBLIC, UA_AUTH)

    def test_the_signed_token_is_what_apple_asks_for(self):
        now = [1_000_000]
        vapid = webpush.Vapid(ec.generate_private_key(ec.SECP256R1()), clock=lambda: now[0])
        header = vapid.header("web.push.apple.com", SITE)
        token, public = header.removeprefix("vapid t=").split(", k=")
        head, claims, signature = token.split(".")
        self.assertEqual(json.loads(webpush.unb64(head)), {"typ": "JWT", "alg": "ES256"})
        self.assertEqual(json.loads(webpush.unb64(claims)), {"aud": "https://web.push.apple.com", "exp": 1_043_200, "sub": SITE})
        raw = webpush.unb64(signature)
        key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), webpush.unb64(public))
        key.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                   f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
        now[0] += 3600
        self.assertEqual(vapid.header("web.push.apple.com", SITE), header)  # not a new one each time
        now[0] += 6 * 3600
        self.assertNotEqual(vapid.header("web.push.apple.com", SITE), header)


class Addresses(unittest.TestCase):
    def test_only_https_on_a_known_push_service(self):
        for good in (APPLE, "https://fcm.googleapis.com/fcm/send/a:b", "https://updates.push.services.mozilla.com/wpush/v2/x",
                     "https://wns2-by3p.notify.windows.com/w/?token=a%2b", "https://web.push.apple.com:443/x"):
            webpush.check_endpoint(good)
        for bad in (None, 5, "", "http://web.push.apple.com/x", "https://127.0.0.1/x", "https://localhost/x", "https://192.168.1.194/x",
                    "https://[::1]/x", "https://homeassistant.local/x", "https://evil.example/web.push.apple.com",
                    "https://web.push.apple.com.evil.example/x", "https://evilpush.apple.com/x", "https://push.apple.com/x",
                    "https://web.push.apple.com@127.0.0.1/x", "https://a:b@web.push.apple.com/x", "https://web.push.apple.com:8881/x",
                    "https://127.0.0.1\\.push.apple.com/x", "https://web.push.apple.com/x y", "https://web.push.apple.com/x\r\nHost: a",
                    "https://web.push.apple.com:99999/", "file:///etc/passwd", APPLE + "x" * 1100):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                webpush.check_endpoint(bad)

    def test_a_known_name_at_an_address_inside_is_not_connected_to(self):
        for inside in ("127.0.0.1", "192.168.1.194", "10.8.0.1", "169.254.1.1", "::1", "fd00::1", "::ffff:127.0.0.1"):
            found = [(0, 0, 0, "", ("17.188.143.46", 443)), (0, 0, 0, "", (inside, 443))]
            with self.subTest(inside=inside), mock.patch.object(socket, "getaddrinfo", return_value=found), \
                    mock.patch.object(socket, "create_connection") as connect, self.assertRaises(OSError):
                webpush.post(APPLE, b"", {})
            connect.assert_not_called()

    def test_keys_that_are_no_keys(self):
        for p256dh, auth in ((UA_PUBLIC, "short"), (UA_PUBLIC[:-4], UA_AUTH), ("B" + "A" * 86, UA_AUTH), (None, None), ("é", UA_AUTH)):
            with self.subTest(p256dh=p256dh), self.assertRaises(ValueError):
                webpush.check_keys(p256dh, auth)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "push"
        self.sent, self.answers, self.now = [], [], 1_000_000.0
        self.push = self.make()

    def make(self):
        return push.Push(self.home, send=self.fake_send, clock=lambda: self.now, sleep=self.pass_time, site=lambda: SITE)

    def fake_send(self, vapid, contact, device, payload, ttl):
        self.sent.append((device["endpoint"], json.loads(payload)["notification"], ttl, contact))
        answer = self.answers.pop(0) if self.answers else (201, "")
        if isinstance(answer, Exception):
            raise answer
        return answer

    def pass_time(self, sec):
        self.now += sec

    def on(self, url=APPLE, **more):
        status, got = self.push.control("on", {"subscription": subscription(url), **more}, IPHONE)
        self.assertEqual(status, 200, got)
        return got["id"]


class Devices(Base):
    def test_the_key_and_the_devices_are_the_users_only_and_are_kept(self):
        did = self.on()
        public = self.push.info()[1]["key"]
        self.assertEqual(stat.S_IMODE(os.stat(self.home).st_mode), 0o700)
        for name in ("vapid.pem", "devices.json"):
            self.assertEqual(stat.S_IMODE(os.stat(self.home / name).st_mode), 0o600)
        self.assertNotIn("PRIVATE", json.dumps(self.push.info()))
        again = self.make()
        self.assertEqual(again.info()[1]["key"], public)
        self.assertEqual(again.control("state", {"endpoint": APPLE})[1]["id"], did)

    def test_a_key_that_cant_be_read_is_not_replaced(self):
        self.home.mkdir()
        (self.home / "vapid.pem").write_text("garbage")
        with self.assertLogs("notes_viewer.push", "ERROR"):
            self.assertIsNone(self.push.info()[1]["key"])
        self.assertEqual((self.home / "vapid.pem").read_text(), "garbage")

    def test_on_switches_and_off(self):
        self.on()
        self.assertEqual(self.push.control("events", {"endpoint": APPLE, "events": {"worker": False}})[1]["events"],
                         {"worker": False, "input": True, "reply": True, "message": True})
        self.on()  # again: its switches stay
        self.assertFalse(self.push.control("state", {"endpoint": APPLE})[1]["events"]["worker"])
        other = "https://web.push.apple.com/QOnew"
        self.on(other, old=APPLE)  # the browser changed its address
        self.assertEqual([d["endpoint"] for d in self.push.devices().values()], [other])
        self.assertFalse(self.push.control("state", {"endpoint": other})[1]["events"]["worker"])
        self.assertEqual(self.push.control("events", {"endpoint": other, "events": {"other": True}})[0], 400)
        self.assertEqual(self.push.control("off", {"endpoint": other}), (200, {"on": False}))
        self.assertEqual(self.push.devices(), {})
        self.assertEqual(self.push.control("test", {"endpoint": other})[0], 404)

    def test_what_isnt_a_subscription_is_refused(self):
        for body in (None, {}, {"subscription": {}}, {"subscription": subscription("https://127.0.0.1:8881/v1/speech")},
                     {"subscription": {"endpoint": APPLE, "keys": {"p256dh": "x", "auth": "y"}}}):
            with self.subTest(body=body):
                self.assertEqual(self.push.control("on", body)[0], 400)
        self.assertEqual(self.push.devices(), {})

    def test_no_site_address_says_so(self):
        self.push.site = lambda: ""
        self.assertIn("Settings, Companion and phone", self.push.info()[1]["reason"])
        self.assertEqual(self.push.control("on", {"subscription": subscription()})[0], 400)

    def test_one_the_push_service_says_is_gone_is_removed_and_others_stay(self):
        gone, busy = "https://web.push.apple.com/gone", "https://web.push.apple.com/busy"
        for url in (gone, busy, APPLE):
            self.on(url)
        self.answers = [(410, ""), (503, ""), (201, ""), (201, "")]  # the busy one is asked again
        self.assertEqual(self.push.notify("worker", "Worker finished", "x"), (2, 1))
        self.assertEqual({d["endpoint"] for d in self.push.devices().values()}, {busy, APPLE})

    def test_a_test_says_what_went_wrong(self):
        self.on()
        self.answers = [(403, '{"reason":"BadJwtToken"}')]
        with self.assertLogs("notes_viewer.push", "WARNING"):
            status, got = self.push.control("test", {"endpoint": APPLE})
        self.assertEqual((status, "BadJwtToken" in got["error"]), (400, True))
        self.answers = [(410, "")]
        self.assertIn("Turn notifications on again", self.push.control("test", {"endpoint": APPLE})[1]["error"])
        self.assertEqual(self.push.devices(), {})

    def test_the_words_are_short_and_plain_and_the_contact_is_the_site(self):
        self.on()
        self.push.notify("reply", "Dispatch replied", "## Done\n\n- **Two** [files](https://x.y)\n```\ncode\n```\n" + "word " * 100, "#/agent", "t1")
        _, said, ttl, contact = self.sent[0]
        self.assertTrue(said["body"].startswith("Done Two files word"))
        self.assertLessEqual(len(said["body"]), push.BODY_MAX)
        self.assertEqual((said["navigate"], said["tag"], contact), (f"{SITE}/#/agent", "t1", SITE))
        self.assertGreater(ttl, 0)

    def test_an_event_switched_off_isnt_sent(self):
        self.on()
        self.push.control("events", {"endpoint": APPLE, "events": {"reply": False}})
        self.assertEqual(self.push.notify("reply", "t", "b"), (0, 0))
        self.assertEqual(self.push.notify("worker", "t", "b"), (1, 0))


class OnScreen(Base):
    def test_a_device_showing_the_page_isnt_notified_unless_it_was_put_away(self):
        did = self.on()
        self.push.seen(did, "agent")
        self.assertEqual(self.push.notify("reply", "t", "b"), (1, 0))  # it didn't ask again: put away
        self.push.seen(did, "agent")
        self.push.sleep = lambda sec: (self.pass_time(sec), self.push.seen(did, "agent"))
        self.assertEqual(self.push.notify("reply", "t", "b"), (0, 0))
        self.assertEqual(self.push.notify("worker", "t", "b", "#/agent/worker/1228-1000-abcd"), (0, 0))  # its card is there
        self.assertEqual(self.push.notify("message", "t", "b"), (1, 0))  # that one isn't on the page

    def test_another_page_or_another_device_doesnt_count(self):
        did = self.on()
        self.push.seen("0" * 16, "agent")
        self.push.seen("../x", "agent")
        self.push.seen(did, "1228-1000-abcd")
        self.assertEqual(list(self.push.looks), [did])
        self.assertEqual(self.push.notify("reply", "t", "b"), (1, 0))


def user(text, at, endpoint=None):
    return {"role": "user", "text": text, "time": at, **({"endpoint": endpoint} if endpoint else {})}


def claude(text, at):
    return {"role": "assistant", "text": text, "time": at, "tools": 0}


SID = "aaaaaaaa-1111-2222-3333-444444444444"


class Watching(Base):
    def setUp(self):
        super().setUp()
        self.jobs, self.turns, self.infos = [], [], {}
        self.say("idle")
        self.on()
        self.watcher = push.Watcher(self.push, workers=lambda: [dict(j) for j in self.jobs], session=lambda: SID,
                                    info=self.infos.get, read=lambda sid: (self.turns, None), phones=lambda: {"Phone", "iPhone"},
                                    clock=lambda: self.now)
        self.out = set()  # the background tasks
        self.watcher.tasks.since = lambda file, when: bool(self.out)

    def say(self, status, sid=SID):
        self.infos[sid] = {"status": status, "statusUpdatedAt": self.now * 1000}

    def poll(self, after=5):
        self.now += after
        return self.watcher.poll()

    def job(self, **more):
        return {"id": "1228-1000-abcd", "title": "Read the log", "status": "running", "reports": 0, "session": "w", **more}

    def test_a_worker_that_finishes_or_fails_is_told_once(self):
        self.jobs = [self.job(), self.job(id="1228-0900-aaaa", status="idle", reports=2), self.job(id="1228-0800-bbbb", status="failed")]
        self.assertEqual(self.poll(), [])  # what was there already isn't news
        with mock.patch.object(work, "reply", return_value="All **good**."):
            self.jobs[0].update(status="idle", reports=1)
            [event] = self.poll()
            self.assertEqual(event, ("worker", "Worker finished", "Read the log: All **good**.", "#/agent/worker/1228-1000-abcd", "worker-1228-1000-abcd-1"))
            self.assertEqual(self.poll(), [])
            self.jobs[0].update(status="closed")
            self.assertEqual(self.poll(), [])
            self.jobs[0].update(status="idle", reports=2)  # a follow-up
            self.assertEqual(self.poll()[0][-1], "worker-1228-1000-abcd-2")
        self.jobs.append(self.job(id="1228-1100-cccc", status="failed", error="can't find claude"))  # started and failed between two looks
        [event] = self.poll()
        self.assertEqual(event[1:3], ("Worker failed", "Read the log: can't find claude"))
        self.assertEqual(self.poll(), [])

    def test_a_cancelled_worker_is_no_news(self):
        self.jobs = [self.job()]
        self.poll()
        self.jobs[0].update(status="cancelled")
        self.assertEqual(self.poll(), [])

    def test_waiting_for_an_answer_is_told_once_each_time(self):
        self.poll()
        self.say("waiting")
        self.assertEqual(self.poll(1), [])  # it may be answered by itself
        self.assertEqual([e[0] for e in self.poll()], ["input"])
        self.assertEqual(self.poll(), [])
        self.say("busy")
        self.poll()
        self.say("waiting")
        self.assertEqual([e[0] for e in self.poll()], ["input"])

    def test_a_worker_waiting_for_an_answer(self):
        self.jobs = [self.job()]
        self.poll()
        self.say("waiting", "w")
        [event] = self.poll()
        self.assertEqual((event[0], event[2], event[3]), ("input", "Read the log", "#/agent/worker/1228-1000-abcd"))

    def test_the_reply_to_a_phone_and_no_rooms(self):
        self.turns = [user("old", 1, "Phone"), claude("old answer", 2)]
        self.assertEqual(self.poll(), [])
        self.turns += [user("lights", 3, "Kitchen"), claude("On.", 4)]
        self.assertEqual(self.poll(), [])
        self.turns += [user("typed at the keyboard", 5), claude("Yes.", 6)]
        self.assertEqual(self.poll(), [])
        self.say("busy")
        self.turns += [user("what's new", 7, "Phone"), claude("Looking.", 8)]
        self.assertEqual(self.poll(), [])  # still at it
        self.turns[-1] = claude("Nothing much.", 9)
        self.say("idle")
        self.assertEqual(self.poll(1), [])
        self.assertEqual(self.poll(), [("reply", "Dispatch replied", "Nothing much.", "#/agent", "reply-9")])
        self.assertEqual(self.poll(), [])
        self.turns += [user("and here", 10, "Office"), claude("Office answer.", 11)]
        self.assertEqual(self.poll(), [])

    def test_a_workers_report_isnt_a_prompt_from_the_phone_that_started_it(self):
        self.poll()
        report = {"id": "1228-1000-abcd", "title": "Read the log", "status": "done", "result": "fine"}
        self.turns = [{**user('[worker 1228-1000-abcd "Read the log" done] fine (Task: x. Full result: y)', 3, "Phone"), "report": report}, claude("It is done.", 4)]
        self.assertEqual(self.poll(), [])

    def test_a_reply_that_waits_for_a_background_task(self):
        self.poll()
        self.turns = [user("research it", 3, "iPhone"), claude("On it.", 4)]
        self.out = {"task"}
        self.say("idle")
        self.assertEqual(self.poll(), [])
        self.assertEqual([e[2] for e in self.poll(60)], ["On it."])
        self.assertEqual(self.poll(), [])
        self.out = set()
        self.assertEqual(self.poll(), [])  # nothing new was said
        self.turns[-1] = claude("On it.\n\nHere it is.", 90)
        self.say("idle")
        self.assertEqual(len(self.poll()), 1)
        self.assertEqual(self.poll(), [])

    def test_started_in_the_middle_of_a_reply_it_is_told_but_an_old_one_never(self):
        self.say("busy")
        self.turns = [user("a", 3, "Phone"), claude("Hm", 4)]
        self.poll()
        self.say("idle")
        self.assertEqual(len(self.poll()), 1)
        self.watcher.jobs = None
        self.say("busy")
        self.turns += [user("b", 5, "Kitchen"), claude("x", 6)]
        self.poll()
        self.say("idle")
        self.assertEqual(self.poll(), [])

    def test_nothing_is_looked_at_while_no_device_has_them_on(self):
        self.push.control("off", {"endpoint": APPLE})
        self.watcher.workers = self.watcher.session = mock.Mock(side_effect=AssertionError)
        self.assertEqual(self.poll(), [])


class BackgroundTasks(unittest.TestCase):
    def test_only_the_ones_started_since_the_prompt(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl") as f:
            for tid, at in (("lost", "2026-12-28T10:00:00Z"), ("mine", "2026-12-28T12:00:00Z")):
                f.write(json.dumps({"type": "user", "timestamp": at, "toolUseResult": {"backgroundTaskId": tid}}) + "\n")
            f.flush()
            tasks = push.Tasks()
            self.assertTrue(tasks.since(f.name, agent_view._iso_to_epoch("2026-12-28T11:00:00Z")))
            self.assertFalse(tasks.since(f.name, agent_view._iso_to_epoch("2026-12-28T13:00:00Z")))


class Routes(Base):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(push, "shared", self.push)
        patch.start()
        self.addCleanup(patch.stop)
        self.httpd = server.build("127.0.0.1", 0, "secret")
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def call(self, path, body=None, **headers):
        headers = {"Cookie": "nv_auth=secret", "X-Notes-Viewer": "1", **{k.replace("_", "-"): v for k, v in headers.items()}}
        req = urllib.request.Request(self.base + path, None if body is None else json.dumps(body).encode(), headers)
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_behind_the_sign_in_and_the_header(self):
        on = {"subscription": subscription()}
        self.assertEqual(self.call("/api/voice/push", Cookie="")[0], 401)
        self.assertEqual(self.call("/api/voice/push/on", on, Cookie="")[0], 401)
        self.assertEqual(self.call("/api/voice/push/on", on, X_Notes_Viewer="")[0], 403)
        self.assertEqual(self.push.devices(), {})

    def test_from_on_to_off(self):
        self.assertEqual(set(self.call("/api/voice/push")[1]), {"key", "events"})
        status, got = self.call("/api/voice/push/on", {"subscription": subscription()}, Cf_Ray="1", User_Agent=IPHONE)
        self.assertEqual((status, got["on"]), (200, True))
        self.assertEqual(self.push.devices()[got["id"]]["name"], "iPhone")
        self.assertEqual(self.call("/api/voice/push/test", {"endpoint": APPLE})[0], 200)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.call("/api/voice/push/nothing", {"endpoint": APPLE})[0], 404)
        with mock.patch.object(server.voice_control, "agent", return_value=(None, False, "none")), \
                mock.patch.object(server.voice_control, "commands", return_value=[]):
            self.call("/api/agent", X_Push_Device=got["id"])
        self.assertEqual(self.push.looks[got["id"]][1], "agent")
        self.assertEqual(self.call("/api/voice/push/off", {"endpoint": APPLE}), (200, {"on": False}))

    def test_a_message_only_from_the_mac(self):
        self.on()
        self.assertEqual(self.call("/api/voice/push/send", {"text": "hi"}, Cf_Ray="1")[0], 403)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.call("/api/voice/push/send", {"text": "hi"}), (200, {"sent": 1, "failed": 0}))
        for bad in ({}, {"text": " "}, {"text": "x", "to": "y"}, {"text": "x", "open": "https://evil.example"}, {"text": "x", "open": "#/a b"}):
            with self.subTest(bad=bad):
                self.assertEqual(self.call("/api/voice/push/send", bad)[0], 400)


class Command(unittest.TestCase):
    def run_cli(self, *argv, answer=(200, {"sent": 1, "failed": 0})):
        out = io.StringIO()
        with mock.patch.object(notify, "call", return_value=answer) as call, contextlib.redirect_stdout(out):
            try:
                notify.cli(list(argv))
            except SystemExit as e:
                return str(e), call
        return out.getvalue().strip(), call

    def test_what_it_sends_and_says(self):
        said, call = self.run_cli("Backup done", "-t", "Backup")
        self.assertEqual(said, "sent to 1 device")
        call.assert_called_once_with({"text": "Backup done", "open": "#/agent", "title": "Backup"})
        self.assertIn("Voice page", self.run_cli("x", answer=(200, {"sent": 0, "failed": 0}))[0])
        self.assertIn("failed on 2 devices", self.run_cli("x", answer=(200, {"sent": 0, "failed": 2}))[0])
        self.assertIn("make notes-restart", self.run_cli("x", answer=(404, {"error": "not found"}))[0])

    def test_what_a_tap_opens(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a b").mkdir()
            (Path(d) / "a b" / "c#.md").write_text("x")
            self.assertEqual(notify.page("a b/c#.md", d), "#/view/a%20b%2Fc%23.md")
            self.assertEqual(notify.page(f"{d}/a b", d), "#/files/a%20b")
            self.assertEqual((notify.page("agent"), notify.page("files")), ("#/agent", "#/files/"))
            for bad in ("nope.md", "../x", "/etc/hosts"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    notify.page(bad, d)

    @unittest.skipUnless(os.access("/usr/bin/python3", os.X_OK), "no system Python")
    def test_it_runs_with_the_system_python(self):
        done = subprocess.run([str(Path(__file__).resolve().parent.parent / "bin/dispatch"), "notify", "--help"], capture_output=True, text=True)
        self.assertEqual((done.returncode, "NOTE|PAGE" in done.stdout), (0, True), done.stderr)


CARD = r"""
const { create } = require(process.argv[1])
const key = Buffer.from([4, ...Array(64).fill(7)]).toString('base64url')
function phone (o = {}) {
  const p = { calls: [], order: [], store: new Map(Object.entries(o.kept || {})), perm: o.perm || 'default', server: !!o.server, sub: o.sub || null }
  const made = (n) => ({ endpoint: 'https://web.push.apple.com/' + n, options: {}, toJSON () { return { endpoint: this.endpoint } }, unsubscribe: async () => { p.sub = null } })
  if (p.sub) p.sub = made(p.sub)
  const pushManager = { getSubscription: async () => p.sub, subscribe: (opts) => { p.order.push('subscribe'); p.opts = opts
    if (o.answer) p.perm = o.answer; if (p.perm !== 'granted') return Promise.reject(new Error('no')); p.sub = made('new'); return Promise.resolve(p.sub) } }
  const win = { isSecureContext: !o.http, setTimeout, localStorage: { getItem: k => p.store.get(k) ?? null, setItem: (k, v) => p.store.set(k, v), removeItem: k => p.store.delete(k) },
    navigator: { standalone: o.android ? undefined : o.tab !== true, maxTouchPoints: 5, userAgent: o.android ? 'Android' : 'iPhone', serviceWorker: { ready: Promise.resolve({ pushManager }) } },
    Notification: { get permission () { return p.perm } }, PushManager: o.old ? undefined : class {},
    fetch: async (url, q) => { const what = url.split('/push')[1]; p.calls.push(what)
      if (what === '/on') p.server = true
      if (what === '/off') p.server = false
      if (what === '/test' && o.gone) { p.server = false; return { ok: false, status: 400, json: async () => ({ error: 'It has ended.' }) } }
      return { ok: true, json: async () => what === '' ? { key: o.nokey ? null : key, reason: 'No site.', events: [{ id: 'worker', label: 'w' }] } : p.server ? { on: true, id: 'abc', events: { worker: true } } : { on: false } } } }
  p.push = create({ win, installed: () => !o.tab })
  return p
}
;(async () => {
  const out = {}, why = async (o) => { const p = phone(o); await p.push.refresh(); return p.push.problem() }
  out.tab = await why({ tab: true, old: true }); out.old = await why({ old: true }); out.http = await why({ http: true }); out.nokey = await why({ nokey: true })
  out.denied = await why({ perm: 'denied' }); out.androidDenied = await why({ perm: 'denied', android: true }); out.fine = await why({})
  let p = phone({ answer: 'granted' }); await p.push.refresh(); out.drawnAsks = p.order.length
  const tap = p.push.turnOn(); out.inTheTap = [...p.order]; await tap
  out.on = [p.push.st.on, p.push.st.note, p.push.header(), p.opts.userVisibleOnly, p.opts.applicationServerKey.length]
  await p.push.test(); out.tested = [p.push.st.note, p.push.st.bad]
  await p.push.turnOff(); out.off = [p.push.st.on, p.push.header(), p.sub, p.calls.at(-1)]
  p = phone({ answer: 'denied' }); await p.push.refresh(); await p.push.turnOn(); out.refused = [p.push.st.on, p.push.problem().includes('Settings'), p.push.st.note]
  p = phone({}); await p.push.refresh(); await p.push.turnOn(); out.dismissed = [p.push.st.on, p.push.st.note]
  p = phone({ perm: 'granted', kept: { 'nv.push': 'old' }, sub: 'dead' }); await p.push.refresh(); out.again = [p.push.st.on, p.sub.endpoint, p.push.header()]
  p = phone({ perm: 'granted', answer: 'default', kept: { 'nv.push': 'old' } }); await p.push.refresh(); out.stopped = [p.push.st.on, p.push.st.note, p.push.header()]
  p = phone({ perm: 'granted', kept: { 'nv.push': 'abc' }, sub: 'x', server: true, gone: true }); await p.push.refresh(); await p.push.test(); out.gone = [p.push.st.note, p.push.st.bad]
  console.log(JSON.stringify(out)); process.exit(0)
})()
"""

WORKER = r"""
const src = require('fs').readFileSync(process.argv[1], 'utf8')
const on = {}, shown = [], opened = [], posts = []
let windows = []
const self = { addEventListener: (k, f) => { on[k] = f }, location: { origin: 'https://n' },
  registration: { showNotification: async (title, o) => { shown.push([title, o.body, o.tag, o.data.navigate]) }, pushManager: { subscribe: async () => ({ toJSON: () => ({ endpoint: 'new' }) }) } },
  clients: { matchAll: async () => windows, openWindow: async u => { opened.push(u) } } }
new Function('self', 'caches', 'fetch', src)(self, {}, async (u, o) => { posts.push([u, JSON.parse(o.body), o.headers['X-Notes-Viewer']]) })
const fire = async (kind, ev) => { let p; on[kind]({ waitUntil: x => { p = x }, ...ev }); await p; return !!p }
const said = { web_push: 8030, notification: { title: 'T', body: 'B', tag: 't', navigate: 'https://n/#/agent' } }
const tap = navigate => fire('notificationclick', { notification: { close () {}, data: { navigate } } })
const win = (o = {}) => { const w = { got: [], frameType: 'top-level', focus: async () => w, postMessage: m => w.got.push(m.open), ...o }; return w }
;(async () => {
  const out = {}
  await fire('push', { data: { json: () => said } }); await fire('push', { data: { json: () => { throw new Error('no') } } }); await fire('push', { data: null })
  out.shown = shown.slice(); out.declared = await fire('push', { notification: {}, data: null }); out.count = shown.length
  await tap('https://n/#/agent/worker/1'); await tap('https://evil.example/x'); await tap(undefined); out.opened = opened.splice(0)
  const back = win({ visibilityState: 'hidden' }), front = win({ visibilityState: 'visible' }), frame = win({ frameType: 'nested', visibilityState: 'visible' })
  windows = [frame, back, front]; await tap('https://n/#/view/a.md'); out.focused = [frame.got, back.got, front.got, opened.length]
  windows = [win({ focus: async () => { throw new Error('gone') } })]; await tap('https://n/#/voice'); out.gone = opened
  await fire('pushsubscriptionchange', { oldSubscription: { endpoint: 'old', options: {} } }); out.changed = posts
  console.log(JSON.stringify(out))
})()
"""


def node(script, name):
    done = subprocess.run([NODE, "-e", script, str(STATIC / name)], capture_output=True, text=True, timeout=20)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class Card(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = node(CARD, "push.js")

    def test_what_is_in_the_way_is_said_with_what_to_do(self):
        for name, word in (("tab", "Add to Home Screen"), ("old", "16.4"), ("http", "https"), ("nokey", "No site."),
                           ("denied", "Settings, Notifications, Dispatch"), ("androidDenied", "Apps, Dispatch")):
            with self.subTest(name=name):
                self.assertIn(word, self.out[name])
        self.assertEqual(self.out["fine"], "")

    def test_permission_is_asked_for_in_the_tap_and_never_before(self):
        self.assertEqual((self.out["drawnAsks"], self.out["inTheTap"]), (0, ["subscribe"]))
        self.assertEqual(self.out["on"], [True, "Notifications are on. Send a test to see one.", {"X-Push-Device": "abc"}, True, 65])
        self.assertEqual(self.out["tested"][1], False)
        self.assertEqual(self.out["off"], [False, {}, None, "/off"])

    def test_refused_or_put_away_it_stays_off(self):
        self.assertEqual(self.out["refused"], [False, True, ""])
        self.assertEqual(self.out["dismissed"], [False, "Notifications weren't allowed. Tap again, and choose Allow."])

    def test_a_subscription_that_ended_is_made_again_or_said(self):
        self.assertEqual(self.out["again"], [True, "https://web.push.apple.com/new", {"X-Push-Device": "abc"}])
        self.assertEqual(self.out["stopped"], [False, "Notifications stopped on this device. Turn them on again.", {}])
        self.assertEqual(self.out["gone"], ["It has ended.", True])


@unittest.skipUnless(NODE, "node is not installed")
class ServiceWorker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = node(WORKER, "sw.js")

    def test_every_push_shows_something_once(self):
        self.assertEqual(self.out["shown"][0], ["T", "B", "t", "https://n/#/agent"])
        self.assertEqual([s[0] for s in self.out["shown"]], ["T", "Dispatch", "Dispatch"])
        self.assertEqual((self.out["declared"], self.out["count"]), (False, 3))  # Safari shows the one it has made

    def test_a_tap_opens_the_page_in_the_app_and_nothing_else(self):
        self.assertEqual(self.out["opened"], ["/#/agent/worker/1", "/", "/"])
        self.assertEqual(self.out["focused"], [[], [], ["#/view/a.md"], 0])
        self.assertEqual(self.out["gone"], ["/#/voice"])

    def test_a_changed_subscription_takes_the_old_ones_place(self):
        self.assertEqual(self.out["changed"], [["/api/voice/push/on", {"subscription": {"endpoint": "new"}, "old": "old"}, "1"]])


if __name__ == "__main__":
    unittest.main()
