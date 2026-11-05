"""BME280 driver: register parsing and compensation.

The driver uses the datasheet's floating point formulas (section 8.1); here
they are checked against the worked example of the BMP280 datasheet (same
temperature and pressure formulas) and against Bosch's integer reference
code (BME280 datasheet, section 4.2.3), an independent implementation.
"""

import struct

import pytest

from growberry.hw import bme280
from growberry.hw.bme280 import BME280

# BMP280 datasheet, section 3.12, worked example
EXAMPLE_TP = dict(T1=27504, T2=26435, T3=-1000, P1=36477, P2=-10685, P3=3024,
                  P4=2855, P5=140, P6=-7, P7=15500, P8=-14600, P9=6000)
TYPICAL_H = dict(H1=75, H2=362, H3=0, H4=313, H5=50, H6=30)

# factory calibration of the two sensors in the box: registers 0x88..0xA1, 0xE1..0xE7
REAL = {
    "bottom": ("f86e54673200eb895ed6d00b101d6f00f9ffac260ad8bd10004b", "7501001224031e"),
    "top": ("496d84673200b18f58d6d00b8a2652fff9ffac260ad8bd10004b", "7601001223031e"),
}


class FakeBus:
    def __init__(self, regs: dict[int, int]):
        self.regs = {bme280.REG_CHIP_ID: bme280.CHIP_ID, **regs}
        self.status = []  # values of REG_STATUS to return first
        self.writes: list[tuple[int, int]] = []

    def read_byte_data(self, addr, reg):
        if reg == bme280.REG_STATUS and self.status:
            return self.status.pop(0)
        return self.regs.get(reg, 0)

    def write_byte_data(self, addr, reg, value):
        self.writes.append((reg, value))

    def read_i2c_block_data(self, addr, reg, n):
        return [self.regs.get(reg + i, 0) for i in range(n)]


def calib_bytes(T1, T2, T3, P1, P2, P3, P4, P5, P6, P7, P8, P9, H1, H2, H3, H4, H5, H6):
    tp = struct.pack("<HhhHhhhhhhhh", T1, T2, T3, P1, P2, P3, P4, P5, P6, P7, P8, P9) + bytes([0, H1])
    h4, h5 = H4 & 0xFFF, H5 & 0xFFF  # 12 bit two's complement, split across nibbles
    h = struct.pack("<hB", H2, H3) + bytes([h4 >> 4, (h4 & 0x0F) | ((h5 & 0x0F) << 4), h5 >> 4])
    return tp, h + struct.pack("<b", H6)


def registers(tp: bytes, h: bytes, adc_p=0, adc_t=0, adc_h=0) -> dict[int, int]:
    regs = dict(enumerate(tp, bme280.REG_CALIB_TP)) | dict(enumerate(h, bme280.REG_CALIB_H))
    raw = [adc_p >> 12, (adc_p >> 4) & 0xFF, (adc_p & 0x0F) << 4,
           adc_t >> 12, (adc_t >> 4) & 0xFF, (adc_t & 0x0F) << 4,
           adc_h >> 8, adc_h & 0xFF]
    return regs | dict(enumerate(raw, bme280.REG_DATA))


def sensor(tp: bytes, h: bytes) -> tuple[BME280, FakeBus]:
    bus = FakeBus(registers(tp, h))
    return BME280(bus, "test", 0x76), bus


def measure(dev: BME280, bus: FakeBus, adc_p: int, adc_t: int, adc_h: int) -> dict[str, float]:
    bus.regs |= registers(b"", b"", adc_p, adc_t, adc_h)
    return dev.read()


def sensors():
    yield "example", calib_bytes(**EXAMPLE_TP, **TYPICAL_H)
    for name, (tp, h) in REAL.items():
        yield name, (bytes.fromhex(tp), bytes.fromhex(h))


def tdiv(a: int, b: int) -> int:
    """C integer division: truncates toward zero."""
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q


