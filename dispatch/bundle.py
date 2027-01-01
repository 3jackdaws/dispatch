"""Dispatch.app: the UI, and everything else as its children (launchd/local.dispatch-ui.plist starts only this).

  "Dispatch"            the UI: the menu bar item (menubar.py, with the HUD) and the window, which shows the companion
                           site (notes_viewer/, 127.0.0.1:8890: the app's pages, with the Mac's tabs). It loads no
                           speech models and only reads the service's HTTP API, so the service's load can't stall it.
                           It starts the service, the companion site and the watchdog, and keeps them running (supervisor.py).
  "Dispatch" --service  the service: speech models, TTS, voice input and the HTTP API on 127.0.0.1:8881 (app.py).

Both run from this executable, so Activity Monitor and the privacy prompts show "Dispatch", and the microphone and
Accessibility grants are the app's. macOS asks which app is responsible for a process: for a child it is the UI, so they
hold for every child.

launchd starts the UI at login, and again after a crash (KeepAlive with SuccessfulExit=false). A quit ends with status 0,
so it stays quit until the next login or until it is opened. Every way of quitting (Cmd-Q, the app menu, the Dock icon's
menu, the menu bar item, a logout, SIGTERM from launchctl) goes through NSApplication's terminate:, and stop_children()
runs on its way out. Closing the window is not quitting (_WindowDelegate).

A copy opened from Finder has launchd start the UI, so a crash is always recovered, and ends; when the UI runs already, it
only has it show its window.
"""
import fcntl
import os
import plistlib
import signal
import subprocess
import sys
import time
from urllib.parse import quote

import objc
import rumps
from AppKit import (NSApplication, NSApplicationActivationPolicyAccessory, NSApplicationActivationPolicyRegular,
                    NSApplicationDidHideNotification, NSApplicationDidUnhideNotification, NSBackingStoreBuffered,
                    NSMakeRect, NSMenu, NSMenuItem, NSWindow, NSWindowStyleMaskClosable, NSWindowStyleMaskMiniaturizable,
                    NSWindowStyleMaskResizable, NSWindowStyleMaskTitled)
from Foundation import (NSActivityUserInitiatedAllowingIdleSystemSleep, NSNotificationCenter, NSObject, NSProcessInfo,
                        NSURL, NSURLRequest)
from PyObjCTools import AppHelper
from WebKit import WKWebView, WKWebViewConfiguration

from . import __version__, log as logmod, places, supervisor
from .window_links import Links
from .window_glass import GlassWindow
from menubar import BASE, Menu

UI_LABEL = supervisor.APP
UI_PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{UI_LABEL}.plist")
REFUSALS = 5  # launchd may not have noticed yet that the last one ended
START_SEC = 20.0  # a copy opened from Finder waits this long for the one that launchd starts, or that is quitting
WINDOW_SIZE = (1200, 800)  # wide enough for the companion site's desktop layout (a sidebar, the Sub-agents panel)
NOTES_URL = os.environ.get("NOTES_VIEWER_LOCAL", "http://127.0.0.1:8890")  # the window's page
NOTES_TOKEN = places.token_file()  # the companion site's token
UI_LOG = os.environ.get("DISPATCH_UI_LOG") or os.path.expanduser("~/Library/Logs/dispatch-ui.log")
UI_LOCK = supervisor.UI_LOCK


def _shown(url):
    """A URL for the log: without its query, where the token goes."""
    return url.split("?", 1)[0]


def notes_url():
    """The window's first page: the companion site, with its token (so it sets its cookie for the window). Without a
    token file it opens anyway, at the companion site's own "not authorised" page."""
    try:
        with open(NOTES_TOKEN) as f:
            token = f.read().strip()
    except OSError:
        token = ""
    return NOTES_URL.rstrip("/") + "/" + (f"?token={quote(token)}" if token else "")


