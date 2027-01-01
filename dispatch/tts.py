"""Kokoro-82M on MLX (Apple Silicon): synthesis and playback on the chosen output device.

Playback is strict FIFO: stop cuts the sound
within about 10 ms, and a speak request with wait=true returns once its audio has played. One generation thread owns
all MLX work (MLX streams are per-thread); one writer thread owns the output device. Two FIFO queues mean generating
a later job can overlap playing an earlier one, while the audio reaches the device in request order.

While speaking output is muted (the setting speaking_muted) a job to be played is skipped in submit(), the one way in for
everything Dispatch says: it is done at once, with nothing generated, played or kept for later. Speech only written to a
file (capture) and chimes (audio.py) are not affected.

A job whose output device is missing fails with OutputUnavailable: nothing is played anywhere else. A job for a web
endpoint (its output is endpoints.web_device) goes to that endpoint's page instead, through web_sink (browser.py).
"""
import itertools
import queue
import re
import threading
import time
from pathlib import Path

import numpy as np

from .audio import OutputUnavailable
from .echo import Spoken
from .endpoints import is_web
from .log import get
from .memory import limit_mlx_cache

log = get("tts")

SR = 24000
REPO = "mlx-community/Kokoro-82M-bf16"
BLOCK = SR // 10  # 100 ms generation blocks
SUB_BLOCK = SR // 100  # 10 ms device writes: a stop is noticed between these
QUEUE_BLOCKS = 8  # generation runs at most ~0.8 s of audio ahead of the device
OUTPUT_LATENCY = 0.1  # s the device still has buffered once the last block is written
# Silence written after a job's last block: Bluetooth outputs (the Fosi BT30D) buffer far more than the stream
# reports, so closing right after the last block cut off the end of the reply.
TAIL = 0.4


def blend(voice):
    """A voice as Kokoro takes it: a blend ("af_nicole+af_nova", or with commas) is its voices joined by commas, which
    Kokoro averages, so a voice named more than once weighs more."""
    return ",".join(v.strip() for v in str(voice).replace("+", ",").split(",") if v.strip())


class Job:
    _ids = itertools.count(1)

    def __init__(self, text, voice, speed, capture, output=None):
        self.id = next(Job._ids)
        self.text, self.voice, self.speed, self.capture = text, blend(voice), speed, capture
        self.output = output  # the output device's name; None: the first endpoint's (set by TTS.submit)
        self.t_req = time.time()
        self.done = threading.Event()
        self.cancelled = False  # set by stop_all(): nothing more is generated or written for it
        self.skipped = False  # speaking output was muted when it was asked for: it is never played
        self.error = None
        self.samples = 0
        self.t_first = None
        self.rate, self.began = SR, None  # began: when its first sample went out, kept in step as it's written
        self.sentences = []  # (text, the sample it starts at), as they're generated (echo.Spoken)
        self.chunks = []  # capture mode only


def split_sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s and s.strip()]


def trim_silence(arr, thresh=0.01, keep=int(0.08 * SR)):
    """Cut the silence Kokoro leaves at each end of a sentence, keeping ~80 ms so seams don't sound clipped."""
    loud = np.flatnonzero(np.abs(arr) > thresh)
    if loud.size == 0:
        return arr
    return arr[max(0, loud[0] - keep):min(arr.size, loud[-1] + 1 + keep)]


class MuteSink:
    """Mute mode: no audio device is opened. Paces like a device with ~100 ms of buffering."""

    def __init__(self):
        self.until = 0.0
        log.info("MUTE: no audio device opened; playback is simulated")

    def write(self, arr):
        now = time.time()
        self.until = max(self.until, now)
        ahead = self.until - now
        if ahead > 0.1:
            time.sleep(ahead - 0.1)
        self.until += arr.size / SR

    def cut(self):
        self.until = time.time()

    def drain(self, seconds):
        time.sleep(max(0.0, self.until - time.time()))

    def idle(self):
        pass


