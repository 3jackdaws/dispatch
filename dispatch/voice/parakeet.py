"""Parakeet TDT 0.6B, a speech-to-text model, through parakeet-mlx on Apple silicon.

Parakeet is not an LLM: it writes what it hears, and every token has a confidence. voice/speech.py loads it as the main
model or the backup, and check.py compares two models' texts. All calls must come from the thread that loaded it: MLX's
streams belong to the thread that made them, and elsewhere every call fails with "There is no Stream(gpu, N) in current thread".
"""
import threading
import time

import numpy as np

from ..memory import limit_mlx_cache

MODEL_NAME = "mlx-community/parakeet-tdt-0.6b-v2"  # English; v3 (multilingual) is the same architecture
SAMPLE_RATE = 16000
LEVEL_RANGE_DB = 30.0  # a word this far under the phrase's loudest word is at volume 0 (see levels)
MIN_WORD_SEC = 0.08  # a word's span is at least this long when its level is measured: a token's own can be one frame
FRAME = 320  # 20 ms: a word's level is that of its loud frames (LOUD_PERCENTILE of their RMS), not of its whole span
LOUD_PERCENTILE = 80


def words(tokens):
    """Parakeet's tokens (start, duration and confidence each, in seconds into the clip) as words: a token whose text
    starts with a space starts a word. -> [{w, s, e, c}]: the word, its start and end, and its confidence, the geometric
    mean of its tokens' (as parakeet-mlx scores a sentence), so one unsure piece pulls the word down."""
    out = []
    for t in tokens:
        if not out or t.text.startswith(" "):
            out.append({"w": "", "s": t.start, "e": t.end, "logs": []})
        w = out[-1]
        w["w"] += t.text
        w["e"] = max(w["e"], t.end)
        w["logs"].append(float(np.log(max(t.confidence, 1e-10))))
    return [{"w": w["w"].strip(), "s": round(w["s"], 2), "e": round(w["e"], 2),
             "c": round(float(np.exp(np.mean(w["logs"]))), 3)} for w in out if w["w"].strip()]


def levels(audio, ws, rate=SAMPLE_RATE, range_db=LEVEL_RANGE_DB):
    """Each word's loudness, from the clip over its span: db, the RMS of its loud part in dBFS, and v, the volume from 0 to 1 against
    the phrase's loudest word (0 dB down is 1.0, range_db down or more is 0.0). Relative to the phrase, not a fixed
    dBFS scale, because the endpoints' microphones are at different distances and gains: a fixed scale would dim every
    word from a far microphone, where what matters is a word said quieter than the rest (trailing off, or a voice
    across the room under the speaker's). ws: words (see words), changed in place and returned."""
    audio = np.asarray(audio, dtype=np.float32)
    for w in ws:
        a = int(w["s"] * rate)
        b = max(int(w["e"] * rate), a + int(MIN_WORD_SEC * rate))
        seg = audio[max(0, a):min(len(audio), b)]
        n = len(seg) // FRAME * FRAME
        frames = np.sqrt(np.mean(np.square(seg[:n].reshape(-1, FRAME)), axis=1)) if n else np.zeros(1)
        rms = float(np.percentile(frames, LOUD_PERCENTILE))  # the word's loud part: its span can hold the pause after
        w["db"] = round(float(20 * np.log10(max(rms, 1e-6))), 1)
    top = max((w["db"] for w in ws), default=0.0)
    for w in ws:
        w["v"] = round(float(min(1.0, max(0.0, 1 + (w["db"] - top) / range_db))), 3)
    return ws


class ParakeetTranscriber:
    def __init__(self, model_name=MODEL_NAME):
        from parakeet_mlx import from_pretrained
        limit_mlx_cache()
        self.model_name = model_name
        self.model = from_pretrained(model_name)
        self.lock = threading.Lock()  # one call at a time: the model's state is shared

    def transcribe(self, audio):
        """audio: mono float32 in [-1, 1] at 16 kHz. -> {text, mean_confidence, min_confidence, ms, words} (confidences
        None when there are no tokens; words: each word's span, confidence and loudness, see words and levels). The clip is not written to disk: the model's own steps take it straight from memory
        (the file path route needs ffmpeg)."""
        import mlx.core as mx
        from parakeet_mlx.audio import get_logmel
        from parakeet_mlx.parakeet import DecodingConfig
        if audio.size < SAMPLE_RATE // 4:
            return {"text": "", "mean_confidence": None, "min_confidence": None, "ms": 0.0, "words": []}
        t0 = time.perf_counter()
        with self.lock:
            mel = get_logmel(mx.array(np.ascontiguousarray(audio, dtype=np.float32)), self.model.preprocessor_config)
            result = self.model.generate(mel, decoding_config=DecodingConfig())[0]
        ms = (time.perf_counter() - t0) * 1000
        tokens = [t for s in result.sentences for t in s.tokens]
        confs = [t.confidence for t in tokens]
        return {"text": result.text.strip(),
                "mean_confidence": float(np.mean(confs)) if confs else None,
                "min_confidence": float(np.min(confs)) if confs else None,
                "ms": ms, "words": levels(audio, words(tokens))}
