# HTTP API

The service listens on 127.0.0.1:8881 (`DISPATCH_HOST` and `DISPATCH_PORT` change it) and has no login: only
local processes can reach it, and a request that a website's page sends (its `Origin` isn't this Mac) gets a 403. Errors are 400 with `errors` or `error`, 404 for an unknown id, 503 when the speech
model failed to load.

## Speech

- `POST /v1/audio/play` `{input, voice?, speed?, wait?=true, endpoint?}`: synthesise and play. Returns
  `{status: "done"}`, or `"queued"` with `wait: false`. Without `endpoint` it plays on the first endpoint.
  While speaking output is muted it plays nothing and returns at once, with 200:
  `{status: "muted", muted: true, message}`.
- `POST /v1/audio/speech` `{input, voice?, speed?, response_format: pcm|wav}`: returns the audio and plays nothing.
- `POST /v1/audio/stop`, `POST /v1/audio/chime` `{sound}`, `GET /v1/audio/voices`, `GET /health`.

Speech to a missing speaker fails with HTTP 500; it is never sent to another device.

## Status and control

- `GET /status` (everything), `GET /v1/log?lines=N`, `GET /v1/audio/level?endpoint=` (the mic test).
- `GET /v1/status`: the Status tab's checks, grouped by service (`status.py`), each ok, warn or down, cached 5 s.
- `GET /v1/watchdog?limit=N`: the Activity tab's watchdog part (`watchdog.py`): its last check (`state`), its events oldest
  first (`events`, each `{t, level, kind, text}`, with `label` and `what` for an action), and `restarts` per job in the
  last day. Read from the files the watchdog writes, so it works without the service's own state.
- `POST /v1/config` `{muted?, speaking_muted?, tts?, hud?, notes?: {folder, site}, home?: {url}}`. An endpoint's devices are changed with `POST /v1/endpoints/<id>`.
  `muted` is the microphones; `speaking_muted` (true or false) is what Dispatch says, on every endpoint (also in `/health`, and in `/status` under `tts`).
- `POST /v1/audio/restart` (reopens all streams), `POST /v1/service/restart` (the service exits; the app starts it), `POST /v1/notes/restart` (the app restarts the companion site).

## Endpoints

- `GET /v1/endpoints`
- `POST /v1/endpoints` `{name, input?, output?, enabled?, echo_cancel?, agent?, preset? | permissions?, wake_phrases?}` (201). With no
  preset or permissions, the endpoint is Public.
- `POST /v1/endpoints/<id>`: permissions are merged. Refuses to save a listed wake phrase whose target the
  permissions don't allow, and says which.
- `DELETE /v1/endpoints/<id>`: the last one can't go.

