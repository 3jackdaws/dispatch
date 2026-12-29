"""The speech recognition models Dispatch can use, what each can do, and the choice of two of them:

  main     the only one that listens: wake phrases, partials and the final text
  backup   "" for none. Runs only when an agent asks for a second opinion on a prompt (`dispatch heard <id> --second`)

This is the list, the names and the rules, and the routes the page uses. voice/speech.py downloads, loads, runs and switches
them. To add one: an entry in MODELS, and a loader in voice/speech.py's LOADERS. Stdlib only, so tests/, the transcripts and
bin/dispatch can import it.
"""
from dataclasses import dataclass

NONE = ""  # no second opinion


@dataclass(frozen=True)
class Model:
    id: str
    name: str  # in full, for the pickers
    short: str  # beside its text
    repo: str  # on Hugging Face; also what a transcript's record says wrote it
    about: str
    license: str
    download_gb: float
    memory_gb: float  # about what it takes once loaded; the page shows what was measured when it was
    files: tuple = ("config.json", "model.safetensors")  # it is downloaded once these are there
    revision: str = None  # the version of the repo, or None for the latest
    # What it can do. None of them streams: a partial is the audio so far, transcribed again.
    partials: bool = True  # quick enough for that, several times a second
    finals: bool = True  # finished phrases of up to 30 s
    hints: str = ""  # how it could be given vocabulary, or "" when it can't; Dispatch gives none
    timestamps: bool = False  # when each word was said
    confidence: bool = False  # how sure it is of each word
    prompt_echo: bool = False  # answers a click or a breath with a word of its own prompt (pipeline.not_an_echo)

    @property
    def can_be_main(self):
        return self.partials and self.finals


MODELS = {m.id: m for m in (
    Model("canary", "NVIDIA Canary-Qwen 2.5B", "Canary", "nvidia/canary-qwen-2.5b",
          "A language model that listens. It can write fluent words for noise.", "CC-BY-4.0", 5.1, 6.0,
          hints="in its prompt", prompt_echo=True),
    Model("parakeet", "NVIDIA Parakeet TDT 0.6B v2", "Parakeet", "mlx-community/parakeet-tdt-0.6b-v2",
          "Writes only what it hears, and says how sure it is of each word.", "CC-BY-4.0", 2.5, 2.5,
          timestamps=True, confidence=True),
    Model("cohere-nano", "Cohere Transcribe 2 Nano", "Cohere Nano", "CohereLabs/cohere-transcribe-2.0-nano",
          "Small. Writes nothing for silence, and says how sure it is of each word. Takes no vocabulary.", "Apache 2.0", 0.92, 2.6,
          files=("config.json", "generation_config.json", "processor_config.json", "chat_template.jinja", "tokenizer.json",
                 "tokenizer_config.json", "special_tokens_map.json", "alignment_tokenizer/tokenizer.json",
                 "alignment_tokenizer/tokenizer_config.json", "model.safetensors"),
          revision="d99838e261282b5198596c33d7a106ca66230ff0", timestamps=True, confidence=True),
)}
DEFAULT = {"main": "canary", "backup": "parakeet"}
KEEP_MINUTES = (0, 5, 15, 30, 60)  # how long a prompt's audio may be kept for a second opinion (voice/kept_audio.py); 0: not at all
SETTINGS = {**DEFAULT, "keep_minutes": 15}
STUDIED = ("canary", "parakeet")  # what the agreement's numbers were studied with (check.py)
BY_REPO = {m.repo: m for m in MODELS.values()}


def clean(choice):
    """The settings' choice as one that can be used: an unknown model, or one that can't do the job, becomes the default,
    and the main model is never its own backup (it would agree with itself)."""
    choice = choice if isinstance(choice, dict) else {}
    main, backup = choice.get("main"), choice.get("backup", DEFAULT["backup"])
    if main not in MODELS or not MODELS[main].can_be_main:
        main = DEFAULT["main"]
    if backup not in MODELS and backup != NONE:
        backup = DEFAULT["backup"]
    return {"main": main, "backup": NONE if backup == main else backup}


