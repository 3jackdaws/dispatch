---
name: dispatch
description: How Dispatch, the voice assistant on this Mac, works, for answering questions about it. Use when someone asks about Dispatch itself - which wake words there are, what can I say, which rooms or endpoints it has, why didn't it hear me, why did it wake by itself or ignore me, how do I mute or stop it, timers, alarms and schedules, workers, procedures, session commands, false wakes and second opinions, voices and speaker recognition, hold to talk, quick questions, the companion site, using it from a phone or iPhone, notifications, the camera page and guest site, settings, restarting, logs. Also read it before speaking an answer about wake words - they must never be said aloud.
---

# Dispatch

Dispatch is a Mac app that listens in several rooms and on phones. Someone says a wake phrase and a request, and it goes to an agent
(you, probably), to home control, to a quick answer, or is typed into an app. Replies are spoken where the request was made.

This file says how it works and how to look up what is set now. Settings change, so **look up current values; don't answer them from
memory or from the README's examples**. For more on a subject, read that section of `~/ai/dispatch/README.md`
(`grep -n '^#' ~/ai/dispatch/README.md` lists them; it is long, so read one section, not all).

## How to answer

- **Never say a wake phrase aloud with `speak`**, not in an example or spelled out either. The microphones can hear it and wake.
  Dispatch ignores a wake phrase it says itself only in part: the phrase must come in a run of at least three words that it hears
  as they were spoken. A wake phrase said alone or misheard can still wake a room, phones don't have the check at all, and it is off
  when `voice.false_wake_rules` is off.
- **"What are the wake words?"**: look them up (below), write them in your reply with what each does, and speak only something like "I've
  put the wake words in my reply on the Agent page. There's one for me and one for the house." Describe what they are for, never the
  words. They are also in Dispatch's Settings, under Listening. Check any other spoken answer for a wake phrase too: some are everyday words.
- Aloud: one or two plain sentences, no paths, commands, code or lists. Put the detail in the written reply. Workers never speak.
- Answer a question; don't change a setting, restart anything or record a voice unless asked to.
- **Someone other than Ian may be asking.** Never say, write or show tokens, passwords, sign-in links, the home address, phone numbers, or
  what other people said (transcripts). Don't run `make notes-url` or open `*.token` files, the home control token or Dispatch's `mcp.json`
  files: they hold secrets. For access from a phone, send them to Ian.

## Look up what is set now

All of these only read. `D=~/.local/bin/dispatch`, `C=~/.config/dispatch/config.json`.

**Wake phrases, by room, with what each does there** (and what the room is allowed to do):

```sh
jq -r '.voice.wake_phrases as $all | .endpoints[] | (.agent // "") as $a
  | "\(.name)\(if .enabled then "" else " (muted)" end), allowed: \([.permissions | to_entries[] | select(.value) | .key] | join(" "))",
    ([(.wake_phrases // $all)[] | if type == "string" then {phrase: .} else . end] as $own
     | $all[] as $w | first($own[] | select((.phrase | ascii_downcase) == ($w.phrase | ascii_downcase)))
     | "  \($w.phrase) -> \(.action // (if $a != "" and ($w.action | startswith("agent:")) then $a else $w.action end))")' \
  ~/.config/dispatch/config.json
```

| Target | What it does |
| --- | --- |
| `agent:<folder>` | Goes to a Claude Code agent that keeps running and remembers the conversation |
| `claude:<folder>` | Opens a new Claude Code window |
| `home` | Controls the house through Home Assistant; also timers and alarms |
| `ask` | A quick question: one sentence, answered aloud at once, no submit word |
| `type` | Types what is said into the app in front |

In a phrase, `(a|b)` is either word, `[a]` may be left out, `*` is any one word.

