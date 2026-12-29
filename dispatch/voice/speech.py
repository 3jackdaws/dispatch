"""The speech models at work: the main one, which listens, and the backup, which hears a prompt's audio again when an agent
asks (speech_models.py has the list and the choice). Each runs on a thread of its own (Engine), which loads it and drops it.

Switching the main model loads the new one beside the old, which goes on listening, and swaps them between two transcriptions.
A phrase being spoken is kept by the pipeline, not here, so it is transcribed whole by whichever model is there when it ends.
Without the memory for both, it waits until nobody is talking, and drops the old one first. If the new one fails, the one that
worked goes on, or is loaded again.

The backup is loaded when it is asked for and dropped after BACKUP_IDLE_SEC without a request. Requests take turns, and each
clip waits (for QUIET_SEC a request at most) for a moment when nobody is talking to Dispatch.
"""
import gc
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time

from .. import memory
from ..log import get
from ..speech_models import DEFAULT, KEEP_MINUTES, MODELS, NONE, SETTINGS, cautions, change, clean, clean_minutes
from .kept_audio import KeptAudio

log = get("speech")

BACKUP_IDLE_SEC = 300
REQUEST_SEC = 180  # an agent's request waits this long at most
QUIET_SEC = 8.0  # a request waits this long in all for quiet, then runs anyway: a room can talk without end
SWITCH_QUIET_SEC = 30.0  # a new main model waits this long for it, before it loads and before it takes over
TIGHT_QUIET_SEC = 120.0  # and this long when the old one must go first, or it gives up
SPARE_GB = 4.0  # left free for everything else when a model is loaded beside the others
GB = 1 << 30


# -- the models' own parts: tests replace these

def _canary(model, stage):
    from .transcriber import CanaryTranscriber
    return CanaryTranscriber(device=None, stage=stage)


def _parakeet(model, stage):
    from .parakeet import ParakeetTranscriber
    stage("model")
    return ParakeetTranscriber(model.repo)


def _cohere_nano(model, stage):
    from .cohere_nano import CohereNanoTranscriber
    return CohereNanoTranscriber(model.repo, model.revision, stage=stage)


# id -> load(model, stage), giving an object with transcribe(audio): the text, or a dict with "text" and what else it knows
# (mean_confidence, min_confidence, words). check(audio), if there is one, is what a second opinion calls instead.
LOADERS = {"canary": _canary, "parakeet": _parakeet, "cohere-nano": _cohere_nano}


def load(model, stage):
    return LOADERS[model.id](model, stage)


def downloaded(model):
    from huggingface_hub import try_to_load_from_cache
    return all(isinstance(try_to_load_from_cache(model.repo, f, revision=model.revision), str) for f in model.files)


def _cache_dir(model):
    from huggingface_hub import constants
    return os.path.join(constants.HF_HUB_CACHE, "models--" + model.repo.replace("/", "--"), "blobs")


def download(model):
    """Fetch the model's files into the Hugging Face cache, without an account's token: none of them needs one."""
    from huggingface_hub import hf_hub_download
    os.makedirs(_cache_dir(model), exist_ok=True)
    free = shutil.disk_usage(_cache_dir(model)).free / GB
    if free < model.download_gb + 2:
        raise RuntimeError(f"not enough disk space: {model.download_gb:g} GB to download, {free:.1f} GB free")
    for name in model.files:
        hf_hub_download(model.repo, name, revision=model.revision, token=False)


def fetched(model):
    """How much of the model is on disk, 0.0 to 1.0, while it downloads."""
    try:
        with os.scandir(_cache_dir(model)) as files:
            got = sum(f.stat().st_blocks * 512 for f in files)
    except OSError:
        return 0.0
    return min(0.99, got / (model.download_gb * 1e9))


def free_gb():
    """Memory macOS could give a new model: free, and in use only as a cache. None if it doesn't say."""
    try:
        out = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=5).stdout
        page = int(re.search(r"page size of (\d+)", out)[1])
        pages = sum(int(re.search(rf"^Pages {k}:\s+(\d+)", out, re.M)[1]) for k in ("free", "inactive", "speculative", "purgeable"))
        return pages * page / GB
    except (OSError, subprocess.SubprocessError, TypeError):
        return None


def release():
    """Give a dropped model's memory back to macOS: both libraries keep freed buffers for reuse."""
    gc.collect()
    mx, torch = sys.modules.get("mlx.core"), sys.modules.get("torch")
    if mx is not None:
        mx.clear_cache()
    if torch is not None and torch.backends.mps.is_available():
        from .transcriber import GPU, autorelease_pool
        with GPU, autorelease_pool():
            torch.mps.empty_cache()


