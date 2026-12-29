# Dispatch assistant (Android)

Hold the phone's side button, talk, and Dispatch hears it on the Phone endpoint, as if the companion site's talk button were
held; the reply is spoken on the phone. It works from the lock screen.

The app is the phone's default digital assistant (`AssistService`): the side button's press and hold shows an assistant
session, which opens `ListenActivity` over the lock screen. That screen records at once, opens the Phone endpoint's
session on the companion site (the same three routes the page uses: `GET /api/voice/web/phone/events`, `POST .../audio`,
`POST .../control`; see docs/notes-viewer-security.md), pushes the talk button down, sends the microphone, and lets go
when the talking ends, so Dispatch sends what was said.

**When the talking ends.** The side button's release can't be seen: Android delivers the power/side key to the system
only (the press and hold arrives as an assist request, and nothing arrives when it's let go). So the screen has a big
talk button: hold it (or either volume key) while talking and let go to send at once, with no pause detection. Hands-free
(nothing held, as after the side button), `Listen` ends it after 2.5 s of quiet once there has been speech, as a
backstop, and a tap of the button sends at once. Dispatch's transcript counts as speech there, so a quiet voice that
Dispatch hears is never called "nothing".

**The screen** is a WebView (`assets/chat.html`, `chat.css`, `chat.js`): the live transcript in the user's blue bubble
and the reply in the agent's bubble, styled as the web app's Agent tab, light or dark with the phone. The reply's text
comes from the notes agent's conversation (`GET /api/agent`, its current session only, read every 1.5 s until the reply
is complete; `Reply` picks the reply to this prompt) and is rendered with the companion site's own marked and DOMPurify,
copied in from `dispatch/notes_viewer/static/vendor` at build time. The page loads nothing from the network and has no
bridge to the app; a link opens in its own app (after unlocking). Replies are also spoken (`Player`). The screen stays
while there's a reply to read: it closes after a minute untouched (any touch restarts the minute), or with Close, back
or a tap outside. Closing it ends the session, and a reply that comes later is kept by Dispatch for the next session.

The site and token are entered once in the app: scan the Phone setup QR code (Dispatch's web page on the Mac,
Settings, Companion and phone; Google's code scanner from Play services, so no camera permission), or paste the companion site's link
(`https://notes.example.com/?token=…`). Only https. The app has no site built in: it shows the link's address and asks
before it saves or sends anything, and after that takes only links to the same site, until "Forget this site".

## Build

    # a JDK 17 that /usr/libexec/java_home -v 17 finds (here: Temurin in ~/Library/Java/JavaVirtualMachines), and the
    # SDK's command-line tools in ~/Library/Android/sdk/cmdline-tools/latest, then
    ~/Library/Android/sdk/cmdline-tools/latest/bin/sdkmanager "platforms;android-35" "build-tools;35.0.0"
    make android

`make android` (`android/build.sh`) builds the signed release APK and copies it to
`~/.config/dispatch/android/dispatch-assistant.apk`, which the companion site serves at
`/download/dispatch-assistant.apk` (token-gated). The first build makes the release key there too; keep it, since an
update must be signed with the same key. The key, the APK and `local.properties` are never committed.
