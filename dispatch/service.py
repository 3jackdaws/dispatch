"""The service: wires the audio engine, the TTS engine and the audio endpoints' voice input together, and keeps the event bus.

Each enabled endpoint has its own voice input: a pipeline listening on the endpoint's microphone and answering on its
speaker. They all share the speech models (loaded once). What an endpoint may do is checked in the pipeline, before a
wake phrase runs anything (endpoints.py).

Environment (for tests; the LaunchAgent sets none of these):
  KOKORO_MUTE=1                 TTS plays nothing (simulated timing, no output device opened)
  DISPATCH_NO_VOICE=1        don't load voice input (TTS only)
  DISPATCH_INPUT_FILE=path   voice input reads this 16 kHz WAV at real-time pace instead of the microphone
  DISPATCH_HOST / DISPATCH_PORT (default 127.0.0.1:8881)
"""
import asyncio
import json
import os
import threading
import time
from types import SimpleNamespace

from . import __version__, endpoints
from .audio import AudioEngine
from .browser import Browser, WebSink
from .config import Config
from .log import get
from . import house, transcripts
from .home import ask
from .tts import TTS, Job
from .voice.targets import AgentRegistry, HomeTarget, Targets

log = get("service")
VOICE_EVENTS = {"voice", "transcript", "submitted", "auto-submit", "hold", "agent", "blocked", "error", "refused", "home",
                "agent-transcript", "subagents", "settings", "history"}
AGENT_POLL_SEC = 1.0  # how often the agents' transcripts are read
AGENT_KEEP = 300  # messages kept per agent, for a page opened later
# Commands that start or act on dictation: ignored while voice input is switched off (the dial still sends them).
DICTATION_COMMANDS = {"listen", "toggle", "press", "release", "submit", "cancel"}


class Bus:
    """Fans events out to subscribers (server-sent event streams). Thread-safe: publish() is called from any thread."""

    def __init__(self):
        self.subs = []  # (channel or None for all, loop, asyncio.Queue)
        self.lock = threading.Lock()
        self.last = {}  # the latest voice-channel event of each kind, replayed to a new subscriber

    def publish(self, channel, ev):
        if channel == "voice" and ev.get("event") in ("voice", "transcript"):
            self.last[ev["event"]] = ev
        with self.lock:
            subs = list(self.subs)
        for want, loop, q in subs:
            if want is not None and want != channel:
                continue
            try:
                loop.call_soon_threadsafe(q.put_nowait, {"channel": channel, **ev})
            except RuntimeError:  # the loop is closed: the client went away
                pass

    def subscribe(self, channel=None):
        loop = asyncio.get_running_loop()
        q = asyncio.Queue()
        entry = (channel, loop, q)
        with self.lock:
            self.subs.append(entry)
        return q, entry

    def unsubscribe(self, entry):
        with self.lock:
            if entry in self.subs:
                self.subs.remove(entry)


