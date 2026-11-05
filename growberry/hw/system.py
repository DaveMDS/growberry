"""Health of the Pi itself, read like a sensor named "system".

From /proc and /sys, plus `vcgencmd get_throttled` for the undervoltage:
the firmware remembers it since boot, so a dip between two readings, e.g.
while a relay switches, is not missed. A metric that cannot be read is
left out of the reading. The Wi-Fi network name comes from NetworkManager.
"""

import os
import subprocess
import time
from pathlib import Path

UNDERVOLTAGE_NOW = 1 << 0  # get_throttled bits
UNDERVOLTAGE_SEEN = 1 << 16  # since boot
NETWORK_EVERY = 300  # seconds between asking the Wi-Fi network name


class PiSystem:
    name = "system"

    def __init__(self, root: Path = Path("/"), disk: str = "/"):
        self.root = root  # a fake tree in the tests
        self.disk = disk
        self._cpu: tuple[int, int] | None = None  # (busy, total) jiffies at the last reading
        self.undervoltage_seen = False  # since boot
        self.booted = self._booted()
        self.network: str | None = None  # Wi-Fi network name
        self._network_at: float | None = None
        try:
            self.cpu()  # a reference, so the first reading has the CPU use too
        except (OSError, ValueError, IndexError):
            pass

    def read(self) -> dict[str, float]:
        values = {}
        for metric, read in (("cpu", self.cpu), ("ram", self.ram), ("disk", self.disk_used),
                             ("temperature", self.temperature), ("wifi", self.wifi),
                             ("undervoltage", self.undervoltage)):
            try:
                value = read()
            except (OSError, ValueError, IndexError, subprocess.SubprocessError):
                continue
            if value is not None:
                values[metric] = round(value, 1)
        if "wifi" not in values:
            self.network, self._network_at = None, None
        elif self._network_at is None or time.monotonic() - self._network_at >= NETWORK_EVERY:
            self._network_at = time.monotonic()
            self.network = self._network()
        return values

    def _text(self, path: str) -> str:
        return (self.root / path).read_text()

    def _booted(self) -> float:
        try:
            return float(next(line.split()[1] for line in self._text("proc/stat").splitlines()
                              if line.startswith("btime ")))
        except (OSError, StopIteration):
            return time.time()

    def cpu(self) -> float | None:
        """% busy since the last reading (none if no time passed)."""
        fields = [int(v) for v in self._text("proc/stat").split("\n", 1)[0].split()[1:9]]
        idle = fields[3] + fields[4]  # idle, iowait
        busy, total = sum(fields) - idle, sum(fields)
        last, self._cpu = self._cpu, (busy, total)
        if last is None or total == last[1]:
            return None
        return 100 * (busy - last[0]) / (total - last[1])

    def ram(self) -> float:
        info = {line.split(":")[0]: int(line.split()[1]) for line in self._text("proc/meminfo").splitlines()}
        return 100 * (1 - info["MemAvailable"] / info["MemTotal"])

    def disk_used(self) -> float:
        st = os.statvfs(self.root / self.disk.lstrip("/"))
        used = st.f_blocks - st.f_bfree
        return 100 * used / (used + st.f_bavail)  # like df: of what users may fill

    def temperature(self) -> float:
        return int(self._text("sys/class/thermal/thermal_zone0/temp")) / 1000

    def wifi(self) -> float | None:
        """Signal level in dBm, none without Wi-Fi."""
        for line in self._text("proc/net/wireless").splitlines()[2:]:
            return float(line.split()[3].rstrip("."))
        return None

    def undervoltage(self) -> float:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True,
                             timeout=5, check=True).stdout
        bits = int(out.strip().split("=")[1], 16)  # throttled=0x50005
        self.undervoltage_seen = bool(bits & UNDERVOLTAGE_SEEN)
        return float(bool(bits & UNDERVOLTAGE_NOW))

    def _network(self) -> str | None:
        try:
            out = subprocess.run(["nmcli", "-t", "-f", "active,ssid", "dev", "wifi", "list", "--rescan", "no"],
                                 capture_output=True, text=True, timeout=5, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        for line in out.splitlines():
            if line.startswith("yes:"):
                return line[4:].replace("\\:", ":")  # nmcli escapes colons
        return None
