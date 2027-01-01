# Architecture

## Processes

It is one app, `Dispatch.app`. Its UI process starts the others as its children and keeps them running (`dispatch/supervisor.py`):

| Process | Name | What it does |
| --- | --- | --- |
| UI (`Dispatch`) | `local.dispatch-ui`, the only LaunchAgent | Menu bar item, HUD and the window, which shows the companion site. Loads no models; it only polls the service. Runs the three below |
| Service (`Dispatch --service`) | `local.dispatch` | Speech models, TTS, voice input and the HTTP API on 127.0.0.1:8881 (and the HUD's page) |
| Companion site (`python -m dispatch.notes_viewer`) | `local.dispatch-notes` | The app's pages, for the phone and for the Mac's window, on port 8890. Run from the checkout's `.venv`, not in the bundle |
| Guest site (`notes_viewer/ar/guest.py`) | in the companion site's process | The camera page for phones on the home Wi-Fi, without a sign-in: https on one LAN address, port 8443, off until switched on. See the README's Camera page and [notes-viewer-security.md](notes-viewer-security.md) |
| Watchdog (`python -m dispatch.watchdog`) | `local.dispatch-watchdog` | Has the app restart the service or the companion site when it hangs. Its own process, so it works while the service is hung. Run from the checkout too. See the README |

The first two run from the same executable, so Activity Monitor and the privacy prompts name the app rather than `python`. The
children's names are those of the LaunchAgents they were before, which the logs, the watchdog's record and the Status tab keep.

- **Who starts what again**: launchd starts the app at login, and again when it ends with a status other than 0 (`KeepAlive` with
  `SuccessfulExit=false`): a crash or a force quit. A quit ends with 0. The app starts a child that ended: at once after exit 75 (the
  service's own restart) or when asked, otherwise after 1 s, doubling to 60 s until one has run for a minute. The watchdog finds what
  runs and doesn't answer, and asks the app. It can't bring back the app, its parent.
- **Quitting**: Cmd-Q, the app menu, the Dock icon's menu, the menu bar item, a logout and `launchctl`'s SIGTERM all end in
  NSApplication's `terminate:`, and `bundle.stop_children` runs on its way out: SIGTERM to each child, and after 5 s SIGKILL to what is
  left of its process group. The LaunchAgent stays loaded, not running. The window's close button isn't a quit (`_WindowDelegate`).
- **The app menu** (`bundle.main_menu`) and the Dock icon are there while the window is open: the app is an accessory (`LSUIElement`)
  that becomes a regular app then, and goes back when the window closes.
- **No child is left behind** when the app is killed: each one watches for its parent's end (`supervisor.lifeline`, a kqueue in a thread) and
  stops its process group. One that hangs can't, so the watchdog kills it 6 s later (`watchdog.orphaned`), and the next app does the same
  before it starts its own (`supervisor.reap`, from `children.json`: pids with their start times, so never another process).
- **What outlives the app**: the agents' and workers' Claude Code sessions (GNU `screen`) and the workers' supervisors, which are
  sessions of their own. What a child runs for itself (`claude -p` for a quick question or the house) goes with it.
- **Asking the app**: a unix socket, `~/Library/Caches/com.ian.dispatch/app.sock` (mode 600), one line of JSON each way: `status`,
  `start`, `stop` and `restart` of a child, `show`, `quit`. The watchdog, the companion site, the Status tab and the menu use it, and the
  Makefile through `python -m dispatch.supervisor`.
- **Permissions**: macOS holds the app that started a process responsible for it, so the microphone, Accessibility and Automation
  grants of Dispatch.app cover its children, and what they ask for is asked in Dispatch's name.
- **A room's voice input** (`Service._run_pipe`) starts again by itself after an unexpected error, on a new pipeline: after
  1 s, then twice as long each time up to a minute, until it has run well for a minute. What was being dictated is
  dropped. Commands and settings sent meanwhile are done when it is back, since the queue outlives the pipeline. The
  Status tab says why it failed and when it tries again; the log has one traceback for each kind of error. A muted or
  removed endpoint isn't started again. Speech needs none of this: a playback error ends its own job only.
- **Why the UI and the service are two processes**: speech recognition held the GIL and froze the menu bar and HUD. The UI polls `/status`
  once a second from a worker thread, and counts the service as down only after 3 failed polls in a row.
- **Windows**: a WKWebView window opened from the menu bar, on the companion site (`http://127.0.0.1:8890/?token=`, the token read
  from its file, `dispatch/places.py`; the log leaves it out), which shows the Mac's tabs to a request from the Mac itself. Opening the
  app again shows the running one's window: macOS tells it (`applicationShouldHandleReopen`), or a second copy asks it to and exits
  (`bundle._hand_over`, with the lock `~/Library/Caches/com.ian.dispatch/ui.lock`). When none runs, a copy opened by the user has
  launchd start the app, so a crash is always recovered; only without the LaunchAgent does it run itself.
- **The companion site's switch** (`notes.site_on`, `places.site_on`): off, the companion site listens on 127.0.0.1 and refuses every request that
  isn't from the Mac itself (`Handler.parse_request`), so also a tunnel's on this Mac. The setting is read for each request, so it holds
  from the moment it is saved; the service then has the app restart the companion site, for the address it listens on (`web.restart_notes`).
- **HUD and window**: the HUD's page says when the HUD should be up (`Hud.message`), and `Hud.update` puts the panel on the
  screen only while the window isn't open (`AppWindow.is_open`). The window's delegate calls it again when the window
  opens, closes, is minimized or restored, or the app is hidden or shown. Meanwhile the page and the linger time carry on,
  so a HUD that comes back is current. The panel can't be hidden with the app (`setCanHide_`): showing one that can would
  unhide the app, and bring the window back.
- **Glass** (`dispatch/window_glass.py`): the page fills the window, under a transparent title bar with an empty toolbar,
  which gives the window macOS 26's larger corners and sets the traffic lights in. A native `NSGlassEffectView` (on an
  older macOS, an `NSVisualEffectView` with the sidebar material) sits behind the transparent web view, where the page
  leaves a hole for its left menu. The native side marks the page (`<html data-mac-window="glass">`, or `"solid"` for
  Reduce transparency and full screen) before its scripts run, and `mac-window.js` posts back where the menu is and when the
  mouse goes down on the empty top (`performWindowDragWithEvent:`). All the styles are in `mac-window.css`, under that
  mark, so other clients don't change. Glass over the page itself (buttons, message box) is CSS, as a view behind the web
  view can only show the desktop. The window is opaque until the page asks for glass, so a page that fails to load or
  crashes is never see-through.
- **Build**: `app/build.sh` assembles `app/build/Dispatch.app`. A small C host (`app/launcher.c`) loads
  libpython from the bundle and runs `dispatch/` and `menubar.py` in its own process. The stdlib and packages come
  from `.venv` as copy-on-write clones. The code is copied in, so rebuild after changing `dispatch/` or
  `menubar.py`. The signature is ad hoc with the designated requirement set to the bundle ID (`com.ian.dispatch`), so
  the privacy grants survive rebuilds.

## Audio engine

- Devices are read every 2 s from CoreAudio (`devices.py`).
- The input is reopened when its device disappears or changes ID, when no audio arrives for 2 s, when the stream
  stops, or after 3 callback errors within 5 s. A missing microphone is retried every 2 s.
- An input that delivers nothing but exact zeros for 3 s (digital silence: a real mic always has a noise floor) is
  closed and reopened 3 s later, so a Bluetooth link can drop out of HFP first. If the reopen brings no sound back,
  each wait doubles, up to 5 min (a muted mic). Silence and stall reopens are kept for an hour and shown on the
  Status tab. With 3 in 10 min the endpoint turns WARN, and the watchdog logs that the mic keeps failing.
- Output is opened for each speech job and closed after 2 s idle. Chimes play through sounddevice on the same output.
  afplay is not used, because it follows the system default.
- Input and output on the same device (a speakerphone) are each found by name and side. Opening a Bluetooth headset's
  output can drop its mic, and the watchdog reopens the input.
- The speech models are loaded once and shared by all endpoints.

### Echo cancellation

`dispatch/echo_cancel.py`, for the endpoints with `echo_cancel` on. The canceller is WebRTC's, from the `livekit` package (about
0.6% of a core for each microphone). The engine's pass switches it on and off, with the streams open.

