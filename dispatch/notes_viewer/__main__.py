"""Run the notes viewer: python -m dispatch.notes_viewer [--host 0.0.0.0] [--port 8890]."""
import argparse
import logging
import os

from . import auth, files, push, server

log = logging.getLogger("notes_viewer")


def main():
    parser = argparse.ArgumentParser(description="Read-only notes viewer for the phone.")
    parser.add_argument("--host", default=os.environ.get("NOTES_VIEWER_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("NOTES_VIEWER_PORT", "8890")))
    args = parser.parse_args()

    server.setup_logging()
    token = auth.load_or_create()
    cert = os.environ.get("DISPATCH_NOTES_TLS_CERT")
    key = os.environ.get("DISPATCH_NOTES_TLS_KEY")
    httpd = server.build(args.host, args.port, token, cert, key)
    scheme = "https" if httpd.tls else "http"
    log.info("serving %s on %s://%s:%d", files.NOTES_ROOT, scheme, args.host, args.port)
    if not files.NOTES_ROOT.is_dir():
        log.error("%s", files.MISSING)
    push.Watcher(push.shared).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
