"""Configuration parsing."""

from datetime import time
from pathlib import Path

import pytest

from growberry import config

EXAMPLE = Path(__file__).parent.parent / "config.example.toml"


def test_example_config():
    cfg = config.load(EXAMPLE)
    assert cfg.hardware.fake is True
    assert cfg.server.port == 8090
    assert [(s.name, s.address) for s in cfg.sensors.bme280] == [("bottom", 0x76), ("top", 0x77)]
    assert [(s.name, s.address) for s in cfg.sensors.veml6030] == [("light", 0x48)]
    assert cfg.relays.pins == {"lamp": 22, "heater": 27}
    assert cfg.relays.active_high is True
    assert cfg.leds.pins == {"heartbeat": 6, "ok": 13, "warning": 19, "error": 26}
    assert (cfg.lamp.mode, cfg.lamp.on, cfg.lamp.off) == ("auto", time(6, 0), time(0, 0))
    assert cfg.camera.interval == 300 and cfg.camera.only_with_light is True
    assert (cfg.system.max_cpu_temperature, cfg.system.max_disk) == (75, 90)
    assert (cfg.sensors.interval, cfg.system.interval, cfg.storage.average) == (2, 30, 60)
    assert cfg.storage.path == Path("data")
    assert cfg.fan == config.FanConfig(pwm_channel=0, tach_pin=24, inverted=True, mode="auto", on_speed=30,
                                       auto_speed=30, humidity=85, hysteresis=5)
    # the lamp relay must exist
    assert cfg.lamp.relay in cfg.relays.pins


def test_defaults():
    cfg = config.parse({})
    assert cfg.hardware.fake is False  # real hardware unless asked
    assert cfg.sensors.bme280 == [] and cfg.relays.pins == {}
    assert cfg.leds.pins == {}  # no LEDs unless wired
    assert cfg.fan is None  # no fan unless wired
    assert (cfg.system.max_cpu_temperature, cfg.system.max_disk) == (75, 90)
    assert (cfg.lamp.mode, cfg.lamp.on, cfg.lamp.off) == ("auto", time(6, 0), time(0, 0))
    assert cfg.camera.enabled is True
    assert (cfg.sensors.interval, cfg.system.interval, cfg.storage.average) == (2, 30, 60)
    assert cfg.storage.path == Path("data")


def test_lamp_times():
    cfg = config.parse({"lamp": {"on": "18:30", "off": "06:15"}})
    assert (cfg.lamp.on, cfg.lamp.off) == (time(18, 30), time(6, 15))


def test_invalid_lamp_mode():
    with pytest.raises(ValueError, match="lamp mode"):
        config.parse({"lamp": {"mode": "dim"}})


def test_heater_defaults():
    cfg = config.parse({"relays": {"pins": {"heater": 27}}, "heater": {}})
    assert cfg.heater == config.HeaterConfig(relay="heater", mode="off", day=24, night=20, hysteresis=0.5,
                                             max_temperature=28)
    assert config.parse({}).heater is None  # no section, no heater


@pytest.mark.parametrize("heater, error", [
    ({"relay": "boiler"}, "heater relay boiler"),
    ({"mode": "max"}, "heater mode"),
    ({"hysteresis": 0}, "hysteresis"),
    ({"day": 27.8}, "too close to max_temperature"),
    ({"night": 30}, "too close to max_temperature"),
])
def test_invalid_heater(heater, error):
    with pytest.raises(ValueError, match=error):
        config.parse({"relays": {"pins": {"heater": 27}}, "heater": heater})


def test_fan_defaults():
    assert config.parse({"fan": {}}).fan == config.FanConfig(
        pwm_channel=0, tach_pin=24, inverted=True, mode="auto", on_speed=30, auto_speed=30, humidity=85,
        hysteresis=5)


@pytest.mark.parametrize("fan, error", [
    ({"mode": "max"}, "fan mode"),
    ({"on_speed": -5}, "fan speed"),
    ({"auto_speed": 120}, "fan speed"),
    ({"humidity": 101}, "fan humidity"),
    ({"hysteresis": 0}, "fan humidity"),
    ({"humidity": 10, "hysteresis": 10}, "fan humidity"),
])
def test_invalid_fan(fan, error):
    with pytest.raises(ValueError, match=error):
        config.parse({"fan": fan})


def test_invalid_lamp_time():
    with pytest.raises(ValueError):
        config.parse({"lamp": {"on": "25:00"}})


def test_unknown_key_is_an_error():
    with pytest.raises(TypeError):
        config.parse({"camera": {"intervall": 60}})


def test_sensor_offset():
    cfg = config.parse({"sensors": {
        "bme280": [{"name": "top", "address": 0x77, "offset": {"temperature": 0.24, "humidity": -1.6}}],
        "veml6030": [{"name": "light", "address": 0x48}],
    }})
    assert cfg.sensors.bme280[0].offset == {"temperature": 0.24, "humidity": -1.6}
    assert cfg.sensors.veml6030[0].offset == {}


@pytest.mark.parametrize("kind, metric", [("bme280", "temprature"), ("bme280", "lux"), ("veml6030", "humidity")])
def test_offset_of_unknown_metric(kind, metric):
    with pytest.raises(ValueError, match=f"no {metric} to offset"):
        config.parse({"sensors": {kind: [{"name": "s", "address": 0x10, "offset": {metric: 1.0}}]}})


def test_unknown_led():
    with pytest.raises(ValueError, match="unknown led blink"):
        config.parse({"leds": {"pins": {"ok": 13, "blink": 5}}})
