"""Cohere Transcribe 2 Nano (450M, Apache 2.0) through Hugging Face Transformers, which has its code since 5.27: nothing is
run from the model's repository. It runs here, on PyTorch's Metal backend, with the same two guards against memory that grows
as Canary (transcriber.py: padded, autorelease_pool). Loading reads only the files voice/speech.py downloaded: no network.

It has no way to take vocabulary. float32 is what this Mac's GPU is fastest at with it (3 to 5 s phrases: 65 to 140 ms,
float16 77 to 187, bfloat16 87 to 196), for about 1 GB more memory.
"""
import math
import time

import numpy as np
import torch

from .parakeet import levels
from .transcriber import GPU, SAMPLE_RATE, autorelease_pool, padded, pick_device

LANGUAGE = "en"  # said outright: on clips under 4 s it guesses the language less well
MODE = "verbatim"  # as spoken. "clean" leaves out repeats and fillers, which session commands and "um" at the end depend on


def words(text, pieces, times):
    """The text's words with their confidence and span: [{w, s, e, c}], or None when they don't line up (a word the aligner
    couldn't time). pieces: (the decoded token, its probability) in order; times: the aligner's chunks, one per word."""
    ws = text.split()
    if len(times) != len(ws) or any(t["text"] != w for t, w in zip(times, ws)):
        return None
    logs, at, starts = [[] for _ in ws], -1, True
    for piece, p in pieces:
        starts = starts or piece[:1].isspace()  # (the space can be a token of its own)
        if piece.strip():
            at, starts = at + starts, False
            if at < len(ws):
                logs[at].append(math.log(max(p, 1e-10)))
    if at != len(ws) - 1 or not all(logs):
        return None
    return [{"w": w, "s": round(t["timestamp"][0], 2), "e": round(t["timestamp"][1], 2), "c": round(math.exp(sum(x) / len(x)), 3)}
            for w, t, x in zip(ws, times, logs)]


class CohereNanoTranscriber:
    def __init__(self, repo, revision, device=None, dtype="float32", stage=lambda name: None):
        from transformers import AutoProcessor, CohereAsrV2ForConditionalGeneration
        from transformers.utils import logging
        logging.get_logger("transformers.tokenization_utils_base").setLevel(logging.ERROR)
        stage("model")
        self.device, self.dtype = pick_device(device), getattr(torch, dtype)
        self.processor = AutoProcessor.from_pretrained(repo, revision=revision, local_files_only=True)
        model = CohereAsrV2ForConditionalGeneration.from_pretrained(repo, revision=revision, local_files_only=True, dtype=self.dtype)
        with GPU:
            self.model = model.to(self.device).eval()
        self.model.generation_config.max_length = None  # max_new_tokens is given

    def transcribe(self, audio, max_new_tokens=256):
        """audio: mono float32 in [-1, 1] at 16 kHz, up to 35 s. -> the text."""
        return self._run(audio, max_new_tokens)["text"]

    def check(self, audio, max_new_tokens=256):
        """The text with how sure it is of each word and when it was said, as ParakeetTranscriber.transcribe gives them."""
        return self._run(audio, max_new_tokens, detail=True)

    @torch.inference_mode()
    def _run(self, audio, max_new_tokens, detail=False):
        out = {"text": "", "mean_confidence": None, "min_confidence": None, "ms": 0.0, "words": []}
        if audio.size < SAMPLE_RATE // 4:
            return out
        t0 = time.perf_counter()
        with GPU, autorelease_pool():
            clip = padded(np.ascontiguousarray(audio, dtype=np.float32))
            inputs = self.processor.apply_transcription_request(clip, language=LANGUAGE, transcript_mode=MODE)
            inputs = inputs.to(self.device, dtype=self.dtype)
            more = {"output_scores": True, "return_alignment_logits": True} if detail else {}
            answer = self.model.generate(**inputs, max_new_tokens=max_new_tokens, **more)
            ids = answer.sequences if detail else answer
            out["text"] = self.processor.decode(ids, skip_special_tokens=True)[0].strip()
            if detail and out["text"]:
                self._detail(out, audio, answer, inputs)
        out["ms"] = (time.perf_counter() - t0) * 1000
        return out

    def _detail(self, out, audio, answer, inputs):
        tokenizer = self.processor.tokenizer
        made = answer.sequences[0, -len(answer.scores):]
        probs = torch.stack([s[0].float().softmax(-1)[t] for s, t in zip(answer.scores, made)]).tolist()
        said = [(t, p) for t, p in zip(made.tolist(), probs) if t not in tokenizer.all_special_ids]
        out["mean_confidence"], out["min_confidence"] = float(np.mean([p for _, p in said])), min(p for _, p in said)
        times = self.processor.align_word_timestamps(out["text"], answer.alignment_logits, inputs["attention_mask"], language=LANGUAGE)
        # a token's text with its leading space, which decoding one token alone would drop
        pieces = [(tokenizer.convert_ids_to_tokens(t).replace("\u2581", " "), p) for t, p in said]
        found = words(out["text"], pieces, times["chunks"])
        out["words"] = levels(audio, found) if found else None
