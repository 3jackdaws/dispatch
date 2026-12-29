"""The Voice tab's simplified status (dispatch/notes_viewer/summary.py): what the checks come to, and that nothing but fixed
words leaves.

Run with `make test`.
"""
import json
import os
import time
import types
import unittest
from unittest import mock

from dispatch import memory
from dispatch.notes_viewer import summary


def status(**bad):
    """The service's GET /v1/status, all well but for bad: {check: (status, detail)}."""
    checks = [("App", "local.dispatch", "running, pid 1"), ("App", "local.dispatch-notes", "running, pid 2"),
              ("App", "local.dispatch-ui", "running, pid 3"), ("Watchdog", "Watchdog", "checks every 15 s"),
              ("Service", "Version", "version 1.0.0"), ("Service", "Canary-Qwen (speech to text)", "loaded"), ("Service", "Kokoro (speech)", "ready"),
              ("Service", "Endpoint Office", "mic: listening"), ("Notes viewer", "Public (notes.example.com)", "reachable"),
              ("House agent", "claude command", "/opt/homebrew/bin/claude"), ("Home Assistant", "http://ha.local:8123", "reachable"),
              ("Logs", "Service log, last hour", "0 errors, 0 warnings in the last hour")]
    groups = {}
    for group, name, detail in checks:
        st, text = bad.get(name, ("ok", detail))
        groups.setdefault(group, []).append({"group": group, "name": name, "status": st, "detail": text, "recent": ["a /secret/line"]})
    return {"groups": [{"name": g, "items": items} for g, items in groups.items()]}


def rows(**bad):
    return {r["key"]: (r["status"], r["say"]) for r in summary.rows(status(**bad))}


class Rows(unittest.TestCase):
    def test_all_well_is_five_quiet_rows(self):
        self.assertEqual(rows(), {"voice": ("ok", "running"), "watchdog": ("ok", "watching"), "notes": ("ok", "reachable"),
                                  "home": ("ok", "connected"), "models": ("ok", "loaded")})

    def test_a_row_is_its_worst_check_in_a_few_words(self):
        got = rows(**{"Watchdog": ("warn", "last check 9 min ago: it has stopped (make watchdog-restart)"),
                      "Public (notes.example.com)": ("down", "not reachable: timed out"),
                      "http://ha.local:8123": ("warn", "reachable, but the token was refused"),
                      "Kokoro (speech)": ("down", "failed to load: /Users/x/model"),
                      "local.dispatch": ("warn", "running, pid 1; last exit code 9")})
        self.assertEqual(got, {"voice": ("warn", "ended badly last time"), "watchdog": ("warn", "not checking"),
                               "notes": ("down", "not reachable from outside"), "home": ("warn", "refuses its token"),
                               "models": ("down", "one failed to load")})

    def test_a_service_stopped_by_hand(self):
        self.assertEqual(rows(**{"local.dispatch": ("down", "stopped by hand: start it")})["voice"], ("down", "stopped"))

    def test_the_log_and_the_hud_only_in_trouble_and_endpoints_never(self):
        got = rows(**{"Service log, last hour": ("warn", "3 errors, 0 warnings in the last hour"),
                      "local.dispatch-ui": ("warn", "not loaded: the app"), "Endpoint Office": ("down", "mic: gone")})
        self.assertEqual((got["log"], got["hud"]), (("warn", "3 errors in the last hour"), ("warn", "needs a look")))
        self.assertEqual(got["voice"], ("ok", "running"))

    def test_no_checks_own_text_leaves(self):
        names = [i["name"] for g in status()["groups"] for i in g["items"]]
        for detail in ("no token in /Users/x/.ha", "ERROR /secret http://10.0.0.1 key=abc", "not reachable: /private/thing"):
            out = json.dumps(summary.rows(status(**{n: ("down", detail) for n in names})))
            for word in ("/", "http", "abc", "10.0", "secret", "pid"):
                self.assertNotIn(word, out)

    def test_the_service_away(self):
        with mock.patch("dispatch.status.watchdog_check", return_value={"status": "ok", "detail": ""}):
            got = {r["key"]: (r["status"], r["say"]) for r in summary.rows_without_service(True)}
        self.assertEqual((got["voice"], got["home"]), (("down", "not answering"), ("off", "not known")))


class Load(unittest.TestCase):
    def test_cpu_is_over_the_time_between_two_readings(self):
        gb = memory.GB
        out = {r["key"]: r for r in summary.load_rows((15.0, 7, 10.62 * gb, 118.0), (10.0, 7, gb, 100.0), 41)}
        self.assertEqual([out[k]["value"] for k in ("memory", "cpu", "gpu")], ["10.6 GB", "360%", "41%"])
        self.assertEqual({r["status"] for r in out.values()}, {"ok"})  # a busy one is no warning
        for before in (None, (10.0, 6, gb, 100.0)):  # the first reading; another process
            self.assertIsNone(summary.load_rows((15.0, 7, gb, 118.0), before, None)[1]["value"])

    def test_memory_over_its_limit_warns_and_what_cant_be_read_is_left_out(self):
        over = summary.load_rows((1.0, 7, (memory.WARN_GB + 1) * memory.GB, 1.0), None, None)
        self.assertEqual((over[0]["status"], over[0]["say"]), ("warn", "over 20 GB"))
        self.assertEqual(summary.load_rows(None, None, None), [])

    def test_a_process_and_the_gpu_are_read(self):
        foot, cpu = summary.used(os.getpid())
        self.assertLess(abs(foot - memory.footprint()), 200 << 20)
        self.assertLess(abs(cpu - time.process_time()), 0.5)
        self.assertIsNone(summary.used(0x7FFFFFF0))
        run = lambda *a, **k: types.SimpleNamespace(stdout='"PerformanceStatistics" = {"Device Utilization %"=37,"Renderer Utilization %"=36}')
        self.assertEqual(summary.gpu_percent(run), 37)
        self.assertIsNone(summary.gpu_percent(lambda *a, **k: types.SimpleNamespace(stdout="")))

    def test_it_reads_only_while_asked(self):
        r = summary.Reader()
        with mock.patch.multiple(summary, FIRST_SEC=0.01, LOAD_SEC=0.01, IDLE_SEC=0.1, used=lambda pid: (1, 1.0), gpu_percent=lambda: 5), \
                mock.patch.object(summary.voice_control, "loaded", return_value=(True, "running", 7)), \
                mock.patch.object(summary.voice_control, "_call", return_value=(200, status())):
            r.get()
            time.sleep(0.06)
            self.assertEqual(len(r.get()["checks"]), 5)
            time.sleep(0.4)
            self.assertIsNone(r.thread)


if __name__ == "__main__":
    unittest.main()
