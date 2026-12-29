"""Hold to talk from the keyboard: what the presses mean (hold_key_mac.Hold, Alone, Watcher) from made-up key events, the
hold in the voice pipeline (with test_wake_window's fakes), the setting and its routes (hold_key.py), the menu's item, and
the settings page's part (static/hold-key.js, in node). No key is watched or pressed and no microphone opened: the few events
made with macOS's own calls are handed to the tap's callback and never posted.

Run with `make test`.
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dispatch import config, endpoints, held, hold_key  # noqa: E402
from dispatch.voice import pipeline  # noqa: E402
from dispatch.voice.dictation import Dictation  # noqa: E402
from dispatch.web import create_app  # noqa: E402
from test_endpoints import api_service  # noqa: E402
from test_wake_window import Speech, TaggedTarget, hear, make_vi, states  # noqa: E402

try:
    from dispatch import hold_key_mac as mac
except (ImportError, OSError):  # not a Mac
    mac = None

NODE = shutil.which("node")


class Keys(unittest.TestCase):
    def test_what_can_be_held(self):
        for keys, saved, shown in (
                (["AltRight"], ["AltRight"], "Right Option"), (["Fn"], ["Fn"], "Fn"), (["F13"], ["F13"], "F13"),
                (["AltLeft", "ControlLeft"], ["ControlLeft", "AltLeft"], "Left Control + Left Option"),
                (["Space", "AltRight", "ControlLeft"], ["ControlLeft", "AltRight", "Space"], "Control + Option + Space"),
                (["MetaLeft", "ShiftLeft", "ControlLeft", "KeyD"], ["ControlLeft", "ShiftLeft", "MetaLeft", "KeyD"], "Control + Shift + Command + D")):
            self.assertEqual(hold_key.clean_keys(keys), saved)
            self.assertEqual(hold_key.label(saved), shown)

    def test_what_types_or_is_an_apps_shortcut_cannot(self):
        for keys in ([], "AltRight", ["KeyA"], ["Space"], ["ShiftLeft", "KeyA"], ["AltLeft", "KeyE"], ["MetaLeft", "KeyC"],
                     ["MetaLeft", "ShiftLeft", "KeyZ"], ["Escape"], ["CapsLock"], ["ControlLeft", "KeyA", "KeyB"], ["Fn", "F5"],
                     ["ControlLeft", "Nonsense"]):
            with self.assertRaises(ValueError, msg=keys):
                hold_key.clean_keys(keys)

    def test_the_suggested_keys_can_be_held_and_do_not_overlap(self):
        for i, keys in enumerate(hold_key.SUGGESTED):
            self.assertEqual(hold_key.clean_keys(keys), keys)
            self.assertFalse(any(hold_key.overlap(keys, other) for other in hold_key.SUGGESTED[:i]))

    def test_overlapping_keys(self):
        for a, b, both in (
                (["AltRight"], ["AltRight"], True), (["AltRight"], ["AltLeft"], False), (["AltRight"], ["MetaRight"], False),
                (["AltRight"], ["ControlLeft", "AltRight"], True), (["ControlLeft", "AltLeft"], ["AltLeft", "MetaLeft"], False),
                (["AltRight"], ["ControlLeft", "AltLeft", "Space"], True),  # a combination takes either Option
                (["ControlLeft", "Space"], ["ControlRight", "Space"], True), (["ControlLeft", "Space"], ["ControlLeft", "KeyK"], False),
                (["ControlLeft", "Space"], ["ControlLeft", "AltLeft", "Space"], True), (["F13"], ["ControlLeft", "F13"], True),
                (["F13"], ["AltRight"], False), ([], ["AltRight"], False)):
            self.assertEqual((hold_key.overlap(a, b), hold_key.overlap(b, a)), (both, both), (a, b))


ROPT, LOPT, LCMD, LCTL, CAPS = 0x40, 0x20, 0x8, 0x1, 0x10000


@unittest.skipUnless(mac, "macOS only")
class Presses(unittest.TestCase):
    """Alone: modifier events as (seconds, flags), "key" or "click" as another press; time passes between them."""

    def play(self, *events, keys=("AltRight",), until=10.0):
        told = []
        hold = mac.Hold(lambda step, **more: told.append(step))
        alone = mac.Alone(hold, keys)
        events, now = list(events), 0.0
        while now <= until:
            while events and events[0][0] <= now + 1e-9:
                _, what = events.pop(0)
                if isinstance(what, int):
                    alone.flags(what, now)
                else:
                    alone.other(now, what == "click")
            hold.tick(now)
            now += 0.05
        self.state = hold.state
        return told

    def test_a_hold_and_its_release(self):
        self.assertEqual(self.play((0, ROPT), (2, 0)), ["down", "up"])
        self.assertEqual(self.state, "up")

    def test_a_tap_sends_nothing_and_the_next_hold_works(self):
        self.assertEqual(self.play((0, ROPT), (0.2, 0)), ["down", "cancel"])
        self.assertEqual(self.play((0, ROPT), (0.2, 0), (0.3, ROPT), (0.5, 0), (1, ROPT), (3, 0)),
                         ["down", "cancel", "down", "cancel", "down", "up"])

    def test_listening_starts_with_the_press_itself(self):
        told = []
        hold = mac.Hold(lambda step, **more: told.append((step, more)))
        hold.down(1.0)
        hold.tick(1.0)
        self.assertEqual(told, [("down", {"at": 1.0})])

    def test_a_special_character_or_a_shortcut_sends_nothing_and_starts_no_more_until_all_is_let_go(self):
        dropped = ["down", "cancel"]
        self.assertEqual(self.play((0, ROPT), (0.1, "key"), (3, "key"), (4, 0)), dropped)
        self.assertEqual(self.play((0, ROPT), (0.1, ROPT | LCMD), (0.2, "key"), (1, ROPT), (4, 0)), dropped)
        self.assertEqual(self.play((0, LCMD), (0.1, ROPT | LCMD), (1, ROPT), (4, 0)), [])
        self.assertEqual(self.play((0, ROPT), (0.1, "click"), (3, 0)), dropped)
        self.assertEqual(self.play((0, ROPT), (0.1, "key"), (1, 0), (2, ROPT), (4, 0)), [*dropped, "down", "up"])

    def test_the_other_option_key_and_caps_lock(self):
        self.assertEqual(self.play((0, LOPT), (3, 0)), [])
        self.assertEqual(self.play((0, CAPS), (1, CAPS | ROPT), (3, CAPS)), ["down", "up"])

    def test_another_key_while_talking_drops_it_but_a_late_click_does_not(self):
        self.assertEqual(self.play((0, ROPT), (2, "key"), (3, 0)), ["down", "cancel"])
        self.assertEqual(self.play((0, ROPT), (0.6, "click"), (3, 0)), ["down", "cancel"])
        self.assertEqual(self.play((0, ROPT), (2, "click"), (3, 0)), ["down", "up"])

    def test_two_modifiers(self):
        both = ("ControlLeft", "AltLeft")
        self.assertEqual(self.play((0, LCTL), (0.5, LCTL | LOPT), (2, LCTL), (2.1, 0), keys=both), ["down", "up"])
        self.assertEqual(self.play((0, LCTL), (0.2, "key"), (0.5, LCTL | LOPT), (2, 0), keys=both), [])

    def test_a_stuck_key_is_given_up_and_nothing_is_sent(self):
        self.assertEqual(self.play((0, ROPT), until=mac.MAX_SEC + 20), ["down", "cancel"])
        self.assertEqual(self.state, "spent")

    def test_a_hot_keys_repeats_are_one_press(self):
        told = []
        hold = mac.Hold(lambda step, **more: told.append((step, more)))
        for now in (1.0, 1.1, 1.2, 1.31, 1.4):
            hold.down(now)
            hold.tick(now)
        hold.up(1.4)
        self.assertEqual(told, [("down", {"at": 1.0}), ("up", {})])


@unittest.skipUnless(mac, "macOS only")
class Keyboard(unittest.TestCase):
    """The Watcher without its threads and without macOS: the keyboard's own answer and the clock are the test's."""

    def setUp(self):
        self.now, self.keyboard, self.secret, self.posted = 1000.0, False, False, []
        for p in (mock.patch.object(mac.time, "monotonic", lambda: self.now),
                  mock.patch.object(mac, "Tap", self.tap),
                  mock.patch.object(mac, "HotKey", self.hot_key),
                  mock.patch.object(mac, "may_listen", self.may_listen)):
            p.start()
            self.addCleanup(p.stop)
        self.allowed, self.asked, self.taken = True, 0, False
        self.w = mac.Watcher(self.post, down=lambda codes: self.keyboard, secure=lambda: self.secret)
        self.w.threads = True  # none: tick and drain are called here
        self.fails, self.taps = [], []

    def tap(self, *_):
        self.taps.append("open")
        return SimpleNamespace(wake=lambda: None, close=lambda: self.taps.append("close"))

    def at(self, eid="office"):
        return self.w.states()[eid]

    def may_listen(self, ask=False):
        self.asked += ask
        return self.allowed

    def hot_key(self, keys, down, up):
        if self.taken:
            raise ValueError("macOS uses that combination itself")
        return SimpleNamespace(close=lambda: None)

    def post(self, path, body):
        if self.fails:
            raise self.fails.pop(0)
        self.posted.append(body)

    def steps(self):
        while not self.w.out.empty():
            self.w.send(self.w.out.get())
        return [b["step"] for b in self.posted]

    def run_for(self, seconds):
        end = self.now + seconds
        while (wait := self.w.tick(self.now)) is not None and self.now < end:
            self.now += min(wait, end - self.now) or 0.001

    def hold(self, seconds=1.5):
        self.keyboard = True
        self.w.flags(ROPT)
        self.run_for(seconds)


@unittest.skipUnless(mac, "macOS only")
class Watching(Keyboard):
    def test_the_service_is_told_when_the_key_went_down_and_that_it_still_is(self):
        self.w.watch({"office": ["AltRight"]})
        self.hold(2.5)
        self.w.flags(0)
        self.assertEqual(self.steps(), ["down", "still", "still", "up"])
        self.assertAlmostEqual(self.posted[0]["at"], time.time(), delta=0.2)  # (told at once)

    def test_nothing_runs_while_no_key_is_down(self):
        self.w.watch({"office": ["AltRight"]})
        self.assertIsNone(self.w.tick(self.now))

    def test_a_release_nobody_told_of_is_seen_on_the_keyboard(self):
        self.w.watch({"office": ["AltRight"]})
        self.hold()
        self.keyboard = False
        self.run_for(1)
        self.assertEqual(self.steps()[-1], "up")
        self.hold()  # and the next press counts
        self.assertEqual(self.steps().count("down"), 2)

    def test_a_keyboard_that_never_says_the_key_is_down_is_not_believed(self):
        self.w.watch({"office": ["AltRight"]})
        self.w.flags(ROPT)
        self.run_for(0.9)
        self.assertEqual(self.steps(), ["down"])

    def test_nothing_starts_in_a_password_field_or_while_locked(self):
        self.w.watch({"office": ["AltRight"]})
        self.secret = True
        self.hold()
        self.w.flags(0)
        self.w.watch({"office": ["AltRight"]})
        self.assertIn("secure keyboard entry", self.at()["message"])
        self.secret = False
        self.w.set_away(True)
        self.hold()
        self.w.flags(0)
        self.assertEqual(self.steps(), [])
        self.w.set_away(False)
        self.hold()
        self.assertEqual(self.steps(), ["down", "still"])

    def test_sleep_a_lock_or_a_changed_setting_ends_a_hold_with_nothing_sent(self):
        self.w.watch({"office": ["AltRight"]})
        self.hold(0.5)
        self.w.set_away(True)
        self.assertEqual(self.steps(), ["down", "cancel"])
        self.w.set_away(False)
        self.w.flags(0)
        self.hold(0.5)
        self.w.watch({})
        self.assertEqual(self.steps()[2:], ["down", "cancel"])
        self.assertEqual(self.w.states(), {})

    def test_a_missing_permission_is_asked_for_once_and_tried_again(self):
        self.allowed = False
        for _ in range(3):
            self.w.watch({"office": ["AltRight"]})
        self.assertEqual((self.at()["state"], self.asked), ("permission", 1))
        self.allowed = True
        self.w.watch({"office": ["AltRight"]})
        self.assertEqual((self.at()["state"], self.at()["message"]), ("ready", ""))

    def test_a_combination_needs_no_permission_and_says_when_it_is_taken(self):
        self.allowed = False
        self.w.watch({"office": ["ControlLeft", "AltLeft", "Space"]})
        self.assertEqual((self.at()["state"], self.asked), ("ready", 0))
        self.keyboard = True
        self.w.pressed(self.w.bindings["office"])
        self.run_for(0.8)
        self.w.released(self.w.bindings["office"])
        self.assertEqual(self.steps(), ["down", "up"])
        self.taken = True
        self.w.watch({"office": ["ControlLeft", "Space"]})
        self.assertEqual(self.at()["state"], "taken")

    def test_refused_by_the_service_the_press_is_over(self):
        self.w.watch({"office": ["AltRight"]})
        self.fails = [urllib.error.HTTPError("", 409, "", None, None)]
        self.hold(0.5)
        self.assertEqual(self.steps(), [])
        self.run_for(3)
        self.w.flags(0)
        self.assertEqual(self.steps(), [])

    def test_a_release_is_sent_again_when_the_service_did_not_answer(self):
        self.w.watch({"office": ["AltRight"]})
        self.hold(0.5)
        self.steps()
        self.fails = [OSError(), OSError()]
        self.w.flags(0)
        with mock.patch.object(mac.time, "sleep"):
            self.assertEqual(self.steps(), ["down", "up"])

    def test_the_threads_do_the_same(self):
        with mock.patch.object(mac.time, "monotonic", time.perf_counter):
            self.w.threads, done = False, threading.Event()
            self.w.post = lambda path, body: (self.posted.append(body), body["step"] == "up" and done.set())
            self.keyboard = True
            self.w.watch({"office": ["AltRight"]})
            self.w.flags(ROPT)
            time.sleep(0.5)
            self.w.flags(0)
            self.assertTrue(done.wait(5))
        self.assertEqual([b["step"] for b in self.posted], ["down", "up"])


@unittest.skipUnless(mac, "macOS only")
class TwoEndpoints(Keyboard):
    """The same keyboard, watched for Office's Right Option, Kitchen's Right Command and the Den's F13."""
    KEYS = {"office": ["AltRight"], "kitchen": ["MetaRight"], "den": ["F13"]}
    RCMD = 0x10

    def setUp(self):
        super().setUp()
        self.keyboard = True
        self.w.watch(self.KEYS)

    def told(self):
        self.steps()
        return [(b["endpoint"], b["step"]) for b in self.posted if b["step"] != "still"]

    def test_each_key_is_its_own_endpoints_and_one_tap_serves_all(self):
        for bits in (ROPT, self.RCMD):
            self.w.flags(bits)
            self.run_for(1)
            self.w.flags(0)
        den = self.w.bindings["den"]
        self.w.pressed(den)
        self.run_for(1)
        self.w.released(den)
        self.assertEqual(self.told(), [(e, s) for e in ("office", "kitchen", "den") for s in ("down", "up")])
        self.assertEqual(self.taps, ["open"])
        self.w.watch({"den": ["F13"]})
        self.assertEqual(self.taps, ["open", "close"])

    def test_the_first_one_wins_and_the_second_starts_nothing_until_it_is_pressed_again(self):
        self.w.flags(ROPT)
        self.run_for(1)
        self.w.flags(ROPT | self.RCMD)
        self.w.pressed(self.w.bindings["den"])
        self.run_for(1)
        self.assertEqual(self.told(), [("office", "down")])
        self.w.flags(self.RCMD)
        self.run_for(1)
        self.assertEqual(self.told(), [("office", "down"), ("office", "up")])
        self.w.flags(0)
        self.w.released(self.w.bindings["den"])
        self.w.flags(self.RCMD)
        self.run_for(1)
        self.w.flags(0)
        self.assertEqual(self.told()[2:], [("kitchen", "down"), ("kitchen", "up")])

    def test_a_modifier_pressed_during_a_combination_starts_nothing(self):
        den = self.w.bindings["den"]
        self.w.pressed(den)
        self.run_for(1)
        self.w.flags(ROPT)
        self.run_for(1)
        self.w.released(den)
        self.run_for(1)
        self.assertEqual(self.told(), [("den", "down"), ("den", "up")])

    def test_both_at_once_are_a_shortcut_and_another_key_still_cancels(self):
        self.w.flags(ROPT)
        self.w.flags(ROPT | self.RCMD)
        self.run_for(1)
        self.w.flags(0)
        self.assertEqual(self.told(), [])
        self.w.flags(ROPT)
        self.run_for(1)
        self.w.flags(ROPT | self.RCMD)
        self.w.other()
        self.assertEqual(self.told(), [("office", "down"), ("office", "cancel")])

    def test_changing_one_endpoints_keys_leaves_anothers_hold_alone(self):
        self.w.flags(ROPT)
        self.run_for(1)
        self.w.watch({"office": ["AltRight"], "kitchen": ["ControlRight"]})
        self.assertEqual((self.told(), self.taps), ([("office", "down")], ["open"]))
        self.w.watch({"kitchen": ["ControlRight"]})
        self.assertEqual(self.told()[1:], [("office", "cancel")])

    def test_a_combination_that_is_taken_leaves_the_others_ready(self):
        self.taken = True
        self.w.watch({**self.KEYS, "den": ["ControlLeft", "Space"]})
        self.assertEqual({e: a["state"] for e, a in self.w.states().items()}, {"office": "ready", "kitchen": "ready", "den": "taken"})


