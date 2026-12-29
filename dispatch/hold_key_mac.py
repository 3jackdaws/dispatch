"""Hold to talk from the keyboard: the Mac's half, in the menu bar's process (menubar.py). It watches for the keys of each
endpoint that has them on, in any app, and tells the service when they went down and were let go (hold_key.py). The service
listens on that endpoint's microphone.

Two ways, by what the keys are. Each has one listener, whatever the number of endpoints:

- modifiers alone (Right Option): a listen-only event tap. macOS asks for Input Monitoring for that; Accessibility, which
  Dispatch has for typing, normally covers it. The tap can't change, hold up or take away a key: the app in front gets them all.
  Another key pressed meanwhile means that the modifier is used for a shortcut or a special character, so nothing is sent.
  Of that other key only the fact is looked at. Which one it was is never read, kept or logged.
- a combination (Control + Option + Space): a hot key registered with macOS (RegisterEventHotKey). It needs no permission,
  macOS tells of this combination only, and the app in front doesn't get it.

Hold is what the presses mean, with no macOS in it, one for each endpoint (Binding). Watcher runs them: a thread that sleeps
until some keys are down, and one that sends to the service. The first press wins: while one endpoint's keys are held, another's
start nothing, and don't start anything later either until they have been let go. No key is noted anywhere.
"""
import ctypes as C
import json
import logging
import queue
import threading
import time
import urllib.error

from .hold_key import CARBON, KEYS, MODIFIERS, label, side

log = logging.getLogger("dispatch.hold-key")

TAP_SEC = 0.3  # let go before this is a tap: listening has started, but nothing is sent (as on the phone's button)
CLICK_SEC = 1.0  # a click this soon after the press is an Option-click; later, he is talking while using the mouse
MAX_SEC = 180.0  # held longer than this, the key is taken for stuck: nothing is sent
STILL_SEC = 1.0  # how often the service is told that the keys are still down
POLL_SEC = 0.2  # how often the keyboard is asked, while they are: a release can go unseen (a password field, a slow Mac)


class Hold:
    """What the presses mean. tell(step, **more): "down" (at: when it was pressed), "up", "cancel" (reason).
    state: up, pressed (the service is told at the next tick, at once), held (it listens), spent (of no use until it is let go)."""

    def __init__(self, tell):
        self.tell, self.state, self.at = tell, "up", 0.0

    def down(self, now):
        if self.state == "up":  # (else a key repeat)
            self.state, self.at = "pressed", now

    def up(self, now):
        held, self.state = self.state == "held", "up"
        if held and now - self.at < TAP_SEC:
            self.tell("cancel", reason="a tap")
        elif held:
            self.tell("up")

    def other(self, now, click=False):
        """Another key, or a mouse button, was pressed."""
        if self.state == "held" and click and now - self.at > CLICK_SEC:
            return
        self.stop("another key was pressed")

    def stop(self, reason):
        """This press is over, whatever the keys do now."""
        held = self.state == "held"
        if self.state != "up":
            self.state = "spent"
        if held:
            self.tell("cancel", reason=reason)

    def tick(self, now):
        if self.state == "pressed":
            self.state = "held"
            self.tell("down", at=self.at)
        elif self.state == "held" and now - self.at >= MAX_SEC:
            self.stop(f"held for over {MAX_SEC / 60:.0f} minutes: is the key stuck?")


class Alone:
    """Modifiers by themselves: the flags of each modifier event, as presses of the wanted set. It counts only when they are
    the only ones down, pressed from none. rivals: the modifiers that other endpoints are held with. In a hold (not in its first
    moment, when it may be a shortcut) they are left alone, and don't end it as another key does."""

    def __init__(self, hold, keys):
        self.hold, self.wanted, self.held, self.rivals = hold, frozenset(keys), frozenset(), frozenset()

    def flags(self, bits, now):
        was, self.held = self.held, frozenset(m for m, (_, bit, _) in MODIFIERS.items() if bits & bit)
        if self.hold.state == "spent":
            if not self.held & self.wanted:
                self.hold.state = "up"
        elif self.held == self.wanted and was < self.wanted:
            self.hold.down(now)
        elif self.hold.state != "up":
            if not self.wanted <= self.held:
                self.hold.up(now)
            elif self.held != self.wanted and not (now - self.hold.at >= TAP_SEC and self.held - self.wanted <= self.rivals):
                self.hold.other(now)

    def other(self, now, click=False):
        if self.hold.state == "up" and self.held & self.wanted and not click:
            self.hold.state = "spent"  # Control-C, and then Option too
        self.hold.other(now, click)


