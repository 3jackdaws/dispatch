"""A note's picture full screen (dispatch/notes_viewer/static/viewer.js): how it is fitted, zoomed and let go of. Runs in node
(skipped without it).

Run with `make test`.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"
NODE = shutil.which("node")

SCRIPT = r"""
const { fit, most, clamp, zoomAt, letGo } = require(process.argv[1])
const pic = { w: 2240, h: 1427 }, out = {}
const closed = { x: 0, y: 0, w: 382, h: 644 }, screen = { w: 466, h: 678 } // a closed phone, its strip at the right
const rest = fit(pic, closed), round = o => Object.fromEntries(Object.entries(o).map(([k, v]) => [k, Math.round(v)]))
out.rest = round(rest); out.open = round(fit(pic, { x: 0, y: 0, w: 867, h: 635 })); out.small = round(fit({ w: 40, h: 20 }, closed))
out.most = [most(pic, rest), most({ w: 40, h: 20 }, { w: 80, h: 40 })]
const v = zoomAt({ s: 1, x: rest.x, y: rest.y }, 3, 100, 300)
out.under = [(100 - v.x) / 3, 100 - rest.x, (300 - v.y) / 3, 300 - rest.y].map(Math.round)
out.kept = round(clamp({ s: 3, x: 500, y: 900 }, rest, screen)); out.keptOther = round(clamp({ s: 3, x: -5000, y: -5000 }, rest, screen)); out.home = round(clamp({ s: 0.8, x: 9, y: 9 }, rest, screen))
out.letGo = { down: letGo(5, 130, 0, 0, true), flick: letGo(5, 40, 0, 0.9, true), little: letGo(5, 40, 0, 0.1, true), up: letGo(0, -200, 0, -1, true),
  next: letGo(-120, 10, 0, 0, true), prev: letGo(40, 0, 0.9, 0, true), back: letGo(-40, 0, 0.9, 0, true), alone: letGo(-200, 0, -1, 0, false) }
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(NODE, "node is not installed")
class Arithmetic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", SCRIPT, str(STATIC / "viewer.js")], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def test_it_is_fitted_clear_of_the_strip_and_in_the_middle(self):
        self.assertEqual(self.out["rest"], {"w": 382, "h": 243, "x": 0, "y": 200})
        self.assertEqual(self.out["open"], {"w": 867, "h": 552, "x": 0, "y": 41})
        self.assertEqual((self.out["small"]["w"], self.out["small"]["h"]), (80, 40))  # not blown up

    def test_it_zooms_to_twice_its_pixels_and_always_some(self):
        self.assertAlmostEqual(self.out["most"][0], 2 * 2240 / 382)
        self.assertEqual(self.out["most"][1], 3)

    def test_the_point_under_the_fingers_stays(self):
        a, b, c, d = self.out["under"]
        self.assertEqual((a, c), (b, d))

    def test_a_zoomed_one_keeps_covering_the_screen(self):
        self.assertEqual(self.out["kept"], {"s": 3, "x": 0, "y": 0})
        self.assertEqual(self.out["keptOther"], {"s": 3, "x": 466 - 3 * 382, "y": 678 - 730})
        self.assertEqual(self.out["home"], {"s": 1, "x": 0, "y": 200})

    def test_letting_go(self):
        self.assertEqual(self.out["letGo"], {"down": "close", "flick": "close", "little": None, "up": None, "next": "next",
                                             "prev": "prev", "back": None, "alone": None})


class Page(unittest.TestCase):
    def test_it_is_in_the_page_and_the_shell(self):
        html, worker = (STATIC / "index.html").read_text(), (STATIC / "sw.js").read_text()
        self.assertLess(html.index("/static/moves.js"), html.index("/static/viewer.js"))
        self.assertLess(html.index("/static/viewer.js"), html.index("/static/app.js"))
        for name in ("viewer.js", "viewer.css"):
            self.assertIn(f"'/static/{name}'", worker)


if __name__ == "__main__":
    unittest.main()
