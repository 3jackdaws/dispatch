"""The 3D printer and the server, read-only. The printer by ~/.local/bin/bambu-status, which only asks for its state and keeps its secrets in
~/.config/bambu. The server's figures from Prometheus, else over ssh; its containers over ssh, once a minute. Where they are is in the
settings file ("sources"), which the page can't change."""
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request

from .house import Kept

QUERIES = {
    "cpu": 'avg(1 - rate(node_cpu_seconds_total{{mode="idle"{node}}}[2m]))',
    "memory": 'max(1 - node_memory_MemAvailable_bytes{{x=""{node}}} / node_memory_MemTotal_bytes{{x=""{node}}})',
    "disk": 'max(1 - node_filesystem_avail_bytes{{mountpoint="/"{node}}} / node_filesystem_size_bytes{{mountpoint="/"{node}}})',
    "up": 'max(time() - node_boot_time_seconds{{x=""{node}}})',
}
SSH = ("nproc; cut -d' ' -f1 /proc/loadavg; awk '/MemTotal|MemAvailable/{print $2}' /proc/meminfo; "
       "df -P / | awk 'NR==2{print $3/($3+$4)}'; cut -d. -f1 /proc/uptime")
DOCKER = "docker ps -a --format '{{.Names}}|{{.State}}|{{.Status}}'"
PRINTING = {"RUNNING": "Printing", "PAUSE": "Paused", "PREPARE": "Getting ready", "FINISH": "Finished", "FAILED": "Failed", "IDLE": "Idle", "SLICING": "Slicing"}


def _ssh(host, command):
    if not re.fullmatch(r"[A-Za-z0-9_.@][A-Za-z0-9_.@-]*", host):
        raise ValueError("not a host name")
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host, command], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=15, check=True).stdout


class Sources:
    def __init__(self, settings):
        """settings(): the "sources" of the settings file, as it is now."""
        self.settings = settings
        self.printer = Kept(self._printer, 15, 3)
        self.server = Kept(self._server, 10, 3)
        self.containers = Kept(self._containers, 60, 0.5)

    def _printer(self):
        command = os.path.expanduser(str(self.settings().get("printer") or "~/.local/bin/bambu-status"))
        out = subprocess.run([command, "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=True)
        return json.loads(out.stdout)

    def _query(self, query):
        url = f"{self.settings()['prometheus'].rstrip('/')}/api/v1/query?" + urllib.parse.urlencode({"query": query})
        with urllib.request.urlopen(url, timeout=4) as r:
            return float(json.load(r)["data"]["result"][0]["value"][1])

    def _server(self):
        said = self.settings()
        if said.get("prometheus"):
            node = re.sub(r"[^\w.:-]", "", str(said.get("node") or ""))
            try:
                return {k: self._query(q.format(node=f',instance="{node}"' if node else "")) for k, q in QUERIES.items()}
            except (OSError, ValueError, LookupError):
                pass
        cores, load, total, free, disk, up = _ssh(str(said["ssh"]), SSH).split()
        return {"cpu": min(1.0, float(load) / int(cores)), "memory": 1 - int(free) / int(total), "disk": float(disk), "up": float(up)}

    def _containers(self):
        lines = [line.split("|", 2) for line in _ssh(str(self.settings()["ssh"]), DOCKER).splitlines()]
        return [{"name": n, "ok": state == "running" and "unhealthy" not in status, "status": status} for n, state, status in lines]