@unittest.skipUnless(mac, "macOS only")
class Events(unittest.TestCase):
    """The tap's callback, given events that macOS made and nobody posted."""

    def setUp(self):
        self.got = []
        self.tap = mac.Tap.__new__(mac.Tap)
        self.tap.flags, self.tap.other = lambda bits: self.got.append(("flags", bits)), lambda click: self.got.append(("other", click))
        self.lib = mac._ax
        self.lib.CGEventCreateKeyboardEvent.restype = mac._P
        self.lib.CGEventCreateKeyboardEvent.argtypes = [mac._P, mac.C.c_uint16, mac.C.c_bool]
        self.lib.CGEventSetIntegerValueField.argtypes = [mac._P, mac._U32, mac.C.c_int64]
        self.lib.CGEventSetFlags.argtypes = [mac._P, mac.C.c_uint64]
        self.ev = self.lib.CGEventCreateKeyboardEvent(None, 61, True)
        self.addCleanup(mac._cf.CFRelease, self.ev)
        self.lib.CGEventSetIntegerValueField(self.ev, mac.SENDER_PID, 0)

    def test_modifiers_other_keys_and_clicks(self):
        self.lib.CGEventSetFlags(self.ev, 0x80000 | ROPT)
        self.assertEqual(self.tap.event(None, mac.FLAGS_CHANGED, self.ev, None), self.ev)
        self.tap.event(None, mac.KEY_DOWN, self.ev, None)
        self.tap.event(None, 1, self.ev, None)
        self.assertEqual(self.got, [("flags", 0x80000 | ROPT), ("other", False), ("other", True)])

    def test_what_a_program_types_is_not_another_key(self):
        self.lib.CGEventSetIntegerValueField(self.ev, mac.SENDER_PID, 4242)
        self.tap.event(None, mac.KEY_DOWN, self.ev, None)
        self.assertEqual(self.got, [])

    def test_a_combination_as_macos_takes_it(self):
        self.assertEqual(mac.shortcut(["ControlLeft", "AltRight", "Space"]), (49, 0x1800))
        self.assertIsInstance(mac.macos_shortcuts(), set)

    def test_the_one_handler_tells_the_combinations_apart(self):
        """Events made here for hot keys that were never registered, given to the handler."""
        P, U, C = mac._P, mac._U32, mac.C
        lib = mac._carbon
        lib.CreateEvent.argtypes = [P, U, U, C.c_double, U, C.POINTER(P)]
        lib.SetEventParameter.argtypes = [P, U, U, C.c_ulong, P]
        lib.ReleaseEvent.argtypes = [P]
        got = []
        keys = {n: SimpleNamespace(down=lambda n=n: got.append((n, "down")), up=lambda n=n: got.append((n, "up"))) for n in (901, 902)}
        with mock.patch.dict(mac.HotKey.live, keys):
            for number, kind in ((902, 5), (902, 6), (901, 5), (903, 5)):
                ev, which = P(), mac._Id(mac.HotKey.SIGNATURE, number)
                self.assertEqual(lib.CreateEvent(None, mac.HotKey.KEYB, kind, 0, 0, C.byref(ev)), 0)
                self.assertEqual(lib.SetEventParameter(ev, mac.HotKey.DIRECT, mac.HotKey.HOT_KEY_ID, C.sizeof(which), C.byref(which)), 0)
                mac.HotKey.event(None, ev, None)
                lib.ReleaseEvent(ev)
        self.assertEqual(got, [(902, "down"), (902, "up"), (901, "down")])