- **Per microphone.** Each `Mic` has its own `Canceller`, so two endpoints on one input device can differ. PortAudio's callback
  only puts the raw block in its queue; a thread of its own cleans it and hands it to the pipeline, up to 50 ms later than before. With
  the setting off there is no canceller, and the blocks go straight to the pipeline. The level and the digital-silence check
  use the raw audio.
- **The reference** is what plays on the endpoint's own output device (`Played`): 16 kHz samples on the clock of
  `time.monotonic()`, with silence in between. `OutputChannel.write` and the chimes say what they are about to write, and the play time comes from
  the stream's latency less the free space in its buffer. Within a stream the samples follow each other without a seam;
  the time is only set again after a gap. `cut()` takes out what the speaker hadn't played yet.
- **Lining up.** WebRTC finds the delay itself if the echo comes 10 to 430 ms after its reference (measured), and fails if it comes before.
  A Bluetooth speaker adds 160 to 190 ms that PortAudio doesn't report, and the reference is read 50 ms ahead, so the
  office is at about 220 ms. A microphone that was away for over 0.1 s, or another speaker, starts the canceller afresh.
- **Trouble** (no package, an error): the raw audio goes on, the endpoint's state says so, and the Status page warns. Switch it off and
  on to try again.
- **Measured** on two recordings of the office, through this code: 14.9 and 13.8 dB less echo. With a voice mixed in over the
  reply, Parakeet's transcripts were nearly the same with and without. The speaker check's mean score went down, from
  0.64-0.69 raw to 0.50-0.60 cancelled for a voice at -30 dB, and from 0.49-0.58 to 0.38-0.48 for one at -40 dB, where 4 to 34%
  of the judgements were under the default 0.30 (0 to 12% raw). With nothing playing it didn't change.
- Not in the reference: other programs' sounds (`play-sound` has a process of its own) and other endpoints' speakers.

## Speech models

`dispatch/speech_models.py` lists the models, what each can do (live text, finished phrases, vocabulary hints, word times,
confidence) and what it costs, and holds the rules of the choice. `dispatch/voice/speech.py` (`Speech`) runs two of them:

- **main**: the only one that listens. All endpoints share it.
- **backup**: hears a prompt's audio when an agent asks (`dispatch heard <id> --second`), and never by itself.

**Engines.** Each loaded model is an `Engine` with a thread of its own, on which it is loaded, used and released: MLX's streams belong
to the thread that made them. The PyTorch models (Canary-Qwen, Cohere Nano) also share a lock (`transcriber.GPU`), so the main
model waits for at most one clip of the backup's.

**Switching** (`Speech.choose`): download if needed, load the new model beside the old one, then exchange them between two
transcriptions. With too little free memory for both, the exchange waits for a pause in the speech (8 s at most) and the old one goes first. What
is said meanwhile waits in the microphones' queues, which hold about 10 s. If the new model fails to load, the old one stays or
is loaded again, and `note` says why. A main model that can't load at the start falls back to the default one, or another that is downloaded.

**Cohere Nano** (`voice/cohere_nano.py`) is `CohereLabs/cohere-transcribe-2.0-nano` at a pinned revision, through Transformers' own
`cohere_asr_v2`: no code from the model's repo runs. It runs as float32 on the GPU, which was the fastest here (65 to 140 ms for 3
to 5 s of speech, against 75 to 196 as bfloat16), with the language given as English.

**The audio of a prompt** (`voice/kept_audio.py`): the pipeline keeps the clips the main model was given, the one with the wake
phrase too, under the prompt's `heard` id. In memory only: 8 prompts per endpoint, 64 MB in all, `speech.keep_minutes` each, with
a timer that drops them on time. Muting, voice input going off and removing the endpoint clear them. Why a prompt has none is
remembered, for the answer.

**A second opinion** (`Service.second_opinion`) queues behind the one under way, loads the backup if needed (it is unloaded after
5 idle minutes) and transcribes each clip. The text, the mean and lowest confidence (if the model gives it), the agreement, whether it
heard nothing, the time and the model go on each phrase's record as `check`.

The agreement comes from one alignment of the two texts (`check.align`): each column is a pair of words, or a word only
one model wrote, with a similarity: 1 for the same word, part credit for a near-miss (a word spelled or sounding nearly
the same, "Lee"/"Lane", "requests"/"request", "okay"/"ok"; two different spellings that sound alike score at most 0.9),
0 for a miss. The agreement is the sum of the similarities over the columns, divided by their number, and the sentences
get the same score over their own columns. In the code and the API the main model's side is still called `canary` and the
other `parakeet`, as in older records; `models` says which they were.