class _Navigation(NSObject):  # a WKNavigationDelegate, not named as one: see window_links.Links
    """Logs whether the window's page loaded, so the log shows it, and keeps the window opaque while there is no page. Where a
    link goes, and what is a download, is window_links.py's say."""

    def initWithLog_glass_links_(self, log, glass, links):
        self = objc.super(_Navigation, self).init()
        self.log, self.glass, self.links = log, glass, links
        return self

    def webView_decidePolicyForNavigationAction_decisionHandler_(self, web, action, decide):
        decide(self.links.policy(action))

    def webView_decidePolicyForNavigationResponse_decisionHandler_(self, web, response, decide):
        decide(self.links.response_policy(response))

    def webView_navigationAction_didBecomeDownload_(self, web, action, download):
        self.links.follow(download)

    def webView_navigationResponse_didBecomeDownload_(self, web, response, download):
        self.links.follow(download)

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
        if error.domain() == "WebKitErrorDomain" and error.code() == 102:  # it became a download: the page stays
            return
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
    """The red close button (and Cmd-W) only closes the window: everything goes on, and Dispatch leaves the Dock (LSUIElement:
    a menu bar app otherwise). To make it quit instead, call terminate: in windowWillClose_, and nothing else. In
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
    """The companion site in a native window. Made on first show; closing it hides it (the UI keeps running)."""

    def __init__(self, log):
        self.log = log
        self.changed = lambda: None  # called when is_open() may have changed (the menu's, set in ui_main)
        self.win = None
        self.web = None
        self.nav = None
        self.links = None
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
            self.links = Links.alloc().initWithHome_log_(url, self.log)
            web.setUIDelegate_(self.links)
            self.nav = _Navigation.alloc().initWithLog_glass_links_(self.log, self.glass, self.links)
            web.setNavigationDelegate_(self.nav)
            win.center()
            self.win, self.web = win, web
            if "?token=" not in url:
                self.log.warning("no companion site token at %s: the window opens on its not-authorised page", NOTES_TOKEN)
            web.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(url)))
        # while the window is open, Dispatch is in the Dock and the app switcher with its icon
        NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyRegular)
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        if self.win.isMiniaturized():
            self.win.deminiaturize_(None)
        self.win.makeKeyAndOrderFront_(None)
        self.changed()


    def reload(self):
        """The page again, where it is (Cmd-R). One that never loaded, as the companion site was down, from its start."""
        if self.web is None:
            return
        if self.web.URL() is not None:
            self.web.reload()
        else:
            self.web.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(notes_url())))


_window = None  # the AppWindow, made in ui_main()
_lock = None  # the UI's lock file, held (and so kept open) while the UI runs
_children = None  # the Supervisor
_activity = None  # held while the UI runs: no App Nap, whose slowed timers would delay a child's restart


class NSApp(objc.Category(rumps.rumps.NSApp)):  # adds to rumps's application delegate; the name has to be the same
    """Opening the running app again (Finder, Spotlight, `open`) shows its window: macOS tells the app, and starts no copy."""

    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
        _window.show()
        return False

    def reloadWindow_(self, _):
        """The View menu's Reload."""
        _window.reload()


