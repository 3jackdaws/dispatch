"""Installs LaunchAgents: python launchd/install.py local.dispatch ... (the Makefile's install targets).

The plists here are templates, since launchd wants full paths: @HOME@ is the home folder, @CHECKOUT@ the folder this repo is
in. Each is filled in, checked with plutil and written to ~/Library/LaunchAgents; loading it is the Makefile's. All are
checked before any is written. Stdlib only."""
import os
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent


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


if __name__ == "__main__":
    install(sys.argv[1:], Path.home(), HERE.parent)
