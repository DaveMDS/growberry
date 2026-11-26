"""Hardware layer: lazily opened sensors, fake hardware."""

import pytest

from growberry import hw
from growberry.hw import LazySensor, OffsetSensor, fake


class Device:
    def __init__(self, errors):
        self.errors = errors

    def read(self):
        if self.errors:
            raise self.errors.pop(0)
        return {"lux": 1.0}


class Factory:
    """Builds Devices; `fail` makes the next opens raise."""

    def __init__(self):
        self.opened = 0
        self.fail = 0
        self.read_errors = []

    def __call__(self):
        if self.fail:
            self.fail -= 1
            raise OSError("no device at address")
        self.opened += 1
        return Device(self.read_errors)


def test_lazy_sensor_opens_on_first_read():
    factory = Factory()
    sensor = LazySensor("light", factory)
    assert factory.opened == 0
    assert sensor.read() == {"lux": 1.0}
    sensor.read()
    assert factory.opened == 1


def test_lazy_sensor_reopens_after_io_error():
    factory = Factory()
    sensor = LazySensor("light", factory)
    sensor.read()
    factory.read_errors.append(OSError("remote I/O error"))
    with pytest.raises(OSError):
        sensor.read()
    assert sensor.read() == {"lux": 1.0}
    assert factory.opened == 2


def test_lazy_sensor_plugged_later():
    factory = Factory()
    factory.fail = 2
    sensor = LazySensor("light", factory)
    for _ in range(2):
        with pytest.raises(OSError):
            sensor.read()
    assert sensor.read() == {"lux": 1.0}


class Fixed:
    name = "top"

    def __init__(self, values):
        self.values = values

    def read(self):
        return dict(self.values)


def test_offset_sensor():
    sensor = OffsetSensor(Fixed({"temperature": 20.5, "humidity": 66.8, "pressure": 1001.5}),
                          {"temperature": 0.24, "humidity": -1.6})
    assert sensor.name == "top"
    assert sensor.read() == {"temperature": 20.74, "humidity": 65.2, "pressure": 1001.5}


def test_offset_keeps_humidity_in_range():
    assert OffsetSensor(Fixed({"humidity": 99.5}), {"humidity": 1.6}).read() == {"humidity": 100.0}
    assert OffsetSensor(Fixed({"humidity": 1.0}), {"humidity": -1.6}).read() == {"humidity": 0.0}


def test_offset_of_a_failing_sensor():
    class Broken(Fixed):
        def read(self):
            raise OSError("remote I/O error")

    with pytest.raises(OSError):
        OffsetSensor(Broken({}), {"temperature": 1.0}).read()


def test_build_applies_offsets(make_config):
    cfg = make_config()
    cfg.sensors.bme280[1].offset = {"temperature": 100.0}
    built = hw.build(cfg)
    bottom, top, light, _ = built.sensors
    assert isinstance(top, OffsetSensor) and top.name == "top"
    assert not isinstance(bottom, OffsetSensor) and not isinstance(light, OffsetSensor)
    assert top.read()["temperature"] > 100  # the fake box is at ~21-30 °C


def test_build_fake(make_config):
    built = hw.build(make_config())
    assert [s.name for s in built.sensors] == ["bottom", "top", "light", "system"]
    assert built.system is built.sensors[-1]
    assert set(built.relays) == {"lamp", "heater"}
    assert not any(r.is_on for r in built.relays.values())  # safe default: off
    assert built.leds == {}
    values = built.sensors[0].read()
    assert set(values) == {"temperature", "humidity", "pressure"}
    built.close()


def test_build_fake_fan(make_config):
    assert hw.build(make_config()).fan is None
    built = hw.build(make_config(fan={}))
    assert built.fan is built.sensors[-1]  # also a sensor
    assert built.fan.speed == 0
    assert built.fan.read() == {"speed": 0.0, "rpm": 0.0}


def test_build_fake_leds(make_config):
    built = hw.build(make_config(leds={"pins": {"heartbeat": 6, "error": 26}}))
    assert list(built.leds) == ["heartbeat", "error"]  # in the order they sit
    assert not any(led.is_on for led in built.leds.values())


def test_fake_system(make_config):
    built = hw.build(make_config())
    assert set(built.system.read()) == {"cpu", "ram", "disk", "temperature", "wifi", "undervoltage"}
    assert built.system.network and not built.system.undervoltage_seen


def test_fake_lamp_warms_the_box(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(fake.time, "monotonic", lambda: clock[0])
    lamp = fake.FakeRelay("lamp")
    world = fake.FakeWorld(lamp)
    lamp.on()
    clock[0] = 10 * fake.TAU
    world.update()
    assert world.temperature == pytest.approx(fake.AMBIENT_T + fake.LAMP_HEAT, abs=0.01)
    lamp.off()
    clock[0] = 20 * fake.TAU
    world.update()
    assert world.temperature == pytest.approx(fake.AMBIENT_T, abs=0.01)


def test_fake_heater_warms_the_box(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(fake.time, "monotonic", lambda: clock[0])
    heater = fake.FakeRelay("heater")
    world = fake.FakeWorld(fake.FakeRelay("lamp"), heater)
    heater.on()
    clock[0] = 10 * fake.TAU
    world.update()
    assert world.temperature == pytest.approx(fake.AMBIENT_T + fake.HEATER_HEAT, abs=0.01)
