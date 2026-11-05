"""Sampler: readings of the sensors and relays, published, pooled and stored."""

import logging

import pytest

from growberry import sampler as sampler_module
from growberry.hw import Hardware
from growberry.hw.fake import FakeRelay
from growberry.live import Live
from growberry.sampler import Sampler, summarize

pytestmark = pytest.mark.anyio


class Sensor:
    def __init__(self, name, values, error=None):
        self.name = name
        self.values = values
        self.error = error

    def read(self):
        if self.error:
            raise self.error
        return dict(self.values)


class RecordingStorage:
    def __init__(self):
        self.added = []
        self.flushes = 0

    def add(self, ts, values):
        self.added.append((ts, values))

    def flush(self):
        self.flushes += 1


@pytest.fixture
def hw():
    lamp, fan = FakeRelay("lamp"), FakeRelay("fan")
    lamp.on()
    return Hardware(
        sensors=[Sensor("top", {"temperature": 25.0, "humidity": 60.0}), Sensor("light", {"lux": 1500.0})],
        relays={"lamp": lamp, "fan": fan},
    )


def make(hw, flush_interval=300) -> Sampler:
    return Sampler(hw, RecordingStorage(), Live(), interval=2, system_interval=30, average=60,
                   flush_interval=flush_interval)


def test_sample(hw):
    assert make(hw).sample() == {
        "top.temperature": 25.0, "top.humidity": 60.0, "light.lux": 1500.0,
        "lamp.on": 1.0, "fan.on": 0.0,
    }


def test_failing_sensor_is_skipped_and_logged_once(hw, caplog):
    s = make(hw)
    hw.sensors[0].error = OSError("I/O error")
    with caplog.at_level(logging.INFO):
        for _ in range(3):
            values = s.sample()
    assert "top.temperature" not in values and values["light.lux"] == 1500.0
    assert caplog.text.count("sensor top not responding") == 1

    caplog.clear()
    hw.sensors[0].error = None
    with caplog.at_level(logging.INFO):
        assert s.sample()["top.temperature"] == 25.0
        s.sample()
    assert caplog.text.count("sensor top is back") == 1


def test_other_errors_are_not_swallowed(hw):
    hw.sensors[0].error = ZeroDivisionError()
    with pytest.raises(ZeroDivisionError):
        make(hw).sample()


async def test_run_pools_and_publishes(hw, one_round):
    s = make(hw)
    with pytest.raises(one_round(sampler_module)):
        await s.run()
    assert s.storage.added == []  # not yet: the window is still open
    assert s.pool["top.temperature"] == [25.0]
    assert s.live.state["readings"]["values"]["top.temperature"] == 25.0
    assert s.storage.flushes == 0  # not yet: flush_interval not elapsed


class System(Sensor):
    def __init__(self):
        super().__init__("system", {"cpu": 5.0})
        self.booted = 1_792_600_000.0
        self.network = "HomeWiFi"


async def test_run_publishes_system_info(hw, one_round):
    hw.system = System()
    hw.sensors.append(hw.system)
    s = make(hw)
    with pytest.raises(one_round(sampler_module)):
        await s.run()
    assert s.live.state["system"] == {"booted": 1_792_600_000.0, "network": "HomeWiFi"}
    assert s.live.state["readings"]["values"]["system.cpu"] == 5.0


async def test_run_flushes_after_interval(hw, one_round):
    s = make(hw, flush_interval=0)
    with pytest.raises(one_round(sampler_module)):
        await s.run()
    assert s.storage.flushes == 1


async def test_system_read_every_system_interval(hw, one_round):
    hw.system = System()
    hw.sensors.append(hw.system)
    reads = []
    hw.system.read = lambda: reads.append(1) or {"cpu": 5.0}
    s = make(hw)
    stop = one_round(sampler_module)
    for _ in range(3):
        with pytest.raises(stop):
            await s.run()
    assert len(reads) == 1
    # between two readings of the Pi, the last one goes live; the pool has the real ones
    assert s.live.state["readings"]["values"]["system.cpu"] == 5.0
    assert s.pool["system.cpu"] == [5.0] and len(s.pool["top.temperature"]) == 3

    s._system_at -= 30  # system_interval elapsed
    with pytest.raises(stop):
        await s.run()
    assert len(reads) == 2


def test_summarize():
    assert summarize("top.temperature", [25.0, 25.5, 26.0, 26.123]) == 25.66
    assert summarize("lamp.on", [1.0, 1.0, 0.0]) == 0.0  # flags: the last value
    assert summarize("system.undervoltage", [0.0, 1.0]) == 1.0


def test_windows_aligned_to_the_clock(hw):
    s = make(hw)
    s.collect(6010, {"top.temperature": 25.0, "lamp.on": 1.0})
    s.collect(6050, {"top.temperature": 26.0, "light.lux": 100.0, "lamp.on": 0.0})
    assert s.storage.added == []
    s.collect(6075, {"top.temperature": 30.0})  # the next minute: stores the one before
    sample = {"top.temperature": 25.5, "light.lux": 100.0, "lamp.on": 0.0}
    assert s.storage.added == [(6000, sample)]
    assert s.live.state["sample"] == {"ts": 6000, "values": sample}
    assert s.pool == {"top.temperature": [30.0]}


def test_store_nothing_pooled(hw):
    s = make(hw)
    s.store()
    s.collect(6010, {})  # all sensors failing
    s.collect(6075, {})
    assert s.storage.added == [] and "sample" not in s.live.state
