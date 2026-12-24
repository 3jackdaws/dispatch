"""Keys and text posted to the frontmost app (dictation's typing), and which app that is.

Needs Accessibility for the app (System Settings > Privacy & Security > Accessibility), otherwise macOS silently drops
the keys.
"""
import ctypes as C

# macOS virtual keycodes (US layout positions) of the keys dictation presses
KEYCODES = {"enter": 36, "backspace": 51}
MODIFIERS = 0x20000 | 0x40000 | 0x80000 | 0x100000  # shift, ctrl, alt, cmd

_cg = C.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
_cg.CGEventCreateKeyboardEvent.restype = C.c_void_p
_cg.CGEventCreateKeyboardEvent.argtypes = [C.c_void_p, C.c_uint16, C.c_bool]
_cg.CGEventSetFlags.argtypes = [C.c_void_p, C.c_uint64]
_cg.CGEventGetFlags.restype = C.c_uint64
_cg.CGEventGetFlags.argtypes = [C.c_void_p]
_cg.CGEventPost.argtypes = [C.c_uint32, C.c_void_p]
_cg.CGEventKeyboardSetUnicodeString.argtypes = [C.c_void_p, C.c_ulong, C.POINTER(C.c_uint16)]
_cg.CFRelease.argtypes = [C.c_void_p]

_objc = C.CDLL("/usr/lib/libobjc.A.dylib")
C.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
_objc.objc_getClass.restype = C.c_void_p
_objc.sel_registerName.restype = C.c_void_p
_objc.objc_autoreleasePoolPush.restype = C.c_void_p
_objc.objc_autoreleasePoolPop.argtypes = [C.c_void_p]
_msg = C.CFUNCTYPE(C.c_void_p, C.c_void_p, C.c_void_p)(("objc_msgSend", _objc))
_msg_str = C.CFUNCTYPE(C.c_char_p, C.c_void_p, C.c_void_p)(("objc_msgSend", _objc))
_msg_arg = C.CFUNCTYPE(C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p)(("objc_msgSend", _objc))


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


def press(key):
    """Press and release one key (a name in KEYCODES), with no modifiers."""
    for down in (True, False):
        ev = _cg.CGEventCreateKeyboardEvent(None, KEYCODES[key], down)
        # Clear only the modifiers the user is holding (so the key isn't a shortcut); keep the flags macOS gives the key
        _cg.CGEventSetFlags(ev, _cg.CGEventGetFlags(ev) & ~MODIFIERS)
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
    """Type text into the frontmost app as is, whatever the keyboard layout."""
    for units in text_chunks(text):
        buf = (C.c_uint16 * len(units))(*units)
        for down in (True, False):
            ev = _cg.CGEventCreateKeyboardEvent(None, 0, down)
            _cg.CGEventSetFlags(ev, 0)  # don't let modifiers the user is holding turn text into shortcuts
            _cg.CGEventKeyboardSetUnicodeString(ev, len(units), buf)
            _cg.CGEventPost(0, ev)
            _cg.CFRelease(ev)
