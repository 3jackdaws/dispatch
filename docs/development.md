# Development

The app runs a copy of the code, so rebuild with `make app` after changing `voice_agent/` or `menubar.py`. The notes
viewer runs from `.venv` directly; `make notes-restart` picks up changes.

## Tests

`make test` runs the unit tests (`tests/test_*.py`): endpoint migration, permissions and refusals, each endpoint's wake
phrase targets, shared devices (with fake streams), Home Assistant (against a local fake server), the settings and
commands, the house agent (its hook, its command line, the fallback to Assist, and the reply spoken on the asking
endpoint, with Claude mocked), the notes viewer, the sub-agent reader and wake-phrase matching. No models load and no
audio device opens.

By hand, from `.venv/bin/python`:

- `tests/device_test.py` and `tests/tts_start_test.py`: checks that open no real device (the second uses fake streams).
- `tests/pipeline_file_test.py WAV [--expect-send PATH | --expect-none]`: runs the real wake and dictation pipeline on
  a 16 kHz WAV in place of the microphone. The Claude Code session is replaced by a recorder, so nothing is typed and no
  session starts. `VOICE_AGENT_TEST_DIR` sets its scratch folder.

## Running a test instance

To run the service without touching the devices: `KOKORO_MUTE=1` (speech is simulated), `VOICE_AGENT_NO_VOICE=1` (no
voice input), `VOICE_AGENT_CONFIG=<file>` (separate settings), `VOICE_AGENT_PORT=<port>`, and
`VOICE_AGENT_INPUT_FILE=<wav>` (voice input from a file). `VOICE_AGENT_LOG`, `VOICE_AGENT_UI_LOG`,
`VOICE_AGENT_UI_LOCK` and `VOICE_AGENT_TRANSCRIPTS` point it at its own files.

To write speech to a file:
`curl -X POST localhost:8881/v1/audio/speech -d '{"input":"...","response_format":"wav"}' -o out.wav`.

## Screenshots

The images in `docs/screenshots/` are made with mock data: a made-up notes folder, sessions, transcripts and log,
served to the real pages. `docs/make_screenshots.py` makes them again; its docstring says how.
