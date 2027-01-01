"""Open a new terminal window running Claude Code in a directory (bindings like "claude:~/code/app", or
"claude:~/code/app [model=sonnet]" for an agent's: agent_list.settle).

The window is opened with AppleScript, so the first time macOS asks to let the app control the terminal.
"""
import json
import os
import plistlib
import shlex
import subprocess

from .. import claude_options

PREFIX = "claude:"
COMMAND = "claude"
# Terminals we can open a window in: bundle ID -> name.
TERMINALS = {"com.apple.Terminal": "Terminal", "com.googlecode.iterm2": "iTerm"}
FALLBACK = "com.apple.Terminal"
LAUNCH_SERVICES = "~/Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"


def is_launch(spec):
    return spec.strip().lower().startswith(PREFIX)


def in_home(path):
    """A directory as the user writes it: ~ expanded, relative to home ("notes" is ~/notes), home if blank.
    What is in brackets after it (claude_options.py) stays."""
    path, options = claude_options.split(path)
    return claude_options.join(os.path.join(os.path.expanduser("~"), os.path.expanduser(path.strip() or "~")), options)


def directory(spec):
    """The directory a launch binding opens in (see in_home)."""
    return claude_options.folder(in_home(spec.strip()[len(PREFIX):]))


def system_terminal(path=LAUNCH_SERVICES):
    """The terminal macOS opens shell scripts with (the user's default terminal), if we support it."""
    try:
        with open(os.path.expanduser(path), "rb") as f:
            handlers = plistlib.load(f).get("LSHandlers", [])
    except (OSError, ValueError, plistlib.InvalidFileException):
        return FALLBACK
    for h in handlers:
        if h.get("LSHandlerContentType") == "public.unix-executable" and h.get("LSHandlerRoleShell") in TERMINALS:
            return h["LSHandlerRoleShell"]
    return FALLBACK


def _quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def command_line(options):
    """The command that starts Claude Code with these options (claude_options.py)."""
    more = claude_options.settings(options)
    return shlex.join([COMMAND, *claude_options.args(options), *(["--settings", json.dumps(more)] if more else [])])


def applescript(terminal, path, options=None):
    """AppleScript that brings terminal to the front with a new window running Claude Code in path.
    A terminal that wasn't running opens its own first window, which is used instead of a second one."""
    command = _quote(f"cd {shlex.quote(path)} && {command_line(options or {})}")
    if terminal == "com.googlecode.iterm2":
        return f"""tell application id "{terminal}"
  if it is running then
    set w to (create window with default profile)
  else
    activate
    repeat 50 times
      if (count of windows) > 0 then exit repeat
      delay 0.1
    end repeat
    if (count of windows) = 0 then create window with default profile
    set w to current window
  end if
  tell current session of w to write text {command}
  activate
end tell"""
    return f"""tell application id "{terminal}"
  if it is running then
    do script {command}
  else
    do script {command} in window 1
  end if
  activate
end tell"""


def open_session(path, terminal, options=None):
    """Start opening the window; returns the osascript process (it exits once the window is up)."""
    return subprocess.Popen(["osascript", "-e", applescript(terminal, path, options)], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