class Held(unittest.TestCase):
    """The hold in the pipeline of a room's microphone."""

    def setUp(self):
        self.now = 500.0
        self.wall = 1_800_000_000.0
        fake = SimpleNamespace(monotonic=lambda: self.now, time=lambda: self.wall, sleep=time.sleep)
        patch = mock.patch.object(pipeline, "time", fake)
        patch.start()
        self.addCleanup(patch.stop)
        vi = self.vi = make_vi()
        vi.muted, vi.enabled, vi.false_wake_rules = False, True, True
        vi.target = TaggedTarget()
        self.sent, self.chimes, self.kept = [], [], []
        vi.target.enter = lambda: (self.sent.append(re.sub(r"\[heard [0-9a-f]{6}:", "[heard ID:", vi.target.text)), setattr(vi.target, "text", ""))
        vi.dictation, vi.chime, vi.keep = Dictation(vi.target), self.chimes.append, self.kept.append

    def down(self, ago=0.35):
        self.vi.command({"cmd": "key-down", "action": "agent:/tmp", "at": self.wall - ago})

    def let_go(self):
        self.vi.command({"cmd": "key-up"})
        self.now += pipeline.RELEASE_TAIL_SEC
        if self.vi.key is not None:
            self.vi.key_check()

    def test_letting_go_sends_what_was_said_without_a_wake_phrase_or_a_check(self):
        self.down()
        self.assertEqual((self.vi.listening, self.vi.action, self.vi.by_voice), (True, "agent:/tmp", False))
        hear(self.vi, Speech.blocks("turn on the lights"))
        self.let_go()
        self.assertEqual(self.sent, ["[from Kitchen] turn on the lights [heard ID: unchecked]"])
        self.assertEqual(self.chimes, ["wake", "submit"])
        self.assertIsNone(self.vi.key)
        self.assertFalse(self.vi.hold_active)

    def test_the_last_word_after_the_release_is_in_and_so_is_audio_not_read_yet(self):
        self.down()
        hear(self.vi, Speech.blocks("lights"))
        self.vi.command({"cmd": "key-up"})
        self.vi.key_check()
        self.assertEqual(self.sent, [])
        self.now += 0.4
        self.vi.audio.put("a block")  # the pipeline is behind
        self.vi.key_check()
        self.assertEqual(self.sent, [])
        self.vi.audio.get()
        hear(self.vi, Speech.blocks("off"))
        self.vi.key_check()
        self.assertEqual(self.sent, ["[from Kitchen] lights off [heard ID: unchecked]"])

    def test_speech_since_the_press_is_kept_and_the_talk_before_it_is_not(self):
        hear(self.vi, Speech.blocks("weather sports"))
        hear(self.vi, Speech.blocks("play", 3))  # 0.48 s: said from the press on, before the service was told
        self.vi.preroll = []
        self.down(ago=0.48)
        # the preroll reaches 3 blocks further back, into the word before
        hear(self.vi, Speech.blocks("music"))
        self.let_go()
        self.assertEqual(self.sent, ["[from Kitchen] sports play music [heard ID: unchecked]"])

    def test_talk_that_ended_before_the_press_is_left_out(self):
        hear(self.vi, Speech.blocks("weather") + Speech.silence(4))
        self.assertTrue(self.vi.in_speech)
        self.down(ago=0.3)
        self.assertFalse(self.vi.in_speech)
        self.assertEqual(len(self.vi.preroll), 3)
        self.let_go()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.chimes, ["wake", "sleep"])

    def test_a_pause_does_not_send_it_and_a_long_one_does_not_end_it(self):
        self.down()
        self.vi.auto.set("smart")
        hear(self.vi, Speech.blocks("lights") + Speech.silence())
        self.now += 60
        hear(self.vi, Speech.silence())
        self.assertEqual((self.sent, self.vi.listening), ([], True))
        hear(self.vi, Speech.blocks("off"))
        self.let_go()
        self.assertEqual(self.sent, ["[from Kitchen] lights off [heard ID: unchecked]"])

    def test_cancelled_nothing_is_sent_and_it_is_on_the_record(self):
        self.down()
        hear(self.vi, Speech.blocks("weather") + Speech.silence() + Speech.blocks("sports"))
        self.vi.command({"cmd": "key-cancel", "reason": "another key was pressed"})
        self.let_go()
        self.assertEqual((self.sent, self.vi.target.text, self.vi.dictation.phrases, self.vi.in_speech), ([], "", [], False))
        self.assertEqual((self.kept[-1]["outcome"], self.kept[-1]["reason"], self.kept[-1]["prompt"]),
                         ("cancelled", "another key was pressed", "weather sports"))
        self.assertEqual(states(self.vi)[-1], "idle")

    def test_an_app_that_says_nothing_more_ends_it(self):
        self.down()
        for _ in range(4):
            self.now += 4
            self.vi.command({"cmd": "key-still"})
            self.vi.key_check()
        self.assertTrue(self.vi.listening)
        self.now += pipeline.KEY_LOST_SEC + 0.1
        self.vi.key_check()
        self.assertFalse(self.vi.listening)
        self.assertIsNone(self.vi.key)

    def test_muted_while_held_nothing_is_sent(self):
        self.down()
        hear(self.vi, Speech.blocks("weather"))
        self.vi.command({"cmd": "mute", "on": True})
        self.assertFalse(self.vi.listening)
        self.let_go()
        self.assertEqual((self.sent, self.vi.dictation.phrases), ([], []))

    def test_muted_before_it_does_not_listen(self):
        self.vi.muted = True
        self.down()
        self.assertEqual((self.vi.listening, self.vi.key, self.chimes), (False, None, []))

    def test_what_the_endpoint_may_not_do_is_refused_aloud(self):
        said = []
        self.vi.permit, self.vi.say = (lambda action: (False, "agent")), said.append
        self.down()
        self.assertEqual((self.vi.listening, self.vi.key, said), (False, None, [endpoints.REFUSALS["agent"]]))

    def test_a_wake_phrase_said_while_held_cannot_be_lost_to_another_room(self):
        race = self.vi.race = pipeline.WakeRace(now=lambda: self.now, sleep=lambda s: None)
        other = SimpleNamespace(name="Kitchen", cmds=mock.Mock())
        race.claim(other, 99.0, "Computer")
        self.down()
        hear(self.vi, Speech.blocks("Computer lights off"))
        other.cmds.put.assert_called_once_with({"cmd": "race-lost"})
        self.let_go()
        self.assertEqual(self.sent, ["[from Kitchen] lights off [heard ID: unchecked]"])

    def test_the_pipelines_loop_sends_it_and_the_blocks_queued_at_the_release_are_in(self):
        vi, blocks = self.vi, self.vi.audio
        pipeline.time.monotonic = time.monotonic
        vi.cmds = pipeline.queue.Queue()

        def read(timeout):
            try:
                return blocks.get(timeout=0.01)
            except pipeline.queue.Empty:
                return None
        vi.mic = SimpleNamespace(set_want_input=lambda on: None, read=read)
        vi.cmds.put({"cmd": "key-down", "action": "agent:/tmp", "at": self.wall})
        for block in Speech.blocks("turn it off"):
            blocks.put(block)
        done = threading.Event()
        vi.target.enter = lambda: (self.sent.append(re.sub(r"\[heard [0-9a-f]{6}:", "[heard ID:", vi.target.text)), done.set())
        loop = threading.Thread(target=vi.loop, daemon=True)
        loop.start()
        vi.cmds.put({"cmd": "key-up"})
        self.assertTrue(done.wait(5))
        vi.cmds.put(None)
        loop.join(5)
        self.assertEqual(self.sent, ["[from Kitchen] turn it off [heard ID: unchecked]"])

    def test_the_voice_check_is_off_while_held(self):
        self.vi.gate = SimpleNamespace(on=lambda: True, verdict=None)
        self.assertTrue(self.vi.gate_on())
        self.down()
        self.assertFalse(self.vi.gate_on())


