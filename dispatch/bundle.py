"""Dispatch.app: one executable, two processes (launchd/local.dispatch-ui.plist and local.dispatch.plist).

  "Dispatch"            the UI: the menu bar item (menubar.py, with the HUD) and the window, which shows the notes
                           viewer (notes_viewer/, 127.0.0.1:8890: the app's pages, with the Mac's tabs). It loads no
                           speech models and only reads the service's HTTP API, so the service's load can't stall it.
  "Dispatch" --service  the service: speech models, TTS, voice input and the HTTP API on 127.0.0.1:8881 (app.py).

Both run from this executable, so Activity Monitor and the privacy prompts show "Dispatch", and the microphone and
Accessibility grants are the app's. launchd starts each at login (KeepAlive with SuccessfulExit=false): a crash, or the
service's restart (exit 75), starts it again. Quit (the UI's menu) unloads both jobs, so they stay quit until the next
login. A second UI (a launch from Finder, for instance) finds the lock held, signals the running UI to show its window,
and exits.
"""
import fcntl
import os
import signal
import subprocess
import sys
from urllib.parse import quote

import objc
import rumps
from AppKit import (NSApplication, NSApplicationActivationPolicyAccessory, NSApplicationActivationPolicyRegular,
                    NSApplicationDidHideNotification, NSApplicationDidUnhideNotification, NSBackingStoreBuffered,
                    NSMakeRect, NSWindow, NSWindowStyleMaskClosable, NSWindowStyleMaskMiniaturizable,
                    NSWindowStyleMaskResizable, NSWindowStyleMaskTitled)
from Foundation import NSNotificationCenter, NSObject, NSURL, NSURLRequest
from PyObjCTools import AppHelper
from WebKit import WKWebView, WKWebViewConfiguration

from . import __version__, log as logmod, places
from .window_glass import GlassWindow
from menubar import BASE, Menu

SERVICE_LABEL = "local.dispatch"
UI_LABEL = "local.dispatch-ui"
WINDOW_SIZE = (1200, 800)  # wide enough for the notes viewer's desktop layout (a sidebar, the Sub-agents panel)
NOTES_URL = os.environ.get("NOTES_VIEWER_LOCAL", "http://127.0.0.1:8890")  # the window's page
NOTES_TOKEN = places.token_file()  # the notes viewer's token
UI_LOG = os.environ.get("DISPATCH_UI_LOG") or os.path.expanduser("~/Library/Logs/dispatch-ui.log")
UI_LOCK = os.environ.get("DISPATCH_UI_LOCK") or os.path.expanduser("~/Library/Caches/com.ian.dispatch/ui.lock")


def _shown(url):
    """A URL for the log: without its query, where the token goes."""
    return url.split("?", 1)[0]


def notes_url():
    """The window's first page: the notes viewer, with its token (so it sets its cookie for the window). Without a
    token file it opens anyway, at the notes viewer's own "not authorised" page."""
    try:
        with open(NOTES_TOKEN) as f:
            token = f.read().strip()
    except OSError:
        token = ""
    return NOTES_URL.rstrip("/") + "/" + (f"?token={quote(token)}" if token else "")


class _Navigation(NSObject, protocols=[objc.protocolNamed("WKNavigationDelegate")]):
    """Logs whether the window's page loaded, so the log shows it, and keeps the window opaque while there is no page."""

    def initWithLog_glass_(self, log, glass):
        self = objc.super(_Navigation, self).init()
        self.log, self.glass = log, glass
        return self

    def webView_didCommitNavigation_(self, web, navigation):
        self.glass.reset()

    def webViewWebContentProcessDidTerminate_(self, web):
        self.log.warning("window: the page's process stopped; loading it again")
        self.glass.reset()
        web.reload()

    def webView_didFinishNavigation_(self, web, navigation):
        self.log.info("window loaded %s", _shown(web.URL().absoluteString()))

    def webView_didFailNavigation_withError_(self, web, navigation, error):
        self.log.warning("window failed: %s", error.localizedDescription())

    def webView_didFailProvisionalNavigation_withError_(self, web, navigation, error):
        self.log.warning("window could not load: %s", error.localizedDescription())


class _WebView(WKWebView):
    """A click on the window while Dispatch isn't the active app goes to the page too, not only to activating it.
    Keeps the last press, which the page may ask to move the window with (window_glass.py)."""
    last_down = None

    def acceptsFirstMouse_(self, event):
        return True

    def mouseDown_(self, event):
        self.last_down = event
        objc.super(_WebView, self).mouseDown_(event)

    def lastMouseDown(self):
        return self.last_down


class _WindowDelegate(NSObject, protocols=[objc.protocolNamed("NSWindowDelegate")]):
    """Closing the window takes Dispatch back out of the Dock (LSUIElement: a menu bar app otherwise). In
    full screen the glass is off. changed() is called when the window opens or goes away, for the HUD."""
    glass = None
    changed = None

    def windowWillEnterFullScreen_(self, note):
        self.glass.set_full(True)

    def windowDidFailToEnterFullScreen_(self, window):
        self.glass.set_full(False)

    def windowDidExitFullScreen_(self, note):
        self.glass.set_full(False)

    def windowWillClose_(self, note):
        NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
        AppHelper.callAfter(self.changed)  # it still counts as open here

    def windowDidMiniaturize_(self, note):
        self.changed()

    def windowDidDeminiaturize_(self, note):
        self.changed()

    def appHidden_(self, note):  # hidden (Cmd-H) or shown again
        self.changed()


