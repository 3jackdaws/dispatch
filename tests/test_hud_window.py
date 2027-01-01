"""The HUD stays away while Dispatch's window is open and not minimized (menubar.Hud, bundle.AppWindow). The panel and
the window are fakes, so nothing is shown."""
import logging
import unittest
from unittest import mock

try:
    import menubar
    from dispatch import bundle
except ImportError:  # no PyObjC
    menubar = None


class Panel:
    def __init__(self):
        self.up = False

    def isVisible(self):
        return self.up

    def orderOut_(self, sender):
        self.up = False

    def setIgnoresMouseEvents_(self, yes):
        pass


@unittest.skipUnless(menubar, "PyObjC isn't installed")
class HudGate(unittest.TestCase):
    def setUp(self):
        self.open = False  # Dispatch's window
        self.now = 100.0
        mock.patch.object(menubar.rumps, "Timer").start()
        mock.patch.object(menubar.time, "monotonic", lambda: self.now).start()
        self.addCleanup(mock.patch.stopall)
        hud = self.hud = menubar.Hud.__new__(menubar.Hud)  # without its AppKit panel and web view
        hud.covered = lambda: self.open
        hud.wanted, hud.loaded, hud.linger_timer = None, True, None
        hud.panel, hud.tracker, hud.web = Panel(), mock.Mock(), mock.Mock()
        self.placed = []

        def put_up(height, done):
            self.placed.append((height, done))
            hud.panel.up = True
        hud.put_up = put_up

    def window(self, is_open):
        self.open = is_open
        self.hud.update()

    def test_shows_with_no_window(self):
        self.hud.message(True, 120, None, 40)
        self.assertTrue(self.hud.panel.up)
        self.hud.message(False, 0)
        self.assertFalse(self.hud.panel.up)

    def test_stays_away_while_the_window_is_open(self):
        self.open = True
        self.hud.message(True, 120)
        self.hud.message(True, 160)
        self.assertEqual(self.placed, [])

    def test_opening_the_window_hides_it_and_minimizing_brings_it_back_as_it_is_now(self):
        self.hud.message(True, 120, None, 40)
        self.window(True)
        self.assertFalse(self.hud.panel.up)
        self.hud.message(True, 300, None, 64)
        self.assertFalse(self.hud.panel.up)
        self.window(False)
        self.assertTrue(self.hud.panel.up)
        self.assertEqual(self.placed[-1], (300, 64))

    def test_nothing_comes_up_if_the_page_is_done(self):
        self.window(False)
        self.open = True
        self.hud.message(True, 120)
        self.hud.message(False, 0)
        self.window(False)
        self.assertEqual(self.placed, [])

    def test_the_linger_time_runs_while_the_window_is_open(self):
        self.open = True
        self.hud.message(True, 120, 5000)
        self.hud.linger_done(None)
        self.assertIsNotNone(self.hud.wanted)
        self.now += 6
        self.hud.linger_done(None)
        self.hud.web.evaluateJavaScript_completionHandler_.assert_called_once_with("dismiss()", None)
        self.window(False)
        self.assertEqual(self.placed, [])

    def test_nothing_comes_up_after_the_service_went_down(self):
        self.open = True
        self.hud.message(True, 120)
        self.hud.lost()
        self.window(False)
        self.assertEqual(self.placed, [])


@unittest.skipUnless(menubar, "PyObjC isn't installed")
class Window(unittest.TestCase):
    def setUp(self):
        self.window = bundle.AppWindow(logging.getLogger("test"))

    def test_open(self):
        self.assertFalse(self.window.is_open())  # never opened
        for visible, minimized, is_open in ((True, False, True), (False, True, False), (False, False, False)):
            self.window.win = mock.Mock(**{"isVisible.return_value": visible, "isMiniaturized.return_value": minimized})
            self.assertEqual(self.window.is_open(), is_open)

    def test_reload_keeps_the_page_and_loads_one_that_never_came(self):
        self.window.reload()  # never opened: nothing to do
        self.window.web = mock.Mock()
        self.window.reload()
        self.window.web.reload.assert_called_once()
        self.window.web.loadRequest_.assert_not_called()
        self.window.web = mock.Mock(**{"URL.return_value": None})
        with mock.patch.object(bundle, "notes_url", return_value="http://127.0.0.1:1/"):
            self.window.reload()
        self.window.web.reload.assert_not_called()
        self.window.web.loadRequest_.assert_called_once()

    def test_the_menu_asks_the_window(self):
        menu = bundle.AppMenu.__new__(bundle.AppMenu)
        self.window.win = mock.Mock(**{"isVisible.return_value": True, "isMiniaturized.return_value": False})
        with mock.patch.object(bundle, "_window", self.window):
            self.assertTrue(menu.window_open())

    def test_each_change_is_told_and_a_close_only_once_closed(self):
        changed = mock.Mock()
        delegate = bundle._WindowDelegate.alloc().init()
        delegate.changed = changed
        for told in (delegate.windowDidMiniaturize_, delegate.windowDidDeminiaturize_, delegate.appHidden_):
            told(None)
        self.assertEqual(changed.call_count, 3)
        with mock.patch.object(bundle, "NSApplication"), mock.patch.object(bundle.AppHelper, "callAfter") as after:
            delegate.windowWillClose_(None)
        self.assertEqual(changed.call_count, 3)
        after.assert_called_once_with(changed)


if __name__ == "__main__":
    unittest.main()
