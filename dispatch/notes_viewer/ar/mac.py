"""The Mac this runs on, for its panel: a few figures and whether Dispatch answers. Read-only and cheap, and with nothing that names a
process, a file, a user or an address. Commands by their full path: the site has a short PATH."""
import ctypes
import json
import re
import subprocess
import time
import urllib.error
import urllib.request

from .. import summary

VOICE = "http://127.0.0.1:8881"
PRESSURE = {1: ("Normal", ""), 2: ("High", "warn"), 4: ("Critical", "bad")}
LOW = 0.05  # of the disk free


def run(*command):
    return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=True).stdout


def ticks():
    """(busy, all) processor ticks since the start."""
    lib = ctypes.CDLL(None)
    got, n = (ctypes.c_uint32 * 4)(), ctypes.c_uint32(4)
    if lib.host_statistics(lib.mach_host_self(), 3, got, ctypes.byref(n)):  # HOST_CPU_LOAD_INFO: user, system, idle, nice
        raise OSError("no processor figures")
    return got[0] + got[1] + got[3], sum(got)


def memory(vm, size):
    """The part of the memory in use, as Activity Monitor counts it (apps, wired and compressed), from vm_stat's text."""
    page = int(re.search(r"page size of (\d+)", vm)[1])
    n = {k: int(v) for k, v in re.findall(r'^"?([^":\n]+)"?:\s+(\d+)\.', vm, re.M)}
    return (n["Anonymous pages"] - n["Pages purgeable"] + n["Pages wired down"] + n["Pages occupied by compressor"]) * page / size


def ask(url):
    """(status, JSON) or None when nothing answers there."""
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None
    except (OSError, ValueError):
        return None


class Mac:
    def __init__(self):
        self.last = None

    def read(self):
        first = self.last or ticks()
        if self.last is None:
            time.sleep(0.3)
        self.last = now = ticks()
        lines = dict(line.split(": ", 1) for line in run("/usr/sbin/sysctl", "hw.memsize", "kern.memorystatus_vm_pressure_level", "kern.boottime").splitlines())
        disk = run("/bin/df", "-k", "/System/Volumes/Data").splitlines()[1].split()
        voice = ask(f"{VOICE}/health")
        return {"cpu": (now[0] - first[0]) / max(1, now[1] - first[1]), "memory": memory(run("/usr/bin/vm_stat"), int(lines["hw.memsize"])),
                "pressure": int(lines["kern.memorystatus_vm_pressure_level"]), "gpu": summary.gpu_percent(), "free": int(disk[3]) * 1024, "disk": int(disk[1]) * 1024,
                "up": time.time() - int(re.search(r"sec = (\d+)", lines["kern.boottime"])[1]), "voice": bool(voice and voice[0] == 200)}


def rows(m, ago):
    word, tone = PRESSURE.get(m["pressure"], ("Unknown", ""))
    out = [{"label": "CPU", "value": f"{m['cpu']:.0%}", "bar": m["cpu"]}]
    if m["gpu"] is not None:
        out.append({"label": "GPU", "value": f"{m['gpu']}%", "bar": m["gpu"] / 100})
    return out + [
        {"label": "Memory", "value": f"{m['memory']:.0%}", "bar": m["memory"], "tone": tone}, {"label": "Memory pressure", "value": word, "tone": tone},
        {"label": "Disk free", "value": f"{m['free'] / 1e9:.0f} GB of {m['disk'] / 1e9:.0f}", "tone": "bad" if m["free"] < LOW * m["disk"] else ""},
        {"label": "Up for", "value": ago(m["up"])},
        {"label": "Voice service", "value": "Running" if m["voice"] else "Not answering", "tone": "ok" if m["voice"] else "bad"},
        {"label": "Companion site", "value": "Running", "tone": "ok"}]  # it is what answers here