class OtherRooms(unittest.TestCase):
    """What another room's microphone does with what is said while Office's key is held: two pipelines and one held.Held."""

    def setUp(self):
        self.now, self.wall = 500.0, 1_800_000_000.0
        fake = SimpleNamespace(monotonic=lambda: self.now, time=lambda: self.wall, sleep=lambda s: None)
        patch = mock.patch.object(pipeline, "time", fake)
        patch.start()
        self.addCleanup(patch.stop)
        self.held = held.Held(pipeline.BLOCK_SEC, now=lambda: self.now)
        self.race = pipeline.WakeRace(now=lambda: self.now, sleep=lambda s: None)
        self.sent, self.chimes, self.kept = [], [], []
        self.office, self.kitchen = self.room("Office"), self.room("Kitchen")

    def room(self, name):
        vi = make_vi()
        vi.name, vi.key_speech, vi.race, vi.cmds = name, self.held, self.race, pipeline.queue.Queue()
        vi.muted, vi.enabled = False, True
        vi.target = TaggedTarget()
        vi.target.enter = lambda: (self.sent.append((name, vi.target.text.split("] ")[1].split(" [")[0])), setattr(vi.target, "text", ""))
        vi.dictation = Dictation(vi.target)
        vi.chime = lambda chime: self.chimes.append((name, chime))
        vi.keep = lambda r: self.kept.append((name, r["outcome"], r["reason"]))
        return vi

    def play(self, office="", kitchen="", pause=6):
        """Both microphones, block by block, on one clock."""
        a, b = Speech.blocks(office), Speech.blocks(kitchen)
        n = max(len(a), len(b))
        a, b = ([*x, *Speech.silence(n - len(x) + pause)] for x in (a, b))
        for x, y in zip(a, b):
            self.now += pipeline.BLOCK_SEC
            self.wall += pipeline.BLOCK_SEC
            hear(self.office, [x])
            hear(self.kitchen, [y])

    def down(self):
        self.office.command({"cmd": "key-down", "action": "agent:/tmp", "at": self.wall})

    def let_go(self):
        self.office.command({"cmd": "key-up"})
        self.now += pipeline.RELEASE_TAIL_SEC
        self.wall += pipeline.RELEASE_TAIL_SEC
        self.office.key_check()

    def kitchens(self, rows):
        return [r[1:] for r in rows if r[0] == "Kitchen"]

    def test_the_held_speech_wakes_no_other_room_and_is_sent_once(self):
        self.down()
        self.play("Computer turn off the lights", "Computer turn off the lights")
        self.let_go()
        self.assertEqual(self.sent, [("Office", "turn off the lights")])
        self.assertEqual((states(self.kitchen), self.kitchens(self.chimes)), ([], []))
        self.assertEqual(self.kitchens(self.kept), [("ignored", "said to Office, whose key was held")])

    def test_the_main_model_makes_the_comparison_and_the_record_keeps_its_own(self):
        asr, calls = self.kitchen.asr, []
        self.kitchen.asr = SimpleNamespace(hear=lambda audio: (calls.append(1) or asr.transcribe(audio), "repo/main"))
        self.kitchen.wrote = "repo/before"
        self.assertEqual(self.kitchen.main_text(self.kitchen.np.concatenate(Speech.blocks("lights off")))[1], "repo/main")
        self.assertEqual((len(calls), self.kitchen.wrote), (1, "repo/before"))

    def test_the_wake_word_in_the_middle_of_it_misheard_or_not(self):
        self.down()
        self.play("please restart the computer in the garage", "police restart the computer in the garbage")
        self.assertEqual(states(self.kitchen), [])
        self.play("the commuter train is late today", "the Computer train is late today")
        self.assertEqual(states(self.kitchen), [])

    def test_a_phrase_the_other_room_finishes_after_the_release(self):
        self.down()
        self.play("Computer lights off", "Computer lights off", pause=0)
        self.let_go()
        self.assertEqual(self.sent, [("Office", "lights off")])
        self.play()
        self.assertEqual((states(self.kitchen), len(self.sent)), ([], 1))

    def test_somebody_in_the_other_room_still_wakes_it_meanwhile(self):
        self.down()
        self.play("what is on my calendar for tomorrow", "Computer play some music submit")
        self.let_go()
        self.assertEqual(sorted(self.sent), [("Kitchen", "play some music"), ("Office", "what is on my calendar for tomorrow")])

    def test_a_prompt_under_way_in_the_other_room_goes_on_without_it(self):
        self.play("", "Computer add milk")
        self.assertTrue(self.kitchen.listening)
        self.down()
        self.play("what is on my calendar", "what is on my calendar")
        self.assertNotIn("calendar", self.kitchen.target.text)
        self.let_go()
        self.play("", "and eggs submit")
        self.assertEqual(self.sent, [("Office", "what is on my calendar"), ("Kitchen", "add milk and eggs")])

    def test_dropped_or_over_for_long_it_counts_for_nothing_more(self):
        self.down()
        self.play("Computer lights off", "Computer lights off")
        self.office.command({"cmd": "key-cancel", "reason": "another key was pressed"})
        self.assertFalse(self.held.elsewhere(self.kitchen))
        self.assertEqual((self.sent, states(self.kitchen)), ([], []))
        self.now += held.LINGER_SEC + 1
        self.wall += held.LINGER_SEC + 1
        self.play("", "Computer lights off")
        self.assertIn("listening", states(self.kitchen))
        self.assertEqual(len(self.held.blocks), 0)

    def test_an_endpoint_that_stops_ends_its_hold(self):
        self.down()
        self.office.loop = lambda: None
        self.office.mic = SimpleNamespace(set_want_input=lambda on: None)
        self.office.run()
        self.assertFalse(self.held.elsewhere(self.kitchen))