class TTS:
    def __init__(self, config, audio=None, mute=False):
        """audio: the AudioEngine (for the output sink); mute: no device at all, playback is simulated."""
        self.config, self.audio, self.mute = config, audio, mute
        self.jobs = queue.Queue()  # Job objects, in request order
        self.audio_q = queue.Queue(maxsize=QUEUE_BLOCKS)  # ("audio", job, block) / ("end", job, None)
        self.live = set()  # jobs not yet finished or stopped
        self.live_lock = threading.Lock()
        self._mute_sink = None  # the simulated output, once a mute job needs it
        self.web_sink = None  # device name of a web endpoint -> its WebSink (browser.py), set by the service
        self.voices = set()
        self.spoken = Spoken()  # what is being said, and was just now: the microphones hear it too
        self.ready = threading.Event()  # the model is loaded
        self.settled = threading.Event()  # loaded or failed
        self.load_error = None

    def start(self):
        threading.Thread(target=self._gen_loop, name="tts-generate", daemon=True).start()
        threading.Thread(target=self._write_loop, name="tts-writer", daemon=True).start()

    # -- requests

    def speaking_muted(self):
        return bool(self.config is not None and self.config.get().get("speaking_muted"))

    def submit(self, job):
        if job.output is None:
            job.output = self.audio.primary_output() if self.audio is not None else None
        # under live_lock, so a stop either sees the job (and cancels it) or runs before it is queued. The mute is read there
        # too: it is set before its stop, so no job gets in between
        with self.live_lock:
            if not job.capture and self.speaking_muted():
                job.skipped = True
                job.done.set()
                log.info("job %d skipped: speaking output is muted", job.id)
                return
            self.live.add(job)
            self.jobs.put(job)

    def stop_all(self, captures=True):
        """Cut what is playing and drop what is queued. captures: also the jobs that are only written to a file."""
        with self.live_lock:
            cancelled = [job for job in self.live if captures or not job.capture]
            self.live.difference_update(cancelled)
            for job in cancelled:
                job.cancelled = True
            kept = []
            while True:
                try:
                    job = self.jobs.get_nowait()
                except queue.Empty:
                    break
                if not job.cancelled:
                    kept.append(job)
            for job in kept:
                self.jobs.put(job)
        for job in cancelled:
            job.done.set()
        log.info("stop: %d job(s) cancelled", len(cancelled))
        return len(cancelled)

    def queued(self):
        return self.jobs.qsize()

    # -- generation

    def _gen_loop(self):
        from mlx_audio.tts.utils import load_model
        try:
            limit_mlx_cache()
            t = time.time()
            model = load_model(REPO)
            pipes = {}

            def pipe_for(voice):
                # Kokoro voice names start with the language: a = American, b = British (bm_george is British).
                lang = voice[0] if voice[:1] in ("a", "b") else "a"
                if lang not in pipes:
                    pipes[lang] = model._get_pipeline(lang)
                return pipes[lang]

            try:
                from huggingface_hub import list_repo_files
                names = [f[len("voices/"):-len(".safetensors")] for f in list_repo_files(REPO)
                         if f.startswith("voices/") and f.endswith(".safetensors")]
            except Exception:  # noqa: BLE001 -- offline: use what's on disk
                names = [p.stem for p in (Path(model.config.model_path) / "voices").glob("*.safetensors")]
            self.voices.update(names)
            log.info("kokoro model loaded in %.2f s, %d voices", time.time() - t, len(self.voices))

            # Both languages: the configured default (British) and the American blend the agents' replies use. Each
            # language builds its pipeline on first use, which otherwise delays the first job in it by ~0.9 s.
            t = time.time()
            list(pipe_for("bm_george")("Ready.", voice="bm_george", speed=1.0, split_pattern=None))
            list(pipe_for("af_nicole")("Ready.", voice="af_nicole,af_nova", speed=1.0, split_pattern=None))
            log.info("kokoro warm-up %.2f s", time.time() - t)
        except Exception as e:  # noqa: BLE001
            self.load_error = e
            log.exception("kokoro failed to load")
            self.settled.set()
            return
        self.ready.set()
        self.settled.set()

        while True:
            job = self.jobs.get()
            if job.cancelled:
                continue
            try:
                if job.capture:
                    self._synth(pipe_for(job.voice), job, job.chunks.append)
                else:
                    self._synth(pipe_for(job.voice), job, lambda arr, j=job: self.audio_q.put(("audio", j, arr)))
            except Exception as e:  # noqa: BLE001 -- keep serving; the request gets an error
                job.error = e
                log.error("job %d generation error: %r", job.id, e)
            if job.capture:
                self._finish(job)
                job.done.set()
            else:
                self.audio_q.put(("end", job, None))

    def _synth(self, pipe, job, emit):
        made = 0  # samples
        for sent in split_sentences(job.text):
            if job.cancelled:
                return
            job.sentences.append((sent, made))
            for _, _, a in pipe(sent, voice=job.voice, speed=job.speed, split_pattern=None):
                if job.cancelled:
                    return
                arr = trim_silence(np.array(a, dtype=np.float32).reshape(-1))
                for i in range(0, arr.size, BLOCK):
                    if job.cancelled:
                        return
                    emit(arr[i:i + BLOCK])
                made += arr.size

    def _finish(self, job):
        with self.live_lock:
            self.live.discard(job)

    # -- playback

    def _sink_for(self, job):
        """Where a job's audio goes: the speaker of the endpoint it was asked for (see Job.output), or simulated."""
        if self.mute:
            if self._mute_sink is None:
                self._mute_sink = MuteSink()
            return self._mute_sink
        if is_web(job.output):  # a phone: its page plays it (no page connected: the speech is sent to nobody)
            if self.web_sink is None:
                raise OutputUnavailable(f"{job.output}: no browser endpoints")
            return self.web_sink(job.output)
        return self.audio.out_sink(job.output)

    def _write_loop(self):
        while True:
            kind, job, arr = self.audio_q.get()
            if job.cancelled:
                continue
            sink = None
            try:
                sink = self._sink_for(job)
                if kind == "audio":
                    if job.t_first is None:
                        job.t_first = job.began = time.time()
                        self.spoken.add(job)
                        log.info("job %d first audio block, %.1f ms after request", job.id,
                                 1000 * (job.t_first - job.t_req))
                    for i in range(0, arr.size, SUB_BLOCK):
                        if job.cancelled:
                            break
                        part = arr[i:i + SUB_BLOCK]
                        sink.write(part)
                        job.samples += part.size
                    job.began = time.time() - job.samples / SR  # (opening the device can take a second)
                    if job.cancelled:
                        sink.cut()
                        log.info("job %d cancelled after %.2f s played", job.id, job.samples / SR)
                else:
                    if job.samples:
                        if not self.mute:
                            sink.write(np.zeros(int(TAIL * SR), np.float32))
                        sink.drain(0.0 if self.mute else OUTPUT_LATENCY)
                    if self.audio_q.empty() and not self.mute:
                        sink.idle()
                    job.done.set()
                    self._finish(job)
                    log.info("job %d finished: %.2f s audio, %.2f s after request", job.id,
                             job.samples / SR, time.time() - job.t_req)
            except OutputUnavailable as e:
                log.error("job %d not played: %s", job.id, e)
                job.error = e
                job.cancelled = True
                self._finish(job)
                job.done.set()
                if sink is not None and not self.mute:
                    sink.idle()
            except Exception as e:  # noqa: BLE001
                log.exception("writer error on job %d", job.id)
                job.error = e
                job.cancelled = True
                self._finish(job)
                job.done.set()

    def default_voice(self):
        t = self.config.get()["tts"]
        return t["voice"], float(t["speed"])
