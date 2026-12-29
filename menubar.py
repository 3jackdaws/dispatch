"""Menu bar item of Dispatch (rumps): the UI process of the app (bundle.py), or run on its own (python menubar.py).

It only talks to the service over HTTP, so it can be quit or restarted without touching the audio. When the service is
down the icon says so and the menu offers to start it. Starting and restarting it is the app's (dispatch/supervisor.py).

The service is polled from a worker thread, once a second, and the answer is applied on the main thread: a slow service
never holds the menu or the HUD. The service counts as down only after DOWN_AFTER failed polls in a row, so one slow or
failed poll doesn't hide the HUD.

It also shows the HUD while dictating to an agent: the service's /hud page in a click-through panel at the top right
of the screen with the mouse. The page follows the service's events and tells the panel when to show and how tall it is.
In the app it stays away while Dispatch's window is open and not minimized (Menu.window_open).
"""
import json
import logging
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request

import objc
import rumps
from AppKit import (NSBackingStoreBuffered, NSBezelStyleRounded, NSButton, NSColor, NSControlSizeSmall, NSEvent,
                    NSMakePoint, NSMakeRect, NSPanel, NSPointInRect, NSScreen, NSScreenSaverWindowLevel, NSViewHeightSizable,
                    NSViewMinXMargin, NSViewMinYMargin, NSViewWidthSizable, NSVisualEffectView,
                    NSWindowCollectionBehaviorCanJoinAllSpaces, NSWindowCollectionBehaviorFullScreenAuxiliary,
                    NSWindowCollectionBehaviorStationary, NSWindowStyleMaskBorderless,
                    NSWindowStyleMaskNonactivatingPanel)
from Foundation import NSURL, NSObject, NSURLRequest
from PyObjCTools import AppHelper
from WebKit import WKInactiveSchedulingPolicyNone, WKUserContentController, WKWebView, WKWebViewConfiguration

from dispatch import supervisor
from dispatch.hold_key_mac import HoldMenu

BASE = os.environ.get("DISPATCH_URL", "http://127.0.0.1:8881")
log = logging.getLogger("dispatch.hud")  # in the app bundle this goes to the service's log
LOG = os.path.expanduser("~/Library/Logs/dispatch.log")
GLYPH = {
    "down": "⭕", "error": "⚠️", "speaking": "🔊", "listening": "🎙", "loading": "⏳",
    "off": "🔇", "idle": "💤",
}
POLL_SEC = 1.0  # how often the service's status is asked for
DOWN_AFTER = 3  # failed polls in a row before the service counts as down


LINGER_TICK = 0.25  # seconds between checks of the HUD's linger time (see Hud.linger)
HUD_WIDTH = 560
HUD_MARGIN = 12
HUD_RADIUS = 30  # the panel's corners: the page's slab (hud.css)
HUD_DONE_W, HUD_DONE_H = 52, 20  # the Done button, at the top right of the page's well (hud.css leaves it room)
HUD_DONE_RIGHT = 24  # its right edge in from the panel's: the slab's padding and the well's
HUD_DONE_Y = 36  # its centre below the panel's top until the page says where the well's first line is
NSVisualEffectMaterialHUDWindow, NSVisualEffectStateActive = 13, 1


class HudMessages(NSObject, protocols=[objc.protocolNamed("WKScriptMessageHandler")]):
    """Receives the HUD page's window.webkit.messageHandlers.hud.postMessage({show, height, linger, done})."""

    def initWithHud_(self, hud):
        self = objc.super(HudMessages, self).init()
        self.hud = hud
        return self

    def userContentController_didReceiveScriptMessage_(self, controller, message):
        body = message.body()
        self.hud.message(bool(body.get("show")), int(body.get("height") or 0), body.get("linger"), body.get("done"),
                         body.get("cards"))


class HudDone(NSObject):
    """The Done button's action: dismisses the HUD."""

    def initWithHud_(self, hud):
        self = objc.super(HudDone, self).init()
        self.hud = hud
        return self

    def done_(self, sender):
        self.hud.dismiss()


class HudWeb(WKWebView):
    """The HUD's page: a click on one of its cards counts though the panel never has the focus."""

    def acceptsFirstMouse_(self, event):
        return True


