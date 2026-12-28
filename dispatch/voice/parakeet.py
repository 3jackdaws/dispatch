"""Parakeet TDT 0.6B, a second speech-to-text model beside Canary-Qwen, through parakeet-mlx on Apple silicon.

Parakeet is not an LLM: it writes what it hears, and every token has a confidence. It runs on each finished phrase,
on a thread of its own (Checker): the phrase is sent when Canary has heard it, and Parakeet's view is stored on the
phrase's record when it's ready (check.py compares the two). If Parakeet doesn't load, dictation is Canary alone.
"""
import queue
import threading
import time

import numpy as np

from .. import check
from ..log import get
from ..memory import limit_mlx_cache

log = get("parakeet")

MODEL_NAME = "mlx-community/parakeet-tdt-0.6b-v2"  # English; v3 (multilingual) is the same architecture
SAMPLE_RATE = 16000


class ParakeetTranscriber:
    def __init__(self, model_name=MODEL_NAME):
        from parakeet_mlx import from_pretrained
        limit_mlx_cache()
        self.model_name = model_name
        self.model = from_pretrained(model_name)
        self.lock = threading.Lock()  # one call at a time: the model's state is shared

    def transcribe(self, audio):
        """audio: mono float32 in [-1, 1] at 16 kHz. -> {text, mean_confidence, min_confidence, ms} (confidences None
        when there are no tokens). The clip is not written to disk: the model's own steps take it straight from memory
        (the file path route needs ffmpeg)."""
        import mlx.core as mx
        from parakeet_mlx.audio import get_logmel
        from parakeet_mlx.parakeet import DecodingConfig
        if audio.size < SAMPLE_RATE // 4:
            return {"text": "", "mean_confidence": None, "min_confidence": None, "ms": 0.0}
        t0 = time.perf_counter()
        with self.lock:
            mel = get_logmel(mx.array(np.ascontiguousarray(audio, dtype=np.float32)), self.model.preprocessor_config)
            result = self.model.generate(mel, decoding_config=DecodingConfig())[0]
        ms = (time.perf_counter() - t0) * 1000
        confs = [t.confidence for s in result.sentences for t in s.tokens]
        return {"text": result.text.strip(),
                "mean_confidence": float(np.mean(confs)) if confs else None,
                "min_confidence": float(np.min(confs)) if confs else None,
                "ms": ms}


class Checker:
    """Parakeet's check of each phrase, on a thread of its own. submit(clip, canary, done) queues one; done(check)
    gets the check (see check.summary) when it's ready. Nothing waits for it: a queue that's full (Parakeet is behind)
    is refused, and the caller records the phrase without a check.

    load (e.g. ParakeetTranscriber) makes the model on that thread, and the constructor waits for it, raising what
    it raised: MLX's streams belong to the thread that made them, so a model loaded elsewhere fails every call with
    "There is no Stream(gpu, N) in current thread"."""

    def __init__(self, load, depth=20):
        self.model, self.error = None, None
        self.jobs = queue.Queue(maxsize=depth)
        loaded = threading.Event()
        threading.Thread(target=self.work, args=(load, loaded), name="parakeet-check", daemon=True).start()
        loaded.wait()
        if self.error:
            raise self.error

    def submit(self, clip, canary, done):
        try:
            self.jobs.put_nowait((clip, canary, done))
            return True
        except queue.Full:
            return False

    def work(self, load, loaded):
        try:
            self.model = load()
        except Exception as e:  # noqa: BLE001 -- handed to the constructor, which raises it
            self.error = e
            return
        finally:
            loaded.set()
        while True:
            clip, canary, done = self.jobs.get()
            try:
                r = self.model.transcribe(clip)
                result = check.summary(canary, r["text"], r["mean_confidence"], r["min_confidence"], r["ms"],
                                       getattr(self.model, "model_name", MODEL_NAME))
            except Exception as e:  # noqa: BLE001 -- a failed check is reported on the phrase, never raised
                log.exception("Parakeet could not check a phrase")
                result = {"error": str(e)}
            try:
                done(result)
            except Exception:  # noqa: BLE001 -- the phrase is already sent; keeping its check is best effort
                log.exception("keeping a Parakeet check")
