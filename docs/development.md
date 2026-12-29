# Development

The app runs a copy of the code, so rebuild with `make app` after changing `dispatch/` or `menubar.py`. The notes
viewer runs from `.venv` directly; `make notes-restart` picks up changes.

## Tests

`make test` runs the unit tests (`tests/test_*.py`): endpoint settings, permissions and refusals, each endpoint's wake
phrase targets, shared devices (with fake streams), Home Assistant (against a local fake server), the settings and
commands, the house agent (its hook, its command line, the fallback to Assist, and the reply spoken on the asking
endpoint, with Claude mocked), the notes viewer, the sub-agent reader, wake-phrase matching, and the speaker check (`test_speaker.py`, with a fake
embedder that tells the speaker's blocks from a TV's), and hold to talk from the keyboard (`test_hold_key.py`, with made-up key events: no key is
watched or pressed). No models load and no
audio device opens.

By hand, from `.venv/bin/python`:

- `tests/device_test.py`: this Mac's devices by name, and where the wake phrase goes. It opens no device.
- `tests/pipeline_file_test.py WAV [--expect-send PATH | --expect-none]`: runs the real wake and dictation pipeline on
  a 16 kHz WAV in place of the microphone. The Claude Code session is replaced by a recorder, so nothing is typed and no
  session starts. `DISPATCH_TEST_DIR` sets its scratch folder. It loads the enrolled voices, so the speaker check runs
  as in the service; `DISPATCH_VOICES=<file>` points it at another voices file (an empty one: no check).

## Running a test instance

To run the service without touching the devices: `KOKORO_MUTE=1` (speech is simulated), `DISPATCH_NO_VOICE=1` (no
voice input), `DISPATCH_CONFIG=<file>` (separate settings), `DISPATCH_PORT=<port>`, and
`DISPATCH_INPUT_FILE=<wav>` (voice input from a file). `DISPATCH_LOG`, `DISPATCH_UI_LOG`,
`DISPATCH_UI_LOCK`, `DISPATCH_TRANSCRIPTS` and `DISPATCH_VOICES` point it at its own files.

To write speech to a file:
`curl -X POST localhost:8881/v1/audio/speech -d '{"input":"...","response_format":"wav"}' -o out.wav`.

## Screenshots

The images in `docs/screenshots/` are made with mock data: a made-up notes folder, sessions, transcripts and log,
served to the real pages. `docs/make_screenshots.py` makes them again; its docstring says how.