**What the agent is told.** A prompt to Claude ends with `[heard <id>: unchecked, second opinion on request]`
(`pipeline.heard_tail`; the last part only when there is audio and a backup), with a random id kept as `heard` on its `sent`
record. For an agent session, `Agent.send` takes that and the `[from X]` tag off before typing the
words, and keeps them for Claude Code's `UserPromptSubmit` hook (`dispatch/prompt_meta.py`), which gives them to Claude
as `Dispatch: from X · heard <id> · unchecked · second opinion: dispatch heard <id> --second`. On a room's microphone
`rules.marks` adds `check: <why>` when the wake phrase is in the middle of a sentence or missing. Dispatch's own voice is taken out
earlier: the speech engine keeps each job's sentences and when they play (`echo.Spoken`), and `VoiceInput.find_wake` and
`own_words` line a transcript up with the ones that could be heard while it was said (`echo.Match`, about 1 ms, only when
there is a wake phrase or a prompt open and something was being said).
`dispatch heard <id>` (`dispatch/heard.py`, `GET /v1/transcripts/heard`, `transcripts.heard`) shows what was heard by that
id, and `dispatch heard ignore <id>` marks the record `ignored` when the agent drops the prompt as not really said
(`History.ignore`, rewriting the file in place). The HUD strips the tail when it matches its prompt in the agent's
transcript.

## The Haiku check

`dispatch/judge.py` has Claude Haiku judge the prompts `rules.wake_place` finds "mid" or "missing", through `claude -p` as quick
questions are, with no tools at all. `VoiceInput.wake` starts a `Trial` for a wake phrase on a room's microphone: a thread
of its own with one `claude` process, which takes about a second to start. The pipeline only puts messages in its queue: each finished
phrase (`record`), and the prompt being sent (`submit`). The process is stopped when the wake phrase turns out to start a sentence,
when listening ends with nothing sent, after both answers, or after 60 s without a message. At most 4 run at once.

An answer over `LIMIT_SEC` (1 s) is recorded as late and doesn't count; after 5 s its process is killed. `would_drop` needs two
"false" in time, within 1 s of sending. The prompt's record is kept as ever, and the result is added to it as `haiku`
when it is in (`Service.note_check`, `History.mark`). Only with `haiku_check: "drop"` does `submit` wait for it (`Trial.wait`).

## Memory

With every model loaded the service settles at about 10 to 13 GB. `ps` shows far less, as it leaves out GPU memory: use
`footprint -p <pid>`. Four things grew without end (90 GB in 3.5 hours), and each has its own fix:

- **MLX's buffer cache** (Kokoro, Parakeet): MLX keeps freed buffers for reuse, up to 91 GB on a 96 GB Mac, and each
  sentence length needs new sizes. `memory.limit_mlx_cache` limits it to 1 GB for the whole process, before either model
  loads. 1 GB is as fast as 8; with 0, Parakeet takes 135 ms instead of 81.
- **Objective-C objects** (Canary and Cohere Nano, on PyTorch's Metal backend): Python threads have no autorelease pool, so each
  transcription left about 0.7 MB behind. `transcriber.py` and `cohere_nano.py` run each call in a pool of its own.
- **Compiled graphs** (Canary and Cohere Nano): PyTorch keeps a graph for each tensor shape and has no way to drop them. Clips are padded
  with silence to a multiple of 2.56 s, so there are 12 lengths and not 188. Final transcripts were as accurate; a
  partial cut in the middle of a word can guess that word differently.
- **Autograd history** (the voice detector): run without `inference_mode`, its state kept the history of every block since
  the last phrase, about 2.7 GB for each hour of quiet per microphone.

`memory.py` logs the footprint, MLX's memory and PyTorch's GPU memory every 10 minutes, as a warning over 20 GB. It never
restarts anything.

## Speaker check

`dispatch/voice/speaker.py`. Each endpoint's `VoiceInput` has a `Gate`; the `Embedder` (NeMo ECAPA-TDNN, 192-dim
embeddings, CPU, one call at a time) and the `Voices` store are loaded once in `Models` and shared. The gate is on only
with the check enabled, the model loaded and at least one voice enrolled; otherwise the pipeline runs as without it.

- The gate sees every block and keeps the current run of speech (a pause of 3 blocks ends it). Only while a prompt is
  open does it judge: from 5 voiced blocks on, every 2 blocks, over the last 10 (1.6 s), against each voice's
  closest enrollment (cosine with each recording's mean sample; recordings are kept apart because the mic shifts the
  embedding). verdict True/False/None; None (not judged, or the model failed) counts as the speaker.
- A block judged another voice is silence for `end_silence` and for `last_speech`, so the phrase ends on its usual
  pause. When the verdict turns, `Gate.foreign_tail` judges 5-block windows backwards to find where the other voice
  began, and that stretch goes into the phrase's `cuts`; `kept()` is the phrase without them. A phrase whose speech is
  all another voice is recorded as `other-voice` and not sent.
- While the verdict is another voice, the idle preroll is kept short (6 blocks), so a following wake starts clean.
- Each wake phrase is judged once (`Gate.judge_wake`), whatever `speaker_wake` says, and kept as `speaker.wake`
  `{voice, score, enrolled, by}`. With wake-word samples (`kind: "wake"` enrollments, one embedding per saying) the
  current run of speech, or the run a pause just ended (a lone wake word is heard after its pause), is matched
  against the closest sample with `speaker_wake_threshold` (`by: "wake"`); without, the utterance is judged as speech
  (`Gate.judge`, `by: "speech"`). With `speaker_wake` on, a wake judged another voice is recorded `ignored`.
- Enrolling goes through the endpoint's pipeline (the `enroll` command), so the mic isn't opened twice: it stops
  listening, chimes, keeps the VAD's speech blocks until it has the asked seconds (or 60 s pass), cuts them into 3 s
  samples, transcribes them (the main speech model, for the record shown with it), adds them to the store as a new recording with its
  endpoint and mic, and chimes again. A test (`"test": true`, `POST /v1/voices/test`) records the same way and judges
  the speech instead of storing it. A wake-word enrollment (`kind: "wake"`) keeps each run of speech a pause ends
  (2 to 19 blocks; longer or shorter is left out) as one saying until it has `count`. `Service.enroll`, `/v1/voices*`, `dispatch voices`
  (`dispatch/voices.py`).
