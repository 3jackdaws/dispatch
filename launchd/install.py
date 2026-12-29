"""Installs the LaunchAgent: python launchd/install.py local.dispatch-ui (make app). With --retire, it puts away the plists of
the LaunchAgents there were before the app ran everything, so they don't start at the next login.

The plists here are templates, since launchd wants full paths: @HOME@ is the home folder, @CHECKOUT@ the folder this repo is
in. Each is filled in, checked with plutil and written to ~/Library/LaunchAgents; loading it is the Makefile's. All are
checked before any is written. Stdlib only."""
import os
import plistlib
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
RETIRED = ("local.dispatch", "local.dispatch-notes", "local.dispatch-watchdog")  # children of the app now
USUAL_ENV = {"PYTHONUNBUFFERED", "PATH"}


def render(label, home, checkout):
    text = (HERE / f"{label}.plist").read_text(encoding="utf-8")
    return text.replace("@HOME@", escape(str(home))).replace("@CHECKOUT@", escape(str(checkout)))


def install(labels, home, checkout):
    agents = Path(home) / "Library/LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    made = []
    try:
        for label in labels:
            made.append((agents / f".{label}.new", agents / f"{label}.plist"))
            made[-1][0].write_text(render(label, home, checkout), encoding="utf-8")
            subprocess.run(["plutil", "-lint", "-s", str(made[-1][0])], check=True)
        for new, plist in made:
            os.replace(new, plist)
    finally:
        for new, _ in made:
            new.unlink(missing_ok=True)


def retire(home):
    """Move the plists of the former LaunchAgents to ~/.config/dispatch/old-launchagents. Returns what to tell."""
    said, kept = [], Path(home) / ".config/dispatch/old-launchagents"
    for label in RETIRED:
        plist = Path(home) / f"Library/LaunchAgents/{label}.plist"
        if not plist.exists():
            continue
        try:
            own = set(plistlib.loads(plist.read_bytes()).get("EnvironmentVariables", {})) - USUAL_ENV
        except (ValueError, plistlib.InvalidFileException):
            own = set()
        kept.mkdir(parents=True, exist_ok=True)
        os.replace(plist, kept / plist.name)
        said.append(f"moved {plist.name} to {kept}")
        if own:
            said.append(f"  it set {', '.join(sorted(own))}: set that in launchd/local.dispatch-ui.plist, and make app again")
    return said


if __name__ == "__main__":
    if sys.argv[1:] == ["--retire"]:
        for line in retire(Path.home()):
            print(line)
    else:
        install(sys.argv[1:], Path.home(), HERE.parent)