class Hud:
    """The HUD panel: never focused, over everything (also full-screen apps), on every space, clicks go through it
    except on its Done button and the cards for what a session asks (static/asks.js). It is kept off the screen while covered() is true (Dispatch's window is open), and
    otherwise carries on as if it were up: the page keeps it current, and its linger time runs."""

    def __init__(self, covered=lambda: False):
        self.covered = covered
        self.wanted = None  # (height, done) while the page wants the HUD up, whether or not it is covered
        self.cards = []  # where the page has cards that take clicks: [left, top, width, height] from its top left
        self.loaded, self.tried = False, 0.0
        self.panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, HUD_WIDTH, 100), NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
            NSBackingStoreBuffered, False)
        self.panel.setLevel_(NSScreenSaverWindowLevel)
        self.panel.setCollectionBehavior_(NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorStationary
                                          | NSWindowCollectionBehaviorFullScreenAuxiliary)
        self.panel.setIgnoresMouseEvents_(True)
        self.panel.setBecomesKeyOnlyIfNeeded_(True)  # a click on Done doesn't take focus from the app dictation types into
        self.panel.setOpaque_(False)
        self.panel.setBackgroundColor_(NSColor.clearColor())
        self.panel.setHasShadow_(True)
        self.panel.setHidesOnDeactivate_(False)
        # Hiding the app (Cmd-H) leaves the panel. Showing one that can hide would unhide the app, and its window with it.
        self.panel.setCanHide_(False)
        effect = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, HUD_WIDTH, 100))
        effect.setMaterial_(NSVisualEffectMaterialHUDWindow)
        effect.setState_(NSVisualEffectStateActive)
        effect.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
        effect.setWantsLayer_(True)
        effect.layer().setCornerRadius_(HUD_RADIUS)
        effect.layer().setMasksToBounds_(True)
        self.handler = HudMessages.alloc().initWithHud_(self)
        controller = WKUserContentController.alloc().init()
        controller.addScriptMessageHandler_name_(self.handler, "hud")
        config = WKWebViewConfiguration.alloc().init()
        config.setUserContentController_(controller)
        # The page decides when the panel shows, so it must keep running while the panel is hidden: by default WebKit
        # throttles a web view whose window is hidden or covered, and the wake event that should show it waited.
        config.preferences().setInactiveSchedulingPolicy_(WKInactiveSchedulingPolicyNone)
        self.web = HudWeb.alloc().initWithFrame_configuration_(NSMakeRect(0, 0, HUD_WIDTH, 100), config)
        if self.web.respondsToSelector_(b"_setWindowOcclusionDetectionEnabled:"):
            self.web._setWindowOcclusionDetectionEnabled_(False)
        self.web.setValue_forKey_(False, "drawsBackground")
        self.web.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
        effect.addSubview_(self.web)
        # Top right of the page's well, centred on its first line: placed again as the page says (message).
        self.done = NSButton.alloc().initWithFrame_(NSMakeRect(HUD_WIDTH - HUD_DONE_RIGHT - HUD_DONE_W,
                                                               100 - HUD_DONE_Y - HUD_DONE_H / 2, HUD_DONE_W, HUD_DONE_H))
        self.done.setTitle_("Done")
        self.done.setBezelStyle_(NSBezelStyleRounded)
        self.done.setControlSize_(NSControlSizeSmall)
        self.done.setAutoresizingMask_(NSViewMinXMargin | NSViewMinYMargin)  # stays at the top as the panel is resized
        self.done_handler = HudDone.alloc().initWithHud_(self)
        self.done.setTarget_(self.done_handler)
        self.done.setAction_("done:")
        effect.addSubview_(self.done)
        self.panel.setContentView_(effect)
        self.tracker = rumps.Timer(self.track, 0.05)  # runs only while the HUD is up
        self.linger_timer = None  # see linger()

    def track(self, timer):
        """A click-through panel gets no mouse events, so the mouse's position decides: the panel takes clicks only
        while the mouse is over Done or a card."""
        mouse, frame = NSEvent.mouseLocation(), self.panel.frame()
        rect = self.done.convertRect_toView_(self.done.bounds(), None)
        over = NSPointInRect(mouse, self.panel.convertRectToScreen_(rect)) or any(
            NSPointInRect(mouse, NSMakeRect(frame.origin.x + x, frame.origin.y + frame.size.height - y - h, w, h))
            for x, y, w, h in self.cards)
        self.panel.setIgnoresMouseEvents_(not over)

    def hide(self):
        self.wanted = None
        self.cancel_linger()
        self.take_down()

    def take_down(self):
        self.tracker.stop()
        self.panel.setIgnoresMouseEvents_(True)
        self.panel.orderOut_(None)

    def cancel_linger(self):
        if self.linger_timer is not None:
            self.linger_timer.stop()
            self.linger_timer = None

    def linger(self, ms):
        """The page's reading time for what it shows (ms, or None: no timeout). When it runs out the HUD goes away as if
        Done was pressed; a newer message from the page replaces the timer. (A rumps timer fires at once when started,
        so this one checks the due time every LINGER_TICK seconds.)"""
        self.cancel_linger()
        if ms:
            self.linger_due = time.monotonic() + ms / 1000.0
            self.linger_timer = rumps.Timer(self.linger_done, LINGER_TICK)
            self.linger_timer.start()

    def linger_done(self, timer):
        if time.monotonic() < self.linger_due:
            return
        self.cancel_linger()
        log.info("HUD: linger over, hiding")
        self.dismiss()

    def dismiss(self):
        """Done: hide now, and tell the page to forget the HUD (a wake soon after still continues it, as after a timeout)."""
        self.hide()
        self.web.evaluateJavaScript_completionHandler_("dismiss()", None)

    def load(self):
        """(Re)load the page; called while the service is up and the page hasn't answered yet, at most every 5 s."""
        if self.loaded or time.monotonic() - self.tried < 5:
            return
        self.tried = time.monotonic()
        log.info("HUD: loading %s/hud", BASE)
        self.web.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(BASE + "/hud")))

    def lost(self):
        """The service is down: hide, and load the page again once it's back (it may have changed)."""
        if self.loaded or self.wanted:
            log.info("HUD: service unreachable, hiding")
        self.loaded = False
        self.hide()

    def message(self, show, height, linger=None, done=None, cards=None):
        if not self.loaded or show != (self.wanted is not None):
            log.info("HUD: page says show=%s height=%d", show, height)
        self.loaded = True
        if not show:
            self.hide()
            return
        self.linger(linger)
        self.cards = [tuple(float(n) for n in c) for c in cards or [] if len(c) == 4]
        self.wanted = (height, done)
        self.update()

    def update(self):
        """Put the panel up or take it down: after a message from the page, and when Dispatch's window opens, closes, is
        minimized or restored, or the app is hidden or shown."""
        if self.wanted is None:
            return
        if not self.covered():
            self.put_up(*self.wanted)
        elif self.panel.isVisible():
            log.info("HUD: Dispatch's window is open, hiding")
            self.take_down()

    def put_up(self, height, done):
        if self.panel.isVisible():  # grows downwards from where it is
            frame = self.panel.frame()
            top = frame.origin.y + frame.size.height
            area = self.panel.screen().visibleFrame() if self.panel.screen() else frame
        else:  # placed when it appears, so it doesn't follow the mouse to another screen mid-sentence
            mouse = NSEvent.mouseLocation()
            screen = next((s for s in NSScreen.screens() if NSPointInRect(mouse, s.frame())), NSScreen.mainScreen())
            area = screen.visibleFrame()
            top = area.origin.y + area.size.height - HUD_MARGIN
        height = max(40, min(height, area.size.height - 2 * HUD_MARGIN))
        x = area.origin.x + area.size.width - HUD_WIDTH - HUD_MARGIN
        self.panel.setFrame_display_(NSMakeRect(x, top - height, HUD_WIDTH, height), True)
        # Done on the well's first line: done is its centre below the page's top (the well moves down under earlier lines)
        centre = HUD_DONE_Y if done is None else float(done)
        self.done.setFrameOrigin_(NSMakePoint(HUD_WIDTH - HUD_DONE_RIGHT - HUD_DONE_W, height - centre - HUD_DONE_H / 2))
        self.panel.orderFrontRegardless()
        self.tracker.start()
        log.info("HUD: shown at %s, visible=%s", self.panel.frame(), self.panel.isVisible())