class Setting(unittest.TestCase):
    def setUp(self):
        self.svc = api_service()
        self.svc.config.update({"voice": {"wake_phrases": [{"phrase": "Input", "action": "type"},
                                                           {"phrase": "Computer", "action": "agent:~"}, {"phrase": "House", "action": "home"}]}})
        self.svc.sync_pipelines = lambda: None
        self.svc.audio.chime = mock.Mock()
        self.client = TestClient(create_app(self.svc))
        self.client.post("/v1/endpoints", json={"name": "Phone", "kind": "web"})
        self.client.post("/v1/endpoints", json={"name": "Kitchen", "wake_phrases": ["House"], "output": "Kitchen speaker"})
        self.svc.models = object()
        self.pipe, self.kitchen = (SimpleNamespace(cmds=mock.Mock()) for _ in range(2))
        self.svc.pipes = {"office": self.pipe, "kitchen": self.kitchen}

    def change(self, status=200, endpoint="office", **body):
        r = self.client.post("/v1/hold-key", json={"endpoint": endpoint, **body})
        self.assertEqual(r.status_code, status, r.text)
        return r.json()["error"] if status != 200 else {e["id"]: e for e in r.json()["endpoints"]}

    def info(self, eid="office"):
        return next(e for e in self.client.get("/v1/hold-key").json()["endpoints"] if e["id"] == eid)

    def press(self, step="down", endpoint="office", **more):
        r = self.client.post("/v1/hold-key/press", json={"endpoint": endpoint, "step": step, **more})
        return r.status_code, r.json().get("error")

    def cmds(self, pipe=None):
        return [c.args[0] for c in (pipe or self.pipe).cmds.put.call_args_list]

    def test_off_at_first_and_then_as_the_agents_wake_phrase(self):
        self.assertEqual(self.press(), (409, "hold to talk is off"))
        self.svc.audio.chime.assert_not_called()
        self.change(enabled=True)
        at = time.time() - 0.4
        self.assertEqual(self.press(at=at), (200, None))
        for step in ("still", "up", "up"):
            self.assertEqual(self.press(step)[0], 200)
        self.assertEqual(self.cmds(), [{"cmd": "key-down", "action": "agent:~", "at": at}, {"cmd": "key-still", "reason": ""},
                                       {"cmd": "key-up", "reason": ""}])

    def test_every_room_with_a_microphone_here_has_its_own_and_a_phone_has_none(self):
        self.assertEqual([(e["name"], e["enabled"], e["label"]) for e in self.client.get("/v1/hold-key").json()["endpoints"]],
                         [("Office", False, "Right Option"), ("Kitchen", False, "Right Command")])
        self.assertIn("talk button of its own", self.change(400, "phone", enabled=True))
        self.assertIn("gone", self.change(400, "attic", enabled=True))
        self.change(endpoint="kitchen", enabled=True)
        self.assertEqual([ep["hold_key"] for ep in self.svc.config.get()["endpoints"]],
                         [{"enabled": False, "keys": [], "action": ""}, None, {"enabled": True, "keys": ["MetaRight"], "action": ""}])
        self.press(endpoint="kitchen")
        self.assertEqual((self.cmds(), self.cmds(self.kitchen)[0]["action"]), ([], "home"))

    def test_two_that_are_on_cannot_share_or_overlap(self):
        self.change(enabled=True)
        self.change(endpoint="kitchen", keys=["AltRight"])  # off: it may have them
        why = "Right Option is already Office's hold-to-talk key: choose another for Kitchen"
        self.assertEqual(self.change(400, "kitchen", enabled=True), why)
        self.change(endpoint="kitchen", keys=["F13"], enabled=True)
        self.assertEqual(self.change(400, "kitchen", keys=["AltRight"]), why)
        self.assertEqual(self.change(400, "kitchen", keys=["ControlLeft", "AltLeft", "Space"]),
                         "Control + Option + Space overlaps Office's hold-to-talk keys (Right Option): choose another for Kitchen")
        self.assertEqual(self.info("kitchen")["label"], "F13")
        self.change(enabled=False)
        self.change(endpoint="kitchen", keys=["AltRight"])
        self.assertIn("already Kitchen's", self.change(400, enabled=True))

    def test_the_same_keys_in_the_file_are_only_the_first_ones(self):
        eps = self.svc.config.get()["endpoints"]
        for ep in (eps[0], eps[2]):
            ep["hold_key"] = {"enabled": True, "keys": ["AltRight"], "action": ""}
        self.svc.config.update({"endpoints": eps})
        self.assertIsNone(self.info()["problem"])
        self.assertIn("already Office's", self.info("kitchen")["problem"])

    def test_one_hold_at_a_time_and_a_lost_one_does_not_block_the_next(self):
        self.change(enabled=True)
        self.change(endpoint="kitchen", enabled=True)
        self.press()
        self.assertEqual(self.press(endpoint="kitchen")[0], 409)
        self.press("up", endpoint="kitchen")  # of a press that was refused
        self.assertEqual((len(self.cmds()), self.cmds(self.kitchen)), (1, []))
        self.svc.audio.chime.assert_not_called()
        self.svc.hold_key.seen -= hold_key.LOST_SEC
        self.assertEqual(self.press(endpoint="kitchen")[0], 200)

    def test_muted_off_or_unplugged_it_says_so_with_that_rooms_chime_and_does_not_listen(self):
        self.change(endpoint="kitchen", enabled=True)
        for changes, why in (({"muted": True}, "the microphone is muted"), ({"muted": False, "voice": {"enabled": False}}, "voice input is off")):
            self.svc.config.update(changes)
            self.assertEqual(self.press(endpoint="kitchen"), (409, why))
        self.svc.config.update({"voice": {"enabled": True}})
        mic = SimpleNamespace(state={"state": "reconnecting", "message": "EMEET disconnected", "device": None})
        with mock.patch.dict(self.svc.audio.inputs, {self.svc.endpoint("kitchen")["input"]: mic}):
            self.assertEqual(self.press(endpoint="kitchen"), (409, "Kitchen's microphone isn't working (EMEET disconnected)"))
        self.svc.pipes = {}
        self.assertEqual(self.press(endpoint="kitchen"), (409, "Kitchen is muted"))
        self.assertEqual(self.svc.audio.chime.call_args_list, [mock.call("Bottle", "Kitchen speaker")] * 4)
        self.assertEqual(self.cmds(self.kitchen), [])

    def test_a_renamed_endpoint_keeps_it_and_a_deleted_ones_keys_are_free(self):
        self.change(endpoint="kitchen", keys=["F13"], enabled=True)
        self.client.post("/v1/endpoints/kitchen", json={"name": "Pantry"})
        self.assertIn("already Pantry's", self.change(400, keys=["F13"], enabled=True))
        self.press(endpoint="kitchen")
        self.client.delete("/v1/endpoints/kitchen")
        self.assertEqual(self.press("up", endpoint="kitchen")[0], 200)
        self.assertEqual(self.press(endpoint="kitchen"), (409, "that endpoint is gone"))
        self.assertEqual(self.change(keys=["F13"], enabled=True)["office"]["label"], "F13")

    def test_only_what_the_endpoint_may_do_can_be_chosen(self):
        self.assertEqual([a["action"] for a in self.info()["actions"]], ["type", "agent:~", "home", "ask"])
        self.change(action="home")
        self.assertIn("own actions", self.change(400, action="agent:/etc"))
        self.client.post("/v1/endpoints/office", json={"permissions": {"home": False}, "wake_phrases": ["Computer"]})
        self.assertIn("may not", self.change(enabled=True)["office"]["problem"])
        self.assertEqual(self.press()[0], 409)
        self.assertEqual([a["action"] for a in self.info()["actions"]], ["agent:~", "type", "ask"])

    def test_keys_are_checked_and_shown(self):
        self.assertEqual(self.change(keys=["F13"])["office"]["label"], "F13")
        self.assertIn("add Control", self.change(400, keys=["KeyA"]))
        eps = self.svc.config.get()["endpoints"]
        eps[0]["hold_key"] = {"enabled": True, "keys": ["KeyA"], "action": ""}  # by hand, in the file
        self.svc.config.update({"endpoints": eps})
        self.assertEqual((self.info()["keys"], bool(self.info()["problem"])), ([], True))
        self.assertEqual(self.client.get("/status").json()["hold_key"]["endpoints"][0]["keys"], [])

    def test_a_press_starts_nothing_while_the_keys_are_recorded(self):
        self.change(enabled=True)
        self.client.post("/v1/hold-key/record", json={"on": True})
        self.assertEqual(self.press(), (409, "the keys are being recorded"))
        self.svc.audio.chime.assert_not_called()
        self.client.post("/v1/hold-key/record", json={"on": False})
        self.assertEqual(self.press()[0], 200)

    def test_what_the_menu_bar_says_of_each_endpoints_keys(self):
        self.client.post("/v1/hold-key/app", json={"endpoints": {"office": {"state": "ready"}, "kitchen": {"state": "taken", "message": "no"}}})
        self.assertEqual((self.info()["app"], self.info("kitchen")["app"]), ({"state": "ready", "message": ""}, {"state": "taken", "message": "no"}))

    def test_bad_requests_and_other_pages(self):
        self.assertEqual(self.press("run")[0], 400)
        self.assertEqual(self.press("down", at="now")[0], 400)
        r = self.client.post("/v1/hold-key/press", json={"step": "down"}, headers={"Origin": "https://example.com"})
        self.assertEqual(r.status_code, 403)

    def test_the_macs_page_can_change_it_but_not_press_it(self):
        from dispatch.notes_viewer import desk
        self.assertTrue(desk.allowed("POST", "/v1/hold-key") and desk.allowed("POST", "/v1/hold-key/record"))
        self.assertFalse(desk.allowed("POST", "/v1/hold-key/press"))


