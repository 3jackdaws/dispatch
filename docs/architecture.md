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
- **A room's voice input** (`Service._run_pipe`) starts again by itself after an unexpected error, on a new pipeline: after
  1 s, then twice as long each time up to a minute, until it has run well for a minute. What was being dictated is
  dropped. Commands and settings sent meanwhile are done when it is back, since the queue outlives the pipeline. The
  Status tab says why it failed and when it tries again; the log has one traceback for each kind of error. A muted or
  removed endpoint isn't started again. Speech needs none of this: a playback error ends its own job only.
- **Why two processes**: speech recognition held the GIL and froze the menu bar and HUD. The UI polls `/status`
  once a second from a worker thread, and counts the service as down only after 3 failed polls in a row.
- **Windows**: a WKWebView window opened from the menu bar, on the notes viewer (`http://127.0.0.1:8890/?token=`, the token read
  from its file, `dispatch/places.py`; the log leaves it out), which shows the Mac's tabs to a request from the Mac itself. A second launch (from Finder, say) shows the
  running window instead (single-instance lock `~/Library/Caches/com.ian.dispatch/ui.lock`, then SIGUSR1). The app
  has no Dock icon (`LSUIElement`).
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
as `Dispatch: from X · heard <id> · N% agree`. On a room's microphone the pipeline first asks `rules.verdict` whether the
prompt looks like a false wake: it may drop it (`VoiceInput.reject`, before the submit chime) or add `· check: <why>`. Dispatch's own voice is taken out
earlier: the speech engine keeps each job's sentences and when they play (`echo.Spoken`), and `VoiceInput.find_wake` and
`own_words` line a transcript up with the ones that could be heard while it was said (`echo.Match`, about 1 ms, only when
there is a wake phrase or a prompt open and something was being said).
`dispatch heard <id>` (`dispatch/heard.py`, `GET /v1/transcripts/heard`, `transcripts.heard`) shows both texts by that
id, and `dispatch heard ignore <id>` marks the record `ignored` when the agent drops the prompt as not really said
(`History.ignore`, rewriting the file in place). The HUD strips the tail when it matches its prompt in the agent's
transcript. If Parakeet fails to load, Canary runs alone and the log says so. Its first
load downloads about 1.2 GB into the Hugging Face cache. Code: `dispatch/check.py` (alignment and agreement),
`dispatch/voice/parakeet.py` (model and checker).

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

## Hold to talk from the keyboard

The menu bar's process watches the keys (`dispatch/hold_key_mac.py`), as it is never held up by the models; the service listens
(`dispatch/hold_key.py`, `VoiceInput.key_down`). The menu gets the setting with its status poll, once a second, and sends what the keys
did to `POST /v1/hold-key/press`: `down` once they were held for 0.3 s, with the time of the press, `still` every second, then `up` or
`cancel`.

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

## The notes site's pages in memory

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

`viewer.js` shows a picture over the page in a modal `<dialog>`, which leaves the page under it as it is and gives the focus
back. It has an entry of its own in the history at the same address, so Back closes it and `route()` hears nothing; `leave()`
in `app.js` shuts it when another page is shown. It moves with element animations, not a View Transition, so a finger can take
hold of it at any moment.