`echo_cancel` (false at first) turns [echo cancellation](architecture.md#echo-cancellation) on; a phone's endpoint refuses it. An
endpoint's `state.echo` is `{state, message}`: `off`, `starting`, `on` or `error`.

`agent` is the agent it uses, an action (`agent:@deep`), or empty. An action can name an agent (below): `agent:@deep`, `claude:@deep`, and
`agent:@` for the default one.

A `wake_phrases` entry is a phrase or `{phrase, action}`, as in the config. A pattern (`(hey|okay) claude`) is named as it is written.

## Voice

- `GET` and `POST /v1/voice/settings` `{voice: {...}}`: checked before saving, 400 with `errors` if a value is bad
  (a wake phrase that can't be read as a pattern, say). `GET /status` has `voice.wake_hears`: for each wake phrase, a wording to `say` and what a pattern `hears`.
- `POST /v1/voice/command` `{cmd}`: `toggle`, `listen`, `sleep`, `press`, `release`, `submit`, `cancel`,
  `wake-toggle`, and `mute` with `on`. While voice input is off, dictation commands return `{ok: false, ignored}`.
  Settings (auto-submit, sounds, the on-wake command) are changed with `POST /v1/voice/settings`.
- `POST /v1/voice/send-heard` `{endpoint, listen, expect?}`: what that endpoint has heard is sent now, without its pause or submit word, as
  if its talk button were let go. `listen` is the id of the listening, as its `voice`, `transcript` and `submitted` events have it (a `voice` event's
  `listens` are all those under way). `expect`: the directory its agent must run in, 403 otherwise. Answers once it is done, with `{outcome}`: `sent`,
  `command` (a session command), `empty` (nothing was heard), `dropped`, or `over` (that listening had ended: nothing was done). 504 when the endpoint's voice input doesn't answer.
- `GET /v1/hold-key` (also `hold_key` in `/status`): hold to talk from the keyboard: `recording`, and `endpoints`, those with a microphone on this Mac: `id`,
  `name`, `enabled`, `keys` and their `label`, `alone` (modifiers only), `action`, the `actions` it can have and the `default`, `problem`,
  and `app` (`{state, message}`: what the menu bar's process says; `ready`, `off`, `permission` or `taken`; null: nothing).
  `POST /v1/hold-key` `{endpoint, enabled?, keys?, action?}` changes one's, 400 with `error` for what can't be, such as keys that
  another endpoint has on.
  `POST /v1/hold-key/record` `{on}`: the page is recording keys, so for 15 s a press starts nothing.
- `GET /v1/agent-list` (also `agents` in `/status`): the agents of Settings: `agents`, each with `id`, `name`, `folder`, `model`, `effort`, `cache`,
  `default`, `used` (what goes to it, in words), `target` (the action that sends to it), `place` (its `directory` everywhere else here), and
  `found` for one that only a wake phrase's folder makes. `POST /v1/agent-list` `{name, folder, model?, effort?, cache?, default?}` adds one, `POST
  /v1/agent-list/<id>` changes one (any of the same), and `DELETE /v1/agent-list/<id>` removes one and closes its session. 400 with `error` for what
  can't be, 409 for one that is in use, works, or is the default of more than one, 404 for one that is gone.
- `GET /v1/claude/models`: the models Claude Code offers, `{models: [{value, name, about, efforts}], default}`; 503 when it doesn't answer.
- `GET /v1/agents` (each agent's directory, screen name and messages, and `places`: every agent's directory, name and wake phrase), `GET /v1/subagents` (the Agent tool's runs in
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
  Slash commands: `work` and `timer` are such commands too (`done` at once), `/workers` adds `open: "workers"`, and a skill or custom
  command `send` (as it was typed into the session). One that can't be run is a 400 with the reason, and nothing is sent.
- `GET /v1/agents/slash?directory=` and `GET /v1/web/<id>/slash?expect=`: the slash commands the Mac's and a phone's text box offer, where
  text may be typed (else 403 or 404), as `{commands, note}`: each `{name, about, hint, aliases, choices: [{name, about}], group}`, `group`
  `dispatch` or `claude`; `note` says why the skills are missing. A phone's has no `work` or `timer`.
- `GET /v1/asks?directory=`: the permissions and questions that the agent there and its workers have open, and the prompts that
  wait for them, as `{asks, held}`. `POST /v1/asks/<id>/answer` `{allow: true|false}` for a permission or `{answers: {<question>: <choice>,
  or a list}}` for a question, with `directory` (the agent it was shown for) and `endpoint` (the first one without it): it counts only while that
  question is open, and once. 400 for an answer that doesn't fit the question, 403 when the endpoint is muted or may not use the agent, 404 when
  the question is no longer open or belongs to another agent, 409 when it was already answered, 504 when the session didn't take the answer (it's withdrawn).
- `GET /v1/transcripts?endpoint=all|<id or name>&since=<epoch>&until=<epoch>&before=<next>&limit=50&group=1`: what the
  endpoints heard, newest first. `group=1` (the default) merges phrases from one endpoint less than 60 s apart into one
  entry with its `parts`; `next` is the `before` for the next page (a group is never split across pages).
- `GET /v1/transcripts/heard?id=<id>&endpoint=all|<id or name>&limit=5&all=0`: what was
  heard in the latest prompts that were sent, or that Dispatch dropped as a false wake or its own voice (`all=1`: every voice session), newest first, as `{heard: [...]}`. Each has
  `id` (the one in the prompt's `heard <id>` hook context, or its `[heard <id>: ...]`), `ts`, `endpoint`, `endpoint_name`, `outcome`, `typed`,
  `prompt` (what was sent, or would have been), `dropped` (why Dispatch dropped it, or None), `canary` (the main model's text, whichever it was), `parakeet` (the other model's, or None when no other heard it), `models` (`{main, second}`, their short names), `second` (`{available, model, why}`: whether a second opinion can be had now), `agreement`, `checked` and `parts`
  (phrases checked, of how many), `silent` (phrases the other model heard nothing in), `weak` (sentences under 50%, each
  `{canary, parakeet, agreement}`), `ignored` (`{ts, reason}` or None), `haiku` (Claude Haiku's check of a flagged prompt, or None: `{place, sentence, full, after, would_drop}`, where
  `sentence` and `full` are `{verdict, s, late?, error?}`, `verdict` is `real`, `false`, `more` or None, and `after` is the seconds from sending) and `voices` (each phrase's speaker match,
  `{voice, score, enrolled, cut?}`, for the phrases judged). With `id`, that prompt on any endpoint;
  404 when there's none. `dispatch heard` prints it.
- `POST /v1/transcripts/heard/<id>/second`: have the backup model hear that prompt's audio, and keep its text on the records. Answers
  when it is done (a first request loads the model) with `{heard, note?}`, `heard` as above. 404 for no such id; 409 with why: the
  audio is gone, no backup is chosen, or it failed. Only from this Mac (403), and the companion site doesn't relay it. `dispatch heard <id> --second`.
- `GET /v1/speech-models`: the speech recognition models: `main`, `backup` (`""` for none), `keep_minutes` and its `keep_choices`, `kept`
  (`{prompts, bytes}`), `changing`, `note` (what went wrong, or `""`), `cautions` (what is untested with this choice) and `models`, each with `id`, `name`, `role`, `state`
  (`not downloaded`, `downloading`, `downloaded`, `loading`, `ready` or `failed`), `progress`, `why`, `can`, `download_gb`, `memory_gb`, `measured` and `license`. It is `speech` in `/status` too.
- `POST /v1/speech-models` `{main?, backup?, keep_minutes?}`: change them. Answers at once with the same; the state is in `GET` while a model
  downloads and loads. 400 for a choice that can't be; 409 while voice input loads or another change is under way.
- `POST /v1/transcripts/heard/<id>/ignore` `{reason?}`: the agent dropped that prompt as not really said; its record
  gets `ignored` and a `history` event goes out. 404 for no such id. `dispatch heard ignore <id> [reason]`.
- `GET /v1/voices`: the enrolled voices (`name`, `samples`, `seconds`, `added`, and `enrollments`: each recording's
  `id`, `kind` (`speech` or `wake`: the wake word, a sample per saying), `added`, `endpoint`, `mic`, `seconds`, `samples`, `text` (what the main speech model heard in it; None from before it was kept)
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
  `error`, `refused`, `home`, `ask`, `agent-transcript`, `subagents`, `workers`, `asks`, `settings`, `history`). `GET /v1/events` adds
  the `audio` and `schedule` events, and starts with the latest `subagents`, `workers` and `asks` event of every agent.

## Internal

- `GET /v1/web/<id>/events`, `POST /v1/web/<id>/audio?session=`, `POST /v1/web/<id>/control`: a phone's page
  (`browser.py`). The companion site relays them; they are not for other clients.
- `POST /v1/hold-key/press` `{endpoint, step: down|still|up|cancel, at?, reason?}` (409 when it starts nothing) and `POST /v1/hold-key/app`
  `{endpoints: {id: {state, message}}}`: from the menu bar's process.
- `POST /v1/choose-folder`, `POST /v1/open-settings` `{what: microphone|accessibility|input}`: for the web UI.
- `GET /`, `GET /ui`, `GET /hud`, `GET /static/<file>`.
- `POST /v1/debug/event` exists only when `DISPATCH_DEBUG=1`.