# -- a loaded model

class Engine:
    """One model on its own thread: MLX's only work on the thread that loaded them. The constructor waits until it is
    loaded, and raises what loading raised."""

    def __init__(self, model, load, stage=lambda name: None):
        self.model, self.error = model, None
        self.jobs = queue.Queue()
        self.loaded_gb = self.load_sec = None
        ready = threading.Event()
        self.thread = threading.Thread(target=self._work, args=(load, stage, ready), name=f"speech-{model.id}", daemon=True)
        self.thread.start()
        ready.wait()
        if self.error is not None:
            raise self.error

    def run(self, audio, check=False):
        """What the model heard: {"text", ...}. Raises what it raised."""
        done, box = threading.Event(), {}
        self.jobs.put((audio, check, box, done))
        done.wait()
        if "error" in box:
            raise box["error"]
        return box["heard"]

    def close(self):
        """Finish what is queued, then drop the model and give its memory back."""
        self.jobs.put(None)
        self.thread.join()

    def _work(self, load, stage, ready):
        held = None
        try:
            before, t0 = memory.footprint(), time.monotonic()
            held = load(self.model, stage)
            self.load_sec = time.monotonic() - t0
            after = memory.footprint()
            self.loaded_gb = max(0.0, (after - before) / GB) if before and after else None
        except Exception as e:  # noqa: BLE001 -- handed to the constructor, which raises it
            self.error, held = e, None
            release()
            return
        finally:
            ready.set()
        while (job := self.jobs.get()) is not None:
            audio, check, box, done = job
            try:
                t0 = time.perf_counter()
                heard = (getattr(held, "check", None) or held.transcribe if check else held.transcribe)(audio)
                heard = heard if isinstance(heard, dict) else {"text": heard}
                box["heard"] = {**heard, "ms": (time.perf_counter() - t0) * 1000}
            except Exception as e:  # noqa: BLE001 -- raised in run
                box["error"] = e
            del audio, job
            done.set()
        held = None
        release()