The service worker (`sw.js`) reads the whole of a file before it answers with it, and compares it with `Content-Length`: a short
one is asked for once more, and is never kept or given from the cache. A worker that only passed the bytes through ended
the pictures still loading when a new version took over. Keeping the copy is under `waitUntil`. Files over 30 MB pass through
and are not kept. `list_dir` reads a picture's size from its first bytes (`picture_size`), so the page leaves its room, and
`/api/raw` answers 304 to its ETag.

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
| `dispatch/places.py` | the folders and addresses a user sets: the notes folder, its public address and token file, and Home Assistant's address |
| `dispatch/tts.py` | Kokoro generation and playback |
| `dispatch/memory.py` | the limit on MLX's buffer cache, and the memory line in the log (see Memory) |
| `dispatch/web.py` | the HTTP API and server-sent events |
| `dispatch/transcripts.py` | the transcript history: a JSON Lines file per endpoint, queried by the API, 30 days kept |
| `dispatch/check.py`, `voice/parakeet.py` | Parakeet's second opinion on each phrase: the alignment and agreement, and the background checker |
| `dispatch/schedule.py` | timers, alarms and scheduled requests: the store, its thread, the CLI and the MCP server the house agent uses |
| `dispatch/work.py` | worker agents (`dispatch work`): their sessions, reports and follow-ups |
| `dispatch/prompt_meta.py` | where a prompt was said and its agreement, given to Claude Code by the `UserPromptSubmit` hook |
| `dispatch/voices.py` | `dispatch voices`: list, enroll and remove voices |
| `dispatch/echo.py` | Dispatch's own voice on a microphone: what was being said, and which words of a transcript it is |
| `dispatch/rules.py` | the false-wake rules: send a prompt, mark it for the agent to check, or drop it |
| `dispatch/judge.py` | the Haiku check: Claude Haiku's opinion of a prompt those rules flag, only recorded unless `haiku_check` is `drop` |
| `dispatch/heard.py` | `dispatch heard`: a spoken prompt's two transcriptions side by side, and marking one ignored |
| `dispatch/hold_key.py`, `hold_key_mac.py` | hold to talk from the keyboard: the setting, its routes and the press in the service; the event tap, the hot key and the menu's item in the menu bar's process |
| `dispatch/notify.py` | `dispatch notify`: a notification on the phone, through the notes viewer |
| `dispatch/static/` | the HUD: `hud.html`/`hud.js`/`hud.css`, and `chat.js`/`chat.css` for its conversation (the app's pages are the notes viewer's) |
| `dispatch/home.py` | Home Assistant's Assist for `home` wake phrases, and the fallback when the house agent fails |
| `dispatch/house.py`, `house_guard.py` | the house agent (`claude -p`, Home Assistant tools only) and its PreToolUse hook |
| `dispatch/quick.py`, `quick_web.py` | quick questions (`ask` wake phrases): Claude Sonnet via `claude -p`, and its web tools over the Claude Chrome (`pilot.py --browser pilot`) |
| `dispatch/log.py` | the service log (rotated) and the recent lines for the UI |
| `dispatch/browser.py` | a phone as an endpoint: its page's session, the talk button, its audio both ways (`WebSink`) |
| `dispatch/status.py` | the Status tab's checks and their cache (`GET /v1/status`) |
| `dispatch/watchdog.py` | the watchdog: probes each job, judges failures (grace, thresholds, backoff, deferral while speaking), restarts or resets audio, writes its last check for the Status tab and its events for the Activity tab (`watchdog-events.jsonl`) |
| `dispatch/bundle.py` | the app's executable: the UI (menu bar, window, single instance) or the service (`--service`) |
| `dispatch/window_glass.py` | the window's glass: the native view, the page's mark and messages (its page half: `notes_viewer/static/mac-window.{css,js}`) |
| `dispatch/voice/` | voice input: `pipeline.py` (wake phrases, dictation flow), `dictation.py`, `transcriber.py` (Canary), `loading.py`, `speaker.py` (speaker check and enrolled voices), `targets.py` (where dictation goes), `agent.py` (the `screen` sessions and sub-agent reader), `session_commands.py` ("clear context" and the rest), `launch.py` (`claude:` windows), `keys.py` |
| `dispatch/notes_viewer/` | the notes viewer: `server.py`, `auth.py`, `files.py`, `passes.py`, `agent_view.py`, `voice_control.py`, `push.py` (notifications: the devices, and what is worth one), `webpush.py` (their encryption, signature and sending), `static/` (`push.js`: the card that turns notifications on; `hold-key.js`: the Voice input tab's hold to talk; `phone.js` and `phone-worklet.js`: the phone's mic button; `glass.js` and `glass.css`: the touch layout) |
| `bin/dispatch` | the `dispatch` command: schedule, `work`, `heard`, `voices`, `notify` and `hook` |
| `menubar.py` | the menu bar item (rumps) and the HUD panel, in the UI process. Runs alone too (`python menubar.py`) |
| `app/` | `build.sh`, `launcher.c`, `entry.py`, `Info.plist`, `make_icon.py` |
| `launchd/` | the four LaunchAgents (`make app`, `make notes-install` and `make watchdog-install` fill in the home folder and this one with `install.py`, into `~/Library/LaunchAgents`) |
| `tests/` | the unit tests (`test_*.py`) and the by-hand scripts (see [development.md](development.md)) |
