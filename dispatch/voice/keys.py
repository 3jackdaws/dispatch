#!/usr/bin/env python3
"""Drive Claude Code (or any terminal app) from the Ulanzi D100H.

Dial events become keypresses posted to the frontmost app, but only when that app is
one of TARGET_APPS so the dial can't type into a browser by accident.

Needs Accessibility permission for the app that runs this script (System Settings >
Privacy & Security > Accessibility), otherwise macOS silently drops the keys.
"""
import ctypes as C
import json
import os
import sys
import time



# dial event index -> key. Keys: name from KEYCODES, optionally prefixed "shift+", "ctrl+", "alt+", "cmd+".
# Several keys can be chained with spaces, e.g. "esc esc".
BINDINGS = {
    9: "up",          # knob left
    10: "down",       # knob right
    7: "enter",       # knob press
    1: "esc",         # interrupt Claude / back out of a menu
    2: "shift+tab",   # cycle permission mode (default / accept edits / plan)
    3: "1",           # permission prompt: yes
    4: "2",           # permission prompt: yes, don't ask again
    6: "3",           # permission prompt: no
    5: "esc esc",     # rewind / clear input
    8: "ctrl+o",      # toggle transcript view
}

# Bundle IDs that may receive keys; set to None to allow any app.
TARGET_APPS = {
    "com.apple.Terminal", "com.googlecode.iterm2", "com.mitchellh.ghostty", "net.kovidgoyal.kitty",
    "com.github.wez.wezterm", "org.alacritty", "dev.warp.Warp-Stable",
    "com.microsoft.VSCode", "com.todesktop.230313mzl4w4u92",  # VS Code, Cursor
}

# macOS virtual keycodes (US layout positions)
KEYCODES = {
    "enter": 36, "tab": 48, "space": 49, "backspace": 51, "esc": 53, "delete": 117,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "1": 18, "2": 19, "3": 20, "4": 21, "5": 23, "6": 22, "7": 26, "8": 28, "9": 25, "0": 29,
    "a": 0, "b": 11, "c": 8, "d": 2, "e": 14, "f": 3, "g": 5, "h": 4, "i": 34, "j": 38, "k": 40,
    "l": 37, "m": 46, "n": 45, "o": 31, "p": 35, "q": 12, "r": 15, "s": 1, "t": 17, "u": 32,
    "v": 9, "w": 13, "x": 7, "y": 16, "z": 6,
    "-": 27, "=": 24, "[": 33, "]": 30, ";": 41, "'": 39, "\\": 42, ",": 43, ".": 47, "/": 44, "`": 50,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}
# Media and system keys (the F-row's second meaning): NX_KEYTYPE_* codes, posted as system-defined events.
# They work whatever app is in front.
MEDIA_KEYS = {"volumeup": 0, "volumedown": 1, "brightnessup": 2, "brightnessdown": 3, "mute": 7,
              "playpause": 16, "nexttrack": 17, "prevtrack": 18}
# Not keys: commands for voice input (voice/), sent to it by the settings app.
VOICE_ACTIONS = ("voice:toggle", "voice:submit", "voice:cancel")
MODIFIERS = {"shift": 0x20000, "ctrl": 0x40000, "alt": 0x80000, "cmd": 0x100000}
MODIFIER_KEYCODES = {"shift": 56, "ctrl": 59, "alt": 58, "cmd": 55}
ALL_MODIFIERS = sum(MODIFIERS.values())
KEY_NAMES = {code: name for name, code in KEYCODES.items()}

_cg = C.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
_cg.CGEventCreateKeyboardEvent.restype = C.c_void_p
_cg.CGEventCreateKeyboardEvent.argtypes = [C.c_void_p, C.c_uint16, C.c_bool]
_cg.CGEventSetFlags.argtypes = [C.c_void_p, C.c_uint64]
_cg.CGEventGetFlags.restype = C.c_uint64
_cg.CGEventGetFlags.argtypes = [C.c_void_p]
_cg.CGEventGetIntegerValueField.restype = C.c_int64
_cg.CGEventGetIntegerValueField.argtypes = [C.c_void_p, C.c_uint32]
_cg.CGEventPost.argtypes = [C.c_uint32, C.c_void_p]
_cg.CGEventKeyboardSetUnicodeString.argtypes = [C.c_void_p, C.c_ulong, C.POINTER(C.c_uint16)]
_cg.CFRelease.argtypes = [C.c_void_p]
_cg.CFRetain.restype = C.c_void_p
_cg.CFRetain.argtypes = [C.c_void_p]
_cg.CGEventGetType.restype = C.c_uint32
_cg.CGEventGetType.argtypes = [C.c_void_p]
_cg.AXIsProcessTrusted.restype = C.c_bool

_objc = C.CDLL("/usr/lib/libobjc.A.dylib")
C.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
_objc.objc_getClass.restype = C.c_void_p
_objc.sel_registerName.restype = C.c_void_p
_objc.objc_autoreleasePoolPush.restype = C.c_void_p
_objc.objc_autoreleasePoolPop.argtypes = [C.c_void_p]
_msg = C.CFUNCTYPE(C.c_void_p, C.c_void_p, C.c_void_p)(("objc_msgSend", _objc))
_msg_str = C.CFUNCTYPE(C.c_char_p, C.c_void_p, C.c_void_p)(("objc_msgSend", _objc))
_msg_arg = C.CFUNCTYPE(C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p)(("objc_msgSend", _objc))


class _NSPoint(C.Structure):
    _fields_ = [("x", C.c_double), ("y", C.c_double)]


