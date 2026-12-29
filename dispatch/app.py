"""Entry point: python -m dispatch, and the app's service (Dispatch --service). Logs to ~/Library/Logs/dispatch.log
(DISPATCH_LOG overrides); serves the API and UI on 127.0.0.1:8881."""
import os
import sys
import urllib.request

from . import __version__, log as logmod, memory, supervisor


def _answering(base):
    """Another copy of the service already serves this address."""
    try:
        with urllib.request.urlopen(base + "/health", timeout=1.5) as r:
            return r.status == 200
    except OSError:
        return False


def main():
    logmod.setup()
    supervisor.lifeline()  # stops with the app
    from .config import Config
    from .log import get
    log = get("app")
    host = os.environ.get("DISPATCH_HOST", "127.0.0.1")
    port = int(os.environ.get("DISPATCH_PORT", "8881"))
    base = f"http://{host}:{port}"
    if _answering(base):
        log.info("dispatch is already running on %s; this copy exits", base)
        return  # the app tries again, less and less often (supervisor.py)
    log.info("dispatch %s starting on %s (pid %d, python %s)", __version__, base, os.getpid(), sys.version.split()[0])
    try:
        import uvicorn
        from .service import Service
        from .web import create_app

        svc = Service(Config())
        svc.start_voice()
        svc.start_agents()
        memory.start_log()
        log.info("endpoints: %s", "; ".join(f"{e['name']} {e['input']} -> {e['output']}" + ("" if e["enabled"] else " (off)")
                                        for e in svc.config.get()["endpoints"]))
        from .service import permissions
        perms = permissions()
        log.info("permissions: microphone=%s accessibility=%s", perms["microphone"], perms["accessibility"])
        if perms["microphone"] is False:
            log.warning("microphone access is not granted to %s: voice input will hear silence", sys.executable)
        if perms["accessibility"] is False:
            log.warning("Accessibility is not granted to %s: typed dictation (the Input wake phrase) can't type", sys.executable)
        uvicorn.run(create_app(svc), host=host, port=port, log_level="warning", access_log=False,
                    timeout_graceful_shutdown=2)  # the HUD's and the pages' event streams never end by themselves
    except Exception:
        log.exception("service stopped")
        raise  # the app starts it again (supervisor.py)


if __name__ == "__main__":
    main()
