#!/bin/sh
# Builds "Dispatch.app" into app/build/ (the Makefile's `app` target installs it to ~/Applications).
#
# The bundle's executable is a small C host (launcher.c) that loads libpython from Contents/lib and runs the app
# in its own process, so Activity Monitor, Login Items and the privacy prompts name the app, not "python".
# The Python standard library and libpython come from the venv's interpreter, the packages from the venv's
# site-packages; both are cloned (APFS copy-on-write), so the bundle takes almost no extra disk space.
# The code (dispatch/, menubar.py) is copied in, so rebuild after changing it (make app).
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PY="$ROOT/.venv/bin/python"
OUT="$ROOT/app/build"
STAGE="$OUT/Dispatch.app"
BUNDLE_ID=com.ian.dispatch

BASE=$("$PY" -c 'import sys; print(sys.base_prefix)')
[ -f "$BASE/lib/libpython3.12.dylib" ] || { echo "no libpython3.12.dylib under $BASE" >&2; exit 1; }

rm -rf "$OUT"
mkdir -p "$STAGE/Contents/MacOS" "$STAGE/Contents/Resources/dispatch" "$STAGE/Contents/lib/python3.12"
cp "$ROOT/app/Info.plist" "$STAGE/Contents/Info.plist"

# 1. the host executable (the process that macOS sees)
clang -O2 -Wall -o "$STAGE/Contents/MacOS/Dispatch" "$ROOT/app/launcher.c" -ldl

# 2. Python: libpython and the stdlib from the interpreter, site-packages from the venv
cp -c "$BASE/lib/libpython3.12.dylib" "$STAGE/Contents/lib/"
cp -cR "$BASE/lib/python3.12/." "$STAGE/Contents/lib/python3.12/"
rm -rf "$STAGE/Contents/lib/python3.12/site-packages"
cp -cR "$ROOT/.venv/lib/python3.12/site-packages" "$STAGE/Contents/lib/python3.12/site-packages"

# 3. the app's code: the service, the menu bar item, the HUD (static/) and the entry script (the window shows the
#    notes viewer, which runs from the repo)
rsync -a --exclude __pycache__ --exclude notes_viewer "$ROOT/dispatch" "$STAGE/Contents/Resources/dispatch/"
cp "$ROOT/menubar.py" "$ROOT/app/entry.py" "$STAGE/Contents/Resources/dispatch/"
printf '%s\n' "$ROOT" > "$STAGE/Contents/Resources/dispatch/checkout.txt"  # where this copy came from (dispatch/notes_site.py)
"$PY" -m compileall -q "$STAGE/Contents/Resources/dispatch" >/dev/null || true

# 4. the icon
"$PY" "$ROOT/app/make_icon.py" "$OUT/AppIcon-1024.png"
ICONSET="$OUT/AppIcon.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$OUT/AppIcon-1024.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2))
  sips -z $d $d "$OUT/AppIcon-1024.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$STAGE/Contents/Resources/AppIcon.icns"
rm -rf "$ICONSET" "$OUT/AppIcon-1024.png"

# 5. ad hoc signature. The designated requirement is the identifier alone, so macOS privacy grants (microphone,
#    Accessibility, Automation) survive rebuilds instead of being tied to one build's hash.
xattr -cr "$STAGE"
codesign --force --sign - --identifier "$BUNDLE_ID" \
  --requirements "=designated => identifier \"$BUNDLE_ID\"" "$STAGE"
codesign --verify --strict --verbose=1 "$STAGE" 2>&1 | head -3 || true
echo "built $STAGE"
