"""A screen session that crashed leaves a socket behind, listed as dead: it isn't a running agent."""

import tempfile
import unittest
from types import SimpleNamespace

from dispatch.voice import agent

NAME = "dispatch-x"
DEAD, LIVE = f"\t41.{NAME}\t(Dead ???)\n", f"\t49.{NAME}\t(Detached)\n"


class DeadScreen(unittest.TestCase):
    def make(self, listed):
        self.ran = []

        def run(cmd, **_):
            self.ran.append(cmd)
            return SimpleNamespace(stdout=f"There are screens on:\n{listed}Remove dead screens with 'screen -wipe'.\n" if "-ls" in cmd else "")
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return agent.Agent(d.name, run=run, sleep=lambda s: None, screen="screen", claude="claude", stamps=d.name, asks=d.name, name=NAME)

    def test_a_dead_one_is_not_running(self):
        for state in ("Dead ???", "Remote or dead", "12/30/2026 11:50:00 AM)\t(Dead ???"):
            a = self.make(f"\t41.{NAME}\t({state})\n")
            self.assertFalse(a.running(), state)
            self.assertIsNone(a.status(), state)

    def test_a_live_one_is_found_beside_a_dead_one(self):
        for listed in (DEAD + LIVE, LIVE + DEAD):
            self.assertEqual(self.make(listed).screen_pid(), 49)

    def test_a_name_with_dead_in_it_can_run(self):
        a = self.make("\t49.dispatch-dead-x\t(Attached)\n")
        a.name = "dispatch-dead-x"
        self.assertTrue(a.running())

    def test_starting_removes_the_dead_socket_first(self):
        self.make(DEAD).start()
        flags = [c[1] for c in self.ran]
        self.assertLess(flags.index("-wipe"), flags.index("-dmS"))


if __name__ == "__main__":
    unittest.main()