- Each phrase's record gets `speaker`: `{voice, score, enrolled, cut, wake}`.

## Session commands

`dispatch/voice/session_commands.py`: `SPECS` lists the commands and their words, `match` finds one (the whole prompt or
nothing), `run` does it on an `agent.Agent`. The pipeline (`VoiceInput.session_command`) and the pages' text boxes
(`Service.typed_command`) both call `AgentTarget.command`, which queues it with that agent's prompts (`stop` and
`which-model` run at once), and publishes each step as a `command` event. `Service` keeps the latest per agent for the
Agent page (`/v1/agents/commands`); the HUD follows the events.

- The session is identified by the process in the screen: `~/.claude/sessions/<pid>.json` has its session ID and whether
  it is idle, busy or waiting for an answer (`Agent.info`). Other sessions in the same folder are never mistaken for it.
- Confirmed by: another session ID (`clear`, `new`), the slash command's own output in the transcript (`model`, `effort`,
  `compact`), the interruption or an idle session (`stop`).
- `/model <name>` and `/effort <level>` also save the default for all new sessions, so the menus are used instead, read
  from the screen and moved one key at a time, with their "use this session only" key (`s`). `/model <name>` is typed only
  when that is already the user's default.
- Escape before Claude has begun to answer puts the prompt back in Claude Code's message box; `stop` clears it, or the
  next prompt would be joined to it.

### Slash commands

`dispatch/voice/slash_commands.py`: `OWN` is the list of Dispatch's own, `menu` what the page offers, `read` what a typed text
is. `Service.typed_slash` does it, for the phone (`typed_prompt`) and the Mac (`desk_prompt`) alike, after their checks; the page
(`notes_viewer/static/slash-menu.js`) only helps to type.

- The session's own become a `session_commands.Command`, so `/model sonnet` is never typed into Claude Code, where it would
  change the default. `/work` runs `dispatch work` as a process (`work.launch`), `/timer` is `add_scheduled`; each leaves a `command`
  event as its plate. `/workers` is answered with `open`, which the page follows.
- **An allowlist.** To Claude Code go only what it lists as somebody's skill or command (`source`), and its own that are prompts
  (`PROMPTS`). So a command that a later version adds is refused, not sent blindly. `TERMINAL` only gives the usual ones better words.
- **The list** is Claude Code's answer to `initialize`, the control request the Agent SDK begins with (`claude_info.py`): a `claude -p`
  in the agent's folder that gets no message, with hooks and MCP servers off and no session saved. It takes 0.1 s, is kept for a
  minute, and has what is hidden or switched off left out already.
- A skill's line in the transcript begins with `<command-message>`; Claude Code's own commands' with `<command-name>`. `agent_view`
  shows the first as the prompt it was.
- Claude Code takes over about 1 KB at once for pasted content, and reads no command in it, so `Agent.type` types a long one in pieces.
- Written for Claude Code 2.1.352, as the menus are.

### How much context is used

`context_used` (`voice/agent.py`) reads it from the transcript: the last reply's input tokens, cached or not, are what `/context` shows (the
same to the last digit it prints, in all four comparisons with 2.1.352, 35k to 41k tokens; the reply's own output is not in it). After `/compact` there is no
figure until the next reply: the transcript's own `postTokens` leaves out the system prompt and the tools. The window's size is Claude
Code's too (`claude_info.Windows`, the `get_context_usage` request), as it depends on the model and on the user's settings: one model
may have 1M tokens and another a limit of 400k. It is asked for once per model, offline; for a model newer than Claude Code knows, once
more with the network. When it says that it is guessing (`unknown-model`), the page shows tokens and no percentage.

## Agents

`dispatch/agent_list.py` has the list of Settings and says which session an action goes to (`settle`); the pipelines, hold to talk, the schedule and
the pages get settled actions. `dispatch/claude_options.py` has what a session starts with. `Agent.start` adds `--model` and `--effort`, and
`promptCacheTtl` to the one `--settings` it passes (Claude Code 2.1.352; it needs 2.1.242), so nothing in `~/.claude` changes. The models and their
effort levels are what Claude Code answers to an `initialize` request, with no prompt (`claude_info.Models`). The cache setting shows in a
transcript's `usage.cache_creation`: `ephemeral_5m_input_tokens` or `ephemeral_1h_input_tokens`.

An agent's session is known by its place, wherever a folder used to name it (events, routes, `report_to`): the folder, for the folder's own session,
or `/Users/me/notes [agent=deep]`. Claude Code keeps all transcripts of a folder together, so sessions of the second kind get a `SessionStart`
hook too, which writes their session ids to `~/.local/state/dispatch/sessions/<screen name>/`. The folder's own transcript is the last active one that is
neither a worker's nor in there. What a session was started with is kept beside its stamp (`agent-<screen name>.options`): when that differs
from the settings, the first prompt after the agent window starts it anew instead of typing `/clear`.

## Permissions and questions

`dispatch/asks.py`. `Agent.start` adds `--settings` with a `PermissionRequest` hook (`asks.py hook <session> <folder>`, run by the
system Python) to the command line of each session, a worker's too. What Claude Code 2.1.352 does with it, as tested:

- The hook gets the exact `tool_input`, also `AskUserQuestion`'s questions and choices, as the question comes up on the terminal's screen, and both
  wait at once: the first answer counts. An answer from a hook whose question is over is ignored, also while another question is open.
- It may wait as long as its `timeout` says (a week here; tested to 14 minutes, past the default of ten). If it dies or prints nothing, the question
  stays on the terminal's screen.
- Refused or interrupted on the terminal, the hook gets SIGTERM. Allowed there, it is *not* stopped, so it watches
  `~/.claude/sessions/<pid>.json`: once `status` is no longer `waiting` since the same moment, the question is over.
- A background sub-agent's question comes to its hook first and to the screen only when the hook ends, with the session `busy`. If the service hasn't
  marked `alive` for 30 s, the hook ends.

The hook writes `~/.local/state/dispatch/asks/<id>.json` and waits for `<id>.answer`. `asks.answer` checks the answer against the question, makes that
file only if there is none (so one answer each), and waits until the hook says it took it (`.taken`); one not taken in 3 s is withdrawn. The hook checks it
again and prints the decision. Every other way out prints nothing.

