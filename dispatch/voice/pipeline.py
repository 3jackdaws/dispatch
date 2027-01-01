"""Voice input: wake phrases, speech-to-text, typing into apps and Claude Code sessions.

The microphone blocks come from the audio engine (opened and watched by name), and events go to the service's bus.
"""
import math
import queue
import re
import secrets
import threading
import time

from .. import check as compare
from .. import echo, endpoints, judge, prompt_meta, rules, speech_models
from ..log import get
from . import session_commands, wake_pattern
from .dictation import AutoSubmit, Commands, Dictation, TalkButton, first_question, punctuate, wake_phrase
from .speaker import THRESHOLD, WAKE_THRESHOLD, Gate
from .targets import Targets

log = get("pipeline")

SAMPLE_RATE = 16000
BLOCK = 2560  # 160 ms = 5 Silero VAD frames
VAD_FRAME = 512
BLOCK_SEC = BLOCK / SAMPLE_RATE
PREROLL_BLOCKS = 3  # speech starts a little before the VAD notices
MAX_PHRASE_SEC = 30  # the model was trained on clips up to 40 s
WAKE_WINDOW_SEC = 3.0  # while idle, the wake phrase is checked in the most recent part of the utterance
WAKE_OVERLAP_SEC = 0.5  # more than that, so a wake phrase on the edge of the window isn't cut in half
WAKE_WINDOW_BLOCKS = math.ceil((WAKE_WINDOW_SEC + WAKE_OVERLAP_SEC) / BLOCK_SEC)
RELEASE_TAIL_SEC = 0.3  # keep hearing this long after the talk button is let go: the last word trails off
KEY_LOST_SEC = 5.0  # a held key that the menu bar's process says nothing of for this long: that process is gone or stuck
KEY_BEHIND_SEC = 2.0  # a let-go key's prompt waits at most this long for the last of its audio
WAKE_RACE_SEC = 1.5  # the same wake phrase heard on two room mics this close together is one race (WakeRace)
HEARD_WAKE = "heard the wake phrase"  # what started listening, for the state event and by_voice
HAIKU_WORDINGS = 12  # of a wake phrase that is a pattern, this many are named to Haiku
IN_PROMPT = {"dictated", "woke", "empty", "held"}  # outcomes of phrases that are part of the prompt being dictated
JUDGED = IN_PROMPT | {"other-voice"}  # what the Haiku check reads: other voices too, as a TV that goes on talking says a lot
FOREIGN_PREROLL_BLOCKS = 6  # between phrases, in a voice that isn't enrolled: kept, as the speaker may have started in it
RESUME_BLOCKS = 5  # an enrolled voice judged again after a cut: its speech began about this long before (half the window)
ENROLL_LIMIT_SEC = 60  # an enrollment that hasn't heard enough speech by then gives up

SOUNDS = {"wake": "Tink", "submit": "Glass", "sleep": "Bottle", "hold": "Pop"}  # the settings change the submit sound


# What Canary-Qwen answers its prompt ("Transcribe the following: <audio>") with when the audio is a click or a breath:
# the word on its own, never a phrase of the speaker's (Parakeet heard nothing, or a filler, in every one kept).
PROMPT_ECHO = re.compile(r"\s*transcript(ion)?\s*[.:!]?\s*", re.I)


def not_an_echo(text):
    """A transcription without Canary's echo of its own prompt: "" when that's all it is."""
    return "" if PROMPT_ECHO.fullmatch(text) else text


def mic_allowed():
    """Whether macOS lets this process (or the app responsible for it) use the microphone."""
    import ctypes as C
    objc = C.CDLL("/usr/lib/libobjc.A.dylib")
    av = C.CDLL("/System/Library/Frameworks/AVFoundation.framework/AVFoundation")
    objc.objc_getClass.restype = objc.sel_registerName.restype = C.c_void_p
    msg = C.CFUNCTYPE(C.c_long, C.c_void_p, C.c_void_p, C.c_void_p)(("objc_msgSend", objc))
    status = msg(objc.objc_getClass(b"AVCaptureDevice"), objc.sel_registerName(b"authorizationStatusForMediaType:"),
                 C.c_void_p.in_dll(av, "AVMediaTypeAudio").value)
    return status == 3  # AVAuthorizationStatusAuthorized


class Claim:
    """One endpoint's wake in a WakeRace: its pipeline, its level, when it was heard. lost: a louder endpoint heard the
    same wake phrase in the race, so this one stands down."""

    def __init__(self, pipe, level, at):
        self.pipe, self.level, self.at, self.lost = pipe, level, at, False


class WakeRace:
    """The wakes that room microphones hear at about the same time. The same wake phrase heard on several endpoints
    within `window` seconds is one race, and the loudest endpoint keeps it. A wake is claimed when it is heard, so a
    session starts at once (no delay before the first room's chime); a louder claim that comes later stands the quieter
    sessions down (their pipelines get "race-lost"). A winner's sending waits out the window (settle), so a louder room
    that wakes late can still take the wake before anything is sent or typed. Phones are not in the race (service.py)."""

    def __init__(self, window=WAKE_RACE_SEC, now=time.monotonic, sleep=time.sleep):
        self.window, self.now, self.sleep = window, now, sleep
        self.lock = threading.Lock()
        self.live = []  # the claims that haven't lost and are still within the window

    def claim(self, pipe, level, said):
        """pipe heard the wake phrase `said` at `level` (see VoiceInput.stats). Returns pipe's Claim, lost if a louder
        claim is live (a tie goes to the one already heard). A louder claim stands the live quieter ones down. One INFO
        line for each endpoint that loses."""
        t = self.now()
        with self.lock:
            self.live = [c for c in self.live if t - c.at < self.window and c.pipe is not pipe]
            mine = Claim(pipe, level, t)
            louder = max(self.live, key=lambda c: c.level, default=None)
            if louder is not None and louder.level >= level:
                mine.lost = True
                log.info("wake race for %r: kept %s (level %.4f) over %s (level %.4f)", said, louder.pipe.name,
                         louder.level, pipe.name, level)
                return mine
            for c in self.live:
                c.lost = True
                c.pipe.cmds.put({"cmd": "race-lost"})
                log.info("wake race for %r: kept %s (level %.4f) over %s (level %.4f)", said, pipe.name, level,
                         c.pipe.name, c.level)
            self.live = [mine]
            return mine

    def settle(self, claim):
        """Whether claim still stands once its window has passed: waits out the rest of the window first."""
        if claim.lost:
            return False
        left = claim.at + self.window - self.now()
        if left > 0:
            self.sleep(left)
        return not claim.lost

    def settling(self, claim):
        """Whether claim is still in its window, or has lost: typing waits until the race is over."""
        return claim.lost or self.now() - claim.at < self.window


class Models:
    """The speech models, loaded once and shared by every endpoint's pipeline: the main model (speech.Speech), used one
    call at a time, which can be switched while the pipelines run. The voice detector keeps state while it listens, so each
    pipeline gets its own (vad())."""

    def __init__(self, progress, speech=None):
        progress.stage("libraries")
        import numpy as np
        import torch
        from silero_vad import load_silero_vad

        from .speech import Speech

        self.np, self.torch, self.load_vad = np, torch, load_silero_vad
        progress.stage("detector")
        self.load_vad()
        self.speech = speech or Speech()
        self.speech.start(progress.stage)
        # The speaker model (speaker.py): if it fails to load, prompts end on silence alone, as without it
        from .speaker import Embedder, Voices
        self.voices, self.speaker = Voices(), None
        progress.stage("speaker")
        try:
            self.speaker = Embedder()
            log.info("speaker model loaded: %d enrolled voice(s)", len(self.voices))
        except Exception:  # noqa: BLE001 -- dictation must not depend on it
            log.exception("the speaker model did not load: prompts end on silence alone")
        progress.stage("warmup")
        self.transcribe(np.random.randn(SAMPLE_RATE).astype(np.float32) * 0.01)  # warm up kernels
        progress.done()

    def transcribe(self, audio):
        return self.speech.transcribe(audio)[0]

    def hear(self, audio):
        """(the text, the repo of the model that wrote it): the main model may be switched between two calls."""
        return self.speech.transcribe(audio)

    def vad(self):
        return self.load_vad()


