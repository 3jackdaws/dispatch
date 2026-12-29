#!/bin/bash
# Build the Android assistant app's signed release APK and put it where the companion site serves it
# (/download/dispatch-assistant.apk). The first run makes the release key in ~/.config/dispatch/android/ (outside the repo:
# keep it, an update has to be signed with the same key). Needs JDK 17 and the Android SDK (see android/README.md).
set -euo pipefail
cd "$(dirname "$0")"

OUT="$HOME/.config/dispatch/android"
export JAVA_HOME="${JAVA_HOME:-$(/usr/libexec/java_home -v 17 2>/dev/null || echo /opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home)}"
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Library/Android/sdk}"
BUILD_TOOLS="$ANDROID_HOME/build-tools/35.0.0"

mkdir -p "$OUT" && chmod 700 "$OUT"
if [ ! -f "$OUT/keystore.properties" ]; then
    pass=$(openssl rand -hex 24)
    "$JAVA_HOME/bin/keytool" -genkeypair -keystore "$OUT/release.jks" -storetype PKCS12 -alias dispatch \
        -keyalg RSA -keysize 4096 -validity 36500 -storepass "$pass" -keypass "$pass" \
        -dname "CN=Dispatch assistant" >/dev/null
    umask 077
    printf 'storeFile=%s\nstorePassword=%s\nkeyAlias=dispatch\nkeyPassword=%s\n' "$OUT/release.jks" "$pass" "$pass" \
        > "$OUT/keystore.properties"
    echo "made the release key in $OUT"
fi

echo "sdk.dir=$ANDROID_HOME" > local.properties
./gradlew --quiet testReleaseUnitTest assembleRelease
apk=app/build/outputs/apk/release/app-release.apk
"$BUILD_TOOLS/apksigner" verify "$apk"
cp "$apk" "$OUT/dispatch-assistant.apk"
echo "built $OUT/dispatch-assistant.apk ($(du -h "$OUT/dispatch-assistant.apk" | cut -f1 | tr -d ' '))"
