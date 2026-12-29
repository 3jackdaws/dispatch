"""The native half of Dispatch.app's glass window (bundle.AppWindow): the page runs up under the title bar, and behind
the page's left menu there is a native glass view that shows the desktop. The page's half is notes_viewer/static/
mac-window.css and mac-window.js; they do nothing in any other client, as only this module marks the page:

  native -> page   <html data-mac-window="glass" | "solid" [data-mac-full]>, set before the page's first script and again
                   (with a "macwindow" event) when it changes. solid: the Mac's Reduce transparency is on, or the window
                   is in full screen, where there is no desktop behind it. data-mac-full: no traffic lights to clear
  page -> native   {glass: {x, y, width, height, radius} | null}: where the menu is, in points from the top left, or that
                   it isn't docked (a narrow window); {drag: true}: the mouse went down on an empty part of the page's top

The window is opaque until a page asks for the glass, so a page that didn't load, or crashed, is never see-through.
"""
import json
from urllib.parse import urlsplit

import objc
from AppKit import (NSColor, NSMakeRect, NSMakeSize, NSToolbar, NSView, NSViewHeightSizable, NSViewMaxXMargin,
                    NSViewWidthSizable, NSVisualEffectBlendingModeBehindWindow, NSVisualEffectMaterialSidebar,
                    NSVisualEffectStateFollowsWindowActiveState, NSVisualEffectView,
                    NSWindowStyleMaskFullSizeContentView, NSWindowTitleHidden, NSWindowToolbarStyleUnified, NSWorkspace,
                    NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification)
from Foundation import NSObject, NSUserDefaults
from WebKit import WKUserScript, WKUserScriptInjectionTimeAtDocumentStart

HANDLER = "macwindow"  # window.webkit.messageHandlers.macwindow (mac-window.js)
MIN_SIZE = (480, 420)  # room for the traffic lights beside the page's title


def reduce_transparency():
    return bool(NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceTransparency())


def mark_script(origin, solid, full):
    """The JavaScript that marks the page, for pages of origin (the companion site's) only."""
    return ("(() => { if (location.origin !== %s) return; const d = document.documentElement.dataset; "
            "d.macWindow = %s; if (%s) d.macFull = ''; else delete d.macFull; "
            "window.dispatchEvent(new Event('macwindow')); })()"
            % (json.dumps(origin), json.dumps("solid" if solid else "glass"), json.dumps(bool(full))))


def menu_rect(value, width, height):
    """The page's {x, y, width, height, radius} as (x, y from the bottom, width, height, radius) inside a window of that
    size, or None for null or anything that isn't one."""
    try:
        x, y, w, h, r = (float(value[k]) for k in ("x", "y", "width", "height", "radius"))
    except (TypeError, KeyError, ValueError, IndexError):
        return None
    if not (x >= 0 and y >= 0 and w > 0 and h > 0 and x + w <= width + 1 and y + h <= height + 1 and 0 <= r <= 100):
        return None
    return x, height - y - h, w, h, r


def glass_view():
    """macOS 26's Liquid Glass (NSGlassEffectView), or the older blurred sidebar material where there is none. Both show
    what is behind the window."""
    try:
        return objc.lookUpClass("NSGlassEffectView").alloc().initWithFrame_(NSMakeRect(0, 0, 10, 10))
    except objc.nosuchclass_error:
        view = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, 10, 10))
        view.setMaterial_(NSVisualEffectMaterialSidebar)
        view.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
        view.setState_(NSVisualEffectStateFollowsWindowActiveState)
        view.setWantsLayer_(True)
        view.layer().setMasksToBounds_(True)
        return view


def set_radius(view, radius):
    if view.respondsToSelector_(b"setCornerRadius:"):
        view.setCornerRadius_(radius)
    else:
        view.layer().setCornerRadius_(radius)


class _Bridge(NSObject):
    """The page's messages, and the Mac's accessibility display settings changing."""

    def initWithGlass_(self, glass):
        self = objc.super(_Bridge, self).init()
        self.glass = glass
        return self

    def userContentController_didReceiveScriptMessage_(self, controller, message):
        # an HTML note's frame could post too: only the app's own page moves the window
        if message.frameInfo().isMainFrame():
            self.glass.message(message.body())

    def displayOptionsChanged_(self, note):
        self.glass.refresh()


