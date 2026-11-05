"""The Pi itself as a sensor, on a fake /proc and /sys tree."""

import subprocess
from types import SimpleNamespace

import pytest

from growberry.hw import system as system_module
from growberry.hw.system import PiSystem

STAT = "cpu  {busy} 0 0 {idle} 0 0 0 0 0 0\ncpu0  1 2 3 4 5 6 7 8 0 0\nbtime 1792609724\n"
MEMINFO = "MemTotal:         1000000 kB\nMemFree:           100000 kB\nMemAvailable:      750000 kB\n"
WIRELESS = """Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE
 face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22
 wlan0: 0000   63.  -47.  -256        0      0      0      0      0        0
"""


def write(root, path, text):
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text)


@pytest.fixture
def root(tmp_path):
    write(tmp_path, "proc/stat", STAT.format(busy=100, idle=900))
    write(tmp_path, "proc/meminfo", MEMINFO)
    write(tmp_path, "proc/net/wireless", WIRELESS)
    write(tmp_path, "sys/class/thermal/thermal_zone0/temp", "45084\n")
    return tmp_path


@pytest.fixture
def tools(monkeypatch):
    """Answers of vcgencmd and nmcli, counting the calls; None: not installed."""
    answers = {"vcgencmd": "throttled=0x0\n", "nmcli": "no:Neighbours\nyes:HomeWiFi\n"}
    calls = {name: 0 for name in answers}

    def run(cmd, **kwargs):
        calls[cmd[0]] += 1
        if answers[cmd[0]] is None:
            raise FileNotFoundError(cmd[0])
        return SimpleNamespace(stdout=answers[cmd[0]])

    monkeypatch.setattr(system_module.subprocess, "run", run)
    return answers, calls


def test_read(root, tools):
    pi = PiSystem(root)
    values = pi.read()
    assert "cpu" not in values  # no time passed since the reference taken at start
    assert values["ram"] == 25.0
    assert 0 < values["disk"] < 100
    assert values["temperature"] == 45.1
    assert values["wifi"] == -47.0
    assert values["undervoltage"] == 0.0
    assert pi.booted == 1792609724
    assert pi.network == "HomeWiFi"


def test_cpu_since_the_last_reading(root, tools):
    pi = PiSystem(root)
    write(root, "proc/stat", STAT.format(busy=130, idle=970))  # 30 busy of 100
    assert pi.read()["cpu"] == 30.0  # since the reference taken at start
    write(root, "proc/stat", STAT.format(busy=160, idle=1040))
    assert pi.read()["cpu"] == 30.0
    assert "cpu" not in pi.read()  # no time passed


@pytest.mark.parametrize("throttled, now, seen", [
    ("0x0", 0.0, False),
    ("0x50005", 1.0, True),
    ("0x50000", 0.0, True),  # gone, but it happened since boot
])
def test_undervoltage(root, tools, throttled, now, seen):
    answers, _ = tools
    answers["vcgencmd"] = f"throttled={throttled}\n"
    pi = PiSystem(root)
    assert pi.read()["undervoltage"] == now
    assert pi.undervoltage_seen is seen


def test_missing_metrics_are_left_out(root, tools):
    answers, _ = tools
    answers["vcgencmd"] = None
    (root / "sys/class/thermal/thermal_zone0/temp").unlink()
    write(root, "proc/net/wireless", WIRELESS.rsplit("\n", 2)[0] + "\n")  # on the cable
    pi = PiSystem(root)
    assert set(pi.read()) == {"ram", "disk"}
    assert pi.network is None


def test_network_asked_now_and_then(root, tools, monkeypatch):
    answers, calls = tools
    clock = [1000.0]
    monkeypatch.setattr(system_module.time, "monotonic", lambda: clock[0])
    pi = PiSystem(root)
    pi.read()
    pi.read()
    assert calls["nmcli"] == 1
    answers["nmcli"] = "yes:Garden\\: extender\n"  # nmcli escapes colons
    clock[0] += system_module.NETWORK_EVERY
    pi.read()
    assert calls["nmcli"] == 2 and pi.network == "Garden: extender"


def test_network_asked_again_when_wifi_is_back(root, tools):
    _, calls = tools
    pi = PiSystem(root)
    pi.read()
    write(root, "proc/net/wireless", WIRELESS.rsplit("\n", 2)[0] + "\n")
    pi.read()
    assert pi.network is None
    write(root, "proc/net/wireless", WIRELESS)
    pi.read()
    assert calls["nmcli"] == 2 and pi.network == "HomeWiFi"


def test_network_without_networkmanager(root, tools):
    answers, _ = tools
    answers["nmcli"] = None
    pi = PiSystem(root)
    assert pi.read()["wifi"] == -47.0
    assert pi.network is None


def test_vcgencmd_failing(root, tools, monkeypatch):
    def run(cmd, **kwargs):
        raise subprocess.CalledProcessError(255, cmd)

    monkeypatch.setattr(system_module.subprocess, "run", run)
    assert "undervoltage" not in PiSystem(root).read()