def clean_minutes(minutes):
    if isinstance(minutes, bool) or minutes not in KEEP_MINUTES:
        raise ValueError(f"audio is kept for {', '.join(map(str, KEEP_MINUTES[1:]))} minutes, or 0 for not at all")
    return minutes


def change(now, changes):
    """The choice after a change from the page, {main?, backup?}. Choosing the backup as the main model swaps the two,
    unless the change says otherwise. ValueError with why for one that can't be."""
    new = {**now, **{k: NONE if v is None and k == "backup" else v for k, v in changes.items()}}
    for role, mid in new.items():
        if not isinstance(mid, str) or mid not in MODELS and not (role == "backup" and mid == NONE):
            raise ValueError(f"no speech model {mid!r}")
    if not MODELS[new["main"]].can_be_main:
        raise ValueError(f"{MODELS[new['main']].name} can't be the main model")
    if new["main"] == new["backup"]:
        if "backup" in changes:
            raise ValueError("the backup must be another model than the main one: it would always agree with itself")
        new["backup"] = now["main"]
    return new


def cautions(main, backup, minutes):
    """What is weaker or untested with this choice, in words for the page."""
    out = []
    if main != DEFAULT["main"]:
        out.append(f"The check marks on odd wake phrases, and the Haiku check, were tried with {MODELS[DEFAULT['main']].short}'s "
                   f"text only. They are untested with {MODELS[main].short}.")
    if backup == NONE:
        out.append("No backup: an agent can't ask for a second opinion.")
    elif not minutes:
        out.append("No audio is kept, so an agent can't ask for a second opinion.")
    elif {main, backup} != set(STUDIED):
        out.append("The agreement in a second opinion was only studied with Canary and Parakeet. With this pair, go by the two "
                   "texts rather than the number.")
    return out


def short(repo, role="main"):
    """The short name of the model a record was written by. A record from before it was kept is the pair there was then."""
    if not repo:
        return MODELS[DEFAULT[role]].short
    return BY_REPO[repo].short if repo in BY_REPO else str(repo).rsplit("/", 1)[-1]


def names(parts):
    """{"main", "second"}: who wrote these records (transcripts.py), more than one when the models were switched
    between them. second is None when no second model heard any."""
    def join(found):
        return ", ".join(dict.fromkeys(found))
    checks = [p["check"] for p in parts if "text" in (p.get("check") or {})]
    return {"main": join(short(p.get("model")) for p in parts if p.get("text")) or short(None),
            "second": join(short(c.get("model"), "backup") for c in checks) or None}


def add_routes(app, svc):
    """The routes, for web.py."""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    from .web import local_page

    @app.get("/v1/speech-models")
    def speech_models():
        return svc.speech.info()

    @app.post("/v1/speech-models")
    async def choose(request: Request):
        """Change {main?, backup?, keep_minutes?}: ids of MODELS, backup "" for none. Answers at once; the state is in GET
        (and /status) while a model downloads and loads. 409 while voice input loads or another change is under way."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not body or set(body) - set(SETTINGS):
            return JSONResponse({"error": "expected {main?, backup?, keep_minutes?}"}, status_code=400)
        try:
            svc.speech.choose(body)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        except RuntimeError as e:
            return JSONResponse({"error": str(e)}, status_code=409)
        return svc.speech.info()

    @app.post("/v1/transcripts/heard/{hid}/second")
    def second_opinion(hid: str, request: Request):
        """Have the backup model transcribe the audio of the prompt with this heard id (`dispatch heard <id> --second`), and
        keep its text on the records. Waits for it, a first one loading the model. Only from this Mac, and the companion site
        doesn't pass it on. 404: no such prompt; 409 with why: no audio, no backup, or it failed."""
        if not local_page(request):
            return JSONResponse({"error": "only on this Mac"}, status_code=403)
        try:
            return svc.second_opinion(hid)
        except LookupError as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        except RuntimeError as e:
            return JSONResponse({"error": str(e)}, status_code=409)
