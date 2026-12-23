"""Entry point: python -m voice_agent, and the app's service (Voice Agent --service). Logs to ~/Library/Logs/voice-agent.log
(VOICE_AGENT_LOG overrides); serves the API and UI on 127.0.0.1:8881."""
import os
import sys
import time
import urllib.request

from . import __version__, log as logmod


def _answering(base):
    """Another copy of the service already serves this address."""
    try:
        with urllib.request.urlopen(base + "/health", timeout=1.5) as r:
            return r.status == 200
    except OSError:
        return False


def main():
    logmod.setup()
    from .config import Config
    from .log import get
    log = get("app")
    host = os.environ.get("VOICE_AGENT_HOST", "127.0.0.1")
    port = int(os.environ.get("VOICE_AGENT_PORT", "8881"))
    base = f"http://{host}:{port}"
    if _answering(base):
        log.info("voice-agent is already running on %s; this copy exits", base)
        return  # a clean exit: launchd doesn't start a job again after one
    log.info("voice-agent %s starting on %s (pid %d, python %s)", __version__, base, os.getpid(), sys.version.split()[0])
    try:
        import uvicorn
        from .service import Service
        from .web import create_app

        svc = Service(Config())
        svc.start_voice()
        svc.start_agents()
        log.info("endpoints: %s", "; ".join(f"{e['name']} {e['input']} -> {e['output']}" + ("" if e["enabled"] else " (off)")
                                        for e in svc.config.get()["endpoints"]))
        from .service import permissions
        perms = permissions()
        log.info("permissions: microphone=%s accessibility=%s", perms["microphone"], perms["accessibility"])
        if perms["microphone"] is False:
            log.warning("microphone access is not granted to %s: voice input will hear silence", sys.executable)
        if perms["accessibility"] is False:
            log.warning("Accessibility is not granted to %s: typed dictation (the Input wake phrase) can't type", sys.executable)
        uvicorn.run(create_app(svc), host=host, port=port, log_level="warning", access_log=False)
    except Exception:
        log.exception("service stopped")
        time.sleep(2)  # launchd restarts us (KeepAlive); don't spin
        raise


if __name__ == "__main__":
    main()
