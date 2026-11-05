"""Bosch BME280 temperature, humidity and pressure sensor over I2C.

Forced mode: every read() triggers a single measurement, the sensor
sleeps in between. Compensation formulas from the datasheet
(docs/BME280_Datasheet.pdf, section 8.1, double precision).
"""

import struct
import time

from smbus2 import SMBus

REG_CHIP_ID = 0xD0
REG_RESET = 0xE0
REG_CTRL_HUM = 0xF2
REG_STATUS = 0xF3
REG_CTRL_MEAS = 0xF4
REG_CONFIG = 0xF5
REG_DATA = 0xF7
REG_CALIB_TP = 0x88  # 0x88..0xA1
REG_CALIB_H = 0xE1  # 0xE1..0xE7

CHIP_ID = 0x60
OSRS_X1 = 0b001
MODE_FORCED = 0b01
STATUS_MEASURING = 0x08


class BME280:
    def __init__(self, bus: SMBus, name: str, address: int = 0x77):
        self.bus = bus
        self.name = name
        self.address = address

        chip_id = bus.read_byte_data(address, REG_CHIP_ID)
        if chip_id != CHIP_ID:
            raise OSError(f"BME280 {name}: unexpected chip id {chip_id:#x} at {address:#x}")
        bus.write_byte_data(address, REG_RESET, 0xB6)
        time.sleep(0.01)
        self._read_calibration()
        bus.write_byte_data(address, REG_CONFIG, 0)  # no IIR filter
        bus.write_byte_data(address, REG_CTRL_HUM, OSRS_X1)

    def _read_calibration(self) -> None:
        tp = bytes(self.bus.read_i2c_block_data(self.address, REG_CALIB_TP, 26))
        (self.T1, self.T2, self.T3,
         self.P1, self.P2, self.P3, self.P4, self.P5,
         self.P6, self.P7, self.P8, self.P9) = struct.unpack("<HhhHhhhhhhhh", tp[:24])
        self.H1 = tp[25]

        h = bytes(self.bus.read_i2c_block_data(self.address, REG_CALIB_H, 7))
        self.H2, self.H3 = struct.unpack("<hB", h[:3])
        self.H4 = _signed12((h[3] << 4) | (h[4] & 0x0F))
        self.H5 = _signed12((h[5] << 4) | (h[4] >> 4))
        self.H6 = struct.unpack("<b", h[6:7])[0]

    def read(self) -> dict[str, float]:
        ctrl = (OSRS_X1 << 5) | (OSRS_X1 << 2) | MODE_FORCED
        self.bus.write_byte_data(self.address, REG_CTRL_MEAS, ctrl)
        time.sleep(0.01)  # ~9.3 ms with x1 oversampling everywhere
        while self.bus.read_byte_data(self.address, REG_STATUS) & STATUS_MEASURING:
            time.sleep(0.002)

        d = self.bus.read_i2c_block_data(self.address, REG_DATA, 8)
        adc_p = (d[0] << 12) | (d[1] << 4) | (d[2] >> 4)
        adc_t = (d[3] << 12) | (d[4] << 4) | (d[5] >> 4)
        adc_h = (d[6] << 8) | d[7]

        t_fine, temperature = self._temperature(adc_t)
        return {
            "temperature": round(temperature, 2),
            "humidity": round(self._humidity(adc_h, t_fine), 2),
            "pressure": round(self._pressure(adc_p, t_fine) / 100, 2),  # hPa
        }

    def _temperature(self, adc_t: int) -> tuple[float, float]:
        var1 = (adc_t / 16384.0 - self.T1 / 1024.0) * self.T2
        var2 = (adc_t / 131072.0 - self.T1 / 8192.0) ** 2 * self.T3
        t_fine = var1 + var2
        return t_fine, t_fine / 5120.0

    def _pressure(self, adc_p: int, t_fine: float) -> float:
        var1 = t_fine / 2.0 - 64000.0
        var2 = var1 * var1 * self.P6 / 32768.0
        var2 = var2 + var1 * self.P5 * 2.0
        var2 = var2 / 4.0 + self.P4 * 65536.0
        var1 = (self.P3 * var1 * var1 / 524288.0 + self.P2 * var1) / 524288.0
        var1 = (1.0 + var1 / 32768.0) * self.P1
        if var1 == 0:
            return 0.0
        p = 1048576.0 - adc_p
        p = (p - var2 / 4096.0) * 6250.0 / var1
        var1 = self.P9 * p * p / 2147483648.0
        var2 = p * self.P8 / 32768.0
        return p + (var1 + var2 + self.P7) / 16.0  # Pa

    def _humidity(self, adc_h: int, t_fine: float) -> float:
        h = t_fine - 76800.0
        h = (adc_h - (self.H4 * 64.0 + self.H5 / 16384.0 * h)) * (
            self.H2 / 65536.0 * (1.0 + self.H6 / 67108864.0 * h * (1.0 + self.H3 / 67108864.0 * h))
        )
        h = h * (1.0 - self.H1 * h / 524288.0)
        return min(100.0, max(0.0, h))


def _signed12(value: int) -> int:
    return value - 4096 if value & 0x800 else value