`Service.check_asks` reads the open questions each second, publishes an `asks` event per agent (its own and its workers', and the prompts held),
says new ones (`asks.sentence`, once per id: `<id>.told`), and adds an "Answer on the Mac" one for a session that waits 3 s with no question from its hook.
The Agent page gets them in `/api/agent`, and answers go to `POST /api/voice/asks/<id>`, which passes them to `POST /v1/asks/<id>/answer` with the agent
they were shown for and the endpoint, whose mute and permission are checked. `static/asks.js` draws the cards for both the page and the HUD. In the HUD
the page tells the panel where its cards are, so that it takes clicks there only (`menubar.Hud.track`).

**The hold.** `Agent.send` takes a ticket (`asks/queue/<session>/`, a file named by the time, with the prompt in it) and types it when it is
the first and no question is open (`Agent.holding`), under a lock, so the service and the workers' supervisors take turns. After pasting it looks once
more before it presses Enter. A ticket whose process is gone is sent by the next sender or by the service. One that was being typed at that moment is
dropped and logged, as it may have been sent. `AgentTarget` takes the
ticket as the prompt is said or typed, so its place doesn't depend on what is still being sent. The session commands that type into the session
don't wait: with a question open they are refused at once (`session_commands.ASKED`), but one that already waits for the turn to end waits
for a question of that turn too. What remains is the moment between that last look and Enter (some milliseconds): a question that comes up just then could get the Enter.

## Hold to talk from the keyboard

The menu bar's process watches the keys (`dispatch/hold_key_mac.py`), as it is never held up by the models; the service listens
(`dispatch/hold_key.py`, `VoiceInput.key_down`). The setting is on each local endpoint (`hold_key`). The menu gets them with its status poll, once a second, and sends which endpoint's keys
did what to `POST /v1/hold-key/press`: `down` at once, with the time of the press, `still` every second, then `up` or
`cancel` (another key, or let go within 0.3 s: a tap).

- **One listener**: one event tap for all the modifiers alone, one handler for all the combinations (each registered with a number),
  and a `Binding` for each endpoint. One press at a time: a second endpoint's is spent until it is let go (`Watcher.began`), and in a hold its
  modifiers don't count as another key (`Alone.rivals`); in the first 0.3 s they do, as it may be a shortcut. `overlap` says which keys can't be on together:
  one set all in the other, with either side's modifiers when one of them is a combination.
- **Modifiers alone**: a listen-only `CGEventTap` on a thread of its own. It can't delay or change a key, so a hung Dispatch
  can't hold up the keyboard. It takes modifier events, key-downs and mouse buttons. Of a key-down it uses only that there was one. Events
  that a program sent (a source pid) don't count, or dictation being typed would cancel its own hold.
- **A combination**: `RegisterEventHotKey`, which tells of the press and the release, keeps the combination from the app in front, and needs
  no permission. An active event tap could do that too, but every key typed in any app would then wait for Python.
- **What a press means** is `Hold` and `Alone`, with no macOS in them, for the tests. A thread runs their clock only while the keys are down.
- **A missed release**: while the keys are held the keyboard's own state is asked every 0.2 s (`CGEventSourceKeyState`). It is
  believed only once it has said that they are down. macOS switches a slow tap off: it is switched on again. Without a `still` for 5 s
  the pipeline drops the hold, as the menu bar's process is gone or stuck.
- **In the pipeline** a hold is the phone's (`hold_down`, `hold_up`). The microphone was open already, so the speech since the
  press is in the utterance under way or in the preroll: `since_press` cuts off what was heard before. On release it goes on
  for `RELEASE_TAIL_SEC` and until the queued blocks are read. A wake phrase said in a hold wins its race with other rooms.
- **Other rooms** (`dispatch/held.py`): the held microphone's blocks are kept in memory (45 s at most, dropped the next time a room asks once the hold is
  35 s over). When another pipeline finds a wake phrase, or finishes a phrase while listening, it transcribes the held blocks of the same
  moments with the main model and lines the two texts up (`echo.Match`). The wake phrase in both, or 60% of the words, means it is the held speech: it is passed over, and
  on the record as `ignored`. A listening room shows no partial text during another's hold. The extra transcription runs only then.

## Sending what an endpoint hears from the page

The Agent page's text box shows what any endpoint hears for its agent, and its round button then sends it (`static/heard-send.js`).

- **Each listening has an id** (`VoiceInput.listen`, from `wake` to `sleep`), which its `voice`, `transcript` and `submitted` events carry. The
  pages get one voice state for all endpoints, so a `voice` event also has `listens`, every listening under way: the words of one that isn't in it go.
- **A tap names the id** it was shown with. `Service.send_heard` puts `send-heard` in that endpoint's commands and waits for the outcome. The pipeline goes
  on for `RELEASE_TAIL_SEC` and until the queued blocks are read, as for a key let go, and then does `submit(by_hand=True)`. If the id isn't the
  one under way any more (the submit word came first, or a newer wake) nothing is done: the answer is `over`.
- **Several at once**: the page stays with the one whose words it shows until that one is over. On a phone its own endpoint comes first, and keeps its microphone button.

## House agent

`dispatch/house.py` runs `claude -p` in `~/.dispatch/house` (not the notes folder, so no notes CLAUDE.md applies),
with the `home-assistant` MCP server copied from `~/.claude.json` into a private (0600) config in that folder. The
restriction is layered, and each layer is enough on its own to stop anything else:

1. `--tools ""` and `--disallowedTools` (Bash, Read, Write, Edit, WebFetch, WebSearch, Agent, Task, Skill, and the rest).
2. `--strict-mcp-config`, with only that server.
3. `--allowedTools "mcp__home-assistant__*"` and `--permission-mode dontAsk`: anything not allowed is refused, not asked.
4. A `PreToolUse` hook (`dispatch/house_guard.py`, passed in `--settings`) that denies any tool whose name does not
   start with `mcp__home-assistant__`. It only ever takes calls away, and it denies input it can't read.
5. `--setting-sources ""`, so user and project settings (hooks, allow rules) are not loaded.

The session is kept for 30 minutes after the last request. Its transcripts are in
`~/.claude/projects/-Users-<you>--dispatch-house`. A failed, timed-out (90 s) or missing `claude` falls back to Assist
for that request (`home.py`).

## Quick questions

