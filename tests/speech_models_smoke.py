"""The real speech models on synthetic speech: the text, how long partials, finished phrases and a second opinion take, and the
memory. Not part of `make test`: it loads real models, one at a time, and downloads one that isn't there. No microphone, no
sound: Kokoro writes the speech to files.

  python tests/speech_models_smoke.py make DIR              write the speech (WAV files and what they say)
  python tests/speech_models_smoke.py main MODEL DIR        MODEL as the main model: partials and finished phrases
  python tests/speech_models_smoke.py second MODEL DIR      MODEL as the backup: the first request, which loads it, and the next
  python tests/speech_models_smoke.py switch A B DIR        A listens, then B, with the old one dropped first

MODEL: canary, parakeet or cohere-nano (dispatch/speech_models.py). HF_HOME says where the models are kept.
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

RATE, GB = 16000, 1 << 30
SAYS = {
    "lights": "Computer, turn off the kitchen lights. Submit.",
    "tests": "Computer, run the tests in the dispatch folder, and tell me which ones fail.",
    "fix": "No wait, scratch that. Um, set a timer for twelve minutes instead.",
    "long": "Computer, open a new branch for the settings page. Move the speech models into their own section, keep the old "
            "names working, and when the tests pass, write down what changed and why, but don't push anything yet.",
    "tv": "The computer industry had another strong quarter, analysts said on Tuesday.",
}
VOICES = ["bm_george", "af_bella", "am_michael", "bf_emma", "am_adam"]


def make(folder):
    from mlx_audio.tts.utils import load_model
    from scipy.signal import resample_poly

    from dispatch.tts import REPO
    os.makedirs(folder, exist_ok=True)
    model, pipes = load_model(REPO), {}
    for (name, text), voice in zip(SAYS.items(), VOICES):
        pipe = pipes.setdefault(voice[0], None) or model._get_pipeline(voice[0])
        pipes[voice[0]] = pipe
        audio = np.concatenate([np.asarray(a, np.float32).reshape(-1) for _, _, a in pipe(text, voice=voice, speed=1.1)])
        audio = resample_poly(audio, 2, 3).astype(np.float32)
        pad = np.random.default_rng(1).normal(size=RATE // 2).astype(np.float32) * 1e-4
        audio = np.concatenate([pad, audio / np.abs(audio).max() * 0.4, pad])
        sf.write(os.path.join(folder, f"{name}.wav"), audio, RATE)
        print(f"{name}.wav {len(audio) / RATE:.1f} s ({voice}): {text}")


def clips(folder):
    return {n: sf.read(os.path.join(folder, f"{n}.wav"), dtype="float32")[0] for n in SAYS}


def memory_gb():
    from dispatch.memory import footprint
    return round(footprint() / GB, 2)


def stats(ms):
    return {"n": len(ms), "median_ms": round(float(np.median(ms))), "p95_ms": round(float(np.percentile(ms, 95))), "max_ms": round(max(ms))}


def timed(fn):
    t0 = time.perf_counter()
    got = fn()
    return got, (time.perf_counter() - t0) * 1000


def speech(main, backup, **more):
    from dispatch.voice.speech import Speech
    return Speech({"main": main, "backup": backup, "keep_minutes": 15}, **more)


def run_main(mid, folder):
    from dispatch.speech_models import MODELS
    from dispatch.voice.loading import LoadProgress
    from dispatch.voice.pipeline import WAKE_WINDOW_BLOCKS, BLOCK
    print(json.dumps({"model": MODELS[mid].name, "before_gb": memory_gb()}))
    s = speech(mid, "")
    LoadProgress(lambda ev: None, path=os.devnull)
    s.start()
    print(json.dumps({"loaded": s.info()["models"][list(MODELS).index(mid)]["load_sec"], "after_load_gb": memory_gb()}))
    s.transcribe(np.random.default_rng(0).normal(size=RATE).astype(np.float32) * 0.01)
    finals, partials, idle = [], [], []
    for name, audio in clips(folder).items():
        (text, _), first = timed(lambda: s.transcribe(audio))
        finals += [first] + [timed(lambda: s.transcribe(audio))[1] for _ in range(4)]
        print(f"  {name} ({len(audio) / RATE:.1f} s): {text!r}")
        for end in range(RATE, len(audio), int(0.64 * RATE)):  # dictating: all of the phrase so far
            partials.append(timed(lambda: s.transcribe(audio[:end]))[1])
        for end in range(RATE, len(audio), int(0.64 * RATE)):  # waiting for a wake phrase: the last 3.5 s of it
            idle.append(timed(lambda: s.transcribe(audio[max(0, end - WAKE_WINDOW_BLOCKS * BLOCK):end]))[1])
    for name, audio in (("silence", np.zeros(2 * RATE, np.float32)), ("hiss", np.random.default_rng(2).normal(size=3 * RATE).astype(np.float32) * 0.01)):
        print(f"  {name}: {s.transcribe(audio)[0]!r}")
    print(json.dumps({"finished phrases": stats(finals), "partials while dictating": stats(partials), "partials while idle": stats(idle)}))
    before, audio = memory_gb(), clips(folder)["long"]
    rng = np.random.default_rng(3)
    for _ in range(200):
        s.transcribe(audio[:int(rng.integers(RATE, len(audio)))])
    print(json.dumps({"after_use_gb": before, "after_200_more_gb": memory_gb()}))
    s.main.close()
    time.sleep(1)
    print(json.dumps({"after_unload_gb": memory_gb()}))


def run_second(mid, folder):
    s = speech("parakeet" if mid == "canary" else "canary", mid)  # (the main one isn't loaded here)
    for name, audio in clips(folder).items():
        s.audio.keep("smoke", name, [("p", audio)])
    print(json.dumps({"model": mid, "before_gb": memory_gb()}))
    for name in ("lights", "lights", "long", "tv"):
        (_, [(_, heard)]), ms = timed(lambda: s.second(name))
        print(json.dumps({"request": name, "sec": round(ms / 1000, 2), "of it hearing_ms": round(heard["ms"]), "text": heard["text"],
                          "mean_confidence": heard.get("mean_confidence"), "words": (heard.get("words") or [])[:3]}))
    print(json.dumps({"loaded_gb": memory_gb()}))
    s._drop_backup("the test is over")
    time.sleep(1)
    print(json.dumps({"after_unload_gb": memory_gb()}))


def run_switch(a, b, folder):
    s, audio = speech(a, "", free_gb=lambda: 0.0), clips(folder)["lights"]  # no room for two: never both at once
    s.start()
    print(s.transcribe(audio), memory_gb(), "GB")
    s.choose({"main": b})
    t0 = time.monotonic()
    while s.changing.locked():
        time.sleep(0.01)
    print(f"switched in {time.monotonic() - t0:.1f} s", s.info()["note"])
    print(s.transcribe(audio), memory_gb(), "GB")
    s.main.close()


if __name__ == "__main__":
    what, *args = sys.argv[1:] or [""]
    run = {"make": make, "main": run_main, "second": run_second, "switch": run_switch}.get(what)
    if run is None:
        sys.exit(__doc__)
    run(*args)
