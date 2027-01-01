"""3D models (.stl): read by dispatch/notes_viewer/static/stl.js, binary and text, in pieces of any size; the camera's arithmetic
in model.js; and links to the site itself (agent-files.js, ownLink), the way to one from a reply. Runs in node (skipped without it).

Run with `make test`.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"
NODE = shutil.which("node")


def node(script, *files):
    out = subprocess.run([NODE, "-e", script, *(str(STATIC / f) for f in files)], capture_output=True, text=True, timeout=20)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


STL = r"""
const { kindOf, reader } = require(process.argv[1])
const tris = [[0, 0, 0, 10, 0, 0, 0, 20, 0], [0, 0, 0, 10, 0, 0, 0, 0, -5.5]]
function binary(list, { head = '', says = list.length } = {}) {
  const b = Buffer.alloc(84 + 50 * list.length); b.write(head); b.writeUInt32LE(says, 80)
  list.forEach((t, i) => t.forEach((x, k) => b.writeFloatLE(x, 84 + 50 * i + 12 + 4 * k)))
  return b
}
const text = (list, nl = '\n', word = 'vertex') => Buffer.from('solid part' + nl + list.map(t => ' facet normal 0 0 1' + nl + 'outer loop' + nl
  + [0, 1, 2].map(i => `   ${word} ${t.slice(3 * i, 3 * i + 3).map(x => x.toExponential(6)).join(' ')}` + nl).join('') + 'endloop' + nl + 'endfacet' + nl).join('') + 'endsolid part' + nl)
