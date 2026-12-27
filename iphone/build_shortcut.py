#!/usr/bin/env python3
"""Build the iPhone Shortcut "Dispatch" (make shortcut) and sign it, for the notes viewer to serve at
/download/dispatch.shortcut (token-gated, as the APK is).

The Shortcut is three actions, for the Action button:

1. Record Audio: starts at once and finishes on a tap, as AAC (m4a);
2. Get Contents of URL: POSTs the recording, as the request body, to the notes site's /api/voice/shortcut, with the
   token in the header Authorization: Bearer (never in the URL);
3. Show Result: the agent's answer, as text (notes_viewer/shortcut.py).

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
from dispatch.notes_viewer import auth  # noqa: E402

SITE = os.environ.get("NOTES_VIEWER_PUBLIC", "https://notes.isogen.net")
ROUTE = "/api/voice/shortcut"
OUT = Path(os.path.expanduser("~/.config/dispatch/iphone/Dispatch.shortcut"))


def _text(s, attachments=None):
    """A Shortcuts text field: plain text, or with variables at the given ranges."""
    return {"Value": {"string": s, "attachmentsByRange": attachments or {}}, "WFSerializationType": "WFTextTokenString"}


def _output(uid, name):
    return {"Type": "ActionOutput", "OutputUUID": uid, "OutputName": name}


def workflow(site, token):
    """The Shortcut, as the plist the Shortcuts app reads (unsigned)."""
    rec, get = str(uuid.uuid4()).upper(), str(uuid.uuid4()).upper()
    headers = {"Value": {"WFDictionaryFieldValueItems": [
        {"WFItemType": 0, "WFKey": _text("Authorization"), "WFValue": _text(f"Bearer {token}")}]},
        "WFSerializationType": "WFDictionaryFieldValue"}
    actions = [
        {"WFWorkflowActionIdentifier": "is.workflow.actions.recordaudio",
         "WFWorkflowActionParameters": {"UUID": rec, "WFRecordingStart": "Immediately", "WFRecordingEnd": "On Tap",
                                        "WFRecordingCompression": "Normal"}},
        {"WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
         "WFWorkflowActionParameters": {
             "UUID": get, "WFURL": site.rstrip("/") + ROUTE, "WFHTTPMethod": "POST", "WFHTTPBodyType": "File",
             "WFRequestVariable": {"Value": _output(rec, "Recorded Audio"),
                                   "WFSerializationType": "WFTextTokenAttachment"},
             "ShowHeaders": True, "WFHTTPHeaders": headers}},
        {"WFWorkflowActionIdentifier": "is.workflow.actions.showresult",
         "WFWorkflowActionParameters": {"Text": _text("￼", {"{0, 1}": _output(get, "Contents of URL")})}},
    ]
    return {"WFWorkflowActions": actions, "WFWorkflowClientVersion": "2605.0.5", "WFWorkflowMinimumClientVersion": 900,
            "WFWorkflowMinimumClientVersionString": "900", "WFWorkflowHasShortcutInputVariables": False,
            "WFWorkflowIcon": {"WFWorkflowIconStartColor": 463140863, "WFWorkflowIconGlyphNumber": 59511},
            "WFWorkflowImportQuestions": [], "WFWorkflowInputContentItemClasses": [], "WFWorkflowOutputContentItemClasses": [],
            "WFWorkflowTypes": [], "WFQuickActionSurfaces": []}


def build(site, token, out):
    """Write the Shortcut, signed, to out (mode 600)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(out.parent, 0o700)
    with tempfile.TemporaryDirectory(prefix="dispatch-shortcut-") as d:
        src, signed = Path(d) / "Dispatch.shortcut", Path(d) / "signed.shortcut"
        src.write_bytes(plistlib.dumps(workflow(site, token), fmt=plistlib.FMT_BINARY))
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
    p.add_argument("--site", default=SITE, help=f"the notes site (default {SITE})")
    p.add_argument("--out", type=Path, default=OUT, help=f"the signed Shortcut (default {OUT})")
    args = p.parse_args()
    if not auth.TOKEN_PATH.is_file():
        sys.exit(f"no token at {auth.TOKEN_PATH}: start the notes viewer once (make notes-install)")
    build(args.site, auth.TOKEN_PATH.read_text().strip(), args.out)
    print(f"built {args.out} ({args.out.stat().st_size // 1024} KB), for {args.site.rstrip('/')}{ROUTE}")


if __name__ == "__main__":
    main()
