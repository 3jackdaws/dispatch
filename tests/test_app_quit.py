"""How Dispatch.app quits, opens and closes its window (dispatch/bundle.py). AppKit's objects are made but nothing is shown,
and launchd and the running app are fakes."""
import os
import plistlib
import tempfile
import unittest
from unittest import mock

try:
    from AppKit import NSApplicationActivationPolicyAccessory
    from dispatch import bundle
except ImportError:  # no PyObjC
    bundle = None


@unittest.skipUnless(bundle, "PyObjC isn't installed")
class Quit(unittest.TestCase):
    def items(self):
        return {i.title(): i for top in bundle.main_menu().itemArray() for i in top.submenu().itemArray()}

    def test_the_app_menu_quits_with_cmd_q(self):
        app_menu = bundle.main_menu().itemArray()[0].submenu()
        quit_item = app_menu.itemArray()[-1]
        self.assertEqual((quit_item.title(), quit_item.action(), quit_item.keyEquivalent()), ("Quit Dispatch", "terminate:", "q"))
        self.assertEqual(self.items()["Close"].action(), "performClose:")
        self.assertEqual(self.items()["Minimize"].action(), "performMiniaturize:")
        self.assertEqual(self.items()["Paste"].keyEquivalent(), "v")

    def test_cmd_r_reloads_the_page(self):
        item = self.items()["Reload"]
        self.assertEqual((item.action(), item.keyEquivalent()), ("reloadWindow:", "r"))
        self.assertTrue(bundle.NSApp.instancesRespondToSelector_(item.action()))  # the app's delegate, asked when nothing nearer has it
        with mock.patch.object(bundle, "_window") as window:
            bundle.NSApp.alloc().init().reloadWindow_(None)
        window.reload.assert_called_once()

    def test_the_menu_bar_items_quit_is_the_same_one(self):
        with mock.patch.object(bundle.rumps, "quit_application") as terminate:
            bundle.AppMenu.quit_menu(mock.Mock(), None)
        terminate.assert_called_once()

    def test_the_children_are_stopped_on_the_way_out(self):
        with mock.patch.object(bundle, "_children") as children, mock.patch.object(bundle, "_window") as window:
            bundle.stop_children()
        window.win.orderOut_.assert_called_once()
        children.shutdown.assert_called_once()

    def test_closing_the_window_only_closes_it(self):
        app = mock.Mock()
        delegate = bundle._WindowDelegate.alloc().init()
        delegate.changed = lambda: None
        with mock.patch.object(bundle, "NSApplication") as ns, mock.patch.object(bundle, "_children") as children, \
                mock.patch.object(bundle.AppHelper, "callAfter"):
            ns.sharedApplication.return_value = app
            delegate.windowWillClose_(None)
        app.setActivationPolicy_.assert_called_once_with(NSApplicationActivationPolicyAccessory)
        app.terminate_.assert_not_called()
        children.shutdown.assert_not_called()


@unittest.skipUnless(bundle, "PyObjC isn't installed")
class Opened(unittest.TestCase):
    """A copy the user opened: never a second set of children, and launchd's whenever it can be."""

    def setUp(self):
        self.shows = []  # what the running app answers, one after another; the last goes on
        self.launchctl = []
        self.lock = mock.Mock()
        for name, value in (("_show_running", self.show), ("_claim_ui", lambda: self.lock), ("_ours", lambda: True),
                            ("_launchctl", lambda *a: self.launchctl.append(a) or self.loads)):
            p = mock.patch.object(bundle, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(bundle.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(setattr, bundle, "_lock", None)
        self.loads = True

    def show(self):
        return self.shows.pop(0) if len(self.shows) > 1 else self.shows[0]

    def test_a_running_app_shows_its_window(self):
        self.shows = [True]
        self.assertTrue(bundle._hand_over(mock.Mock()))
        self.assertEqual(self.launchctl, [])

    def test_no_running_app_is_started_by_launchd(self):
        self.shows = [False, False, True]
        self.assertTrue(bundle._hand_over(mock.Mock()))
        self.assertEqual(self.launchctl, [("kickstart", f"gui/{os.getuid()}/local.dispatch-ui")])
        self.lock.close.assert_called_once()  # or the one launchd starts would find it held

    def test_without_its_launch_agent_it_runs_itself(self):
        self.shows = [False]
        with mock.patch.object(bundle, "_ours", lambda: False):
            self.assertFalse(bundle._hand_over(mock.Mock()))
        self.assertIs(bundle._lock, self.lock)
        self.assertEqual(self.launchctl, [])

    def test_a_launchd_that_refuses_is_asked_a_few_times(self):
        self.shows, self.loads = [False], False
        self.assertFalse(bundle._hand_over(mock.Mock()))
        self.assertEqual(len(self.launchctl), 2 * (bundle.REFUSALS + 1))  # kickstart, then bootstrap

    def test_one_that_never_answers_is_not_doubled(self):
        self.shows, self.lock = [False], None  # its lock is held
        self.assertTrue(bundle._hand_over(mock.Mock(), wait=0.0))
        self.assertEqual(self.launchctl, [])

    def test_only_the_launch_agent_of_this_very_app(self):
        with tempfile.NamedTemporaryFile(suffix=".plist") as f:
            for program, ours in (("/bin/ls", True), ("/bin/cat", False), ("/nonexistent", False)):
                f.seek(0)
                f.truncate()
                f.write(plistlib.dumps({"ProgramArguments": [program]}))
                f.flush()
                self.assertEqual(self.real_ours(f.name), ours)
            self.assertFalse(self.real_ours("/nonexistent.plist"))

    @staticmethod
    def real_ours(plist, _ours=bundle._ours if bundle else None):
        return _ours(plist, "/bin/ls")


if __name__ == "__main__":
    unittest.main()
