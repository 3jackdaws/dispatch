# quoted, since the home folder or this one may have a space in its name
PY := "$(CURDIR)/.venv/bin/python"
AGENTS := "$(HOME)/Library/LaunchAgents"
APP := "$(HOME)/Applications/Dispatch.app"
# fills in the plist in launchd/ and writes it to ~/Library/LaunchAgents
INSTALL_PLISTS := $(PY) launchd/install.py
UID := $(shell id -u)
UI := local.dispatch-ui
# the LaunchAgents there were before the app ran everything itself
RETIRED := local.dispatch-watchdog local.dispatch-notes local.dispatch
# asks the running app (dispatch/supervisor.py)
APP_CTL := $(PY) -m dispatch.supervisor

.PHONY: app install uninstall quit restart restart-app status logs test cli notes-start notes-stop notes-restart notes-status notes-url notes-icons notes-logs watchdog-restart watchdog-logs android shortcut screen-log

# Build "Dispatch.app" (app/build.sh), install it to ~/Applications and load its LaunchAgent, local.dispatch-ui: the app starts
# at login and restarts after a crash, and runs the rest as its children (the voice service on :8881, the companion site on
# :8890, the watchdog). Rebuild (make app) after any change to dispatch/ or menubar.py: the code is copied into the bundle.
# It takes over from the four LaunchAgents of before: they are unloaded, and their plists put away.
app install:
	app/build.sh
	$(INSTALL_PLISTS) $(UI)
	@$(APP_CTL) quit
	@for l in $(UI) $(RETIRED); do launchctl bootout gui/$(UID)/$$l 2>/dev/null || true; done
	@# bootout returns before the job is gone, and bootstrap fails (error 5) while it is still there
	@for l in $(UI) $(RETIRED); do for i in $$(seq 1 125); do launchctl print gui/$(UID)/$$l >/dev/null 2>&1 || break; sleep 0.2; done; done
	@$(INSTALL_PLISTS) --retire
	rm -rf $(APP)
	mkdir -p "$(HOME)/Applications"
	mv app/build/Dispatch.app $(APP)
	launchctl bootstrap gui/$(UID) $(AGENTS)/$(UI).plist && echo "installed ~/Applications/Dispatch.app and loaded $(UI)"

# Quit the app, with everything it runs. It starts again at login (its plist stays), or when it is opened.
uninstall quit:
	@$(APP_CTL) quit
	@launchctl bootout gui/$(UID)/$(UI) 2>/dev/null && echo "unloaded $(UI)" || true

# The voice service only
restart:
	@$(APP_CTL) restart service

# The app and everything it runs
restart-app:
	@launchctl kickstart -k gui/$(UID)/$(UI) && echo "restarted $(UI)"

status:
	@echo "LaunchAgent $(UI):"; launchctl print gui/$(UID)/$(UI) 2>/dev/null | grep -E '^\s+(state|pid) =' || echo '  not loaded'
	@$(APP_CTL) status || true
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

# The companion site is a process of its own (port 8890), so these never touch the voice service. It runs from this folder.
NOTES_PORT := 8890

notes-start notes-stop notes-restart:
	@$(APP_CTL) $(@:notes-%=%) notes

notes-status:
	@$(APP_CTL) status | grep dispatch-notes || true
	@curl -s -m 3 localhost:$(NOTES_PORT)/healthz && echo || echo "companion site not answering on :$(NOTES_PORT)"

# The URL to open on the phone (includes the token, from the file that dispatch/places.py names).
notes-url:
	@file=$$($(PY) -m dispatch.places) && tok=$$(cat "$$file") || exit 1; ip=$$(/usr/sbin/ipconfig getifaddr en0); \
		echo "http://$$ip:$(NOTES_PORT)/?token=$$tok"; \
		echo "http://$$(scutil --get LocalHostName 2>/dev/null || hostname -s).local:$(NOTES_PORT)/?token=$$tok"

notes-icons:
	$(PY) -m dispatch.notes_viewer.make_icons

notes-logs:
	@tail -f "$(HOME)/Library/Logs/dispatch-notes.log"

# The Android assistant app (android/): a signed APK, served by the companion site at /download/dispatch-assistant.apk
android:
	android/build.sh

# The iPhone Shortcut (iphone/build_shortcut.py): signed, with the token in it, served at /download/dispatch.shortcut.
# It sends the recording and opens the Agent page in Safari (--show-result: waits and shows the reply instead)
shortcut:
	$(PY) iphone/build_shortcut.py

# The watchdog is a process of its own, so it works while the service is hung: it has the app restart the service or the companion
# site when it stops answering (dispatch/watchdog.py). It runs from this folder. Its log is dispatch-watchdog.log.
watchdog-restart:
	@$(APP_CTL) restart watchdog

watchdog-logs:
	@tail -f "$(HOME)/Library/Logs/dispatch-watchdog.log"