class VoiceInput:
    # Set by __init__; the class defaults let a pipeline built without it (the tests) run with nothing kept.
    keep = None  # keep(record) saves a finished phrase's record (the transcript history, see record)
    endpoint = None  # the endpoint's id, for the audio it keeps
    kept_audio = None  # the audio of the latest prompts to Claude, for a second opinion (kept_audio.KeptAudio); None: none is kept
    can_ask = None  # can_ask() -> whether an agent can have a second opinion (a backup model is chosen); None: it can't
    wrote = None  # the repo of the model that wrote the latest transcription
    action = None  # the action of the wake phrase dictation is going to (None: the app in front)
    wake_said = ""  # the wake phrase last heard, as said
    refusal = None  # (said, action, capability) of the wake phrase refused in the phrase being finished
    talk_action = None  # a web endpoint's hold-to-talk target (endpoints.talk_target); None: the dial's (the app in front)
    hold_active = False  # a hold from the page is under way: released, what is dictated is sent (hold_up)
    hold_started = False  # the hold itself started listening (it wasn't already): a tap of it is dropped (hold_cancel)
    key = None  # {"seen", "up"}: a hold of the endpoint's talk key (hold_key.py), until what it said is sent
    key_speech = None  # what is said to the endpoint whose key is held (held.Held), shared by all: the others leave it out
    said_to = None  # the room that a wake phrase in this utterance was said to, with its key held
    race = None  # the WakeRace this room endpoint's wakes are settled in (None: not in one, as a phone's)
    claim = None  # the Claim of the wake phrase being listened for (None: none, or the dial's or talk button's)
    clips = ()  # (phrase id, audio) of the phrases in the prompt being dictated, while audio is kept
    gate = None  # whose voice it is (speaker.Gate): speech in a voice not enrolled doesn't keep a prompt open
    false_wake_rules = False  # the false-wake rules (rules.py) apply here: a room's microphone, with the setting on
    haiku = None  # the Haiku check (judge.Judge) of prompts the rules flag, shared by the endpoints; None: there is none
    haiku_check = "off"  # what it does: "off", "log" (its verdict goes on the record, nothing else) or "drop"
    trial = None  # the check of the prompt being dictated (judge.Trial), if it has one
    note_check = None  # note_check(heard id, result) adds the check to the prompt's record, once it is in
    by_voice = False  # a wake phrase started this listening (not the dial or a talk button): the rules apply to it
    spoken = None  # spoken(at) -> the sentences Dispatch has been saying since then, on any speaker (echo.Spoken.since)
    maybe_own = False  # some of the prompt may be Dispatch's own voice: it is sent with a mark
    wakes = ()  # the texts of the finished phrases with a wake phrase, since listening started
    stop_speech = None  # stop_speech() stops what Dispatch is saying, on every speaker, and doesn't wait (Service.stop_speaking)
    stop_on_wake = True  # do that when listening starts (the stop_on_wake setting)
    speaker_wake = False  # a wake phrase must be in an enrolled voice too (the speaker_wake setting)
    enrolling = None  # an enrollment under way (see enroll)
    listen = None  # the id of this listening, from its wake to where it ends (None: not listening): what a page's Send names
    sending = None  # a page's Send for this listening: {"listen", "at", "done": [callbacks]}, until the last word is in (send_heard)

    def __init__(self, args, emit, mic, models, target=None, play=None, say=None, permit=None, keep=None, race=None):
        """One endpoint's voice input. args: its voice settings (see Service.voice_for); mic: the endpoint's microphone
        (audio.Mic); models: the shared Models; play(sound) plays a system sound on the endpoint's speaker (None: silent);
        say(text) speaks a reply there; permit(action) -> (allowed, capability) for what the endpoint may start; keep(record)
        saves each finished phrase (see record); race: the WakeRace the endpoint's wakes are settled in (None: none).
        Nothing is allowed unless permit says so."""
        self.np, self.torch = models.np, models.torch
        self.args, self.emit, self.mic = args, emit, mic
        self.name = args.name
        self.say = say or (lambda text: None)
        self.keep = keep
        self.race = race
        self.permit = permit or (lambda action: (False, endpoints.capability(action)))
        self.sounds = dict(SOUNDS)
        self.chime = (lambda name: play(self.sounds[name], name)) if play else (lambda name: None)
        self.commands = Commands([wake_phrase(w) for w in args.wake], args.submit_word)
        self.target = target or Targets(emit, args.terminal, args.agent_window * 60)
        self.dictation = Dictation(self.target)
        self.audio = mic.blocks  # the microphone's blocks (queue depth = how far behind we are)
        self.asr = models
        self.cmds = queue.Queue()
        self.enabled, self.muted = True, False  # voice input on (the web UI's setting), and the mic muted from the menu
        self.vad = models.vad()
        self.gate = Gate(getattr(models, "speaker", None), getattr(models, "voices", None))
        self.preroll = []
        self.new_phrase()
        self.listening = False
        self.wake_on = None  # listening for the wake phrase; None until the first wake command (on, by default)
        self.talk = TalkButton()
        self.stop_at = None  # the talk button was let go after a hold: stop listening then
        self.last_activity = self.last_speech = time.monotonic()
        self.auto = AutoSubmit(args.auto_submit)
        self.held = False  # "hold on" was said: no auto-submit until the submit word
        self.counting = False  # the auto-submit countdown has started
        self.set_state("idle")

    # -- state

    def set_state(self, state, reason="", **more):
        self.emit({"event": "voice", "state": state, "reason": reason, **more})

    def wake(self, how, action=None, claim=None, woke=""):
        """Start listening, typing where action says (see AppTarget.aim). claim: the wake's Claim in its race, if any.
        woke: the transcript the wake phrase was heard in."""
        if not self.permit(action)[0]:  # every caller checks first (for_prompt, allowed_dial); this is the last check
            return
        self.action, self.claim = action, claim
        self.by_voice, self.wakes, self.maybe_own = how == HEARD_WAKE, [], False
        self.start_trial(woke)
        if not self.dictation.phrases:
            self.clips = []  # those of a prompt given up on (it timed out) aren't part of this one
        if self.target.aim(action):
            self.dictation.forget()
        self.listening, self.listen = True, secrets.token_hex(6)
        self.listen_from = len(self.phrase) if self.in_speech else 0  # a cut never takes the words that woke it
        if self.gate is not None:
            self.gate.verdict = None  # judged afresh, on the speech that woke it
        self.held = False
        self.last_speech = time.monotonic()
        self.ignored = False  # a phrase already under way counts now
        self.last_activity = time.monotonic()
        self.chime("wake")
        where = self.target.agent_dir()
        self.set_state("listening", how, listen=self.listen, **({"agent": where} if where else {}))

    def heard_wake(self):
        """Something started listening (a wake phrase, the dial or the talk button): what Dispatch is saying stops. Called as
        soon as the wake phrase is heard, not when the phrase is done."""
        if self.stop_on_wake and self.stop_speech is not None:
            self.stop_speech()

    def start_trial(self, woke):
        """Have Haiku ready to judge the prompt that starts here, if the rules flag it (judge.py): only one that a wake
        phrase started on a room's microphone."""
        self.end_trial()
        if self.by_voice and self.false_wake_rules and self.haiku is not None and self.haiku_check != "off":
            self.trial = self.haiku.start(woke, self.commands.wake_spans,
                                          [said for w in getattr(self.args, "wake", ())
                                           for said in wake_pattern.spoken(wake_phrase(w)[0], "<any word>")[:HAIKU_WORDINGS]])

    def end_trial(self):
        """Listening is over: a check with nothing sent to judge stops."""
        if self.trial is not None:
            self.trial.end()
            self.trial = None

    def sleep(self, reason, chime=True):
        self.listening, self.listen = False, None
        self.end_trial()
        self.stop_countdown()
        if chime:
            self.chime("sleep")
        self.set_state("idle", reason)

    def stop(self, reason):
        """Stop listening, keeping what was being said."""
        self.stop_at = None
        if self.key is not None:  # muted, or stopped by hand, while the key is held: not to be sent with a later prompt
            self.key_drop(reason)
        if self.in_speech:
            self.finish_phrase()
        if self.listening:  # (saying "submit" already stopped it)
            self.sleep(reason)

    def new_phrase(self):
        self.phrase = []
        self.total = 0  # samples heard in this utterance (phrase may hold only the recent part of it)
        self.in_speech = False
        self.silence = 0.0
        self.last_partial_len = 0
        self.has_wake = False  # the phrase contains the wake phrase: drop it and what came before
        self.refused = False  # the phrase held a wake phrase this endpoint may not use (refused once, see for_prompt)
        self.refusal = None  # that wake phrase, as (said, action, capability), for the record (see finish_phrase)
        self.said_to = None
        self.own = None  # (text, wake phrase, its action, audio) where Dispatch's own voice said a wake phrase in this utterance
        self.woke_here = False  # this utterance's wake phrase is what started listening
        self.ignored = False  # wake is off: don't transcribe the utterance
        self.vad_peak = 0.0  # the highest VAD probability heard in this utterance (for the wake log)
        self.cuts = []  # [start, end) blocks of the phrase in a voice that isn't enrolled (end None: still going on)
        self.voiced = []  # the phrase's blocks that count as speech (an enrolled voice, or not judged yet), by index
        self.judged = False  # the speaker gate judged some of this phrase
        self.match = None  # (voice, similarity, enrolled) of the phrase's best judgement as an enrolled voice, or its last
        self.wake_voice = None  # (voice, similarity) of a wake phrase refused as not an enrolled voice (speaker_wake)
        self.listen_from = 0

    def show(self, partial=""):
        if self.race is not None and self.claim is not None and self.race.settling(self.claim):
            return  # a wake still in its race types nothing; catch_up types it once the race is over
        self.dictation.render(partial)
        where = self.target.agent_dir() if self.listen else None
        self.emit({"event": "transcript", "text": self.dictation.committed(), "partial": punctuate(partial),
                   **({"listen": self.listen} if self.listen else {}), **({"agent": where} if where else {})})

    # -- speech

    def transcribe(self):
        audio = self.kept()
        return self.heard_in(audio) if len(audio) >= SAMPLE_RATE // 4 else ""

    def heard_in(self, audio):
        """The main model's text of audio. Which model wrote it is kept (wrote)."""
        text, self.wrote = self.main_text(audio)
        return text

    def main_text(self, audio):
        """(The main model's text of audio, less Canary's echo of its own prompt; the model that wrote it, or None)."""
        hear = getattr(self.asr, "hear", None)
        text, wrote = hear(audio) if hear is not None else (self.asr.transcribe(audio), None)
        model = speech_models.BY_REPO.get(wrote)
        return (text if model is not None and not model.prompt_echo else not_an_echo(text)), wrote

    def kept(self):
        """The phrase's audio without its cuts (the parts in a voice that isn't enrolled)."""
        keep, at = [], 0
        for start, end in self.cuts:
            keep += self.phrase[at:start]
            at = len(self.phrase) if end is None else end
        keep += self.phrase[at:]
        return self.np.concatenate(keep) if keep else self.np.zeros(0, self.np.float32)

    def gate_on(self):
        """Whether speech in a voice that isn't enrolled is left out. Not while a phone's talk button is held: holding it
        is intent enough, and the phone's microphone sounds unlike the room mics the voices were enrolled on (its
        owner's speech scored far under the threshold and was dropped while the page showed it)."""
        return self.gate is not None and self.gate.on() and not self.hold_active

    def stats(self):
        """Seconds of speech in the utterance, its level (RMS) and the VAD's peak, for the wake log, and the loudest
        block's level (the RMS of one 160 ms block), which a WakeRace compares. The loudest block is this microphone's
        loudest speech: unlike the RMS of the whole utterance, it doesn't change with the silence around the phrase or
        with how much of the utterance a partial has heard."""
        level = float(self.np.sqrt(self.np.mean(self.np.square(self.np.concatenate(self.phrase))))) if self.phrase else 0.0
        loudest = max((float(self.np.sqrt(self.np.mean(self.np.square(b)))) for b in self.phrase), default=0.0)
        return self.total / SAMPLE_RATE, level, self.vad_peak, loudest

    def race_lost(self):
        """A louder room heard the wake phrase this endpoint is listening for (WakeRace): it stands down for it."""
        return self.claim is not None and self.claim.lost

    def began(self):
        """When the audio of the utterance starts (time.time())."""
        return time.time() - len(self.phrase) * BLOCK_SEC

    def own_voice(self, text, since):
        """text against what Dispatch was saying since then (echo.Match), or None: it was silent, or the rules are off."""
        said = self.spoken(since) if self.false_wake_rules and self.spoken is not None else None
        return echo.Match(text, said) if said else None

    def held_match(self, text, since):
        """text against what was said since then to another endpoint, whose key was held (held.Match), or None. Not while this
        one's own talk button is held: somebody means it."""
        if self.key_speech is None or self.hold_active:
            return None
        ago = time.time() - since + self.audio.qsize() * BLOCK_SEC
        return self.key_speech.match(self, text, ago, lambda blocks: self.main_text(self.np.concatenate(blocks))[0])

    def find_wake(self, text, final, since, audio):
        """(Commands.match for the wake phrase in text, or None; whether it may be Dispatch's own voice). One that Dispatch
        said itself is passed over (own keeps it, for the record), and one said to another endpoint with its key held (said_to
        keeps which), for one that somebody says over it. Too little heard to
        tell: a partial waits for more, and a finished phrase counts."""
        anywhere = self.has_wake or not self.listening
        found = self.commands.match(text, anywhere)
        match = self.own_voice(text, since) if found is not None and anywhere else None
        held = self.held_match(text, since) if found is not None and anywhere else None
        while found is not None and (match is not None or held is not None):
            count = len(compare.normalise(found[1]))
            start = len(compare.normalise(text)) - len(compare.normalise(found[2])) - count
            skip = {len(compare.normalise(found[1][:at])) for at in found.any_words}
            if held is not None and held.wake(start, count, skip):
                self.said_to = held.room
                found = self.commands.match(found[2])
                continue
            whose = match.wake(start, count, skip) if match is not None else ""
            if whose == "" or whose == "unsure" and final:
                return found, whose == "unsure"
            if whose == "own" and self.own is None:
                log.info("not a wake on %s: %r is Dispatch's own voice, transcript %r", self.name, found[1], text[:300])
                self.own = (text, found[1], found[0], audio if audio is not None else self.kept())
            found = None if whose == "unsure" else self.commands.match(found[2])
        return found, False

    def for_prompt(self, text, final=False, stats=None, audio=None, since=None):
        """The part of a transcript that belongs in the prompt, or None; wakes up on the wake phrase. stats, audio, since:
        the utterance's (see stats, kept, began) when they have already been taken, e.g. after the phrase was cleared."""
        found, unsure = self.find_wake(text, final, self.began() if since is None else since, audio)
        if found is not None:
            action, said, rest = found
            ok, cap = self.permit(action)
            if not ok:  # nothing runs: no hook, no typing, no session; said once per phrase, as above
                self.refusal = (said, action, cap or "an action nothing knows")
                if not self.refused:
                    self.refused = True
                    self.refuse(said, action, cap)
                return None
            if not self.has_wake and not self.listening and not self.wake_voice_ok(audio):
                return None
            self.wake_said, self.action = said, action
            if not self.has_wake:  # once per phrase: partials that repeat it don't run the hook again
                secs, level, peak, loudest = stats or self.stats()
                log.info("wake on %s: %r as %r, phrase ends at character %d of %d, %.1f s of speech, "
                         "level %.4f, vad peak %.2f, transcript %r", "the final" if final else "a partial", said,
                         action, len(text) - len(rest), len(text), secs, level, peak, text[:300])
                self.has_wake = True  # (set first: a partial that repeats the wake phrase doesn't claim it again)
                if self.key is not None:
                    loudest = math.inf  # a key held for this room says which room is meant
                self.claim = self.race.claim(self, loudest, said) if self.race is not None else None
                if self.race_lost():  # a louder room heard it first: nothing runs here (no hook, no chime, no session)
                    return None
                self.heard_wake()
            if self.race_lost():
                return None
            if not self.listening:  # (said again while listening, it's just left out)
                self.wake(HEARD_WAKE, action, self.claim, text)
                self.woke_here = True
            self.maybe_own = self.maybe_own or unsure
            return rest
        if self.has_wake:
            return None  # a partial that lost the wake phrase; wait for a better one
        return text if self.listening else None

    def wake_voice_ok(self, audio=None):
        """Whether a wake phrase being heard may wake: with speaker_wake on, it must be in an enrolled voice. Judged once
        per phrase (Gate.judge_wake: against the wake-word samples if there are any, else the utterance heard so far as
        speech), with speaker_wake off too, for the record (about 10 ms a wake). Too little audio, or a failed
        judgement, counts as enrolled."""
        if not self.gate_on():
            return True
        if self.wake_voice is None:
            ok, who, score, by = self.gate.judge_wake(audio if audio is not None else self.kept())
            self.wake_voice = (ok is not False, who, score, by)
            if ok is False and self.speaker_wake:
                log.info("not a wake on %s: the wake phrase isn't in an enrolled voice (closest %s, %.2f by its %s "
                         "samples)", self.name, who, score, by)
        return self.wake_voice[0] or not self.speaker_wake

    def wake_info(self):
        """The wake phrase's own judgement for the record: {voice, score, enrolled, by}, or None if it had none."""
        if self.wake_voice is None or self.wake_voice[2] is None:
            return None
        ok, who, score, by = self.wake_voice
        return {"voice": who, "score": round(score, 2), "enrolled": bool(ok), "by": by}

    def refuse(self, said, action, cap):
        """A wake phrase this endpoint may not use: the refusal is said here and logged, and nothing else happens."""
        log.warning("refused on %s: %r (%s) needs %s, which this endpoint doesn't have", self.name, said, action,
                    cap or "an action nothing knows")
        self.emit({"event": "refused", "message": f"{self.name}: {said!r} refused ({cap or 'unknown action'})",
                   "capability": cap})
        self.say(endpoints.REFUSALS.get(cap, endpoints.REFUSALS[None]))

    def allowed_dial(self):
        """The dial and the talk button type into the app in front: the endpoint must be allowed to type."""
        return self.allowed_talk(None)

    def allowed_talk(self, action):
        """Whether a talk button press may start listening on this action (None: the app in front, the dial's). A
        refused press is said like a refused wake phrase."""
        ok, cap = self.permit(action)
        if not ok:
            self.refuse("the dial or talk button" if action is None else "the talk button", action, cap)
        return ok

    def hold_down(self, action=None):
        """The phone's talk button went down (a web endpoint, browser.py): listen on its talk action, as a wake phrase
        would. Holding while already listening (continuous listening, say) just carries on with it. action: the
        keyboard's (key_down)."""
        action = action or self.talk_action
        self.hold_active = True
        if self.listening:
            return
        if not self.allowed_talk(action):
            self.hold_active = False
            return
        self.hold_started = True
        self.stop_at = None
        self.heard_wake()
        self.wake("talk button", action)

    def hold_up(self):
        """The phone's talk button was let go after a hold: what was dictated is sent now, and listening stops (wake
        phrases still work after it, if continuous listening is on). The page waits a moment before it says so, so the
        last of the speech is in."""
        if not self.hold_active:
            return
        self.hold_active = self.hold_started = False
        if self.listening or self.in_speech:
            self.submit(how="released", by_hand=True)

    def hold_cancel(self):
        """A tap of the talk button (the page's short press). It starts nothing and sends nothing: a hold that started
        listening stops, and what it heard in this tap is dropped."""
        self.hold_active, started = False, self.hold_started
        self.hold_started = False
        if started:
            self.new_phrase()
            self.sleep("tap", chime=False)  # the wake chime (or none) says what the tap did

    def send_heard(self, listen, done):
        """A page's Send button (the companion site's text box, while it shows what this endpoint hears): what is dictated in
        that listening goes out now, as when a talk button is let go (hold_up), once the last word is in. listen: its id;
        done(outcome) is called once, from this pipeline's thread: "sent", "command" (it was a session command), "empty"
        (nothing was heard), "dropped" (it couldn't be sent), or "over": that listening had ended, and nothing was done."""
        if not listen or listen != self.listen:
            return done("over")
        if self.sending is not None and self.sending["listen"] == listen:
            return self.sending["done"].append(done)  # tapped twice, or on two pages: one prompt
        self.sending = {"listen": listen, "at": time.monotonic() + RELEASE_TAIL_SEC, "done": [done]}

    def send_check(self):
        """A page's Send, looked at between blocks. What ended by itself meanwhile (the submit word, a mute) isn't sent again,
        and a newer listening isn't touched."""
        now, asked = time.monotonic(), self.sending
        if asked["listen"] == self.listen and (now < asked["at"] or not self.audio.empty() and now < asked["at"] + KEY_BEHIND_SEC):
            return
        outcome = "over"
        try:
            if asked["listen"] == self.listen:
                outcome = "dropped"  # (if it fails)
                if self.key is not None:  # a key or talk button held for it: letting go later sends nothing more
                    self.key_over()
                self.hold_active = self.hold_started = False
                outcome = self.submit(how="sent from the page", by_hand=True)
        finally:
            self.send_over(outcome)

    def send_over(self, outcome):
        asked, self.sending = self.sending, None
        for done in asked["done"] if asked else ():
            done(outcome)

    def key_down(self, action, at):
        """The keyboard's talk key (hold_key.py) is held on this room's microphone: the same hold as the phone's. It was
        pressed at `at` (time.time()), a moment ago, as a tap isn't told; what was said since is in the prompt."""
        if self.key is not None:
            self.key_sent()  # the one before it, let go just now
        if self.muted or not self.enabled or self.enrolling is not None:
            return
        if not self.listening and self.in_speech and self.permit(action)[0]:
            self.since_press(at)
        self.hold_down(action)
        if self.hold_active:
            self.key = {"seen": time.monotonic(), "up": None}
            if self.key_speech is not None:
                since = math.ceil(max(0.0, time.time() - at) / BLOCK_SEC) + PREROLL_BLOCKS
                self.key_speech.begin(self, (self.phrase if self.in_speech else self.preroll)[-since:])

    def since_press(self, at):
        """Leave out of the utterance under way what was heard before the key was pressed, less the preroll. The blocks
        that are still to be read are the newest."""
        since = max(0.0, time.time() - at - self.audio.qsize() * BLOCK_SEC)
        kept, silence = self.phrase[-(math.ceil(since / BLOCK_SEC) + PREROLL_BLOCKS):], self.silence
        self.new_phrase()
        if silence >= since:  # somebody spoke before it, and nobody since
            self.preroll = kept[-PREROLL_BLOCKS:]
            return
        self.phrase, self.total = kept, sum(len(b) for b in kept)
        self.in_speech, self.silence = True, silence

    def key_check(self):
        """The hold of the talk key, looked at between blocks: let go, its prompt is sent once the last word is in."""
        now, up = time.monotonic(), self.key["up"]
        if up is not None:
            if now >= up and (self.audio.empty() or now >= up + KEY_BEHIND_SEC):
                self.key_sent()
        elif now - self.key["seen"] > KEY_LOST_SEC:
            self.key_drop("the app that watches the key stopped answering")

    def key_over(self):
        self.key = None
        if self.key_speech is not None:
            self.key_speech.end(self)

    def key_sent(self):
        self.key_over()
        self.hold_up()

    def key_drop(self, reason):
        """The hold of the talk key ends and nothing is sent. What was said is on the transcript record; listening that a
        wake phrase started goes on."""
        self.key_over()
        self.hold_active, started = False, self.hold_started
        self.hold_started = False
        if not (started and self.listening):
            return
        if self.in_speech:
            text = self.for_prompt(self.transcribe())
            self.new_phrase()
            if text:
                self.dictation.phrases.append(text)
        log.info("on %s: the held key's prompt is dropped: %s", self.name, reason)
        if text := self.dictation.committed():
            self.record("cancelled", reason=reason, prompt=text)
        if self.action == "type":
            self.dictation.forget()  # typed already, and the keyboard is in use: taking it back could take other text
        else:
            self.dictation.clear()
        self.show()
        self.sleep(reason)

    def finish_phrase(self):
        ignored, has_wake, refused, refusal = self.ignored, self.has_wake, self.refused, self.refusal
        foreign = not ignored and bool(self.phrase) and self.foreign()
        wake_voice, voice = self.wake_voice, self.voice_info()
        own, woke_here, since, said_to = self.own, self.woke_here, self.began(), self.said_to
        t_end = time.monotonic()
        if foreign:  # all of it in a voice that isn't enrolled: transcribed only for the record
            text = self.heard_in(self.np.concatenate(self.phrase))
        else:
            text = None if ignored or not self.phrase else self.transcribe()
        t_text = time.monotonic()
        stats = self.stats() if text is not None else None
        audio = self.kept() if text is not None else None
        clip = audio if self.keeps_audio() and not foreign else None  # for a second opinion
        wrote = {"model": self.wrote} if self.wrote else {}
        self.new_phrase()
        self.vad.reset_states()
        if text is None:
            return
        if foreign:
            log.info("on %s: a phrase in a voice that isn't enrolled (closest %s), dropped: %r", self.name,
                     voice and voice["voice"], text[:300])
            self.record("other-voice", {"text": text, "wake": "", "action": self.action, "seconds": round(stats[0], 2),
                                        "speaker": voice, **wrote}, reason="not an enrolled voice")
            return
        self.has_wake, self.refused, self.refusal, self.wake_voice = has_wake, refused, refusal, wake_voice
        self.own, self.woke_here = own if not has_wake else None, woke_here
        heard = text
        text = self.for_prompt(heard, final=True, stats=stats, audio=audio, since=since)
        own, woke_here = self.own if text is None else None, self.woke_here
        said_to = self.said_to or said_to if text is None else None  # (a partial may have passed it over)
        self.own, self.woke_here, self.said_to = None, False, None
        # what the record of this phrase says (see record): read before has_wake is cleared
        wake = self.wake_info() if self.has_wake else None
        if wake is not None:  # the phrase's voice, and its wake phrase's own judgement
            voice = {**(voice or {k: wake[k] for k in ("voice", "score", "enrolled")}), "wake": wake}
        info = {"text": heard, "wake": self.wake_said if self.has_wake else "", "action": self.action,
                "seconds": round(stats[0], 2), "clip": clip, **wrote, **({"speaker": voice} if voice else {})}
        wake_voice, self.wake_voice = self.wake_voice, None
        refusal, self.refusal = self.refusal or refusal, None  # (a partial may have seen the refused phrase)
        self.has_wake = self.refused = False
        if refusal is not None:
            said, action, cap = refusal
            self.record("refused", {**info, "wake": said, "action": action}, reason=cap)
            return
        if has_wake and self.race_lost():  # a louder room heard this wake phrase (WakeRace): the phrase is theirs
            self.record("ignored", info, reason="a louder room heard the wake phrase")
            return
        if said_to is None and self.listening and not info["wake"] and (match := self.held_match(heard, since)) and match.all():
            said_to = match.room
        if said_to is not None:
            log.info("on %s: said to %s, whose key was held, and left out: %r", self.name, said_to, heard[:300])
            self.record("ignored", {**info, "wake": ""}, reason=f"said to {said_to}, whose key was held")
            if self.listening:
                self.show()
                if woke_here and not self.dictation.phrases:  # a partial woke before there was enough to tell
                    self.sleep("said to another room", chime=False)
            return
        if own is not None and (not self.listening or woke_here and not self.dictation.phrases):
            # Dispatch said the wake phrase itself: nothing woke, or a partial did before there was enough to tell
            said_text, said, action, clip = own
            info = {**info, "text": said_text, "wake": said, "action": action, "heard": secrets.token_hex(3),
                    "clip": clip if self.keeps_audio() else None}
            self.keep_prompt(info["heard"], self.take_clip(info))
            self.record("rejected", info, reason=rules.OWN_VOICE)
            if self.listening:
                self.show()
                self.sleep("Dispatch's own voice", chime=False)
            return
        if self.listening and self.by_voice and (text is None and own is not None or text is not None and self.own_words(
                heard, text, since, bool(info["wake"]))):
            log.info("on %s: Dispatch's own voice, left out of the prompt: %r", self.name, heard[:300])
            self.record("own-voice", {**info, "wake": ""}, reason=rules.OWN_VOICE)
            return self.show()
        if text is None:
            if wake_voice is not None and not wake_voice[0] and self.speaker_wake:
                _, who, score, by = wake_voice
                wake = {"voice": who, "score": round(score, 2), "enrolled": False, "by": by}
                self.record("ignored", {**info, "speaker": {**{k: wake[k] for k in ("voice", "score", "enrolled")},
                                                            "wake": wake}},
                            reason="the wake phrase isn't in an enrolled voice")
                return
            # only speech that might have held a wake phrase is kept, to debug missed wakes; the rest isn't for us
            if not self.listening and (near := self.commands.near_wake(heard)):
                log.info("not a wake: heard %s near a wake phrase, transcript %r", sorted(set(near)), heard[:300])
                self.record("ignored", {**info, "action": None}, reason="no wake phrase")
            return
        self.last_activity = time.monotonic()
        kind, text = self.commands.parse(text)
        if (kind == "submit" or kind == "text" and not self.hold_active) \
                and self.session_command([*self.dictation.phrases, text], info, kind == "submit"):
            return  # (held on a phone, it's the whole prompt only once the button is let go: submit)
        if kind == "cancel":
            self.record("cancelled", info, prompt=self.dictation.committed())
            self.cancel()
        elif kind == "scratch":
            dropped = self.dictation.scratch()
            self.record("scratched", info, prompt=dropped or "")
            self.show()
        elif kind == "hold":
            self.held = True
            self.chime("hold")
            self.emit({"event": "hold"})
            self.record("held", info)
            self.show()
        elif kind == "submit":
            log.info("submit word heard %.0f ms after the last speech (transcription %.0f ms)",
                     (t_text - self.last_speech) * 1000, (t_text - t_end) * 1000)
            self.dictation.phrases.append(first_question(text) if self.asking() else text)
            self.submit(info)
        elif text.strip() and self.asking():
            self.ask(text, info)
        elif text.strip():
            self.dictation.phrases.append(text)
            self.record("dictated", info)
            self.show()
        else:
            self.record("woke" if info["wake"] else "empty", info)
            self.show()

    def own_words(self, heard, text, since, woke):
        """Whether a finished phrase of the prompt is all Dispatch's own voice, so it isn't part of the prompt. One with
        only some of it, or with a wake phrase that somebody said (woke), stays, and the prompt is marked: people answer
        with the words of the question. text: heard, from after the wake phrase."""
        match = self.own_voice(heard, since)
        whose = match.phrase(len(match.words) - len(compare.normalise(text))) if match is not None else ""
        if whose == "own" and not woke:
            return True
        self.maybe_own = self.maybe_own or bool(whose)
        return False

    def session_command(self, phrases, info=None, submit=True):
        """Do what was said if it is a session command ("clear context", session_commands.py) and dictation goes to an
        agent -> whether it was; it is then not a prompt, and listening stops, since the outcome is spoken here. Only the
        whole prompt counts: a phrase after others is one only once they're all being sent (submit)."""
        phrases = [p for p in phrases if p.strip()]
        said = " ".join(phrases)
        cmd = session_commands.match(said) if (submit or len(phrases) == 1) and self.target.agent_dir() else None
        if cmd is None:
            return False
        if not self.race_settled():  # a louder room heard it too (WakeRace): the command is that one's
            return True
        self.chime("submit")
        self.dictation.clear()
        log.info("on %s: %r is the session command %s", self.name, said, " ".join(filter(None, cmd)))
        self.target.command(cmd, said=said, emit=self.emit, say=self.say)
        self.record("command", info, reason=cmd.kind, prompt=said)
        self.sleep("session command", chime=False)
        return True

    def asking(self):
        """Whether dictation is a quick question (an ask wake phrase, Targets.asking)."""
        asking = getattr(self.target, "asking", None)
        return bool(asking and asking())

    def ask(self, text, info):
        """A phrase of a quick question. Only one sentence is kept (first_question), and once it's complete it's sent
        straight away, without the submit word: the phrase's end silence was the wait. Sending stops listening, so
        whatever is said after it isn't heard. A question that trails off waits a little (maybe_auto_submit)."""
        self.dictation.phrases.append(first_question(text))
        if self.auto.ask_wait(self.dictation.committed()) == 0:
            self.submit(info, how="one sentence")
        else:
            self.record("dictated", info)
            self.show()

    def record(self, outcome, info=None, reason="", prompt=""):
        """Keep one finished phrase and what became of it, for the transcript history (transcripts.py). info: what was
        heard (text, wake, action, seconds); the current target when None. prompt: the text involved, e.g. what was sent
        or what was cancelled. Keeping never stops listening: a failure is logged."""
        info = dict(info or {"text": "", "wake": "", "action": self.action, "seconds": None})
        if outcome in IN_PROMPT:
            self.hold(info)
        info.pop("clip", None)  # the phrase's audio is never in the record
        if self.trial is not None and outcome in JUDGED:
            self.trial.hear(info.get("text") or "", self.wakes)
        if outcome == "scratched" and self.clips:
            self.clips.pop()  # the phrase dropped from the prompt
        if outcome in ("sent", "cancelled", "command", "rejected"):
            self.clips = []
        if self.keep is None:
            return
        entry = {"ts": round(time.time(), 2), "outcome": outcome, **info, "action": info["action"] or "type",
                 "reason": reason, "prompt": prompt}
        try:
            self.keep(entry)
        except Exception:  # noqa: BLE001 -- the history is best effort
            log.exception("keeping a transcript on %s", self.name)

    # -- the audio of the prompt, kept for a second opinion (kept_audio.py)

    def keeps_audio(self):
        return self.kept_audio is not None and self.kept_audio.minutes > 0

    @staticmethod
    def take_clip(info):
        """Take a finished phrase's audio out of info, which gets an id for it (phrase): [(id, audio)], or []."""
        clip = info.pop("clip", None)
        if clip is None:
            return []
        info["phrase"] = secrets.token_hex(4)
        return [(info["phrase"], clip)]

    def hold(self, info):
        """Count a finished phrase in the prompt being dictated: its audio, and its text if it has a wake phrase, which starts
        a new prompt."""
        if info.get("wake"):
            self.wakes = [*self.wakes, info.get("text") or ""]
            if len(self.dictation.phrases) <= 1:
                self.clips = []
        self.clips = [*self.clips, *self.take_clip(info)]
        while self.clips and sum(a.nbytes for _, a in self.clips) > self.kept_audio.max_bytes:
            self.clips.pop(0)

    def keep_prompt(self, hid, clips=None):
        """Keep the audio of the prompt with this heard id for a while -> whether an agent can have a second opinion on it."""
        if self.kept_audio is None:
            return False
        return self.kept_audio.keep(self.endpoint, hid, self.clips if clips is None else clips) and bool(self.can_ask and self.can_ask())

    def forget_audio(self, why):
        """The microphone is off or muted: nothing it heard is kept."""
        self.clips = []
        if self.kept_audio is not None:
            self.kept_audio.clear(why, self.endpoint)

    def submit(self, info=None, how="", by_hand=False):
        """Send what's dictated, unless it looks like a false wake (verdict). info: the finished phrase that asked for it
        (the submit word), kept with what was sent; how: what else asked, e.g. the auto-submit; by_hand: the dial did, so
        somebody meant it. -> what became of it, as in send_heard (or "rejected")."""
        if not self.race_settled():  # a wake in a race: nothing is sent from an endpoint that lost it (WakeRace)
            return "over"
        if self.in_speech:  # e.g. the dial's submit while still talking: keep what was said
            audio, secs = self.kept() if self.keeps_audio() else None, self.total / SAMPLE_RATE
            heard = self.transcribe() if self.listening else ""
            text = self.for_prompt(heard) if self.listening else None
            wake = self.wake_said if self.has_wake else ""
            self.new_phrase()
            if text:
                self.dictation.phrases.append(self.commands.parse(text)[1])
                info = info or {"text": heard, "wake": wake, "action": self.action, "seconds": round(secs, 2), "clip": audio,
                                **({"model": self.wrote} if self.wrote else {})}
        if self.session_command(self.dictation.phrases, info):
            return "command"
        text = self.dictation.committed()
        info = dict(info) if info else None
        if info is not None and text:
            self.hold(info)  # the submit phrase's own words are part of the prompt
        guarded = bool(text) and self.false_wake_rules and self.by_voice and not by_hand
        marks, trial = [], None
        if guarded:  # before the chime, as a dropped prompt makes no sound
            place = rules.wake_place(self.wakes, self.commands.wake_spans)
            marks = rules.marks(place)
            if self.trial is not None and place != "start":
                trial = self.trial
                trial.send((info or {}).get("text") or "", self.wakes)
                if self.haiku_check == "drop" and (found := trial.wait()) and found["would_drop"]:
                    self.reject(info, text, "Haiku says twice that it wasn't said to Dispatch", trial)
                    return "rejected"
            if self.maybe_own:
                marks.append(rules.MAYBE_OWN_VOICE)
        if text and self.target.ready():
            self.chime("submit")  # before typing or sending: the tone is the user's cue, and the send can take a moment
        tail, hid = self.heard_tail(marks) if text else ("", None)
        if not self.dictation.submit(tail):
            if hid and self.kept_audio is not None:
                self.kept_audio.forget(hid)
            self.emit({"event": "error", "message": "not sent: bring the app you dictated into to the front"})
            self.record("dropped", info, reason="the app in front isn't the one dictated into", prompt=text)
            return "dropped"
        if text:
            self.emit({"event": "submitted", "text": text, **({"listen": self.listen} if self.listen else {})})
        if text or info:
            if trial is not None:
                hid = hid or secrets.token_hex(3)  # one that doesn't go to Claude has an id only on its record
            if hid:
                info = {**(info or {"text": "", "wake": "", "action": self.action, "seconds": None}), "heard": hid}
            self.record("sent" if text else "empty", info, reason=how, prompt=text)
            self.keep_check(trial, hid)
        self.show()
        # The submit chime already says it's done, so a sent phrase adds no sleep chime.
        self.sleep("sent", chime=not text)
        return "sent" if text else "empty"

    def keep_check(self, trial, hid):
        """Have the Haiku check of a prompt (trial, or None) put on its record once it is there: nothing waits for it."""
        if trial is not None and self.note_check is not None:
            trial.then(lambda found: self.note_check(hid, found))

    def reject(self, info, text, reason, trial=None):
        """Drop a prompt that looks like a false wake, without a sound: nothing is sent, what was typed into an app is taken
        back out, and listening stops. The log and the transcript record (outcome "rejected") say why. trial: its Haiku
        check, if it has one."""
        hid = secrets.token_hex(3)
        log.info("on %s: dropped (heard %s): %s: %r", self.name, hid, reason, text[:300])
        self.dictation.clear()
        self.dictation.forget()  # (typed text stays where it is when its app isn't in front)
        info = {**(info or {"text": "", "wake": "", "action": self.action, "seconds": None}), "heard": hid}
        self.keep_prompt(hid)
        self.record("rejected", info, reason=reason, prompt=text)
        self.keep_check(trial, hid)
        self.show()
        self.sleep("false wake", chime=False)

    def heard_tail(self, marks=()):
        """The end of a prompt to Claude, and its id: the id `dispatch heard <id>` looks it up by (kept on the "sent" record),
        that nothing checked the text, the marks, what the agent should check before acting (rules.py), and whether it can ask
        for a second opinion. ("", None) when it doesn't go to Claude. Agent.send takes it off the prompt for the hook context
        (prompt_meta)."""
        if not self.target.prefix():
            return "", None
        hid = secrets.token_hex(3)
        check = f", check: {', '.join(marks)}" if marks else ""
        return f" [heard {hid}: unchecked{check}{prompt_meta.CAN_ASK if self.keep_prompt(hid) else ''}]", hid

    def race_settled(self):
        """Whether this endpoint's wake still stands once its race is over (WakeRace). Waits out an open window."""
        if self.race is None or self.claim is None:
            return True
        return self.race.settle(self.claim)

    def stand_down(self):
        """A louder room heard the wake phrase this endpoint is listening for (WakeRace): it stops, without a sound. It
        typed nothing (show waits out the race) and sends nothing (submit)."""
        if self.race_lost() and self.listening:
            self.sleep("a louder room heard it", chime=False)

    def cancel(self):
        self.new_phrase()
        self.dictation.clear()
        self.show()
        if self.listening:
            self.sleep("cancelled")

    def catch_up(self):
        """Type what couldn't be typed when it was said, e.g. while a new Claude Code window was opening."""
        if self.listening and not self.in_speech and self.dictation.behind() and self.target.ready():
            self.show()

    def hear(self, block):
        """Add a block to the utterance. Idle, only the most recent window is kept: a TV or a room of talk can go on
        without a pause, and the wake phrase can come anywhere in it (maybe_partial checks each window)."""
        self.phrase.append(block)
        self.total += len(block)
        if not self.listening and not self.has_wake:
            del self.phrase[:-WAKE_WINDOW_BLOCKS]

    def maybe_partial(self):
        n = self.total
        if self.ignored or n < SAMPLE_RATE or n - self.last_partial_len < self.args.partial_every * SAMPLE_RATE:
            return
        if not self.listening and not self.has_wake and self.wake_on is False:
            self.ignored = True  # wake is off: someone talking, but not to us
            return
        if self.audio.qsize() > 2:  # falling behind real time: skip this one
            return
        if self.listening and self.key_speech is not None and not self.hold_active and self.key_speech.elsewhere(self):
            return  # it may be said to the endpoint whose key is held: shown once the phrase is finished, and is this one's
        self.last_partial_len = n
        text = self.for_prompt(self.transcribe())  # while idle, the recent window (see hear)
        if text:
            self.show(text)

    def maybe_auto_submit(self):
        """Send what's dictated once the speaker has been quiet long enough (AutoSubmit), counting down first.
        No sound for it: the mic would hear it as speech and stop the countdown."""
        held = self.held or self.hold_active or self.talk.pressed_at is not None  # (holding the talk button: letting go stops)
        wait = None if held or not self.listening else (
            self.auto.ask_wait if self.asking() else self.auto.wait)(self.dictation.committed())
        if wait is None or self.dictation.behind() or not self.target.ready():
            return self.stop_countdown()
        quiet = time.monotonic() - self.last_speech
        if quiet >= wait:
            self.counting = False
            self.submit(how="auto-submit")
        elif quiet >= wait - self.auto.COUNTDOWN and not self.counting:
            self.counting = True
            self.emit({"event": "auto-submit", "in": round(wait - quiet, 1)})

    def stop_countdown(self):
        if self.counting:
            self.counting = False
            self.emit({"event": "auto-submit", "in": None})

    def is_speech(self, block):
        t = self.torch.from_numpy(block)
        # Without inference_mode the detector's state keeps every block's autograd history until reset_states (the end of
        # a phrase): 0.12 MB a block, so over 2 GB for each hour of quiet on each microphone
        with self.torch.inference_mode():
            p = max(self.vad(t[i:i + VAD_FRAME], SAMPLE_RATE).item() for i in range(0, len(t), VAD_FRAME))
        self.vad_peak = max(self.vad_peak, p)
        return p > self.args.vad_threshold

    def judge(self, block, speech):
        """Whose voice a block is in (speaker.Gate), once a prompt has started -> whether it counts as speech. Speech in
        a voice that isn't enrolled counts as silence, so the phrase ends on the usual silence, and it is cut out of what
        is transcribed: from where the other voice began (Gate.foreign_tail), until an enrolled voice is judged again, or a
        new run starts after a pause."""
        own = self.gate.step(block, speech, judge=self.listening)
        if not speech or not self.listening:
            return speech
        if own is not None and self.gate.since_judged == 0:  # judged on this block
            self.judged = True
            self.note(self.gate.who, self.gate.score, own)
        open_cut = bool(self.cuts) and self.cuts[-1][1] is None
        if own is False:
            if self.in_speech and not open_cut:
                start = max(self.listen_from, len(self.phrase) - (self.gate.foreign_tail() - 1))
                self.cuts.append([start, None])
                self.voiced = [i for i in self.voiced if i < start]
            return False
        if open_cut:
            self.cuts[-1][1] = max(self.cuts[-1][0], len(self.phrase) - (RESUME_BLOCKS if own else 0))
        return True

    def note(self, who, score, own):
        """Keep a judgement of the phrase's voice: its best as an enrolled voice, or else its latest."""
        m = self.match
        if own and (m is None or not m[2] or score > m[1]) or not own and (m is None or not m[2]):
            self.match = (who, score, bool(own))

    def voice_info(self):
        """The phrase's voice for its record: {voice, score, enrolled}, and the seconds cut; None if it wasn't judged."""
        if self.match is None:
            return None
        who, score, own = self.match
        out = {"voice": who, "score": round(score, 2), "enrolled": own}
        cut = sum((len(self.phrase) if end is None else end) - start for start, end in self.cuts)
        if cut:
            out["cut"] = round(cut * BLOCK_SEC, 1)
        return out

    def foreign(self):
        """Whether the phrase being finished is in no enrolled voice, and is dropped: the gate is on, a prompt has
        started, it didn't wake it, and all its speech was cut (or, too short to be judged as it went, it's judged now)."""
        if not self.listening or self.has_wake or not self.gate_on():
            return False
        if not self.voiced:
            return bool(self.cuts)
        if not self.judged:
            ok, who, score = self.gate.judge(self.np.concatenate([self.phrase[i] for i in self.voiced]))
            if ok is not None:
                self.judged = True
                self.note(who, score, ok)
                return not ok
        return False

    def process(self, block):
        if self.key is not None and self.key_speech is not None:
            self.key_speech.add(self, block)
        speech = self.is_speech(block)
        if self.enrolling is not None:
            return self.enroll_block(block, speech)
        if self.gate_on():
            speech = self.judge(block, speech)
        if speech:
            if not self.in_speech:
                self.in_speech = True
                self.ignored = not self.listening and self.wake_on is False
                self.phrase = list(self.preroll)
                self.total = sum(len(b) for b in self.phrase)
                self.last_partial_len = 0
            self.hear(block)
            if self.listening:
                self.voiced.append(len(self.phrase) - 1)
            self.silence = 0.0
            self.last_speech = time.monotonic()  # even an "um" puts off auto-submit
            self.stop_countdown()
            if self.listening:
                self.last_activity = self.last_speech
            self.maybe_partial()
        elif self.in_speech:
            self.hear(block)
            self.silence += BLOCK_SEC
            if self.silence >= self.args.end_silence:
                self.finish_phrase()
        else:
            other = self.listening and self.gate_on() and self.gate.verdict is False  # (an enrolled voice may be starting)
            self.preroll = (self.preroll + [block])[-(FOREIGN_PREROLL_BLOCKS if other else PREROLL_BLOCKS):]
            self.maybe_auto_submit()
            if self.listening and self.key is None and time.monotonic() - self.last_activity > self.args.idle_timeout:
                self.sleep("timed out; the text stays in the prompt")
        if self.in_speech and self.total > MAX_PHRASE_SEC * SAMPLE_RATE:
            self.finish_phrase()

    # -- enrolling a voice

    def start_enroll(self, cmd):
        """Record a voice to enroll (speaker.py): the next `seconds` of speech on this endpoint's microphone, what the
        voice detector calls speech only. Listening stops first, and nothing wakes meanwhile. cmd: {name, seconds, done,
        test}; done(result) gets {ok, name, seconds, samples, text} or {ok: False, error}, from this pipeline's thread.
        test: nothing is enrolled; the speech is judged against the enrolled voices instead, and done gets {ok, test,
        seconds, text, voice, score, enrolled, threshold}. kind "wake": the wake word, said count times (a test: once),
        each saying a sample, judged against the wake-word samples; progress(n) is called as each is heard."""
        done = cmd.get("done") or (lambda result: None)
        if self.gate is None or self.gate.embedder is None or self.gate.voices is None:
            return done({"ok": False, "error": "the speaker model isn't loaded"})
        if self.enrolling is not None:
            return done({"ok": False, "error": "an enrollment is already under way"})
        if self.listening or self.in_speech:
            self.stop("enrolling a voice")
        seconds = float(cmd.get("seconds") or 12)
        wake = cmd.get("kind") == "wake"
        self.enrolling = {"name": str(cmd.get("name") or ""), "seconds": seconds, "test": bool(cmd.get("test")),
                          "need": math.ceil(seconds / BLOCK_SEC), "got": [], "until": time.monotonic() + ENROLL_LIMIT_SEC,
                          "done": done, "wake": wake, "count": int(cmd.get("count") or (1 if cmd.get("test") else 5)),
                          "clips": [], "clip": [], "quiet": 0, "progress": cmd.get("progress") or (lambda n: None)}
        log.info("%s on %s: %s", "trying a voice" if cmd.get("test") else f"enrolling {cmd['name']!r}", self.name,
                 f"the wake word {self.enrolling['count']} time(s)" if wake else f"{seconds:.0f} s of speech")
        self.chime("wake")

    def enroll_block(self, block, speech):
        e = self.enrolling
        if e["wake"]:
            return self.enroll_wake_block(block, speech)
        if speech:
            e["got"].append(block)
        if len(e["got"]) >= e["need"]:
            self.end_enroll()
        elif time.monotonic() > e["until"]:
            self.end_enroll(f"heard only {len(e['got']) * BLOCK_SEC:.0f} s of speech in {ENROLL_LIMIT_SEC} s")

    def enroll_wake_block(self, block, speech):
        """Wake-word enrollment: each saying is a run of speech ended by a pause (GAP_BLOCKS), kept as one clip of its
        voiced blocks, as Gate.judge_wake judges a wake phrase. A run longer than WAKE_MAX_BLOCKS isn't a wake word."""
        from .speaker import GAP_BLOCKS, WAKE_MAX_BLOCKS, WAKE_MIN_BLOCKS
        e = self.enrolling
        if speech:
            e["clip"].append(block)
            e["quiet"] = 0
        elif e["clip"]:
            e["quiet"] += 1
            if e["quiet"] >= GAP_BLOCKS:
                clip, e["clip"] = e["clip"], []
                if WAKE_MIN_BLOCKS <= len(clip) <= WAKE_MAX_BLOCKS:
                    e["clips"].append(self.np.concatenate(clip))
                    e["progress"](len(e["clips"]))
                else:
                    log.info("enrolling a wake word on %s: a %.1f s run of speech left out", self.name,
                             len(clip) * BLOCK_SEC)
        if len(e["clips"]) >= e["count"]:
            self.end_enroll()
        elif time.monotonic() > e["until"]:
            self.end_enroll(f"heard the wake word {len(e['clips'])} of {e['count']} times in {ENROLL_LIMIT_SEC} s")

    def end_enroll(self, error=None):
        """Finish an enrollment: its samples are added to the voice (or, a test, the speech is judged), or error says
        why not. What was said is transcribed and kept with it, to show what was recorded."""
        from .speaker import samples
        e, self.enrolling = self.enrolling, None
        self.new_phrase()
        self.vad.reset_states()
        what = "trying a voice" if e["test"] else f"enrolling {e['name']!r}"
        if error is None:
            try:
                clips = e["clips"] if e["wake"] else [self.np.concatenate(e["got"])]
                audio = self.np.concatenate(clips)
                seconds = round(len(audio) / SAMPLE_RATE, 1)
                try:
                    text = " · ".join(self.asr.transcribe(c).strip() for c in clips)
                except Exception:  # noqa: BLE001 -- the text is only shown; the voice is what counts
                    log.exception("transcribing the speech for %s", what)
                    text = None
                kind = "wake" if e["wake"] else "speech"
                if e["test"]:
                    wake = e["wake"] and self.gate.voices.has_wake()
                    who, score = self.gate.match(audio, wake=wake)
                    if score is None:
                        raise RuntimeError("the speaker model failed")
                    threshold = self.gate.wake_threshold if wake else self.gate.threshold
                    result = {"ok": True, "test": True, "kind": "wake" if wake else "speech", "seconds": seconds,
                              "text": text, "voice": who, "score": round(score, 2), "enrolled": score >= threshold,
                              "threshold": threshold}
                else:
                    embed = self.gate.embedder.embed
                    embs = [embed(c) for c in clips] if e["wake"] else samples(self.gate.embedder, audio)
                    mic = getattr(getattr(self, "mic", None), "device", None)
                    self.gate.voices.add(e["name"], embs, seconds, endpoint=self.name, mic=mic, text=text, kind=kind)
                    result = {"ok": True, "name": e["name"], "kind": kind, "seconds": seconds, "samples": len(embs),
                              "text": text}
            except Exception as ex:  # noqa: BLE001 -- the enrollment fails, listening goes on
                log.exception(what)
                error = str(ex)
        if error is not None:
            log.warning("%s on %s failed: %s", what, self.name, error)
            self.chime("sleep")
            return e["done"]({"ok": False, "error": error})
        log.info("%s on %s: %s", what, self.name, {k: v for k, v in result.items() if k != "ok"})
        self.chime("submit")
        e["done"](result)

    # -- commands

    def command(self, cmd):
        kind = cmd.get("cmd")
        if kind == "toggle":
            kind = "sleep" if self.listening else "listen"
        if kind == "listen" and not self.listening:
            if self.allowed_dial():
                self.heard_wake()
                self.wake("dial")
        elif kind == "sleep" and self.listening:
            self.stop("stopped")
        elif kind == "press":
            if not self.listening and not self.allowed_dial():
                return
            if self.talk.press(self.listening, time.monotonic()) == "listen":
                self.stop_at = None
                self.heard_wake()
                self.wake("talk button")
            else:
                self.stop("stopped")
        elif kind == "release":
            if self.talk.release(time.monotonic()) and self.listening:
                self.stop_at = time.monotonic() + RELEASE_TAIL_SEC
        elif kind == "hold-down":  # a web endpoint's page (browser.py)
            self.hold_down()
        elif kind == "hold-up":
            self.hold_up()
        elif kind == "hold-cancel":
            self.hold_cancel()
        elif kind == "key-down":  # the keyboard's talk key (hold_key.py)
            self.key_down(cmd.get("action"), float(cmd.get("at") or time.time()))
        elif kind in ("key-still", "key-up", "key-cancel"):
            if self.key is None or self.key["up"] is not None:
                return  # it is over already
            if kind == "key-still":
                self.key["seen"] = time.monotonic()
            elif kind == "key-up":
                self.key["up"] = time.monotonic() + RELEASE_TAIL_SEC
            else:
                self.key_drop(str(cmd.get("reason") or "cancelled"))
        elif kind == "send-heard":  # the companion site's Send button (Service.send_heard)
            self.send_heard(cmd.get("listen"), cmd.get("done") or (lambda outcome: None))
        elif kind == "enroll":
            self.start_enroll(cmd)
        elif kind == "enroll-cancel":
            if self.enrolling is not None:
                self.end_enroll("cancelled")
        elif kind == "race-lost":  # a louder room heard this endpoint's wake phrase (WakeRace)
            self.stand_down()
        elif kind == "stop-input":  # the page is gone, or its listening was switched off: finish what's heard, then stop
            self.stop(str(cmd.get("reason") or "stopped"))
        elif kind == "wake":
            on = bool(cmd.get("on", True))
            if self.wake_on is not None and on != self.wake_on:
                self.chime("wake" if on else "sleep")  # the wake button: say what it did
            self.wake_on = on
        elif kind == "submit":
            self.submit(by_hand=True)
        elif kind == "cancel":
            self.cancel()
        elif kind == "settings":
            self.apply(cmd.get("voice") or {})
        elif kind == "mute":
            self.muted = bool(cmd.get("on"))
            if self.muted and self.listening:
                self.stop("muted")
            elif not self.listening:
                self.set_state("idle")  # the service shows "off" while muted or switched off
            if self.muted:
                self.forget_audio("the microphone was muted")
        elif kind not in ("listen", "sleep"):
            self.emit({"event": "error", "message": f"unknown command {kind!r}"})


    def apply(self, v):
        """New voice settings (from the web UI, or the saved ones at start): applied without reloading models."""
        self.args.wake = [f"{w['phrase']}={w['action']}" for w in v.get("wake_phrases", [])]
        for w in v.get("wake_phrases", []):
            if why := wake_pattern.problem(w["phrase"]):  # from a config edited by hand: Settings refuses it
                log.warning("wake phrase %r on %s can't be read as a pattern, only its words count: %s", w["phrase"], self.name, why)
        self.args.submit_word = str(v.get("submit_word") or "submit")
        self.commands = Commands([wake_phrase(w) for w in self.args.wake], self.args.submit_word)
        self.args.agent_window = float(v.get("agent_window", 30))
        self.target.window = self.args.agent_window * 60
        self.target.app.terminal = v.get("terminal") or None
        self.talk_action = v.get("talk") or None  # a web endpoint's hold-to-talk target (voice_for sets it)
        self.stop_on_wake = bool(v.get("stop_on_wake", True))
        self.auto.set(str(v.get("auto_submit", "off")))
        sound = str(v.get("submit_sound") or "Glass")
        self.sounds["submit"] = sound if sound.replace(" ", "").isalpha() else SOUNDS["submit"]
        if "wake" in v:
            self.wake_on = bool(v["wake"])
        self.speaker_wake = bool(v.get("speaker_wake", False))
        self.false_wake_rules = bool(v.get("false_wake_rules", False))  # (on by default: voice_for)
        self.haiku_check = v.get("haiku_check") if v.get("haiku_check") in judge.MODES else "off"
        if self.gate is not None:
            self.gate.enabled = bool(v.get("speaker_check", True))
            self.gate.threshold = float(v.get("speaker_threshold", THRESHOLD))
            self.gate.wake_threshold = float(v.get("speaker_wake_threshold", WAKE_THRESHOLD))
        if "enabled" in v:
            was = self.enabled
            self.enabled = bool(v["enabled"])
            if was and not self.enabled and self.listening:
                self.stop("voice input off")
            elif was != self.enabled and not self.listening:
                self.set_state("idle")  # the service shows "off" while muted or switched off
            if not self.enabled:
                self.forget_audio("voice input was switched off")
        self.emit({"event": "voice-settings-applied", "enabled": self.enabled, "wake": self.wake_on})

    def run(self):
        stopped = "the endpoint was muted or removed"
        try:
            self.loop()
            self.forget_audio("the microphone was muted")
        except Exception:
            stopped = "voice input failed: try again"
            raise
        finally:
            self.key_over()
            self.send_over("dropped")  # (a Send that was waiting for the last word)
            self.mic.set_want_input(False)  # stopped: this endpoint's device may close
            if self.enrolling is not None:  # else it would be under way for good, and no other could start
                self.end_enroll(stopped)

    def loop(self):
        """The pipeline's loop. Microphone blocks come from this endpoint's mic while voice input is on and the mic isn't
        muted; otherwise the device is let go and this only handles commands."""
        silent_blocks = 0
        while True:
            while not self.cmds.empty():
                cmd = self.cmds.get()
                if cmd is None:
                    return
                self.command(cmd)
            if self.key is not None:
                self.key_check()
            if self.sending is not None:
                self.send_check()
            live = self.enabled and not self.muted
            self.mic.set_want_input(live)
            if not live:
                if self.enrolling is not None:
                    self.end_enroll("the microphone is muted or voice input is off")
                if self.listening or self.in_speech:
                    self.stop("muted" if self.muted else "voice input off")
                while self.mic.read(timeout=0) is not None:  # nothing stale when it comes back on
                    pass
                time.sleep(0.1)
                continue
            if self.stop_at and time.monotonic() >= self.stop_at:
                self.stop("talk button let go")
            self.catch_up()
            block = self.mic.read(timeout=0.1)
            if block is None:
                continue
            # macOS hands out silence instead of failing when microphone access is denied, and a muted
            # mic is silent too. Only a permission problem says "microphone": the app shows a banner for it.
            silent_blocks = silent_blocks + 1 if not block.any() else -1
            if silent_blocks == int(3 / BLOCK_SEC):
                if getattr(self.mic, "remote", False):  # a phone's page: its browser's permission, not this Mac's
                    self.emit({"event": "error", "message": "the phone sent silence: allow the microphone for this page "
                               "in the browser, then hold the button again"})
                else:
                    self.emit({"event": "error", "message": "no sound from the mic: is it muted?" if mic_allowed()
                               else "the microphone is silent: allow microphone access "
                               "(System Settings > Privacy & Security > Microphone) and restart"})
            self.process(block)
