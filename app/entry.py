"""Entry point of Voice Agent.app: Contents/MacOS/Voice Agent runs this script inside its own process (launcher.c)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # voice_agent/ and menubar.py, copied beside this file

from voice_agent.bundle import main  # noqa: E402

main()
