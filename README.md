# Dispatch

Voice control for one Mac (Apple Silicon). Say a wake phrase, speak, and Dispatch sends what you said where you want it:

- **Dictation** typed into the app in front.
- **Claude Code**: a new window, or a session that keeps running in the background.
- **Home Assistant**: a Claude agent that can only control the house, or Assist.
- **Quick questions**: one sentence, answered aloud in a second or two by Claude Sonnet, which can search the web.

It also speaks replies (Kokoro TTS), runs several microphone and speaker pairs at once (one per room, say), and has a
phone app for reading notes and talking to it. Everything runs locally: speech-to-text is NVIDIA Canary-Qwen 2.5B on
the Mac's GPU.

![The Agent page on the Mac](docs/screenshots/mac-agent.png)

More screenshots are [below](#screenshots).

## Quick start

Needs macOS on Apple Silicon, the Xcode command line tools, GNU `screen`, and [uv](https://docs.astral.sh/uv/) to install
the Python packages. The models download into `~/.cache/huggingface` on first start.

```sh
uv venv --managed-python --python 3.12 .venv   # uv's own Python: the app bundle needs its libpython
uv pip install -r requirements.txt             # about 200 packages
make app             # build, install to ~/Applications, start at login
make notes-install   # the notes app, which is also Dispatch's window
```

Then, in System Settings > Privacy & Security, allow **Dispatch** for:

- **Microphone**
- **Accessibility** (typing dictation)
- **Automation** for System Events and Terminal
- **Input Monitoring**, only if [hold to talk](#hold-to-talk-from-the-keyboard) asks for it

**Set your paths.** Open Dispatch's window from the menu bar and go to the Status tab, Folders and addresses. Leave a field
empty for its default.

| Setting | Default | Where to change it |
| --- | --- | --- |
| Notes folder | `~/notes` (create it, or choose another) | Status tab, then `make notes-restart` |
| Home Assistant's address | `http://homeassistant.local:8123` | Status tab |
| Home Assistant's token | the file `~/.config/ha/token.txt` | put a long-lived access token in it |
| Notes site: the https address for your phone | none: no phone setup until it's set | Status tab |
| Where a wake phrase's agent works | the notes folder, until you change a wake phrase | Voice input page |
| The notes app's token file | `notes-viewer.token` in this folder | `notes.token_file` in the [config](#config) |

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
| `ask` | A quick question: one sentence, sent as soon as it ends (no submit word; what's said after it is ignored), and answered aloud on the same speaker by Claude Sonnet. See [Quick questions](#quick-questions) |

A prompt to an agent session (`agent:`) is only the words said. Where it was said reaches Claude as context from a
Claude Code `UserPromptSubmit` hook (`dispatch hook prompt`, `dispatch/prompt_meta.py`, installed in
`~/.claude/settings.json`), such as `Dispatch: from Kitchen · heard 3fa9c2 · 94% agree`: Dispatch keeps the endpoint
and agreement for the prompt just before typing it, and the hook hands them over once, for that prompt in that folder.
A prompt typed at the keyboard gets none. A new Claude Code window (`claude:`) has the tags typed in, as
`[from Kitchen] turn on the lights [heard 3fa9c2: 94% agree]`, and the house agent is told `[from Kitchen]` too.
Typed dictation (`type`) is only the words, and Assist gets the words as they were said.

Dictation is sent when you say the submit word (`submit`), or by itself after a pause (`auto_submit`: `smart`, a
number of seconds, or `off`).

#### Session commands

Said to an agent (`agent:`) as the whole prompt, these are for its Claude Code session itself. Dispatch does them in the
session and never sends them as a prompt. The submit word is optional, "please" and "can you" are fine, and typing one in
the Agent page's text box works too.

| Say | What happens |
| --- | --- |
| "clear context" (or the conversation, session, chat) | The conversation is cleared |
| "new session", "start a new session", "restart Claude" | Claude Code is restarted |
| "switch to Sonnet", "use the Opus model", "set the model to Haiku", "switch to Opus 5.5", "switch to the default model" | The model changes (Opus, Sonnet, Haiku or Fable) |
| "which model are you using?", "what's the current model?" | The model is said |
| "set effort to high", "max effort" (low, medium, high, extra high, max) | The reasoning effort changes |
| "compact", "compact the context" | The conversation is summarised to free up context |
| "stop", "stop that", "interrupt" | Claude stops what it is doing |

A sentence with these words in it is still a prompt ("clear the table in my notes"), and so is one said after other
words of the same prompt. Listening stops after a command, so its spoken outcome isn't heard as dictation.

The outcome is spoken where the command was said ("Session cleared.", "Now using Sonnet 5.5."), shown in the HUD's well
with a ⌘ on a teal tint (red when it failed), and as a plate across the Agent page's conversation. It says done only once
Claude Code has confirmed it (its transcript, or its own session file); otherwise it says what went wrong. While Claude is
working, a command waits for it to finish and says so (10 minutes at most), and prompts said after it wait behind it.
"stop" and "which model" don't wait. A model or effort chosen this way is for that session only: it lasts through "clear
context" but not "new session", and the default for other sessions stays as it is.

The words and what they do are in `dispatch/voice/session_commands.py`. It works Claude Code's own menus, so a Claude Code
update that changes them can make a switch fail (written for 2.1.352).

**Two rooms, one wake.** When the same wake phrase is heard on two or more room microphones within 1.5 s (`WAKE_RACE_SEC`
in `dispatch/voice/pipeline.py`), only the loudest one answers. Loudness is the loudest 160 ms of the phrase at each
microphone. The other endpoint's session stops quietly: it chimes nothing, types nothing and sends nothing. The log has
one `wake race` line for each decision, with the levels and the winner. The first room to hear a phrase starts at once
(its chime isn't held back), so a quieter room that hears it first still chimes before a louder room takes over. Until
the 1.5 s are up, the answering room's typing waits (it catches up after), and a submit said within them waits too. A
phone's wake or talk button is never part of this.

While you talk to an agent, the **HUD** at the top right shows the conversation as the Agent page does (the same
messages, tool calls, Markdown, sub-agent and worker cards, drawn by `static/chat.js`, from the service's events and
the same session), plus schedule cards. Below the conversation it shows the sub-agents running while Claude
works, and the agent's [workers](#worker-agents-long-tasks-in-the-background) that are running or finished since the
prompt. It shows "working…" until Claude's turn ends in the session's transcript, including prompts Claude Code queued
while it was busy. Its Done button hides it. It takes no other clicks, so a transcript opens only on the Agent page.

The HUD stays away while Dispatch's window is open, also when the window is behind others, on another Space or on another
display. It shows when the window is minimized, closed or hidden (Cmd-H), in the middle of a prompt too, and goes again
when the window is back. In the window, what you are saying shows on the Voice page, and on the Agent page when it is said
to the agent picked there; other pages don't show it.

### Hold to talk from the keyboard

Hold a key in any app and talk, with no wake phrase; let go and it is sent. It is off until you turn it on: Voice input page,
Hold to talk, or the menu bar item's **Hold ... to talk**.

- **The keys**: **Right Option** at first. By itself it does nothing in macOS or in apps, no shortcut of macOS uses it alone, and
  it is under the right thumb. **Change** records others: press them together and let go. One or more modifiers alone will do
  (left and right are told apart; Fn has a button), or a function key, or a combination with Control, or with Command and Option.
  What types something, an app's Command shortcut, or one that macOS uses itself is refused.
- **Where it goes**: the first endpoint (Office), as if you had said its first agent wake phrase ("Computer"). Both can be
  changed to what the endpoint's permissions allow. Muted, or with voice input off, it plays the stop chime and doesn't listen.
- **It is the phone's talk button on a room's microphone**: the same chimes, 0.3 s more after you let go, no false-wake rules, no
  voice check while held, and pauses don't send it. It starts after 0.3 s, since a tap does nothing, but what you say from the
  press on is in the prompt.
- **Shortcuts and special characters** work as before: with modifiers alone, pressing any other key (or a click in the first
  second) means it isn't for Dispatch, and what was said is dropped. It is also how to cancel. The Transcripts tab has it.
- **What the app in front gets**: modifiers alone still reach it, and do nothing there by themselves. A combination doesn't.
- **It ends by itself**, with nothing sent, when the Mac sleeps or is locked, or after 3 minutes (a stuck key). A release that
  went unseen is noticed on the keyboard itself, and counts as letting go.
- **Password fields**: while an app has secure keyboard entry on (a password field, or a terminal's setting), modifiers alone
  are paused. A combination isn't.
- **Permission**: modifiers alone need macOS's Input Monitoring. Accessibility, which Dispatch has for typing, normally
  covers it, so nothing should be asked; if it is missing the page says so, with a button. A combination needs none. Dispatch never reads
  which other keys you press, only that one was, and keeps or logs none of it.
- **Fn** depends on the keyboard: many not made by Apple never send it, and macOS has its own use for it (System Settings,
  Keyboard, Press 🌐 key to: Do Nothing).

### Menu bar

🎙 listening · 🔊 speaking · 💤 idle · ⏳ loading · 🔇 voice input off or mic muted · ⚠️ a device is missing ·
⭕ the service is not running.

The menu switches the first endpoint's devices, turns hold to talk on and off, mutes the mic, stops speech, opens the app's window and quits. Quit stays quit until the next
login.

### The app on the Mac

Dispatch.app's window (opened from the menu bar) is the [notes viewer](#phone-app-notes-viewer), the same app as on
the phone, at http://127.0.0.1:8890/ with its token (the window reads the [token's file](#config); http://127.0.0.1:8881/
sends this Mac's browser there too). A window 1000 px wide or more docks the menu as a sidebar and puts the Sub-agents
panel beside the conversation. On the Mac itself it has more than on the phone: a picker of every agent on the Agent
page, and an **On this Mac** part of the menu with the service's own tabs. These are only for a request from the Mac
itself, never through the tunnel even with the token (see
[notes-viewer-security.md](docs/notes-viewer-security.md#from-the-mac-itself)).

The window is glass where that helps: the left menu is macOS's own Liquid Glass, with the desktop showing through, and the
toolbar's buttons and the message box float over the page. Notes, the conversation, lists and cards stay solid. The page
runs up under the title bar: drag the window by the empty part of its top. It is solid with **Reduce transparency** on
(System Settings, Accessibility, Display), in full screen, and when narrower than 1000 px. Desktop browsers
look as they did; the phone has [its own glass](#phone-app-notes-viewer).

- **Agent**: the Claude Code session that voice prompts go to (the notes agent, or any agent from the picker), and its
  sub-agents and workers (below). A text box under the conversation types to it as if said on the Mac's first
  endpoint (Office). Under each prompt Dispatch sent, a
  small caption says where from and how far Parakeet agreed, such as `Office · 96% agree` (`unchecked`: not checked in
  time; nothing: typed at the keyboard; `check: ...`: marked as a possible false wake). Tapping a sub-agent or a worker
  shows its transcript in its place, live while it runs, with a back button; the box is off then for a sub-agent, and
  sends a follow-up to a worker ("To the worker:").
- **Transcripts**: what each endpoint heard and what became of it. A second model (Parakeet) checks each phrase, and
  low agreement between the two is marked, which helps spot misheard or invented text. Transcripts are kept 30 days in
  `~/.config/dispatch/transcripts/`, including speech with no wake phrase. Delete the files to forget them. A prompt
  its agent dropped as not really said is marked "agent ignored it" (see [What was heard](#what-was-heard)).
  What Dispatch dropped by itself, a false wake or its own voice, is marked "Dispatch dropped it", with both models'
  texts, their agreement and why, so a real request that was lost can be spotted.
- **Voice input**, **Audio**: settings, devices, endpoints, the mic test.
- **Activity**: recent events, the watchdog (below) and the log, each folding away (remembered in that browser). The
  schedule is the **Schedule** page.
- **Status**: every part of Dispatch and what it depends on (launch agents, the watchdog, models, devices, the notes
  viewer, Home Assistant), each ok, warn or down, with Restart buttons.

## Endpoints

An endpoint is a microphone, a speaker, and what it is allowed to do. Each listens on its own mic and answers on its
own speaker.

- **Permissions**: `agent`, `terminal` (`claude:` windows), `type`, `home` and `ask`. A request it isn't allowed is
  refused out loud and runs nothing. Presets: **Private** (all five) and **Public** (`home` and `ask`).
- **Wake phrases**: each endpoint picks which phrases it hears and can give a phrase its own target. For example, the
  kitchen sends "Computer" to `home` while the office sends it to `agent:~/notes`.
- **Devices are chosen by name and never swapped silently.** If one is missing, the menu bar shows ⚠️ and Dispatch
  keeps retrying the mic. Speech is never sent to another device. "System default" is a choice of its own: it follows
  whatever macOS's default is at the moment.
- **A phone can be an endpoint**: the notes app (below) has a mic button. Hold to talk, tap to keep listening.

### Quick questions

An `ask` wake phrase ("Quick question, what day is New Year's Day?") is for a question with a short answer. The
question is the first sentence said: it is sent as soon as it ends (the usual 0.8 s pause, or 1 s when it doesn't end
like a sentence, 3 s when it trails off with "and" or a comma), without the submit word, and anything said after it is
not heard. `claude -p` with Claude Sonnet (`claude-sonnet-5-5`, low effort) answers in one or two spoken sentences,
told the date, time, timezone and that it's in Beaverton, Oregon (`dispatch/quick.py`). It is started when the wake
phrase is heard, so it is ready by the time the question ends.

It answers straight away when it can, and searches the web only for current things (weather, news, scores, hours). Its
only tools are `web_search` and `read_page` (`dispatch/quick_web.py`), which open a tab in the dedicated **Claude**
Chrome profile (the chrome-pilot skill's `pilot.py --browser pilot`, never your own Chrome), read its text and close
it: no clicking, typing, forms or sign-ins, at most 4 lookups, 30 s in all. While it searches, the speaker says "Let
me look that up."

A question about the house goes to the house agent (if the endpoint has `home`), and one that needs your files, notes,
email or calendar goes to the endpoint's first `agent:` wake phrase (if it has `agent`), which says "I'll ask Claude."
and answers aloud when done. Otherwise it says it can't. The question and answer are in Transcripts.

Typical times, from the end of the question to the answer (add the 0.8 s pause and speech): about 1 s for one it
knows (the date, a fact), and about 3 s with one web search.

## Schedule (timers, alarms, later requests)

Each entry belongs to the endpoint it was set from: a timer or alarm rings (chime, then a spoken line) on that
endpoint's speaker, and a later request runs as if it was said there, with its reply spoken there.

- **Kinds**: a **timer** (`--in 10m`), an **alarm** (`--at 7:30`, the next 7:30; also `tomorrow 7:30`, `fri 18:00`,
  `2027-01-02 07:30`), or an **action**: `--prompt "..."` sent at that time to `--target agent` (the endpoint's agent
  session, or `agent:<dir>`) or `--target home` (the house agent). Any of them can repeat: `--every "daily 7:30"`,
  `"weekdays 6:30"`, `"mon,wed,fri 18:00"`, `"every 2h"`. Times are local and recomputed each time, so DST is handled.
- **Permissions**: an action needs the endpoint's permission both when set and when it runs. A Public endpoint can only
  schedule `home` requests.
- **Voice**: "set a timer for ten minutes", "how long is left on the timer" and "cancel the timer" (a home wake phrase)
  are answered by Dispatch itself. Alarms and later home requests go to the house agent, which has schedule tools
  fixed to the endpoint that asked and to home requests only.
- **CLI** (`make cli` links `~/.local/bin/dispatch`): `dispatch timer 10m [label] -e Office`,
  `dispatch schedule add --at|--in|--every ... -e <endpoint> [-l label] [-p prompt -t agent|home]`,
  `dispatch schedule list [--done]`, `dispatch schedule cancel <id|label|all>`. It takes explicit times; the agent calling
  it turns "in half an hour" into `30m`.
- **API**: `GET /v1/schedule` (entries, done, and the latest `events`), `POST /v1/schedule`
  (`{"in"|"at"|"every", "endpoint", "label", "prompt", "target"}`), `DELETE /v1/schedule/{id|label|all}`. The app's
  Schedule page lists entries with cancel buttons.
- **Cards**: whatever sets or cancels an entry (voice, CLI, house agent, API, phone), the service publishes a
  `schedule` event: `set`, `cancelled`, `rang` (a timer or alarm), `ran` (an action; with the agent's `directory`),
  `refused` or `missed`. The HUD shows each as a card among the messages (icon, kind, label, endpoint, countdown,
  recurrence, state). A
  request that ran for an agent opens the HUD on that agent so its reply shows.
- **Persistence**: `~/.config/dispatch/schedule.json` holds absolute due times (UTC epoch), written atomically. After
  a restart an overdue one-off still fires, saying how late it is; a missed repeating entry runs once if it is less
  than 3 hours late, otherwise it skips to its next time.

## What was heard

A spoken prompt to Claude comes with Parakeet's agreement with what Canary-Qwen heard, and an id for looking closer:
in the hook's context for an agent session (above), typed onto the end in a window opened for Claude Code:

```text
Dispatch: from Kitchen · heard 3fa9c2 · 18% agree
[from Kitchen] Unlock the front door. [heard 3fa9c2: 18% agree]
```

The agreement is over all the prompt's phrases, wake phrase included. Before sending, Dispatch waits up to a second for
Parakeet's checks (59 ms typically, 150 ms at the 95th percentile). If none is in by then, or Parakeet isn't loaded, it
says `unchecked`. Typed prompts, typing into apps, and Home Assistant requests get neither. Parakeet's text is never
added to the prompt; the agent fetches it when the number is low:

```sh
dispatch heard 3fa9c2              # Canary's and Parakeet's texts side by side, the agreement, the weakest sentences
dispatch heard -e Kitchen -n 3     # an endpoint's latest prompts, sent or dropped by Dispatch (--all: every voice session; --json)
dispatch heard ignore 3fa9c2 false wake   # the agent dropped it: marked in the Transcripts tab
```

```text
3fa9c2  Kitchen  Sat 14:02:31  sent  18% agree  (2 of 2 phrases checked)
  Canary:   Computer unlock the front door. Submit.
  Parakeet: thanks for watching
  weak:     "Computer unlock the front door." / "thanks for watching" (12% agree)
  sent:     Unlock the front door.
```

**False wakes.** A prompt that a wake phrase started on a room's microphone (a `local` endpoint) is looked at before it is
sent (`dispatch/rules.py`):

- **Marked for a check** when the wake phrase doesn't start a sentence in either model's finished text ("my computer is
  slow", or it isn't there at all). A few words before it are fine ("okay, computer"). The prompt is sent, and its context
  ends with why, for the agent to run `dispatch heard <id>` before acting on it:
  `Dispatch: from Kitchen · heard 3fa9c2 · 94% agree · check: wake word mid-sentence` (or `wake word missing`; an
  unchecked one says `heard 3fa9c2 · unchecked · check: ...`). In a window opened for Claude Code it is typed, as
  `[heard 3fa9c2: 94% agree, check: wake word mid-sentence]`. Typing into apps, home control and quick questions
  have nobody to check, so nothing is marked there.
- **Dropped** when the two models agree less than 20%, or less than 70% with no wake phrase in the finished text. A drop is
  silent: no chime, nothing sent, and what was typed into an app is taken back out. The service log says why, and the
  record's outcome is `rejected`, with the reason.

- **Dispatch's own voice** (`dispatch/echo.py`): what it is saying, on any speaker, is lined up with what a room's microphone
  heard then, with room for misheard words. A wake phrase it said itself, with at least three words in a row as it spoke
  them, doesn't wake it (and doesn't stop the reply), and a phrase that is all its own speech is left out of a prompt being
  dictated. You can still talk over a reply, in the same breath too, or answer with its words: only the wake phrase it said
  is passed over, not yours, and a prompt that shares four words in a row with the speech around it is sent, marked `check: may be
  Dispatch's own voice`. A lone "Computer" over a sentence that has the word in it wakes once the phrase ends.

Phones are exempt, and so is anything started or sent with the dial or a talk button. A prompt with a phrase Parakeet
didn't check in time is never dropped for its score. The submit chime waits for the agreement: usually it's in already
(auto-submit waits 2 s or more after the last word); after the submit word it comes about 60 ms later. The setting
`voice.false_wake_rules` (`true`) turns all of it off.

**The Haiku check** (`dispatch/judge.py`): a second look at the prompts those rules flag, the ones whose wake phrase is in the middle of
a sentence or missing. Claude Haiku reads the transcript (text only, never audio) and says whether it was said to Dispatch: once at the first sentence
after the wake phrase, and again on the whole prompt with Parakeet's text beside Canary's. Only "false" both times counts
against a prompt. "More" (too little to tell), an error, or an answer later than 1 s doesn't. A prompt that starts with the wake phrase is
never judged, nor one from a phone, or started or sent by hand. The setting `voice.haiku_check`:

- `log` (the default): the verdicts, how long they took and whether they would have dropped the prompt go on its record, and
  nothing else happens: no prompt waits for them, changes or is dropped. `dispatch heard` and the Transcripts tab show
  them beside what the agent did with the prompt.
- `drop`: a prompt that is "false" both times is dropped, as the rules drop one. A flagged prompt waits up to 1 s for it.
- `off`: Haiku isn't asked, and no `claude` is started for it.

```text
  Haiku:    first sentence false (0.41 s), whole prompt false (0.38 s) -> would have dropped it
```

To change it: `curl -X POST localhost:8881/v1/voice/settings -H 'Content-Type: application/json' -d '{"voice": {"haiku_check": "drop"}}'`.

Parakeet only writes what it hears, so when the two disagree, it's Canary's text to doubt: a false wake, or words
invented from noise. A prompt an agent decides wasn't really said is dropped quietly, with no reply and nothing spoken;
Dispatch expects nothing back, so a silent turn raises no error. `dispatch heard ignore` records why on the prompt's
transcript record (`ignored`). API: `GET /v1/transcripts/heard`, `POST /v1/transcripts/heard/<id>/ignore`
([docs/api.md](docs/api.md)). The CLI runs from the repo (`bin/dispatch` → `dispatch/heard.py`), and the tail and the
routes come with the service.

## Voices (speaker recognition)

A prompt ends after a pause (0.8 s) in the speaker's speech. A TV, a game or someone else talking in the room could keep
it open, with their words added to it. Once you enroll your voice, speech in any other voice counts as silence while a
prompt is open: the prompt ends on the usual pause, and the other voice's words are cut out of what is transcribed. A
phrase that is all another voice is dropped (`other voice` in the Transcripts tab).

Enroll from the Voice input tab (Voices: a name, the mic, **Record**), or from the command line:

```sh
dispatch voices enroll Ian -e Kitchen    # talk normally between the chimes (12 s; -s 5..30); Ctrl-C cancels
dispatch voices                          # the voices and each recording: mic, when, fit, what was said (--json)
dispatch voices enroll Ian -e Kitchen --wake   # say the wake word 5 times (-n 3..10), a pause after each
dispatch voices test -e Office           # say something: whose voice it matches and the score (enrolls nothing)
dispatch voices test -e Office --wake    # say the wake word once: its score against the recorded wake words
dispatch voices remove Ian 2             # forget one recording (or, without the id, the whole voice)
```

Enroll each person who gives prompts, **on each mic they use**: a voice recorded on one mic matches less on another
(Ian's Kitchen and Office recordings score 0.57 against each other, two Office ones 0.74). Each recording is kept
apart, and speech is scored against the closest one, so recordings on different mics don't blur each other. **+ More**
adds a recording. Each recording shows its mic, when, *matches the others* (its similarity with the voice's closest
other recording: a low one sounds unlike the rest, so another mic, or someone else) and what Canary heard in it, so you
can check it's you. **Try my voice** listens for 4 s and shows the closest voice and the score. Only embeddings (192
numbers per 3 s of speech) and the text are kept, in `~/.config/dispatch/voices.json`, no audio.

**The wake word** is too short to judge against speech recordings: Ian's real lone "Computer" scored 0.09 to 0.32
against his speech recordings (longer wake phrases 0.35 to 0.58), so a threshold that lets it through lets other
voices through too. **Record wake word** (or `--wake`) records the wake word itself, said 5 times with a pause after
each, as one sample per saying; a wake phrase is then judged against the closest of those samples, with its own
*Wake-word threshold* (`speaker_wake_threshold`, 0.60). With synthetic voices the same voice scored 0.83 to 0.96 and
other voices up to 0.51 that way; check yours with **Try wake word** and the scores in the Transcripts tab before
turning *Wake phrase must be an enrolled voice* on. Record it on each mic, as with speech.

- **Settings** (Voice input → Voices): *Leave out other voices* (`speaker_check`, on), *Threshold* (`speaker_threshold`,
  0.30: the lowest similarity that counts as an enrolled voice; raise it if other voices get in, lower it if your own
  is cut), *Wake phrase must be an enrolled voice* (`speaker_wake`, off: a wake phrase in another voice is ignored),
  and *Wake-word threshold* (`speaker_wake_threshold`, 0.60, used once the wake word is recorded).
- **Pass-through**: with nobody enrolled, the check off, or the model failing to load or to run, nothing changes. Until
  the first judgement (0.8 s of speech) speech counts as the speaker's, so nothing is lost at the start.
- **Model**: NeMo's ECAPA-TDNN (`ecapa_tdnn`, 24 M parameters) on the CPU. The first load downloads about 100 MB.
- **Latency**: a judgement every 320 ms of speech, only while a prompt is open: about 14 ms each (median; the table
  shows the live median and 95th percentile), so about 7 ms per 160 ms block. When the voice changes, up to 5 more
  find where it changed (about 70 ms, once). Idle listening costs nothing; each wake phrase is judged once (about
  14 ms), with `speaker_wake` off too, for the record.
- **Transcripts**: each phrase shows the closest enrolled voice and its score, and what was cut from it; a wake's own
  judgement (by the wake-word recordings, or as speech without them) is in the voice's hover text and the record's
  `speaker.wake`. `dispatch heard` lists them as `voices:`.
- **Short phrases pass**: a phrase under 0.8 s of speech (a "Thank you" after the wake) is never judged, so it counts
  as the speaker's. Once a wake said in the kitchen was refused by the Kitchen mic but passed on the Office mic, which
  heard it faintly, and the short "Thank you" after it went through there unjudged.

## Worker agents (long tasks in the background)

`dispatch work` starts a worker: a Claude Code session of its own (interactive, in a detached GNU screen, with the
agent session's command and auto permission mode) that works in the background and reports back each time it's done.
Nothing waits on it: the command prints an id and exits. The worker's supervisor is detached, so it outlives the turn
that started it, and the session stays up afterwards for follow-ups.

```sh
dispatch work "Summarise the errors in the server log" -d ~/code/website -l logs -e Office -t "Summarise the log errors"
dispatch work list                 # ids, status, label or title, when started, folder (--all: the dismissed too)
dispatch work show logs            # status, the latest activity and reply, the screen and session (id, prefix or label)
dispatch work tell logs "Which one is the oldest?"   # a follow-up; reported like the first answer
dispatch work cancel logs          # presses Escape: stops the turn under way, which isn't reported
dispatch work close logs           # quits its session
dispatch work dismiss logs         # off the lists (its session closed if still up); --all-finished: every one not running
screen -r dispatch-worker-<id>     # watch it, or take over (ctrl-a d leaves it running)
```

- **Options**: `-d` the folder it works in (default: this one), `-l` a label, `-t`/`--title` a short human-readable
  title, `-e` the endpoint the report is for, `--report-to` the agent session the report goes to (default the notes folder's,
  the notes agent), and `--close-after` the minutes idle before its session is closed (default 120).
- **Title**: without `--title`, the task's first sentence (clipped) stands in until the worker's supervisor has asked
  Claude Haiku for a 3 to 7 word one (`claude -p --model haiku`, no tools, a few seconds, before the worker starts). If
  that fails the first sentence stays. It is in `meta.json` (`title`) and `dispatch work show`.
- **The session**: screen `dispatch-worker-<id>` (its own, even when it shares a folder with the agent or another
  worker), running `claude --permission-mode auto --session-id <uuid>` in `-d`, with the worker's rules appended to the
  system prompt in place of the agent's speaking ones. The task is pasted in as the first prompt. Its transcript is a
  normal Claude Code session under `~/.claude/projects`, recorded in `meta.json` (`session`, `transcript`). The agent
  session's own transcript reader leaves workers' sessions out, so a worker in `~/notes` never takes over the notes
  agent in the HUD, the Agent page or the phone app (which lists it, tagged `worker`).
- **Folder trust**: in a folder Claude Code hasn't been told to trust, the worker fails at once and says so (and
  reports it): run `claude` there once and trust it, then start the worker again.
- **Turns and reports**: the supervisor follows the transcript. When a turn ends and the transcript then stays quiet
  for 3 s (nothing queued starts another turn) with no background task out, the worker is `idle` and its last reply is pasted into the reporting session as one line,
  `[worker <id> "<title>" done] <reply> (Task: ... Full result: dispatch work show <id>)`, with `from Office` in its
  hook context, so the agent knows where to speak it. Each `tell` pastes the message into the session: Claude Code queues it if the worker is in a
  turn, or starts a new turn if it's idle. The turn it leads to is reported as `[worker <id> "<title>" done (follow-up)]`
  with `Follow-up: <message>`. A worker that can't start, or whose Claude Code exits in a turn, reports `failed`.
- **Background tasks**: a worker that ends its turn to wait for something it started in the background isn't done:
  the task's notification starts its next turn. So a turn isn't reported while the session has a background task out:
  one its transcript shows started (a Bash command run or moved into the background, an Agent run in the background,
  another tool's `taskId`) with no notification, hand-back or `TaskStop` for it yet, or else one Claude Code's footer
  counts (`· 1 shell`). The worker stays `running` meanwhile (`show`: "waiting on 1 background task"), and the turn
  the notification starts is reported when it ends. A task the transcript has out that the footer doesn't show, with
  the transcript quiet for 30 minutes, is taken as lost and the turn is reported.
- **Compaction**: Claude Code summarises a long session by itself, also about an hour after it went idle. That is
  neither a prompt nor a turn: an idle worker stays `idle` (and its `--close-after` keeps counting from when it
  finished), and one in a turn stays `running` and reports when the turn ends.
- **Safety net**: a worker recorded as `running` whose Claude Code has said it is idle for 2 minutes, with nothing new
  in its transcript and no background task out, goes back to `idle`, dated from when it finished. Its last reply is
  reported only if it hadn't been.
- **Statuses**: `running` (in a turn), `idle` (done, waiting for follow-ups), `failed`, `cancelled` (stopped with
  Escape; it can still be told more), `closed` (its session has ended: `close`, `--close-after` idle, or Claude Code
  quit). A worker whose supervisor is gone (after a restart of the Mac, say) shows as failed if it was running, and as
  closed otherwise.
- **Dismissing**: `dispatch work dismiss <id|label>` (or `--all-finished`), or the X on its card on the Agent page,
  takes a worker that isn't running (`idle`, `failed`, `cancelled`, `closed`) off the lists: `list` (unless `--all`),
  the Agent page and the HUD. Its session is closed first if it's still up, as `close` does. A running worker is never
  dismissed (cancel it first). Its folder stays, marked `dismissed` in `meta.json`, so `show` still has it.
- **Rules for the worker**: it is told nobody is watching, never to speak (only the agent that started it does), not
  to ask questions, and to end each turn with a short summary.
- **State**: `~/.local/state/dispatch/workers/<id>/` (meta.json, supervisor.log); the rest is the session's transcript.
- **Limits**: there is no time limit on a turn. A report is typed into the reporting session like a voice prompt, so if
  that session is at a trust prompt the report is not sent (`show` says so).
- **On the Agent page and the HUD**: the workers that report to an agent's folder are drawn like its sub-agents (dashed and
  tagged `worker`): the title, the label, status and age, follow-ups, and what it did last (its latest tool call, such
  as `Bash <command>` or `Read <file>`, or text, from its transcript), live while it runs. The service looks every 2 s
  and sends a `workers` event when something changed; a page opened later gets every agent's sub-agents and workers
  when it connects. In the Agent page, tapping one shows its session's transcript with the agent's own renderer
  (`GET /v1/workers/<id>`), and while it's open the text box under it is labelled "To the worker:" and sends a
  follow-up (`POST /v1/workers/<id>/tell`) instead of a prompt to the agent; back returns to the agent. A worker that
  isn't running has a small X at its card's top right (faint until hovered) that dismisses it (`POST
  /v1/workers/<id>/dismiss`, 409 for a running one): the `workers` event goes out at once, so it leaves both the Agent
  tab and the HUD, and if its transcript is open the conversation comes back. The HUD takes no clicks, so it only shows
  the cards (no X). On a phone a swipe sideways does the same, or the X, after 5 s in which it can be undone; there a
  finished sub-agent can be hidden the same way, on that phone only (it is Claude Code's own: nothing is closed).
- **Reports in the conversation**: a worker's report, a prompt in the agent's session, isn't drawn as a speech bubble
  but as a compact card, collapsed to one line: the `worker` tag, the title, the status (`done`, `failed` or
  `follow-up`) and the start of the result. Clicking it shows the whole report; on the Agent page, clicking the title
  opens that worker's transcript as its card in the list does (a dismissed worker's too). The agent's reply after it
  is drawn as usual. The HUD shows the card collapsed. The phone notes viewer draws the same card, and its title opens
  the worker's transcript there (`#/agent/worker/<id>`), as its card in the Sub-agents panel does.
- The CLI needs no service restart: `bin/dispatch` runs `dispatch/work.py` from the repo. The service's routes are in
  `dispatch/web.py` and need a service restart to appear (`make restart`, not done here).

## Phone app (notes viewer)

A web app for the phone: browse and read the notes folder (`~/notes`, or [your own](#config)), follow the notes agent's current Claude Code
session and its workers, start or stop the voice service, mute endpoints, see and cancel what is scheduled, and talk or type to
Dispatch.

- **Menu**: the button left of the title slides a menu over from the left with **Files**, **Agent**, **Voice** and
  **Schedule**. A tap outside it, a swipe to the left or Escape closes it. The app opens on the section used last
  (Agent the first time).
- **Layout**: on a touch screen under 1000 px wide (phones, folding phones, small tablets) the message box and the tabs are
  frosted glass that floats over the page; notes and the conversation stay on solid or nearly solid ground. From 640 px
  there are two columns: the folder beside the note (about a third for the folder, the rest for the note), and the sub-agents
  beside the conversation, meeting in the middle, where a folding phone has its crease. With little height (a closed folding phone) the tabs fold into one button beside the
  message box while you read. Opening, closing or turning the phone keeps the page, the place in it and a half-typed
  message. **Voice** has a **Look on this device** card: the colour behind the page (on unless switched off; the default is
  `WASH` in `static/glass.js`) and solid bars. Increase contrast makes the bars solid by itself; Safari doesn't tell a page
  about Reduce transparency, so that one is the switch.
- **Fast switching**: the page keeps what it has read in memory: folders, notes and the agent's conversation are drawn at
  once from there, then asked for again and redrawn only if they changed. When it is idle it preloads the whole notes
  folder (`GET /api/tree`: the listings, and the text of markdown and text notes up to 128 KB each, 2 MB in all) and the
  conversation, and again when the app is come back to; images, PDFs, HTML notes and larger files load when opened. Back
  (the browser's or the app's), the folder trail and the tabs return to where you were on the page. When the network fails
  a saved copy stays on screen; a deleted file or a refused device is said.
- **Animations**: another section fades in (120 ms); a folder or a note slides in from the right and back out again
  (250 ms), and where the note is beside its list only the note fades. The title, the tabs, the sidebar and the message box
  stay still. Only opening a page moves, never an update of it. None with Reduce motion, while a phone is opened, closed or
  turned, after iOS's own swipe back, or in a browser without View Transitions; a tap ends one. The durations are at the top
  of `static/moves.css`.
- **Pictures**: a tap on a picture in a note (or on a picture file's page) shows it full screen: pinch or double-tap to zoom,
  drag to move a zoomed one, swipe sideways for the note's next picture. It closes with its X, a swipe down, a tap on the
  dark ground, Escape or Back, and the note is where it was. On the Mac the wheel, a trackpad's pinch and `+` `-` `0` zoom, and
  the arrow keys go from one to the next. A picture that is a link stays a link. Pictures leave their room in the note
  before they have loaded (PNG, JPEG, GIF, WebP), and one that fails to load is asked for again twice.
- **Files**: the notes folder, newest first. A markdown note is listed by its title (its front matter's `title:`, else
  its first `#` heading) with its file name under it, and its page has the title in the top bar and the file's path
  above the note; a note without a title shows its file name.
- **Agent**, on the phone: the notes agent's current session only, the one Dispatch
  has it in now (`GET /api/agent`), with a pill in the top bar (`no session yet`, `working…` or `waiting`). There is no
  list of past sessions and no way to open one: the server has no route for it. When the agent moves to a new session,
  the page follows it. A button in the top bar says how many **sub-agents** run (`2 running`), and a tap opens the cards
  (with room for two columns they are always there, on the left): the session's sub-agents, then the
  `dispatch work` workers reporting to the notes agent (dashed border, `worker` tag), each with a dot for its state,
  its title, age and what it is doing; finished ones are faded. A sub-agent's card opens its report in place; a
  worker's opens its transcript in place of the conversation (`#/agent/worker/<id>`, live), headed `Worker: <title> ·
  <status>`, with a back button. Old links (`#/agent/<session>`, `#/agent/list`, `#/house`, `#/workers`)
  go to the agent page.
- **Text box**: under the agent's conversation, next to the mic button. Enter (or Send) sends what you typed to the
  notes agent's current session as if it were said on the phone endpoint: Dispatch sends it from Phone (the hook context says so), checks the
  endpoint (not muted, allowed to use the agent), records it in the transcripts as typed, and the spoken reply plays
  on the phone as for a voice prompt. It goes to the phone's hold-to-talk agent only, which must be the notes folder's
  agent. At most 2000 characters. While a worker's transcript is open the box is labelled "To the worker:" and sends a
  follow-up to it instead (no mic there); a worker whose session has ended (closed, failed) takes none.
- **Schedule**: the timers, alarms and scheduled requests, counting down, each with a cancel button (asks first).
- **Voice**: the service (start, stop, restart) and each endpoint's mute and devices. Where there is room for two columns (an
  open phone), a short status stands on the left: what is wrong first, with its reason, then the service, the watchdog, the
  notes site, Home Assistant and the speech models, and the service's memory (a warning over 20 GB) and CPU (as in Activity
  Monitor: 100% is one core) and how busy the Mac's GPU is. It is read every 5 s, only while it is on screen; the checks
  every 30 s.
- **Notifications**: see [below](#notifications-on-the-phone).
- The **microphone button** says what it needs: a tap to allow the microphone, how to allow it when it is blocked, or that the
  speech models are still loading (only when the service says so).

Dispatch's routes for the text box: `GET /v1/web/{id}/prompt?expect=<dir>` (`{allowed, reason, directory, session}`)
and `POST /v1/web/{id}/prompt` (`{text, expect?}`; 404 for no such web endpoint, 403 if muted, not allowed or the
agent isn't in `expect`, 400 for empty or too long text).

```sh
make notes-install   # start it at login (port 8890)
make notes-url       # print the URL with its access token
```

Open the URL once on the phone; a cookie keeps you signed in. To add it to the home screen, use the URL with
`?token=`. The phone's mic button needs https (set `DISPATCH_NOTES_TLS_CERT` and `DISPATCH_NOTES_TLS_KEY` in
`launchd/local.dispatch-notes.plist`, or put it behind a proxy).

Also: `make notes-status`, `notes-restart`, `notes-logs`, `notes-uninstall`.

### Notifications on the phone

The **Voice** page has a card, **Notifications on this device**. **Turn on notifications** asks the phone for permission; then
the card has a switch for each kind, **Send a test** and **Turn off**. It says what to do when something is in the way.

- **iPhone**: iOS 16.4 or later, and only in the app added to the Home Screen (Safari: Share, Add to Home Screen, then open it
  from its icon). After a **Don't Allow**, iOS doesn't ask again: Settings, Notifications, Dispatch, Allow Notifications.
  **Android**: in Chrome or the installed app.
- It needs the `notes` `site` setting (the https address, see [Config](#config)).

| Kind | When |
| --- | --- |
| A worker finishes or fails | a `dispatch work` worker that reports to the notes agent is done (each follow-up too), or failed. A cancelled one is not told |
| The agent needs an answer from you | the notes agent, or one of those workers, waits for an answer on its screen (a permission, a question) |
| A reply to a prompt from your phone | the notes agent finished its reply to a prompt from a phone endpoint (typed, said, or from the iPhone Shortcut). Never for the rooms, the keyboard or a worker's report |
| Messages sent with `dispatch notify` | see below |

Each comes once. A phone that has the Agent page on screen isn't told what it is showing, unless it is put away just then. A
reply that waits for a background task is held for a minute, sent as it is, and sent again when more is said after the task. A
notification has a title and a line or two of the reply (the lock screen shows them, unless iOS's Show Previews says otherwise);
a tap opens its page. Kept for 6 hours for a phone that is off.

From a shell, a script or an agent on the Mac:

```sh
dispatch notify "The backup is done"
dispatch notify "The report is ready" -t Backup -o reports/today.md   # a tap opens that note (or agent, voice, schedule, files)
```

It exits with 1, and says why, when no device got it. All of this is in the notes viewer (`notes_viewer/push.py`), so
`make notes-restart` is enough after a change, and it needs the `cryptography` package (`requirements.txt`). The devices and the
server's key are in `~/.config/dispatch/push/`: without its key (`vapid.pem`) every device has to turn notifications on again.

**Screen log**: the app installed on a phone's home screen records its screen at each transition (launch, opened, closed,
turned, to the background and back, and the layout repairs of `static/glass.js`): sizes, insets and the layout's marks, a few
samples while iOS settles. It is for finding what iOS does to the page on a phone that opens. `make screen-log` prints
the last five launches as a timeline, with the taps on or near the bars: where, which button was drawn there, what the touch
went to, and whether a click came of it (`make screen-log ARGS="--launches 20"`, or `ARGS=--raw` for JSON lines). Whether a
phone is "open" or "closed" is guessed from the size; the numbers beside it are what the phone said. The file is
`~/Library/Logs/dispatch-screen.jsonl` (at most 1 MB, and two older ones).

**Security in short**: the token grants read access to the whole notes folder. Nothing can be changed except the voice
controls (including cancelling a scheduled entry; nothing can be scheduled from the phone) and the text box, which
reaches only the phone endpoint's notes agent, under the endpoint's permissions. HTML notes run in a sandbox and can't
reach other notes or the controls. Don't forward port 8890 on the router. Details: [docs/notes-viewer-security.md](docs/notes-viewer-security.md).

## Watchdog

`make watchdog-install` starts `local.dispatch-watchdog`, a LaunchAgent that keeps the service, the menu bar app and the
notes viewer running and answering. It is a separate process, so it still works while the service's HTTP side is hung,
which launchd cannot see. `make watchdog-uninstall` stops it and `make watchdog-logs` follows its log.

- Every 15 s it asks the service (`/health`) and the notes viewer (`/healthz`) to answer within 5 s, and checks that
  launchd has each loaded job running. The menu bar app serves no HTTP, so launchd's state is all there is for it.
- A job is restarted (`launchctl kickstart -k`, what `make restart` does) after 4 failed checks in a row, about 80 s.
  A new process has a startup grace first: 120 s for the service (it loads its speech models), 30 s for the others.
- The service is not restarted while it is speaking, has speech queued, or is in a voice session. That waits at most
  20 min. A service whose status doesn't answer counts as hung and is restarted.
- Kokoro failing to load, or still not loaded 5 min after start, is a failed check.
- A microphone or speaker stuck reconnecting or in error for 2 min, with its device present, gets only
  `POST /v1/audio/restart` (at most every 10 min). A device that is not connected is logged and not restarted, since
  a restart cannot connect it.
- Restarts back off: the next one waits 1, 2, 4 ... min, up to 30 min. The count starts again after 10 min healthy.
- A quit from the menu bar and `make uninstall` unload the jobs. The watchdog never loads a job, and checks again just
  before a restart, so a quit stays quit until the next login.
- It only restarts Dispatch's own three jobs. Home Assistant, the house agent and the Docker services are not touched.
- The Status tab's Watchdog group and `make status` show its last check and any restart. To try the decisions without
  restarting anything: `.venv/bin/python -m dispatch.watchdog --dry-run --once`.
- Its record is in `~/Library/Caches/com.ian.dispatch/watchdog-events.jsonl` (two days): each failed check, action (restart,
  audio restart, backoff, deferral), recovery and error, and a status report when a job's health changes, plus one an
  hour as a heartbeat. The Activity tab's Watchdog part shows it: each job's state, its restarts and audio restarts in the
  last day, then the events. The watchdog writes the file itself rather than sending it to the service, since the service
  is what may be hung; the page is served by the service, so it shows the record once the service answers.

## Config

`~/.config/dispatch/config.json`. Change settings in the app's Voice input and Endpoints pages (on the Mac). The service rewrites the file, so edit it by hand
only while the service is stopped.

```json
{
  "endpoints": [
    {"id": "office", "name": "Office", "enabled": true,
     "input": "EMEET OfficeCore M0 Plus", "output": "EMEET OfficeCore M0 Plus",
     "permissions": {"agent": true, "terminal": true, "type": true, "home": true, "ask": true},
     "wake_phrases": null},
    {"id": "kitchen", "name": "Kitchen", "enabled": true,
     "input": "Kitchen Speaker", "output": "Kitchen Speaker",
     "permissions": {"agent": false, "terminal": false, "type": false, "home": true, "ask": true},
     "wake_phrases": [{"phrase": "Computer", "action": "home"}, "Quick question"]}
  ],
  "tts": {"voice": "bm_george", "speed": 1.1},
  "voice": {"enabled": true, "wake": true,
            "wake_phrases": [{"phrase": "Input", "action": "type"},
                             {"phrase": "Computer", "action": "agent:~/notes"},
                             {"phrase": "Quick question", "action": "ask"}],
            "submit_word": "submit", "auto_submit": "smart", "home_mode": "agent",
            "on_wake": "speak --stop", "terminal": null,
            "speaker_check": true, "speaker_threshold": 0.30, "speaker_wake": false,
            "speaker_wake_threshold": 0.60, "false_wake_rules": true, "haiku_check": "log"},
  "hud": {"enabled": true, "height": 50},
  "hold_key": {"enabled": false, "keys": ["AltRight"], "endpoint": "", "action": ""},
  "notes": {"folder": "~/notes", "site": "https://notes.example.com", "token_file": ""},
  "home": {"url": "http://homeassistant.local:8123"}
}
```

- An endpoint's `wake_phrases`: `null` hears all of them. An entry is a phrase (uses its global target) or
  `{"phrase", "action"}` (its own target).
- `home_mode`: `agent` (the house agent) or `assist` (Home Assistant's Assist).
- `terminal`: `com.apple.Terminal`, `com.googlecode.iterm2`, or null for the default.
- `hold_key`: [hold to talk](#hold-to-talk-from-the-keyboard). `keys` are the browser's names for keys (`AltRight`, `ControlLeft`,
  `Space`, `F13`). `endpoint`: an endpoint's id, or empty for the first. `action`: a wake phrase's action, or empty for the
  endpoint's first agent wake phrase's.
- `on_wake`: a command run on each wake phrase. The default is `~/.local/bin/speak --stop`, which stops speech, or nothing when `speak` isn't installed.
- `home`: `url` is Home Assistant's address, only the address, with nothing after it. Its token is in
  `~/.config/ha/token.txt`. Once set, it also takes the place of the address in the `home-assistant` MCP server of
  `~/.claude.json` when the house agent uses it, if that is Home Assistant's own (`/api/mcp`). The environment variable
  `DISPATCH_HOME_URL` goes before it.
- `notes`: `folder` is the notes folder, which the notes app shows (it reads this when it starts: `make notes-restart`) and
  whose agent workers report to. Your wake phrases keep their own folders. `site` is the https address the phone opens the notes app at (a tunnel or proxy to port 8890), only the
  address, with nothing after it. Set it on the Status tab. It is empty at first: then there is no
  setup code for the Android app, no iPhone Shortcut and no check of the public site. `token_file` is where the notes
  app's token is kept (`~` works): empty means `notes-viewer.token` in this folder. To move it, stop the service, change
  the setting, move the file, then run `make app` and `make notes-restart`; without the old file the notes app makes a new
  token, and the phone has to be set up again. The environment variable `NOTES_VIEWER_TOKEN_FILE` goes before the setting,
  only for the process that has it.
- `speaker_check`, `speaker_threshold`, `speaker_wake`, `speaker_wake_threshold`: see [Voices](#voices-speaker-recognition).
- `false_wake_rules`: drop or mark prompts that look like false wakes, see [What was heard](#what-was-heard).
- `haiku_check`: `log`, `drop` or `off`: Claude Haiku's check of the prompts those rules flag, see the same section.

## Troubleshooting

Logs are in `~/Library/Logs/`: `dispatch.log` (the service), `dispatch-ui.log` (menu bar and HUD),
`dispatch-watchdog.log` (the watchdog: every failed check and every restart), and `*.stderr.log` (crashes).

- **"... not connected"**: a chosen mic or speaker is missing. Connect it, or choose another one.
- **The mic hears nothing**: allow "Dispatch" under Privacy & Security > Microphone, then `make restart`.
- **Typed dictation does nothing**: allow Accessibility, and Automation for System Events. The start-up log line says
  `microphone=... accessibility=...`.
- **Hold to talk does nothing**: the Voice input page says what is in the way (a permission, a password field, a combination that
  is taken). `dispatch-ui.log` has a `hold to talk` line when the keys can or can't be watched, `dispatch.log` one for a press
  that was refused.
- **The app is not running**: check `make status` and the `*.stderr.log` files. `make app` starts it again. If the
  watchdog is installed it restarts a job that is loaded but not answering (see [Watchdog](#watchdog)).
- **The Mac is short of memory**: the service uses about 10 to 13 GB. `dispatch.log` has a `memory:` line every 10
  minutes, a warning over 20 GB; `make restart` frees it. Activity Monitor and `footprint` count its GPU memory, `ps`
  doesn't.
- **Bluetooth headset mic keeps dropping**: use System default or the Mac's speakers for output.
- **The HUD does not show**: it stays away while Dispatch's window is open: minimize or close it. The service must be up. Look in `dispatch-ui.log` for `HUD: panel made`.

## More

- [docs/architecture.md](docs/architecture.md): processes, build, audio engine, the Parakeet check, the house agent's
  lockdown, code layout
- [docs/api.md](docs/api.md): the HTTP API on 127.0.0.1:8881
- [docs/notes-viewer-security.md](docs/notes-viewer-security.md)
- [docs/development.md](docs/development.md): tests, test instances, screenshots

## Screenshots

Made with mock data.

On the Mac (Dispatch.app's window):

| Transcripts | Voice input |
| --- | --- |
| ![Transcripts](docs/screenshots/mac-transcripts.png) | ![Voice input](docs/screenshots/mac-voice-input.png) |

| Endpoints | Status (dark) |
| --- | --- |
| ![Endpoints](docs/screenshots/mac-audio.png) | ![Status, dark](docs/screenshots/mac-status-dark.png) |

Phone app:

| Files | Note | Voice |
| --- | --- | --- |
| <img src="docs/screenshots/phone-files.png" width="260" alt="Files"> | <img src="docs/screenshots/phone-note.png" width="260" alt="A markdown note"> | <img src="docs/screenshots/phone-voice.png" width="260" alt="Voice controls"> |

| Agent | Agent (dark) |
| --- | --- |
| <img src="docs/screenshots/phone-agent.png" width="260" alt="The agent's conversation"> | <img src="docs/screenshots/phone-agent-dark.png" width="260" alt="The agent's conversation, dark"> |
