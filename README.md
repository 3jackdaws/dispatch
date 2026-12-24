# Dispatch

Voice control for one Mac (Apple Silicon). Say a wake phrase, speak, and Dispatch sends what you said where you want it:

- **Dictation** typed into the app in front.
- **Claude Code**: a new window, or a session that keeps running in the background.
- **Home Assistant**: a Claude agent that can only control the house, or Assist.

It also speaks replies (Kokoro TTS), runs several microphone and speaker pairs at once (one per room, say), and has a
phone app for reading notes and talking to it. Everything runs locally: speech-to-text is NVIDIA Canary-Qwen 2.5B on
MLX.

![Agent tab](docs/screenshots/web-agent.png)

More screenshots are [below](#screenshots).

## Quick start

Needs macOS on Apple Silicon, a Python 3.12 venv at `.venv` with the speech packages (there is no requirements file
yet), the Xcode command line tools, and GNU `screen`. The models download into `~/.cache/huggingface` on first start.

```sh
make app       # build, install to ~/Applications, start at login
```

Then, in System Settings > Privacy & Security, allow **Dispatch** for:

- **Microphone**
- **Accessibility** (typing dictation)
- **Automation** for System Events and Terminal

The models take about 30 s to load (⏳ in the menu bar). Then say **"Computer"**, your request, and **"submit"**.

```sh
make status    # is it running?
make restart   # restart the service
make logs      # tail the log
make uninstall # stop both jobs (the app and the LaunchAgent plists stay)
```

## Using it

### Wake phrases

A wake phrase counts at the start of what you say, not in the middle of a sentence. Each one has a target:

| Target | What happens |
| --- | --- |
| `type` | What you say is typed into the app in front |
| `claude:<dir>` | A new Claude Code window opens in `<dir>` |
| `agent:<dir>` | The prompt goes to a Claude Code session running in the background (`screen -r` to watch it). It keeps its context for 30 minutes between wakes |
| `home` | A Claude agent that can only use Home Assistant handles it, and speaks the reply. Falls back to Home Assistant's Assist if the agent fails |

A prompt to a Claude Code session (`claude:`, `agent:`) starts with the endpoint it was said on, such as `[from Kitchen] turn on the lights`, and the house agent is told the same. Typed dictation (`type`) is only the words, and Assist gets the words as they were said.

Dictation is sent when you say the submit word (`submit`), or by itself after a pause (`auto_submit`: `smart`, a
number of seconds, or `off`).

While you talk to an agent, the **HUD** at the top right shows the conversation. Its Done button hides it.

### Menu bar

🎙 listening · 🔊 speaking · 💤 idle · ⏳ loading · 🔇 voice input off or mic muted · ⚠️ a device is missing ·
⭕ the service is not running.

The menu switches the first endpoint's devices, mutes the mic, stops speech, opens the web UI and quits. Quit stays quit until the next
login.

### Web UI

http://127.0.0.1:8881/, also opened from the menu bar.

- **Agent**: the Claude Code session that voice prompts go to, and its sub-agents.
- **Transcripts**: what each endpoint heard and what became of it. A second model (Parakeet) checks each phrase, and
  low agreement between the two is marked, which helps spot misheard or invented text. Transcripts are kept 30 days in
  `~/.config/dispatch/transcripts/`, including speech with no wake phrase. Delete the files to forget them.
- **Voice input**, **Audio**: settings, devices, endpoints, the mic test.
- **Activity**: recent events and the log.
- **Status**: every part of Dispatch and what it depends on (launch agents, models, devices, the notes viewer, Home
  Assistant), each ok, warn or down, with Restart buttons.

## Endpoints

An endpoint is a microphone, a speaker, and what it is allowed to do. Each listens on its own mic and answers on its
own speaker.

- **Permissions**: `agent`, `terminal` (`claude:` windows), `type` and `home`. A request it isn't allowed is refused
  out loud and runs nothing. Presets: **Private** (all four) and **Public** (`home` only).
- **Wake phrases**: each endpoint picks which phrases it hears and can give a phrase its own target. For example, the
  kitchen sends "Computer" to `home` while the office sends it to `agent:~/notes`.
- **Devices are chosen by name and never swapped silently.** If one is missing, the menu bar shows ⚠️ and Dispatch
  keeps retrying the mic. Speech is never sent to another device. "System default" is a choice of its own: it follows
  whatever macOS's default is at the moment.
- **A phone can be an endpoint**: the notes app (below) has a mic button. Hold to talk, tap to keep listening.

## Phone app (notes viewer)

A read-only web app for the phone: browse and read the notes folder (`~/notes`), follow the Claude Code sessions in it
and the house agent's, start or stop the voice service, mute endpoints, and talk to Dispatch.

```sh
make notes-install   # start it at login (port 8890)
make notes-url       # print the URL with its access token
```

Open the URL once on the phone; a cookie keeps you signed in. To add it to the home screen, use the URL with
`?token=`. The phone's mic button needs https (set `DISPATCH_NOTES_TLS_CERT` and `DISPATCH_NOTES_TLS_KEY` in
`launchd/local.dispatch-notes.plist`, or put it behind a proxy).

