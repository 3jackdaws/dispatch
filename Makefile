# quoted, since the home folder or this one may have a space in its name
PY := "$(CURDIR)/.venv/bin/python"
AGENTS := "$(HOME)/Library/LaunchAgents"
APP := "$(HOME)/Applications/Dispatch.app"
# fills in the plists in launchd/ and writes them to ~/Library/LaunchAgents
INSTALL_PLISTS := $(PY) launchd/install.py
UID := $(shell id -u)
SERVICE := local.dispatch
UI := local.dispatch-ui
WATCHDOG := local.dispatch-watchdog

.PHONY: app install uninstall restart status logs test cli notes-install notes-uninstall notes-restart notes-status notes-url notes-icons notes-logs watchdog-install watchdog-uninstall watchdog-logs android shortcut screen-log

# Build "Dispatch.app" (app/build.sh), install it to ~/Applications and load its two LaunchAgents: the service
# (local.dispatch, the app's executable with --service: speech, TTS, HTTP on :8881) and the UI (local.dispatch-ui:
# menu bar, HUD, web UI window). Both start at login and restart after a crash. Rebuild (make app) after any change to
# dispatch/ or menubar.py: the code is copied into the bundle.
app install:
	app/build.sh
	$(INSTALL_PLISTS) $(SERVICE) $(UI)
	@for l in $(SERVICE) $(UI); do launchctl bootout gui/$(UID)/$$l 2>/dev/null || true; done
	@# bootout returns before the job is gone, and bootstrap fails (error 5) while it is still there
	@for l in $(SERVICE) $(UI); do for i in $$(seq 1 50); do launchctl print gui/$(UID)/$$l >/dev/null 2>&1 || break; sleep 0.2; done; done
	rm -rf $(APP)
	mkdir -p "$(HOME)/Applications"
	mv app/build/Dispatch.app $(APP)
	launchctl bootstrap gui/$(UID) $(AGENTS)/$(SERVICE).plist
	launchctl bootstrap gui/$(UID) $(AGENTS)/$(UI).plist && echo "installed ~/Applications/Dispatch.app and loaded $(SERVICE) and $(UI)"

uninstall:
	@for l in $(UI) $(SERVICE); do launchctl bootout gui/$(UID)/$$l 2>/dev/null && echo "unloaded $$l" || true; done

restart:
	@launchctl kickstart -k gui/$(UID)/$(SERVICE) && echo "restarted $(SERVICE)"

status:
	@for l in $(SERVICE) $(UI) $(WATCHDOG); do echo "$$l:"; launchctl print gui/$(UID)/$$l 2>/dev/null | grep -E '^\s+(state|pid) =' || echo '  not loaded'; done
	@curl -s -m 3 localhost:8881/health && echo || echo "service not answering on :8881"
	@$(PY) -m dispatch.watchdog --summary || echo "watchdog: not available"

logs:
	@tail -f "$(HOME)/Library/Logs/dispatch.log"

test:
	@$(PY) -m unittest discover -s tests -b

# The dispatch command (bin/dispatch: timers, alarms and scheduled requests), linked into ~/.local/bin
cli:
	@mkdir -p "$(HOME)/.local/bin" && ln -sf "$(CURDIR)/bin/dispatch" "$(HOME)/.local/bin/dispatch" && echo "linked ~/.local/bin/dispatch"

# What the phone's installed app said about its screen at each transition (ARGS="--launches 20" or --raw)
screen-log:
	@$(PY) -m dispatch.notes_viewer.screen_log $(ARGS)

# The notes viewer is a separate process (port 8890), so these never touch the voice service.
NOTES := local.dispatch-notes
NOTES_PORT := 8890

notes-install:
	@$(INSTALL_PLISTS) $(NOTES)
	@launchctl bootout gui/$(UID)/$(NOTES) 2>/dev/null; \
		for i in $$(seq 1 50); do launchctl print gui/$(UID)/$(NOTES) >/dev/null 2>&1 || break; sleep 0.2; done; \
		launchctl bootstrap gui/$(UID) $(AGENTS)/$(NOTES).plist && echo "loaded $(NOTES)"

notes-uninstall:
	@launchctl bootout gui/$(UID)/$(NOTES) 2>/dev/null && echo "unloaded $(NOTES)" || true

notes-restart:
	@launchctl kickstart -k gui/$(UID)/$(NOTES) && echo "restarted $(NOTES)"

notes-status:
	@launchctl print gui/$(UID)/$(NOTES) 2>/dev/null | grep -E '^\s+state =' | head -1 || echo 'not loaded'
	@curl -s -m 3 localhost:$(NOTES_PORT)/healthz && echo || echo "notes viewer not answering on :$(NOTES_PORT)"

# The URL to open on the phone (includes the token, from the file that dispatch/notes_site.py names).
notes-url:
	@file=$$($(PY) -m dispatch.notes_site) && tok=$$(cat "$$file") || exit 1; ip=$$(/usr/sbin/ipconfig getifaddr en0); \
		echo "http://$$ip:$(NOTES_PORT)/?token=$$tok"; \
		echo "http://$$(scutil --get LocalHostName 2>/dev/null || hostname -s).local:$(NOTES_PORT)/?token=$$tok"

notes-icons:
	$(PY) -m dispatch.notes_viewer.make_icons

notes-logs:
	@tail -f "$(HOME)/Library/Logs/dispatch-notes.log"

# The Android assistant app (android/): a signed APK, served by the notes viewer at /download/dispatch-assistant.apk
android:
	android/build.sh

# The iPhone Shortcut (iphone/build_shortcut.py): signed, with the token in it, served at /download/dispatch.shortcut.
# It sends the recording and opens the Agent page in Safari (--show-result: waits and shows the reply instead)
shortcut:
	$(PY) iphone/build_shortcut.py

# The watchdog is its own LaunchAgent (a separate process, so it works while the service is hung): it keeps the three jobs
# above running and answering (dispatch/watchdog.py). Installed separately, like the notes viewer. Its log is dispatch-watchdog.log.
watchdog-install:
	@$(INSTALL_PLISTS) $(WATCHDOG)
	@launchctl bootout gui/$(UID)/$(WATCHDOG) 2>/dev/null; \
		for i in $$(seq 1 50); do launchctl print gui/$(UID)/$(WATCHDOG) >/dev/null 2>&1 || break; sleep 0.2; done; \
		launchctl bootstrap gui/$(UID) $(AGENTS)/$(WATCHDOG).plist && echo "loaded $(WATCHDOG)"

watchdog-uninstall:
	@launchctl bootout gui/$(UID)/$(WATCHDOG) 2>/dev/null && echo "unloaded $(WATCHDOG)" || true

watchdog-logs:
	@tail -f "$(HOME)/Library/Logs/dispatch-watchdog.log"
