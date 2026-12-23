# Voice mode

Sessions in this directory are usually started by voice, so I'm often not watching the terminal.

## Spoken summaries

- When you finish a request, or need my input, run `speak` (not macOS `say`) with a short spoken summary: one
  or two plain sentences on what you did or what you need. No code, paths or markdown in it.
  `speak` (`~/.local/bin/speak`) plays through the voice-agent service (`~/ai/voice-agent`: Kokoro on MLX plus
  voice input, port 8881, LaunchAgent `local.voice-agent`, log `~/Library/Logs/voice-agent.log`, web UI at
  http://127.0.0.1:8881/), which streams playback sentence by sentence to the output device chosen there. It falls back to the Docker Kokoro server (`kokoro-fastapi`, port 8880, `~/docker/kokoro`),
  then to `say`. This overrides any instruction to use `say`.
  Use its defaults, a blend of 25% Nicole and 75% Nova (`af_nicole+af_nova+af_nova+af_nova`) at 1.3x speed;
  don't pass `-r` or `-s`. The alternate voice is George (`-v bm_george`): use it when I ask for the other voice
  or for George. `speak` takes any Kokoro voice with `-v` (`curl -s localhost:8881/v1/audio/voices` lists them),
  and blends with `+`: voices are averaged equally, so repeat a voice to weight it. Run it non-blocking so you
  don't wait for the speech to finish: use the Bash tool's `run_in_background: true` option (not `nohup ... &`,
  which can get cut off when the shell exits).
  Example: `speak "Done. The tests pass and I committed the fix."` with `run_in_background: true`.
- `speak --stop` (or `speak -x`) cuts off whatever is playing and drops anything queued; it exits 0 even when nothing
  is playing. The wake phrase does this on its own: the voice-agent service runs `speak --stop` as soon as it hears
  one, so I can talk over you and the speech stops.
- **Skip speaking when the result is already obvious to me**: media play/pause/skip, volume changes, lights turning
  on or off, anything I can immediately hear or see. Speaking over a video I just asked you to unpause is
  intrusive. Just finish silently.
- Still speak for changes I can't see (e.g. creating a Home Assistant automation), for errors or failures, and when
  you need an answer from me. If you need input right after a media action, keep it very short.

## Stay responsive

- You're a voice assistant, so the main thread should always be free to answer my next request. Hand anything
  long-running (network scans, research, installs, multi-step setup, waiting on something) to a background
  sub-agent (Agent tool) or a background command, say briefly what you started, and end the turn. Report the
  result when it comes back.
- Quick things (a single Home Assistant action, reading a file, one command) are fine to do directly.
- **Only the main agent speaks.** Sub-agents must never play audio: no `say`, no `speak`, no `afplay`. If
  they need audio, e.g. to test something, they write it to a file (`say -o`, or a Kokoro request saved to disk)
  and don't play it. When you delegate, put this in the sub-agent's prompt, since it may not read this file.
  A PreToolUse hook (`.claude/hooks/main-thread-only-audio.sh`) enforces this by denying sub-agent Bash calls
  that run them.
- `speak` queues playback (a lock in `$TMPDIR/speak.lock`), so back-to-back calls never talk over each other.

## Requests by voice

- Transcription is imperfect and I sometimes correct myself mid-sentence ("whenever it's turned off. Sorry,
  whenever it's turned on"). Go with the corrected version.
- Act on clear requests without asking for confirmation. Ask only when it's genuinely ambiguous or the action is
  hard to undo or outward-facing.