# -- macOS (ctypes, as voice/keys.py: PyObjC's Quartz package isn't among Dispatch's)

_ax = C.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
_carbon = C.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
_cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
_P, _U32 = C.c_void_p, C.c_uint32
TapCallback = C.CFUNCTYPE(_P, _P, _U32, _P, _P)
KeyHandler = C.CFUNCTYPE(C.c_int32, _P, _P, _P)


class _Id(C.Structure):
    _fields_ = [("signature", _U32), ("id", _U32)]


def _signature(lib, name, result, *args):
    f = getattr(lib, name)
    f.restype, f.argtypes = result, args


for _name, _result, *_args in (
        ("CGEventTapCreate", _P, _U32, _U32, _U32, C.c_uint64, TapCallback, _P), ("CGEventTapEnable", None, _P, C.c_bool),
        ("CGEventTapIsEnabled", C.c_bool, _P), ("CGEventGetFlags", C.c_uint64, _P),
        ("CGEventGetIntegerValueField", C.c_int64, _P, _U32), ("CGEventSourceKeyState", C.c_bool, C.c_int32, C.c_uint16),
        ("CGPreflightListenEventAccess", C.c_bool), ("CGRequestListenEventAccess", C.c_bool)):
    _signature(_ax, _name, _result, *_args)
for _name, _result, *_args in (
        ("RegisterEventHotKey", C.c_int32, _U32, _U32, _Id, _P, _U32, C.POINTER(_P)), ("UnregisterEventHotKey", C.c_int32, _P),
        ("InstallEventHandler", C.c_int32, _P, KeyHandler, C.c_ulong, C.POINTER(_Id), _P, _P), ("GetEventKind", _U32, _P),
        ("GetApplicationEventTarget", _P),
        ("GetEventParameter", C.c_int32, _P, _U32, _U32, _P, C.c_ulong, _P, _P), ("IsSecureEventInputEnabled", C.c_bool), ("CopySymbolicHotKeys", C.c_int32, C.POINTER(_P))):
    _signature(_carbon, _name, _result, *_args)
for _name, _result, *_args in (
        ("CFMachPortCreateRunLoopSource", _P, _P, _P, C.c_long), ("CFMachPortInvalidate", None, _P), ("CFRunLoopGetCurrent", _P),
        ("CFRunLoopAddSource", None, _P, _P, _P), ("CFRunLoopRun", None), ("CFRunLoopStop", None, _P), ("CFRelease", None, _P)):
    _signature(_cf, _name, _result, *_args)
COMMON_MODES = _P.in_dll(_cf, "kCFRunLoopCommonModes")

KEY_DOWN, FLAGS_CHANGED, CLICKS = 10, 12, (1, 3, 25)
TAP_OFF = (0xFFFFFFFE, 0xFFFFFFFF)  # macOS switched the tap off: it was slow, or by the user's input
SENDER_PID = 41  # kCGEventSourceUnixProcessID: 0 for a real key


def may_listen(ask=False):
    return bool(_ax.CGRequestListenEventAccess() if ask else _ax.CGPreflightListenEventAccess())


def secure_input():
    """An app has secure keyboard entry on, as a password field does: other apps aren't told of the keys then."""
    return bool(_carbon.IsSecureEventInputEnabled())


def is_down(codes):
    return all(_ax.CGEventSourceKeyState(1, c) for c in codes)  # 1: the hardware's state


def shortcut(keys):
    """(virtual keycode, Carbon's modifiers) of a combination."""
    mods = 0
    for k in keys[:-1]:
        mods |= CARBON[side(k)]
    return KEYS[keys[-1]], mods


