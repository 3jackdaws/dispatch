PY := $(CURDIR)/.venv/bin/python
AGENTS := $(HOME)/Library/LaunchAgents
APP := $(HOME)/Applications/Voice Agent.app
UID := $(shell id -u)
SERVICE := local.voice-agent
UI := local.voice-agent-ui

.PHONY: app install uninstall restart status logs test notes-install notes-uninstall notes-restart notes-status notes-url notes-icons notes-logs

# Build "Voice Agent.app" (app/build.sh), install it to ~/Applications and load its two LaunchAgents: the service
# (local.voice-agent, the app's executable with --service: speech, TTS, HTTP on :8881) and the UI (local.voice-agent-ui:
# menu bar, HUD, web UI window). Both start at login and restart after a crash. Rebuild (make app) after any change to
# voice_agent/ or menubar.py: the code is copied into the bundle.
app install:
	app/build.sh
	@for l in $(SERVICE) $(UI); do launchctl bootout gui/$(UID)/$$l 2>/dev/null || true; done
	rm -rf "$(APP)"
	mv "app/build/Voice Agent.app" "$(APP)"
	cp launchd/$(SERVICE).plist launchd/$(UI).plist $(AGENTS)/
	launchctl bootstrap gui/$(UID) $(AGENTS)/$(SERVICE).plist
	launchctl bootstrap gui/$(UID) $(AGENTS)/$(UI).plist && echo "installed $(APP) and loaded $(SERVICE) and $(UI)"

uninstall:
	@for l in $(UI) $(SERVICE); do launchctl bootout gui/$(UID)/$$l 2>/dev/null && echo "unloaded $$l" || true; done

restart:
	@launchctl kickstart -k gui/$(UID)/$(SERVICE) && echo "restarted $(SERVICE)"

status:
	@for l in $(SERVICE) $(UI); do echo "$$l:"; launchctl print gui/$(UID)/$$l 2>/dev/null | grep -E '^\s+(state|pid) =' || echo '  not loaded'; done
	@curl -s -m 3 localhost:8881/health && echo || echo "service not answering on :8881"

logs:
	@tail -f $(HOME)/Library/Logs/voice-agent.log

test:
	@$(PY) -m unittest discover -s tests -v

# The notes viewer is a separate process (port 8890), so these never touch the voice service.
NOTES := local.notes-viewer
NOTES_PORT := 8890
TOKEN := $(CURDIR)/notes-viewer.token

notes-install:
	@cp launchd/$(NOTES).plist $(AGENTS)/ && launchctl bootout gui/$(UID)/$(NOTES) 2>/dev/null; \
		launchctl bootstrap gui/$(UID) $(AGENTS)/$(NOTES).plist && echo "loaded $(NOTES)"

notes-uninstall:
	@launchctl bootout gui/$(UID)/$(NOTES) 2>/dev/null && echo "unloaded $(NOTES)" || true

notes-restart:
	@launchctl kickstart -k gui/$(UID)/$(NOTES) && echo "restarted $(NOTES)"

notes-status:
	@launchctl print gui/$(UID)/$(NOTES) 2>/dev/null | grep -E '^\s+state =' | head -1 || echo 'not loaded'
	@curl -s -m 3 localhost:$(NOTES_PORT)/healthz && echo || echo "notes viewer not answering on :$(NOTES_PORT)"

# The URL to open on the phone (includes the token; the token file is gitignored).
notes-url:
	@ip=$$(/usr/sbin/ipconfig getifaddr en0); tok=$$(cat $(TOKEN)); \
		echo "http://$$ip:$(NOTES_PORT)/?token=$$tok"; \
		echo "http://$$(scutil --get LocalHostName 2>/dev/null || hostname -s).local:$(NOTES_PORT)/?token=$$tok"

notes-icons:
	$(PY) -m voice_agent.notes_viewer.make_icons

notes-logs:
	@tail -f $(HOME)/Library/Logs/notes-viewer.log
