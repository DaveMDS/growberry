"""Fan: the PWM driver on a fake sysfs tree, the fake fan, the humidity control."""

import logging
import sys
import types

import pytest

from growberry import fan as fan_control  # the controller; fan_module: the driver
from growberry.config import FanConfig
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


NOW = 1_800_000_000.0


class Box:
    """A fan controller on a fake fan, with humidity readings set by the test."""

    def __init__(self, **config):
        self.live = Live()
        cfg = FanConfig(**{"mode": "auto", "on_speed": 50, "auto_speed": 30, "humidity": 85,
                           "hysteresis": 5, **config})
        self.fan = Fan(FakeFan("fan"), cfg, ["bottom", "top"], self.live)

    def at(self, bottom: float | None, top: float | None = None, age: float = 0) -> int:
        """Apply with these readings (top defaults to bottom), taken `age` seconds ago."""
        values = {}
        if bottom is not None:
            values["bottom.humidity"] = bottom
        top = bottom if top is None else top
        if top is not None:
            values["top.humidity"] = top
        self.live.update(readings={"ts": NOW - age, "values": values})
        self.fan.apply(NOW)
        return self.fan.fan.speed


@pytest.fixture
def box():
    return Box()


def test_auto_dries_the_air_with_hysteresis(box):
    assert box.at(70.0) == 0
    assert box.at(84.9) == 0  # under the limit: still off
    assert box.at(85.0) == 30  # at the limit: on
    assert box.at(82.0) == 30  # in the band, drying: still on
    assert box.at(80.1) == 30
    assert box.at(80.0) == 0  # limit - hysteresis: off
    assert box.at(84.0) == 0  # in the band, getting humid: still off


def test_auto_uses_the_mean_of_the_sensors(box):
    assert box.at(83.0, 88.0) == 30  # mean 85.5
    assert box.at(90.0, 69.0) == 0  # mean 79.5, though bottom is over the limit


def test_a_sensor_missing_the_other_one_counts(box):
    assert box.at(None, 86.0) == 30
    assert box.fan.blocked is None


@pytest.mark.parametrize("readings", [{"bottom": None}, {"bottom": 90.0, "age": fan_control.STALE + 1}])
def test_auto_stops_without_fresh_readings(box, readings):
    assert box.at(90.0) == 30
    assert box.at(**readings) == 0
    assert box.fan.blocked == "no humidity reading"


def test_manual_modes(box):
    assert box.at(90.0) == 30
    box.fan.set_mode("on")
    assert box.fan.fan.speed == 50  # on_speed, not auto_speed
    assert box.at(None) == 50  # no readings needed
    assert box.fan.blocked is None
    box.fan.set_speed(70)
    assert box.fan.fan.speed == 70
    box.fan.set_mode("off")
    assert box.at(95.0) == 0


def test_speed_set_in_auto_waits_for_mode_on(box):
    box.fan.set_speed(70)
    assert box.at(90.0) == 30
    box.fan.set_mode("on")
    assert box.fan.fan.speed == 70


@pytest.mark.parametrize("speed", [-1, 101])
def test_invalid_speed(box, speed):
    with pytest.raises(ValueError, match="fan speed"):
        box.fan.set_speed(speed)
    assert box.fan.on_speed == 50


def test_invalid_mode(box):
    with pytest.raises(ValueError, match="fan mode"):
        box.fan.set_mode("max")
    assert box.fan.mode == "auto"


def test_status_published_on_change(box, caplog):
    caplog.set_level(logging.INFO, logger=fan_control.__name__)
    box.at(86.0)
    assert box.live.state["fan"] == {
        "speed": 30, "mode": "auto", "on_speed": 50, "auto_speed": 30, "humidity": 85, "hysteresis": 5,
        "blocked": None,
    }
    assert "fan at 30% (auto, 86.0% RH, on at 85%, off at 80%)" in caplog.text
    box.at(79.0)
    assert box.live.state["fan"]["speed"] == 0


@pytest.mark.anyio
async def test_run_applies(box, one_round):
    stop = one_round(fan_control)
    box.live.update(readings={"ts": fan_control.time.time(), "values": {"bottom.humidity": 90.0}})
    with pytest.raises(stop):
        await box.fan.run()
    assert box.fan.fan.speed == 30