def macos_shortcuts():
    """{(keycode, modifiers)} of macOS's own shortcuts that are on (System Settings, Keyboard Shortcuts)."""
    import objc
    found = _P()
    if _carbon.CopySymbolicHotKeys(C.byref(found)) or not found.value:
        return set()
    rows = objc.objc_object(c_void_p=found.value)
    out = {(int(r["kHISymbolicHotKeyCode"]), int(r["kHISymbolicHotKeyModifiers"]) & 0x1F00) for r in rows
           if r.get("kHISymbolicHotKeyEnabled")}
    _cf.CFRelease(found)
    return out


class Tap:
    """Modifier events, and that another key or a mouse button was pressed, from every app: flags(bits), other(click)."""

    def __init__(self, flags, other, missed):
        self.flags, self.other, self.missed = flags, other, missed
        self.callback = TapCallback(self.event)  # kept: macOS holds only its address
        mask = sum(1 << t for t in (KEY_DOWN, FLAGS_CHANGED, *CLICKS))
        self.port = _ax.CGEventTapCreate(1, 1, 1, mask, self.callback, None)  # the session's, last in line, listen only
        if not self.port:
            raise PermissionError("macOS gave no event tap")
        self.loop, ready = None, threading.Event()
        self.thread = threading.Thread(target=self.run, args=(ready,), name="hold-key-tap", daemon=True)
        self.thread.start()
        ready.wait(2)

    def run(self, ready):
        self.loop = _cf.CFRunLoopGetCurrent()
        source = _cf.CFMachPortCreateRunLoopSource(None, self.port, 0)
        _cf.CFRunLoopAddSource(self.loop, source, COMMON_MODES)
        ready.set()
        _cf.CFRunLoopRun()
        _cf.CFRelease(source)
        _cf.CFRelease(self.port)

    def event(self, proxy, kind, event, _):
        try:
            if kind in TAP_OFF:
                self.wake()
            elif _ax.CGEventGetIntegerValueField(event, SENDER_PID):
                pass  # sent by a program: dictation being typed, say
            elif kind == FLAGS_CHANGED:
                self.flags(_ax.CGEventGetFlags(event))
            else:
                self.other(kind in CLICKS)
        except Exception:  # noqa: BLE001 -- not into macOS
            log.exception("hold to talk: a key event")
        return event

    def wake(self):
        """Switch the tap on again if macOS has switched it off."""
        if not _ax.CGEventTapIsEnabled(self.port):
            self.missed()
            _ax.CGEventTapEnable(self.port, True)

    def close(self):
        _ax.CGEventTapEnable(self.port, False)
        _cf.CFMachPortInvalidate(self.port)
        _cf.CFRunLoopStop(self.loop)


class HotKey:
    """One combination, registered with macOS: down(), up(). On the main thread. All have one handler, which macOS tells the
    number that each was registered with."""
    KEYB, PRESSED, RELEASED = 0x6B657962, 5, 6  # 'keyb'
    DIRECT, HOT_KEY_ID = 0x2D2D2D2D, 0x686B6964  # '----', 'hkid': the parameter with that number, and its type
    SIGNATURE = 0x44737074
    handler = None  # the application's, installed once
    live = {}  # number -> HotKey
    count = 0

    def __init__(self, keys, down, up):
        self.down, self.up, self.ref = down, up, _P()
        code, mods = shortcut(keys)
        if (code, mods) in macos_shortcuts():
            raise ValueError("macOS uses that combination itself (System Settings, Keyboard, Keyboard Shortcuts): choose another")
        if HotKey.handler is None:
            HotKey.handler = KeyHandler(HotKey.event)
            kinds = (_Id * 2)((self.KEYB, self.PRESSED), (self.KEYB, self.RELEASED))
            _carbon.InstallEventHandler(_carbon.GetApplicationEventTarget(), HotKey.handler, 2, kinds, None, None)
        HotKey.count += 1
        self.number = HotKey.count
        error = _carbon.RegisterEventHotKey(code, mods, _Id(self.SIGNATURE, self.number), _carbon.GetApplicationEventTarget(), 0,
                                            C.byref(self.ref))
        if error:
            raise ValueError(f"macOS refused that combination (error {error}): choose another")
        HotKey.live[self.number] = self

    @staticmethod
    def event(call, event, _):
        try:
            which = _Id()
            error = _carbon.GetEventParameter(event, HotKey.DIRECT, HotKey.HOT_KEY_ID, None, C.sizeof(which), None, C.byref(which))
            key = HotKey.live.get(which.id) if not error and which.signature == HotKey.SIGNATURE else None
            if key is not None:
                (key.down if _carbon.GetEventKind(event) == HotKey.PRESSED else key.up)()
        except Exception:  # noqa: BLE001 -- not into macOS
            log.exception("hold to talk: the hot key")
        return 0

    def close(self):
        _carbon.UnregisterEventHotKey(self.ref)
        HotKey.live.pop(self.number, None)


