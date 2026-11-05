"""Vishay VEML6030 ambient light sensor over I2C.

Fixed gain 1/8 (as Vishay recommends) with a simple auto-range on the
integration time: from ~0.007 lx/count in the dark to ~120 klx at full
grow lamp power.
"""

import time

from smbus2 import SMBus

REG_ALS_CONF = 0x00
REG_ALS = 0x04

GAIN_1_8 = 0b10
GAIN = 1 / 8
# integration time in ms -> ALS_IT register code, shortest first
IT_CODES = {25: 0b1100, 50: 0b1000, 100: 0b0000, 200: 0b0001, 400: 0b0010, 800: 0b0011}
IT_STEPS = list(IT_CODES)

HIGH_COUNTS = 50000  # close to saturation: shorten integration
LOW_COUNTS = 200  # poor resolution: lengthen integration


class VEML6030:
    def __init__(self, bus: SMBus, name: str, address: int = 0x48):
        self.bus = bus
        self.name = name
        self.address = address
        self._configure(100)

    def _configure(self, it: int) -> None:
        self.it = it
        conf = (GAIN_1_8 << 11) | (IT_CODES[it] << 6)  # SD=0: powered on
        self.bus.write_word_data(self.address, REG_ALS_CONF, conf)
        time.sleep(2.5 * it / 1000)  # let a full integration complete

    def read(self) -> dict[str, float]:
        for _ in range(len(IT_STEPS)):
            counts = self.bus.read_word_data(self.address, REG_ALS)
            i = IT_STEPS.index(self.it)
            if counts > HIGH_COUNTS and i > 0:
                self._configure(IT_STEPS[i - 1])
            elif counts < LOW_COUNTS and i < len(IT_STEPS) - 1:
                self._configure(IT_STEPS[i + 1])
            else:
                break
        return {"lux": round(lux(counts, self.it), 1)}


def lux(counts: int, it: int) -> float:
    # datasheet: 0.0036 lx/count at gain 2, 800 ms; linear scaling for the rest.
    # Above ~1 klx the sensor is slightly non-linear: uncorrected for now.
    return counts * 0.0036 * (800 / it) * (2 / GAIN)
