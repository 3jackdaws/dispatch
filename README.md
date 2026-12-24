# Dispatch (voice-agent)

Dispatch is the name the user sees: the menu bar item, the web UI, the HUD, the microphone prompt and the notes viewer
on the phone. The folder (`~/ai/voice-agent`), the Python package (`voice_agent`), the launchd labels
(`local.voice-agent*`), the bundle ID (`com.ian.voice-agent`) and the app's path (`~/Applications/Voice Agent.app`)
keep the old name on purpose. macOS ties the microphone and Accessibility grants to the bundle ID and path, and
renaming either could silently lose them.

A local service for one Mac (Apple Silicon, macOS) that does three things:

- **Text to speech**: Kokoro-82M on MLX, played on the chosen output device.
- **Voice input**: wake phrases, speech-to-text with NVIDIA Canary-Qwen 2.5B, and sending what's said to the app in
  front, to a new Claude Code window, to a Claude Code session kept in `screen`, or to Home Assistant's Assist.
- **Audio endpoints**: a microphone and a speaker each, chosen by name, watched, and reopened when they drop out.

## Screenshots

These are made with mock data: a made-up notes folder, sessions, transcripts and log, served to the real pages. The
images are in `docs/screenshots/`; `docs/make_screenshots.py` makes them again (its docstring says how).

