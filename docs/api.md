# HTTP API

The service listens on 127.0.0.1:8881 (`DISPATCH_HOST` and `DISPATCH_PORT` change it) and has no login: only
local processes can reach it, and a request that a website's page sends (its `Origin` isn't this Mac) gets a 403. Errors are 400 with `errors` or `error`, 404 for an unknown id, 503 when the speech
model failed to load.

## Speech

- `POST /v1/audio/play` `{input, voice?, speed?, wait?=true, endpoint?}`: synthesise and play. Returns
  `{status: "done"}`, or `"queued"` with `wait: false`. Without `endpoint` it plays on the first endpoint.
- `POST /v1/audio/speech` `{input, voice?, speed?, response_format: pcm|wav}`: returns the audio and plays nothing.
- `POST /v1/audio/stop`, `POST /v1/audio/chime` `{sound}`, `GET /v1/audio/voices`, `GET /health`.

Speech to a missing speaker fails with HTTP 500; it is never sent to another device.

## Status and control

- `GET /status` (everything), `GET /v1/log?lines=N`, `GET /v1/audio/level?endpoint=` (the mic test).
- `GET /v1/status`: the Status tab's checks, grouped by service (`status.py`), each ok, warn or down, cached 5 s.
- `GET /v1/watchdog?limit=N`: the Activity tab's watchdog part (`watchdog.py`): its last check (`state`), its events oldest
  first (`events`, each `{t, level, kind, text}`, with `label` and `what` for an action), and `restarts` per job in the
  last day. Read from the files the watchdog writes, so it works without the service's own state.
- `POST /v1/config` `{muted?, tts?, hud?, notes?: {folder, site}, home?: {url}}`. An endpoint's devices are changed with `POST /v1/endpoints/<id>`.
- `POST /v1/audio/restart` (reopens all streams), `POST /v1/service/restart` (the service exits; launchd starts it).

## Endpoints

- `GET /v1/endpoints`
- `POST /v1/endpoints` `{name, input?, output?, enabled?, preset? | permissions?, wake_phrases?}` (201). With no
  preset or permissions, the endpoint is Public.
- `POST /v1/endpoints/<id>`: permissions are merged. Refuses to save a listed wake phrase whose target the
  permissions don't allow, and says which.
- `DELETE /v1/endpoints/<id>`: the last one can't go.

A `wake_phrases` entry is a phrase or `{phrase, action}`, as in the config.

## Voice

- `GET` and `POST /v1/voice/settings` `{voice: {...}}`: checked before saving, 400 with `errors` if a value is bad.
- `POST /v1/voice/command` `{cmd}`: `toggle`, `listen`, `sleep`, `press`, `release`, `submit`, `cancel`,
  `wake-toggle`, and `mute` with `on`. While voice input is off, dictation commands return `{ok: false, ignored}`.
  Settings (auto-submit, sounds, the on-wake command) are changed with `POST /v1/voice/settings`.
