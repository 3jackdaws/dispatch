"""The HTTP API on 127.0.0.1:8881, and the HUD's page. The speech routes are what `speak` uses. The app's own pages are
the companion site's (notes_viewer/, port 8890): "/" sends this Mac's browser there."""
import asyncio
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

import numpy as np
from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

from . import (agent_list, endpoints, hold_key, judge, log as logmod, places, schedule, speech_models, status as status_checks, supervisor,
               watchdog as wdog)
from .tts import Job, SR, blend
from .audio import OutputUnavailable
from .service import SYSTEM_SOUNDS, VOICE_EVENTS, launch_terminals
from .voice import claude_info, wake_pattern
from .voice.launch import in_home

STATIC = Path(__file__).with_name("static")
# the voice events a phone's page shows (its own state and web events come on the "web" channel, see browser.py)
PAGE_VOICE_EVENTS = {"transcript", "submitted", "auto-submit", "hold", "refused", "error"}


def _for_page(ev, eid):
    """Whether a bus event is for a phone's page: a web event of this endpoint, or a voice event of it that the page shows."""
    if ev.get("endpoint") != eid:
        return False
    return ev.get("channel") == "web" or (ev.get("channel") == "voice" and ev.get("event") in PAGE_VOICE_EVENTS)


def _sse_line(ev):
    return f"data: {json.dumps(ev)}\n\n"


ACTIONS_OK = ("type", "claude:", "agent:")
TELL_MAX = 8000  # characters of a follow-up typed to a worker
PRIVACY = {"microphone": "Privacy_Microphone", "accessibility": "Privacy_Accessibility", "input": "Privacy_ListenEvent"}
NOTES_TOKEN = places.token_file()  # the companion site's token
NOTES_LOCAL = os.environ.get("NOTES_VIEWER_LOCAL", "http://127.0.0.1:8890")  # the companion site on this Mac: the app's pages
LOOPBACK = ("127.0.0.1", "::1", "localhost")


def local_page(request):
    """Whether a request comes from this Mac's own browser: from loopback, and addressed to a loopback name, so a web
    page that points its own host name at 127.0.0.1 (DNS rebinding) is refused even though the browser lets it read."""
    host = (request.headers.get("host") or "").strip()
    host = host[1:host.index("]")] if host.startswith("[") and "]" in host else host.split(":")[0]
    return bool(request.client) and request.client.host in LOOPBACK and host in LOOPBACK


def no_foreign_page(request: Request):
    """Refuses what a website open in a browser on this Mac sends here. A browser puts a page's address in Origin with every
    POST, and sends one with plain-text JSON to another site without asking first; the service has no login, and its
    settings say what a wake phrase runs. speak, the companion site and the menu bar send no Origin, and the HUD's page is this
    server's own."""
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).hostname not in LOOPBACK:
        raise HTTPException(403, "not from a web page")


def action_error(action, cfg=None):
    """Why a wake phrase's action can't be used, or None if it can: "type", "home" or "ask", or agent:/claude: with a folder
    that exists (in the home folder, ~ or relative to it), or with an agent of cfg, the settings ("agent:@sonnet", agent_list.py). Used for
    the global phrases and an endpoint's own."""
    if action in ("type", "home", "ask"):
        return None
    if not action.lower().startswith(ACTIONS_OK):
        return f"unknown action {action!r}"
    what = agent_list.parse(action)[1]
    if what.startswith("@"):
        if cfg and agent_list.find(cfg, action):
            return None
        return "there is no agent yet: add one in Settings, Agents" if what == "@" else f"there is no agent {what}: choose one from Settings, Agents"
    if not os.path.isdir(in_home(action.split(":", 1)[1])):
        return f"no directory {action.split(':', 1)[1].strip() or '~'}"
    return None


def check_voice(voice, cfg=None):
    """Voice settings from the web UI (or another client) -> (the ones to save, errors). Only the keys given. cfg: the settings there are."""
    out, errors = {}, []
    for key in ("enabled", "wake", "stop_on_wake"):
        if key in voice:
            out[key] = bool(voice[key])
    if "wake_phrases" in voice:
        phrases = []
        for w in voice["wake_phrases"] or []:
            phrase = " ".join(str(w.get("phrase", "")).split())
            action = str(w.get("action", "type")).strip() or "type"
            if not phrase:
                continue
            if action.lower() in ("type", "home", "ask"):
                action = action.lower()
            elif (error := action_error(action, cfg)):
                errors.append(f"wake phrase '{phrase}': {error}")
            if (error := wake_pattern.problem(phrase)):
                errors.append(f"wake phrase '{phrase}': {error}")
            if phrase.lower() in (p["phrase"].lower() for p in phrases):
                errors.append(f"wake phrase '{phrase}' is there twice")
            phrases.append({"phrase": phrase, "action": action})
        out["wake_phrases"] = phrases
    if "submit_word" in voice:
        word = " ".join(str(voice["submit_word"] or "").split())
        if not word:
            errors.append("the submit word can't be empty")
        out["submit_word"] = word
    if "auto_submit" in voice:
        auto = str(voice["auto_submit"]).strip().lower()
        try:
            if auto not in ("off", "smart"):
                auto = f"{min(60.0, max(1.5, float(auto))):g}"
            out["auto_submit"] = auto
        except ValueError:
            errors.append("auto-submit is off, smart or a number of seconds")
    if "agent_window" in voice:
        try:
            out["agent_window"] = max(1.0, float(voice["agent_window"]))
        except (TypeError, ValueError):
            errors.append("keeps context for: a number of minutes")
    if "submit_sound" in voice:
        sound = str(voice["submit_sound"] or "none")
        if sound != "none" and sound not in SYSTEM_SOUNDS:
            errors.append(f"no sound {sound!r}")
        out["submit_sound"] = sound
    if "home_mode" in voice:
        mode = str(voice["home_mode"] or "").strip().lower()
        if mode not in ("agent", "assist"):
            errors.append("home control is the Claude agent or Home Assistant Assist")
        out["home_mode"] = mode
    for key in ("speaker_check", "speaker_wake", "false_wake_rules"):
        if key in voice:
            out[key] = bool(voice[key])
    if "haiku_check" in voice:
        mode = str(voice["haiku_check"] or "").strip().lower()
        if mode not in judge.MODES:
            errors.append("the Haiku check is off, log or drop")
        out["haiku_check"] = mode
    for key, top, what in (("speaker_threshold", 0.9, "voice match"), ("speaker_wake_threshold", 0.95, "wake word match")):
        if key in voice:
            try:
                out[key] = round(min(top, max(0.0, float(voice[key]))), 2)
            except (TypeError, ValueError):
                errors.append(f"the {what} threshold is a number from 0 to {top}")
    if "terminal" in voice:
        terminal = voice["terminal"] or None
        if terminal is not None and terminal not in launch_terminals():
            errors.append(f"can't open Claude Code in {terminal}")
        out["terminal"] = terminal
    return out, errors