class OldSetting(unittest.TestCase):
    """The one setting for the whole Mac, in a settings file from before each endpoint had its own."""

    def load(self, old, **kitchen):
        self.path = os.path.join(tempfile.mkdtemp(), "config.json")
        eps = [{"id": "phone", "name": "Phone", "kind": "web"}, {"id": "office", "name": "Office"}, {"id": "kitchen", "name": "Kitchen", **kitchen}]
        with open(self.path, "w") as f:
            json.dump({"endpoints": eps, **({"hold_key": old} if old else {})}, f)
        self.cfg = config.Config(self.path)
        self.assertNotIn("hold_key", self.cfg.get())
        return {ep["id"]: ep["hold_key"] for ep in self.cfg.get()["endpoints"]}

    OFF = {"enabled": False, "keys": [], "action": ""}

    def test_it_goes_to_the_endpoint_it_named_or_the_first_room(self):
        old = {"enabled": True, "keys": ["F13"], "endpoint": "", "action": "home"}
        new = {"enabled": True, "keys": ["F13"], "action": "home"}
        self.assertEqual(self.load(old), {"phone": None, "office": new, "kitchen": self.OFF})
        self.assertEqual(self.load({**old, "endpoint": "kitchen"}), {"phone": None, "office": self.OFF, "kitchen": new})
        self.assertEqual(self.load({"enabled": True})["office"], {"enabled": True, "keys": ["AltRight"], "action": ""})

    def test_a_save_writes_it_in_the_new_place_and_it_is_read_back(self):
        self.load({"enabled": True, "keys": ["F13"], "endpoint": "kitchen", "action": ""})
        self.cfg.update({"muted": True})
        with open(self.path) as f:
            self.assertNotIn("hold_key", json.load(f))
        self.assertEqual(config.Config(self.path).get()["endpoints"][2]["hold_key"], {"enabled": True, "keys": ["F13"], "action": ""})

    def test_none_a_gone_endpoint_and_one_with_its_own(self):
        self.assertEqual(self.load(None)["office"], self.OFF)
        with self.assertLogs("dispatch.hold-key", "WARNING"):
            self.assertEqual(self.load({"enabled": True, "keys": ["F13"], "endpoint": "attic"})["office"], self.OFF)
        own = {"enabled": False, "keys": ["F14"], "action": ""}
        self.assertEqual(self.load({"enabled": True, "keys": ["F13"], "endpoint": "kitchen"}, hold_key=own)["kitchen"], own)


