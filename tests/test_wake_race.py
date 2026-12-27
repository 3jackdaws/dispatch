"""Two room microphones hearing the same wake phrase (dispatch/voice/pipeline.py, WakeRace): the loudest keeps it.

No clock, models or audio: the race takes fake pipes and a fake clock, and the pipelines are the ones test_wake_window
builds (no models). Run with `make test`.
"""
import os
import queue
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dispatch.voice import pipeline  # noqa: E402
from dispatch.voice.dictation import Dictation  # noqa: E402
from test_wake_window import FakeTarget, Speech, make_vi  # noqa: E402

KITCHEN_LOUD, OFFICE_QUIET = 0.09, 0.003  # the levels of the wake in the logs (the loudest block, RMS)


class Clock:
    """Time that only moves when told to, and sleep() that moves it (what WakeRace.settle waits with)."""

    def __init__(self):
        self.t = 0.0
        self.slept = []
        self.during_sleep = None  # run once, in the middle of the next sleep (a louder room waking while we wait)

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s
        self.slept.append(s)
        if self.during_sleep is not None:
            during, self.during_sleep = self.during_sleep, None
            during()


class FakePipe:
    """Stands in for a VoiceInput in WakeRace: a name, and the command queue the race puts "race-lost" on."""

    def __init__(self, name):
        self.name = name
        self.cmds = queue.Queue()