# -- the Agent panel's workers and sub-agents (GET /v1/workers, /v1/workers/{id}, POST /v1/workers/{id}/tell,
# GET /v1/subagents/{id}/messages)

def _subagent_transcript(svc, directory, rid):
    """A sub-agent's own transcript: the file Claude Code writes for each run in the session's subagents folder (the
    service follows that session, see Subagents). Its lines are the session's format, marked as a side chain, so they
    are read as if they weren't. LookupError if the run isn't there (finished and dropped, or not started yet)."""
    from . import work
    from .voice import agent
    d = next((k for k in svc.subagents if work.same_dir(k, directory)), None)
    sub = svc.subagents.get(d) if d else None
    run = sub.runs.get(rid) if sub else None
    if not run or not run.get("agent") or not sub.file:
        raise LookupError(f"no transcript for sub-agent {rid}")
    path = os.path.join(sub.file[:-len(".jsonl")], "subagents", f"agent-{run['agent']}.jsonl")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise LookupError(f"no transcript for sub-agent {rid}: {e}") from e
    out, calls = [], {}
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out += agent.messages({**entry, "isSidechain": False}, calls)
    return {"status": run["status"], "description": run.get("description"), "messages": out[-agent.MAX_MESSAGES:]}


def replay(svc, lists=False):
    """What a new event stream starts with: the settings and the voice state, and with lists every agent's sub-agents
    and workers, so a page opened later (the HUD in particular) has them before they next change."""
    out = [{"channel": "voice", **svc.settings_event()}] + \
        [{"channel": "voice", **svc.bus.last[k]} for k in ("voice", "transcript") if k in svc.bus.last]
    if lists:
        kept = (getattr(svc, "subagent_events", {}), getattr(svc, "worker_events", {}), getattr(svc, "ask_events", {}))
        out += [{"channel": "voice", **ev} for evs in kept for ev in list(evs.values())]
    return out


def restart_notes(ask=supervisor.ask, delay=0.5):
    """Have the app restart the companion site, a moment from now: the request for it came through the companion site."""
    def run():
        try:
            error = ask("restart", supervisor.NOTES).get("error")
        except OSError as e:
            error = e
        if error:
            logmod.get("service").warning("the companion site was not restarted: %s", error)
    timer = threading.Timer(delay, run)
    timer.daemon = True
    timer.start()


