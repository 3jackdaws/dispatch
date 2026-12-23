#!/bin/bash
# Put back the setup that cutover.sh replaced: kokoro-native, knob-thing's voice.py, the old notes CLAUDE.md.
# Safe to run more than once. Uses the newest pre-cutover backup in voice-agent/backup.
set -u
V=/Users/ian/ai/voice-agent
K=/Users/ian/ai/knob-thing
UID_=$(id -u)
BK=$(ls -d "$V"/backup/pre-cutover-* | tail -1)
AG=$HOME/Library/LaunchAgents

echo "rolling back to $BK"
launchctl bootout gui/$UID_/local.voice-agent-menubar 2>/dev/null
launchctl bootout gui/$UID_/local.voice-agent 2>/dev/null
pkill -f "$K/app/node_modules/electron" 2>/dev/null
pkill -f "$K/app && PYTHON" 2>/dev/null
sleep 2

cp "$BK/local.kokoro-native.plist" "$AG/local.kokoro-native.plist"
launchctl bootstrap gui/$UID_ "$AG/local.kokoro-native.plist" 2>/dev/null

if [ -f "$BK/knob-thing-voice-dir.tar" ] && [ ! -d "$K/voice" ]; then
  tar -C "$K" -xf "$BK/knob-thing-voice-dir.tar"
fi
cp "$BK/knob-thing-main.js" "$K/app/main.js"
cp "$BK/knob-thing-Makefile" "$K/Makefile"
cp "$BK/notes-CLAUDE.md.original" "$HOME/notes/CLAUDE.md"
echo "restored kokoro-native, knob-thing app/main.js, Makefile, voice/ and the notes CLAUDE.md"
(cd "$K" && nohup make app >> "$HOME/Library/Logs/knob-thing-app.log" 2>&1 &)
echo "rollback done: check curl localhost:8881/health and the knob-thing window"