@unittest.skipUnless(mac, "macOS only")
class MenuItem(unittest.TestCase):
    def setUp(self):
        self.menu = mock.Mock()
        self.watcher = mock.Mock()
        self.states = self.watcher.states.return_value = {"office": {"state": "ready", "message": ""}}
        self.item = mac.HoldMenu(self.menu, self.watcher)
        self.office = {"id": "office", "name": "Office", "enabled": True, "keys": ["AltRight"], "label": "Right Option", "problem": None,
                       "app": {"state": "ready", "message": ""}}
        self.kitchen = {**self.office, "id": "kitchen", "name": "Kitchen", "enabled": False, "keys": ["F13"], "label": "F13", "app": None}

    def update(self, recording=False, **changes):
        self.item.update({"hold_key": {"recording": recording, "endpoints": [{**self.office, **changes}, self.kitchen]}})
        return self.watcher.watch.call_args.args[0]

    def lines(self):
        return [(line.title, line.state) for line in self.item.item.values()]

    def test_it_watches_only_the_ones_that_are_on(self):
        self.assertEqual(self.update(), {"office": ["AltRight"]})
        self.assertEqual((self.item.item.title, self.item.item.state), ("Hold to talk", 1))
        self.assertEqual(self.lines(), [("Office: Right Option", 1), ("Kitchen: F13", 0)])
        for changes in ({"enabled": False}, {"recording": True}, {"problem": "taken"}):
            self.assertEqual(self.update(**changes), {})
        self.item.update(None)
        self.assertEqual(self.watcher.watch.call_args.args[0], {})
        self.assertEqual(len(self.lines()), 2)

    def test_a_click_switches_that_endpoint_and_trouble_is_told(self):
        self.update()
        self.item.lines["kitchen"].callback(None)
        self.assertEqual(self.menu.call.call_args.args, ("/v1/hold-key", {"endpoint": "kitchen", "enabled": True}))
        self.menu.background.assert_not_called()
        self.states["office"]["state"] = "permission"
        self.update()
        self.assertEqual(self.lines()[0][0], "Office: Right Option (see Endpoints)")
        self.menu.background.assert_called_once()

    def test_a_refusal_is_shown_in_the_services_words(self):
        error = urllib.error.HTTPError("", 400, "", None, io.BytesIO(b'{"error": "Right Option is already Office\'s"}'))
        self.assertEqual(mac._reason(error), "Right Option is already Office's")
        self.assertIn("did not answer", mac._reason(OSError("down")))

    def test_endpoints_that_come_and_go(self):
        self.update()
        self.item.update({"hold_key": {"recording": False, "endpoints": [self.kitchen]}})
        self.assertEqual(self.lines(), [("Kitchen: F13", 0)])


