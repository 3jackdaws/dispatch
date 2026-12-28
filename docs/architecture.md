# Architecture

## Processes

It is one app, `Dispatch.app`, with two processes from the same executable, so Activity Monitor and the privacy
prompts name the app rather than `python`:

| Process | LaunchAgent | What it does |
| --- | --- | --- |
| Service (`Dispatch --service`) | `local.dispatch` | Speech models, TTS, voice input and the HTTP API on 127.0.0.1:8881 (and the HUD's page) |
| UI (`Dispatch`) | `local.dispatch-ui` | Menu bar item, HUD and the window, which shows the notes viewer. Loads no models; it only polls the service |
| Notes viewer (`python -m dispatch.notes_viewer`) | `local.dispatch-notes` | The app's pages, for the phone and for the Mac's window, on port 8890. Its own process, run from `.venv`, not in the bundle |
| Watchdog (`python -m dispatch.watchdog`) | `local.dispatch-watchdog` | Keeps the three jobs above running and answering, and restarts one that hangs. Its own process, so it works while the service is hung. See the README |

- **Restarts**: both app jobs start at login and restart after a crash (`KeepAlive` with `SuccessfulExit=false`). The
  service's restart exits with status 75 and launchd starts it again. Quit in the menu bar unloads both jobs, so they
  stay quit until the next login.
- **Why two processes**: speech recognition held the GIL and froze the menu bar and HUD. The UI polls `/status`
  once a second from a worker thread, and counts the service as down only after 3 failed polls in a row.
- **Windows**: a WKWebView window opened from the menu bar, on the notes viewer (`http://127.0.0.1:8890/?token=`, the token read
  from `notes-viewer.token`; the log leaves it out), which shows the Mac's tabs to a request from the Mac itself. A second launch (from Finder, say) shows the
  running window instead (single-instance lock `~/Library/Caches/com.ian.dispatch/ui.lock`, then SIGUSR1). The app
  has no Dock icon (`LSUIElement`).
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

## Parakeet check

Canary-Qwen is an LLM and can write fluent text for noise ("Transcript" for a hiss, "Um" for silence). Parakeet TDT
0.6B (`mlx-community/parakeet-tdt-0.6b-v2`, through `parakeet-mlx`) runs on every finished phrase too, on its own
thread, so sending never waits for it. Its text, the mean and lowest token confidence, the agreement with Canary,
whether it heard nothing, and its time go on the phrase's record as `check`.

The agreement comes from one alignment of the two texts (`check.align`): each column is a pair of words, or a word only
one model wrote, with a similarity: 1 for the same word, part credit for a near-miss (a word spelled or sounding nearly
the same, "Lee"/"Lane", "requests"/"request", "okay"/"ok"; two different spellings that sound alike score at most 0.9),
0 for a miss. The agreement is the sum of the similarities over the columns, divided by their number, and the sentences
get the same score over their own columns.

Parakeet changes nothing that is woken, and only one thing that is sent. A prompt to Claude waits up to
`CHECK_WAIT_SEC` (1 s) for the checks of its phrases (each `check.Pending`, started as the phrase is recorded; the
submit phrase's own check starts before sending). If any are in by then, it ends with `[heard <id>: N% agree]`
(`pipeline.heard_tail`; `[heard unchecked]` if not): the agreement over the prompt's phrases, and a random id kept as
`heard` on its `sent` record. For an agent session, `Agent.send` takes that and the `[from X]` tag off before typing the
words, and keeps them for Claude Code's `UserPromptSubmit` hook (`dispatch/prompt_meta.py`), which gives them to Claude
as `Dispatch: from X · heard <id> · N% agree`.
`dispatch heard <id>` (`dispatch/heard.py`, `GET /v1/transcripts/heard`, `transcripts.heard`) shows both texts by that
id, and `dispatch heard ignore <id>` marks the record `ignored` when the agent drops the prompt as not really said
(`History.ignore`, rewriting the file in place). The HUD strips the tail when it matches its prompt in the agent's
transcript. If Parakeet fails to load, Canary runs alone and the log says so. Its first
load downloads about 1.2 GB into the Hugging Face cache. Code: `dispatch/check.py` (alignment and agreement),
`dispatch/voice/parakeet.py` (model and checker).

## Memory

With every model loaded the service settles at about 10 to 13 GB. `ps` shows far less, as it leaves out GPU memory: use
`footprint -p <pid>`. Four things grew without end (90 GB in 3.5 hours), and each has its own fix:

- **MLX's buffer cache** (Kokoro, Parakeet): MLX keeps freed buffers for reuse, up to 91 GB on a 96 GB Mac, and each
  sentence length needs new sizes. `memory.limit_mlx_cache` limits it to 1 GB for the whole process, before either model
  loads. 1 GB is as fast as 8; with 0, Parakeet takes 135 ms instead of 81.
- **Objective-C objects** (Canary, on PyTorch's Metal backend): Python threads have no autorelease pool, so each
  transcription left about 0.7 MB behind. `transcriber.py` runs each call in a pool of its own.
- **Compiled graphs** (Canary): PyTorch keeps a graph for each tensor shape and has no way to drop them. Clips are padded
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
  samples, transcribes them (Canary, for the record shown with it), adds them to the store as a new recording with its
  endpoint and mic, and chimes again. A test (`"test": true`, `POST /v1/voices/test`) records the same way and judges
  the speech instead of storing it. A wake-word enrollment (`kind: "wake"`) keeps each run of speech a pause ends
  (2 to 19 blocks; longer or shorter is left out) as one saying until it has `count`. `Service.enroll`, `/v1/voices*`, `dispatch voices`
  (`dispatch/voices.py`).
- Each phrase's record gets `speaker`: `{voice, score, enrolled, cut, wake}`.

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
`~/.claude/projects/-Users-ian--dispatch-house`. A failed, timed-out (90 s) or missing `claude` falls back to Assist
for that request (`home.py`).

## Phone endpoint

While the notes app is open and in front, the page holds one session with the service (one per phone; a second page
takes it over). Its microphone is sent (16 kHz, 16-bit, in POSTs of 320 ms, at most 16 KB and 48 KB/s) only while the
button is held or continuous listening is on, and the service feeds it to the pipeline as a microphone's blocks
(`audio.WebMic`). Replies and chimes come back on the same event stream as PCM16, paced to play in real time
(`browser.WebSink`), and play through Web Audio on the phone. The phone's microphone is not sent while a reply plays,
so it doesn't hear itself. Going to the background ends the session, which ends listening on both sides.

The phone never reaches the service directly: the notes viewer relays its calls (`notes_viewer/voice_control.py`).

## Layout

| Path | What |
| --- | --- |
| `dispatch/app.py`, `__main__.py` | entry point (`python -m dispatch`): logging, service, HTTP server |
| `dispatch/service.py` | wires the audio engine, TTS and each endpoint's voice input together; the event bus |
| `dispatch/audio.py`, `devices.py` | the audio engine (watchdog, reopening, output, chimes); device list and IDs from CoreAudio |
| `dispatch/endpoints.py` | endpoints: permissions, presets, and the check every action goes through |
| `dispatch/config.py` | settings in `~/.config/dispatch/config.json` |
| `dispatch/tts.py` | Kokoro generation and playback |
| `dispatch/memory.py` | the limit on MLX's buffer cache, and the memory line in the log (see Memory) |
| `dispatch/web.py` | the HTTP API and server-sent events |
| `dispatch/transcripts.py` | the transcript history: a JSON Lines file per endpoint, queried by the API, 30 days kept |
| `dispatch/check.py`, `voice/parakeet.py` | Parakeet's second opinion on each phrase: the alignment and agreement, and the background checker |
| `dispatch/voices.py` | `dispatch voices`: list, enroll and remove voices |
| `dispatch/heard.py` | `dispatch heard`: a spoken prompt's two transcriptions side by side, and marking one ignored |
| `dispatch/static/` | the HUD: `hud.html`/`hud.js`/`hud.css`, and `chat.js`/`chat.css` for its conversation (the app's pages are the notes viewer's) |
| `dispatch/home.py` | Home Assistant's Assist for `home` wake phrases, and the fallback when the house agent fails |
| `dispatch/house.py`, `house_guard.py` | the house agent (`claude -p`, Home Assistant tools only) and its PreToolUse hook |
| `dispatch/log.py` | the service log (rotated) and the recent lines for the UI |
| `dispatch/browser.py` | a phone as an endpoint: its page's session, the talk button, its audio both ways (`WebSink`) |
| `dispatch/status.py` | the Status tab's checks and their cache (`GET /v1/status`) |
| `dispatch/watchdog.py` | the watchdog: probes each job, judges failures (grace, thresholds, backoff, deferral while speaking), restarts or resets audio, writes its last check for the Status tab and its events for the Activity tab (`watchdog-events.jsonl`) |
| `dispatch/bundle.py` | the app's executable: the UI (menu bar, window, single instance) or the service (`--service`) |
| `dispatch/window_glass.py` | the window's glass: the native view, the page's mark and messages (its page half: `notes_viewer/static/mac-window.{css,js}`) |
| `dispatch/voice/` | voice input: `pipeline.py` (wake phrases, dictation flow), `dictation.py`, `transcriber.py` (Canary), `loading.py`, `speaker.py` (speaker check and enrolled voices), `targets.py` (where dictation goes), `agent.py` (the `screen` sessions and sub-agent reader), `launch.py` (`claude:` windows), `keys.py` |
| `dispatch/notes_viewer/` | the notes viewer: `server.py`, `auth.py`, `files.py`, `passes.py`, `agent_view.py`, `voice_control.py`, `static/` (`phone.js` and `phone-worklet.js`: the phone's mic button) |
| `menubar.py` | the menu bar item (rumps) and the HUD panel, in the UI process. Runs alone too (`python menubar.py`) |
| `app/` | `build.sh`, `launcher.c`, `entry.py`, `Info.plist`, `make_icon.py` |
| `launchd/` | the four LaunchAgents (`make app`, `make notes-install` and `make watchdog-install` copy them to `~/Library/LaunchAgents`) |
| `tests/` | the unit tests (`test_*.py`) and the by-hand scripts (see [development.md](development.md)) |