class WakeRaceAlone(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.race = pipeline.WakeRace(window=1.5, now=self.clock.now, sleep=self.clock.sleep)
        self.kitchen, self.office = FakePipe("Kitchen"), FakePipe("Office")

    def test_a_single_wake_is_kept_and_sending_does_not_wait(self):
        claim = self.race.claim(self.kitchen, KITCHEN_LOUD, "Computer")
        self.clock.t = 2.0  # past the window: nothing to wait for
        self.assertTrue(self.race.settle(claim))
        self.assertEqual(self.clock.slept, [])

    def test_a_louder_wake_stands_the_quieter_one_down_and_tells_its_pipeline(self):
        quiet = self.race.claim(self.office, OFFICE_QUIET, "Computer")
        loud = self.race.claim(self.kitchen, KITCHEN_LOUD, "Computer")
        self.assertTrue(quiet.lost)
        self.assertFalse(loud.lost)
        self.assertEqual(self.office.cmds.get(), {"cmd": "race-lost"})
        self.assertTrue(self.kitchen.cmds.empty())

    def test_a_quieter_wake_later_in_the_window_is_refused_at_once(self):
        loud = self.race.claim(self.kitchen, KITCHEN_LOUD, "Computer")
        self.clock.t = 1.0
        quiet = self.race.claim(self.office, OFFICE_QUIET, "Computer")
        self.assertTrue(quiet.lost)
        self.assertFalse(loud.lost)
        self.assertTrue(self.kitchen.cmds.empty())  # the winner isn't told anything
        self.assertTrue(self.office.cmds.empty())  # the loser never listened, so there's nothing to stop

    def test_wakes_further_apart_than_the_window_are_not_a_race(self):
        loud = self.race.claim(self.kitchen, KITCHEN_LOUD, "Computer")
        self.clock.t = 2.0
        quiet = self.race.claim(self.office, OFFICE_QUIET, "Computer")
        self.assertFalse(loud.lost)
        self.assertFalse(quiet.lost)
        self.assertTrue(self.kitchen.cmds.empty())
        self.assertTrue(self.office.cmds.empty())

    def test_a_tie_goes_to_the_one_already_heard(self):
        first = self.race.claim(self.office, 0.05, "Computer")
        second = self.race.claim(self.kitchen, 0.05, "Computer")
        self.assertFalse(first.lost)
        self.assertTrue(second.lost)

    def test_a_winner_waits_out_the_window_before_it_may_send(self):
        claim = self.race.claim(self.kitchen, KITCHEN_LOUD, "Computer")
        self.clock.t = 0.4
        self.assertTrue(self.race.settle(claim))
        self.assertEqual(len(self.clock.slept), 1)
        self.assertAlmostEqual(self.clock.slept[0], 1.1)  # 1.5 s from the wake, less the 0.4 s already gone
        self.assertAlmostEqual(self.clock.t, 1.5)

    def test_a_louder_wake_during_the_wait_still_takes_it(self):
        claim = self.race.claim(self.kitchen, 0.05, "Computer")

        def office_wakes_louder():
            self.clock.t = 0.7  # the middle of the kitchen's wait
            self.race.claim(self.office, KITCHEN_LOUD, "Computer")

        self.clock.during_sleep = office_wakes_louder
        self.assertFalse(self.race.settle(claim))  # the kitchen lost while it waited: nothing is sent
        self.assertEqual(self.kitchen.cmds.get(), {"cmd": "race-lost"})

    def test_typing_waits_while_the_window_is_open_and_for_a_lost_wake(self):
        quiet = self.race.claim(self.office, OFFICE_QUIET, "Computer")
        self.assertTrue(self.race.settling(quiet))  # the window is open
        self.clock.t = 0.5
        loud = self.race.claim(self.kitchen, KITCHEN_LOUD, "Computer")  # louder, within the window: the office loses
        self.assertTrue(quiet.lost)
        self.assertTrue(self.race.settling(quiet))  # a lost wake types nothing, whatever the time
        self.clock.t = 5.0
        self.assertTrue(self.race.settling(quiet))
        self.assertFalse(self.race.settling(loud))  # the winner's window is over, and it stands

    def test_each_decision_is_one_info_line_with_the_levels_and_the_winner(self):
        with self.assertLogs("dispatch.pipeline", "INFO") as logs:
            self.race.claim(self.office, OFFICE_QUIET, "Computer")
            self.race.claim(self.kitchen, KITCHEN_LOUD, "Computer")
        self.assertEqual(len(logs.output), 1)
        line = logs.output[0]
        self.assertIn("wake race for 'Computer'", line)
        self.assertIn("kept Kitchen (level 0.0900) over Office (level 0.0030)", line)


class WakeRaceInPipelines(unittest.TestCase):
    """Two VoiceInputs (fake models, fake target) on one race, each with its own name and chimes."""

    def setUp(self):
        self.clock = Clock()
        self.race = pipeline.WakeRace(window=1.5, now=self.clock.now, sleep=self.clock.sleep)
        self.chimes, self.sent = [], []  # every chime (endpoint, name); every endpoint whose prompt was sent
        self.kitchen = self.endpoint("Kitchen")
        self.office = self.endpoint("Office")

    def endpoint(self, name, race=True):
        vi = make_vi()
        vi.name = name
        vi.race = self.race if race else None
        vi.cmds = queue.Queue()  # (VoiceInput.__init__ makes it; the race puts "race-lost" on it)
        vi.target = FakeTarget()
        vi.target.enter = lambda: self.sent.append(name)  # the prompt is sent (Enter)
        vi.dictation = Dictation(vi.target)  # (make_vi's dictation is on its own target)
        vi.chime = lambda chime, name=name: self.chimes.append((name, chime))
        return vi

    def wake(self, vi, text, level, at):
        self.clock.t = at
        return vi.for_prompt(text, stats=(1.0, level, 1.0, level))

    def test_the_loudest_room_answers_the_wake_and_the_other_is_quiet(self):
        with self.assertLogs("dispatch.pipeline", "INFO"):
            self.assertEqual(self.wake(self.kitchen, "Computer check", KITCHEN_LOUD, 0.0), "check")
            # the office hears the final a second later, quieter: it never listens, chimes or types
            self.assertIsNone(self.wake(self.office, "Computer check for me please", OFFICE_QUIET, 1.0))
        self.assertTrue(self.kitchen.listening)
        self.assertFalse(self.office.listening)
        self.assertEqual([c for c in self.chimes if c[0] == "Office"], [])
        self.assertEqual(self.office.target.text, "")

        # and the kitchen's submit goes through once its window has passed
        self.kitchen.dictation.phrases.append("check the weather")
        self.kitchen.submit()
        self.assertEqual(self.sent, ["Kitchen"])
        self.assertIn(("Kitchen", "submit"), self.chimes)
        self.assertEqual(self.office.target.text, "")

    def test_a_quieter_room_that_woke_first_is_stopped_before_it_sends_anything(self):
        self.assertEqual(self.wake(self.office, "Computer", OFFICE_QUIET, 0.0), "")
        self.assertTrue(self.office.listening)
        self.assertEqual(self.wake(self.kitchen, "Computer", KITCHEN_LOUD, 0.5), "")
        self.assertTrue(self.kitchen.listening)
        # the office's partial, its typing, and its submit all do nothing while the race is on
        self.office.dictation.phrases.append("check")
        self.office.show()
        self.assertEqual(self.office.target.text, "")
        self.office.submit()
        self.assertEqual(self.sent, [])
        # the stand-down arrives on its command queue, and it stops with no sound
        while not self.office.cmds.empty():
            self.office.command(self.office.cmds.get())
        self.assertFalse(self.office.listening)
        self.assertNotIn(("Office", "sleep"), self.chimes)
        self.office.submit()  # still nothing from it
        self.assertEqual(self.sent, [])
        self.assertEqual(self.office.target.text, "")

    def test_a_quieter_room_is_dropped_from_its_phrase_and_the_record_says_why(self):
        self.wake(self.office, "Computer", OFFICE_QUIET, 0.0)
        self.wake(self.kitchen, "Computer", KITCHEN_LOUD, 0.5)
        self.kept = []
        self.office.keep = self.kept.append
        self.office.phrase = Speech.blocks("Computer check for me please")
        self.office.total = sum(len(b) for b in self.office.phrase)
        self.office.in_speech = True
        self.office.finish_phrase()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.office.target.text, "")
        self.assertEqual([e["outcome"] for e in self.kept], ["ignored"])
        self.assertEqual(self.kept[0]["reason"], "a louder room heard the wake phrase")

    def test_a_wake_more_than_the_window_later_is_a_wake_of_its_own(self):
        self.wake(self.office, "Computer", OFFICE_QUIET, 0.0)
        self.assertEqual(self.wake(self.kitchen, "Computer", KITCHEN_LOUD, 2.0), "")
        self.assertTrue(self.office.listening)  # not stood down: the race was over
        self.assertTrue(self.kitchen.listening)
        self.assertEqual(self.office.cmds.qsize(), 0)

    def test_a_single_room_sends_after_its_own_window_with_no_wait(self):
        self.wake(self.kitchen, "Computer", KITCHEN_LOUD, 0.0)
        self.kitchen.dictation.phrases.append("check the weather")
        self.clock.t = 2.0
        self.kitchen.submit()
        self.assertEqual(self.clock.slept, [])  # nothing waited for
        self.assertEqual(self.sent, ["Kitchen"])

    def test_a_submit_inside_the_window_waits_for_the_rest_of_it(self):
        self.wake(self.kitchen, "Computer", KITCHEN_LOUD, 0.0)
        self.kitchen.dictation.phrases.append("check the weather")
        self.clock.t = 0.5
        self.kitchen.submit()
        self.assertEqual(self.clock.slept, [1.0])
        self.assertEqual(self.sent, ["Kitchen"])

    def test_a_louder_room_that_wakes_during_a_submit_wait_takes_the_wake(self):
        self.wake(self.kitchen, "Computer", 0.05, 0.0)  # a quiet claim, the kitchen's submit waits for its window
        self.kitchen.dictation.phrases.append("check the weather")

        def office_wakes_louder():
            self.wake(self.office, "Computer", KITCHEN_LOUD, 0.7)

        self.clock.during_sleep = office_wakes_louder
        self.clock.t = 0.2
        self.kitchen.submit()
        self.assertEqual(self.sent, [])  # the kitchen lost while waiting
        self.assertTrue(self.office.listening)

    def test_a_phone_is_not_in_the_race(self):
        phone = self.endpoint("Phone", race=False)
        self.wake(self.office, "Computer", OFFICE_QUIET, 0.0)
        self.assertEqual(self.wake(phone, "Computer", KITCHEN_LOUD, 0.5), "")
        self.assertTrue(phone.listening)  # a phone's own wake isn't stood down by a room
        self.assertIsNone(phone.claim)
        self.assertTrue(self.office.listening)
        self.assertEqual(self.office.cmds.qsize(), 0)


if __name__ == "__main__":
    unittest.main()
