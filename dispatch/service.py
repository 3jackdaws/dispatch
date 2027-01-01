"""The service: wires the audio engine, the TTS engine and the audio endpoints' voice input together, and keeps the event bus.

Each enabled endpoint has its own voice input: a pipeline listening on the endpoint's microphone and answering on its
speaker. They all share the speech models (loaded once). What an endpoint may do is checked in the pipeline, before a
wake phrase runs anything (endpoints.py).

Environment (for tests; the app sets none of these):
  KOKORO_MUTE=1                 TTS plays nothing (simulated timing, no output device opened)
  DISPATCH_NO_VOICE=1        don't load voice input (TTS only)
  DISPATCH_INPUT_FILE=path   voice input reads this 16 kHz WAV at real-time pace instead of the microphone
  DISPATCH_HOST / DISPATCH_PORT (default 127.0.0.1:8881)
"""
import asyncio
import json
import os
import queue
import re
import secrets
import threading
import time
import traceback
from collections import deque
from types import SimpleNamespace

from . import __version__, endpoints
from .audio import AudioEngine
from .browser import Browser, WebSink
from .config import Config
from .log import get
from . import check as compare
from . import agent_list, asks, claude_options, heard, held, hold_key, house, judge, places, quick, schedule, transcripts
from .home import ask
from .tts import TTS, Job
from .voice import wake_pattern
from .voice.pipeline import BLOCK_SEC, WakeRace
from .voice.speech import Speech
from .voice.targets import AgentRegistry, HomeTarget, QuickTarget, Targets, origin_tag

log = get("service")
VOICE_EVENTS = {"voice", "transcript", "submitted", "auto-submit", "hold", "agent", "command", "blocked", "error", "refused", "home",
                "ask", "agent-transcript", "subagents", "workers", "asks", "settings", "history"}