function read(b, piece = b.length || 1, size = b.length) {
  try {
    const r = reader(size)
    for (let i = 0; i < b.length; i += piece) r.push(new Uint8Array(b.subarray(i, i + piece)))
    const m = r.end()
    return { n: m.triangles, min: m.min, max: m.max, short: m.short, at: [...m.positions] }
  } catch (e) { return { error: e.message } }
}
const out = {
  binary: read(binary(tris)), pieces: [1, 7, 49, 83, 85].map(p => read(binary(tris), p)),
  solid: read(binary(tris, { head: 'solid made by a program' })), kind: kindOf(new Uint8Array(binary(tris, { head: 'solid x' })), 184),
  text: read(text(tris)), textPieces: [1, 5, 13, 64].map(p => read(text(tris), p)), windows: read(text(tris, '\r\n', 'VERTEX'), 11),
  cut: read(binary(tris, { says: 9 })), lies: read(binary(tris, { says: 4e9 })), extra: read(Buffer.concat([binary(tris), Buffer.alloc(30)])),
  textCut: read(text(tris).subarray(0, 240)), nowhere: read(binary([...tris, [NaN, 0, 0, 1, 1, 1, 2, 2, 2]])),
  none: read(binary([])), empty: read(Buffer.alloc(0)), words: read(Buffer.from('not a model')), solidOnly: read(Buffer.from('solid x\nendsolid x\n')),
}
console.log(JSON.stringify(out))
"""

CAMERA = r"""
const { fit, turn, pan, zoom, matrix, dimensions, axes } = require(process.argv[1])
const see = (cam, aspect, r, p) => { // where a point is on the screen (-1 to 1 each way) and how deep
  const m = matrix(cam, aspect, r), v = [0, 1, 2, 3].map(i => m[i] * p[0] + m[4 + i] * p[1] + m[8 + i] * p[2] + m[12 + i])
  return [v[0] / v[3], v[1] / v[3], v[2] / v[3]]
}
const corners = h => [...Array(8).keys()].map(i => h.map((x, a) => (i >> a & 1 ? x : -x)))
const out = { shown: [], deep: true }
for (const [half, aspect] of [[[50, 40, 30], 1.6], [[50, 40, 30], 0.5], [[1, 1, 400], 2], [[90, 90, 0], 1]]) {
  const cam = fit(half, aspect), r = Math.hypot(...half), all = corners(half).map(p => see(cam, aspect, r, p))
  out.shown.push(Math.max(...all.flatMap(p => [Math.abs(p[0]), Math.abs(p[1])])))
  if (all.some(p => Math.abs(p[2]) > 1)) out.deep = false
}
const cam = fit([50, 40, 30], 1.5), r = Math.hypot(50, 40, 30), front = [0, -40, 0]
out.right = see(turn(cam, 0.2, 0), 1.5, r, front)[0] > see(cam, 1.5, r, front)[0] // the front goes with the pointer
out.over = axes(turn(cam, 0, 9)).back.map(Math.round) // no further than from straight above
const moved = see(pan(cam, 0.25, -0.1), 1.5, r, [0, 0, 0])
out.moved = [moved[0] * 1.5 / 2, -moved[1] / 2]
const held = { ...cam, at: [0, 0, 0] }, { right, up } = axes(held), k = 2 * Math.tan(17 * Math.PI / 180) * held.far
const p = right.map((x, i) => x * 0.3 * k - up[i] * 0.2 * k) // what is under a pointer 0.3 right and 0.2 down
const before = see(held, 1.5, r, p), after = see(zoom(held, 2, 0.3, 0.2, r), 1.5, r, p)
out.stays = Math.hypot(before[0] - after[0], before[1] - after[1])
out.nearest = zoom(cam, 1e9, 0, 0, r).far > 0; out.farthest = Number.isFinite(zoom(cam, 1e-9, 0, 0, r).far)
out.dims = [dimensions([0, 0, 0], [117.05000305175781, 88.80000305175781, 60]), dimensions([-1, 0, 0], [1, 0.01234, 0])]
console.log(JSON.stringify(out))
"""

LINKS = r"""
const { ownLink } = require(process.argv[1]), site = 'https://notes.example.com', mac = 'http://127.0.0.1:8890'
const at = (href, sites = [mac, site]) => ownLink(href, sites)
console.log(JSON.stringify({
  download: at(`${site}/api/raw?path=designs%2Fa%20b.stl&download=1`), raw: at(`${site}/api/raw?path=designs%2Fa.stl`),
  view: at(`${site}/#/view/designs%2Fp.png`), folder: at(`${site}/#/files/designs`), here: at('#/view/x.md'), mac: at(`${mac}/#/agent`),
  home: at(site), other: at(`${site}/n/pass/a.html?token=s3cret&x=1`), out: at('https://example.com/#/view/x'), lookalike: at('https://notes.example.com.evil.org/#/a'),
  plain: at('http://notes.example.com/#/a'), user: at('https://notes.example.com@evil.org/#/a'), mail: at('mailto:a@b.c'), bad: at('https://'), script: at('javascript:alert(1)'), phone: at(`${mac}/#/a`, [site]),
}))
"""


@unittest.skipUnless(NODE, "node is not installed")
class Reading(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = node(STL, "stl.js")

    def test_binary_and_text_are_the_same_model(self):
        good = self.out["binary"]
        self.assertEqual((good["n"], good["min"], good["max"], good["short"]), (2, [0, 0, -5.5], [10, 20, 0], False))
        self.assertEqual(good["at"][:9], [0, 0, 0, 10, 0, 0, 0, 20, 0])
        for name in ("text", "windows", "solid"):
            self.assertEqual(self.out[name], good, name)
        self.assertEqual(self.out["kind"], "binary")  # its header says "solid", its length says what it is

    def test_pieces_of_any_size(self):
        for got in self.out["pieces"] + self.out["textPieces"]:
            self.assertEqual(got, self.out["binary"])

    def test_a_damaged_file_shows_what_is_there(self):
        for name in ("cut", "lies"):  # it says it has more than it has
            self.assertEqual((self.out[name]["n"], self.out[name]["short"]), (2, True), name)
        self.assertEqual((self.out["extra"]["n"], self.out["extra"]["short"]), (2, False))
        self.assertEqual((self.out["textCut"]["n"], self.out["textCut"]["short"]), (1, True))
        self.assertEqual((self.out["nowhere"]["n"], self.out["nowhere"]["max"]), (2, [10, 20, 0]))

    def test_what_is_no_model_is_said(self):
        for name in ("none", "empty", "words", "solidOnly"):
            self.assertIn("error", self.out[name], name)
        self.assertIn("isn’t an STL", self.out["words"]["error"])


@unittest.skipUnless(NODE, "node is not installed")
class Camera(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = node(CAMERA, "model.js")

    def test_all_of_it_is_in_view_at_first_and_fills_it(self):
        for most in self.out["shown"]:
            self.assertTrue(0.75 < most < 1, most)
        self.assertTrue(self.out["deep"])

    def test_turning(self):
        self.assertTrue(self.out["right"])
        self.assertEqual(self.out["over"], [0, 0, 1])

    def test_moving_and_zooming_keep_what_is_under_the_pointer(self):
        self.assertAlmostEqual(self.out["moved"][0], 0.25)
        self.assertAlmostEqual(self.out["moved"][1], -0.1)
        self.assertLess(self.out["stays"], 1e-9)
        self.assertTrue(self.out["nearest"] and self.out["farthest"])

    def test_the_dimensions(self):
        self.assertEqual(self.out["dims"], ["117.05 × 88.8 × 60 mm", "2 × 0.0123 × 0 mm"])


@unittest.skipUnless(NODE, "node is not installed")
class OwnLinks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = node(LINKS, "agent-files.js")

    def test_the_sites_own_address_stays_in_the_app(self):
        for name, href in (("download", "/api/raw?path=designs%2Fa%20b.stl&download=1"), ("raw", "#/view/designs%2Fa.stl"),
                           ("view", "#/view/designs%2Fp.png"), ("folder", "#/files/designs"), ("here", "#/view/x.md"), ("mac", "#/agent"), ("home", "/")):
            self.assertEqual(self.out[name], {"href": href, "inside": True}, name)

    def test_another_path_opens_beside_it_without_a_token(self):
        self.assertEqual(self.out["other"], {"href": "/n/pass/a.html?x=1", "inside": False})

    def test_anywhere_else_is_outside(self):
        for name in ("out", "lookalike", "plain", "user", "mail", "bad", "script", "phone"):
            self.assertIsNone(self.out[name], name)


if __name__ == "__main__":
    unittest.main()