def reference(c: BME280, adc_p: int, adc_t: int, adc_h: int) -> tuple[float, float, float]:
    """Bosch integer code: temperature °C, pressure hPa, humidity %RH."""
    var1 = (((adc_t >> 3) - (c.T1 << 1)) * c.T2) >> 11
    var2 = (((((adc_t >> 4) - c.T1) * ((adc_t >> 4) - c.T1)) >> 12) * c.T3) >> 14
    t_fine = var1 + var2
    t = (t_fine * 5 + 128) >> 8

    var1 = t_fine - 128000
    var2 = var1 * var1 * c.P6
    var2 = var2 + ((var1 * c.P5) << 17)
    var2 = var2 + (c.P4 << 35)
    var1 = ((var1 * var1 * c.P3) >> 8) + ((var1 * c.P2) << 12)
    var1 = (((1 << 47) + var1) * c.P1) >> 33
    p = 1048576 - adc_p
    p = tdiv(((p << 31) - var2) * 3125, var1)
    var1 = (c.P9 * (p >> 13) * (p >> 13)) >> 25
    var2 = (c.P8 * p) >> 19
    p = ((p + var1 + var2) >> 8) + (c.P7 << 4)

    v = t_fine - 76800
    v = (((((adc_h << 14) - (c.H4 << 20) - (c.H5 * v)) + 16384) >> 15)
         * (((((((v * c.H6) >> 10) * (((v * c.H3) >> 11) + 32768)) >> 10) + 2097152) * c.H2 + 8192) >> 14))
    v = v - (((((v >> 15) * (v >> 15)) >> 7) * c.H1) >> 4)
    v = min(max(v, 0), 419430400)
    return t / 100, p / 256 / 100, (v >> 12) / 1024


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(bme280.time, "sleep", lambda s: None)


@pytest.mark.parametrize("h4, h5", [(313, 50), (-300, -7), (2047, -2048), (-1, 0)])
def test_calibration_registers(h4, h5):
    values = {**EXAMPLE_TP, **TYPICAL_H, "H4": h4, "H5": h5, "H2": -12, "H6": -5}
    dev, _ = sensor(*calib_bytes(**values))
    assert {k: getattr(dev, k) for k in values} == values


def test_real_calibration_is_plausible():
    for name, (tp, h) in REAL.items():
        dev, _ = sensor(bytes.fromhex(tp), bytes.fromhex(h))
        assert 25000 < dev.T1 < 32000, name
        assert 30000 < dev.P1 < 40000, name
        assert dev.H1 == 0x4B and dev.H4 > 0, name


def test_datasheet_example():
    dev, bus = sensor(*calib_bytes(**EXAMPLE_TP, **TYPICAL_H))
    values = measure(dev, bus, adc_p=415148, adc_t=519888, adc_h=30000)
    assert values["temperature"] == 25.08
    assert values["pressure"] == 1006.53  # 100653.27 Pa


@pytest.mark.parametrize("name, calib", list(sensors()))
def test_matches_bosch_integer_code(name, calib):
    dev, bus = sensor(*calib)
    checked = 0
    for adc_t in range(380000, 620000, 4000):
        for adc_p in range(250000, 520000, 30000):
            for adc_h in range(15000, 65000, 5000):
                t, p, h = reference(dev, adc_p, adc_t, adc_h)
                if not (-10 <= t <= 60 and 300 <= p <= 1100):
                    continue  # outside the sensor's operating range
                values = measure(dev, bus, adc_p, adc_t, adc_h)
                assert values["temperature"] == pytest.approx(t, abs=0.015)
                assert values["pressure"] == pytest.approx(p, abs=0.015)
                assert values["humidity"] == pytest.approx(h, abs=0.015)
                checked += 1
    assert checked > 500


def test_humidity_is_clamped():
    dev, bus = sensor(*calib_bytes(**EXAMPLE_TP, **TYPICAL_H))
    assert measure(dev, bus, 415148, 519888, 0)["humidity"] == 0.0
    assert measure(dev, bus, 415148, 519888, 0xFFFF)["humidity"] == 100.0


def test_wrong_chip_id():
    tp, h = calib_bytes(**EXAMPLE_TP, **TYPICAL_H)
    bus = FakeBus(registers(tp, h) | {bme280.REG_CHIP_ID: 0x58})  # a BMP280
    with pytest.raises(OSError, match="chip id"):
        BME280(bus, "test", 0x76)


def test_setup_and_forced_measurement():
    dev, bus = sensor(*calib_bytes(**EXAMPLE_TP, **TYPICAL_H))
    assert (bme280.REG_RESET, 0xB6) in bus.writes
    assert (bme280.REG_CONFIG, 0) in bus.writes
    assert (bme280.REG_CTRL_HUM, 0b001) in bus.writes
    bus.writes.clear()
    bus.status = [bme280.STATUS_MEASURING, bme280.STATUS_MEASURING, 0]
    measure(dev, bus, 415148, 519888, 30000)
    # x1 oversampling for temperature and pressure, forced mode
    assert bus.writes == [(bme280.REG_CTRL_MEAS, 0b001_001_01)]
    assert bus.status == []  # waited for the measurement to end
