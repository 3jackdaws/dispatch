"""What the phone's microphone button says and asks for (dispatch/notes_viewer/static/phone.js), run in node (skipped without it).

Run with `make test`.
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

NODE = shutil.which("node")
PHONE = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static/phone.js"

SCRIPT = r"""
const src = require('fs').readFileSync(process.argv[1], 'utf8')
const tick = (ms = 0) => new Promise(r => setTimeout(r, ms))
async function phone ({ says = 'prompt', loaded = true, answer = 'yes', slow = 0 } = {}) {
  const p = { asked: 0, sent: [] }, on = {}, perm = { state: says }
  const el = () => ({ dataset: {}, classList: { toggle () {}, remove () {} }, setAttribute () {}, addEventListener (k, f) { on[k] = f }, setPointerCapture () {}, connect () {}, disconnect () {}, port: {}, gain: {}, textContent: '' })
  const btn = el(), status = el(), body = { classList: { contains: () => true }, appendChild () {} }
  let es
  const env = { document: { getElementById: id => id === 'phone-mic' ? btn : status, body, hidden: false, addEventListener () {}, createElement: () => ({ style: {}, click () {} }) },
    window: { addEventListener () {}, AudioContext: class { constructor () { this.state = 'running'; this.currentTime = 1; this.audioWorklet = { addModule: async () => {} } } createMediaStreamSource () { return el() } createGain () { return el() } } },
    navigator: { standalone: true, vibrate: () => true, permissions: { query: async () => { if (says === '') throw new Error('no'); return perm } },
      mediaDevices: { getUserMedia: async () => { p.asked++; await tick(slow); if (answer !== 'yes') throw Object.assign(new Error('no'), { name: 'NotAllowedError' }); return { getTracks: () => [{ stop () {} }] } } } },
    AudioWorkletNode: class { constructor () { Object.assign(this, el()) } }, EventSource: class { constructor () { es = this } close () {} },
    fetch: async (url, o) => { if (url.includes('/control')) p.sent.push(JSON.parse(o.body).action); return { json: async () => ({ voice: { loaded, state: loaded ? 'idle' : 'loading' } }) } } }
  new Function(...Object.keys(env), src)(...Object.values(env))
  await tick()
  p.event = ev => es.onmessage({ data: JSON.stringify(ev) }); p.text = () => status.textContent
  p.down = () => on.pointerdown({ preventDefault () {}, pointerId: 1 }); p.up = () => on.pointerup()
  p.event({ event: 'session', id: 's' }); p.event({ event: 'state', state: 'loading', reason: 'starting' })
  await tick(5)
  return p
}
;(async () => {
  const out = {}
  let p = await phone(); out.prompt = [p.text(), p.asked]
  p = await phone({ says: 'denied' }); out.denied = [p.text(), p.asked]
  p = await phone({ says: 'granted' }); out.granted = p.text(); p.down(); await tick(5); out.grantedPress = [...p.sent]
  p = await phone({ says: '' }); out.unsaid = p.text()
  p = await phone({ loaded: false }); out.loading = p.text()
  p = await phone({ slow: 30 }); p.down(); out.asking = [p.text(), p.asked, p.sent.length]; await tick(60); out.heldOn = [...p.sent]
  p = await phone({ slow: 1100 }); p.down(); p.up(); await tick(1150); out.letGo = [p.text(), p.sent.length]
  p = await phone({ slow: 20 }); p.down(); p.up(); await tick(60); out.quickTap = [...p.sent]
  p = await phone({ answer: 'no' }); p.down(); await tick(20); out.refused = [p.text(), p.sent.length]; p.up(); p.down(); await tick(5); out.again = p.asked
  console.log(JSON.stringify(out)); process.exit(0)
})()
"""


@unittest.skipUnless(NODE, "node is not installed")
class Microphone(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", SCRIPT, str(PHONE)], capture_output=True, text=True, timeout=20)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.out = json.loads(out.stdout)

    def test_it_says_what_is_missing_and_doesnt_ask_by_itself(self):
        self.assertEqual(self.out["prompt"], ["Tap to allow the microphone", 0])
        self.assertIn("blocked", self.out["denied"][0])
        self.assertIn("Settings", self.out["denied"][0])
        self.assertEqual(self.out["denied"][1], 0)
        for name in ("granted", "unsaid"):
            self.assertIn("Hold to talk", self.out[name])

    def test_models_loading_only_when_the_service_says_so(self):
        self.assertIn("models are loading", self.out["loading"])

    def test_a_press_asks_and_goes_on_only_if_it_is_still_held(self):
        self.assertEqual(self.out["asking"], ["Allow the microphone to talk", 1, 0])
        self.assertEqual(self.out["heldOn"], ["down"])
        self.assertEqual(self.out["letGo"], ["The microphone is on: hold to talk, or tap to keep listening", 0])
        self.assertEqual(self.out["quickTap"], ["down", "up"])  # no question came between: the tap it was
        self.assertEqual(self.out["grantedPress"], ["down"])

    def test_refused_it_says_how_and_a_press_asks_again(self):
        self.assertIn("blocked", self.out["refused"][0])
        self.assertEqual(self.out["refused"][1], 0)
        self.assertEqual(self.out["again"], 2)


if __name__ == "__main__":
    unittest.main()
