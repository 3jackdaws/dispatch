# Dispatch assistant (Android)

Hold the phone's side button, talk, and Dispatch hears it on the Phone endpoint, as if the notes app's talk button were
held; the reply is spoken on the phone. It works from the lock screen.

The app is the phone's default digital assistant (`AssistService`): the side button's press and hold shows an assistant
session, which opens `ListenActivity` over the lock screen. That screen records at once, opens the Phone endpoint's
session on the notes site (the same three routes the page uses: `GET /api/voice/web/phone/events`, `POST .../audio`,
`POST .../control`; see docs/notes-viewer-security.md), pushes the talk button down, sends the microphone, and lets go
when the speech ends (`Listen`: 1.3 s of quiet after some speech), so Dispatch sends what was said. Replies come back on
the same stream and play (`Player`); the screen closes 3 s after the reply. Closing it ends the session, and a reply
that comes later is kept by Dispatch for the next session. Pressing the side button again while it's open sends now, or
talks again.

The site and token are entered once in the app (paste the notes site's link, `https://…/?token=…`); only https.

## Build

    # a JDK 17 that /usr/libexec/java_home -v 17 finds (here: Temurin in ~/Library/Java/JavaVirtualMachines), and the
    # SDK's command-line tools in ~/Library/Android/sdk/cmdline-tools/latest, then
    ~/Library/Android/sdk/cmdline-tools/latest/bin/sdkmanager "platforms;android-35" "build-tools;35.0.0"
    make android

`make android` (`android/build.sh`) builds the signed release APK and copies it to
`~/.config/dispatch/android/dispatch-assistant.apk`, which the notes viewer serves at
`/download/dispatch-assistant.apk` (token-gated). The first build makes the release key there too; keep it, since an
update must be signed with the same key. The key, the APK and `local.properties` are never committed.
