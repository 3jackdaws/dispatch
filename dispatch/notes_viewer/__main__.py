"""Run the companion site: python -m dispatch.notes_viewer [--host 0.0.0.0] [--port 8890].

With the companion site switched off (places.site_on) it listens on this Mac only."""
import argparse
import logging
import os

from .. import places, supervisor
from . import agent_files, auth, files, push, server
from .ar import guest

log = logging.getLogger("notes_viewer")


def main():
    parser = argparse.ArgumentParser(description="Dispatch's companion site: its pages, for the phone and for the window on the Mac.")
    parser.add_argument("--host", default=os.environ.get("NOTES_VIEWER_HOST") or
                        ("0.0.0.0" if places.site_on() else "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("NOTES_VIEWER_PORT", "8890")))
    args = parser.parse_args()

    server.setup_logging()
    supervisor.lifeline()  # stops with the app
    token = auth.load_or_create()
    cert = os.environ.get("DISPATCH_NOTES_TLS_CERT")
    key = os.environ.get("DISPATCH_NOTES_TLS_KEY")
    httpd = server.build(args.host, args.port, token, cert, key)
    scheme = "https" if httpd.tls else "http"
    log.info("serving %s on %s://%s:%d", files.NOTES_ROOT, scheme, args.host, args.port)
    if not places.site_on():
        log.info("the companion site is switched off: only this Mac is answered")
    if not files.NOTES_ROOT.is_dir():
        log.error("%s", files.MISSING)
    push.Watcher(push.shared).start()
    agent_files.warm()
    guest.setup_log()
    guest.shared.start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
