"""End-to-end voice input on a WAV file, in place of the microphone (no device opened, nothing typed, no Claude started).

  python tests/pipeline_file_test.py WAV [--expect-send PATH | --expect-none]

The Claude Code session (agent.Agent) is replaced by a recorder, so "Computer, ..." is routed through the real wake and
dispatch code to ~/notes and the recorder shows what would have been sent. Usage: see README (Testing).
"""
import argparse
import os
import queue
import sys
import threading
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
SCRATCH = os.environ.get("VOICE_AGENT_TEST_DIR", "/private/tmp/claude-501/-Users-ian-notes/791478e9-ba98-474e-be57-033ad6328aaa/scratchpad")

from voice_agent import log as logmod  # noqa: E402
from voice_agent.config import Config  # noqa: E402
from voice_agent.audio import AudioEngine  # noqa: E402
from voice_agent.voice import agent, pipeline  # noqa: E402
from voice_agent.voice.loading import LoadProgress  # noqa: E402

logmod.setup(os.path.join(SCRATCH, "pipeline-test.log"))


class RecorderAgent:
    """Stands in for a Claude Code session in screen: records what would have been sent."""
    sent = []

    def __init__(self, path, window=30 * 60, **_):
        self.path = path
        self.name = agent.session_name(path)

    def send(self, text):
        RecorderAgent.sent.append((self.path, text))

    def clear(self):
        pass

    def new(self):
        pass


agent.Agent = RecorderAgent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("wav")
    ap.add_argument("--wake", default="Computer=agent:~/notes")
    ap.add_argument("--expect-send", help="a directory a prompt must be sent to")
    ap.add_argument("--expect-none", action="store_true", help="nothing may be sent")
    ap.add_argument("--seconds", type=float, default=90)
    args = ap.parse_args()

    cfg = Config(os.path.join(SCRATCH, "pipeline-test-config.json"))
    events = queue.Queue()
    engine = AudioEngine(cfg, lambda ch, ev: events.put(ev) if ch == "voice" else None, input_file=args.wav)
    vargs = SimpleNamespace(name="test", wake=[args.wake], submit_word="submit", terminal=None, agent_window=30, on_wake="",
                            auto_submit="off", partial_every=0.6, end_silence=0.8, idle_timeout=20,
                            vad_threshold=0.5, device=None)
    t0 = time.time()
    models = pipeline.Models(LoadProgress(lambda ev: None))
    vi = pipeline.VoiceInput(vargs, events.put, engine.mic("office"), models, permit=lambda action: (True, None))
    print(f"models loaded in {time.time() - t0:.1f} s", flush=True)
    threading.Thread(target=vi.run, daemon=True).start()
    deadline = time.time() + args.seconds
    texts = []
    while time.time() < deadline:
        try:
            ev = events.get(timeout=0.5)
        except queue.Empty:
            if RecorderAgent.sent and args.expect_send:
                break
            continue
        if ev.get("event") in ("transcript", "submitted", "voice", "agent", "error", "blocked"):
            print("EVENT", ev, flush=True)
        if ev.get("event") == "transcript" and ev.get("partial"):
            texts.append(ev["partial"])
        if ev.get("event") == "submitted" or ev.get("event") == "agent":
            time.sleep(0.5)
            break
    time.sleep(1.0)
    print("SENT", RecorderAgent.sent, flush=True)
    ok = True
    if args.expect_send:
        ok = any(os.path.normpath(p) == os.path.normpath(os.path.expanduser(args.expect_send))
                 for p, _ in RecorderAgent.sent)
    if args.expect_none:
        ok = not RecorderAgent.sent
    print("RESULT", "PASS" if ok else "FAIL", flush=True)
    os._exit(0 if ok else 1)


if __name__ == "__main__":
    main()
