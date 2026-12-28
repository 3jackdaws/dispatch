"""The service's memory: the limit on MLX's buffer cache, and a line in the log now and then with what is in use.
Canary-Qwen runs on PyTorch, not MLX: how its memory is kept from growing is in voice/transcriber.py."""
import ctypes
import os
import sys
import threading
import time

from .log import get

log = get("memory")

# MLX keeps freed GPU buffers for reuse, and its own limit is its memory limit (91 GB on a 96 GB Mac). Kokoro makes
# buffers of new sizes for each sentence length, so unlimited the cache took 74 GB within 45 sentences, with 0.3 GB in
# use. Measured, Kokoro and Parakeet are as fast with 1 GB as with 8 (only 0 slows Parakeet).
MLX_CACHE_LIMIT = 1 << 30


def limit_mlx_cache():
    """Limit MLX's buffer cache to MLX_CACHE_LIMIT. The limit is the whole process's, so whichever model loads first sets
    it for all of them; each one's loader calls this before its first use of MLX."""
    import mlx.core as mx
    mx.set_cache_limit(MLX_CACHE_LIMIT)


# -- the memory log

LOG_EVERY_SEC = 600
WARN_GB = 20.0  # with every model loaded the service settles at about 10 to 13 GB
GB = 1 << 30


class _Usage(ctypes.Structure):
    """rusage_info_v0 (sys/resource.h)."""
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(name, ctypes.c_uint64) for name in (
        "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins", "wired_size", "resident_size",
        "phys_footprint", "proc_start_abstime", "proc_exit_abstime")]


def footprint():
    """This process's physical footprint in bytes, as `footprint` and Activity Monitor show it: it counts GPU and
    swapped-out memory, which the resident size (ps) leaves out. None if macOS doesn't say."""
    usage = _Usage()
    try:
        failed = ctypes.CDLL("/usr/lib/libSystem.dylib").proc_pid_rusage(os.getpid(), 0, ctypes.byref(usage))
    except (OSError, AttributeError):
        return None
    return None if failed else usage.phys_footprint


def usage():
    """{name: bytes}: the footprint, MLX's memory in use and its cache, and what Metal holds for PyTorch. The GPU ones
    only once their library is loaded: this never loads one."""
    out = {"footprint": footprint()}
    mx, torch = sys.modules.get("mlx.core"), sys.modules.get("torch")
    if mx is not None:
        out["MLX active"], out["MLX cache"] = mx.get_active_memory(), mx.get_cache_memory()
    if torch is not None and torch.backends.mps.is_available():
        out["PyTorch GPU"] = torch.mps.driver_allocated_memory()
    return {k: v for k, v in out.items() if v is not None}


def log_usage():
    """One line in the log with the memory in use, a warning when the footprint is over WARN_GB."""
    now = usage()
    line = "memory: " + ", ".join(f"{k} {v / GB:.1f} GB" for k, v in now.items())
    if now.get("footprint", 0) > WARN_GB * GB:
        log.warning("%s (over %.0f GB: it may be leaking; a restart frees it)", line, WARN_GB)
    else:
        log.info("%s", line)


def _log_loop():
    while True:
        time.sleep(LOG_EVERY_SEC)
        try:
            log_usage()
        except Exception:  # noqa: BLE001 -- only a log line; try again next time
            log.exception("reading the memory in use")


def start_log():
    """Log the memory in use every LOG_EVERY_SEC, on a thread of its own. It only reports: nothing is restarted."""
    threading.Thread(target=_log_loop, name="memory-log", daemon=True).start()