class Service:
    def __init__(self, config=None):
        self.started = time.time()
        self.config = config or Config()
        self.bus = Bus()
        self.models = None  # the speech models, shared by every endpoint's voice input, once loaded
        self.loader = {"state": "loading", "reason": "starting"}  # voice input's loading progress, until it's loaded
        self.pipes = {}  # endpoint id -> pipeline.VoiceInput, for each enabled endpoint
        self.ep_voice = {}  # endpoint id -> the voice state its pipeline last reported
        self.voice_state = {"state": "loading", "reason": "starting"}  # what the pages show: one state for all endpoints
        self.agent_targets = AgentRegistry()  # the agent sessions, shared by every endpoint
        self.history = transcripts.History()  # what each endpoint heard, and what became of it (the Transcripts tab)
        self.audio = AudioEngine(self.config, self._emit_audio, input_file=os.environ.get("DISPATCH_INPUT_FILE"))
        self.tts = TTS(self.config, self.audio, mute=os.environ.get("KOKORO_MUTE") == "1")
        self.browsers = {}  # web endpoint id -> browser.Browser: its phone page's session, talk button and listening
        self.asked = None  # (endpoint id, time.monotonic()) of the last prompt sent to an agent: its replies go there
        self.web_sinks = {}  # web endpoint id -> browser.WebSink: its speech and chimes, to the page
        self.audio.web_sink = self.web_sink  # a web endpoint's chimes, and the TTS sink for its speech
        self.tts.web_sink = self.web_sink
        self.tts.start()
        self.no_voice = os.environ.get("DISPATCH_NO_VOICE") == "1"
        self.pending = []  # voice commands that arrived before the models were loaded
        self.transcripts = {}  # agent directory -> agent.Transcript
        self.agents = {}  # agent directory -> its last agent-transcript event, with all the messages kept
        self.subagents = {}  # agent directory -> agent.Subagents, following its session
        self.subagent_events = {}  # agent directory -> its last subagents event (the sub-agents of its session)
        self.enabled_seen = {ep["id"]: ep["enabled"] for ep in self.config.get()["endpoints"]}  # for mute announcements

    # -- events

    def _emit_audio(self, channel, ev):
        if channel == "voice":
            self._emit_voice(ev)
        else:
            self.bus.publish(channel, ev)

    def _emit_voice(self, ev):
        ev = dict(ev)
        if ev.get("event") == "voice" and ev.get("endpoint") in self.browsers:
            self.browsers[ev["endpoint"]].voice(ev)  # a phone's own state, for its page (the shared one below is for the rest)
        if ev.get("event") == "voice":
            ev = self._page_voice(ev)
        self.bus.publish("voice", ev)

    def _page_voice(self, ev):
        """The voice state the pages show. Each endpoint's own state is kept; the page shows listening if any endpoint is,
        else the state this event brings. Off while voice input is switched off or the mic is muted."""
        state = {k: v for k, v in ev.items() if k not in ("event", "channel")}
        if ev.get("endpoint") is None:
            self.loader = state
        else:
            self.ep_voice[ev["endpoint"]] = state
        if self.models is None:
            shown = dict(self.loader)
        else:
            listening = next((s for s in self.ep_voice.values() if s.get("state") == "listening"), None)
            shown = dict(listening or state)
        cfg = self.config.get()
        if not cfg["voice"]["enabled"] or cfg["muted"]:
            if shown.get("state") in ("idle", "listening"):
                shown["state"] = "off"  # the apps show "off" for voice input that is switched off or muted
                shown["reason"] = "muted" if cfg["muted"] else "voice input off"
        self.voice_state = {k: v for k, v in shown.items() if k != "event"}
        return {"event": "voice", **shown}

    def settings_changed(self):
        """Tell every page (the web UI, the HUD) the settings as they are now."""
        self.bus.publish("voice", self.settings_event())

    def settings_event(self):
        return {"event": "settings", "config": self.config.get()}

    # -- agents

    def start_agents(self):
        threading.Thread(target=self._agents_thread, name="agents", daemon=True).start()

    def _agents_thread(self):
        while True:
            try:
                self.check_transcripts()
            except Exception:  # noqa: BLE001 -- keep following them
                log.exception("reading the agents' transcripts")
            time.sleep(AGENT_POLL_SEC)

    def wake_actions(self):
        """Every action a wake phrase has on any endpoint: each endpoint's own target, else the global default."""
        cfg = self.config.get()
        return {w["action"] for ep in cfg["endpoints"] for w in endpoints.wake_phrases_for(ep, cfg["voice"]["wake_phrases"])}

    def check_transcripts(self):
        """Report what the agents' Claude Code sessions (agent: wake phrases) said since last time."""
        from .voice import agent
        dirs = [agent.directory(a) for a in self.wake_actions() if agent.is_agent(a)]
        self.transcripts = {d: self.transcripts.get(d) or agent.Transcript(d) for d in dirs}
        for d in list(self.agents):
            if d not in self.transcripts:
                del self.agents[d]
        for d, t in self.transcripts.items():
            got = t.poll()
            if not got:
                continue
            reset, messages = got
            ev = {"event": "agent-transcript", "directory": d, "name": agent.session_name(d), "session": t.session,
                  "reset": reset, "messages": messages}
            before = [] if reset or d not in self.agents else self.agents[d]["messages"]
            self.agents[d] = {**ev, "reset": True, "messages": (before + messages)[-AGENT_KEEP:]}
            self.bus.publish("voice", ev)
        self.subagents = {d: self.subagents.get(d) or agent.Subagents() for d in self.transcripts}
        for d in list(self.subagent_events):
            if d not in self.transcripts:
                del self.subagent_events[d]
        for d, t in self.transcripts.items():  # the sub-agents of each session, when their list changed
            runs = self.subagents[d].poll(t.file)
            if runs == self.subagent_events.get(d, {}).get("subagents", []):
                continue
            ev = {"event": "subagents", "directory": d, "name": agent.session_name(d), "subagents": runs}
            self.subagent_events[d] = ev
            self.bus.publish("voice", ev)

    # -- endpoints and voice input

    def endpoint(self, eid):
        """The endpoint with this id as it is now, or None."""
        return next((ep for ep in self.config.get()["endpoints"] if ep["id"] == eid), None)

    def primary(self):
        """The first endpoint: the one the dial's commands act on."""
        eps = self.config.get()["endpoints"]
        return eps[0] if eps else None

    def browser(self, eid):
        """The browser.Browser of the web endpoint eid (its phone page), made on first use; None if eid isn't a web
        endpoint (or doesn't exist)."""
        ep = self.endpoint(eid)
        if ep is None or not endpoints.is_web(ep):
            return None
        if eid not in self.browsers:
            self.browsers[eid] = Browser(self, eid)
        return self.browsers[eid]

    def web_sink(self, device):
        """The speech and chime sink of a web endpoint, by its device name (endpoints.web_device): its page gets the audio."""
        eid = endpoints.web_id(device)
        if eid not in self.web_sinks:
            self.web_sinks[eid] = WebSink(lambda ev: self.bus.publish("web", {"endpoint": eid, **ev}),
                                          lambda: eid in self.browsers and self.browsers[eid].session is not None)
        return self.web_sinks[eid]

    def voice_for(self, ep):
        """The voice settings one endpoint's pipeline runs with: the shared ones, with the wake phrases it responds to.
        A web endpoint's continuous listening is its page's switch (browser.py), not the shared wake setting, and it has
        a talk action for hold-to-talk (endpoints.talk_target)."""
        v = self.config.get()["voice"]
        phrases = v["wake_phrases"]
        out = {**v, "wake_phrases": endpoints.wake_phrases_for(ep, phrases)}
        if endpoints.is_web(ep):
            out.pop("wake", None)
            out["talk"] = endpoints.talk_target(ep, phrases)
        return out

    def reply_output(self):
        """Where an agent's spoken reply plays (speak, /v1/audio/play with no endpoint): the speaker of the endpoint
        that last sent an agent a prompt, within the agent window, so a question asked on the phone is answered on the
        phone. None (the first endpoint's speaker) when there's none, it's too long ago, or the endpoint is muted or gone.
        A phone whose page isn't open still gets it: its sink holds the speech until the page comes back (WebSink)."""
        if self.asked is None:
            return None
        eid, at = self.asked
        if time.monotonic() - at > float(self.config.get()["voice"]["agent_window"]) * 60:
            return None
        ep = self.endpoint(eid)
        if ep is None or not ep.get("enabled", True):
            return None
        return ep["output"]

    def _output_of(self, eid):
        ep = self.endpoint(eid)
        return ep["output"] if ep else None  # None: the first endpoint's speaker

    def _make_pipe(self, ep):
        """A pipeline for one endpoint: its own microphone and speaker, the shared models, and its permissions."""
        from .voice import pipeline
        eid = ep["id"]
        v = self.voice_for(ep)

        def emit(ev):
            self._emit_voice({**ev, "endpoint": eid})

        def play(sound, name=None):
            cur = self.endpoint(eid)
            if name == "wake" and cur and endpoints.is_web(cur):
                # A phone buzzes instead: a chime there plays while the speaker carries on, and the phone's echo
                # cancellation drops the words said over it
                self.bus.publish("web", {"endpoint": eid, "event": "buzz"})
                return
            self.audio.chime(sound, self._output_of(eid))

        def say(text):
            voice, speed = self.tts.default_voice()
            self.tts.submit(Job(text, voice, speed, capture=False, output=self._output_of(eid)))

        def permit(action):
            cur = self.endpoint(eid)
            return endpoints.check(cur, action) if cur else (False, endpoints.capability(action))

        def keep(entry):
            cur = self.endpoint(eid)
            if entry["outcome"] == "sent" and str(entry.get("action") or "").startswith("agent:"):
                self.asked = (eid, time.monotonic())  # the agent's spoken reply comes back here (reply_output)
            self.history.add(eid, cur["name"] if cur else ep["name"], entry)
            # the Transcripts tab reloads; a phrase's check (Parakeet's view, parakeet.py) comes with the record it's on
            self._emit_voice({"event": "history", "endpoint": eid, "check": entry.get("check")})

        args = SimpleNamespace(name=ep["name"], partial_every=0.6, end_silence=0.8, idle_timeout=20, vad_threshold=0.5,
                               device=None, wake=[], submit_word="submit", terminal=None, agent_window=30,
                               on_wake="", auto_submit="smart")
        def origin():
            return (self.endpoint(eid) or ep)["name"]

        def home_ask(text):
            return self.ask_home(text, origin=origin())

        target = Targets(emit, v.get("terminal") or None, float(v["agent_window"]) * 60, registry=self.agent_targets,
                         home=HomeTarget(emit, say, home_ask), origin=origin)
        pipe = pipeline.VoiceInput(args, emit, self.audio.mic(eid), self.models, target=target, play=play, say=say,
                                   permit=permit, keep=keep)
        pipe.muted = bool(self.config.get()["muted"])
        if endpoints.is_web(ep):
            pipe.wake_on = False  # continuous listening starts off: the page turns it on (browser.py)
        pipe.apply(v)
        return pipe

    def sync_pipelines(self):
        """Make the pipelines match the endpoints: one for each enabled endpoint, the others stopped. The running ones get
        the settings as they are now (in their own thread, through their commands). Needs the models loaded."""
        if self.models is None:
            return
        cfg = self.config.get()
        want = {ep["id"]: ep for ep in cfg["endpoints"] if ep["enabled"]}
        for eid in [e for e in self.pipes if e not in want]:
            self.pipes.pop(eid).cmds.put(None)  # stops its loop
            self.ep_voice.pop(eid, None)
            if eid in self.browsers:  # a phone that is muted or gone: its page stops listening
                self.browsers[eid].end("endpoint muted or removed")
            log.info("voice input stopped on %s", eid)
        for eid, ep in want.items():
            if eid in self.pipes:
                self.pipes[eid].cmds.put({"cmd": "settings", "voice": self.voice_for(ep)})
                self.pipes[eid].cmds.put({"cmd": "mute", "on": bool(cfg["muted"])})
            else:
                self.pipes[eid] = self._make_pipe(ep)
                threading.Thread(target=self._run_pipe, args=(self.pipes[eid], ep["name"], eid), name=f"voice-{eid}",
                                 daemon=True).start()
                log.info("voice input for %s: wake phrases %s", ep["name"], self.pipes[eid].args.wake)

    def _run_pipe(self, pipe, name, eid):
        try:
            pipe.run()
        except Exception as e:  # noqa: BLE001 -- this endpoint's voice input stops; the others go on
            log.exception("voice input on %s failed", name)
            self._emit_voice({"event": "error", "message": f"voice input failed on {name}: {e}", "endpoint": eid})
            self._emit_voice({"event": "voice", "state": "off", "reason": f"voice input failed: {e}", "endpoint": eid})

    def start_voice(self):
        """Load the speech models (slow: a minute the first time), then start a voice input per enabled endpoint.
        Started in its own thread."""
        if self.no_voice:
            self._emit_voice({"event": "voice", "state": "off", "reason": "voice input not loaded"})
            return
        threading.Thread(target=self._voice_thread, name="voice", daemon=True).start()

    def _voice_thread(self):
        from .voice import pipeline
        from .voice.loading import LoadProgress
        try:
            self.models = pipeline.Models(LoadProgress(self._emit_voice))
            log.info("voice models loaded")
            pending, self.pending = self.pending, []
            self.sync_pipelines()
            for cmd in pending:
                self.voice_command(cmd)
        except Exception as e:  # noqa: BLE001 -- the service stays up; the state says what failed
            log.exception("voice input failed")
            self._emit_voice({"event": "error", "message": f"voice input failed: {e}"})
            self._emit_voice({"event": "voice", "state": "off", "reason": f"voice input failed: {e}"})

    def voice_command(self, cmd):
        """A command for voice input, for the first endpoint (the dial and the talk button). False if it was ignored:
        dictation while voice input is switched off, or the first endpoint is off."""
        if cmd.get("cmd") == "wake-toggle":  # the dial's wake button
            self.voice_settings({"wake": not self.config.get()["voice"]["wake"]})
            return True
        if cmd.get("cmd") in DICTATION_COMMANDS and not self.config.get()["voice"]["enabled"]:
            return False
        if self.models is None:
            self.pending.append(cmd)  # still loading: run it once it's up
            return True
        primary = self.primary()
        pipe = self.pipes.get(primary["id"]) if primary else None
        if pipe is None:
            return False
        pipe.cmds.put(cmd)
        return True

    def ask_home(self, text, origin=None):
        """The reply to a home request. The house agent (house.py) answers when the voice settings say "agent". If it
        can't (no claude, a failed or slow run), Home Assistant's Assist answers, so home control doesn't just stop.
        origin: the endpoint the request was said on (the house agent is told; Assist gets the words as they were)."""
        if self.config.get()["voice"].get("home_mode", "agent") == "agent":
            try:
                return house.ask(text, origin=origin)
            except house.HouseError as e:
                log.warning("the house agent failed, Assist answers instead: %s", e)
        return ask(text)

    def voice_settings(self, changes):
        """Save changed voice settings and apply them to every endpoint: no model reload."""
        new = self.config.update({"voice": changes})["voice"]
        self.sync_pipelines()
        self.log_change("voice settings", changes)
        self.settings_changed()
        return new

    def endpoints_changed(self):
        """The endpoints were edited: start, stop and re-apply their voice input, tell the pages, and announce on the
        speaker of each endpoint whose enabled flag changed (Muted or Unmuted). That holds whoever made the change (the
        notes app, the web UI, the API), so it is done here rather than in a route."""
        cfg = self.config.get()
        flipped = [ep for ep in cfg["endpoints"]
                   if ep["id"] in self.enabled_seen and self.enabled_seen[ep["id"]] != ep["enabled"]]
        self.enabled_seen = {ep["id"]: ep["enabled"] for ep in cfg["endpoints"]}
        self.sync_pipelines()
        self.settings_changed()
        for ep in flipped:
            self.announce_mute(ep)

    def announce_mute(self, ep):
        """Say Muted or Unmuted on the endpoint's own output, so someone in the room hears its mic go off or on."""
        word = "Unmuted" if ep["enabled"] else "Muted"
        voice, speed = self.tts.default_voice()
        self.tts.submit(Job(word, voice, speed, capture=False, output=ep["output"]))
        log.info("%s: announced on %s", ep["name"], ep["output"])

    def set_mute(self, on):
        self.config.update({"muted": bool(on)})
        for pipe in self.pipes.values():
            pipe.cmds.put({"cmd": "mute", "on": bool(on)})
        log.info("microphone %s", "muted" if on else "unmuted")
        self.settings_changed()

    # -- TTS

    def speaking(self):
        return any(not j.capture for j in list(self.tts.live))

    def log_change(self, what, changes):
        log.info("%s changed: %s", what, json.dumps(changes)[:300])

    # -- status

    def status(self):
        cfg = self.config.get()
        audio = self.audio.status()
        v = cfg["voice"]
        eps = [{**ep, "running": ep["id"] in self.pipes, "voice": self.ep_voice.get(ep["id"]),
                "state": {"input": aud["input"], "output": aud["output"]}, "level": aud["level"]}
               for ep, aud in zip(cfg["endpoints"], audio["endpoints"])]
        return {
            "service": {"version": __version__, "pid": os.getpid(), "started": self.started,
                        "uptime": round(time.time() - self.started, 1)},
            "tts": {"ready": self.tts.ready.is_set(), "mute": self.tts.mute, "queued": self.tts.queued(),
                    "speaking": self.speaking(), "voice": cfg["tts"], "load_error": str(self.tts.load_error or "") or None},
            "voice": {**self.voice_state, "loaded": self.models is not None, "enabled": v["enabled"],
                      "muted": cfg["muted"], "wake_phrases": v["wake_phrases"],
                      "submit_word": v["submit_word"], "auto_submit": v["auto_submit"],
                      "agent_window": v["agent_window"], "terminal": v["terminal"],
                      "terminals": launch_terminals(), "sounds": SYSTEM_SOUNDS},
            "endpoints": eps,
            "audio": audio,
            "permissions": permissions(),
            "config": cfg,
        }

    def health(self):
        return {"ready": self.tts.ready.is_set(), "mute": self.tts.mute, "queued": self.tts.queued(),
                "voice": self.voice_state.get("state"), "muted": self.config.get()["muted"]}


SYSTEM_SOUNDS = sorted(f[:-len(".aiff")] for f in os.listdir("/System/Library/Sounds") if f.endswith(".aiff")) \
    if os.path.isdir("/System/Library/Sounds") else []


def launch_terminals():
    """The terminals a claude: wake phrase can open Claude Code in: bundle ID -> name."""
    from .voice.launch import TERMINALS
    return TERMINALS


def permissions():
    """What macOS grants this process: the microphone (a silent mic means it's off) and Accessibility (typing into apps)."""
    out = {"microphone": None, "accessibility": None}
    try:
        from .voice.pipeline import mic_allowed
        out["microphone"] = bool(mic_allowed())
    except Exception:  # noqa: BLE001
        pass
    try:
        from .voice.keys import _cg
        out["accessibility"] = bool(_cg.AXIsProcessTrusted())
    except Exception:  # noqa: BLE001
        pass
    return out