Also: `make notes-status`, `notes-restart`, `notes-logs`, `notes-uninstall`.

**Security in short**: the token grants read access to the whole notes folder. Nothing can be changed except the voice
controls. HTML notes run in a sandbox and can't reach other notes or the controls. Don't forward port 8890 on the
router. Details: [docs/notes-viewer-security.md](docs/notes-viewer-security.md).

## Config

`~/.config/dispatch/config.json`. Change settings in the web UI. The service rewrites the file, so edit it by hand
only while the service is stopped.

```json
{
  "endpoints": [
    {"id": "office", "name": "Office", "enabled": true,
     "input": "EMEET OfficeCore M0 Plus", "output": "EMEET OfficeCore M0 Plus",
     "permissions": {"agent": true, "terminal": true, "type": true, "home": true},
     "wake_phrases": null},
    {"id": "kitchen", "name": "Kitchen", "enabled": true,
     "input": "Kitchen Speaker", "output": "Kitchen Speaker",
     "permissions": {"agent": false, "terminal": false, "type": false, "home": true},
     "wake_phrases": [{"phrase": "Computer", "action": "home"}]}
  ],
  "tts": {"voice": "bm_george", "speed": 1.1},
  "voice": {"enabled": true, "wake": true,
            "wake_phrases": [{"phrase": "Input", "action": "type"},
                             {"phrase": "Computer", "action": "agent:~/notes"}],
            "submit_word": "submit", "auto_submit": "smart", "home_mode": "agent",
            "on_wake": "speak --stop", "terminal": null},
  "hud": {"enabled": true, "height": 50}
}
```

- An endpoint's `wake_phrases`: `null` hears all of them. An entry is a phrase (uses its global target) or
  `{"phrase", "action"}` (its own target).
- `home_mode`: `agent` (the house agent) or `assist` (Home Assistant's Assist at `DISPATCH_HOME_URL`, token in
  `~/.config/ha/token.txt`).
- `terminal`: `com.apple.Terminal`, `com.googlecode.iterm2`, or null for the default.
- `on_wake`: a command run on each wake phrase. The default stops speech.

## Troubleshooting

Logs are in `~/Library/Logs/`: `dispatch.log` (the service), `dispatch-ui.log` (menu bar and HUD), and
`*.stderr.log` (crashes).

- **"... not connected"**: a chosen mic or speaker is missing. Connect it, or choose another one.
- **The mic hears nothing**: allow "Dispatch" under Privacy & Security > Microphone, then `make restart`.
- **Typed dictation does nothing**: allow Accessibility, and Automation for System Events. The start-up log line says
  `microphone=... accessibility=...`.
- **The app is not running**: check `make status` and the `*.stderr.log` files. `make app` starts it again.
- **Bluetooth headset mic keeps dropping**: use System default or the Mac's speakers for output.
- **The HUD does not show**: the service must be up. Look in `dispatch-ui.log` for `HUD: panel made`.

## More

- [docs/architecture.md](docs/architecture.md): processes, build, audio engine, the Parakeet check, the house agent's
  lockdown, code layout
- [docs/api.md](docs/api.md): the HTTP API on 127.0.0.1:8881
- [docs/notes-viewer-security.md](docs/notes-viewer-security.md)
- [docs/development.md](docs/development.md): tests, test instances, screenshots

## Screenshots

Made with mock data.

| Transcripts | Voice input |
| --- | --- |
| ![Transcripts tab](docs/screenshots/web-transcripts.png) | ![Voice input tab](docs/screenshots/web-voice.png) |

| Audio | Status |
| --- | --- |
| ![Audio tab](docs/screenshots/web-audio.png) | ![Status tab](docs/screenshots/web-status.png) |

Phone app:

| Files | Note | Sessions |
| --- | --- | --- |
| <img src="docs/screenshots/phone-files.png" width="260" alt="Files"> | <img src="docs/screenshots/phone-note.png" width="260" alt="A markdown note"> | <img src="docs/screenshots/phone-agent.png" width="260" alt="Agent sessions"> |

| Conversation | Conversation (dark) | Voice |
| --- | --- | --- |
| <img src="docs/screenshots/phone-session.png" width="260" alt="A session"> | <img src="docs/screenshots/phone-session-dark.png" width="260" alt="A session, dark"> | <img src="docs/screenshots/phone-voice.png" width="260" alt="Voice controls"> |
