#!/bin/bash
# Cutover from kokoro-native and knob-thing's voice.py to the voice-agent service. Run it from a terminal on the Mac.
# Precondition: the service's Python is allowed the Microphone (approve the system prompt that appears on first use)
# and Accessibility (System Settings > Privacy & Security > Accessibility), or voice input won't hear or type.
# On any failure it rolls back (see rollback.sh). Everything it replaces is in backup/pre-cutover-*.
set -u
V=/Users/ian/ai/voice-agent
K=/Users/ian/ai/knob-thing
UID_=$(id -u)
BK=$(ls -d "$V"/backup/pre-cutover-* | tail -1)
AG=$HOME/Library/LaunchAgents
fail() { echo "CUTOVER FAILED: $1" >&2; bash "$V/cutover/rollback.sh"; exit 1; }

echo "1. unload kokoro-native (its plist stays in $AG)"
launchctl bootout gui/$UID_/local.kokoro-native 2>/dev/null
for i in $(seq 1 10); do curl -s -m 1 localhost:8881/health >/dev/null || break; sleep 0.5; done
curl -s -m 1 localhost:8881/health >/dev/null && fail "port 8881 is still answering after unloading kokoro-native"

echo "2. load the voice-agent service"
cp "$V/launchd/local.voice-agent.plist" "$V/launchd/local.voice-agent-menubar.plist" "$AG/"
launchctl bootstrap gui/$UID_ "$AG/local.voice-agent.plist" || fail "launchctl bootstrap local.voice-agent"
for i in $(seq 1 30); do curl -s -m 1 localhost:8881/health | grep -q '"ready":true' && break; sleep 1; done
curl -s -m 2 localhost:8881/health | grep -q '"ready":true' || fail "TTS did not become ready on :8881"

echo "3. quit the old knob-thing app (its voice.py child goes with it)"
pkill -f "$K/app/node_modules/electron" 2>/dev/null
pkill -f "$K/app && PYTHON" 2>/dev/null
sleep 2

echo "4. knob-thing: new main.js and Makefile, voice/ removed (kept in backup), notes CLAUDE.md updated"
cp "$V/cutover/knob-thing-main.js" "$K/app/main.js" || fail "copying main.js"
cp "$V/cutover/knob-thing-Makefile" "$K/Makefile" || fail "copying Makefile"
cp "$V/cutover/notes-CLAUDE.md" "$HOME/notes/CLAUDE.md" || fail "copying notes CLAUDE.md"
[ -f "$BK/knob-thing-voice-dir.tar" ] || fail "no backup of knob-thing voice/"
rm -rf "$K/voice" || fail "removing knob-thing voice/"

echo "5. start knob-thing again the way it was started (make app)"
(cd "$K" && nohup make app >> "$HOME/Library/Logs/knob-thing-app.log" 2>&1 &)

echo "6. menu bar icon"
launchctl bootstrap gui/$UID_ "$AG/local.voice-agent-menubar.plist" 2>/dev/null

echo "7. check"
sleep 6
curl -s -m 2 localhost:8881/status | python3 -c "import json,sys; s=json.load(sys.stdin); print('permissions', s['permissions']); print('input', s['audio']['input']); print('voice', s['voice']['state'], s['voice'].get('reason',''))" || fail "status check"
echo "Cutover done. Check the menu bar icon, say the wake phrase, and see $HOME/Library/Logs/voice-agent.log."
