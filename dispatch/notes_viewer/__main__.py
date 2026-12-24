"""Run the notes viewer: python -m dispatch.notes_viewer [--host 0.0.0.0] [--port 8890]."""
import argparse
import logging
import os

from . import auth, server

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
    log.info("serving %s on %s://%s:%d (root %s)", files_root(), scheme, args.host, args.port, files_root())
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def files_root():
    from . import files
    return files.NOTES_ROOT


if __name__ == "__main__":
    main()
