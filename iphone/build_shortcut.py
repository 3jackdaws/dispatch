#!/usr/bin/env python3
"""Build the iPhone Shortcut "Dispatch" (make shortcut) and sign it, for the notes viewer to serve at
/download/dispatch.shortcut (token-gated, as the APK is).

The Shortcut, for the Action button:

1. Record Audio: starts at once and finishes on a tap, as AAC (m4a);
2. Get Contents of URL: POSTs the recording, as the request body, to the notes site's /api/voice/shortcut?wait=0, with
   the token in the header Authorization: Bearer (never in the URL). It answers once the prompt is sent;
3. Show Notification: what was sent (or why not);
4. URL and Open URLs: the notes site's Agent page (#/agent) in Safari, where the reply comes in. Safari signs in with
   its own cookie, so the notes site link has to have been opened in Safari once (a home-screen web app keeps its own
   cookies, and iOS can't open one by URL).

With --show-result it waits for the reply instead and shows it as text (Show Result), opening nothing.

The token is written into the Shortcut, so the signed file is a secret like the token file: it's kept in
~/.config/dispatch/iphone/ (outside the repo, mode 600), never committed, and served only behind the token. Signing
(`shortcuts sign --mode anyone`, which needs this Mac's iCloud account) makes a file any iPhone can import.
"""
import argparse
import os
import plistlib
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dispatch import notes_site  # noqa: E402
from dispatch.notes_viewer import auth  # noqa: E402

ROUTE = "/api/voice/shortcut"
AGENT_PAGE = "/#/agent"
OUT = Path(os.path.expanduser("~/.config/dispatch/iphone/Dispatch.shortcut"))


def _text(s, attachments=None):
    """A Shortcuts text field: plain text, or with variables at the given ranges."""
    return {"Value": {"string": s, "attachmentsByRange": attachments or {}}, "WFSerializationType": "WFTextTokenString"}


def _output(uid, name):
    return {"Type": "ActionOutput", "OutputUUID": uid, "OutputName": name}


def workflow(site, token, show_result=False):
    """The Shortcut, as the plist the Shortcuts app reads (unsigned): it opens the Agent page, or with show_result
    waits for the reply and shows it."""
    rec, get, url = (str(uuid.uuid4()).upper() for _ in range(3))
    site = site.rstrip("/")
    reply = _text("\ufffc", {"{0, 1}": _output(get, "Contents of URL")})  # the request's answer, as a variable
    headers = {"Value": {"WFDictionaryFieldValueItems": [
        {"WFItemType": 0, "WFKey": _text("Authorization"), "WFValue": _text(f"Bearer {token}")}]},
        "WFSerializationType": "WFDictionaryFieldValue"}
    actions = [
        {"WFWorkflowActionIdentifier": "is.workflow.actions.recordaudio",
         "WFWorkflowActionParameters": {"UUID": rec, "WFRecordingStart": "Immediately", "WFRecordingEnd": "On Tap",
                                        "WFRecordingCompression": "Normal"}},
        {"WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
         "WFWorkflowActionParameters": {
             "UUID": get, "WFURL": site + ROUTE + ("" if show_result else "?wait=0"), "WFHTTPMethod": "POST",
             "WFHTTPBodyType": "File",
             "WFRequestVariable": {"Value": _output(rec, "Recorded Audio"),
                                   "WFSerializationType": "WFTextTokenAttachment"},
             "ShowHeaders": True, "WFHTTPHeaders": headers}},
    ]
    if show_result:
        actions.append({"WFWorkflowActionIdentifier": "is.workflow.actions.showresult",
                        "WFWorkflowActionParameters": {"Text": reply}})
    else:
        actions += [
            {"WFWorkflowActionIdentifier": "is.workflow.actions.notification",
             "WFWorkflowActionParameters": {"WFNotificationActionTitle": _text("Dispatch"),
                                            "WFNotificationActionBody": reply, "WFNotificationActionSound": False}},
            {"WFWorkflowActionIdentifier": "is.workflow.actions.url",
             "WFWorkflowActionParameters": {"UUID": url, "WFURLActionURL": site + AGENT_PAGE}},
            {"WFWorkflowActionIdentifier": "is.workflow.actions.openurl",
             "WFWorkflowActionParameters": {"WFInput": {"Value": _output(url, "URL"),
                                                        "WFSerializationType": "WFTextTokenAttachment"}}},
        ]
    return {"WFWorkflowActions": actions, "WFWorkflowClientVersion": "2605.0.5", "WFWorkflowMinimumClientVersion": 900,
            "WFWorkflowMinimumClientVersionString": "900", "WFWorkflowHasShortcutInputVariables": False,
            "WFWorkflowIcon": {"WFWorkflowIconStartColor": 463140863, "WFWorkflowIconGlyphNumber": 59511},
            "WFWorkflowImportQuestions": [], "WFWorkflowInputContentItemClasses": [], "WFWorkflowOutputContentItemClasses": [],
            "WFWorkflowTypes": [], "WFQuickActionSurfaces": []}


def build(site, token, out, show_result=False):
    """Write the Shortcut, signed, to out (mode 600)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(out.parent, 0o700)
    with tempfile.TemporaryDirectory(prefix="dispatch-shortcut-") as d:
        src, signed = Path(d) / "Dispatch.shortcut", Path(d) / "signed.shortcut"
        src.write_bytes(plistlib.dumps(workflow(site, token, show_result), fmt=plistlib.FMT_BINARY))
        # it prints "Unrecognized attribute string flag" lines on success; the exit status and the file are what count
        r = subprocess.run(["shortcuts", "sign", "--mode", "anyone", "--input", str(src), "--output", str(signed)],
                           capture_output=True, text=True)
        if r.returncode or not signed.is_file() or signed.read_bytes()[:4] != b"AEA1":
            sys.exit(f"shortcuts sign failed ({r.returncode}): {r.stderr.strip()[-500:]}")
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(signed.read_bytes())
    os.chmod(out, 0o600)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--site", help="the notes site (default: the address in Dispatch's settings)")
    p.add_argument("--out", type=Path, default=OUT, help=f"the signed Shortcut (default {OUT})")
    p.add_argument("--show-result", action="store_true",
                   help="wait for the reply and show it as text, instead of opening the Agent page")
    args = p.parse_args()
    try:
        site = notes_site.clean_site(args.site) or notes_site.site()
    except ValueError as e:
        sys.exit(str(e))
    if not site:
        sys.exit(notes_site.UNSET + ", or give it with --site")
    if not auth.TOKEN_PATH.is_file():
        sys.exit(f"no token at {auth.TOKEN_PATH}: start the notes viewer once (make notes-install)")
    build(site, auth.TOKEN_PATH.read_text().strip(), args.out, args.show_result)
    print(f"built {args.out} ({args.out.stat().st_size // 1024} KB), for {site}{ROUTE}")


if __name__ == "__main__":
    main()