- `GET /v1/hold-key` (also `hold_key` in `/status`): hold to talk from the keyboard: `enabled`, `keys` and their `label`, `endpoint`, `action`, `alone`
  (modifiers only), `places` (the endpoints it can listen on, each with its `actions` and `default`), `problem`, `recording`, and `app`
  (`{state, message}`: what the menu bar's process says; `ready`, `off`, `permission` or `taken`).
  `POST /v1/hold-key` `{enabled?, keys?, endpoint?, action?}` changes it, 400 with `error` for what can't be.
  `POST /v1/hold-key/record` `{on}`: the page is recording keys, so for 15 s a press starts nothing.
- `GET /v1/agents` (each agent's directory, screen name and messages), `GET /v1/subagents` (the Agent tool's runs in
  each agent's session), `GET /v1/workers?directory=` (the `dispatch work` workers reporting to that agent, newest
  first: `id`, `title`, `label`, `status`, `doing` (its latest tool call or text), `started`, `ended`, `error`, ...),
  `GET /v1/workers/<id>` (one, with its session's transcript as `messages`, read as an agent's are, and `busy`),
  `POST /v1/workers/<id>/tell` `{text}` (a follow-up pasted into the worker's session, as `dispatch work tell`; 404 for
  no such worker, 409 when its session has ended, 400 for empty text or over 8000 characters),
  `POST /v1/workers/<id>/dismiss` (the X on a finished worker's card, as `dispatch work dismiss`: it leaves the lists,
  its session is closed if it was still up, and a `workers` event goes out at once; 404 for no such worker, 409 while
  it's running),
  `GET /v1/subagents/<id>/messages?directory=`. Worker statuses: `running`, `idle`, `failed`, `cancelled`, `closed`.
- `GET /v1/agents/commands?directory=`: the session commands ("clear context", "switch to sonnet") said or typed to that
  agent since its session was last cleared, oldest first, as `{commands}`: the latest `command` event of each, `{id, step,
  command, state, title, detail, said, spoken, directory, session, at, endpoint}`. `command` is `clear`, `new`, `model`,
  `which-model`, `effort`, `compact` or `stop`; `state` is `running`, `waiting` (for Claude's turn to end), `done` or
  `failed`. `POST /v1/agents/prompt` and `POST /v1/web/<id>/prompt` add `command` (its id) to the reply when the text was one.
- `GET /v1/transcripts?endpoint=all|<id or name>&since=<epoch>&until=<epoch>&before=<next>&limit=50&group=1`: what the
  endpoints heard, newest first. `group=1` (the default) merges phrases from one endpoint less than 60 s apart into one
  entry with its `parts`; `next` is the `before` for the next page (a group is never split across pages).
- `GET /v1/transcripts/heard?id=<id>&endpoint=all|<id or name>&limit=5&all=0`: what Canary-Qwen and Parakeet each
  heard in the latest prompts that were sent, or that Dispatch dropped as a false wake or its own voice (`all=1`: every voice session), newest first, as `{heard: [...]}`. Each has
  `id` (the one in the prompt's `heard <id>` hook context, or its older `[heard <id>: N% agree]`), `ts`, `endpoint`, `endpoint_name`, `outcome`, `typed`,
  `prompt` (what was sent, or would have been), `dropped` (why Dispatch dropped it, or None), `canary`, `parakeet` (None when nothing was checked), `agreement`, `checked` and `parts`
  (phrases checked, of how many), `silent` (phrases Parakeet heard nothing in), `weak` (sentences under 50%, each
  `{canary, parakeet, agreement}`), `ignored` (`{ts, reason}` or None), `haiku` (Claude Haiku's check of a flagged prompt, or None: `{place, sentence, full, after, would_drop}`, where
  `sentence` and `full` are `{verdict, s, late?, error?}`, `verdict` is `real`, `false`, `more` or None, and `after` is the seconds from sending) and `voices` (each phrase's speaker match,
  `{voice, score, enrolled, cut?}`, for the phrases judged). With `id`, that prompt on any endpoint;
  404 when there's none. `dispatch heard` prints it.
- `POST /v1/transcripts/heard/<id>/ignore` `{reason?}`: the agent dropped that prompt as not really said; its record
  gets `ignored` and a `history` event goes out. 404 for no such id. `dispatch heard ignore <id> [reason]`.
- `GET /v1/voices`: the enrolled voices (`name`, `samples`, `seconds`, `added`, and `enrollments`: each recording's
  `id`, `kind` (`speech` or `wake`: the wake word, a sample per saying), `added`, `endpoint`, `mic`, `seconds`, `samples`, `text` (what Canary heard in it; None from before it was kept)
  and `fit` (similarity with the voice's closest other recording, None for its only one)), `loaded` (the speaker
  model), `ready`, `latency` (`{n, median_ms, p95_ms}` or None), `enrollment` (the latest recording: `{name, endpoint,
  state, seconds, heard, samples, text, error, test, kind, count, clips}`, state `recording`, `done` or `failed`;
  `clips`: the wake word's sayings heard so far; a test adds `voice`, `score`, `enrolled`, `threshold`), and the
  settings `check`, `threshold`, `wake`, `wake_threshold`.
- `POST /v1/voices/enroll` `{name, endpoint?, seconds?, kind?, count?}`: record `seconds` (5 to 30, default 12) of
  speech on an endpoint's mic (default: the first) and add it to the voice `name` (1 to 40 characters) as a new
  recording. `kind: "wake"`: the wake word instead, said `count` times (3 to 10, default 5) with a pause after each. It
  returns at once; poll `GET /v1/voices` for `enrollment`. 400 for a bad name or length, 404 for no such endpoint, 409
  when the model isn't loaded or a recording is already running. `POST /v1/voices/enroll/cancel` stops it.
- `POST /v1/voices/test` `{endpoint?, seconds?, kind?}`: record `seconds` (2 to 30, default 4) and judge it against the
  enrolled voices, enrolling nothing (`kind: "wake"`: one saying of the wake word, against the wake-word samples); the result is `enrollment` as above. 409 also when no voice is enrolled.
- `DELETE /v1/voices/<name>`: forget a voice; `DELETE /v1/voices/<name>/enrollments/<id>`: one recording of it (the
  voice goes with its last). 404 for no such voice or recording.
- `GET /v1/voice/events` (server-sent: `voice`, `transcript`, `submitted`, `auto-submit`, `hold`, `agent`, `command`, `blocked`,
  `error`, `refused`, `home`, `ask`, `agent-transcript`, `subagents`, `workers`, `settings`, `history`). `GET /v1/events` adds
  the `audio` and `schedule` events, and starts with the latest `subagents` and `workers` event of every agent.

## Internal

- `GET /v1/web/<id>/events`, `POST /v1/web/<id>/audio?session=`, `POST /v1/web/<id>/control`: a phone's page
  (`browser.py`). The notes viewer relays them; they are not for other clients.
- `POST /v1/hold-key/press` `{step: down|still|up|cancel, at?, reason?}` (409 when it starts nothing) and `POST /v1/hold-key/app`
  `{state, message}`: from the menu bar's process.
- `POST /v1/choose-folder`, `POST /v1/open-settings` `{what: microphone|accessibility|input}`: for the web UI.
- `GET /`, `GET /ui`, `GET /hud`, `GET /static/<file>`.
- `POST /v1/debug/event` exists only when `DISPATCH_DEBUG=1`.
