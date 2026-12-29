"""Canary-Qwen 2.5B speech-to-text wrapper (NeMo SALM) for in-memory 16 kHz audio.

It runs on PyTorch's Metal backend (MPS), which grows in two ways the service, up for days, can't afford. Both are in
MALLOC_SMALL, outside what torch.mps reports, and torch.mps.empty_cache() frees neither:
- Metal's autoreleased objects live until their autorelease pool ends, and a Python thread has none: about 0.7 MB for
  each short clip, kept forever. So each call runs in a pool of its own (autorelease_pool).
- PyTorch compiles a graph for each new tensor shape and never drops one (MPSGraphCache), so clips of any length keep
  adding them. So a clip is padded with silence to a multiple of PAD_SEC (padded), which leaves few lengths.
"""

import contextlib
import ctypes
import logging
import sys
import threading
import time

import numpy as np
import torch

SAMPLE_RATE = 16000
MODEL_NAME = "nvidia/canary-qwen-2.5b"
# PyTorch's Metal backend is used by one thread at a time: the main model and the backup (speech.py) may both run on it
GPU = threading.Lock()
PAD_SEC = 2.56  # clips are padded to a multiple of this: at most 12 lengths for phrases of up to 30 s


@contextlib.contextmanager
def autorelease_pool():
    """Free the Objective-C objects autoreleased inside it when it ends (on the same thread). Nothing off macOS."""
    if sys.platform != "darwin":
        yield
        return
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    push, pop = objc.objc_autoreleasePoolPush, objc.objc_autoreleasePoolPop
    push.restype, push.argtypes, pop.restype, pop.argtypes = ctypes.c_void_p, [], None, [ctypes.c_void_p]
    pool = push()
    try:
        yield
    finally:
        pop(pool)


def padded(audio: np.ndarray) -> np.ndarray:
    """audio with silence after it, up to a multiple of PAD_SEC, so that few clip lengths reach the GPU."""
    return np.pad(audio, (0, -audio.size % round(PAD_SEC * SAMPLE_RATE)))


def pick_device(requested: str | None = None) -> torch.device:
    if requested:
        return torch.device(requested)
    if torch.cuda.is_available():
        return torch.device("cuda")
    if torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


class CanaryTranscriber:
    def __init__(self, device: str | None = None, dtype: str = "bfloat16", stage=lambda name: None):
        """stage(name) is called as each part of loading starts: "nemo", "model" (or "download"), "gpu"."""
        # NeMo is very chatty at import time; keep the console readable.
        logging.getLogger("nemo_logger").setLevel(logging.ERROR)
        stage("nemo")
        from huggingface_hub import try_to_load_from_cache
        from nemo.collections.speechlm2.models import SALM

        self.device = pick_device(device)
        t0 = time.time()
        stage("model" if isinstance(try_to_load_from_cache(MODEL_NAME, "model.safetensors"), str) else "download")
        model = SALM.from_pretrained(MODEL_NAME)
        stage("gpu")
        with GPU:
            model = model.to(device=self.device, dtype=getattr(torch, dtype))
        self.model = model.eval()
        self.prompt = [[{"role": "user", "content": f"Transcribe the following: {model.audio_locator_tag}"}]]
        print(f"[canary] loaded {MODEL_NAME} on {self.device} ({dtype}) in {time.time() - t0:.1f}s", file=sys.stderr)

    @torch.inference_mode()
    def transcribe(self, audio: np.ndarray, max_new_tokens: int = 256) -> str:
        """audio: mono float32 in [-1, 1] at 16 kHz. Best under ~40 s (training max)."""
        if audio.size < SAMPLE_RATE // 4:
            return ""
        with GPU, autorelease_pool():
            return self._generate(padded(audio), max_new_tokens)

    def _generate(self, audio, max_new_tokens):
        audios = torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32)).unsqueeze(0).to(self.device)
        audio_lens = torch.tensor([audios.shape[1]], dtype=torch.int64, device=self.device)
        answer_ids = self.model.generate(
            prompts=self.prompt,
            audios=audios,
            audio_lens=audio_lens,
            max_new_tokens=max_new_tokens,
        )
        return self.model.tokenizer.ids_to_text(answer_ids[0].cpu()).strip()


if __name__ == "__main__":
    import soundfile as sf

    t = CanaryTranscriber(device=sys.argv[2] if len(sys.argv) > 2 else None)
    wav, sr = sf.read(sys.argv[1], dtype="float32")
    if wav.ndim > 1:
        wav = wav.mean(axis=1)
    assert sr == SAMPLE_RATE, f"expected 16 kHz audio, got {sr}"
    for _ in range(2):  # second run shows warm latency
        t0 = time.time()
        text = t.transcribe(wav)
        print(f"{time.time() - t0:.2f}s for {len(wav) / sr:.1f}s audio: {text!r}")
