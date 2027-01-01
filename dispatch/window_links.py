"""The links of Dispatch.app's window (bundle.AppWindow). A web view by itself does nothing with a link that opens a new window or
downloads a file: it has no other window, and nowhere to put the file. So:

  - a link to another site, or one that asks for a window of its own (target=_blank), opens in the user's browser. Only a click
    does it: a page can't open one by itself (window.open in an HTML note, say), and only web and mail addresses count
  - a file the page can't show, or that is sent as a download, is saved where the user says (a save panel, at Downloads)

The page itself makes the links to its own pages ones that stay in the window (notes_viewer/static/agent-files.js, ownLink).
"""
import os
from urllib.parse import urlsplit

import objc
from AppKit import NSModalResponseOK, NSSavePanel, NSWorkspace
from Foundation import NSURL, NSFileManager, NSObject
from WebKit import (WKNavigationActionPolicyAllow, WKNavigationActionPolicyCancel, WKNavigationActionPolicyDownload,
                    WKNavigationResponsePolicyAllow, WKNavigationResponsePolicyDownload, WKNavigationTypeLinkActivated)

OUTSIDE = {"http", "https", "mailto"}
DOWNLOADS = os.path.expanduser("~/Downloads")


def origin(url):
    parts = urlsplit(url or "")
    return f"{parts.scheme}://{parts.netloc}".lower()


def opens_outside(url, home, new_window, clicked):
    """Whether a navigation to url goes to the browser. home: the window's own origin; new_window: it asks for one; clicked: a
    link was clicked."""
    return clicked and urlsplit(url or "").scheme.lower() in OUTSIDE and (new_window or origin(url) != home)


def is_download(shown, disposition):
    """Whether an answer is saved and not shown. shown: the web view can show its type; disposition: its Content-Disposition."""
    return not shown or (disposition or "").strip().lower().startswith("attachment")


def _header(response, name):
    return response.valueForHTTPHeaderField_(name) if response.respondsToSelector_(b"valueForHTTPHeaderField:") else None


class Links(NSObject):
    """What the window's navigation delegate (bundle._Navigation) asks about links, the web view's UI delegate (WKUIDelegate), and
    the delegate of its downloads (WKDownloadDelegate). Neither class names its protocols: PyObjC then takes the methods' types
    from the protocol, which don't say how to call the block an answer goes to, and answering ends the app."""

    def initWithHome_log_(self, url, log):
        self = objc.super(Links, self).init()
        self.home, self.log = origin(url), log
        self.saving = {}  # a download -> where it goes; it also keeps the download itself alive
        return self

    # ---- links

    @objc.python_method
    def open_outside(self, url):
        self.log.info("window: a link opens in the browser (%s)", origin(url.absoluteString()))
        NSWorkspace.sharedWorkspace().openURL_(url)

    @objc.python_method
    def policy(self, action):
        """The answer to webView:decidePolicyForNavigationAction: (WKNavigationActionPolicy...)."""
        if action.shouldPerformDownload():
            return WKNavigationActionPolicyDownload
        frame = action.targetFrame()  # None: a new window, which is asked for next (createWebView...)
        url = action.request().URL()
        if (frame is not None and frame.isMainFrame() and url is not None
                and opens_outside(url.absoluteString(), self.home, False, action.navigationType() == WKNavigationTypeLinkActivated)):
            self.open_outside(url)
            return WKNavigationActionPolicyCancel
        return WKNavigationActionPolicyAllow

    def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(self, web, config, action, features):
        url = action.request().URL()
        if url is not None and opens_outside(url.absoluteString(), self.home, True,
                                             action.navigationType() == WKNavigationTypeLinkActivated):
            self.open_outside(url)
        return None  # no window of ours

    # ---- downloads

    @objc.python_method
    def response_policy(self, navigation):
        """The answer to webView:decidePolicyForNavigationResponse: (WKNavigationResponsePolicy...)."""
        if is_download(navigation.canShowMIMEType(), _header(navigation.response(), "Content-Disposition")):
            return WKNavigationResponsePolicyDownload
        return WKNavigationResponsePolicyAllow

    @objc.python_method
    def follow(self, download):
        self.saving[download] = None
        download.setDelegate_(self)

    @objc.python_method
    def ask_where(self, name, then):
        """then(the file's place as the user picks it, or None). The rest of the app goes on meanwhile."""
        panel = NSSavePanel.savePanel()
        panel.setNameFieldStringValue_(name)
        panel.setDirectoryURL_(NSURL.fileURLWithPath_(DOWNLOADS))
        panel.beginWithCompletionHandler_(lambda answer: then(panel.URL() if answer == NSModalResponseOK else None))

    def download_decideDestinationUsingResponse_suggestedFilename_completionHandler_(self, download, response, name, done):
        def then(url):
            if url is None:
                self.saving.pop(download, None)
            else:
                self.saving[download] = url
                # the panel has asked about one of that name; WebKit doesn't write over it
                NSFileManager.defaultManager().removeItemAtURL_error_(url, None)
            done(url)
        self.ask_where(name, then)

    def downloadDidFinish_(self, download):
        url = self.saving.pop(download, None)
        self.log.info("window: a download is saved")
        if url is not None:
            NSWorkspace.sharedWorkspace().activateFileViewerSelectingURLs_([url])

    def download_didFailWithError_resumeData_(self, download, error, data):
        if self.saving.pop(download, None) is not None:  # not one the user called off
            self.log.warning("window: a download failed: %s", error.localizedDescription())