**Web UI** (http://127.0.0.1:8881/): the Agent tab follows the Claude Code session that voice prompts go to, with its
sub-agents on the right; Transcripts shows what each endpoint heard, Canary-Qwen next to Parakeet, and what became of it.

![Agent tab](docs/screenshots/web-agent.png)
![Transcripts tab](docs/screenshots/web-transcripts.png)

| Voice input | Audio | Status |
| --- | --- | --- |
| ![Voice input tab](docs/screenshots/web-voice.png) | ![Audio tab](docs/screenshots/web-audio.png) | ![Status tab](docs/screenshots/web-status.png) |

**Notes app** (the [notes viewer](#notes-viewer-dispatch-notes-app) on the phone): files, a rendered note, the Agent
tab's sessions and one conversation (light and dark), and the Voice tab. The mic button above the tabs is the Phone
endpoint: hold to talk, tap to keep listening.

| Files | Note | Sessions |
| --- | --- | --- |
| <img src="docs/screenshots/phone-files.png" width="260" alt="Files"> | <img src="docs/screenshots/phone-note.png" width="260" alt="A markdown note"> | <img src="docs/screenshots/phone-agent.png" width="260" alt="Agent sessions"> |

| Conversation | Conversation (dark) | Voice |
| --- | --- | --- |
| <img src="docs/screenshots/phone-session.png" width="260" alt="A session"> | <img src="docs/screenshots/phone-session-dark.png" width="260" alt="A session, dark"> | <img src="docs/screenshots/phone-voice.png" width="260" alt="Voice controls"> |

## Parts

It is one app, `Voice Agent.app`, with two processes from the same executable, so Activity Monitor and the privacy
prompts name the app rather than `python`:

| Process | LaunchAgent | What it does |
| --- | --- | --- |
| Service (`Voice Agent --service`) | `local.voice-agent` | Speech models, TTS, voice input, the HTTP API and the web UI on 127.0.0.1:8881 |
| UI (`Voice Agent`) | `local.voice-agent-ui` | Menu bar item, HUD and the web UI window. Loads no models; it only polls the service |
| Notes viewer (`python -m voice_agent.notes_viewer`) | `local.notes-viewer` | Phone web app on port 8890. Its own process, run from `.venv`, not in the bundle |

- **Restarts**: both app jobs start at login and restart after a crash (`KeepAlive` with `SuccessfulExit=false`). The
  service's restart exits with status 75 and launchd starts it again. Quit in the menu bar unloads both jobs, so they
  stay quit until the next login.
- **Why two processes**: speech recognition held the GIL and froze the menu bar and HUD. The UI now polls `/status`
  once a second from a worker thread, and counts the service as down only after 3 failed polls in a row.
- **Windows**: the web UI is a WKWebView window opened from the menu bar. A second launch (from Finder, say) shows the
  running window instead (single-instance lock `~/Library/Caches/com.ian.voice-agent/ui.lock`, then SIGUSR1). The app
  has no Dock icon (`LSUIElement`).
- **Build**: `app/build.sh` assembles `app/build/Voice Agent.app`. A small C host (`app/launcher.c`) loads
  libpython from the bundle and runs `voice_agent/` and `menubar.py` in its own process. The stdlib and packages come
  from `.venv` as copy-on-write clones. The code is copied in, so **rebuild after changing `voice_agent/` or
  `menubar.py`**. The signature is ad hoc with the designated requirement set to the bundle ID, so the privacy grants
  survive rebuilds.
- **Permissions** (System Settings > Privacy & Security, each granted to "Voice Agent"): Microphone; Automation for
  System Events and Terminal (typing into the app in front, and `claude:` windows); Accessibility (typed dictation).

## Install and operate

Needs macOS on Apple Silicon, a Python 3.12 venv at `.venv` with the speech packages, the Xcode command line tools
(`clang`, `sips`, `iconutil`) and GNU `screen` for `agent:` phrases. There is no requirements file yet. The models are
loaded through the Hugging Face cache (`~/.cache/huggingface`) and are not in the repo.

```sh
make app          # build, install to ~/Applications and load both LaunchAgents (also: make install)
make status       # launchctl state of both jobs, and /health
make restart      # restart the service (launchd starts it again)
make logs         # tail the service log
make uninstall    # unload both LaunchAgents (the app and the plists stay)
make test         # the unit tests
```

Logs are in `~/Library/Logs/`: `voice-agent.log` (the service, 5 MB, 4 kept), `voice-agent-ui.log` (the UI and HUD) and `*.stderr.log` (crash output that never reached those). The env vars
`VOICE_AGENT_LOG`, `VOICE_AGENT_UI_LOG` and `VOICE_AGENT_UI_LOCK` point a test instance at its own files.

The **menu bar** icon shows the state: 🎙 listening, 🔊 speaking, 💤 idle, ⏳ loading the models, 🔇 voice input off or
mic muted, ⚠️ a device missing or reconnecting (the menu says which), ⭕ the service is not running. The menu has the
state, the current input and output, Mute mic, Voice input, Input and Output device (System default, then each
device), Stop speaking, Start or Restart service, Open web UI, Open log and Quit Dispatch.

The **web UI** is at http://127.0.0.1:8881/, in six tabs: Agent, Transcripts, Voice input, Audio, Activity (devices,
the mic test, recent events and log) and **Status**. Status shows every Dispatch service and what it depends on, each
line ok, warn or down: the `local.*` launch agents (loaded, PID, last exit code), the speech models, Kokoro, each
endpoint (its mic and speaker, or a phone's page), the notes viewer (on this Mac, and https://notes.isogen.net with a
HEAD), the house agent (claude, the Home Assistant MCP entry, the last request), Home Assistant (reachable, token
accepted) and the errors and warnings of the last hour. It refreshes every 5 s while open. The **Restart audio**,
**Restart service** and **Stop speaking** buttons are on this tab. The data is `GET /v1/status` (`status.py`), cached
for 5 s, each check with a short timeout. Light, dark or Auto (follows macOS). The menu bar's "Open web UI" opens it;
Transcripts is at http://127.0.0.1:8881/#transcripts.

**Transcripts** are kept for each endpoint, one record per finished phrase: when, what was heard, the wake phrase and
its target, what became of it (sent, not sent, refused, not for us, ...), what was sent, and the speech's length. They
are in `~/.config/voice-agent/transcripts/<endpoint id>.jsonl` (`VOICE_AGENT_TRANSCRIPTS` moves them), and records older
than 30 days are dropped. Speech with no wake phrase is kept too, as "not for us": delete the files to forget it.

**Parakeet, a second opinion.** Canary-Qwen is an LLM and can write fluent text for noise ("Transcript" for a hiss, "Um"
for silence). Parakeet TDT 0.6B (`mlx-community/parakeet-tdt-0.6b-v2`, through `parakeet-mlx` on Apple silicon) runs on
every finished phrase too, on its own thread, so sending never waits for it. Its text, the mean and lowest token
confidence, the agreement with Canary, whether it heard nothing, and its time go on the phrase's record as `check`. The
agreement comes from one alignment of the two texts (`check.align`): each column is a pair of words, or a word only one
model wrote, with a similarity: 1 for the same word, part credit for a near-miss (a word spelled or sounding nearly the
same, "Lee"/"Lane", "requests"/"request", "okay"/"ok"; two different spellings that sound alike score at most 0.9), 0
for a miss. The agreement is the sum of the similarities over the columns, divided by their number, and the sentences
get the same score over their own columns. The Transcripts tab shows the agreement (amber below 80%, red below 50%, or
"Parakeet heard nothing"), the two texts word by word (near-misses lightly marked with the other model's word as a
tooltip, misses strongly), and each sentence's score when a phrase has more than one.
Parakeet changes nothing that is sent or woken. If it fails to load, Canary runs alone and the log says so. Its first load
downloads about 1.2 GB into the Hugging Face cache, as Canary's does. Check logic: `voice_agent/check.py`; model and
checker: `voice_agent/voice/parakeet.py`.

## Voice input

Each enabled endpoint listens on its own microphone for the wake phrases. A phrase counts near the start of what is
said, including inside a long run of speech (a TV, say). A phrase in the middle of a sentence does not wake the
endpoint. Each wake phrase has a default action, which is its target unless an endpoint gives it another (see Audio
endpoints below):

| Action | What happens |
| --- | --- |
| `type` | Dictation is typed into the app in front, and follows the speaker |
| `claude:<dir>` | A new Claude Code window opens in `<dir>` (Terminal or iTerm) |
| `agent:<dir>` | The prompt goes to a Claude Code session in a detached `screen` named `dial-<name>-<hash>` (`screen -r` to watch it). Nothing has to be in front. `agent_window` (minutes, default 30) is how long an agent keeps its context between wakes |
| `home` | What's said goes to the **house agent** (`voice.home_mode` = `agent`, the default; see below), and the reply is spoken on the endpoint's speaker. With `home_mode` = `assist`, or when the agent fails, it goes to Home Assistant's Assist at `VOICE_AGENT_HOME_URL` (default `http://tiamat.local:8123`); the Assist token is read from `~/.config/ha/token.txt` on each request |

**The house agent** (`voice_agent/house.py`) is a Claude Code session that can do nothing but control Home Assistant.
Each `home` request runs `claude -p` in `~/.dispatch/house` (not the notes folder, so no notes CLAUDE.md applies), with
the `home-assistant` MCP server copied from `~/.claude.json` into a private (0600) config in that folder. The restriction
is layered, and each layer is enough on its own to stop anything else:

1. `--tools ""` and `--disallowedTools` (Bash, Read, Write, Edit, WebFetch, WebSearch, Agent, Task, Skill, and the rest).
2. `--strict-mcp-config`, with only that server.
3. `--allowedTools "mcp__home-assistant__*"` and `--permission-mode dontAsk`: anything not allowed is refused, not asked.
4. A `PreToolUse` hook (`voice_agent/house_guard.py`, passed in `--settings`) that denies any tool whose name does not
   start with `mcp__home-assistant__`. It only ever takes calls away, and it denies input it can't read.
5. `--setting-sources ""`, so user and project settings (hooks, allow rules) are not loaded.

Its system prompt makes it the house controller that replies in one or two spoken sentences. The session is kept for
30 minutes after the last request, so follow-ups have context; its transcripts are in
`~/.claude/projects/-Users-ian--dispatch-house`, and the notes app's Agent tab lists them under **House**. A failed,
timed-out (90 s) or missing `claude` falls back to Assist for that request. In the settings, the **Home control** menu
is `voice.home_mode`. Measured once each for "what lights are on?": Assist about 0.3 s, the house agent about 3.4 s.

Dictation is sent by the submit word (`submit` by default), or by itself after a pause when `auto_submit` is `smart`
(about 2 s after a finished sentence, 8 s after one that trails off), a number of seconds, or `off`.

While dictating to an agent, the **HUD** shows the conversation in a click-through panel at the top right of the screen:
your prompt as you say it, then the replies. It stays while a reply is read (4 s plus 40 ms a character, at most 30 s)
and while the agent is thinking (up to 10 min). Its Done button hides it. `hud.enabled` and `hud.height` (% of the
screen, 20 to 100) set it.

## Audio endpoints and devices

An endpoint is a microphone, a speaker and the permissions it has. Several can run at once. Each one listens on its own
microphone and answers on its own speaker, and the speech models are loaded once and shared.

- **Permissions** are capability flags, checked in `voice_agent/endpoints.py` before anything runs: `agent` (Claude
  Code sessions), `terminal` (`claude:` windows), `type` (typing into the app in front, and the dial's typing) and
  `home` (Home Assistant). A refused request runs nothing. The refusal is spoken once on that endpoint and logged as a
  `refused` event.
- **Wake phrases per endpoint**: the global `voice.wake_phrases` are the phrases there are, each with its default
  action. An endpoint's `wake_phrases` (null for all of them) picks the ones it listens to, and each entry is either a
  plain phrase (it goes to the default action) or `{"phrase", "action"}` (it goes to its own target on this endpoint).
  So the kitchen can send "Computer" and "hey claude" to `home` while the office keeps "Computer" for `agent:~/notes`.
  The settings page offers only the targets the endpoint's permissions allow, and the API refuses to save a listed
  phrase whose target they don't allow (`POST /v1/endpoints/<id>` says which). A permission turned off under a phrase
  that is listed on the default target is refused the same way, so change the phrase's target first. A phrase on
  "all" that can't be used is refused when it is heard, as before.
- **Presets**: Private (all four) and Public (`home` only). An endpoint created through the API with no preset or
  permissions is Public.
- **Devices are chosen by name** and saved by name. Nothing falls back silently. If the chosen microphone or speaker is
  missing, the state says `"<name> not connected"`, the microphone is retried every 2 s, and speech to a missing speaker
  fails with HTTP 500. It is never sent to another device. **System default** is an explicit choice
  (`"input": "System default"`).
- **Reopening**: the input is reopened when its device disappears or changes ID, when no audio arrives for 2 s, when the
  stream stops, or after 3 callback errors within 5 s. Devices are read every 2 s from CoreAudio (`devices.py`).
- **Output** is opened for each speech job and closed after 2 s idle. Chimes play through sounddevice on the same
  output. afplay is not used, because it follows the system default.
- **Same device for input and output** (a speakerphone): each is found by name and side. Opening a Bluetooth headset's
  output can drop its mic, and the watchdog reopens the input. If that happens often, use System default or the Mac's
  speakers for output.
- **Replies** (speech, refusals, Home Assistant's answer, the submit chime) play on the endpoint that heard the request.
  Speech without an endpoint plays on the first one, or on `"endpoint": "<name or id>"` if given.
- **Migration**: a settings file from before endpoints (a top-level `input` and `output`) becomes the endpoint Office,
  with every permission.
- **Kinds**: `local` (the default) is a device on this Mac, chosen by name. `web` is a **phone**: the notes app's page
  in the phone's browser is its microphone and speaker (`voice_agent/browser.py`). A web endpoint has no device, so its
  `input` and `output` are `browser:<id>` and can't be changed, and its `kind` can't be changed either. It has the same
  permissions and wake phrases as a local endpoint, and one more setting, `talk_action`: where hold-to-talk goes. Unset,
  it is the first of its wake phrases' targets that its permissions allow, so a hold goes where the first phrase goes.
  The Phone is `kind: web`, id `phone`, with `agent` and `home` on, `type` and `terminal` off, wake phrases Computer
  (to `agent:~/notes`) and "hey claude" (to `home`), and `talk_action` `agent:~/notes`. Its continuous listening is its
  page's own switch, not the shared `voice.wake` setting.
- **The phone's session**: while the notes app is open and in front, the page holds one session with the service (one
  per phone; a second page takes it over). Its microphone is sent (16 kHz, 16-bit, in POSTs of 320 ms, at most 16 KB and
  48 KB/s) only while the button is held or continuous listening is on, and the service feeds it to the pipeline as a
  microphone's blocks (`audio.WebMic`). Replies and chimes come back on the same event stream as PCM16, paced to play in
  real time (`browser.WebSink`), and play through Web Audio on the phone. The phone's microphone is not sent while a
  reply plays, so it doesn't hear itself. Going to the background ends the session, which ends listening on both sides.

## Config

`~/.config/voice-agent/config.json` (or `VOICE_AGENT_CONFIG`). The service rewrites it on every change, so edit it only
while the service is stopped. Voice settings are normally changed in the web UI or with `POST /v1/voice/settings`, and
apply without reloading the models.

```json
{
  "endpoints": [
    {"id": "office", "name": "Office", "enabled": true, "input": "EMEET OfficeCore M0 Plus",
     "output": "EMEET OfficeCore M0 Plus",
     "permissions": {"agent": true, "terminal": true, "type": true, "home": true}, "wake_phrases": null},
    {"id": "kitchen", "name": "Kitchen", "enabled": true, "input": "EMEET OfficeCore M0 Plus",
     "output": "EMEET OfficeCore M0 Plus",
     "permissions": {"agent": false, "terminal": false, "type": false, "home": true},
     "wake_phrases": [{"phrase": "Computer", "action": "home"}, {"phrase": "hey claude", "action": "home"}]}
  ],
  "muted": false,
  "tts": {"voice": "bm_george", "speed": 1.1},
  "voice": {"enabled": true, "wake": true,
            "wake_phrases": [{"phrase": "Input", "action": "type"},
                             {"phrase": "Computer", "action": "agent:~/notes"}],
            "submit_word": "submit", "auto_submit": "smart", "agent_window": 30,
            "submit_sound": "Blow", "on_wake": "speak --stop", "terminal": null},
  "hud": {"enabled": true, "height": 50}
}
```

- `terminal` is a terminal app's bundle ID (`com.apple.Terminal` or `com.googlecode.iterm2`), or null for the default.
- `on_wake` is a command run when a wake phrase is heard. The default cuts off speech.
- `wake_phrases[].action` is one of the actions above. An endpoint's `wake_phrases` (null means all) is the list of
  phrases it hears, each a plain phrase (the global action) or `{"phrase", "action"}` (its own target on that endpoint).
  A phrase's action has to be one that endpoint's permissions allow.

## API

The service listens on 127.0.0.1:8881 (`VOICE_AGENT_HOST` and `VOICE_AGENT_PORT` change it) and has no login, so
only local processes can reach it. Errors are 400 with `errors` or `error`, 404 for an unknown id, 503 when the speech
model failed to load.

Speech (the Kokoro routes, unchanged from the earlier service):

- `POST /v1/audio/play` `{input, voice?, speed?, wait?=true, endpoint?}`: synthesise and play. Returns
  `{status: "done"}`, or `"queued"` with `wait: false`.
- `POST /v1/audio/speech` `{input, voice?, speed?, response_format: pcm|wav}`: returns the audio and plays nothing.
- `POST /v1/audio/stop`, `POST /v1/audio/chime` `{sound}`, `GET /v1/audio/voices`, `GET /health`.

Status and control:

- `GET /status` (everything), `GET /v1/devices`, `GET /v1/log?lines=N`, `GET /v1/audio/level?endpoint=` (the mic test).
- `POST /v1/config` `{input?, output?, muted?, tts?, hud?}`: input and output change the first endpoint's devices.
- `POST /v1/audio/restart` (reopens all streams), `POST /v1/service/restart` (the service exits; launchd starts it).
- `GET /v1/endpoints`, `POST /v1/endpoints` `{name, input?, output?, enabled?, preset? | permissions?, wake_phrases?}`
  (201), `POST /v1/endpoints/<id>` (permissions are merged), `DELETE /v1/endpoints/<id>` (the last one can't go). A
  `wake_phrases` entry is a phrase or `{phrase, action}`, as in the config above.

Voice:

- `GET` and `POST /v1/voice/settings` `{voice: {...}}`: checked before saving, 400 with `errors` if a value is bad.
- `POST /v1/voice/command` `{cmd}`: `toggle`, `listen`, `sleep`, `press`, `release`, `submit`, `cancel`, `wake`,
  `wake-toggle`, `auto-submit`, `sound`, `on-wake`, and `mute` with `on`. While voice input is off, dictation commands
  return `{ok: false, ignored}`.
- `GET /v1/agents` (each agent's directory, screen name and messages), `GET /v1/subagents` (the Agent tool's runs in
  each agent's session).
- `GET /v1/web/<id>/events`, `POST /v1/web/<id>/audio?session=`, `POST /v1/web/<id>/control`: a phone's page (browser.py).
  The notes viewer relays them; they are not for other clients.
- `GET /v1/transcripts?endpoint=all|<id or name>&since=<epoch>&until=<epoch>&before=<next>&limit=50&group=1`: what the
  endpoints heard, newest first. `group=1` (the default) merges phrases from one endpoint less than 10 s apart into one
  entry with its `parts`; `next` is the `before` for the next page (a group is never split across pages).
- `POST /v1/choose-folder`, `POST /v1/open-settings` `{what: microphone|accessibility}`: for the web UI.
- `GET /v1/voice/events` (server-sent: `voice`, `transcript`, `submitted`, `auto-submit`, `hold`, `agent`, `blocked`,
  `error`, `refused`, `home`, `agent-transcript`, `subagents`, `settings`, `history`). `GET /v1/events` adds the `audio` events.
- `GET /v1/status`: the Status tab's checks, grouped by service (`status.py`), each ok, warn or down, cached 5 s.
- `GET /`, `GET /ui`, `GET /hud`, `GET /static/<file>`.

`POST /v1/debug/event` exists only when `VOICE_AGENT_DEBUG=1`.

## Notes viewer (Dispatch notes app)

A read-only web app for the notes folder (`/Users/ian/notes`, `NOTES_VIEWER_ROOT`) and for the Claude Code sessions in
it (`~/.claude/projects/-Users-ian-notes`, `NOTES_VIEWER_PROJECTS`), for the phone. Code is in
`voice_agent/notes_viewer/`. It listens on port 8890 on all interfaces (`NOTES_VIEWER_HOST`, `NOTES_VIEWER_PORT`) and
starts at login (`make notes-install`). It is separate from `make app`.

- **Files**: folders and files, newest first, dotfiles hidden. Markdown renders with tables, task lists and code
  highlighting. HTML opens full screen in a sandboxed frame, images and PDFs display, and other text shows as plain text. Each file has Raw
  and Download.
- **Agent**: the sessions for the notes folder, newest first. "Open the current session" goes to the one touched in the
  last hour. Prompts and replies are shown, tool calls are counted, and an open conversation refreshes every few seconds
  (ETag). The top of a conversation shows the voice service's live transcription ("Voice agent offline" if it does not
  answer). The bottom lists the session's sub-agents with their status and reports.
- **House**: the Agent tab's switch (Notes | House) lists the house agent's sessions, the requests made to control the
  house and its replies (`?source=house` on `/api/sessions` and `/api/session/<id>`). Read-only, like the rest.
- **Voice**: Start, Restart and Stop (Stop asks first) run launchctl on `local.voice-agent`. Each endpoint has a Muted
  switch (its `enabled` flag, which the endpoint also announces on its speaker), and microphone and speaker pickers. With
  the service down, these show the saved settings and are disabled.

**Getting in:** `make notes-url` prints the URL with the token, for the LAN address and for
`<LocalHostName>.local`. Open it once on the phone. That sets a long-lived HttpOnly cookie. To install it to the home
screen (Safari: Share > Add to Home Screen), do so from the URL that includes `?token=`. HTTPS is not set up, so the
service worker does not register over plain http, and the app is not cached offline. The home-screen icon and standalone
window still work. To enable https, set `NOTES_VIEWER_TLS_CERT` and `NOTES_VIEWER_TLS_KEY` in
`launchd/local.notes-viewer.plist`. The phone must trust that certificate.

**Security:**

- The token is `notes-viewer.token` (gitignored, created with mode 600 on first run; `NOTES_VIEWER_TOKEN_FILE` moves it).
  It is compared in constant time and accepted as `?token=` or as the cookie `nv_auth`. Anyone with it can read the
  notes folder.
- The notes are read-only: GET and HEAD only. The one exception is POST on `/api/voice/...`, the voice controls, which
  also require the header `X-Notes-Viewer: 1`. A cross-site form cannot send that header, and a cross-site fetch would
  need a CORS preflight this server never answers.
- The voice controls are an allowlist: `service/start|stop|restart`, and `endpoints/<id>` with only `enabled`, `input`
  and `output` (the id must be a slug). The voice service's own paths are never passed through. The GETs are
  `/api/voice/status` and `/api/voice/events` (transcript events only).
- The phone's page uses three more routes, all token-checked and relayed by `notes_viewer/voice_control.py`, which
  checks the endpoint id and the session id before any call: `GET /api/voice/web/<id>/events` (the session's stream),
  `POST /api/voice/web/<id>/audio?session=` (raw PCM, at most 16 KB, with the same header rule as the other POSTs) and
  `POST /api/voice/web/<id>/control` (`down`, `up` with `tap`, `off`). The audio POSTs are not logged (one line each
  would fill the log). The phone never reaches the service directly, and the service has no login, so it stays on
  127.0.0.1. No nginx change is needed: the notes site doesn't pass WebSocket upgrades, but the stream is plain
  server-sent events (the backend sends `X-Accel-Buffering: no`), which pass through the current proxy. The mic needs a
  secure context, so the button works over https (notes.isogen.net) or on localhost, not on plain http on the LAN. The
  mic button sits above the tabs: hold to talk, tap to keep listening (tap again to stop).
- Paths are resolved after symlinks and must stay inside the notes folder. A component that starts with a dot is refused.
- HTML notes are served with `Content-Security-Policy: sandbox allow-scripts allow-forms allow-modals allow-popups
  allow-downloads` and without `allow-same-origin`. A note's script therefore runs in an opaque origin: it has no
  `nv_auth` cookie, no localStorage, and its requests to `/api/...` are cross-origin and carry no cookie, so it cannot
  read other notes or use the voice controls. The app's frame has the same sandbox attribute. Top navigation, storage
  and pointer lock are not granted. Popups inherit the sandbox (no `allow-popups-to-escape-sandbox`).
- A note's relative links (images, CSS, classic scripts, other notes) load through a pass: `/api/pass?path=<note>`
  (token-gated) returns `/n/<pass>/<path>`. The pass is HMAC-SHA256 (keyed from the token) over the note's folder and an
  expiry of 12 hours (`passes.py`). It serves only GET and HEAD, only files inside that folder and its subfolders (same
  path checks as above, and symlinks may not leave it), and nothing else: the `/api` routes and the listings need the
  token. An expired pass returns 410 and a refused one 403, each with a short notice; the app renews a note's pass before
  it runs out. Fonts are the one exception to the sandbox's CORS limit (`Access-Control-Allow-Origin: *` for
  `.woff`/`.woff2`/`.ttf`/`.otf` under a pass). Known limits: a note's script cannot read its cookie or storage, so
  anything it needs must come from its own folder; module scripts and `fetch()` of files in the folder fail under the
  sandbox's CORS rules; a link to a note in another folder is refused in the frame.
- The access log writes the request line without its query string (so no `?token=`), and with `/n/<pass>` in place of
  the pass.
- Non-HTML files keep `default-src 'none'` and `frame-ancestors 'self'`. Keep untrusted content out of the folder anyway:
  the sandbox limits a script's reach, it does not make the content safe to show.
- Do not forward port 8890 on the router.

**Operate:** `make notes-status`, `make notes-restart`, `make notes-logs` (`~/Library/Logs/notes-viewer.log`, crash
output in `notes-viewer.stderr.log`), `make notes-uninstall`, `make notes-icons` (regenerates the PNG icons).

## Layout

| Path | What |
| --- | --- |
| `voice_agent/app.py`, `__main__.py` | entry point (`python -m voice_agent`): logging, service, HTTP server |
| `voice_agent/service.py` | wires the audio engine, TTS and each endpoint's voice input together; the event bus |
| `voice_agent/audio.py`, `devices.py` | the audio engine (watchdog, reopening, output, chimes); device list and IDs from CoreAudio |
| `voice_agent/endpoints.py` | endpoints: permissions, presets, and the check every action goes through |
| `voice_agent/config.py` | settings in `~/.config/voice-agent/config.json`, and the migration from before endpoints |
| `voice_agent/tts.py` | Kokoro generation and playback |
| `voice_agent/web.py` | the HTTP API and server-sent events |
| `voice_agent/transcripts.py` | the transcript history: a JSON Lines file per endpoint, queried by the API, 30 days kept |
| `voice_agent/check.py`, `voice/parakeet.py` | Parakeet's second opinion on each phrase: the agreement, the alignment and agreement, and the background checker |
| `voice_agent/ui.html`, `static/` | the web UI (one page, vanilla JS), and `hud.html`/`hud.js`/`hud.css`, `chat.js`/`chat.css` for the agent conversations |
| `voice_agent/home.py` | Home Assistant's Assist for `home` wake phrases, and the fallback when the house agent fails |
| `voice_agent/house.py`, `house_guard.py` | the house agent (`claude -p`, Home Assistant tools only) and its PreToolUse hook |
| `voice_agent/log.py` | the service log (rotated) and the recent lines for the UI |
| `voice_agent/browser.py` | a phone as an endpoint: its page's session, the talk button, its audio both ways (`WebSink`) |
| `voice_agent/status.py` | the Status tab's checks and their cache (`GET /v1/status`) |
| `voice_agent/bundle.py` | the app's executable: the UI (menu bar, window, single instance) or the service (`--service`) |
| `voice_agent/voice/` | voice input: `pipeline.py` (wake phrases, dictation flow), `dictation.py`, `transcriber.py` (Canary), `loading.py`, `targets.py` (where dictation goes), `agent.py` (the `screen` sessions and sub-agent reader), `launch.py` (`claude:` windows), `keys.py` |
| `voice_agent/notes_viewer/` | the notes viewer: `server.py`, `auth.py`, `files.py`, `passes.py`, `agent_view.py`, `voice_control.py`, `static/` (`phone.js` and `phone-worklet.js`: the phone's mic button) |
| `menubar.py` | the menu bar item (rumps) and the HUD panel, in the UI process. Runs alone too (`python menubar.py`) |
| `app/` | `build.sh`, `launcher.c`, `entry.py`, `Info.plist`, `make_icon.py` |
| `launchd/` | the three LaunchAgents (`make app` and `make notes-install` copy them to `~/Library/LaunchAgents`) |
| `tests/` | the unit tests (`test_*.py`) and the by-hand scripts (below) |
| `cutover/` | the scripts and copies from the migration from knob-thing. Historical; not needed to run the app |

`backup/` holds old copies from earlier changes. It is about 1.8 GB and is gitignored, so it is not in the repo.

## Tests

`make test` runs the unit tests (`test_*.py`, 273 tests): endpoint migration, permissions and refusals, each endpoint's wake phrase targets, shared devices
(with fake streams), Home Assistant (against a local fake server), the settings and commands, the house agent (its hook,
its command line, the fallback to Assist, and the reply spoken on the asking endpoint, with Claude mocked), the notes
viewer, the sub-agent reader and wake-phrase matching. No models load and no audio device opens.

By hand, from `.venv/bin/python`:

- `tests/device_test.py` and `tests/tts_start_test.py`: checks that open no real device (the second uses fake streams).
- `tests/pipeline_file_test.py WAV [--expect-send PATH | --expect-none]`: runs the real wake and dictation pipeline on
  a 16 kHz WAV in place of the microphone. The Claude Code session is replaced by a recorder, so nothing is typed and no
  session starts. `VOICE_AGENT_TEST_DIR` sets its scratch folder.

To run the service without touching the devices: `KOKORO_MUTE=1` (speech is simulated), `VOICE_AGENT_NO_VOICE=1` (no
voice input), `VOICE_AGENT_CONFIG=<file>` (separate settings), `VOICE_AGENT_PORT=<port>`, and
`VOICE_AGENT_INPUT_FILE=<wav>` (voice input from a file). To write speech to a file:
`curl -X POST localhost:8881/v1/audio/speech -d '{"input":"...","response_format":"wav"}' -o out.wav`.

## Troubleshooting

- **"speaker: ... not connected"**: the output device is missing. Connect it, or choose another output on purpose.
- **"microphone: ... not connected"**: the same for the input. The engine keeps retrying.
- **No sound from the mic**: macOS denied microphone access. Allow "Voice Agent" under Privacy & Security > Microphone,
  then `make restart`. Until the first prompt is answered, `/status` and the web UI wait on the audio open.
- **Typed dictation does nothing**: give "Voice Agent" Accessibility (and Automation for System Events). The start-up log
  line says `microphone=... accessibility=...`.
- **The app is not running**: check `make status` and the `*.stderr.log` files. Quit from the menu bar stays quit until
  login. `make app` or `launchctl bootstrap` starts it again.
- **Start-up is slow**: Canary takes about 30 s to load. Speech works once Kokoro is ready, a few seconds in.
- **The HUD does not show**: check `voice-agent-ui.log` for `HUD: panel made` and `HUD: page says show=`. The HUD reads
  the service's events, so the service must be up. `/hud` in a browser shows the page itself.