# +[NSEvent otherEventWithType:location:modifierFlags:timestamp:windowNumber:context:subtype:data1:data2:]
_msg_other_event = C.CFUNCTYPE(C.c_void_p, C.c_void_p, C.c_void_p, C.c_ulong, _NSPoint, C.c_ulong, C.c_double,
                               C.c_long, C.c_void_p, C.c_short, C.c_long, C.c_long)(("objc_msgSend", _objc))
NS_SYSTEM_DEFINED, NX_SUBTYPE_AUX_CONTROL_BUTTONS = 14, 8


def frontmost_app():
    sel = _objc.sel_registerName
    pool = _objc.objc_autoreleasePoolPush()  # called many times a second: don't leak what Cocoa returns
    try:
        ws = _msg(_objc.objc_getClass(b"NSWorkspace"), sel(b"sharedWorkspace"))
        app = _msg(ws, sel(b"frontmostApplication"))
        bid = _msg(app, sel(b"bundleIdentifier")) if app else None
        return _msg_str(bid, sel(b"UTF8String")).decode() if bid else None
    finally:
        _objc.objc_autoreleasePoolPop(pool)


def app_name(bundle_id):
    """The display name of a running app ("Terminal" for com.apple.Terminal), or None."""
    sel = _objc.sel_registerName
    pool = _objc.objc_autoreleasePoolPush()
    try:
        bid = _msg_arg(_objc.objc_getClass(b"NSString"), sel(b"stringWithUTF8String:"), bundle_id.encode())
        apps = _msg_arg(_objc.objc_getClass(b"NSRunningApplication"),
                        sel(b"runningApplicationsWithBundleIdentifier:"), bid)
        app = _msg(apps, sel(b"firstObject"))
        name = _msg(app, sel(b"localizedName")) if app else None
        return _msg_str(name, sel(b"UTF8String")).decode() if name else None
    finally:
        _objc.objc_autoreleasePoolPop(pool)


def key_events(combo):
    """The CGEvents that type combo like a person does: modifiers down, key down/up, modifiers up.
    Pressing the modifier keys too (not just setting flags) is what system shortcuts like cmd+tab
    need. The caller posts and releases them."""
    *mods, key = combo.lower().split("+")
    steps, flags = [], 0
    for m in mods:
        flags |= MODIFIERS[m]
        steps.append((MODIFIER_KEYCODES[m], True, flags))
    steps += [(KEYCODES[key], True, flags), (KEYCODES[key], False, flags)]
    for m in reversed(mods):
        flags &= ~MODIFIERS[m]
        steps.append((MODIFIER_KEYCODES[m], False, flags))
    events = []
    for code, down, mod_flags in steps:
        ev = _cg.CGEventCreateKeyboardEvent(None, code, down)
        # Replace only the modifiers: keep the flags macOS gives the key itself (arrows carry fn and
        # numeric pad, and shortcuts like ctrl+left for Spaces don't match without them).
        _cg.CGEventSetFlags(ev, (_cg.CGEventGetFlags(ev) & ~ALL_MODIFIERS) | mod_flags)
        events.append(ev)
    return events


def is_media(combo):
    return combo.lower().split("+")[-1] in MEDIA_KEYS


def media_event_fields(combo, down):
    """(modifierFlags, data1) of the system-defined event for a media key going down or up."""
    *mods, key = combo.lower().split("+")
    state = 0xa if down else 0xb
    return (state << 8) | sum(MODIFIERS[m] for m in mods), (MEDIA_KEYS[key] << 16) | (state << 8)


def media_events(combo):
    """The CGEvents for a media key press (down, up), like the keyboard's own. The caller posts and releases them.
    Modifiers ride along: alt+shift+volumeup changes the volume in quarter steps."""
    sel = _objc.sel_registerName
    pool = _objc.objc_autoreleasePoolPush()
    try:
        events = []
        for down in (True, False):
            flags, data1 = media_event_fields(combo, down)
            ns = _msg_other_event(_objc.objc_getClass(b"NSEvent"), sel(b"otherEventWithType:location:modifierFlags:"
                                  b"timestamp:windowNumber:context:subtype:data1:data2:"), NS_SYSTEM_DEFINED,
                                  _NSPoint(0, 0), flags, 0.0, 0, None, NX_SUBTYPE_AUX_CONTROL_BUTTONS, data1, -1)
            events.append(_cg.CFRetain(_msg(ns, sel(b"CGEvent"))))  # owned by the autoreleased NSEvent otherwise
        return events
    finally:
        _objc.objc_autoreleasePoolPop(pool)


def press(combo):
    for ev in media_events(combo) if is_media(combo) else key_events(combo):
        _cg.CGEventPost(0, ev)  # kCGHIDEventTap
        _cg.CFRelease(ev)


def text_chunks(text, size=20):
    """Split text into UTF-16 code unit lists of at most size units (macOS's limit per key event),
    never splitting a character."""
    chunks, units = [], []
    for ch in text:
        enc = ch.encode("utf-16-le")
        cu = [int.from_bytes(enc[i:i + 2], "little") for i in range(0, len(enc), 2)]
        if units and len(units) + len(cu) > size:
            chunks.append(units)
            units = []
        units += cu
    return chunks + [units] if units else chunks


def type_text(text):
    """Type text into the frontmost app as is, whatever the keyboard layout (used by voice input)."""
    for units in text_chunks(text):
        buf = (C.c_uint16 * len(units))(*units)
        for down in (True, False):
            ev = _cg.CGEventCreateKeyboardEvent(None, 0, down)
            _cg.CGEventSetFlags(ev, 0)  # don't let modifiers the user is holding turn text into shortcuts
            _cg.CGEventKeyboardSetUnicodeString(ev, len(units), buf)
            _cg.CGEventPost(0, ev)
            _cg.CFRelease(ev)