class Speech:
    """The two models as chosen. settings: the "speech" part of the config; save(changes) keeps a choice that worked;
    quiet() -> whether nobody is talking to Dispatch now."""

    def __init__(self, settings=None, save=lambda changes: None, quiet=lambda: True, load=load, downloaded=downloaded,
                 download=download, free_gb=free_gb):
        settings = {**SETTINGS, **(settings or {})}
        self.choice = clean(settings)
        try:
            minutes = clean_minutes(settings["keep_minutes"])
        except ValueError:
            minutes = SETTINGS["keep_minutes"]
        self.audio = KeptAudio(minutes)
        self.save, self.quiet = save, quiet
        self._load, self._downloaded, self._download, self._free_gb = load, downloaded, download, free_gb
        self.lock = threading.Lock()  # held for a transcription by the main model, and to swap it
        self.changing = threading.Lock()  # one change of models at a time
        self.main = None  # the Engine that listens
        self.backup = None  # the backup's Engine, while it is loaded
        self.states = {}  # id -> ("downloading" | "loading" | "failed", why it failed)
        self.measured = {}  # id -> {"gb", "load_sec"}, from the last time it loaded
        self.note = ""  # what went wrong with the last change
        self.requests = queue.Queue()
        self.worker = None
        self.worker_lock = threading.Lock()

    # -- the main model

    def start(self, stage=lambda name: None):
        """Load the main model as voice input starts, raising only when no model at all can be loaded: with the chosen one
        failing, one that is already downloaded listens instead, and the page says so."""
        want = self.choice["main"]
        with self.changing:
            tries = [want] + [m for m in dict.fromkeys((DEFAULT["main"], *MODELS))
                              if m != want and MODELS[m].can_be_main]
            first = None
            for mid in tries:
                if mid != want and not self._downloaded(MODELS[mid]):
                    continue
                try:
                    self.main = self._engine(mid, stage)
                    break
                except Exception as e:  # noqa: BLE001 -- the next one
                    first = first or e
                    log.exception("%s did not load", MODELS[mid].name)
            if self.main is None:
                raise first
            if self.main.model.id != want:
                self.note = f"{MODELS[want].name} did not load ({self._why(first)}). {self.main.model.name} is listening instead."
                log.error("%s", self.note)
        self._fetch_backup()

    def transcribe(self, audio):
        """(the text, the repo of the model that wrote it)"""
        with self.lock:
            if self.main is None:
                raise RuntimeError("no speech model is loaded")
            return self.main.run(audio)["text"], self.main.model.repo

    @property
    def main_model(self):
        main = self.main
        return main.model if main is not None else MODELS[self.choice["main"]]

    def backup_model(self):
        """The model a second opinion comes from, or None: none is chosen, or it is what listens now."""
        backup = self.choice["backup"]
        return None if backup in (NONE, self.main_model.id) else MODELS[backup]

    # -- changing them

    def choose(self, changes):
        """{main?, backup?, keep_minutes?} from the page. Returns at once; a main model that has to load does so on a thread of
        its own. ValueError for what can't be, RuntimeError while there is a change under way."""
        changes = dict(changes)
        minutes = clean_minutes(changes.pop("keep_minutes")) if "keep_minutes" in changes else None
        if changes:
            now = {"main": self.main_model.id, "backup": self.choice["backup"]}
            if now["main"] == now["backup"]:  # it stands in for one that didn't load
                now["backup"] = NONE
            new = change(now, changes)
            if self.main is None or not self.changing.acquire(blocking=False):
                raise RuntimeError("a speech model is still loading: try again in a moment")
            try:
                threading.Thread(target=self._change, args=(now, new), name="speech-change", daemon=True).start()
            except BaseException:
                self.changing.release()
                raise
        if minutes is not None:
            self.audio.set_minutes(minutes)
            self.save({"keep_minutes": minutes})

    def _change(self, now, new):
        """Under changing, which it releases."""
        try:
            self.note = ""
            if new["main"] != now["main"]:
                try:
                    self._switch(MODELS[new["main"]])
                except Exception as e:  # noqa: BLE001 -- the page says it; the old model listens
                    self.states[new["main"]] = ("failed", self._why(e))
                    self.note = f"{MODELS[new['main']].name} could not be used ({self._why(e)}). " + (
                        f"{self.main.model.name} is still listening." if self.main else "No model is listening: restart Dispatch.")
                    log.exception("switching to %s", MODELS[new["main"]].name)
                    return
            self.choice = new
            self.save(new)
            log.info("speech models: %s listens, backup %s", new["main"], new["backup"] or "none")
        finally:
            self.changing.release()
        if new["backup"] and new["backup"] != now["backup"]:
            self._fetch_backup()

    def _switch(self, model):
        if not self._downloaded(model):
            self._fetch(model)
        self._wait_quiet(SWITCH_QUIET_SEC)
        if self.backup is not None and not self._room(model):
            self.requests.put(None)
            for _ in range(200):
                if self.backup is None:
                    break
                time.sleep(0.05)
        if self._room(model):
            engine = self._engine(model.id)
            self._wait_quiet(SWITCH_QUIET_SEC)
            with self.lock:
                old, self.main = self.main, engine
            old.close()
            return
        log.warning("not enough free memory to load %s beside %s: it goes first", model.name, self.main.model.name)
        if not self._wait_quiet(TIGHT_QUIET_SEC):
            raise RuntimeError("there isn't the memory for both models, and somebody was talking all the time")
        with self.lock:  # what is said meanwhile waits in the microphone's queue
            old, self.main = self.main, None
            old.close()
            try:
                self.main = self._engine(model.id)
            except Exception:
                self.main = self._engine(old.model.id)
                raise

    def _engine(self, mid, stage=None):
        """Load a model (downloading it first if it isn't there), with its state on the page."""
        model = MODELS[mid]
        if not self._downloaded(model):
            if stage:
                stage("download")
            self._fetch(model)
        self.states[mid] = ("loading", "")
        try:
            engine = Engine(model, self._load, stage or (lambda name: None))
        except Exception as e:
            self.states[mid] = ("failed", self._why(e))
            raise
        self.states.pop(mid, None)
        self.measured[mid] = {"gb": engine.loaded_gb, "load_sec": engine.load_sec}
        log.info("%s loaded in %.1f s%s", model.name, engine.load_sec,
                 "" if engine.loaded_gb is None else f", {engine.loaded_gb:.1f} GB")
        return engine

    def _fetch(self, model):
        self.states[model.id] = ("downloading", "")
        log.info("downloading %s (%g GB)", model.name, model.download_gb)
        try:
            self._download(model)
        except Exception as e:
            self.states[model.id] = ("failed", f"download: {self._why(e)}")
            raise
        self.states.pop(model.id, None)

    def _fetch_backup(self):
        """Download the chosen backup now, if it isn't there, so that an agent's request doesn't wait for that."""
        model = self.backup_model()
        if model is None or self._downloaded(model) or self.states.get(model.id, ("",))[0] == "downloading":
            return

        def run():
            try:
                self._fetch(model)
            except Exception:  # noqa: BLE001 -- its state says so; the next request tries again
                log.exception("downloading %s", model.name)
        self.states[model.id] = ("downloading", "")
        threading.Thread(target=run, name="speech-download", daemon=True).start()

    def _room(self, model):
        free = self._free_gb()
        return free is None or free >= model.memory_gb + SPARE_GB

    def _wait_quiet(self, limit):
        until = time.monotonic() + limit
        while not self.quiet():
            if time.monotonic() >= until:
                return False
            time.sleep(0.05)
        return True

    @staticmethod
    def _why(e):
        return (str(e).strip().splitlines() or [type(e).__name__])[0][:200] or type(e).__name__

    # -- the backup, when an agent asks

    def second(self, hid):
        """The backup's own hearing of a prompt's audio: (the model, [(phrase id, {"text", ...})]). Waits its turn, for a first
        request to load the model, and for quiet. Raises RuntimeError with why there is none."""
        model = self.backup_model()
        if model is None:
            raise RuntimeError("no backup speech model is chosen (Voice input, Speech recognition)")
        self.audio.get(hid)  # says at once when there is none
        if self.states.get(model.id, ("",))[0] == "downloading":
            raise RuntimeError(f"{model.name} is still downloading: try again in a few minutes")
        box, done = {}, threading.Event()
        with self.worker_lock:
            if self.worker is None:
                self.worker = threading.Thread(target=self._backup_work, name="speech-backup", daemon=True)
                self.worker.start()
        self.requests.put((hid, model, box, done))
        if not done.wait(REQUEST_SEC):
            box["late"] = True
            raise RuntimeError(f"{model.name} took over {REQUEST_SEC} s: try again")
        if "error" in box:
            raise RuntimeError(self._why(box["error"])) from box["error"]
        return model, box["heard"]

    def _backup_work(self):
        while True:
            try:
                request = self.requests.get(timeout=BACKUP_IDLE_SEC if self.backup else None)
            except queue.Empty:
                self._drop_backup("no request for a while")
                continue
            if request is None:  # a new main model needs the memory
                if self.backup is not None:
                    self._drop_backup("its memory is needed")
                continue
            hid, model, box, done = request
            try:
                if not box.get("late"):
                    box["heard"] = self._hear_again(hid, model)
            except Exception as e:  # noqa: BLE001 -- raised in second
                log.warning("no second opinion on %s: %s", hid, self._why(e))
                box["error"] = e
            done.set()

    def _hear_again(self, hid, model):
        until = time.monotonic() + QUIET_SEC
        if self.backup is not None and self.backup.model is not model:
            self._drop_backup("another backup was chosen")
        self._wait_quiet(until - time.monotonic())
        if self.backup is None:
            if not self._room(model):
                raise RuntimeError(f"not enough free memory for {model.name}")
            self.backup = self._engine(model.id)
        out = []
        for phrase, audio in self.audio.get(hid):  # (it may have gone while this waited)
            self._wait_quiet(until - time.monotonic())
            out.append((phrase, self.backup.run(audio, check=True)))
        return out

    def _drop_backup(self, why):
        backup, self.backup = self.backup, None
        backup.close()
        log.info("%s unloaded: %s", backup.model.name, why)

    # -- for the page

    def info(self):
        main, backup = self.main_model, self.backup_model()
        rows = [self._row(m, main, backup) for m in MODELS.values()]
        return {"models": rows, "main": main.id, "backup": backup.id if backup else NONE, "wanted": dict(self.choice),
                "main_name": main.name, "changing": self.changing.locked(), "note": self.note,
                "keep_minutes": self.audio.minutes, "keep_choices": KEEP_MINUTES, "kept": self.audio.usage(),
                "cautions": cautions(main.id, backup.id if backup else NONE, self.audio.minutes)}

    def _row(self, m, main, backup):
        state, why = self.states.get(m.id, ("", ""))
        loaded = (self.main is not None and self.main.model is m) or (self.backup is not None and self.backup.model is m)
        if loaded:
            state = "ready"
        elif not state:
            state = "downloaded" if self._downloaded(m) else "not downloaded"
        seen = self.measured.get(m.id) or {}
        return {"id": m.id, "name": m.name, "about": m.about, "license": m.license, "download_gb": m.download_gb,
                "role": "main" if m is main else "backup" if m is backup else "", "state": state, "why": why,
                "progress": round(fetched(m), 2) if state == "downloading" else None,
                "memory_gb": round(seen["gb"], 1) if loaded and seen.get("gb") else m.memory_gb, "measured": bool(loaded and seen.get("gb")),
                "load_sec": round(seen["load_sec"], 1) if seen.get("load_sec") is not None else None,
                "can": {"main": m.can_be_main, "partials": m.partials, "finals": m.finals, "hints": m.hints,
                        "timestamps": m.timestamps, "confidence": m.confidence}}