def clear(menu):
    """Empty a submenu. A submenu that has never had an item has no native menu yet, so there is nothing to clear."""
    try:
        menu.clear()
    except AttributeError:
        pass


class Menu(rumps.App):
    def __init__(self):
        super().__init__("⏳", quit_button=None)
        self.s = None  # the service's last status, None while it's down
        self.misses = 0  # failed polls in a row
        self.polling = False  # a status request is out
        self.state_item = rumps.MenuItem("Starting...")
        self.in_item = rumps.MenuItem("Input: -")
        self.out_item = rumps.MenuItem("Output: -")
        self.stop_item = rumps.MenuItem("Stop speaking", callback=self.stop_speaking)
        self.mute_item = rumps.MenuItem("Mute mic", callback=self.toggle_mute)
        self.voice_item = rumps.MenuItem("Voice input", callback=self.toggle_voice)
        self.hold_key = HoldMenu(self)  # hold to talk from the keyboard
        self.in_menu = rumps.MenuItem("Input device")
        self.out_menu = rumps.MenuItem("Output device")
        self.start_item = rumps.MenuItem("Start service", callback=self.start_service)
        self.restart_item = rumps.MenuItem("Restart service", callback=self.restart_service)
        self.web_item = rumps.MenuItem("Open web UI", callback=self.open_ui)
        self.log_item = rumps.MenuItem("Open log", callback=self.open_log)
        self.menu = [
            self.state_item, self.in_item, self.out_item, None,
            self.voice_item, self.hold_key.item, self.stop_item, self.mute_item, self.in_menu, self.out_menu, None,
            self.start_item, self.restart_item, self.web_item, self.log_item, None,
            rumps.MenuItem("Quit Dispatch", callback=self.quit_menu),
        ]
        self.hud = None  # made once the app is running (hud_timer)
        self.hud_timer = rumps.Timer(self.start_hud, 0.5)
        self.hud_timer.start()
        self.timer = rumps.Timer(self.poll, POLL_SEC)
        self.timer.start()
        self.poll(None)

    def start_hud(self, timer):
        timer.stop()
        self.hud = Hud(self.window_open)
        log.info("HUD: panel made")
        self.poll(None)

    def window_open(self):
        """Whether Dispatch's window is open, which keeps the HUD away. Run on its own there is no window (see bundle.py)."""
        return False

    def window_changed(self):
        if self.hud:
            self.hud.update()

    # -- service

    def api(self, path, body=None, timeout=2.0):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(BASE + path, data=data, method="POST" if body is not None else "GET",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    # -- the service: asked for in worker threads, answered on the main thread (nothing here blocks the menu)

    def background(self, work, done=None):
        """Run work() in a worker thread, then done(result) on the main thread. A failure comes as the exception."""
        def run():
            try:
                result = work()
            except Exception as e:  # noqa: BLE001 -- handed to done, which decides what to show
                result = e
            if done:
                AppHelper.callAfter(done, result)
        threading.Thread(target=run, daemon=True).start()

    def later(self, seconds, fn):
        """fn(None) on the main thread, once, after `seconds`."""
        rumps.Timer(lambda t: (t.stop(), fn(None)), seconds).start()

    def poll(self, _):
        """Every POLL_SEC, on the main thread: ask for the status, unless the last ask is still out."""
        if self.polling:
            return
        self.polling = True
        self.background(lambda: self.api("/status", timeout=2.0), self.status_arrived)

    def status_arrived(self, result):
        self.polling = False
        if isinstance(result, Exception):
            self.misses += 1  # one slow or failed poll is not an outage
        else:
            self.misses = 0
            self.s = result
        down = self.misses >= DOWN_AFTER
        if down:
            self.s = None
        if self.hud:
            self.hud.lost() if down else self.hud.load()
        self.render()

    def render(self):
        s = self.s
        self.hold_key.update(s)
        if s is None:
            self.title = GLYPH["down"]
            self.state_item.title = "Voice service is not running"
            self.in_item.title = self.out_item.title = "Input/output: unknown"
            self.stop_item.set_callback(None)
            self.mute_item.set_callback(None)
            self.voice_item.set_callback(None)
            self.voice_item.state = 0
            clear(self.in_menu)
            clear(self.out_menu)
            self.in_menu.add(rumps.MenuItem("(service down)"))
            self.out_menu.add(rumps.MenuItem("(service down)"))
            self.start_item.set_callback(self.start_service)
            self.start_item.title = "Start service"
            return
        inp, out, v = s["audio"]["input"], s["audio"]["output"], s["voice"]
        if inp["state"] in ("reconnecting", "error") or out["state"] == "error":
            glyph, text = "error", inp["message"] if inp["state"] != "ok" else out["message"]
        elif s["tts"]["speaking"]:
            glyph, text = "speaking", "Speaking"
        elif v["state"] == "listening":
            glyph, text = "listening", "Listening"
        elif v["state"] == "loading":
            glyph, text = "loading", v.get("reason") or "Loading"
        elif v["state"] == "off" or v.get("muted"):
            glyph, text = "off", v.get("reason") or ("Muted" if v.get("muted") else "Voice input off")
        else:
            glyph, text = "idle", "Idle"
        self.title = GLYPH[glyph]
        self.state_item.title = f"{text}"
        self.in_item.title = f"Input: {inp.get('device') or inp['selected']}" + ("" if inp["state"] == "ok" else f" ({inp['state']})")
        self.out_item.title = f"Output: {out.get('device') or out['selected']}" + ("" if out["state"] == "ok" else f" ({out['state']})")
        self.start_item.title = "Start service"
        self.start_item.set_callback(None)
        self.stop_item.set_callback(self.stop_speaking)
        self.mute_item.set_callback(self.toggle_mute)
        self.mute_item.title = "Unmute mic" if v.get("muted") else "Mute mic"
        self.voice_item.set_callback(self.toggle_voice)
        self.voice_item.state = 1 if v.get("enabled") else 0
        self.fill(self.in_menu, s["audio"]["devices"]["inputs"], inp["selected"], "input", s["audio"]["default"]["input"])
        self.fill(self.out_menu, s["audio"]["devices"]["outputs"], out["selected"], "output", s["audio"]["default"]["output"])

    def fill(self, menu, names, chosen, kind, default):
        """Radio-style choice: System default, then every device, the chosen one ticked. A chosen device that's missing
        is listed too, marked as not connected, so the menu never shows a different device than the one in use."""
        clear(menu)
        options = ["System default"] + names + ([chosen] if chosen not in names and chosen != "System default" else [])
        for name in options:
            title = name
            if name == "System default":
                title = f"System default ({default})" if default else "System default"
            elif name not in names:
                title = f"{name} (not connected)"
            item = rumps.MenuItem(title, callback=lambda sender, n=name, k=kind: self.choose(k, n))
            item.state = 1 if name == chosen else 0
            menu.add(item)

    def choose(self, kind, name):
        """The menu's devices are the first endpoint's (the one the audio status's input and output describe)."""
        eid = self.s["endpoints"][0]["id"]
        self.call(f"/v1/endpoints/{eid}", {kind: name}, alert=lambda e: f"Could not change the {kind} device: {e}")

    # -- actions: the calls run in worker threads; a failure is shown as an alert, then the state is polled again

    def stop_speaking(self, _):
        self.call("/v1/audio/stop", {})

    def toggle_mute(self, _):
        if self.s:
            self.call("/v1/config", {"muted": not self.s["voice"]["muted"]})

    def toggle_voice(self, _):
        if self.s:
            self.call("/v1/voice/settings", {"voice": {"enabled": not self.s["voice"]["enabled"]}})

    def call(self, path, body, alert=None):
        def done(result):
            if isinstance(result, Exception):
                rumps.alert("Dispatch", alert(result) if alert else f"The service did not answer: {result}")
            self.poll(None)
        self.background(lambda: self.api(path, body, timeout=3), done)

    def restart_service(self, _):
        self.title = GLYPH["loading"]
        self.state_item.title = "Restarting the service..."
        self.ask_app("restart")  # not over HTTP: it works on a service that hangs, too

    def start_service(self, _):
        self.state_item.title = "Starting the service..."
        self.ask_app("start")

    def ask_app(self, do):
        def done(result):
            error = str(result) if isinstance(result, Exception) else result.get("error")
            if error:
                rumps.alert("Dispatch", f"Could not {do} the service ({error}). Its log is {LOG}.")
            self.later(4, self.poll)
        self.background(lambda: supervisor.ask(do, supervisor.SERVICE), done)

    def open_ui(self, _):
        subprocess.Popen(["open", BASE + "/"])

    def open_log(self, _):
        subprocess.Popen(["open", "-t", LOG])

    def quit_menu(self, _):
        """Quit: in the app bundle the whole app, with its children (bundle.stop_children)."""
        rumps.quit_application()


if __name__ == "__main__":
    Menu().run()
