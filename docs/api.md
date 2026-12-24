# HTTP API

The service listens on 127.0.0.1:8881 (`DISPATCH_HOST` and `DISPATCH_PORT` change it) and has no login, so
only local processes can reach it. Errors are 400 with `errors` or `error`, 404 for an unknown id, 503 when the speech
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
- `POST /v1/config` `{muted?, tts?, hud?}`. An endpoint's devices are changed with `POST /v1/endpoints/<id>`.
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
- `GET /v1/agents` (each agent's directory, screen name and messages), `GET /v1/subagents` (the Agent tool's runs in
  each agent's session).
- `GET /v1/transcripts?endpoint=all|<id or name>&since=<epoch>&until=<epoch>&before=<next>&limit=50&group=1`: what the
  endpoints heard, newest first. `group=1` (the default) merges phrases from one endpoint less than 10 s apart into one
  entry with its `parts`; `next` is the `before` for the next page (a group is never split across pages).
- `GET /v1/voice/events` (server-sent: `voice`, `transcript`, `submitted`, `auto-submit`, `hold`, `agent`, `blocked`,
  `error`, `refused`, `home`, `agent-transcript`, `subagents`, `settings`, `history`). `GET /v1/events` adds the
  `audio` events.

## Internal

- `GET /v1/web/<id>/events`, `POST /v1/web/<id>/audio?session=`, `POST /v1/web/<id>/control`: a phone's page
  (`browser.py`). The notes viewer relays them; they are not for other clients.
- `POST /v1/choose-folder`, `POST /v1/open-settings` `{what: microphone|accessibility}`: for the web UI.
- `GET /`, `GET /ui`, `GET /hud`, `GET /static/<file>`.
- `POST /v1/debug/event` exists only when `DISPATCH_DEBUG=1`.
