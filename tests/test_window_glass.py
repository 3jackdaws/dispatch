"""Dispatch.app's glass window (dispatch/window_glass.py): what marks the page, where the native glass goes, when the
window is see-through, and that the page's half (mac-window.css, mac-window.js) does nothing without the mark. A window is
made but never shown, and no page loads."""
import logging
import re
import unittest
from pathlib import Path
from unittest import mock

STATIC = Path(__file__).resolve().parent.parent / "dispatch/notes_viewer/static"

try:
    import objc
    from AppKit import NSBackingStoreBuffered, NSMakeRect, NSVisualEffectView, NSWindow, NSWindowStyleMaskTitled
    from WebKit import WKWebView, WKWebViewConfiguration

    from dispatch import window_glass as wg
except ImportError:  # no PyObjC: the native half isn't tested
    wg = None

MENU = {"x": 8, "y": 8, "width": 232, "height": 784, "radius": 18}


class Page(unittest.TestCase):
    """The page's half is for the Mac app's window only: every other client must see no difference."""

    def test_every_rule_is_under_the_mark(self):
        css = re.sub(r"/\*.*?\*/", "", (STATIC / "mac-window.css").read_text(), flags=re.S)
        for prelude in re.findall(r"([^{}]+)\{", css):
            prelude = prelude.strip()
            if prelude.startswith("@media") or prelude == ".mac-edge":  # mac-window.js adds that one, in the window only
                continue
            for selector in re.split(r",(?![^(]*\))", prelude):
                self.assertRegex(selector.strip(), r"^html\[data-mac-(window|full)", prelude)

    def test_the_script_stops_without_the_mark(self):
        js = (STATIC / "mac-window.js").read_text()
        stop = js.index("if (!root.dataset.macWindow || !app) return;")
        self.assertLess(stop, js.index("createElement"))
        self.assertLess(stop, js.index("addEventListener"))

    def test_the_page_loads_both_and_works_offline_with_them(self):
        html, sw = (STATIC / "index.html").read_text(), (STATIC / "sw.js").read_text()
        for name in ("mac-window.css", "mac-window.js"):
            self.assertIn(f"/static/{name}", html)
            self.assertIn(f"/static/{name}", sw)
        self.assertNotIn("data-mac-window", html, "only the app marks the page")
        self.assertLess(html.index("app.css"), html.index("mac-window.css"))


@unittest.skipUnless(wg, "PyObjC isn't installed")
class Native(unittest.TestCase):
    def setUp(self):
        self.reduce = mock.patch.object(wg, "reduce_transparency", return_value=False).start()
        self.addCleanup(mock.patch.stopall)
        rect = NSMakeRect(0, 0, 1200, 800)
        self.win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(rect, NSWindowStyleMaskTitled,
                                                                                 NSBackingStoreBuffered, True)
        self.win.setReleasedWhenClosed_(False)
        config = WKWebViewConfiguration.alloc().init()
        web = WKWebView.alloc().initWithFrame_configuration_(rect, config)
        self.controller = config.userContentController()
        self.glass = wg.GlassWindow(self.win, web, self.controller, "http://127.0.0.1:8890/?token=x", logging.getLogger("t"))
        self.height = self.glass.box.bounds().size.height

    def see_through(self):
        self.assertEqual(bool(self.win.isOpaque()), bool(self.glass.view.isHidden()))
        return not self.win.isOpaque()

    def mark(self):
        scripts = self.controller.userScripts()
        self.assertEqual(len(scripts), 1)
        self.assertTrue(scripts[0].isForMainFrameOnly())
        return scripts[0].source()

    def test_opaque_until_the_page_says_where_its_menu_is(self):
        self.assertFalse(self.see_through())
        self.glass.message({"glass": MENU})
        self.assertTrue(self.see_through())
        f = self.glass.view.frame()
        self.assertEqual((f.origin.x, f.origin.y, f.size.width, f.size.height), (8, self.height - 8 - 784, 232, 784))
        self.glass.message({"glass": None})  # a narrow window
        self.assertFalse(self.see_through())

    def test_opaque_again_for_a_new_page_or_none(self):
        self.glass.message({"glass": MENU})
        self.glass.reset()
        self.assertFalse(self.see_through())

    def test_reduce_transparency_is_solid_and_the_page_is_told(self):
        self.glass.message({"glass": MENU})
        self.assertIn('d.macWindow = "glass"', self.mark())
        self.reduce.return_value = True
        self.glass.bridge.displayOptionsChanged_(None)
        self.assertFalse(self.see_through())
        self.assertIn('d.macWindow = "solid"', self.mark())
        self.reduce.return_value = False
        self.glass.bridge.displayOptionsChanged_(None)
        self.assertTrue(self.see_through())

    def test_full_screen_is_solid(self):
        self.glass.message({"glass": MENU})
        self.glass.set_full(True)
        self.assertFalse(self.see_through())
        self.assertIn("if (true) d.macFull", self.mark())
        self.glass.set_full(False)
        self.assertTrue(self.see_through())

    def test_the_mark_is_for_the_notes_viewers_pages_only(self):
        self.assertIn('location.origin !== "http://127.0.0.1:8890"', self.mark())
        self.assertNotIn("token", self.mark())

    def test_a_message_it_cant_read_changes_nothing(self):
        for body in (None, 3, "x", {}, {"glass": "x"}, {"glass": {"x": 1}}, {"glass": {**MENU, "width": 5000}},
                     {"glass": {**MENU, "x": "a"}}):
            self.glass.message(body)
            self.assertFalse(self.see_through(), body)

    def test_drag_and_double_click(self):
        self.glass.win, self.glass.web = mock.Mock(), mock.Mock()
        event = self.glass.web.lastMouseDown.return_value
        event.clickCount.return_value = 1
        self.glass.message({"drag": True})
        self.glass.win.performWindowDragWithEvent_.assert_called_once_with(event)
        event.clickCount.return_value = 2
        for setting, called in ((None, "performZoom_"), ("Minimize", "performMiniaturize_"), ("None", None)):
            self.glass.win.reset_mock()
            with mock.patch.object(wg, "NSUserDefaults") as defaults:
                defaults.standardUserDefaults.return_value.stringForKey_.return_value = setting
                self.glass.message({"drag": True})
            self.assertEqual([c[0] for c in self.glass.win.method_calls], [called] if called else [])

    def test_an_older_macos_gets_the_blurred_sidebar(self):
        with mock.patch.object(wg.objc, "lookUpClass", side_effect=objc.nosuchclass_error("NSGlassEffectView")):
            view = wg.glass_view()
        self.assertIsInstance(view, NSVisualEffectView)
        wg.set_radius(view, 18)
        self.assertEqual(view.layer().cornerRadius(), 18)


if __name__ == "__main__":
    unittest.main()
