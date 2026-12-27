"""Speaker recognition: whose voice a prompt is in, so a TV, a game or someone else talking doesn't keep it open.

Once a prompt has started, each endpoint's Gate judges the speech it hears against the enrolled voices, every
STEP_BLOCKS blocks over the last WINDOW_BLOCKS of voiced audio. Speech that matches none of them counts as silence for
ending the phrase, and is cut out of what is transcribed (pipeline.VoiceInput.process). With no voice enrolled, the
check switched off, or the model not loaded, the gate is off and the pipeline behaves as without it.

The model is NeMo's ECAPA-TDNN (`ecapa_tdnn`, 24 M parameters, 192-dimensional embeddings; NeMo is already loaded
for Canary-Qwen), on the CPU: about 14 ms for a 1.6 s window on an M3 Ultra. The first load downloads
it (about 100 MB) into ~/.cache/torch/NeMo.

Enrolled voices are kept as embeddings only, no audio, in VOICES_PATH. Each enrollment (one recording, on one mic) is
kept apart, with its samples (one per SAMPLE_SEC of speech) and what was said in it; a voice's score is the cosine
similarity with the closest of its enrollments' mean samples, so recordings on different mics don't blur each other.

A wake phrase is too short to judge against speech recordings (a lone "Computer" scores 0.1 to 0.3 against its own
speaker's 12 s recordings, measured). A voice can also have wake-word recordings (kind "wake": the wake word said a few
times, one sample per saying), and wake phrases are judged against those, each sample on its own, on a scale of their
own (WAKE_THRESHOLD: the same word in any voice scores higher than speech does, so other voices reach 0.5).
"""
import json
import os
import threading
import time
from collections import deque

import numpy as np

from ..log import get

log = get("speaker")

MODEL_NAME = "ecapa_tdnn"
SAMPLE_RATE = 16000
VOICES_PATH = os.environ.get("DISPATCH_VOICES") or os.path.expanduser("~/.config/dispatch/voices.json")
WINDOW_BLOCKS = 10  # the voiced audio a judgement is made on: the last 1.6 s (10 blocks of 160 ms)
MIN_BLOCKS = 5  # no judgement before 0.8 s of speech: shorter is too little to tell voices apart
STEP_BLOCKS = 2  # a judgement every 320 ms of speech
GAP_BLOCKS = 3  # a pause this long (480 ms) ends a run of speech: the next one is judged afresh
SAMPLE_SEC = 3.0  # an enrollment's speech is cut into samples this long, one embedding each
THRESHOLD = 0.30  # the default: the lowest similarity that counts as an enrolled voice (same voice 0.45 to 0.65,
# others under 0.25, measured on Kokoro's voices; a real room's reverb and distance lower both)
WAKE_THRESHOLD = 0.60  # the default for wake-word samples (Kokoro: the same voice 0.83 to 0.96, others up to 0.51)
WAKE_MIN_BLOCKS = 2  # a wake word's speech is judged from 320 ms on
WAKE_MAX_BLOCKS = 19  # a wake-word sample longer than 3 s isn't a wake word: it's left out of the enrollment
LATENCY_KEEP = 200  # judgements whose time is kept, for the median and the 95th percentile