PAGE = r"""
global.window = {}
require(process.argv[1])
const { actionWords, note, recorder, rowWords } = window.holdKey
const play = (...steps) => { const r = recorder(); let out = null; for (const s of steps) out = s[0] === "+" ? (r.press(s.slice(1)), null) : r.release(s.slice(1)); return out }
console.log(JSON.stringify({
  words: [actionWords({ action: "agent:~/notes", phrases: ["“Computer”"] }), actionWords({ action: "type", phrases: [] })],
  rows: [rowWords(undefined), ...[{}, { enabled: true }, { enabled: true, problem: "x" }].map(e => rowWords({ label: "F13", ...e }))],
  alone: note({ alone: true, keys: ["AltRight"] }), combo: note({ alone: false, keys: ["ControlLeft", "Space"] }),
  one: play("+AltRight", "-AltRight"), waits: play("+ControlLeft", "+Space", "-Space"),
  combined: play("+ControlLeft", "+AltLeft", "+Space", "-Space", "-AltLeft", "-ControlLeft"),
  command: play("+ControlLeft", "+MetaLeft", "+KeyD", "-MetaLeft", "-ControlLeft"),
}))
"""


@unittest.skipUnless(NODE, "node is not installed")
class Page(unittest.TestCase):
    def test_the_recorder_and_the_words(self):
        script = os.path.join(ROOT, "dispatch", "notes_viewer", "static", "hold-key.js")
        run = subprocess.run([NODE, "-e", PAGE, script], capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)
        out = json.loads(run.stdout)
        self.assertEqual(out["words"], ["“Computer”: the agent in ~/notes", "types into the app in front"])
        self.assertEqual(out["rows"], ["", "", "hold F13 to talk", "hold to talk: see Edit"])
        self.assertIn("still gets the key", out["alone"])
        self.assertIn("doesn't get this combination", out["combo"])
        self.assertEqual((out["one"], out["waits"]), (["AltRight"], None))
        self.assertEqual(out["combined"], ["ControlLeft", "AltLeft", "Space"])
        self.assertEqual(out["command"], ["ControlLeft", "MetaLeft", "KeyD"])  # no keyup came for D


if __name__ == "__main__":
    unittest.main()