AGENT_POLL_SEC = 1.0  # how often the agents' transcripts are read
ASK_SAY_SEC = 1.5  # a question open this long is said aloud (one answered at once on the Mac's screen isn't)
ASK_MAC_SEC = 3  # a session that waits this long with no question from its hook asks something only its screen can take
WORKER_POLL_SEC = 2.0  # how often the dispatch work workers are looked at (their status and latest activity)
AGENT_KEEP = 300  # messages kept per agent, for a page opened later
# Commands that start or act on dictation: ignored while voice input is switched off (the dial still sends them).
DICTATION_COMMANDS = {"listen", "toggle", "press", "release", "submit", "cancel"}
COMMANDS_KEEP = 20  # session commands kept per agent, for its conversation on the pages
RING_SOUND, RINGS = "Glass", 3  # a timer or alarm that's due: this chime, this many times, then what it's for
COMMANDS_LOCK = threading.Lock()
SCHEDULE_EVENTS_KEEP = 30  # schedule events kept for the pages (GET /v1/schedule)
PIPE_RETRY_SEC, PIPE_RETRY_MAX_SEC = 1.0, 60.0  # an endpoint's voice input starts again this long after an error
PIPE_WELL_SEC = 60.0  # run this long, a restarted voice input is well: Status says OK, and the next delay is short again
SEND_HEARD_SEC = 12.0  # the Send button for what an endpoint heard: its voice input hears the last word and sends by then
TYPED_MAX = 2000  # characters of a prompt typed on a web endpoint's page (the companion site's text box)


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
        self.speech = Speech(self.config.get()["speech"], save=lambda c: self.config.update({"speech": c}), quiet=self.quiet)
        self.models = None  # the speech models, shared by every endpoint's voice input, once loaded
        self.loader = {"state": "loading", "reason": "starting"}  # voice input's loading progress, until it's loaded
        self.pipes = {}  # endpoint id -> pipeline.VoiceInput, for each enabled endpoint (also while it waits to start again)
        self.pipe_threads = {}  # endpoint id -> the thread of its latest voice input
        self.pipe_failures = {}  # endpoint id -> the last error that stopped its voice input (see pipe_trouble)
        self.pipes_lock = threading.Condition()  # held to change the three above; notified when a voice input is stopped
        self.ep_voice = {}  # endpoint id -> the voice state its pipeline last reported
        self.voice_state = {"state": "loading", "reason": "starting"}  # what the pages show: one state for all endpoints
        self.agent_targets = AgentRegistry(lambda place: agent_list.for_place(self.config.get(), place))  # the agent sessions, shared by every endpoint
        self.quick = quick.Asker()  # quick questions (ask wake phrases), shared by every endpoint
        self.haiku = judge.Judge()  # Claude Haiku's check of the prompts that look like false wakes, shared by the rooms
        self.race = WakeRace()  # the room endpoints' wakes of one phrase, at about the same time: the loudest keeps it
        self.history = transcripts.History()  # what each endpoint heard, and what became of it (the Transcripts tab)
        self.audio = AudioEngine(self.config, self._emit_audio, input_file=os.environ.get("DISPATCH_INPUT_FILE"))
        self.tts = TTS(self.config, self.audio, mute=os.environ.get("KOKORO_MUTE") == "1")
        self.hold_key = hold_key.HoldKey(self)  # hold to talk from the keyboard
        self.key_speech = held.Held(BLOCK_SEC)  # what is said to the endpoint whose keys are held, so the other rooms leave it out
        self.browsers = {}  # web endpoint id -> browser.Browser: its phone page's session, talk button and listening
        self.asked = None  # (endpoint id, time.monotonic()) of the last prompt sent to an agent: its replies go there
        self.web_sinks = {}  # web endpoint id -> browser.WebSink: its speech and chimes, to the page
        self.audio.web_sink = self.web_sink  # a web endpoint's chimes, and the TTS sink for its speech
        self.tts.web_sink = self.web_sink
        self.tts.start()
        self.no_voice = os.environ.get("DISPATCH_NO_VOICE") == "1"
        self.pending = []  # voice commands that arrived before the models were loaded
        self.enrollment = None  # the latest voice enrollment: {state (recording, done, failed), name, endpoint, ...}
        self.transcripts = {}  # agent directory -> agent.Transcript
        self.agents = {}  # agent directory -> its last agent-transcript event, with all the messages kept
        self.subagents = {}  # agent directory -> agent.Subagents, following its session
        self.subagent_events = {}  # agent directory -> its last subagents event (the sub-agents of its session)
        self.worker_events = {}  # agent directory -> its last workers event (the dispatch work workers reporting to it)
        self.ask_events = {}  # agent directory -> its last asks event (what it and its workers ask, and the prompts held)
        self.ask_places = {}  # question id -> (the agent directory it shows in, the worker's row or None)
        self.asked_last = {}  # session name -> when its hook last had a question open (time.monotonic())
        self.asks_seen = {}  # question id -> when it was first seen (time.monotonic()), until it has been said
        self.enabled_seen = {ep["id"]: ep["enabled"] for ep in self.config.get()["endpoints"]}  # for mute announcements
        # timers, alarms and scheduled requests, each run on the endpoint it was set from (schedule.py)
        self.schedule_events = deque(maxlen=SCHEDULE_EVENTS_KEEP)  # the latest schedule events, for pages opened later
        self.schedule = schedule.Schedule(fire=self._scheduled, log=log.info,
                                          missed=lambda e, late: self._schedule_event("missed", e, late))
        self.schedule.start()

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
        if ev.get("event") == "submitted" and ev.get("endpoint") in self.browsers:
            self.browsers[ev["endpoint"]].submitted(ev.get("text") or "")  # what a recording became (browser.py)
        if ev.get("event") == "command":
            self._keep_command(ev)
        if ev.get("event") == "voice":
            ev = self._page_voice(ev)
        self.bus.publish("voice", ev)

    def _keep_command(self, ev):
        """Keep a session command's latest event for the agent's conversation (commands): in the order they ended, and a
        cleared or new session starts without the earlier ones. On a phone's endpoint it is what a recording became."""
        d = claude_options.real(ev["directory"])
        with COMMANDS_LOCK:
            kept = self.__dict__.setdefault("session_commands", {})
            rows = [r for r in kept.get(d, []) if r["id"] != ev["id"]]
            first = len(rows) == len(kept.get(d, []))
            if ev["state"] == "done" and ev["command"] in ("clear", "new"):
                rows = [r for r in rows if r["state"] in ("running", "waiting")]
            kept[d] = [*rows, ev][-COMMANDS_KEEP:]
        browser = self.browsers.get(ev.get("endpoint"))
        if browser is not None and first:
            browser.submitted(ev["said"])
        if browser is not None and ev["spoken"]:
            browser.spoke(ev["spoken"])

    def commands(self, d):
        """The session commands of the agent in directory d (their latest "command" events), oldest first."""
        with COMMANDS_LOCK:
            return list(self.__dict__.get("session_commands", {}).get(claude_options.real(d), []))

    def typed_slash(self, ep, d, text, emit, mac=False):
        """What to do with text typed to the agent in directory d, when it is a slash command (voice/slash_commands.py) ->
        None for an ordinary prompt, else {"send": what to type into the session} (a skill or custom command), or what the
        page gets of one done here: {"command": its id} or {"open": "workers"}. mac: typed on the Mac itself, so /work and
        /timer are there too. ValueError with the reason when it can't be done."""
        from .voice import slash_commands
        slash = slash_commands.read(text, d, mac)
        if slash is None:
            return None
        if slash.kind == "claude":
            log.info("%s: typed the command %s", ep["name"], slash.text.split()[0])
            return {"send": slash.text}
        if slash.kind == "workers":
            return {"open": "workers"}
        if slash.kind == "work":
            from . import work
            meta = work.launch(slash.text, d, ep["name"])
            log.info("%s: typed /work: worker %s in %s", ep["name"], meta["id"], d)
            return {"command": self._did_slash(d, emit, "work", "Worker started", meta["title"], text)}
        if slash.kind == "timer":
            seconds, label = slash.args
            e = self.add_scheduled({"in": seconds, "label": label, "endpoint": ep["id"]})
            return {"command": self._did_slash(d, emit, "timer", "Timer set", " · ".join(filter(None, [
                e["label"], schedule.describe(e["duration"]), ep["name"]])), text)}
        return {"command": self.typed_command(ep, d, text, emit, slash.command)}

    def _did_slash(self, d, emit, kind, title, detail, text):
        """Show a command that Dispatch did by itself in the conversation, as a session command's plate -> its id. It isn't
        spoken: it was typed."""
        from . import work
        cid, t = secrets.token_hex(4), self.transcripts.get(d)
        emit({"event": "command", "id": cid, "step": 0, "command": kind, "state": "done", "title": title, "detail": detail,
              "spoken": "", "said": work.clip(text, 120), "directory": d, "session": t.session if t else None, "at": time.time()})
        return cid

    def typed_command(self, ep, d, text, emit, cmd=None):
        """Do text typed to the agent in directory d if it is a session command (voice/session_commands.py; cmd: the one a
        slash command is), as if said on ep: the outcome is spoken there. -> its id, or None: then it's an ordinary prompt."""
        from .voice import session_commands
        cmd = cmd or session_commands.match(text)
        if cmd is None:
            return None
        cid = self._agent_target(d, emit).command(
            cmd, said=text, emit=emit, say=lambda words: self._speak_on(words, self._output_of(ep["id"])))
        log.info("%s: %r typed: the session command %s", ep["name"], text, " ".join(filter(None, cmd)))
        return cid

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
            listening = [s for s in self.ep_voice.values() if s.get("state") == "listening"]
            shown = dict(listening[0] if listening else state)
            if ids := [s["listen"] for s in listening if s.get("listen")]:
                shown["listens"] = ids  # every listening under way: the pages drop the words of one that isn't in it
        cfg = self.config.get()
        if not cfg["voice"]["enabled"] or cfg["muted"]:
            if shown.get("state") in ("idle", "listening"):
                shown["state"] = "off"  # the apps show "off" for voice input that is switched off or muted
                shown["reason"] = "muted" if cfg["muted"] else "voice input off"
                shown.pop("listens", None)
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
        workers_at = 0.0
        while True:
            try:
                self.check_transcripts()
            except Exception:  # noqa: BLE001 -- keep following them
                log.exception("reading the agents' transcripts")
            try:
                self.check_asks()
            except Exception:  # noqa: BLE001 -- keep following them
                log.exception("reading the sessions' questions")
            if time.monotonic() - workers_at >= WORKER_POLL_SEC:
                workers_at = time.monotonic()
                try:
                    self.check_workers()
                except Exception:  # noqa: BLE001 -- keep following them
                    log.exception("reading the workers")
            time.sleep(AGENT_POLL_SEC)

    def wake_actions(self):
        """Every action a wake phrase has on any endpoint: each endpoint's own target, else the global default, with the agent
        session it goes to (agent_list.settle), and one for each agent defined in Settings."""
        cfg = self.config.get()
        return {w["action"] for ep in cfg["endpoints"] for w in agent_list.phrases_for(cfg, ep)} | {
            agent_list.settle(cfg, agent_list.target(a)) for a in agent_list.stored(cfg)}

    def agent_places(self):
        """Where the agents are, each with its name in Settings and the first phrase that goes there (None: none does):
        [{directory, name, phrase}]."""
        from .voice import agent
        cfg, found = self.config.get(), {}
        names = {agent.directory(agent_list.settle(cfg, agent_list.target(a))): a["name"] for a in agent_list.rows(cfg)}
        for ep in cfg["endpoints"]:
            for w in agent_list.phrases_for(cfg, ep):
                if agent.is_agent(w["action"]):
                    found.setdefault(agent.directory(w["action"]), w["phrase"])
        return [{"directory": d, "name": names.get(d), "phrase": found.get(d)} for d in dict.fromkeys([*found, *names])]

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
                  "reset": reset, "messages": messages, "busy": t.busy}
            if t.filled:  # Bash calls sent before whose output has come since: the pages fill them in by id
                ev["outputs"] = [{k: m[k] for k in ("id", "output", "error")} for m in t.filled]
            before = [] if reset or d not in self.agents else self.agents[d]["messages"]
            # the kept messages are the transcript's own, so they have those outputs already
            self.agents[d] = {**{k: v for k, v in ev.items() if k != "outputs"}, "reset": True,
                              "messages": (before + messages)[-AGENT_KEEP:]}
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

    def check_workers(self, workers=None):
        """Publish a workers event for each agent (the same folders as check_transcripts) whose dispatch work workers
        changed: one started, finished, or did something new (doing). The Agent tab and the HUD list them with the
        sub-agents."""
        from . import work
        from .voice import agent
        # kept, so a worker's latest activity is read again only when its output grew
        w = workers or self.__dict__.setdefault("work_reader", work.Workers())
        metas = w.listing(limit=work.LIST_MAX)
        for d in list(self.worker_events):
            if d not in self.transcripts:
                del self.worker_events[d]
        for d in self.transcripts:
            rows = [w.row(m) for m in metas if work.same_dir(m.get("report_to"), d)][:work.ROWS_MAX]
            if d in self.worker_events and rows == self.worker_events[d]["workers"]:
                continue
            ev = {"event": "workers", "directory": d, "name": agent.session_name(d), "workers": rows}
            self.worker_events[d] = ev
            self.bus.publish("voice", ev)

    # -- what the sessions ask: permissions and questions (asks.py)

    def check_asks(self):
        """Publish an asks event for each agent when what it or a worker of its asks changed, or the prompts held for it; say a
        new question once; and send the prompts that a process which is gone left."""
        from . import work
        from .voice import agent
        asks.mark_alive()
        found, waiting = asks.opened(), asks.waiting()
        places, now = {}, time.monotonic()
        for d in list(self.ask_events):
            if d not in self.transcripts:
                del self.ask_events[d]
        for d, t in self.transcripts.items():
            name = agent.session_name(d)
            rows = [(name, t.session, None)] + [
                (work.screen_name(w["id"]), w.get("session"), w) for w in self.worker_events.get(d, {}).get("workers", [])
                if w["status"] in work.OPEN]
            shown = []
            for who, session, w in rows:
                mine = [a for a in found if a["name"] == who]
                if mine:
                    self.asked_last[who] = now
                elif trust := asks.trusting(who):
                    mine = [trust]
                elif (time.time() - waiting.get(session, time.time()) > ASK_MAC_SEC
                      and now - self.asked_last.get(who, float("-inf")) > ASK_MAC_SEC):  # (not one just answered on the card)
                    mine = [asks.on_mac(who, session, waiting[session])]
                for a in mine:
                    places[a["id"]] = (d, w)
                    shown.append({**asks.public(a), "worker": w and {"id": w["id"], "title": asks.worker_name(w)}})
            ev = {"event": "asks", "directory": d, "name": name, "asks": sorted(shown, key=lambda a: a["at"]),
                  "held": asks.held(name) if any(a["worker"] is None for a in shown) else []}
            if ev != self.ask_events.get(d, {**ev, "asks": [], "held": []}):
                self.bus.publish("voice", ev)
            self.ask_events[d] = ev
            for a in ev["asks"]:
                if now - self.asks_seen.setdefault(a["id"], now) >= ASK_SAY_SEC:
                    self.asks_seen[a["id"]] = float("inf")  # said, or not to be said again
                    if asks.tell_once(a["id"]):
                        self._say_ask(a, places[a["id"]][1])
            if asks.orphans(name):
                target = self._agent_target(d, lambda ev: self._emit_voice(ev))
                if target.jobs.empty():
                    target.flush()
        self.ask_places = places
        self.asks_seen = {k: v for k, v in self.asks_seen.items() if k in places}

    def _say_ask(self, a, worker):
        """Say that a question came up, on the endpoint its work belongs to: one short sentence, never the command, and nothing
        that has a wake phrase in it."""
        phrases = [w["phrase"] for ep in self.config.get()["endpoints"]
                   for w in endpoints.wake_phrases_for(ep, self.config.get()["voice"]["wake_phrases"])]
        ep = next((e for e in self.config.get()["endpoints"] if worker and worker.get("endpoint") in (e["id"], e["name"])), None)
        output = ep["output"] if ep and ep.get("enabled", True) else self.reply_output()
        self._speak_on(asks.sentence(a, phrases), output)

    def asks_of(self, d):
        """{asks, held} of the agent in directory d and its workers, as the last asks event has them."""
        ev = next((e for k, e in self.ask_events.items() if claude_options.real(k) == claude_options.real(d)), {})
        return {"asks": ev.get("asks", []), "held": ev.get("held", [])}

    def answer_ask(self, aid, given, directory=None, endpoint=None):
        """The user's answer to a question on the card (asks.answer) -> that question. directory: the agent it must be shown for;
        endpoint: the one it is answered on, the first (the Mac's own, as for desk_prompt) by default. PermissionError when that
        endpoint is muted or may not use the agent."""
        place = self.ask_places.get(aid)
        if place is None or directory and claude_options.real(place[0]) != claude_options.real(directory):
            raise LookupError("That question is no longer open.")
        ep = self.endpoint(endpoint) if endpoint else self.primary()
        ok, cap = endpoints.check(ep, f"agent:{place[0]}") if ep else (False, "an agent")
        if not ok:
            raise PermissionError(f"{ep['name'] if ep else 'This endpoint'} may not use {cap}")
        ask = asks.answer(aid, {k: v for k, v in given.items() if k in ("allow", "answers")})
        log.info("question %s (%s, %s): %s", aid, ask["name"], ask["tool"],
                 "answered" if ask["kind"] == "question" else "allowed" if given.get("allow") else "denied")
        return ask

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
            self.browsers[eid].catch_up(self.ep_voice.get(eid))  # what its pipeline said before there was a page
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
        a talk action for hold-to-talk (agent_list.talk_target)."""
        cfg = self.config.get()
        v = cfg["voice"]
        out = {**v, "wake_phrases": agent_list.phrases_for(cfg, ep)}
        if endpoints.is_web(ep):
            out.pop("wake", None)
            out["false_wake_rules"] = False  # a phone is held or switched on by hand, and cancels its own echo
            out["talk"] = agent_list.talk_target(cfg, ep)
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

    def _agent_target(self, d, emit):
        """The AgentTarget of the agent session in directory d, with the agent window as it is set now."""
        return self.agent_targets.get(d, float(self.config.get()["voice"]["agent_window"]) * 60, emit)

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
            self._speak_on(text, self._output_of(eid))

        def permit(action):
            cur = self.endpoint(eid)
            return endpoints.check(cur, action) if cur else (False, endpoints.capability(action))

        def keep(entry):
            cur = self.endpoint(eid)
            if entry["outcome"] == "sent" and str(entry.get("action") or "").startswith("agent:"):
                self.asked = (eid, time.monotonic())  # the agent's spoken reply comes back here (reply_output)
            self.history.add(eid, cur["name"] if cur else ep["name"], entry)
            # the Transcripts tab reloads
            self._emit_voice({"event": "history", "endpoint": eid, "check": entry.get("check")})

        args = SimpleNamespace(name=ep["name"], partial_every=0.6, end_silence=0.8, idle_timeout=20, vad_threshold=0.5,
                               device=None, wake=[], submit_word="submit", terminal=None, agent_window=30,
                               auto_submit="smart")
        def origin():
            return (self.endpoint(eid) or ep)["name"]

        def home_ask(text):
            return self.ask_home(text, origin=origin(), endpoint=eid)

        def quick_emit(ev):
            if ev.get("event") == "ask":
                self.quick_answered(eid, ev)
            emit(ev)

        quick = QuickTarget(quick_emit, say, self.quick, lambda kind, text: self.quick_handoff(eid, kind, text))
        target = Targets(emit, v.get("terminal") or None, float(v["agent_window"]) * 60, registry=self.agent_targets,
                         home=HomeTarget(emit, say, home_ask), origin=origin, quick=quick)
        pipe = pipeline.VoiceInput(args, emit, self.audio.mic(eid), self.models, target=target, play=play, say=say,
                                   permit=permit, keep=keep, race=None if endpoints.is_web(ep) else self.race)
        pipe.spoken = self.tts.spoken.since  # Dispatch's own voice, on any speaker: this microphone may hear it
        pipe.stop_speech = self.stop_speaking
        pipe.key_speech = self.key_speech
        pipe.haiku, pipe.note_check = self.haiku, self.note_check
        pipe.endpoint, pipe.kept_audio = eid, self.speech.audio
        pipe.can_ask = lambda: self.speech.backup_model() is not None
        pipe.muted = bool(self.config.get()["muted"])
        if endpoints.is_web(ep):
            # continuous listening is the page's switch (browser.py): off at first, and as it was after an error
            pipe.wake_on = eid in self.browsers and self.browsers[eid].continuous
        pipe.apply(v)
        return pipe

    def sync_pipelines(self):
        """Make the pipelines match the endpoints: one for each enabled endpoint, the others stopped. The running ones get
        the settings as they are now (in their own thread, through their commands). Needs the models loaded."""
        if self.models is None:
            return
        with self.pipes_lock:
            cfg = self.config.get()
            want = {ep["id"]: ep for ep in cfg["endpoints"] if ep["enabled"]}
            for eid in [e for e in self.pipes if e not in want]:
                self._drop_pipe(eid)
            for eid, ep in want.items():
                if eid in self.pipes:
                    self.pipes[eid].cmds.put({"cmd": "settings", "voice": self.voice_for(ep)})
                    self.pipes[eid].cmds.put({"cmd": "mute", "on": bool(cfg["muted"])})
                else:
                    self.pipes[eid] = pipe = self._make_pipe(ep)
                    self.pipe_threads[eid] = threading.Thread(target=self._run_pipe, name=f"voice-{eid}", daemon=True,
                                                              args=(pipe, ep["name"], eid, self.pipe_threads.get(eid)))
                    self.pipe_threads[eid].start()
                    log.info("voice input for %s: wake phrases %s", ep["name"], pipe.args.wake)

    def _drop_pipe(self, eid):
        """Stop an endpoint's voice input: its loop, or its wait to start again (under pipes_lock)."""
        self.pipes.pop(eid).cmds.put(None)
        self.pipes_lock.notify_all()
        self.ep_voice.pop(eid, None)
        self.speech.audio.clear("the microphone was muted", eid)
        self.pipe_failures.pop(eid, None)
        if eid in self.browsers:  # a phone that is muted or gone: its page stops listening
            self.browsers[eid].end("endpoint muted or removed")
        log.info("voice input stopped on %s", eid)

    def _run_pipe(self, pipe, name, eid, previous=None):
        """An endpoint's voice input, in its own thread, until the endpoint is muted or removed. An unexpected error drops
        what was being dictated and starts a new pipeline after a delay, which doubles while the errors go on (up to
        PIPE_RETRY_MAX_SEC) and is short again once it has run for PIPE_WELL_SEC. The commands' queue outlives the
        pipelines: what is sent meanwhile is done when the new one starts. previous: the thread the endpoint's voice
        input had before, which ends first, so there are never two on one microphone."""
        if previous is not None:
            previous.join(30)
            if previous.is_alive():
                log.warning("voice input on %s waits for the one before it, which hasn't stopped yet", name)
                previous.join()
        cmds, delay, seen = pipe.cmds, PIPE_RETRY_SEC, set()
        while True:
            began = time.monotonic()
            try:
                pipe = pipe or self._fresh_pipe(eid, cmds)
                if pipe is None:
                    break
                pipe.run()
                break
            except Exception as e:  # noqa: BLE001 -- this endpoint's voice input starts again; the others go on
                pipe = None
                if time.monotonic() - began >= PIPE_WELL_SEC:
                    delay, seen = PIPE_RETRY_SEC, set()
                at = traceback.extract_tb(e.__traceback__)[-1]
                kind = (type(e), at.filename, at.lineno)
                if not self._pipe_failed(eid, name, cmds, e, delay, again=kind in seen):
                    break
                seen.add(kind)
                delay = min(delay * 2, PIPE_RETRY_MAX_SEC)
        while not cmds.empty():  # stopped with an enrollment still to begin: it won't
            cmd = cmds.get()
            if cmd and cmd.get("cmd") == "enroll":
                cmd["done"]({"ok": False, "error": "the endpoint was muted or removed"})

    def _runs(self, eid, cmds):
        """Whether the endpoint's voice input is still the one with this queue: not stopped, or stopped and begun anew."""
        return eid in self.pipes and self.pipes[eid].cmds is cmds

    def _pipe_failed(self, eid, name, cmds, error, delay, again):
        """Say that an endpoint's voice input failed, and wait before the next try. again: an error seen since it
        last ran well, which gets one line in the log and no traceback. -> whether to try, or False: it was stopped meanwhile."""
        reason = f"{type(error).__name__}: {error}"[:160]
        if not self._runs(eid, cmds):
            log.warning("voice input on %s failed as it was being stopped (%s)", name, reason)
            return False
        if again:
            log.warning("voice input on %s failed again (%s): next try in %.0f s", name, reason, delay)
        else:
            log.exception("voice input on %s failed: starting it again in %.0f s", name, delay)
        with self.pipes_lock:
            if not self._runs(eid, cmds):
                return False
            self.pipe_failures[eid] = {"reason": reason, "retry_at": time.monotonic() + delay, "running_since": None}
            if not again:
                self._emit_voice({"event": "error", "message": f"voice input failed on {name}: {reason}", "endpoint": eid})
            self._emit_voice({"event": "voice", "state": "off", "reason": f"voice input failed, starting again: {reason}",
                              "endpoint": eid})
            return not self.pipes_lock.wait_for(lambda: not self._runs(eid, cmds), delay)

    def _fresh_pipe(self, eid, cmds):
        """A new pipeline in place of one that failed, on the same queue of commands and without the audio that came
        meanwhile. None: the endpoint was muted or removed."""
        with self.pipes_lock:
            if not self._runs(eid, cmds):
                return None
            ep = self.endpoint(eid)
            if ep is None or not ep["enabled"]:  # and sync_pipelines is about to say so
                self._drop_pipe(eid)
                return None
            mic = self.audio.mic(eid)
            while mic.read(timeout=0) is not None:
                pass
            pipe = self._make_pipe(ep)
            pipe.cmds = cmds
            self.pipes[eid] = pipe
            self.pipe_failures[eid]["running_since"] = time.monotonic()
            log.info("voice input on %s started again", ep["name"])
            return pipe

    def pipe_trouble(self, eid):
        """An endpoint's voice input that failed: {reason, retry_in: seconds to the next try, or None once it runs again},
        or None when it hasn't, or has run well since."""
        failure = self.pipe_failures.get(eid)
        if failure is None:
            return None
        now, since = time.monotonic(), failure["running_since"]
        if since is not None and now - since >= PIPE_WELL_SEC:
            return None
        return {"reason": failure["reason"], "retry_in": max(0.0, failure["retry_at"] - now) if since is None else None}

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
            self.models = pipeline.Models(LoadProgress(self._emit_voice, main=self.speech.main_model), self.speech)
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

    def send_heard(self, eid, listen, expect=None):
        """The companion site's Send button: what endpoint eid has heard in the listening with this id (the listen of its
        events) is sent now, without waiting for its pause or submit word (VoiceInput.send_heard). One that has ended does
        nothing. expect: the directory its agent must run in, the conversation the page shows. -> {"outcome"}; LookupError for no such endpoint,
        PermissionError for another agent, TimeoutError if its voice input doesn't answer."""
        ep = self.endpoint(eid)
        if ep is None:
            raise LookupError(f"no endpoint {eid!r}")
        state, pipe = self.ep_voice.get(eid) or {}, self.pipes.get(eid)
        if pipe is None or state.get("state") != "listening" or state.get("listen") != listen:
            return {"outcome": "over"}
        where = state.get("agent")
        if expect is not None and (not where or claude_options.real(where) != claude_options.real(expect)):
            raise PermissionError(f"{ep['name']} isn't talking to the agent shown here")
        answer = queue.Queue()
        pipe.cmds.put({"cmd": "send-heard", "listen": listen, "done": answer.put})
        try:
            return {"outcome": answer.get(timeout=SEND_HEARD_SEC)}
        except queue.Empty:
            raise TimeoutError(f"{ep['name']} didn't say whether it was sent") from None

    # -- enrolled voices (voice/speaker.py): speech in another voice doesn't keep a prompt open

    def voices(self):
        """The enrolled voices, whether the speaker model is loaded, its latency, and the latest enrollment."""
        m = self.models
        speaker = getattr(m, "speaker", None)
        v = self.config.get()["voice"]
        return {"voices": m.voices.list() if m is not None else [], "loaded": speaker is not None,
                "ready": m is not None, "latency": speaker.latency() if speaker is not None else None,
                "enrollment": self.enrollment, "check": v["speaker_check"], "threshold": v["speaker_threshold"],
                "wake": v["speaker_wake"], "wake_threshold": v["speaker_wake_threshold"]}

    def enroll(self, name, endpoint=None, seconds=12, test=False, kind="speech", count=5):
        """Start recording a voice to enroll on an endpoint's microphone (the first endpoint by default). The result
        comes in self.enrollment (GET /v1/voices). kind "wake": the wake word said `count` times (3 to 10), each a
        sample, instead of `seconds` of speech. test: record and judge it against the enrolled voices instead, enrolling
        nothing (no name; a wake-word test is one saying). Raises LookupError (no such endpoint or it isn't listening),
        ValueError (bad name, length or kind) or RuntimeError (not loaded, or one is already under way)."""
        name = " ".join(str(name or "").split())
        if not test and (not name or len(name) > 40):
            raise ValueError("a voice needs a name of 1 to 40 characters")
        if kind not in ("speech", "wake"):
            raise ValueError("kind is speech or wake")
        wake = kind == "wake"
        count = 1 if test else int(count)
        if wake and not 1 <= count <= 10 or wake and not test and count < 3:
            raise ValueError("say the wake word 3 to 10 times")
        low = 2 if test else 5
        if not wake and not low <= float(seconds) <= 30:
            raise ValueError(f"record {low} to 30 seconds of speech")
        if self.models is None or getattr(self.models, "speaker", None) is None:
            raise RuntimeError("the speaker model isn't loaded")
        if test and not len(self.models.voices):
            raise RuntimeError("no voice is enrolled to try it against")
        if self.enrollment and self.enrollment["state"] == "recording":
            raise RuntimeError("an enrollment is already under way")
        try:
            ep = self._endpoint_named(endpoint) if endpoint else self.primary()
        except ValueError as e:
            raise LookupError(str(e)) from None
        if ep is None or ep["id"] not in self.pipes:
            raise LookupError(f"no endpoint {endpoint!r} with voice input on" if endpoint else "no endpoint is listening")
        started = time.time()
        self.enrollment = {"state": "recording", "test": bool(test), "kind": kind, "name": name, "endpoint": ep["name"],
                           "seconds": float(seconds), "count": count if wake else None, "clips": 0,
                           "started": round(started, 1)}

        def progress(n):
            self.enrollment = {**self.enrollment, "clips": n}

        def done(result):
            self.enrollment = {**self.enrollment, "state": "done" if result.get("ok") else "failed",
                               "error": result.get("error"), "samples": result.get("samples"),
                               "heard": result.get("seconds"), "text": result.get("text"),
                               **{k: result.get(k) for k in ("voice", "score", "enrolled", "threshold") if test},
                               **({"kind": result["kind"]} if result.get("kind") else {}),
                               "took": round(time.time() - started, 1)}
            self.settings_changed()

        self.pipes[ep["id"]].cmds.put({"cmd": "enroll", "name": name, "seconds": float(seconds), "test": bool(test),
                                       "kind": kind, "count": count, "progress": progress, "done": done})
        return self.enrollment

    def cancel_enroll(self):
        for pipe in list(self.pipes.values()):
            pipe.cmds.put({"cmd": "enroll-cancel"})

    def forget_voice(self, name, enrollment=None):
        """Remove an enrolled voice, or one of its enrollments. -> whether there was one."""
        if self.models is None or not self.models.voices.remove(name, enrollment):
            return False
        log.info("forgot %s", f"enrollment {enrollment} of {name!r}" if enrollment else f"the voice {name!r}")
        self.settings_changed()
        return True

    # -- a prompt typed on a web endpoint's page (the companion site's text box)

    def typed_target(self, eid, expect=None):
        """Where text typed on a web endpoint's page goes: the endpoint's hold-to-talk action (agent_list.talk_target),
        which must be an agent the endpoint may use now (enabled, with the agent permission). The page can't choose
        another session. expect: the directory that agent must run in (the companion site only sends to the notes folder's
        agent). -> (endpoint, action, directory); LookupError for no such web endpoint, PermissionError if refused."""
        from .voice import agent
        ep = self.endpoint(eid)
        if ep is None or not endpoints.is_web(ep):
            raise LookupError(f"no web endpoint {eid!r}")
        action = agent_list.talk_target(self.config.get(), ep)
        if not action or not agent.is_agent(action):
            raise PermissionError(f"{ep['name']} has no agent to send to")
        if not ep.get("enabled"):
            raise PermissionError(f"{ep['name']} is muted")
        ok, cap = endpoints.check(ep, action)
        if not ok:
            raise PermissionError(f"{ep['name']} may not use {cap}")
        d = agent.directory(action)
        if expect is not None and claude_options.real(d) != claude_options.real(expect):
            other = agent_list.stored(self.config.get()) if ep.get("agent") else []
            other = next((a["name"] for a in other if ep["agent"] == agent_list.target(a)), None)
            raise PermissionError(f"{ep['name']}'s agent is {other}, not the one shown here" if other else f"{ep['name']}'s agent doesn't run in {expect}")
        return ep, action, d

    def typed_info(self, eid, expect=None):
        """What the page's text box needs before sending: {allowed, reason, directory, session} (session: the agent's
        Claude Code session id now, from its transcript, or None before it has one)."""
        try:
            _, _, d = self.typed_target(eid, expect)
        except (LookupError, PermissionError) as e:
            return {"allowed": False, "reason": str(e), "directory": None, "session": None}
        t = self.transcripts.get(d)
        return {"allowed": True, "reason": None, "directory": d, "session": t.session if t else None}

    def typed_prompt(self, eid, text, expect=None):
        """Send text typed on a web endpoint's page to its agent as a prompt said there would go: tagged [from <name>],
        sent to the agent session, recorded in the endpoint's transcripts (typed), and the agent's spoken reply goes to
        the endpoint (asked, see reply_output). -> typed_info's answer after sending, with what became of a command
        (typed_slash). ValueError for empty or too long text or a slash command that can't be run, and typed_target's
        errors."""
        typed = str(text or "").strip()
        text = " ".join(typed.split())
        if not text:
            raise ValueError("nothing to send")
        if len(text) > TYPED_MAX:
            raise ValueError(f"at most {TYPED_MAX} characters")
        ep, action, d = self.typed_target(eid, expect)

        def emit(ev):
            self._emit_voice({**ev, "endpoint": ep["id"]})
        slash = self.typed_slash(ep, d, typed, emit) or {}
        if "open" in slash:
            return {**self.typed_info(eid, expect), **slash}
        command = slash.get("command") or (None if slash else self.typed_command(ep, d, text, emit))
        if command is None:
            text = slash.get("send", text)
            self._agent_target(d, emit).prompt(origin_tag(ep["name"]) + text)
            self.asked = (ep["id"], time.monotonic())  # the agent's spoken reply comes back here, as for a spoken prompt
            log.info("%s: typed prompt (%d characters) sent to %s", ep["name"], len(text), action)
        try:
            self.history.add(ep["id"], ep["name"], {"ts": round(time.time(), 2),
                                                    "outcome": "command" if command else "sent", "text": text,
                                                    "wake": "", "typed": True, "action": action, "seconds": None,
                                                    "reason": "typed", "prompt": text})
            self._emit_voice({"event": "history", "endpoint": ep["id"], "check": None})
        except Exception:  # noqa: BLE001 -- the history is best effort, as for a spoken one
            log.exception("keeping a typed prompt on %s", ep["name"])
        return {**self.typed_info(eid, expect), **slash, **({"command": command} if command else {})}

    def typed_menu(self, eid, expect=None):
        """The slash commands a web endpoint's text box offers (slash_commands.menu). typed_target's errors: only where
        text may be typed."""
        from .voice import slash_commands
        return slash_commands.menu(self.typed_target(eid, expect)[2])

    def desk_menu(self, d):
        """The slash commands the Agent page on the Mac offers for the agent in directory d. desk_target's errors."""
        from .voice import slash_commands
        return slash_commands.menu(self.desk_target(d)[1], mac=True)

    def desk_target(self, d):
        """Where text typed on the Mac to the agent in directory d goes -> (endpoint, directory): from the first endpoint,
        which must be enabled and allowed to use an agent, and only to a directory an agent wake phrase runs.
        LookupError for no such agent, PermissionError when refused."""
        from .voice import agent
        from .voice.launch import in_home
        d = claude_options.real(in_home(str(d or "")))
        known = {claude_options.real(agent.directory(a)) for a in self.wake_actions() if agent.is_agent(a)}
        if d not in known:
            raise LookupError(f"no agent runs in {d}")
        ep = self.primary()
        if ep is None:
            raise PermissionError("no endpoint to send from")
        ok, cap = endpoints.check(ep, f"agent:{d}")
        if not ok:
            raise PermissionError(f"{ep['name']} {'is muted' if not ep.get('enabled') else f'may not use {cap}'}")
        return ep, d

    def desk_prompt(self, d, text):
        """Text typed into the Dispatch page's Agent panel, for the agent in directory d: sent to that session as if said
        on the first endpoint (the Mac's own room), tagged [from <its name>], if desk_target allows it. -> {directory,
        session}, with what became of a command (typed_slash). ValueError for empty or too long text or a slash command
        that can't be run, and desk_target's errors."""
        typed = str(text or "").strip()
        text = " ".join(typed.split())
        if not text:
            raise ValueError("nothing to send")
        if len(text) > TYPED_MAX:
            raise ValueError(f"at most {TYPED_MAX} characters")
        ep, d = self.desk_target(d)

        def emit(ev):
            self._emit_voice({**ev, "endpoint": ep["id"]})
        slash = self.typed_slash(ep, d, typed, emit, mac=True) or {}
        command = slash.get("command") or (None if slash else self.typed_command(ep, d, text, emit))
        if command is None and "open" not in slash:
            text = slash.get("send", text)
            self._agent_target(d, emit).prompt(origin_tag(ep["name"]) + text)
            log.info("%s: text from the Dispatch page (%d characters) sent to the agent in %s", ep["name"], len(text), d)
        t = self.transcripts.get(d)
        return {"directory": d, "session": t.session if t else None, **slash, **({"command": command} if command else {})}

    # -- a second opinion on a prompt (voice/speech.py): only when an agent asks

    def quiet(self):
        """Whether nobody is talking to Dispatch, as far as the microphones can tell."""
        return not any(p.listening or p.in_speech for p in list(self.pipes.values()))

    def with_second(self, h):
        """A prompt as transcripts.heard gives it, with whether a second opinion can be had: second is {available, model,
        why}, or None when it has one, or there is nothing to have one on."""
        if h.get("parakeet") is not None or h.get("typed") or not h.get("id"):
            return {**h, "second": None}
        model = self.speech.backup_model()
        why = "no backup speech model is chosen" if model is None else self.speech.audio.missing(h["id"])
        return {**h, "second": {"available": why is None, "model": model and model.short, "why": why}}

    def second_opinion(self, hid):
        """Have the backup model hear the prompt with this heard id, put its text on the records of the prompt's phrases, and
        have the Transcripts tab reload. -> {heard: the prompt with both texts, note}. One that the same model gave before is
        given again; so is another's when the audio is gone. LookupError: no such prompt; RuntimeError: why there is none."""
        parts = self.history.parts(hid)
        if not parts:
            raise LookupError(f"no prompt with id {hid}")
        had = [p["check"] for p in parts if "text" in (p.get("check") or {})]
        phrases = {p["phrase"]: p for p in parts if p.get("phrase")}
        model, note = self.speech.backup_model(), ""
        if had and (not phrases or model is not None and all((p.get("check") or {}).get("model") == model.repo for p in phrases.values())):
            note = "asked for before"
        else:
            t0 = time.monotonic()
            try:
                model, found = self.speech.second(hid)
            except RuntimeError as e:
                if not had:
                    raise
                note = f"from before; no new one: {e}"
            else:
                self.history.add_checks(parts[0]["endpoint"], {phrase: compare.summary(
                    phrases[phrase].get("text"), h["text"], h.get("mean_confidence"), h.get("min_confidence"), h.get("ms"),
                    model.repo, h.get("words")) for phrase, h in found if phrase in phrases})
                log.info("second opinion on prompt %s from %s in %.1f s", hid, model.name, time.monotonic() - t0)
                self._emit_voice({"event": "history", "endpoint": parts[0]["endpoint"], "check": None})
        return {"heard": self.with_second(self.history.heard(hid=hid)[0]), "note": note}

    def ignore_heard(self, hid, reason=""):
        """Mark the prompt with this heard id as dropped by its agent (transcripts.History.ignore), and have the
        Transcripts tab reload. False if no record has that id."""
        eid = self.history.ignore(hid, reason)
        if eid is None:
            return False
        log.info("prompt %s ignored by its agent: %s", hid, reason or "no reason given")
        self._emit_voice({"event": "history", "endpoint": eid, "check": None})
        return True

    def note_check(self, hid, found):
        """Put Haiku's check of a prompt (judge.Trial's result) on the record with this heard id, and have the Transcripts
        tab reload."""
        eid = self.history.mark(hid, "haiku", found)
        log.info("Haiku check of prompt %s: %s%s", hid, heard.haiku(found), ": would drop it" if found["would_drop"] else "")
        if eid is not None:
            self._emit_voice({"event": "history", "endpoint": eid, "check": None})

    def quick_handoff(self, eid, kind, text):
        """A quick question the quick agent handed back (quick.py): kind "home" goes to the house (ask_home), "agent" to
        the endpoint's agent (its first agent wake phrase, tagged [from <name>], its spoken reply coming back here), if
        the endpoint may use them. -> what to say now: the house's reply, a word that it went to the agent, or why not."""
        ep = self.endpoint(eid)
        if ep is None:
            return QuickTarget.FAILED
        if kind == "home":
            if not endpoints.check(ep, "home")[0]:
                return endpoints.REFUSALS["home"]
            return self.ask_home(text, origin=ep["name"], endpoint=eid)
        try:
            action = self._prompt_target(ep, "agent")
        except ValueError:
            action = None
        if not action or not endpoints.check(ep, action)[0]:
            return "That needs more than a quick answer."
        from .voice import agent

        def emit(ev):
            self._emit_voice({**ev, "endpoint": eid})
        self._agent_target(agent.directory(action), emit).queue(origin_tag(ep["name"]) + text)
        self.asked = (eid, time.monotonic())  # the agent's spoken reply comes back here
        log.info("%s: a quick question handed to %s", ep["name"], action)
        return "I'll ask Claude."

    def quick_answered(self, eid, ev):
        """Keep a quick question's answer in the endpoint's transcripts: an "answered" record after the question's
        "sent" one (transcripts.group puts them together), the reply as its prompt and how it went as its reason."""
        ep = self.endpoint(eid)
        how = [f"{ev['ms'] / 1000:.1f} s" if ev.get("ms") is not None else "failed"]
        if ev.get("searches"):
            how.append("searched the web")
        if ev.get("handoff"):
            how.append(f"handed to {ev['handoff']}")
        try:
            self.history.add(eid, ep["name"] if ep else eid, {
                "ts": round(time.time(), 2), "outcome": "answered", "text": "", "wake": "", "action": "ask",
                "seconds": None, "reason": ", ".join(how), "prompt": ev.get("reply") or ""})
            self._emit_voice({"event": "history", "endpoint": eid, "check": None})
        except Exception:  # noqa: BLE001 -- the history is best effort
            log.exception("keeping a quick answer on %s", eid)

    def ask_home(self, text, origin=None, endpoint=None):
        """The reply to a home request. A spoken timer request (schedule.parse_request) is answered here, on the endpoint
        it was said on, so timers work without Claude or Home Assistant. Otherwise the house agent (house.py) answers
        when the voice settings say "agent"; it has the schedule tools for alarms and later requests. If it can't (no
        claude, a failed or slow run), Home Assistant's Assist answers, so home control doesn't just stop.
        origin: the endpoint's name (the house agent is told; Assist gets the words as they were); endpoint: its id."""
        req = schedule.parse_request(text)
        if req is not None:
            return self.timer_request(req, endpoint)
        cfg = self.config.get()
        if cfg["voice"].get("home_mode", "agent") == "agent":
            try:
                return house.ask(text, origin=origin, endpoint=endpoint, url=places.own_home_url(cfg))
            except house.HouseError as e:
                log.warning("the house agent failed, Assist answers instead: %s", e)
        return ask(text, places.home_url(cfg))

    # -- the schedule: timers, alarms and scheduled requests

    def _endpoint_named(self, ref):
        """The endpoint a request names (id or name); none named, the one that last asked an agent something (where a
        spoken reply would go), else the first. ValueError if it names one that doesn't exist."""
        if ref:
            ep = next((e for e in self.config.get()["endpoints"] if ref in (e["id"], e["name"])), None)
            if ep is None:
                raise ValueError(f"no endpoint {ref!r}")
            return ep
        return (self.endpoint(self.asked[0]) if self.asked else None) or self.primary()

    def _prompt_target(self, ep, target):
        """The action a scheduled prompt runs as: "home" or "agent:<dir>" ("agent" is the endpoint's own agent wake
        phrase). None: agent if the endpoint may use one, else home. ValueError for anything else."""
        from .voice import agent
        t = (target or "").strip()
        if not t:
            t = "agent" if ep and endpoints.allowed(ep["permissions"], "agent:~")[0] else "home"
        if t.lower() == "home":
            return "home"
        if t.lower() == "agent":
            cfg = self.config.get()
            phrases = agent_list.phrases_for(cfg, ep) if ep else []
            found = next((w["action"] for w in phrases + cfg["voice"]["wake_phrases"] if agent.is_agent(w["action"])), None)
            if found:
                return agent_list.written(found)
            usual = agent_list.default(cfg)
            if usual is None:
                raise ValueError("no agent wake phrase to send it to: give the target as agent:<dir>")
            return agent_list.target(usual)
        if agent.is_agent(t):
            what = t.split(":", 1)[1].strip()
            if what.startswith("@"):
                if agent_list.find(self.config.get(), t) is None:
                    raise ValueError(f"there is no agent {what}")
            elif not os.path.isdir(agent.directory(t)):
                raise ValueError(f"no directory {t.split(':', 1)[1]}")
            return t
        raise ValueError(f"a scheduled prompt goes to home or agent, not {t!r}")

    def add_scheduled(self, body):
        """A new schedule entry from a request body (the API, the command, the house agent's tools): one of in (a
        duration), at (a time) or every (a rule); endpoint, label, prompt and target are optional. A prompt makes it
        an action, run as if said on the endpoint, which must be allowed to (checked again when it runs). Returns the
        entry; ValueError or PermissionError if it can't be set."""
        when = [k for k in ("in", "at", "every") if body.get(k) not in (None, "")]
        if len(when) != 1:
            raise ValueError("give exactly one of in, at, every")
        ep = self._endpoint_named(body.get("endpoint"))
        now = time.time()
        rule = duration = None
        if when[0] == "in":
            duration = body["in"] if isinstance(body["in"], (int, float)) else schedule.parse_duration(body["in"])
            if not duration or duration <= 0:
                raise ValueError(f"can't read the duration {body['in']!r}")
            due = now + float(duration)
        elif when[0] == "at":
            due = schedule.parse_at(body["at"], now)
        else:
            rule = schedule.parse_rule(body["every"])
            due = schedule.next_due(rule, now)
        prompt = str(body.get("prompt") or "").strip() or None
        action, target = "announce", None
        if prompt:
            action, target = "prompt", self._prompt_target(ep, body.get("target"))
            ok, cap = endpoints.allowed(ep["permissions"], target) if ep else (False, None)
            if not ok:
                raise PermissionError(f"{ep['name'] if ep else 'that endpoint'} can't schedule {cap or target} requests")
        kind = "action" if prompt else "timer" if when[0] == "in" else "alarm"
        if kind == "timer" and duration > schedule.MAX_TIMER_SEC:
            raise ValueError("a timer is at most 24 hours: use --at for later")
        e = self.schedule.add(kind, due, body.get("label"), ep["id"] if ep else None, ep["name"] if ep else None,
                              rule=rule, action=action, target=target, prompt=prompt,
                              duration=float(duration) if kind == "timer" else None)
        log.info("schedule %s set: %s", e["id"], schedule.summary(e))
        self._schedule_event("set", e)
        return e

    def cancel_scheduled(self, ref=None, kinds=None):
        gone = self.schedule.cancel(ref, kinds)
        for e in gone:
            log.info("schedule %s cancelled", e["id"])
            self._schedule_event("cancelled", e)
        return gone

    def _schedule_event(self, state, e, late=0, result=None):
        """Tell the pages (the HUD, the Agent and Activity tabs) what happened to an entry: set, cancelled, rang (a timer
        or alarm), ran (an action), refused (an action its endpoint may no longer do) or missed (a recurring one skipped
        after a long outage). An action sent to an agent carries its directory, so the HUD can follow the reply."""
        ev = {"event": state, "entry": e, "at": time.time(), "late": round(late or 0, 1), "text": schedule.summary(e)}
        if result:
            ev["result"] = result
        if state == "ran" and e.get("target") and e["target"] != "home":
            from .voice import agent
            ev["directory"] = agent.directory(e["target"])
        self.schedule_events.append(ev)
        self.bus.publish("schedule", ev)

    def timer_request(self, req, endpoint=None):
        """Do a spoken timer request (schedule.parse_request) said on the endpoint with this id; returns the reply."""
        if req[0] == "set":
            return schedule.set_reply(self.add_scheduled({"in": req[1], "label": req[2], "endpoint": endpoint}))
        if req[0] == "cancel":
            return schedule.cancel_reply(self.cancel_scheduled(req[1], kinds=("timer",)), req[1])
        return schedule.list_reply(self.schedule.list())

    def _speak_on(self, text, output):
        voice, speed = self.tts.default_voice()
        self.tts.submit(Job(text, voice, speed, capture=False, output=output))

    def _scheduled(self, e, late):
        """An entry is due (in the schedule's thread). A timer or alarm chimes, then says what it's for, on its endpoint's
        speaker (the first endpoint's if that's gone); it rings even if the endpoint's mic is muted, which is about
        listening. An action runs its prompt as if said on the endpoint, if the endpoint may still do that. Returns the
        result, or None when a home request's reply comes later (recorded then)."""
        ep = self.endpoint(e.get("endpoint"))
        if e.get("target"):  # the session it goes to by the settings as they are now
            e = {**e, "target": agent_list.settle(self.config.get(), e["target"])}
        output = (ep or self.primary() or {}).get("output")
        if e["action"] != "prompt":
            label = e.get("label")
            if label:  # a wake phrase said aloud would wake the mic that hears it
                for w in self.config.get()["voice"]["wake_phrases"]:
                    p = w["phrase"]
                    label = re.sub(wake_pattern.regex(p) if wake_pattern.is_pattern(p) else rf"\b{re.escape(p)}\b", "", label, flags=re.I)
                label = " ".join(label.split()) or None
            text = schedule.done_text({**e, "label": label}, late)
            log.info("schedule %s: %s (%.0f s late) on %s", e["id"], text, late, output)
            self._schedule_event("rang", e, late)
            for _ in range(RINGS):
                self.audio.chime(RING_SOUND, output)
                time.sleep(0.8)
            self._speak_on(text, output)
            return "rang"
        if ep is None:
            log.warning("schedule %s: endpoint %s is gone; not run", e["id"], e.get("endpoint"))
            self._schedule_event("refused", e, late, "the endpoint is gone")
            return "refused: the endpoint is gone"
        ok, cap = endpoints.allowed(ep["permissions"], e["target"])
        if not ok:
            log.warning("schedule %s: %s may not use %s now; not run", e["id"], ep["name"], cap)
            self._schedule_event("refused", e, late, f"{ep['name']} may not use {cap} now")
            self._speak_on("A scheduled request wasn't run: this room isn't allowed to do that any more.", ep["output"])
            return f"refused: {ep['name']} may not use {cap}"
        prompt = e["prompt"]
        if late >= 60:
            prompt += f" (This was scheduled for {schedule.clock_words(e['last_run'] - late)} and is running " \
                      f"{schedule.describe(late)} late.)"
        log.info("schedule %s: running %r on %s via %s", e["id"], prompt, ep["name"], e["target"])
        self._schedule_event("ran", e, late)
        if e["target"] == "home":
            def run():
                try:
                    reply = self.ask_home(prompt, origin=ep["name"], endpoint=ep["id"])
                except Exception as x:  # noqa: BLE001 -- said and recorded, like a spoken request's failure
                    log.exception("schedule %s: the home request failed", e["id"])
                    reply = "A scheduled request couldn't reach Home Assistant."
                    self.schedule.record(e["id"], f"error: {x}")
                else:
                    self.schedule.record(e["id"], reply)
                self._emit_voice({"event": "home", "text": prompt, "reply": reply, "endpoint": ep["id"]})
                self._speak_on(reply, ep["output"])
            threading.Thread(target=run, name=f"schedule-{e['id']}", daemon=True).start()
            return None
        from .voice import agent

        def emit(ev):
            self._emit_voice({**ev, "endpoint": ep["id"]})
        target = self._agent_target(agent.directory(e["target"]), emit)
        target.queue(origin_tag(ep["name"]) + prompt)
        self.asked = (ep["id"], time.monotonic())  # the agent's spoken reply comes back to this endpoint
        return f"sent to {agent.session_name(agent.directory(e['target']))}"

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
        companion site, the web UI, the API), so it is done here rather than in a route."""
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
        self._speak_on("Unmuted" if ep["enabled"] else "Muted", ep["output"])
        log.info("%s: announced on %s", ep["name"], ep["output"])

    def set_mute(self, on):
        self.config.update({"muted": bool(on)})
        if on:
            self.speech.audio.clear("the microphone was muted")
        for pipe in list(self.pipes.values()):
            pipe.cmds.put({"cmd": "mute", "on": bool(on)})
        log.info("microphone %s", "muted" if on else "unmuted")
        self.settings_changed()

    # -- TTS

    def stop_speaking(self, captures=True):
        """Stop what is being said and drop what is queued, on every speaker and phone: for a wake phrase, Stop speaking and the
        mute alike. It only marks the jobs, and the speech engine's own threads cut the sound, so it doesn't hold up listening.
        captures: also speech that is only written to a file. -> how many jobs it stopped."""
        return self.tts.stop_all(captures)

    def set_speaking_muted(self, on):
        """Pause speaking output on every endpoint, or play it again. What is being said stops at once, and nothing said while
        it is paused is kept for later: tts.TTS.submit skips it. A phone's speech is dropped too, also what is held for a page
        that isn't open, or was just sent to it."""
        self.config.update({"speaking_muted": bool(on)})  # first: from here on submit refuses
        if on:
            self.stop_speaking(captures=False)
            for sink in list(self.web_sinks.values()):
                sink.cut()
        log.info("speaking output %s", "muted" if on else "unmuted")
        self.settings_changed()

    def speaking(self):
        return any(not j.capture for j in list(self.tts.live))

    def log_change(self, what, changes):
        log.info("%s changed: %s", what, json.dumps(changes)[:300])

    # -- status

    def status(self):
        cfg = self.config.get()
        audio = self.audio.status()
        v = cfg["voice"]
        eps = [{**ep, "running": ep["id"] in self.pipes and (self.pipe_trouble(ep["id"]) or {}).get("retry_in") is None, "voice": self.ep_voice.get(ep["id"]),
                "state": {"input": aud["input"], "output": aud["output"], "echo": aud["echo"]}, "level": aud["level"]}
               for ep, aud in zip(cfg["endpoints"], audio["endpoints"])]
        return {
            "service": {"version": __version__, "pid": os.getpid(), "started": self.started,
                        "uptime": round(time.time() - self.started, 1)},
            "tts": {"ready": self.tts.ready.is_set(), "mute": self.tts.mute, "queued": self.tts.queued(),
                    "speaking": self.speaking(), "speaking_muted": cfg["speaking_muted"], "voice": cfg["tts"], "load_error": str(self.tts.load_error or "") or None},
            "voice": {**self.voice_state, "loaded": self.models is not None, "enabled": v["enabled"],
                      "muted": cfg["muted"], "wake_phrases": v["wake_phrases"],
                      # for the Settings page, in the same order: a wording to say, and what a pattern hears (none: a plain phrase)
                      "wake_hears": [{"say": wake_pattern.example(p), "hears": wake_pattern.spoken(p) if wake_pattern.is_pattern(p) else []}
                                     for p in (w["phrase"] for w in v["wake_phrases"])],
                      "submit_word": v["submit_word"], "auto_submit": v["auto_submit"],
                      "agent_window": v["agent_window"], "terminal": v["terminal"],
                      "terminals": launch_terminals(), "sounds": SYSTEM_SOUNDS},
            "endpoints": eps,
            "audio": audio,
            "permissions": permissions(),
            "hold_key": self.hold_key.info(),
            "agents": agent_list.info(cfg, self.__dict__["schedule"].list() if "schedule" in self.__dict__ else ()),
            "speech": self.speech.info(),
            "config": cfg,
        }

    def health(self):
        return {"ready": self.tts.ready.is_set(), "mute": self.tts.mute, "queued": self.tts.queued(),
                "voice": self.voice_state.get("state"), "muted": self.config.get()["muted"],
                "speaking_muted": self.config.get()["speaking_muted"]}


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