class AppWindow:
    """The notes viewer in a native window. Made on first show; closing it hides it (the UI keeps running)."""

    def __init__(self, log):
        self.log = log
        self.changed = lambda: None  # called when is_open() may have changed (the menu's, set in ui_main)
        self.win = None
        self.web = None
        self.nav = None
        self.delegate = None
        self.glass = None

    def is_open(self):
        """Open and not minimized, nor hidden with the app (Cmd-H). Behind other windows, on another Space or on another
        display it is still open."""
        return self.win is not None and bool(self.win.isVisible()) and not self.win.isMiniaturized()

    def show(self):
        if self.win is None:
            style = (NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable
                     | NSWindowStyleMaskResizable)
            rect = NSMakeRect(0, 0, *WINDOW_SIZE)
            win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(rect, style, NSBackingStoreBuffered, False)
            win.setTitle_("Dispatch")
            win.setReleasedWhenClosed_(False)
            self.delegate = _WindowDelegate.alloc().init()
            self.delegate.changed = lambda: self.changed()
            win.setDelegate_(self.delegate)
            for name in (NSApplicationDidHideNotification, NSApplicationDidUnhideNotification):
                NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(self.delegate, "appHidden:", name, None)
            config = WKWebViewConfiguration.alloc().init()
            web = _WebView.alloc().initWithFrame_configuration_(rect, config)
            url = notes_url()
            self.glass = self.delegate.glass = GlassWindow(win, web, config.userContentController(), url, self.log)
            self.nav = _Navigation.alloc().initWithLog_glass_(self.log, self.glass)
            web.setNavigationDelegate_(self.nav)
            win.center()
            self.win, self.web = win, web
            if "?token=" not in url:
                self.log.warning("no notes viewer token at %s: the window opens on its not-authorised page", NOTES_TOKEN)
            web.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(url)))
        # while the window is open, Dispatch is in the Dock and the app switcher with its icon
        NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyRegular)
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        self.win.makeKeyAndOrderFront_(None)
        self.changed()


_window = None  # the AppWindow, made in ui_main()
_lock = None  # the UI's lock file, held (and so kept open) while the UI runs


def _launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, timeout=15)


class AppMenu(Menu):
    """The menu bar item (menubar.Menu) with the window and the app's Quit."""

    def open_ui(self, _):
        _window.show()

    def window_open(self):
        return _window.is_open()

    def quit_menu(self, _):
        # Both jobs are unloaded, or launchd would start them again (KeepAlive). The UI's own job goes last: that stops
        # this process too. Not started by launchd (a launch from Finder): the job isn't loaded, quitting is enough.
        uid = os.getuid()
        for label in (SERVICE_LABEL, UI_LABEL):
            try:
                _launchctl("bootout", f"gui/{uid}/{label}")
            except (OSError, subprocess.SubprocessError):
                pass
        rumps.quit_application()


def _claim_ui():
    """The lock that makes this copy the UI, or None if another UI holds it. The file names the holder's pid."""
    os.makedirs(os.path.dirname(UI_LOCK), exist_ok=True)
    f = open(UI_LOCK, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    f.seek(0)
    f.truncate()
    f.write(f"{os.getpid()}\n")
    f.flush()
    return f


def _holder_pid():
    try:
        with open(UI_LOCK) as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def ui_main():
    global _window, _lock
    logmod.setup(UI_LOG)
    log = logmod.get("ui")
    launched_by_launchd = os.environ.get("XPC_SERVICE_NAME") == UI_LABEL
    _lock = _claim_ui()
    if _lock is None:
        pid = _holder_pid()
        try:
            if pid:
                os.kill(pid, signal.SIGUSR1)  # the running UI shows its window
        except OSError as e:
            log.warning("could not ask the running UI (pid %s) to show its window: %s", pid, e)
        log.info("the UI is already running (pid %s); this copy exits", pid)
        return

    log.info("dispatch UI %s starting (pid %d, launched by %s), service at %s, window on %s", __version__, os.getpid(),
             "launchd" if launched_by_launchd else "the user", BASE, NOTES_URL)
    _window = AppWindow(log)
    # The running UI's window, on a second launch. Python runs the handler between the run loop's timer ticks.
    signal.signal(signal.SIGUSR1, lambda *_: AppHelper.callAfter(_window.show))
    menu = AppMenu()
    _window.changed = menu.window_changed
    menu.run()  # the AppKit run loop: the menu bar item and the window, until Quit


def main():
    """`Dispatch` runs the UI; `Dispatch --service` runs the service (the speech models and the HTTP API)."""
    if "--service" in sys.argv[1:]:
        from .app import main as service_main
        service_main()
    else:
        ui_main()