def create_app(svc):
    app = FastAPI(title="dispatch", docs_url=None, redoc_url=None, openapi_url=None,
                  dependencies=[Depends(no_foreign_page)])

    async def _tts_ready():
        """None once the Kokoro model is loaded; otherwise the 503 response to send (it failed to load)."""
        await asyncio.get_running_loop().run_in_executor(None, svc.tts.settled.wait)
        if svc.tts.load_error is not None:
            return JSONResponse({"error": f"Kokoro failed to load: {svc.tts.load_error}"}, status_code=503)
        return None

    def _sse(entry, q, first, only_voice):
        async def gen():
            try:
                for ev in first:
                    yield _sse_line(ev)
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), 15)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    if only_voice and ev.get("event") not in VOICE_EVENTS:
                        continue
                    yield _sse_line(ev)
            finally:
                svc.bus.unsubscribe(entry)
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # -- UI and status

    @app.get("/")
    @app.get("/ui")
    def ui(request: Request):
        """The app's pages are the companion site's: this Mac's browser goes there, with the token so it is let in (the
        token stays on this Mac, as /v1/phone-setup's link does); anything else without it."""
        token = ""
        if local_page(request):
            try:
                token = NOTES_TOKEN.read_text().strip()
            except OSError:
                pass
        url = NOTES_LOCAL.rstrip("/") + "/" + (f"?token={quote(token)}" if token else "")
        return RedirectResponse(url, status_code=307, headers={"Cache-Control": "no-store"})

    @app.get("/hud", response_class=HTMLResponse)
    def hud():
        return HTMLResponse((STATIC / "hud.html").read_text(encoding="utf-8"))

    @app.get("/static/{name}")
    def static(name: str):
        path = STATIC / name
        if not re.fullmatch(r"[\w-]+\.(js|css)", name) or not path.is_file():
            return JSONResponse({"error": "not found"}, status_code=404)
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.get("/v1/phone-setup")
    def phone_setup(request: Request):
        """The companion site's link with its token, for the QR code in Settings, Companion and phone, that the Android app
        scans to set itself up. Only for a page on this Mac (local_page): the companion site relays it to a request from the Mac itself only
        (notes_viewer/desk.py), never through the tunnel."""
        if not local_page(request):
            return JSONResponse({"error": "only from this Mac"}, status_code=403)
        try:
            site = places.site(svc.config.get())
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        if not site:
            return JSONResponse({"error": places.UNSET}, status_code=404)
        try:
            token = NOTES_TOKEN.read_text().strip()
        except OSError:
            token = ""
        if not token:
            return JSONResponse({"error": "the companion site has no token yet (start it once)"}, status_code=404)
        return JSONResponse({"link": f"{site}/?token={token}"}, headers={"Cache-Control": "no-store"})

    @app.get("/health")
    def health():
        return svc.health()

    @app.get("/status")
    def status():
        return svc.status()

    @app.get("/v1/status")
    def service_status():
        """The Status tab: every Dispatch service's checks, each ok, warn or down with one line (status.py). Cached for a few
        seconds, and each check has a short timeout, so this answers quickly even when one of them is slow."""
        return status_checks.collect(svc)

    @app.get("/v1/log")
    def log_tail(lines: int = 200):
        return {"lines": logmod.tail(max(1, min(lines, 400)))}

    @app.get("/v1/watchdog")
    def watchdog_record(limit: int = 200):
        """The Activity tab's watchdog part (watchdog.py): its last check (each job's state), its events oldest first, and
        each job's restarts in the last day. The watchdog writes these files itself, so they are there after the service
        has been hung or restarted; the page is served by the service, so it shows them once the service answers."""
        now = time.time()
        events = wdog.read_events()
        return {"now": now, "state": wdog.read_state(), "events": events[-max(1, min(limit, 500)):],
                "restarts": wdog.restart_counts(events, now)}

    @app.get("/v1/audio/level")
    def level(endpoint: str | None = None):
        ep = _endpoint_ref(endpoint)
        if ep is None:
            return JSONResponse({"error": f"no endpoint {endpoint!r}"}, status_code=404)
        svc.audio.request_level(ep["id"], 3.0)  # the mic test keeps the input open while the UI polls this
        lv = svc.audio.mic(ep["id"]).level
        return {"rms": round(lv["rms"], 4), "peak": round(lv["peak"], 4)}

    @app.get("/v1/audio/levels")
    def levels():
        return {"levels": svc.audio.levels()}  # the Voice page's level bars: never opens a microphone, unlike the above

    @app.post("/v1/audio/restart")
    def audio_restart():
        svc.audio.restart()
        return {"ok": True}

    @app.post("/v1/service/restart")
    async def service_restart():
        loop = asyncio.get_running_loop()
        loop.call_later(0.5, lambda: os._exit(75))  # the app starts it again (supervisor.RESTART_EXIT)
        return {"ok": True, "restarting": True}

    if os.environ.get("DISPATCH_DEBUG") == "1":  # off in the app: a test instance only
        @app.post("/v1/debug/event")
        async def debug_event(request: Request):
            """Publish a fake event on the bus, e.g. the voice events of a dictation, so the HUD can be tested without
            speaking. Body: {"channel": "voice", "event": ..., ...} (voice events go through the voice pipeline's path)."""
            ev = await request.json()
            channel = ev.pop("channel", "voice")
            svc._emit_audio(channel, ev)
            return {"ok": True}

    # -- settings

    @app.post("/v1/config")
    async def config(request: Request):
        body = await request.json()
        # not an address as it was typed: a pasted link can hold the token (what is saved is logged below)
        logmod.get("service").info("config request from %s UA=%r body=%s", request.client,
                                   request.headers.get("user-agent"), json.dumps({k: v if k not in ("notes", "home") else "..." for k, v in body.items()}))
        changes, errors = {}, []
        if "tts" in body:
            t = body["tts"] or {}
            tts = {}
            if "voice" in t:
                voice = str(t["voice"]).strip()
                if svc.tts.ready.is_set() and any(v not in svc.tts.voices for v in blend(voice).split(",")):
                    errors.append(f"unknown voice {voice!r}")
                tts["voice"] = voice
            if "speed" in t:
                try:
                    speed = float(t["speed"])
                    if not 0.25 <= speed <= 4.0:
                        raise ValueError
                    tts["speed"] = speed
                except (TypeError, ValueError):
                    errors.append("speed must be between 0.25 and 4")
            changes["tts"] = tts
        if "hud" in body:
            h = body["hud"] or {}
            hud = {}
            if "enabled" in h:
                hud["enabled"] = bool(h["enabled"])
            if "height" in h:
                try:
                    hud["height"] = min(100, max(20, int(h["height"])))
                except (TypeError, ValueError):
                    errors.append("HUD height: a % of the screen")
            changes["hud"] = hud
        for group, key, clean in (("notes", "folder", places.clean_folder), ("notes", "site", places.clean_site),
                                  ("notes", "site_on", places.clean_on),
                                  ("notes", "agent_files_everywhere", places.clean_agent_files),
                                  ("home", "url", places.clean_home)):
            if key in (body.get(group) or {}):
                try:
                    changes.setdefault(group, {})[key] = clean(body[group][key])
                except ValueError as e:
                    errors.append(str(e))
        if "speaking_muted" in body and not isinstance(body["speaking_muted"], bool):
            errors.append("speaking_muted is true or false")
        if errors:
            return JSONResponse({"errors": errors}, status_code=400)
        before = svc.config.get().get("notes") or {}
        restarts = any(k in (changes.get("notes") or {}) and changes["notes"][k] != before.get(k) for k in ("folder", "site_on"))
        if changes:
            svc.config.update(changes)
            svc.audio.poke()
            logmod.get("service").info("settings changed: %s", json.dumps(changes))
        if "speaking_muted" in body:
            svc.set_speaking_muted(body["speaking_muted"])
        if "muted" in body:
            svc.set_mute(bool(body["muted"]))
        elif changes:
            svc.settings_changed()
        if restarts:  # it reads its folder, and where it listens, when it starts
            restart_notes()
        return {"ok": True, "config": svc.config.get(), "notes_restarts": restarts}

    @app.post("/v1/notes/restart")
    def notes_restart():
        restart_notes()
        return {"ok": True, "restarting": True}

    # -- audio endpoints: a microphone and a speaker each, with what they may do (endpoints.py)

    def _endpoint_errors(changes, eid, perms, wake, talk=None):
        """Checks that need the settings: a name no other endpoint has; the wake phrases in the change exist and have
        actions that work; and, when the phrases or permissions change, every phrase the endpoint listens to (wake, as it
        will be) goes to a target its permissions (perms, as they will be) allow. talk (a web endpoint's talk action, as it
        will be) has to work and be allowed by perms too."""
        cfg, errors = svc.config.get(), []
        name = changes.get("name")
        if name and any(e["id"] != eid and e["name"].lower() == name.lower() for e in cfg["endpoints"]):
            errors.append(f"another endpoint is called {name!r}")
        phrases = cfg["voice"]["wake_phrases"]
        if changes.get("agent"):
            if agent_list.parse(changes["agent"])[0] != "agent":
                errors.append("an endpoint's agent is one of those in Settings, Agents")
            elif (error := action_error(changes["agent"], cfg)):
                errors.append(f"the endpoint's agent: {error}")
        known = {w["phrase"].lower() for w in phrases}
        for w in changes.get("wake_phrases") or []:
            if w["phrase"].lower() not in known:
                errors.append(f"no wake phrase {w['phrase']!r}")
            elif w["action"] and (error := action_error(w["action"], cfg)):
                errors.append(f"wake phrase {w['phrase']!r}: {error}")
        if "wake_phrases" in changes or "permissions" in changes:
            errors += endpoints.target_errors(wake, phrases, perms)
        if talk:
            if (error := action_error(talk, cfg)):
                errors.append(f"talk action {talk!r}: {error}")
            ok, cap = endpoints.allowed(perms, talk)
            if not ok:
                errors.append(f"talk action {talk!r} needs the {cap or 'an unknown'} permission, which is off")
        return errors

    NO_ECHO_CANCEL = "a browser endpoint has no echo cancellation here: its browser does that itself"

    def _endpoints_saved(eps, what):
        svc.config.update({"endpoints": eps})
        svc.audio.poke()
        svc.endpoints_changed()
        logmod.get("service").info("%s", what)
        return {"ok": True, "endpoints": svc.config.get()["endpoints"]}

    def _endpoint_ref(ref):
        """The endpoint a request names (its id or name), or the first one when ref is empty; None if there is none."""
        eps = svc.config.get()["endpoints"]
        if not ref:
            return eps[0] if eps else None
        return next((e for e in eps if ref in (e["id"], e["name"])), None)

    def _speaker(body):
        """(the output device a speech request plays on, error response). The endpoint it names, else the one that last
        sent an agent a prompt (Service.reply_output), else the first one's (None: the default)."""
        if not body.get("endpoint"):
            return svc.reply_output(), None
        ep = _endpoint_ref(str(body["endpoint"]))
        if ep is None:
            return None, JSONResponse({"error": f"no endpoint {body['endpoint']!r}"}, status_code=400)
        return ep["output"], None

    @app.get("/v1/endpoints")
    def list_endpoints():
        return {"endpoints": svc.status()["endpoints"], "capabilities": endpoints.CAPABILITIES,
                "presets": endpoints.PRESETS}

    @app.post("/v1/endpoints")
    async def create_endpoint(request: Request):
        body = await request.json()
        if "preset" not in body and "permissions" not in body:
            body = {**body, "preset": "public"}  # a new endpoint may do the least until it's given more
        changes, errors = endpoints.clean({"input": "System default", "output": "System default", **body})
        if "name" not in changes:
            errors.append("the endpoint needs a name")
        kind, talk = changes.get("kind", "local"), changes.get("talk_action")
        if talk and kind != "web":
            errors.append("only a browser endpoint has a talk action")
        if kind == "web" and changes.get("echo_cancel"):
            errors.append(NO_ECHO_CANCEL)
        perms = {**endpoints.PRESETS["public"], **changes.get("permissions", {})}
        errors += _endpoint_errors(changes, None, perms, changes.get("wake_phrases"), talk)
        if errors:
            return JSONResponse({"errors": errors}, status_code=400)
        eps = svc.config.get()["endpoints"]
        taken, eid, n = {e["id"] for e in eps}, endpoints.slug(changes["name"]), 2
        base = eid
        while eid in taken:
            eid, n = f"{base}-{n}", n + 1
        ep = endpoints.normalise({"id": eid, "kind": kind, "enabled": changes.get("enabled", True),
                                  "name": changes["name"], "input": changes["input"], "output": changes["output"],
                                  "echo_cancel": changes.get("echo_cancel", False), "agent": changes.get("agent"),
                                  "permissions": perms, "talk_action": talk, "wake_phrases": changes.get("wake_phrases")})
        return JSONResponse(_endpoints_saved([*eps, ep], f"endpoint added: {ep['name']} {json.dumps(ep)}"),
                            status_code=201)

    @app.post("/v1/endpoints/{eid}")
    async def update_endpoint(eid: str, request: Request):
        cur = svc.endpoint(eid)
        if cur is None:
            return JSONResponse({"errors": [f"no endpoint {eid!r}"]}, status_code=404)
        changes, errors = endpoints.clean(await request.json())
        web = endpoints.is_web(cur)
        if "kind" in changes and changes["kind"] != cur["kind"]:
            errors.append("an endpoint's kind can't be changed")
        if web and ("input" in changes or "output" in changes):
            errors.append("a browser endpoint has no device on this Mac: its microphone and speaker are its page")
        if "talk_action" in changes and not web:
            errors.append("only a browser endpoint has a talk action")
        if web and changes.get("echo_cancel"):
            errors.append(NO_ECHO_CANCEL)
        perms = {**cur["permissions"], **changes.get("permissions", {})}
        talk = changes.get("talk_action", cur.get("talk_action")) if web else None
        errors += _endpoint_errors(changes, eid, perms, changes.get("wake_phrases", cur["wake_phrases"]), talk)
        if errors:
            return JSONResponse({"errors": errors}, status_code=400)
        new = endpoints.normalise({**cur, **{k: v for k, v in changes.items() if k != "permissions"}, "permissions": perms})
        eps = [new if e["id"] == eid else e for e in svc.config.get()["endpoints"]]
        return _endpoints_saved(eps, f"endpoint changed: {cur['name']} {json.dumps(changes)}")

    @app.delete("/v1/endpoints/{eid}")
    def delete_endpoint(eid: str):
        eps = svc.config.get()["endpoints"]
        if not any(e["id"] == eid for e in eps):
            return JSONResponse({"errors": [f"no endpoint {eid!r}"]}, status_code=404)
        if len(eps) == 1:
            return JSONResponse({"errors": ["keep at least one endpoint"]}, status_code=400)
        gone = next(e for e in eps if e["id"] == eid)
        return _endpoints_saved([e for e in eps if e["id"] != eid], f"endpoint deleted: {gone['name']}")

    # -- browser endpoints (browser.py): a phone's page, its session, its talk button and its audio. Only the companion
    # site calls these (notes_viewer/voice_control.py), after it has checked its token.

    @app.get("/v1/web/{eid}/events")
    async def web_events(eid: str):
        """The page's session: the stream stays open while the page is. It starts with the session id, then the
        endpoint's voice state and whether it is listening; then, as they happen, its transcript, what was submitted,
        its replies and chimes (audio, cut) and the session's own state (web). It ends when another page takes the
        session over, or when the page goes (the stream is closed), and then listening ends too (Browser.close)."""
        b = svc.browser(eid)
        if b is None:
            return JSONResponse({"error": f"no browser endpoint {eid!r}"}, status_code=404)
        if not svc.endpoint(eid)["enabled"]:
            return JSONResponse({"error": "this endpoint is muted"}, status_code=409)
        sid = b.open()
        q, entry = svc.bus.subscribe(None)

        async def gen():
            try:
                yield _sse_line({"event": "session", "id": sid})
                for ev in b.snapshot():
                    yield _sse_line(ev)
                for ev in svc.web_sink(endpoints.web_device(eid)).replay():  # a reply that came while it was away
                    yield _sse_line(ev)
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), 2)
                    except asyncio.TimeoutError:
                        if not b.alive(sid):  # taken over: this page's session is over
                            return
                        yield ": keepalive\n\n"
                        continue
                    if _for_page(ev, eid):
                        yield _sse_line(ev)
            finally:
                svc.bus.unsubscribe(entry)
                b.close(sid)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/v1/web/{eid}/audio")
    async def web_audio(eid: str, request: Request):
        """The page's microphone: raw 16 kHz 16-bit mono PCM, with ?session=<id> (browser.py checks it and the rate)."""
        b = svc.browser(eid)
        if b is None:
            return JSONResponse({"error": f"no browser endpoint {eid!r}"}, status_code=404)
        status, body = b.audio(request.query_params.get("session", ""), await request.body())
        return JSONResponse(body, status_code=status)

    @app.post("/v1/web/{eid}/control")
    async def web_control(eid: str, request: Request):
        """The page's talk button and listening: {session, action: down|up|off, tap?} (browser.py)."""
        b = svc.browser(eid)
        if b is None:
            return JSONResponse({"error": f"no browser endpoint {eid!r}"}, status_code=404)
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "expected a JSON object"}, status_code=400)
        status, out = b.control(str(body.get("session") or ""), body)
        if status == 200:
            logmod.get("browser").info("%s: %s%s", eid, body.get("action"), " (tap)" if body.get("tap") else "")
        return JSONResponse(out, status_code=status)

    @app.post("/v1/web/{eid}/recording")
    async def web_recording(eid: str, request: Request, expect: str | None = None):
        """A finished recording, e.g. an iPhone Shortcut's (the companion site decodes it): raw 16 kHz 16-bit mono PCM, said
        on this web endpoint as if its talk button were held for it (Browser.recording), so it reaches the endpoint's
        agent through the voice pipeline. The endpoint must be able to send to that agent (as for a typed prompt,
        Service.typed_target), and expect is the directory the agent must run in. -> {sent, name}: the prompt as sent
        ("" when nothing was heard) and the endpoint's name (its prompts' tag)."""
        try:
            ep, _, _ = svc.typed_target(eid, expect)
        except LookupError as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        except PermissionError as e:
            return JSONResponse({"error": str(e)}, status_code=403)
        cfg = svc.config.get()
        if not cfg["voice"]["enabled"] or cfg["muted"]:
            return JSONResponse({"error": "voice input is off" if not cfg["muted"] else "Dispatch is muted"},
                                status_code=409)
        data = await request.body()
        if len(data) % 2:
            return JSONResponse({"error": "audio is 16-bit samples"}, status_code=400)
        samples = np.frombuffer(data, "<i2").astype(np.float32) / 32768.0
        status, out = await asyncio.to_thread(svc.browser(eid).recording, samples)
        logmod.get("browser").info("%s: a recording of %.1f s -> %s%s", eid, samples.size / 16000, status,
                                   f", sent {len(out['sent'])} characters" if status == 200 else "")
        return JSONResponse({**out, "name": ep["name"]} if status == 200 else out, status_code=status)

    @app.get("/v1/web/{eid}/said")
    def web_said(eid: str, since: int = 0):
        """What was said on a web endpoint lately, after seq since (Browser.spoken): {said: [{seq, text}], next}."""
        b = svc.browser(eid)
        if b is None:
            return JSONResponse({"error": f"no web endpoint {eid!r}"}, status_code=404)
        return b.spoken(since)

    @app.get("/v1/web/{eid}/prompt")
    def web_prompt_info(eid: str, expect: str | None = None):
        """Where the page's text box sends: {allowed, reason, directory, session} (Service.typed_info)."""
        return svc.typed_info(eid, expect)

    @app.get("/v1/web/{eid}/slash")
    def web_slash(eid: str, expect: str | None = None):
        """The slash commands the page's text box offers: {commands, note} (Service.typed_menu)."""
        return _menu(lambda: svc.typed_menu(eid, expect))

    def _menu(get):
        try:
            return get()
        except LookupError as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        except PermissionError as e:
            return JSONResponse({"error": str(e)}, status_code=403)

    @app.post("/v1/web/{eid}/prompt")
    async def web_prompt(eid: str, request: Request):
        """A prompt typed on the page: {text, expect?}, sent to the endpoint's agent as if said there
        (Service.typed_prompt)."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("text"), str):
            return JSONResponse({"error": "expected {text}"}, status_code=400)
        try:
            # in a thread: a slash command may ask Claude Code which ones there are (voice/claude_info.py)
            out = await run_in_threadpool(svc.typed_prompt, eid, body["text"], body.get("expect"))
        except LookupError as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        except PermissionError as e:
            return JSONResponse({"error": str(e)}, status_code=403)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return {"sent": True, **out}

    @app.get("/v1/voice/settings")
    def get_voice_settings():
        return {"voice": svc.config.get()["voice"]}

    @app.post("/v1/voice/settings")
    async def voice_settings(request: Request):
        body = await request.json()
        logmod.get("service").info("settings request from %s UA=%r origin=%r ref=%r body=%s", request.client,
                                   request.headers.get("user-agent"), request.headers.get("origin"),
                                   request.headers.get("referer"), json.dumps(body))
        voice, errors = check_voice(body.get("voice", body), svc.config.get())
        if errors:
            return JSONResponse({"errors": errors}, status_code=400)
        return {"ok": True, "voice": svc.voice_settings(voice)}

    hold_key.add_routes(app, svc)
    agent_list.add_routes(app, svc)
    speech_models.add_routes(app, svc)

    # -- enrolled voices (voice/speaker.py)

    @app.get("/v1/voices")
    def voices():
        """The enrolled voices, the speaker check's settings, the model's latency and the latest enrollment."""
        return svc.voices()

    async def start_enroll(request, test):
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "expected {name, endpoint?, seconds?}"}, status_code=400)
        try:
            return {"ok": True, "enrollment": svc.enroll(body.get("name"), body.get("endpoint"),
                                                         body.get("seconds") or (4 if test else 12), test=test,
                                                         kind=body.get("kind") or "speech", count=body.get("count") or 5)}
        except (ValueError, TypeError) as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        except LookupError as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        except RuntimeError as e:
            return JSONResponse({"error": str(e)}, status_code=409)

    @app.post("/v1/voices/enroll")
    async def enroll(request: Request):
        """Start recording a voice: {name, endpoint?, seconds?}, or its wake word: {name, kind: "wake", count?, endpoint?}.
        Answers at once; GET /v1/voices has the result."""
        return await start_enroll(request, False)

    @app.post("/v1/voices/test")
    async def try_voice(request: Request):
        """Record {seconds?: 4} of speech (or, {kind: "wake"}, one saying of the wake word) on {endpoint?} and judge it
        against the enrolled voices (the wake word against the wake-word samples), enrolling nothing.
        Answers at once; GET /v1/voices has the result (enrollment, with test, voice, score, enrolled, text)."""
        return await start_enroll(request, True)

    @app.post("/v1/voices/enroll/cancel")
    def cancel_enroll():
        svc.cancel_enroll()
        return {"ok": True}

    @app.delete("/v1/voices/{name}")
    def forget_voice(name: str):
        if not svc.forget_voice(name):
            return JSONResponse({"error": f"no voice {name!r}"}, status_code=404)
        return {"ok": True}

    @app.delete("/v1/voices/{name}/enrollments/{eid}")
    def forget_enrollment(name: str, eid: str):
        if not svc.forget_voice(name, eid):
            return JSONResponse({"error": f"no enrollment {eid!r} of {name!r}"}, status_code=404)
        return {"ok": True}

    @app.post("/v1/voice/command")
    async def voice_command(request: Request):
        cmd = await request.json()
        if not isinstance(cmd, dict) or "cmd" not in cmd:
            return JSONResponse({"error": "expected {\"cmd\": ...}"}, status_code=400)
        if cmd["cmd"] == "mute":
            svc.set_mute(bool(cmd.get("on")))
            return {"ok": True}
        if not svc.voice_command(cmd):
            return {"ok": False, "ignored": "voice input is off"}
        return {"ok": True}

    @app.post("/v1/voice/send-heard")
    def send_heard(body: dict = Body(...)):
        """The companion site's Send button for what an endpoint is hearing: {endpoint, listen, expect?} (Service.send_heard)
        -> {outcome: sent|command|empty|dropped|over}."""
        eid, listen, expect = body.get("endpoint"), body.get("listen"), body.get("expect")
        if not (isinstance(eid, str) and isinstance(listen, str) and listen and (expect is None or isinstance(expect, str))):
            return JSONResponse({"error": "expected {endpoint, listen}"}, status_code=400)
        try:
            return svc.send_heard(eid, listen, expect)
        except LookupError as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        except PermissionError as e:
            return JSONResponse({"error": str(e)}, status_code=403)
        except TimeoutError as e:
            return JSONResponse({"error": str(e)}, status_code=504)

    @app.get("/v1/voice/events")
    async def voice_events():
        q, entry = svc.bus.subscribe("voice")
        return _sse(entry, q, replay(svc), only_voice=True)

    @app.get("/v1/events")
    async def events():
        q, entry = svc.bus.subscribe(None)
        return _sse(entry, q, replay(svc, lists=True), only_voice=False)

    # -- agents (agent: wake phrases) and helpers for the web UI

    @app.get("/v1/agents")
    def agents():
        """Each agent's conversation so far (agent-transcript events add to them), and where the wake phrases' agents are
        (Service.agent_places)."""
        return {"agents": list(svc.agents.values()), "places": svc.agent_places()}

    @app.get("/v1/claude/models")
    def claude_models():
        """The models Claude Code offers, with the effort levels of each, for Settings: {models: [{value, name, about, efforts}], default:
        the one it uses by itself} (claude_info.Models). 503 when it doesn't answer."""
        try:
            return claude_info.models()
        except OSError as e:
            return JSONResponse({"error": str(e)}, status_code=503)

    @app.get("/v1/agents/commands")
    def agent_commands(directory: str):
        """The session commands ("clear context", "switch to sonnet") of the agent in directory: {commands}, their latest
        "command" events, oldest first (Service.commands)."""
        return {"commands": svc.commands(os.path.expanduser(directory))}

    @app.get("/v1/asks")
    def open_asks(directory: str):
        """What the agent in directory and its workers ask now, and the prompts held for the agent: {asks, held} (asks.py)."""
        return svc.asks_of(os.path.expanduser(directory))

    @app.post("/v1/asks/{aid}/answer")
    async def answer_ask(aid: str, request: Request):
        """The user's answer to an open question: {allow: true | false} or {answers: {question: a choice, [choices] or {other:
        text}}}, with the directory of the agent it was shown for and the endpoint it is answered on (the companion site says
        both; by default any agent, and the Mac's own endpoint, which must be allowed to use it). 404 when it isn't open any more, 409 when it has an answer, 400 for an unclear one."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        where = [body.pop(k, None) for k in ("directory", "endpoint")] if isinstance(body, dict) else []
        if not isinstance(body, dict) or set(body) not in ({"allow"}, {"answers"}) or not all(isinstance(w, (str, type(None))) for w in where):
            return JSONResponse({"error": "expected {allow} or {answers}"}, status_code=400)
        try:
            await asyncio.get_running_loop().run_in_executor(None, svc.answer_ask, aid, body, *where)
        except LookupError as e:
            return JSONResponse({"error": str(e.args[0])}, status_code=404)
        except FileExistsError as e:
            return JSONResponse({"error": str(e)}, status_code=409)
        except PermissionError as e:
            return JSONResponse({"error": str(e)}, status_code=403)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        except TimeoutError as e:
            return JSONResponse({"error": str(e)}, status_code=504)
        return {"answered": True}

    @app.get("/v1/subagents")
    def subagents():
        """Each agent's sub-agents (the Agent tool's runs in its current session), for the Agent panel."""
        return {"subagents": list(svc.subagent_events.values())}

    @app.get("/v1/subagents/{rid}/messages")
    def subagent_messages(rid: str, directory: str):
        """A sub-agent's own transcript for the Agent panel: {status, messages} (its run in the session of directory)."""
        try:
            return _subagent_transcript(svc, directory, rid)
        except LookupError as e:
            return JSONResponse({"error": str(e)}, status_code=404)

    @app.get("/v1/workers")
    def workers(directory: str):
        """The dispatch work workers whose report goes to the agent in directory, newest first (as the workers event
        has them)."""
        from . import work
        w = work.Workers()
        return {"workers": [w.row(m) for m in w.reporting_to(directory)][:work.ROWS_MAX]}

    @app.get("/v1/workers/{wid}")
    def worker(wid: str):
        """A worker as a conversation: its Claude Code session's transcript, read as the front agent's is
        (agent.Transcript), with busy while it's in a turn."""
        from . import work
        try:
            w = work.Workers()
            meta = w.status(w.store.find(wid))
        except LookupError as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        messages, busy = w.conversation(meta)
        return {**w.row(meta), "messages": messages, "busy": busy}

    @app.post("/v1/workers/{wid}/tell")
    async def worker_tell(wid: str, request: Request):
        """A follow-up typed to a worker in the Agent tab: {text}, pasted into its session (dispatch work tell). 404 for
        no such worker, 409 when its session has ended, 400 for empty or too long text."""
        from . import work
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("text"), str):
            return JSONResponse({"error": "expected {text}"}, status_code=400)
        text = body["text"].strip()
        if not text or len(text) > TELL_MAX:
            return JSONResponse({"error": f"the message must be 1 to {TELL_MAX} characters"}, status_code=400)
        try:
            meta = work.Workers().tell(wid, text)
        except LookupError as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=409)
        return {"sent": True, "id": meta["id"], "status": meta["status"]}

    @app.post("/v1/workers/{wid}/dismiss")
    def worker_dismiss(wid: str):
        """The X on a finished worker's card: dismiss it (dispatch work dismiss), so it leaves the lists, closing its
        session if it's still up. The workers event goes out at once. 404 for no such worker, 409 while it's running."""
        from . import work
        try:
            meta = work.Workers().dismiss(wid)
        except LookupError as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=409)
        try:
            svc.check_workers()
        except Exception:  # noqa: BLE001 -- the next poll sends it
            logmod.get("service").exception("publishing the workers after a dismiss")
        return {"dismissed": True, "id": meta["id"], "status": meta["status"]}

    @app.get("/v1/agents/slash")
    def agent_slash(directory: str):
        """The slash commands the Agent page on the Mac offers for that agent: {commands, note} (Service.desk_menu)."""
        return _menu(lambda: svc.desk_menu(directory))

    @app.post("/v1/agents/prompt")
    async def agent_prompt(request: Request):
        """Text typed into the Agent panel: {directory, text}, sent to that agent's session (Service.desk_prompt)."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("text"), str):
            return JSONResponse({"error": "expected {directory, text}"}, status_code=400)
        try:
            return {"sent": True, **await run_in_threadpool(svc.desk_prompt, body.get("directory"), body["text"])}
        except LookupError as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        except PermissionError as e:
            return JSONResponse({"error": str(e)}, status_code=403)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    @app.get("/v1/transcripts")
    def transcripts(endpoint: str | None = None, since: float | None = None, until: float | None = None,
                    before: float | None = None, limit: int = 50, group: int = 1):
        """What the endpoints heard, newest first (transcripts.py). endpoint: an id or name, or "all" (the default).
        since/until: epoch seconds, the time range (since inclusive, until exclusive). before: the "next" of the last
        page, for the one after it. limit: 1 to 200. group=1 (the default): the phrases of one voice session come as one
        entry with its parts; group=0: each phrase on its own."""
        eid = None
        if endpoint and endpoint != "all":
            ref = _endpoint_ref(endpoint)
            eid = ref["id"] if ref else endpoint  # a deleted endpoint's history is still kept
        return svc.history.query(endpoint=eid, since=since, until=until, before=before, limit=max(1, min(limit, 200)),
                                 grouped=bool(group))

    @app.get("/v1/transcripts/heard")
    def transcripts_heard(id: str | None = None, endpoint: str | None = None, limit: int = 5, all: int = 0):
        """What was heard in the latest prompts, for an agent checking one (`dispatch heard`, transcripts.heard), and whether a
        second opinion can be had (second). Nothing is transcribed here: that is POST .../{id}/second (speech_models.py). id: the prompt with that heard id (in its hook context), on any endpoint. endpoint:
        an id or name, or "all" (the default). limit: 1 to 50. all=1: every voice session, not just the ones that sent
        a prompt."""
        eid = None
        if endpoint and endpoint != "all":
            ref = _endpoint_ref(endpoint)
            eid = ref["id"] if ref else endpoint
        found = svc.history.heard(endpoint=eid, limit=max(1, min(limit, 50)), everything=bool(all), hid=id or None)
        if id and not found:
            return JSONResponse({"error": f"no prompt with id {id}"}, status_code=404)
        return {"heard": [svc.with_second(h) for h in found]}

    @app.post("/v1/transcripts/heard/{hid}/ignore")
    async def transcripts_ignore(hid: str, request: Request):
        """The agent a prompt went to dropped it as not really said (`dispatch heard ignore <id>`): its record is marked
        ignored, with the optional {reason}, and the Transcripts tab reloads. 404 for no such id."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        reason = body.get("reason") if isinstance(body, dict) else None
        if not svc.ignore_heard(hid, str(reason or "")[:300]):
            return JSONResponse({"error": f"no prompt with id {hid}"}, status_code=404)
        return {"ignored": hid}

    # -- the schedule: timers, alarms and scheduled requests (schedule.py)

    @app.get("/v1/schedule")
    def list_schedule():
        entries, done = svc.schedule.list(done=True)
        return {"entries": entries, "done": done, "events": list(svc.schedule_events)}

    @app.post("/v1/schedule")
    async def add_schedule(request: Request):
        """Body: one of in (a duration: "10m", or seconds), at ("07:30", "tomorrow 06:00", "2026-12-25 07:30", ISO
        8601) or every ("daily 08:00", "weekdays 7:30", "mon,fri 18:00", "2h"); endpoint (id or name), label, prompt
        and target (home, agent or agent:<dir>) optional."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "a JSON object"}, status_code=400)
        try:
            e = svc.add_scheduled(body)
        except PermissionError as x:
            return JSONResponse({"error": str(x)}, status_code=403)
        except ValueError as x:
            return JSONResponse({"error": str(x)}, status_code=400)
        return JSONResponse({"entry": e, "reply": schedule.set_reply(e)}, status_code=201)

    @app.delete("/v1/schedule/{ref}")
    def cancel_schedule(ref: str):
        """Cancel by id, by label, "all", or "next" (the one due first)."""
        return {"cancelled": svc.cancel_scheduled(ref)}

    @app.post("/v1/audio/chime")
    async def chime(request: Request):
        sound = str((await request.json()).get("sound") or "")
        if sound not in SYSTEM_SOUNDS:
            return JSONResponse({"error": f"no sound {sound!r}"}, status_code=400)
        svc.audio.chime(sound)
        return {"ok": True}

    @app.post("/v1/choose-folder")
    async def choose_folder():
        """The Mac's folder picker (for a wake phrase's directory); ~ keeps it short. null if cancelled."""
        script = 'tell application "System Events" to activate\n' \
                 'POSIX path of (choose folder with prompt "Directory to run Claude Code in")'
        r = await asyncio.get_running_loop().run_in_executor(
            None, lambda: subprocess.run(["osascript", "-e", script], capture_output=True, text=True))
        if r.returncode:
            return {"path": None}
        path, home = r.stdout.strip().rstrip("/") or "/", os.path.expanduser("~")
        return {"path": "~" + path[len(home):] if path == home or path.startswith(home + "/") else path}

    @app.post("/v1/open-settings")
    async def open_settings(request: Request):
        pane = PRIVACY.get(str((await request.json()).get("what")))
        if not pane:
            return JSONResponse({"error": "microphone, accessibility or input"}, status_code=400)
        subprocess.Popen(["open", f"x-apple.systempreferences:com.apple.preference.security?{pane}"])
        return {"ok": True}

    # -- Kokoro: speech and voices

    @app.get("/v1/audio/voices")
    async def tts_voices():
        bad = await _tts_ready()
        if bad:
            return bad
        return {"voices": sorted(svc.tts.voices)}

    def _parse(body, any_voice=False):
        text = str(body.get("input", "")).strip()
        if not text:
            raise ValueError("input is empty")
        dv, ds = svc.tts.default_voice()
        voice = body.get("voice") or dv
        parts = [v.strip() for v in voice.replace("+", ",").split(",")]
        for v in parts:
            if v not in svc.tts.voices and not any_voice:
                raise ValueError(f"unknown voice {v!r}")
        speed = float(body.get("speed", ds))
        if not 0.25 <= speed <= 4.0:
            raise ValueError("speed must be between 0.25 and 4")
        return text, ",".join(parts), speed

    @app.post("/v1/audio/play")
    async def play(request: Request):
        body = await request.json()
        muted = svc.config.get().get("speaking_muted")
        # muted: skipped below, whatever state the model is in. A 503 would make speak play it by its other ways
        if not muted and (bad := await _tts_ready()):
            return bad
        try:
            text, voice, speed = _parse(body, any_voice=muted)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        output, bad_ref = _speaker(body)
        if bad_ref:
            return bad_ref
        if endpoints.is_web(output or ""):
            b = svc.browser(endpoints.web_id(output))
            if b is not None:
                b.spoke(text)  # an iPhone Shortcut's reply shows what was said (Browser.spoken)
        job = Job(text, voice, speed, capture=False, output=output)
        svc.tts.submit(job)
        if job.skipped:  # a success, or an agent would take it for a failure and try again
            return {"id": job.id, "status": "muted", "muted": True, "message": "Speaking output is muted: nothing was played."}
        if not bool(body.get("wait", True)):
            return {"id": job.id, "status": "queued", "position": svc.tts.queued()}
        await asyncio.get_running_loop().run_in_executor(None, job.done.wait)
        if job.error is not None:
            return JSONResponse({"id": job.id, "error": str(job.error),
                                 "output": svc.audio.output_state(job.output) if isinstance(job.error, OutputUnavailable) else None},
                                status_code=500)
        if job.cancelled:
            return {"id": job.id, "status": "stopped", "stopped": True, "audio_seconds": round(job.samples / SR, 3)}
        return {"id": job.id, "status": "done", "audio_seconds": round(job.samples / SR, 3)}

    @app.post("/v1/audio/stop")
    def stop():
        return {"cancelled": svc.stop_speaking(), "queued": svc.tts.queued()}

    @app.post("/v1/audio/speech")
    async def speech(request: Request):
        bad = await _tts_ready()
        if bad:
            return bad
        body = await request.json()
        fmt = body.get("response_format", "pcm")
        if fmt not in ("pcm", "wav"):
            return JSONResponse({"error": "response_format must be pcm or wav "
                                          "(mp3 is served by the Docker kokoro on :8880)"}, status_code=400)
        try:
            text, voice, speed = _parse(body)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        output, bad_ref = _speaker(body)
        if bad_ref:
            return bad_ref
        job = Job(text, voice, speed, capture=True, output=output)
        svc.tts.submit(job)
        await asyncio.get_running_loop().run_in_executor(None, job.done.wait)
        if job.cancelled:
            return JSONResponse({"error": "stopped"}, status_code=409)
        if job.error is not None:
            return JSONResponse({"error": str(job.error)}, status_code=500)
        pcm = np.concatenate(job.chunks) if job.chunks else np.zeros(0, np.float32)
        data = (np.clip(pcm, -1.0, 1.0) * 32767).astype("<i2").tobytes()
        if fmt == "pcm":
            return Response(data, media_type="application/octet-stream")
        import io
        import wave
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(data)
        return Response(buf.getvalue(), media_type="audio/wav")

    return app