`dispatch/quick.py` answers an `ask` wake phrase's question with `claude -p` (no API key is set up, so not the API),
Claude Sonnet at low effort, in `~/.dispatch/quick`. It is locked down as the house agent is, with the web tools in
place of Home Assistant's: `--tools ""` and `--disallowedTools`, `--strict-mcp-config` with only the `dispatch-web`
server, `--allowedTools` its two tools with `--permission-mode dontAsk`, `house_guard.py mcp__dispatch-web__` as the
`PreToolUse` hook, `--setting-sources ""`, and no session kept.

- **Ahead of the question.** `claude` takes about a second to start, so `Targets.aim("ask")` starts one at the wake
  phrase (`Asker.prepare`), and the question is written to it as stream-json when it is complete. One process answers
  one question; one not used within 60 s is stopped. The date, time, timezone and place go in the question, so a
  process started early has the right time.
- **One sentence.** While the target is a quick question (`Targets.asking`), each phrase is cut at its first `?` or
  `!` (`dictation.first_question`), and one that ends like a sentence is sent at once (`VoiceInput.ask`, how "one
  sentence"); one that doesn't waits `AutoSubmit.ask_wait` (1 s, 3 s after a trailing word), whatever the auto-submit
  setting. Sending ends listening, so what follows isn't heard. No origin tag goes with it.
- **Web tools.** `dispatch/quick_web.py` is an MCP server (stdlib, run with the system Python) with `web_search`
  (Google's results column, 4,000 characters) and `read_page` (http(s) only, no local hosts or IP addresses, 6,000
  characters). Each runs `pilot.py --browser pilot` (the dedicated Claude Chrome, port 9223; the browser is fixed in
  the code): `open` a new tab, `text`, then `close` it, also on failure. At most 4 calls per question (the server
  refuses more, and `Asker` gives up after 5 tool uses). The first lookup says "Let me look that up." on the endpoint.
- **Answer or hand-off.** The reply is spoken by `QuickTarget` on the endpoint's speaker. A reply of exactly `[home]`
  or `[agent]` is a hand-off: `Service.quick_handoff` sends it to `ask_home`, or to the endpoint's first `agent:` wake
  phrase (tagged `[from <name>]`, its reply spoken there as a home-asked agent's is), if the endpoint has that
  permission, and says otherwise that it needs more than a quick answer. A failure or 30 s timeout says "Sorry, I
  couldn't answer that just now."
- **Record.** An `ask` event (`text`, `reply`, `handoff`, `ms`, `searches`) goes out, and an `answered` record with the
  reply follows the question's `sent` one in the transcripts (`transcripts.group` keeps them together).

## The companion site's pages in memory

`notes_viewer/static/memory.js` keeps the folder listings, the notes' texts, and each agent's conversation and workers for as
long as the page is open; `app.js` draws from it first and asks the server after. An answer is put in with a number taken when
it was asked for, so a late one never replaces a newer one, and an unchanged one keeps its object, which is how `app.js` knows
there is nothing to redraw. A note's text counts as current while its time and size are the listing's. Dismissing a worker
takes a new number, so a list asked for before can't bring it back. `/api/tree` and `/api/agent` answer 304 to their ETag, also
in the weak form (`W/"..."`) Cloudflare gives it when it compresses. Offline, the service worker's copies are marked
`X-From-Cache: 1`, and only fill what isn't in memory.

A worker's supervisor is looked up with `ps` (`work.alive`), started with `posix_spawn`: the service holds gigabytes of
models, and forking it took about 170 ms a worker and stopped its other threads, every 2 s and at each `GET /v1/workers`.

A message sent shows greyed under the conversation until the transcript has it (`stillWaiting` in `agent.js`). Its turn is the
first one with its text that is newer than what the page had seen when it was sent, in whatever session: Dispatch sends
`/clear` before a message when the agent was left alone for long. A turn settles one copy, so the same text sent twice waits for
two. It is given up when the agent has been idle for two minutes, never while it is busy, and is kept in `sessionStorage`.

## Moving between pages

`moves.js` decides how a page moves in (`kind`, from the two addresses) and runs it as a same-document View Transition;
`moves.css` has the names, given only while one runs, and the durations. `route()` sets the move and a page's first drawing
goes through `enter()` in `app.js`, so the transition starts when the page is ready and a later redraw never moves. What is
around the page (title, buttons, message box) is changed in that same drawing (`settle`), never before it, so a tab changes in one
step; only the tab itself lights up at once. After 0.5 s without an answer the page says it is loading. A redraw nobody asked for
waits while a finger is down (`wait`): replaced under it, a button would get no click. What is
captured takes no taps: the overlay lets them through, the first touch ends the transition, a click that fell on nothing is
given to what is there, and a transition is ended after 1 s whatever happens.

## Pictures

The files the agents work on (`agent_files.py`): an `Index` follows the transcripts of the notes agent, its workers and their sub-agents, reading only
what was added, and keeps the paths they wrote, edited or named; the list is worked out from those when it is asked for. The page asks which paths in
a conversation open (`/api/agent-files/links`, as they are written in it) when the conversation changed, before it draws it, and
`agent-files.js` makes those links, previews and players. One `Audio` element, outside the page, plays for all of them, so a conversation drawn again doesn't stop it.

A web page whose link stands alone in a reply is a card (`alone` in `agent-files.js` has the rule), with a thumbnail: the page itself in a 1200 x 900 frame
at 0.16 of its size. A frame and not a picture made on the Mac: the browser that shows it is one already, inside its own sandbox, while the companion site has
none, and would have to run one on files it doesn't trust and keep the pictures up to date. `/api/agent-files/links` says beforehand what the card
needs (`thumbs.py`: title, and whether anything shows without scripts), as the page can't look into the frame; for the same reason it asks with HEAD before it
makes one, and the thumbnail is the top of the page, not all of it (its height isn't known). At most 6 frames are live (12 with a mouse), the ones nearest to the
screen, made within 300 px of it and taken away beyond 1200. `redraw` leaves the cards that are the same in their place when a
conversation is drawn again, as a frame loads anew when it is moved.

Which of those files the Artifacts tab shows is worked out from the same list (`agent_files.to_look_at`, by the rules in `for_viewing.py`): an agent made it,
pointed to it, and it is something to look at, with one entry for a set. Made is Claude Code's word (Write's result says `create`), or a shell command that wrote the file's
name, or else the file's birth after the session began; once Edit has changed it, its folder's birth, as Edit puts a new file in the old one's place. In Downloads,
Documents and Desktop only the first two count. What may be opened goes by the whole list.

The Artifacts tab (`artifacts.js`, its pages in `app.js`) draws its list from the listings in memory (`/api/tree?texts=0`, without the notes' texts) and the
agents' list, a part at a time (60 rows, 24 cards, more as the end comes near), and a preview when it comes within 400 px of the screen: three are asked for at once,
the newest first, so the browser's few connections stay free. `previews.py` makes them (`/api/preview` for a note, `/api/agent-files/preview` for the
others): the first 1800 characters of a text, which the page draws as Markdown or colours; a JPEG at most 480 px wide of a picture or a PDF's first page,
made by macOS's `sips` in a process of its own (about 20 ms, kept in memory up to 24 MB); for a web page only whether it has a thumbnail,
which is the card's from above. Anything that fails is a 404, and the card keeps its icon.

`viewer.js` shows a picture over the page in a modal `<dialog>`, which leaves the page under it as it is and gives the focus
back. It has an entry of its own in the history at the same address, so Back closes it and `route()` hears nothing; `leave()`
in `app.js` shuts it when another page is shown. It moves with element animations, not a View Transition, so a finger can take
hold of it at any moment.

The service worker (`sw.js`) reads the whole of a file before it answers with it, and compares it with `Content-Length`: a short
one is asked for once more, and is never kept or given from the cache. A worker that only passed the bytes through ended
the pictures still loading when a new version took over. Keeping the copy is under `waitUntil`. Files over 30 MB pass through
and are not kept. `list_dir` reads a picture's size from its first bytes (`picture_size`), so the page leaves its room, and
`/api/raw` answers 304 to its ETag.

## 3D models and links

`model.js` draws an `.stl` with WebGL 2 by itself, with no library: one list of triangles, each lit by the side it shows (worked out in the shader, as the
normals in the files are often wrong). `agent-files.js` loads it with the first model that is opened. `stl.js` reads the file in a worker, as it
arrives, so the file and the model are never both in memory; the page gives the triangles to the graphics card and keeps none.
Nothing is drawn while nothing changes. When its element leaves the page the worker and the graphics memory go with it.

Agents write links to the companion site with its public address. The page may be open at another (the Mac's window is at 127.0.0.1), so `server.py`
puts the address on the page (`data-site`) and `ownLink` in `agent-files.js` makes such a link one of the app's own. The rest open a new window
(`target=_blank`). A web view has none, and by itself does nothing at all on such a click, nor with a download: `window_links.py`
opens those in the browser, and saves these.

## Touch layout

`notes_viewer/static/glass.js` puts `data-glass` on `<html>` when the page is under 1000 px wide, its pointer is a finger and
it isn't Dispatch.app's window; every rule in `glass.css` is under that mark, so desktop browsers and the Mac window are not
touched. Layouts go by size, never by a phone's name: two columns from 640 px, the folded tabs under 640 px wide and 640 px
high, the upright tabs when iOS hands the page a wide inset at one side only (a folding phone's camera strip).

- `app.js` draws both columns whatever the width (`.split`, `.agent-page`), and the stylesheet shows one or two, so
  opening or closing a folding phone redraws nothing. `glass.js` keeps the reader's place as a block and how far into it, and
  puts it back after a change of size; the half-typed message is measured again, and kept in `sessionStorage` in case iOS
  drops the page.
- The keyboard: iOS lays it over the page, and `fitViewport` (app.js) makes the page the part above it while a text box has the
  focus. The viewport tag doesn't ask iOS for `interactive-widget=resizes-content`: Safari obeys it since 27.3, shortens the
  whole layout, and can leave it short afterwards, with an empty bar under the page. `glass.js` asks for it elsewhere (Android).
- iOS can lay a home-screen app out wrong when an open phone is turned from upright to its side: the page starts 82 px down the
  screen, and taps miss. `glass.js` writes the viewport tag anew then (`heal`): only on an open phone, 1.2 s after the last
  change of size, and only when `pageTop` or `scrollY` is below 0 or a finger lands 60 to 100 px from where the page has it. The
  writing itself moves the page, so nothing less starts it. A `documentElement` 82 px short is no sign: it is always so upright,
  and after most turns to the side with the page in its place. `make screen-log` says `ROOT 82 SHORT` and, for the first finger
  after each change, whether it landed where the page is drawn. After a repair on a closed phone, or one being closed, iOS left
  the page 0 px high three times: it is drawn, but a tap finds nothing on it. Then the click, which still comes to the root, is
  given to what is drawn at that place, and a page that gets no click is loaded again, once a minute at most.
- Open and upright iOS lays a strip 82 px high over the page. No touch on it reaches the page, so nothing to tap goes there: the
  titles stand in it, the page starts right under it, and the buttons float on its first line (`data-high` in `glass.css`).
- At most two layers are blurred: the message box and the tabs, or a sheet or menu over them. The colour behind the page
  is one static gradient.
- Safari has the fold's position (Viewport Segments) and posture behind flags only, so the design doesn't use them: the
  columns meet in the middle with 40 px clear, except on Files and Agent, where the list takes 35% when wide.

## Phone endpoint

While the companion site is open and in front, the page holds one session with the service (one per phone; a second page
takes it over). Its microphone is sent (16 kHz, 16-bit, in POSTs of 320 ms, at most 16 KB and 48 KB/s) only while the
button is held or continuous listening is on, and the service feeds it to the pipeline as a microphone's blocks
(`audio.WebMic`). Replies and chimes come back on the same event stream as PCM16, paced to play in real time
(`browser.WebSink`), and play through Web Audio on the phone. The phone's microphone is not sent while a reply plays,
so it doesn't hear itself. Going to the background ends the session, which ends listening on both sides.

The phone never reaches the service directly: the companion site relays its calls (`notes_viewer/voice_control.py`).

## Layout

| Path | What |
| --- | --- |
| `dispatch/app.py`, `__main__.py` | entry point (`python -m dispatch`): logging, service, HTTP server |
| `dispatch/service.py` | wires the audio engine, TTS and each endpoint's voice input together; the event bus |
| `dispatch/audio.py`, `devices.py` | the audio engine (watchdog, reopening, output, chimes); device list and IDs from CoreAudio |
| `dispatch/endpoints.py` | endpoints: permissions, presets, and the check every action goes through |
| `dispatch/agent_list.py`, `claude_options.py` | the agents of Settings, which one an action goes to, and their routes; the model, effort and prompt cache a session starts with |
| `dispatch/config.py` | settings in `~/.config/dispatch/config.json` |
| `dispatch/places.py` | the folders and addresses a user sets: the notes folder, its public address and token file, and Home Assistant's address |
| `dispatch/tts.py` | Kokoro generation and playback |
| `dispatch/memory.py` | the limit on MLX's buffer cache, and the memory line in the log (see Memory) |
| `dispatch/web.py` | the HTTP API and server-sent events |
| `dispatch/transcripts.py` | the transcript history: a JSON Lines file per endpoint, queried by the API, 30 days kept |
| `dispatch/speech_models.py`, `voice/speech.py`, `voice/kept_audio.py` | the speech models: the list, the choice and its routes; loading, running and switching them, and second opinions; the audio kept for those |
| `dispatch/check.py` | how far two models' texts agree: the alignment and the score |
| `dispatch/schedule.py` | timers, alarms and scheduled requests: the store, its thread, the CLI and the MCP server the house agent uses |
| `dispatch/work.py` | worker agents (`dispatch work`): their sessions, reports and follow-ups |
| `dispatch/asks.py` | permissions and questions: the `PermissionRequest` hook, the open questions, their one answer, and the prompts held meanwhile |
| `dispatch/prompt_meta.py` | where a prompt was said, its id and its marks, given to Claude Code by the `UserPromptSubmit` hook |
| `dispatch/pasted.py` | a prompt in a transcript as the pages show it: the tags around pasted text off, workers' reports and scheduled requests told apart |
| `dispatch/voices.py` | `dispatch voices`: list, enroll and remove voices |
| `dispatch/echo_cancel.py` | echo cancellation: what plays on a speaker, lined up with a microphone and taken out of it |
| `dispatch/echo.py` | Dispatch's own voice on a microphone: what was being said, and which words of a transcript it is |
| `dispatch/rules.py` | the false-wake rule: mark a prompt for the agent to check |
| `dispatch/judge.py` | the Haiku check: Claude Haiku's opinion of a prompt those rules flag, only recorded unless `haiku_check` is `drop` |
| `dispatch/heard.py` | `dispatch heard`: what was heard in a spoken prompt, a second opinion on it, and marking one ignored |
| `dispatch/hold_key.py`, `hold_key_mac.py` | hold to talk from the keyboard: the settings, their routes and the press in the service; the event tap, the hot key and the menu's item in the menu bar's process |
| `dispatch/notify.py` | `dispatch notify`: a notification on the phone, through the companion site |
| `dispatch/static/` | the HUD: `hud.html`/`hud.js`/`hud.css`, and `chat.js`/`chat.css` for its conversation (the app's pages are the companion site's) |
| `dispatch/home.py` | Home Assistant's Assist for `home` wake phrases, and the fallback when the house agent fails |
| `dispatch/house.py`, `house_guard.py` | the house agent (`claude -p`, Home Assistant tools only) and its PreToolUse hook |
| `dispatch/quick.py`, `quick_web.py` | quick questions (`ask` wake phrases): Claude Sonnet via `claude -p`, and its web tools over the Claude Chrome (`pilot.py --browser pilot`) |
| `dispatch/log.py` | the service log (rotated) and the recent lines for the UI |
| `dispatch/browser.py` | a phone as an endpoint: its page's session, the talk button, its audio both ways (`WebSink`) |
| `dispatch/status.py` | the Status tab's checks and their cache (`GET /v1/status`) |
| `dispatch/watchdog.py` | the watchdog: probes each job, judges failures (grace, thresholds, backoff, deferral while speaking), restarts or resets audio, writes its last check for the Status tab and its events for the Activity tab (`watchdog-events.jsonl`) |
| `dispatch/supervisor.py` | the app's children: starting, stopping and watching them, and the socket the others ask on |
| `dispatch/bundle.py` | the app's executable: the UI (menu bar, window, single instance) or the service (`--service`) |
| `dispatch/window_links.py` | the window's links to other sites (the browser opens them) and its downloads |
| `dispatch/window_glass.py` | the window's glass: the native view, the page's mark and messages (its page half: `notes_viewer/static/mac-window.{css,js}`) |
| `dispatch/voice/` | voice input: `pipeline.py` (wake phrases, dictation flow), `dictation.py`, `wake_pattern.py` (wake phrases that hear several wordings: read, checked, and made into one regex), `transcriber.py` (Canary), `parakeet.py`, `cohere_nano.py`, `loading.py`, `speaker.py` (speaker check and enrolled voices), `targets.py` (where dictation goes), `agent.py` (the `screen` sessions and sub-agent reader), `session_commands.py` ("clear context" and the rest), `launch.py` (`claude:` windows), `keys.py` |
| `dispatch/held.py` | what is said while an endpoint's keys are held, so the other rooms leave it out |
| `dispatch/notes_viewer/` | the companion site: `server.py`, `auth.py`, `files.py`, `passes.py`, `agent_view.py`, `voice_control.py`, `push.py` (notifications: the devices, and what is worth one), `webpush.py` (their encryption, signature and sending), `static/` (`push.js`: the card that turns notifications on; `hold-key.js`: the Voice input tab's hold to talk; `phone.js` and `phone-worklet.js`: the phone's mic button; `glass.js` and `glass.css`: the touch layout) |
| `dispatch/notes_viewer/ar/` | the camera page: `store.py` (its settings, the roles and what each can never have), `panels.py` (every view and action of both sites), `house.py` (Home Assistant: states and the few calls there are), `sources.py` (printer, server), `mac.py` (this Mac), `routes.py` (the owner's side), `guest.py` (the guest site, its certificate and renewal), `page.py`. In `static/ar/`: `ar.js` (camera, codes, where panels go; both sites), `scan.js` (reading codes, in a worker), `owner.js` (Set up; not on the guest site), `sheet.js` (the codes to print), `vendor/` (zxing-wasm and its licences) |
| `bin/dispatch` | the `dispatch` command: schedule, `work`, `heard`, `voices`, `notify` and `hook` |
| `menubar.py` | the menu bar item (rumps) and the HUD panel, in the UI process. Runs alone too (`python menubar.py`) |
| `app/` | `build.sh`, `launcher.c`, `entry.py`, `Info.plist`, `make_icon.py` |
| `launchd/` | the app's LaunchAgent (`make app` fills in the home folder and this one with `install.py`, into `~/Library/LaunchAgents`, and puts the former ones away) |
| `tests/` | the unit tests (`test_*.py`) and the by-hand scripts (see [development.md](development.md)) |
