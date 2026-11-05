"""Fan: the PWM driver on a fake sysfs tree, the fake fan, the speed control."""

import sys
import types

import pytest

from growberry.fan import Fan
from growberry.hw.fake import FakeFan
from growberry.live import Live

# gpiozero is only installed on the Pi; the driver gets FakeTach anyway
sys.modules.setdefault("gpiozero", types.SimpleNamespace(DigitalInputDevice=None))
from growberry.hw import fan as fan_module  # noqa: E402
from growberry.hw.fan import PERIOD_NS, PwmFan  # noqa: E402


class FakeTach:
    def __init__(self, pin, pull_up):
        self.pin, self.pull_up = pin, pull_up
        self.when_activated = None
        self.closed = False

    def close(self):
        self.closed = True


def export(chip):
    """What the kernel does on export: a channel, disabled."""
    pwm = chip / "pwm0"
    pwm.mkdir()
    for attr in ("period", "duty_cycle", "enable"):
        (pwm / attr).write_text("0\n")


@pytest.fixture
def sysfs(tmp_path, monkeypatch):
    monkeypatch.setattr(fan_module, "DigitalInputDevice", FakeTach)
    chip = tmp_path / "pwmchip0"
    chip.mkdir()
    (chip / "export").write_text("")
    return tmp_path


def attr(sysfs, name):
    return int((sysfs / "pwmchip0" / "pwm0" / name).read_text())


def test_starts_stopped_at_25_khz(sysfs):
    export(sysfs / "pwmchip0")
    fan = PwmFan("fan", 0, 24, sysfs=sysfs)
    assert attr(sysfs, "period") == PERIOD_NS == 40_000
    assert attr(sysfs, "duty_cycle") == PERIOD_NS  # inverted: GPIO always high, fan input low
    assert attr(sysfs, "enable") == 1
    assert fan.speed == 0
    assert (fan._tach.pin, fan._tach.pull_up) == (24, True)


def test_exports_the_channel_and_waits_for_udev(sysfs, monkeypatch):
    chip = sysfs / "pwmchip0"
    monkeypatch.setattr(fan_module.time, "sleep", lambda _: export(chip))
    PwmFan("fan", 0, 24, sysfs=sysfs)
    assert (chip / "export").read_text() == "0\n"
    assert attr(sysfs, "period") == PERIOD_NS


def test_no_pwm_overlay(tmp_path):
    with pytest.raises(OSError, match="dtoverlay=pwm"):
        PwmFan("fan", 0, 24, sysfs=tmp_path)


@pytest.mark.parametrize("inverted, duty", [(True, 28_000), (False, 12_000)])
def test_speed(sysfs, inverted, duty):
    export(sysfs / "pwmchip0")
    fan = PwmFan("fan", 0, 24, inverted=inverted, sysfs=sysfs)
    fan.set_speed(30)
    assert attr(sysfs, "duty_cycle") == duty
    assert fan.speed == 30


def test_rpm_from_the_pulses_since_the_last_read(sysfs, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(fan_module.time, "monotonic", lambda: clock[0])
    export(sysfs / "pwmchip0")
    fan = PwmFan("fan", 0, 24, sysfs=sysfs)
    fan.set_speed(50)
    for _ in range(30):
        fan._tach.when_activated()
    clock[0] = 102.0
    assert fan.read() == {"speed": 50.0, "rpm": 450.0}  # 30 pulses in 2 s, 2 per turn
    clock[0] = 104.0
    assert fan.read() == {"speed": 50.0, "rpm": 0.0}


def test_close_stops_the_fan_and_keeps_the_pwm(sysfs):
    export(sysfs / "pwmchip0")
    fan = PwmFan("fan", 0, 24, sysfs=sysfs)
    fan.set_speed(80)
    fan.close()
    assert attr(sysfs, "duty_cycle") == PERIOD_NS  # stopped
    assert attr(sysfs, "enable") == 1  # disabled, it would idle low: full speed
    assert fan._tach.closed


def test_fake_fan_like_the_bench():
    fan = FakeFan("fan")
    assert fan.read() == {"speed": 0.0, "rpm": 0.0}
    fan.set_speed(5)
    assert fan.read()["rpm"] == 0.0  # stops below 10%
    fan.set_speed(100)
    assert fan.read()["rpm"] == pytest.approx(1770, rel=0.05)


class RecordingLive(Live):
    def __init__(self):
        super().__init__()
        self.updates = []

    def update(self, **changes):
        self.updates.append(changes)
        super().update(**changes)


def test_start_speed_from_the_config():
    fan = Fan(FakeFan("fan"), 30, RecordingLive())
    fan.apply()
    assert fan.fan.speed == 30
    assert fan.live.updates == [{"fan": {"speed": 30}}]


@pytest.mark.parametrize("speed", [-1, 101])
def test_invalid_speed(speed):
    fan = Fan(FakeFan("fan"), 0, RecordingLive())
    fan.set_speed(40)
    with pytest.raises(ValueError, match="fan speed"):
        fan.set_speed(speed)
    assert fan.status() == {"speed": 40}
    assert fan.live.state["fan"] == {"speed": 40}
