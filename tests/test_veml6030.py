"""VEML6030 driver: lux conversion and integration time auto-range."""

import pytest

from growberry.hw import veml6030
from growberry.hw.veml6030 import IT_CODES, VEML6030, lux

IT_OF_CODE = {code: it for it, code in IT_CODES.items()}


class LightBus:
    """A VEML6030 seeing `lux` light: counts follow the configured integration time."""

    def __init__(self, light: float):
        self.light = light
        self.conf = None
        self.configs: list[int] = []

    @property
    def it(self) -> int:
        return IT_OF_CODE[(self.conf >> 6) & 0x0F]

    def write_word_data(self, addr, reg, value):
        assert reg == veml6030.REG_ALS_CONF
        self.conf = value
        self.configs.append(self.it)

    def read_word_data(self, addr, reg):
        assert reg == veml6030.REG_ALS
        return min(0xFFFF, round(self.light / lux(1, self.it)))


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(veml6030.time, "sleep", lambda s: None)


def test_resolution():
    # datasheet: 0.0036 lx/count at gain 2 and 800 ms; we run at gain 1/8
    assert lux(1, 800) == pytest.approx(0.0576)
    assert lux(1, 100) == pytest.approx(0.4608)
    assert lux(1, 25) == pytest.approx(1.8432)
    assert lux(1000, 200) == pytest.approx(230.4)


def test_configuration_register():
    bus = LightBus(100)
    VEML6030(bus, "light")
    assert (bus.conf >> 11) & 0b11 == 0b10  # gain 1/8
    assert bus.conf & 1 == 0  # powered on
    assert bus.it == 100


@pytest.mark.parametrize("light, it", [
    (20000, 100),  # grow lamp: fits the default range
    (50000, 25),  # bright: shorter integration
    (120000, 25),
    (500, 100),  # 1085 counts: enough resolution
    (50, 200),  # dim: longer integration, 108 then 217 counts
    (30, 400),
    (10, 800),  # dark: the longest
    (0, 800),
])
def test_auto_range(light, it):
    bus = LightBus(light)
    dev = VEML6030(bus, "light")
    value = dev.read()["lux"]
    assert dev.it == it
    assert value == pytest.approx(light, abs=lux(1, it) + 0.05)


def test_saturated_at_shortest_integration():
    bus = LightBus(500000)
    dev = VEML6030(bus, "light")
    assert dev.read()["lux"] == pytest.approx(lux(0xFFFF, 25), abs=0.05)
    assert dev.it == 25


def test_range_is_kept_between_reads():
    bus = LightBus(50000)
    dev = VEML6030(bus, "light")
    dev.read()
    bus.configs.clear()
    dev.read()
    assert bus.configs == []  # still fine at 25 ms, no reconfiguration
    bus.light = 20  # lamp off
    assert dev.read()["lux"] == pytest.approx(20, abs=0.1)
    assert bus.configs == [50, 100, 200, 400, 800]
