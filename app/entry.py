"""Entry point of Dispatch.app: Contents/MacOS/Dispatch runs this script inside its own process (launcher.c)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # dispatch/ and menubar.py, copied beside this file

from dispatch.bundle import main  # noqa: E402

main()
