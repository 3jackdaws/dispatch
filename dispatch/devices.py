"""Audio devices as CoreAudio sees them: names, unique IDs and presence, read without PortAudio.

PortAudio caches its device list until it is re-initialised (see audio.py), so presence and ID changes are read
here instead, which is cheap enough to poll every couple of seconds. Opening a stream still goes through
sounddevice, by the name resolved here.
"""
import ctypes as C
from dataclasses import dataclass

SYSTEM_DEFAULT = "System default"  # the explicit choice to follow the macOS default device


def _fourcc(s):
    return int.from_bytes(s.encode("ascii"), "big")


class _Addr(C.Structure):
    _fields_ = [("mSelector", C.c_uint32), ("mScope", C.c_uint32), ("mElement", C.c_uint32)]


_ca = C.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
_cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
_ca.AudioObjectGetPropertyDataSize.argtypes = [C.c_uint32, C.POINTER(_Addr), C.c_uint32, C.c_void_p, C.POINTER(C.c_uint32)]
_ca.AudioObjectGetPropertyData.argtypes = [C.c_uint32, C.POINTER(_Addr), C.c_uint32, C.c_void_p,
                                           C.POINTER(C.c_uint32), C.c_void_p]
_cf.CFStringGetLength.restype = C.c_long
_cf.CFStringGetLength.argtypes = [C.c_void_p]
_cf.CFStringGetCString.restype = C.c_bool
_cf.CFStringGetCString.argtypes = [C.c_void_p, C.c_char_p, C.c_long, C.c_uint32]
_cf.CFRelease.argtypes = [C.c_void_p]

SYSTEM_OBJECT = 1
GLOBAL, INPUT, OUTPUT, MAIN = _fourcc("glob"), _fourcc("inpt"), _fourcc("outp"), 0
DEVICES, DEFAULT_IN, DEFAULT_OUT = _fourcc("dev#"), _fourcc("dIn "), _fourcc("dOut")
STREAMS, NAME, UID = _fourcc("stm#"), _fourcc("lnam"), _fourcc("uid ")
TRANSPORT = _fourcc("tran")
BLUETOOTH = (_fourcc("blue"), _fourcc("blea"))  # kAudioDeviceTransportTypeBluetooth, ...BluetoothLE
UTF8 = 0x08000100


@dataclass(frozen=True)
class Device:
    id: int
    uid: str
    name: str
    inputs: bool
    outputs: bool


def _get(obj, selector, scope=GLOBAL):
    addr = _Addr(selector, scope, MAIN)
    size = C.c_uint32(0)
    if _ca.AudioObjectGetPropertyDataSize(obj, C.byref(addr), 0, None, C.byref(size)):
        return None, 0
    buf = C.create_string_buffer(max(size.value, 8))
    if _ca.AudioObjectGetPropertyData(obj, C.byref(addr), 0, None, C.byref(size), buf):
        return None, 0
    return buf, size.value


def _uint(obj, selector, scope=GLOBAL):
    buf, _ = _get(obj, selector, scope)
    return C.c_uint32.from_buffer(buf).value if buf is not None else 0


def _string(obj, selector):
    """A CFString property as Python str (CoreAudio returns a retained CFStringRef)."""
    buf, _ = _get(obj, selector)
    if buf is None:
        return ""
    ref = C.c_void_p.from_buffer(buf).value
    if not ref:
        return ""
    try:
        out = C.create_string_buffer(_cf.CFStringGetLength(ref) * 4 + 1)
        return out.value.decode("utf-8") if _cf.CFStringGetCString(ref, out, len(out), UTF8) else ""
    finally:
        _cf.CFRelease(ref)


def _has_streams(dev, scope):
    addr = _Addr(STREAMS, scope, MAIN)
    size = C.c_uint32(0)
    return _ca.AudioObjectGetPropertyDataSize(dev, C.byref(addr), 0, None, C.byref(size)) == 0 and size.value > 0


def devices():
    """Every audio device now connected."""
    buf, size = _get(SYSTEM_OBJECT, DEVICES)
    if buf is None:
        return []
    ids = (C.c_uint32 * (size // 4)).from_buffer(buf)
    out = []
    for dev in ids:
        out.append(Device(dev, _string(dev, UID), _string(dev, NAME),
                          _has_streams(dev, INPUT), _has_streams(dev, OUTPUT)))
    return out


def default_ids():
    """(default input device ID, default output device ID) as macOS has them now."""
    return _uint(SYSTEM_OBJECT, DEFAULT_IN), _uint(SYSTEM_OBJECT, DEFAULT_OUT)


def is_bluetooth(dev_id):
    """True for a Bluetooth device. Also True when the transport can't be read: the safe side, which keeps the padding."""
    transport = _uint(dev_id, TRANSPORT)
    return transport == 0 or transport in BLUETOOTH


def find(name, want):
    """The connected device called name with the input (want="inputs") or output side, or None."""
    if name == SYSTEM_DEFAULT:
        return None
    return next((d for d in devices() if d.name == name and getattr(d, want)), None)