def main_menu():
    """The menus at the top of the screen while the window is open (Dispatch is in the Dock then). Cmd-Q is the app menu's
    Quit, and the Edit menu is what gives the page Cmd-C and Cmd-V."""
    bar = NSMenu.alloc().init()
    for title, items in (
            ("Dispatch", [("About Dispatch", "orderFrontStandardAboutPanel:", ""), None, ("Hide Dispatch", "hide:", "h"),
                          ("Show All", "unhideAllApplications:", ""), None, ("Quit Dispatch", "terminate:", "q")]),
            ("Edit", [("Undo", "undo:", "z"), ("Redo", "redo:", "Z"), None, ("Cut", "cut:", "x"), ("Copy", "copy:", "c"),
                      ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")]),
            ("View", [("Reload", "reloadWindow:", "r")]),
            ("Window", [("Minimize", "performMiniaturize:", "m"), ("Zoom", "performZoom:", ""), None,
                        ("Close", "performClose:", "w")])):
        menu = NSMenu.alloc().initWithTitle_(title)
        for it in items:
            menu.addItem_(NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(*it) if it else NSMenuItem.separatorItem())
        top = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
        top.setSubmenu_(menu)
        bar.addItem_(top)
    return bar


def stop_children():
    """On the way out of every quit (applicationWillTerminate): the window goes at once, then the children are stopped,
    which takes supervisor.GRACE_SEC at most."""
    if _window is not None and _window.win is not None:
        _window.win.orderOut_(None)
    if _children is not None:
        _children.shutdown()


class AppMenu(Menu):
    """The menu bar item (menubar.Menu) with the window and the app's Quit."""

    def open_ui(self, _):
        _window.show()

    def window_open(self):
        return _window.is_open()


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


def _launchctl(*args):
    try:
        return subprocess.run(["launchctl", *args], capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _ours(plist=None, executable=None):
    """Whether the installed LaunchAgent starts this very app, not another copy of it."""
    try:
        with open(plist or UI_PLIST, "rb") as f:
            program = plistlib.load(f)["ProgramArguments"][0]
        return os.path.samefile(program, executable or sys.executable)
    except (OSError, ValueError, KeyError, IndexError, plistlib.InvalidFileException):
        return False


def _by_launchd():
    return os.environ.get("XPC_SERVICE_NAME") == UI_LABEL and os.getppid() == 1


def _show_running(ask=supervisor.ask):
    """Have the running UI show its window. False when none answers, or it is quitting."""
    try:
        return bool(ask("show", timeout=5.0).get("ok"))
    except OSError:
        return False


def _hand_over(log, wait=START_SEC):
    """For a copy the user opened: the running UI shows its window, or launchd starts one that does. True when that's done
    and this copy should end; False when there is no LaunchAgent to do it, so this copy is the UI."""
    global _lock
    until, started, refused = time.monotonic() + wait, False, 0
    while not _show_running():
        if not started:
            _lock = _claim_ui()  # not while another holds it: that one is starting, or quitting
            if _lock is not None:
                if not _ours():
                    return False
                _lock.close()
                _lock = None
                target = f"gui/{os.getuid()}"
                started = _launchctl("kickstart", f"{target}/{UI_LABEL}") or _launchctl("bootstrap", target, UI_PLIST)
                refused += not started
                if refused > REFUSALS:  # not allowed in the background, say (System Settings, Login Items)
                    log.warning("launchd did not start %s: running without it, so a crash is not recovered", UI_LABEL)
                    return False
        if time.monotonic() > until:
            log.warning("the UI did not answer in %.0f s; this copy exits", wait)
            return True
        time.sleep(0.3)
    log.info("the UI is running and shows its window; this copy exits")
    return True


def ui_main():
    global _window, _lock, _children, _activity
    logmod.setup(UI_LOG)
    log = logmod.get("ui")
    by_launchd = _by_launchd()
    if not by_launchd and _hand_over(log):
        return
    _lock = _lock or _claim_ui()
    if _lock is None:
        log.info("the UI is already running; this copy exits")
        return

    log.info("dispatch UI %s starting (pid %d, launched by %s), service at %s, window on %s", __version__, os.getpid(),
             "launchd" if by_launchd else "the user", BASE, NOTES_URL)
    _window = AppWindow(log)
    rumps.events.before_quit.register(stop_children)
    # launchctl, a logout or a kill: a quit like any other. Python runs the handler between the run loop's timer ticks.
    signal.signal(signal.SIGTERM, lambda *_: AppHelper.callAfter(rumps.quit_application))
    _activity = NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
        NSActivityUserInitiatedAllowingIdleSystemSleep, "keeps Dispatch's services running")
    _children = supervisor.Supervisor(supervisor.specs(places.checkout()), version=__version__,
                                      show=lambda: AppHelper.callAfter(_window.show),
                                      quit=lambda: AppHelper.callAfter(rumps.quit_application))
    _children.start()
    NSApplication.sharedApplication().setMainMenu_(main_menu())
    menu = AppMenu()
    _window.changed = menu.window_changed
    if not by_launchd:
        AppHelper.callAfter(_window.show)
    menu.run()  # the AppKit run loop: the menu bar item and the window, until Quit


def main():
    """`Dispatch` runs the UI; `Dispatch --service` runs the service (the speech models and the HTTP API)."""
    if "--service" in sys.argv[1:]:
        from .app import main as service_main
        service_main()
    else:
        ui_main()