class Binding:
    """One endpoint's keys: what its presses mean (hold), and how they are watched for. alone: the Alone of modifiers by
    themselves; hot: the HotKey of a combination."""

    def __init__(self, eid, keys, tell):
        self.eid, self.keys = eid, keys
        self.hold = Hold(lambda step, **more: tell(eid, step, **more))
        self.alone = Alone(self.hold, keys) if all(k in MODIFIERS for k in keys) else None
        self.codes = [MODIFIERS[k][0] for k in keys] if self.alone else [KEYS[keys[-1]]]
        self.hot = None
        self.state, self.message = "off", ""  # for the settings page

    def busy(self):
        return self.hold.state in ("pressed", "held")

    def set(self, state, message=""):
        if state != self.state:
            log.info("hold to talk on %s, %s: %s %s", self.eid, label(self.keys), state, message)
        self.state, self.message = state, message


class Watcher:
    """Watches for the endpoints' keys (watch), and tells the service through post(path, body), in order, from a thread of its
    own."""

    def __init__(self, post, down=is_down, secure=secure_input):
        self.post, self.is_down, self.secure = post, down, secure
        self.bindings = {}  # endpoint id -> Binding
        self.tap = None  # the one Tap of all the modifiers alone
        self.lock = threading.Condition()
        self.seen = self.away = False  # seen: the keyboard itself has said the keys are down; away: asleep or locked
        self.asked = False
        self.still_at = 0.0
        self.out = queue.Queue()
        self.threads = False

    def states(self):
        """{endpoint id: {state, message}}, for the settings page."""
        return {eid: {"state": b.state, "message": b.message} for eid, b in self.bindings.items()}

    # -- on the main thread

    def watch(self, wanted):
        """Watch for these keys: {endpoint id: keys}. Called again and again with the same ones: it puts right what has
        stopped, and tries again for a permission. An endpoint whose keys stay as they were isn't disturbed by the others."""
        wanted = {eid: tuple(keys) for eid, keys in wanted.items()}
        for eid, b in list(self.bindings.items()):
            if wanted.get(eid) != b.keys:
                self.drop(b)
        for eid, keys in wanted.items():
            if eid not in self.bindings:
                self.add(Binding(eid, keys, self.tell))
        alone = [b for b in self.bindings.values() if b.alone]
        if not alone:
            self.close_tap()
            return
        if self.tap is None:
            self.open_tap(alone)
        if self.tap is not None:
            self.tap.wake()
            paused = "Paused: an app has secure keyboard entry on (a password field, or a terminal's setting)." if self.secure() else ""
            for b in alone:
                b.set("ready", paused)

    def add(self, b):
        if not self.threads:
            self.threads = True
            for run in (self.ticker, self.sender):
                threading.Thread(target=run, name=f"hold-key-{run.__name__}", daemon=True).start()
        if b.alone:
            self.asked = False
        else:
            try:
                b.hot = HotKey(b.keys, lambda: self.pressed(b), lambda: self.released(b))
                b.set("ready")
            except ValueError as e:
                b.set("taken", str(e))  # (it stays refused until its keys are changed)
        with self.lock:
            self.bindings[b.eid] = b
            self.set_rivals()

    def drop(self, b):
        with self.lock:
            b.hold.stop("the keys were changed or switched off")
            del self.bindings[b.eid]
            self.set_rivals()
        if b.hot is not None:
            b.hot.close()

    def set_rivals(self):
        alone = [b.alone for b in self.bindings.values() if b.alone]
        for a in alone:
            a.rivals = frozenset().union(*(o.wanted for o in alone if o is not a))

    def open_tap(self, alone):
        try:
            if not may_listen():
                if not self.asked:
                    self.asked = True
                    may_listen(ask=True)  # macOS's own question, once
                raise PermissionError
            self.tap = Tap(self.flags, self.other, self.missed)
        except PermissionError:
            for b in alone:
                b.set("permission", "macOS hasn't let Dispatch see the keyboard, which a modifier by itself needs (Input Monitoring).")

    def close_tap(self):
        tap, self.tap = self.tap, None
        if tap is not None:
            tap.close()

    def set_away(self, away):
        """The Mac sleeps, or its screen is locked: a release wouldn't be seen."""
        self.away = away
        if away:
            with self.lock:
                for b in self.bindings.values():
                    b.hold.stop("the Mac went to sleep or was locked")
        elif self.tap is not None:
            self.tap.wake()

    # -- from the tap's thread (modifiers alone) or the main one (a hot key)

    def alone(self):
        return [b for b in self.bindings.values() if b.alone]

    def flags(self, bits):
        with self.lock:
            for b in self.alone():
                was = b.busy()
                b.alone.flags(bits, time.monotonic())
                if not was:
                    self.began(b)

    def other(self, click=False):
        with self.lock:
            for b in self.alone():
                b.alone.other(time.monotonic(), click)

    def missed(self):
        """The tap was off for a while. A press under way goes on: the keyboard is asked whether it is still down."""
        with self.lock:
            for b in self.alone():
                b.alone.held = b.alone.wanted if b.busy() else frozenset()

    def pressed(self, b):
        with self.lock:
            was = b.busy()  # (a key repeat)
            b.hold.down(time.monotonic())
            if not was:
                self.began(b)

    def released(self, b):
        with self.lock:
            b.hold.up(time.monotonic())

    def began(self, b):
        """(With the lock.) A press starts nothing while another endpoint's is under way, while the Mac is locked, nor a
        modifier's while the other keys can't be seen: it may be part of a password."""
        if b.hold.state != "pressed":
            return
        if self.away or b.alone and self.secure() or any(o.busy() for o in self.bindings.values() if o is not b):
            b.hold.stop("")
        else:
            self.seen = False
            self.lock.notify()

    # -- the threads

    def ticker(self):
        with self.lock:
            while True:
                self.lock.wait(self.tick(time.monotonic()))

    def tick(self, now):
        """(With the lock.) What time brings -> how long until the next look, or None: until a key is pressed."""
        b = next((b for b in self.bindings.values() if b.busy()), None)  # (there is only one: began)
        if b is None:
            return None
        hold, down = b.hold, self.is_down(b.codes)
        self.seen = self.seen or down
        if self.seen and not down:  # let go, and nobody said so
            hold.up(now)
            if b.alone:
                b.alone.held = frozenset()
            return None
        was = hold.state
        hold.tick(now)
        if was == "pressed":
            self.still_at = now
        elif hold.state == "held" and now - self.still_at >= STILL_SEC:
            self.still_at = now
            self.tell(b.eid, "still")
        return POLL_SEC

    def tell(self, eid, step, **more):
        if "at" in more:
            more["at"] = time.time() - (time.monotonic() - more["at"])  # the service's clock
        self.out.put({"endpoint": eid, "step": step, **more})

    def sender(self):
        while True:
            self.send(self.out.get())

    def send(self, body):
        for wait in (0.2, 0.5, None):
            try:
                self.post("/v1/hold-key/press", body)
                return
            except Exception as e:  # noqa: BLE001 -- refused, or the service is down or slow
                if body["step"] == "still":
                    return
                if body["step"] == "down":
                    refused = isinstance(e, urllib.error.HTTPError)
                    log.info("hold to talk: %s", "the service refused it" if refused else f"the service didn't answer ({e})")
                    with self.lock:
                        b = self.bindings.get(body["endpoint"])
                        if b is not None and b.hold.state == "held":
                            b.hold.state = "spent"
                    if not refused:  # it may have started all the same
                        self.tell(body["endpoint"], "cancel", reason="the service answered too late")
                    return
                if wait is None:
                    log.warning("hold to talk: couldn't tell the service of the keys' %s: %s", body["step"], e)
                    return
                time.sleep(wait)