class Embedder:
    """The speaker model, loaded once and shared by every endpoint: audio -> a unit vector. One call at a time."""

    def __init__(self, name=MODEL_NAME):
        import logging

        import torch
        logging.getLogger("nemo_logger").setLevel(logging.ERROR)
        from nemo.collections.asr.models import EncDecSpeakerLabelModel
        self.torch = torch
        self.model = EncDecSpeakerLabelModel.from_pretrained(name, map_location="cpu").eval()
        self.lock = threading.Lock()
        self.ms = deque(maxlen=LATENCY_KEEP)

    def embed(self, audio):
        """audio: mono float32 at 16 kHz -> its embedding, normalised to length 1."""
        torch = self.torch
        t0 = time.perf_counter()
        with self.lock, torch.inference_mode():
            x = torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32))[None]
            _, emb = self.model.forward(input_signal=x, input_signal_length=torch.tensor([x.shape[1]]))
        v = emb[0].float().numpy()
        self.ms.append((time.perf_counter() - t0) * 1000)
        return v / (np.linalg.norm(v) or 1.0)

    def latency(self):
        """{n, median_ms, p95_ms} of the recent judgements, or None before the first."""
        ms = sorted(self.ms)
        if not ms:
            return None
        return {"n": len(ms), "median_ms": round(ms[len(ms) // 2], 1), "p95_ms": round(ms[int(len(ms) * 0.95)], 1)}


class Voices:
    """The enrolled voices, in a JSON file: {"voices": [{"name", "enrollments": [{"id", "kind", "added", "endpoint",
    "mic", "seconds", "text", "samples": [[192 floats], ...]}]}]}. kind: "speech" (talking, judged by the mean of its
    samples) or "wake" (the wake word said several times, each sample judged on its own); missing means speech. A file from before enrollments were kept apart (a voice's
    "samples", "seconds" and "added") reads as one enrollment. Read once and kept in memory; every change rewrites the
    file (atomically)."""

    def __init__(self, path=VOICES_PATH):
        self.path = path
        self.lock = threading.Lock()
        self.voices = []
        try:
            with open(path) as f:
                found = json.load(f).get("voices", [])
            self.voices = [v for v in (self._upgrade(v) for v in found if isinstance(v, dict)) if v]
        except (OSError, ValueError, AttributeError):
            pass
        self._centroids()

    @staticmethod
    def _upgrade(v):
        if not v.get("name"):
            return None
        if "enrollments" not in v:
            if not v.get("samples"):
                return None
            v = {"name": v["name"], "enrollments": [{"id": "1", "added": v.get("added"), "endpoint": None, "mic": None,
                                                     "seconds": v.get("seconds"), "text": None,
                                                     "samples": v["samples"]}]}
        v["enrollments"] = [e for e in v["enrollments"] if e.get("samples")]
        return v if v["enrollments"] else None

    @staticmethod
    def _mean(samples):
        m = np.mean(np.asarray(samples, dtype=np.float32), axis=0)
        return m / (np.linalg.norm(m) or 1.0)

    def _centroids(self):
        """One row per speech enrollment, and one per wake-word sample; owner[i] is the index of row i's voice."""
        owner, rows, wake_owner, wake_rows = [], [], [], []
        for i, v in enumerate(self.voices):
            for e in v["enrollments"]:
                if e.get("kind") == "wake":
                    for x in e["samples"]:
                        wake_owner.append(i)
                        wake_rows.append(self._mean([x]))
                else:
                    owner.append(i)
                    rows.append(self._mean(e["samples"]))
        self.names = [v["name"] for v in self.voices]
        self.owner, self.matrix = np.array(owner, dtype=int), (np.stack(rows) if rows else None)
        self.wake_owner, self.wake_matrix = np.array(wake_owner, dtype=int), (np.stack(wake_rows) if wake_rows else None)

    def _save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"voices": self.voices}, f)
        os.replace(tmp, self.path)
        self._centroids()

    def _named(self, name):
        return next((v for v in self.voices if v["name"].lower() == name.lower()), None)

    def __len__(self):
        return len(self.voices)

    def list(self):
        """Each voice with its totals and its enrollments, newest last. An enrollment's fit: how close its mean is to the
        nearest of the voice's other enrollments of its kind (None when it's the only one): a low one is a recording that
        doesn't sound like the rest (another mic far away, or someone else)."""
        with self.lock:
            out = []
            for v in self.voices:
                means = [self._mean(e["samples"]) for e in v["enrollments"]]
                kinds = [e.get("kind") or "speech" for e in v["enrollments"]]
                es = []
                for i, e in enumerate(v["enrollments"]):
                    others = [float(means[i] @ m) for j, m in enumerate(means) if j != i and kinds[j] == kinds[i]]
                    es.append({"id": e["id"], "kind": kinds[i], "added": e.get("added"), "endpoint": e.get("endpoint"),
                               "mic": e.get("mic"), "seconds": e.get("seconds"), "samples": len(e["samples"]),
                               "text": e.get("text"), "fit": round(max(others), 2) if others else None})
                out.append({"name": v["name"], "samples": sum(e["samples"] for e in es),
                            "seconds": round(sum(e["seconds"] or 0 for e in es), 1),
                            "added": max((e["added"] or 0 for e in es), default=None) or None, "enrollments": es})
            return out

    def add(self, name, samples, seconds, endpoint=None, mic=None, text=None, kind="speech"):
        """Add an enrollment (its samples, embeddings) to the voice called name, making it if it's new (names match
        without case). kind: "speech" or "wake" (wake-word samples). -> the enrollment's id."""
        with self.lock:
            v = self._named(name)
            if v is None:
                v = {"name": name, "enrollments": []}
                self.voices.append(v)
            eid = str(max((int(e["id"]) for e in v["enrollments"] if str(e["id"]).isdigit()), default=0) + 1)
            v["enrollments"].append({"id": eid, "kind": kind, "added": round(time.time()), "endpoint": endpoint, "mic": mic,
                                     "seconds": round(float(seconds), 1), "text": text,
                                     "samples": [[round(float(x), 5) for x in s] for s in samples]})
            self._save()
            return eid

    def remove(self, name, enrollment=None):
        """Forget a voice, or one of its enrollments (the voice goes with its last one). -> whether there was one."""
        with self.lock:
            v = self._named(name)
            if v is None:
                return False
            if enrollment is not None:
                keep = [e for e in v["enrollments"] if str(e["id"]) != str(enrollment)]
                if len(keep) == len(v["enrollments"]):
                    return False
                v["enrollments"] = keep
            if enrollment is None or not v["enrollments"]:
                self.voices.remove(v)
            self._save()
            return True

    def best(self, vec, wake=False):
        """The enrolled voice closest to an embedding: (name, cosine similarity with its closest speech enrollment), or
        (None, None) with none enrolled. wake: with the closest wake-word sample instead ((None, None) with none)."""
        names = self.names
        owner, matrix = (self.wake_owner, self.wake_matrix) if wake else (self.owner, self.matrix)
        if matrix is None:
            return None, None
        i = int(np.argmax(matrix @ vec))
        return names[owner[i]], float(matrix[i] @ vec)

    def has_wake(self):
        return self.wake_matrix is not None


class Gate:
    """One endpoint's judge of whose voice it hears. step() takes every block (speech or not); judgements are made on
    the current run of speech, which a pause of GAP_BLOCKS ends. verdict: True (an enrolled voice), False (none of
    them), None (not judged yet in this run: counts as the speaker's, so nothing is lost before the first judgement)."""

    def __init__(self, embedder, voices, threshold=THRESHOLD, enabled=True, wake_threshold=WAKE_THRESHOLD):
        self.embedder, self.voices = embedder, voices
        self.threshold, self.enabled, self.wake_threshold = threshold, enabled, wake_threshold
        self.failures = 0  # judgements the model failed (only the first is logged)
        self.reset()

    def on(self):
        return self.enabled and self.embedder is not None and self.voices is not None and len(self.voices) > 0

    def reset(self):
        self.run = deque(maxlen=WINDOW_BLOCKS)  # the run's latest voiced blocks
        self.last = ()  # the run a pause ended (a wake word alone is heard once the pause after it ends its run)
        self.voiced = 0  # voiced blocks in the run
        self.quiet = 0  # blocks since the last voiced one
        self.since_judged = 0
        self.since_own = 0  # blocks (voiced or not) since the last one judged an enrolled voice, or since the run began
        self.verdict = None
        self.who, self.score = None, None  # the last judgement's closest voice and its similarity

    def step(self, block, speech, judge=True):
        """Take one block. judge: whether to judge now (the pipeline judges only once a prompt has started; idle, the
        run is only kept). -> the verdict for this block."""
        if not speech:
            self.quiet += 1
            if self.quiet >= GAP_BLOCKS and self.voiced:
                last = self.run
                self.reset()
                self.last = last
            else:
                self.since_own += 1
            return None
        if not self.voiced:
            self.since_own = 0
        self.quiet = 0
        self.run.append(block)
        self.voiced += 1
        self.since_judged += 1
        self.since_own += 1
        if judge and self.voiced >= MIN_BLOCKS and (self.verdict is None or self.since_judged >= STEP_BLOCKS):
            self.since_judged = 0
            self.who, self.score = self.match(np.concatenate(self.run))
            self.verdict = None if self.score is None else self.score >= self.threshold
            if self.verdict:
                self.since_own = 0
        return self.verdict

    def match(self, audio, wake=False):
        """(closest voice, similarity) for audio; (None, None) if it can't be judged (the model failed: fail open).
        wake: against the wake-word samples."""
        try:
            return self.voices.best(self.embedder.embed(audio), wake)
        except Exception:  # noqa: BLE001 -- a failed judgement counts as the speaker's, never as noise
            self.failures += 1
            if self.failures == 1:
                log.exception("speaker judgement failed (counted as an enrolled voice; later failures not logged)")
            return None, None

    def foreign_tail(self):
        """Just judged another voice: how many of the run's latest voiced blocks are in it. The window that was judged
        can be mostly the enrolled voice still, so the change is looked for: windows of MIN_BLOCKS, one block apart, are
        judged backwards from the newest until one is an enrolled voice, and the other voice starts after it. None
        found: since the last enrolled judgement (or the run's start). Up to WINDOW_BLOCKS - MIN_BLOCKS judgements,
        once for each change of voice."""
        blocks = list(self.run)
        for end in range(len(blocks) - 1, MIN_BLOCKS - 1, -1):
            _, score = self.match(np.concatenate(blocks[end - MIN_BLOCKS:end]))
            if score is None:
                break
            if score >= self.threshold:
                return len(blocks) - end
        return self.since_own

    def judge(self, audio):
        """A one-off judgement (a short phrase, a wake phrase): (verdict, closest voice, similarity); verdict None when
        there is too little audio or the model failed."""
        if len(audio) < MIN_BLOCKS * 2560:
            return None, None, None
        who, score = self.match(audio)
        return (None if score is None else score >= self.threshold), who, score

    def judge_wake(self, fallback=None):
        """A wake phrase being heard: (verdict, closest voice, similarity, by). With wake-word samples enrolled, the
        current run of speech (the words being said, not the silence around them) is judged against them, from
        WAKE_MIN_BLOCKS on, with wake_threshold; by "wake". A wake word said alone is heard after the pause that ended
        its run: then (the current run too short) the last run is. Without wake-word samples, fallback (the utterance's
        audio) is judged as speech (judge), by "speech". Nones when it can't be judged."""
        run = self.run if len(self.run) >= WAKE_MIN_BLOCKS else self.last
        if self.voices.has_wake() and len(run) >= WAKE_MIN_BLOCKS:
            who, score = self.match(np.concatenate(list(run)), wake=True)
            return (None if score is None else score >= self.wake_threshold), who, score, "wake"
        if fallback is None:
            return None, None, None, None
        ok, who, score = self.judge(fallback)
        return ok, who, score, "speech"


def samples(embedder, audio, sample_sec=SAMPLE_SEC):
    """An enrollment's speech -> its embeddings, one for each sample_sec of it (a shorter tail joins the last)."""
    n = int(sample_sec * SAMPLE_RATE)
    parts = [audio[i:i + n] for i in range(0, len(audio), n)]
    if len(parts) > 1 and len(parts[-1]) < n // 2:
        parts[-2:] = [np.concatenate(parts[-2:])]
    return [embedder.embed(p) for p in parts]
