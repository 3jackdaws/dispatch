"""The links of Dispatch.app's window (dispatch/window_links.py): what opens in the browser, what is saved, and that the web view's
questions can be answered at all. No window opens and nothing is downloaded.

Run with `make test`.
"""
import logging
import unittest
from unittest import mock

try:
    from dispatch import bundle, window_links as wl
except ImportError:  # no PyObjC: the window isn't tested
    wl = None

HOME = "http://127.0.0.1:8890"


@unittest.skipUnless(wl, "PyObjC isn't installed")
class WindowLinks(unittest.TestCase):
    def test_what_opens_in_the_browser(self):
        for url, new_window, clicked, want in (
                ("https://example.com/a", True, True, True), ("https://example.com/a", False, True, True),
                ("mailto:a@example.com", False, True, True), (f"{HOME}/n/pass/a.html", True, True, True),
                (f"{HOME}/#/agent", False, True, False),  # the app's own page stays
                ("https://example.com/a", True, False, False),  # nobody clicked
                ("file:///etc/hosts", True, True, False), ("javascript:alert(1)", True, True, False), ("x-app://do", True, True, False), ("", True, True, False)):
            with self.subTest(url=url, new_window=new_window, clicked=clicked):
                self.assertEqual(wl.opens_outside(url, HOME, new_window, clicked), want)

    def test_what_is_saved(self):
        for shown, disposition, want in ((True, None, False), (True, "inline; filename=a.png", False), (True, "attachment; filename=a.png", True),
                                         (True, "Attachment", True), (False, None, True)):
            self.assertEqual(wl.is_download(shown, disposition), want)

    def test_a_new_window_opens_the_browser_and_none_here(self):
        links = wl.Links.alloc().initWithHome_log_(HOME + "/?token=x", logging.getLogger("test"))
        action = mock.Mock()
        action.navigationType.return_value = wl.WKNavigationTypeLinkActivated
        action.request().URL().absoluteString.return_value = "https://example.com/a?key=1"
        with mock.patch.object(wl, "NSWorkspace") as workspace, self.assertLogs("test") as logs:
            self.assertIsNone(links.webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(None, None, action, None))
            workspace.sharedWorkspace().openURL_.assert_called_once()
        self.assertNotIn("key", "".join(logs.output))

    def test_the_answers_blocks_can_be_called(self):
        """Without their signature PyObjC raises on the call, inside WebKit, which ends the app."""
        for cls, method, at in ((bundle._Navigation, "webView_decidePolicyForNavigationAction_decisionHandler_", 4),
                                (bundle._Navigation, "webView_decidePolicyForNavigationResponse_decisionHandler_", 4),
                                (wl.Links, "download_decideDestinationUsingResponse_suggestedFilename_completionHandler_", 5)):
            self.assertIn("callable", getattr(cls, method).__metadata__()["arguments"][at], method)


if __name__ == "__main__":
    unittest.main()
