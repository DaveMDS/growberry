"""Heater: thermostat on the mean of the climate sensors, safety limits."""

import logging

import pytest

from growberry import heater as heater_module
from growberry.config import HeaterConfig
from growberry.heater import Heater
from growberry.hw.fake import FakeRelay
from growberry.live import Live

pytestmark = pytest.mark.anyio

NOW = 1_800_000_000.0


class Box:
    """A heater on a fake relay, with readings and lamp set by the test."""

    def __init__(self, **config):
        self.live = Live()
        self.light = True
        self.relay = FakeRelay("heater")
        cfg = HeaterConfig(**{"mode": "auto", "day": 24, "night": 20, "hysteresis": 0.5,
                              "max_temperature": 28, **config})
        self.heater = Heater(self.relay, cfg, ["bottom", "top"], self.live, light_on=lambda: self.light)

    def at(self, bottom: float | None, top: float | None = None, age: float = 0) -> bool:
        """Apply with these readings (top defaults to bottom), taken `age` seconds ago."""
        values = {}
        if bottom is not None:
            values["bottom.temperature"] = bottom
        top = bottom if top is None else top
        if top is not None:
            values["top.temperature"] = top
        self.live.update(readings={"ts": NOW - age, "values": values})
        self.heater.apply(NOW)
        return self.relay.is_on


@pytest.fixture
def box():
    return Box()


def test_auto_holds_the_day_target_with_hysteresis(box):
    assert box.at(21.0)  # cold: on
    assert box.at(23.9)  # in the band, warming up: still on
    assert box.at(24.2)
    assert not box.at(24.25)  # target + 0.25: off
    assert not box.at(24.0)  # in the band, cooling down: still off
    assert not box.at(23.8)
    assert box.at(23.75)  # target - 0.25: on again


def test_auto_uses_the_mean_of_the_sensors(box):
    assert box.at(23.0, 24.4)  # mean 23.7, though top is over the target
    assert not box.at(24.0, 24.6)  # mean 24.3


def test_auto_follows_the_lamp(box):
    assert box.at(22.0)  # day: 24
    box.light = False
    assert not box.at(22.0)  # night: 20
    assert box.heater.status()["target"] == 20
    assert box.at(19.7)


def test_a_sensor_missing_the_other_one_counts(box):
    assert box.at(None, 23.0)
    assert box.heater.blocked is None
    assert not box.at(None, 24.5)


def test_manual_modes(box):
    assert not box.at(25.0)
    box.heater.set_mode("on")
    assert box.relay.is_on
    assert box.at(26.0)  # over the target, on anyway
    box.heater.set_mode("off")
    assert not box.at(15.0)


def test_invalid_mode(box):
    with pytest.raises(ValueError):
        box.heater.set_mode("max")
    assert box.heater.mode == "auto"


@pytest.mark.parametrize("mode", ["auto", "on"])
def test_held_off_at_max_temperature_until_it_cools_down(mode, caplog):
    box = Box(mode=mode, day=26)
    caplog.set_level(logging.INFO, logger=heater_module.__name__)
    assert box.at(22.0)
    assert not box.at(22.0, 28.0)  # the hottest sensor decides, not the mean
    assert box.heater.blocked == "over 28 °C"
    assert "heater held off: 28.0 °C, limit 28 °C" in caplog.text
    assert not box.at(22.0, 27.1)  # not 1 °C under the limit yet
    assert box.at(22.0, 27.0)
    assert box.heater.blocked is None
    assert "heater released: 27.0 °C" in caplog.text


@pytest.mark.parametrize("mode", ["auto", "on"])
def test_held_off_without_readings(mode):
    box = Box(mode=mode)
    assert box.at(21.0)
    assert not box.at(None)  # every sensor failing
    assert box.heater.blocked == "no temperature reading"
    assert box.at(21.0)
    assert not box.at(21.0, age=heater_module.STALE + 1)  # sampler stuck
    assert box.heater.blocked == "no temperature reading"


def test_held_off_before_the_first_reading(box):
    box.heater.apply(NOW)
    assert not box.relay.is_on
    assert box.heater.blocked == "no temperature reading"


def test_status_published_on_change(box):
    box.at(21.0)
    assert box.live.state["heater"] == {
        "on": True, "mode": "auto", "target": 24, "light": True, "day": 24, "night": 20,
        "max_temperature": 28, "blocked": None,
    }
    box.light = False
    box.at(21.0)
    assert box.live.state["heater"]["on"] is False
    assert box.live.state["heater"]["light"] is False


async def test_run_applies(box, one_round):
    stop = one_round(heater_module)
    box.live.update(readings={"ts": heater_module.time.time(), "values": {"bottom.temperature": 21.0}})
    with pytest.raises(stop):
        await box.heater.run()
    assert box.relay.is_on