# -- the menu bar

class HoldMenu:
    """The menu's item, a submenu with a line for each endpoint that has a microphone here, which switches its keys on or off;
    and the watching as the service's status says. menu: menubar.Menu (its api and call)."""

    def __init__(self, menu, watcher=None):
        import rumps
        self.menu, self.info = menu, None
        self.watcher = watcher or Watcher(lambda path, body: menu.api(path, body, timeout=3))
        self.item = rumps.MenuItem("Hold to talk")
        self.lines = {}  # endpoint id -> its MenuItem
        self.new_line = lambda eid: rumps.MenuItem(eid, callback=lambda _: self.toggle(eid))
        self.notices = _watch_away(self.watcher.set_away) if watcher is None else None

    def update(self, status):
        """The service's status, once a second (None: it is down)."""
        info = self.info = (status or {}).get("hold_key")
        eps = {e["id"]: e for e in (info or {}).get("endpoints", ())}
        on = {eid: e["keys"] for eid, e in eps.items() if e["enabled"] and not e["problem"]}
        self.watcher.watch({} if not info or info["recording"] else on)
        states = self.watcher.states()
        if list(self.lines) != list(eps) and info:
            if self.lines:
                self.item.clear()
            self.lines = {eid: self.new_line(eid) for eid in eps}
            for line in self.lines.values():
                self.item.add(line)
        for eid, line in self.lines.items():
            e = eps.get(eid)
            line.set_callback((lambda _, eid=eid: self.toggle(eid)) if e else None)
            if e:
                trouble = e["enabled"] and (e["problem"] or states.get(eid, {}).get("state") in ("permission", "taken"))
                line.title = f"{e['name']}: {e['label'] or 'no keys'}" + (" (see Endpoints)" if trouble else "")
                line.state = 1 if e["enabled"] else 0
        self.item.state = 1 if any(e["enabled"] for e in eps.values()) else 0
        if info and not info["recording"] and {eid: e["app"] for eid, e in eps.items() if e["app"]} != states:
            self.menu.background(lambda: self.menu.api("/v1/hold-key/app", {"endpoints": states}))

    def toggle(self, eid):
        e = next((e for e in (self.info or {}).get("endpoints", ()) if e["id"] == eid), None)
        if e:
            self.menu.call("/v1/hold-key", {"endpoint": eid, "enabled": not e["enabled"]}, alert=_reason)


def _reason(error):
    """What the service said of a change it refused, as that the keys are another endpoint's."""
    try:
        return json.loads(error.read())["error"]
    except Exception:  # noqa: BLE001 -- it said nothing
        return f"The service did not answer: {error}"


def _watch_away(away):
    """away(True) when the Mac goes to sleep, is locked or another user takes it; away(False) when it is back."""
    from AppKit import NSWorkspace
    from Foundation import NSDistributedNotificationCenter, NSOperationQueue
    kept = []
    for center, names in (
            (NSWorkspace.sharedWorkspace().notificationCenter(), {
                "NSWorkspaceWillSleepNotification": True, "NSWorkspaceDidWakeNotification": False,
                "NSWorkspaceSessionDidResignActiveNotification": True, "NSWorkspaceSessionDidBecomeActiveNotification": False}),
            (NSDistributedNotificationCenter.defaultCenter(), {
                "com.apple.screenIsLocked": True, "com.apple.screenIsUnlocked": False})):
        for name, gone in names.items():
            kept.append((center, center.addObserverForName_object_queue_usingBlock_(
                name, None, NSOperationQueue.mainQueue(), lambda note, gone=gone: away(gone))))
    return kept