class GlassWindow:
    """Gives the window its glass. Made with the window, before its page loads; web's configuration must be the one
    whose user content controller is passed."""

    def __init__(self, win, web, controller, url, log):
        self.win, self.web, self.controller, self.log = win, web, controller, log
        parts = urlsplit(url)
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.full = False
        self.rect = None  # the page's menu, as it last said
        self.bridge = _Bridge.alloc().initWithGlass_(self)

        win.setStyleMask_(win.styleMask() | NSWindowStyleMaskFullSizeContentView)
        win.setTitlebarAppearsTransparent_(True)
        win.setTitleVisibility_(NSWindowTitleHidden)
        # an empty toolbar: macOS then gives the window its larger corners and sets the traffic lights in from them,
        # over the menu. The page draws the toolbar's buttons.
        toolbar = NSToolbar.alloc().initWithIdentifier_("dispatch")
        toolbar.setAllowsUserCustomization_(False)
        win.setToolbar_(toolbar)
        win.setToolbarStyle_(NSWindowToolbarStyleUnified)
        win.setContentMinSize_(NSMakeSize(*MIN_SIZE))

        frame = web.frame()
        self.box = NSView.alloc().initWithFrame_(frame)
        self.view = glass_view()
        self.view.setAutoresizingMask_(NSViewHeightSizable | NSViewMaxXMargin)
        self.view.setHidden_(True)
        win.setContentView_(self.box)
        web.setFrame_(self.box.bounds())
        web.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
        web.setValue_forKey_(False, "drawsBackground")
        self.box.addSubview_(self.view)  # the glass, then the page over it
        self.box.addSubview_(web)

        controller.addScriptMessageHandler_name_(self.bridge, HANDLER)
        NSWorkspace.sharedWorkspace().notificationCenter().addObserver_selector_name_object_(
            self.bridge, b"displayOptionsChanged:", NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification, None)
        self.solid = None
        self.refresh()
        log.info("window glass: %s%s", self.view.className(), " (off: Reduce transparency)" if self.solid else "")

    # ---- native -> page ----

    def refresh(self):
        """Reads the settings and tells the page: the one loaded now, and any loaded later."""
        self.solid = reduce_transparency() or self.full
        js = mark_script(self.origin, self.solid, self.full)
        self.controller.removeAllUserScripts()
        self.controller.addUserScript_(WKUserScript.alloc().initWithSource_injectionTime_forMainFrameOnly_(
            js, WKUserScriptInjectionTimeAtDocumentStart, True))
        self.web.evaluateJavaScript_completionHandler_(js, None)
        self.draw()

    def set_full(self, full):
        self.full = full
        self.win.toolbar().setVisible_(not full)  # or it covers the top of the page
        self.refresh()

    # ---- page -> native ----

    def message(self, body):
        try:
            if "glass" in body:
                self.rect = body["glass"]
                self.draw()
            elif body.get("drag"):
                self.drag()
        except (TypeError, AttributeError):
            self.log.warning("window: a message from the page it can't read: %.80r", body)

    def reset(self):
        """A new page, or none: opaque until it says where its menu is."""
        self.rect = None
        self.draw()

    def draw(self):
        size = self.box.bounds().size
        rect = None if self.solid else menu_rect(self.rect, size.width, size.height)
        if rect:
            x, y, w, h, r = rect
            self.view.setFrame_(NSMakeRect(x, y, w, h))
            set_radius(self.view, r)
        self.view.setHidden_(rect is None)
        self.win.setOpaque_(rect is None)
        self.win.setBackgroundColor_(NSColor.windowBackgroundColor() if rect is None else NSColor.clearColor())
        self.win.invalidateShadow()

    def drag(self):
        """The mouse went down on the page's top: moves the window, or for a double click does what the Mac's title bars do."""
        event = self.web.lastMouseDown()
        if event is None:
            return
        if event.clickCount() < 2:
            self.win.performWindowDragWithEvent_(event)
            return
        action = NSUserDefaults.standardUserDefaults().stringForKey_("AppleActionOnDoubleClick") or "Maximize"
        if action == "Minimize":
            self.win.performMiniaturize_(None)
        elif action != "None":
            self.win.performZoom_(None)