| To know | Run |
| --- | --- |
| Submit word, auto-submit, voice input and wake on or off, both mutes | `jq '{mic_muted: .muted, speech_muted: .speaking_muted, voice_input: .voice.enabled, wake: .voice.wake, submit_word: .voice.submit_word, auto_submit: .voice.auto_submit}' $C` |
| Is everything working: microphones, speakers, models, sites, home | `curl -s localhost:8881/v1/status \| jq -r '.groups[].items[] \| "\(.status)  \(.name): \(.detail)"'` |
| Timers, alarms, scheduled requests | `$D schedule list` (`--done`: past ones too) |
| Workers | `$D work list` (`--all`: dismissed ones too) |
| Enrolled voices and the voice check | `$D voices` |
| Voice and speed of the replies | `jq .tts $C` |
| Speech recognition models | `curl -s localhost:8881/v1/speech-models \| jq '{main, backup, keep_minutes, note}'` |
| Agents, their folder and model (empty: Claude Code's default) | `curl -s localhost:8881/v1/agent-list \| jq '.agents[] \| {name, folder, model, effort, default}'` |
| Hold to talk: on or off, and the keys | `curl -s localhost:8881/v1/hold-key \| jq -r '.endpoints[] \| "\(.name): \(.enabled), \(.label)"'` |
| False-wake rules, the Haiku check | `jq '.voice \| {false_wake_rules, haiku_check}' $C` |
| Saved procedures | `grep -A1 '^## ' ~/notes/other/procedures.md` |
| Guest site on or off | `cd ~/ai/dispatch && .venv/bin/python -m dispatch.notes_viewer.ar status` |
| Options of a command | `$D timer --help`, and the same for `schedule`, `work`, `heard`, `voices`, `notify` |

## What people ask

**What can I say?** The wake phrase first, at the start of a sentence, then the request, then the submit word (or just a pause,
if auto-submit is on). "Cancel" alone drops it, "scratch that" takes back the last phrase. To an agent, these alone are
commands: "clear context", "new session", "switch to Sonnet", "set effort to high", "compact", "stop", "which model are you using".
(README: Wake phrases, Session commands; Slash commands for the text box.)

**Why didn't it hear me?** Check in this order: the status command (a missing microphone, a model still loading), the mutes, whether that
room has that wake phrase, whether the room may do it. Then `$D heard -e <room> -n 3 --all` shows what the
microphone made of it and what was dropped and why; it is other people's speech too, so use it only to find the cause. Usual
reasons: the phrase came in the middle of a sentence, was misheard, or a louder room answered instead (only one does). With the
voice check on, other people's voices may be cut out of a prompt. The Transcripts tab on the Mac shows the same.

**Why did it wake by itself?** It misheard talk or a TV as a wake phrase. A suspicious prompt is marked `check: ...` for the agent, which can
have the backup model hear the same audio (`$D heard <id> --second`, possible only for some minutes) and drop it
quietly. (README: What was heard.)

**How do I mute it?** Three different things. The speaker button at the top right of the app or site mutes what it says, everywhere;
timers still ring. **Mute mic**, on the Mac's Status page or in the menu bar, stops the listening. The Voice page mutes one
room or phone. To stop only what it is saying now: start talking with a wake phrase (if **Stop speaking** is on in Settings), or the menu bar's **Stop speaking**.

**Timers, alarms, later requests**: just ask, with a wake phrase for the agent or the house: "set a timer for ten minutes", "cancel the
timer", "every weekday at 6:30 turn on the kitchen lights". It rings in the room where it was set. To set one for somebody: `$D timer 10m
tea -e <room>`, or `$D schedule add --at 7:30 -e <room>`. The Artifacts tab (Schedule side) lists and cancels them. (README: Schedule.)

**Workers** do long tasks in the background and report back to the agent that started them, which says the result. Ask the agent for the task, for how it is
going, or to stop it. A worker runs on Claude Code's default model unless it was started with one chosen for the task
(a quick, cheap model for routine work, a bigger one for hard work); `dispatch work show` says which. The Agent page shows them. (README: Worker agents.)

**Procedures** are named lists of steps that Ian saved in the notes ("save a procedure called movie night: ..."). Say the wake phrase and the name to run one.

**Permissions and questions**: when an agent needs an OK, a card shows on the Agent page. Speech can answer a simple question, but never
allow a permission. (README: Permissions and questions.)

**Voices**: once a person's voice is enrolled, other voices and the TV don't keep a prompt open. Each person records on each microphone
they use: Settings, Voices. Only numbers that describe the voice are kept, no audio. (README: Voices.)

**Hold to talk**: hold the room's keys on the Mac's keyboard, talk, let go. No wake phrase needed. Each room has its own switch in Settings, Endpoints.

**Phone and iPhone**: the companion site, a web app: notes, the agent's conversation, a text box, the schedule, and a button to hold and
talk, or tap to keep it listening. It can go on the home screen and send notifications (Voice page). It needs a private
sign-in link, which only Ian gives out. There is also an Android app and an iPhone Shortcut. (README: Companion site, Notifications on the phone.)

**Camera page and guest site**: point a phone at one of the printed codes, and a panel for that light or device appears. Guests on the home Wi-Fi need no
sign-in, and see and control only what Ian allowed; never notes or locks. The picture never leaves the phone. (README: Camera page and guest site.)

**Is it private?** Speech recognition and the spoken replies run on this Mac, and audio doesn't leave it. The text of a request goes to Claude. What was heard is
kept as text for 30 days, also speech without a wake phrase. Prompt audio stays in memory for some minutes only, for a second opinion.

**Settings** are at the bottom of the menu in Dispatch's window on the Mac (from the menu bar icon), never on a phone: Listening, Endpoints, Speech, Voices,
Agents and home, Companion and phone. Don't edit the config file while the service runs: it rewrites it.

**Restarting**: a watchdog restarts what hangs by itself. By hand: the menu bar, or the Restart buttons on the Status page; in a terminal, `make -C
~/ai/dispatch restart` (the voice service) or `restart-app` (everything). Loading takes about half a minute; agents and workers go on.
`make -C ~/ai/dispatch status` only looks.

**Logs** are in `~/Library/Logs`: `dispatch.log` (the service), `dispatch-ui.log`, `dispatch-notes.log`, `dispatch-watchdog.log`. Read with `tail`; they have
what people said in them. (README: Troubleshooting.)
