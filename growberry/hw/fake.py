"""Simulated growbox, to run everything on a PC.

A tiny thermal model: the lamp and the heater warm the box up and dry the air,
the plants make it humid and the fan dries it, with slow exponential
responses, plus some sensor noise.
"""

import math
import random
import time

from growberry.config import Config
from growberry.hw import Hardware

# like the real box: a 20 °C room, the LED lamp barely warms it up, the
# 135 W heater +2..3 °C (tried in November 2026); a bit more here, so the
# auto mode reaches the default targets
AMBIENT_T = 20.0  # °C with the lamp off
LAMP_HEAT = 1.0  # °C added by the lamp at steady state
HEATER_HEAT = 4.5  # °C added by the heater at steady state
TAU = 600.0  # seconds, thermal time constant of the box
# humidity at the room temperature: the closed box gets as humid as at night
# in November 2026, the fan brings in the drier room air (30% took ~13 points
# off in an hour)
BOX_RH = 88.0  # % with the fan stopped
ROOM_RH = 55.0  # % with the fan at FULL_DRY or faster
FULL_DRY = 30  # % fan speed
TAU_RH = 1200.0  # seconds
RH_PER_DEGREE = 2.5  # % RH less for each °C over the room


class FakeRelay:
    def __init__(self, name: str):
        self.name = name
        self._on = False

    @property
    def is_on(self) -> bool:
        return self._on

    def on(self) -> None:
        self._on = True

    def off(self) -> None:
        self._on = False


class FakeLed(FakeRelay):
    """Just remembers its state, like a relay."""


class FakeFan:
    """Like the Arctic P14 on the bench: stops below 10%, 1770 rpm at full speed."""

    def __init__(self, name: str):
        self.name = name
        self.speed = 0

    def set_speed(self, speed: int) -> None:
        self.speed = speed

    def read(self) -> dict[str, float]:
        rpm = 0.0 if self.speed < 10 else 120 + 1650 * (self.speed - 10) / 90
        return {"speed": float(self.speed), "rpm": float(round(rpm * random.gauss(1, 0.01)))}


class FakeWorld:
    def __init__(self, lamp: FakeRelay | None, heater: FakeRelay | None = None):
        self.lamp = lamp
        self.heater = heater
        self.fan: FakeFan | None = None
        self.temperature = AMBIENT_T
        self.moisture = BOX_RH  # humidity at AMBIENT_T
        self._last = time.monotonic()

    def update(self) -> None:
        now = time.monotonic()
        dt, self._last = now - self._last, now
        target = AMBIENT_T + (LAMP_HEAT if self.lamp_on else 0.0)
        if self.heater is not None and self.heater.is_on:
            target += HEATER_HEAT
        self.temperature += (target - self.temperature) * (1 - math.exp(-dt / TAU))
        dry = min(1.0, self.fan.speed / FULL_DRY) if self.fan else 0.0
        target = BOX_RH + (ROOM_RH - BOX_RH) * dry
        self.moisture += (target - self.moisture) * (1 - math.exp(-dt / TAU_RH))

    @property
    def humidity(self) -> float:
        return self.moisture - RH_PER_DEGREE * (self.temperature - AMBIENT_T)

    @property
    def lamp_on(self) -> bool:
        return self.lamp is not None and self.lamp.is_on


class FakeBME280:
    def __init__(self, world: FakeWorld, name: str, offset: float):
        self.world = world
        self.name = name
        self.offset = offset  # warmer up high

    def read(self) -> dict[str, float]:
        self.world.update()
        t = self.world.temperature + self.offset
        return {
            "temperature": round(t + random.gauss(0, 0.05), 2),
            "humidity": round(self.world.humidity - RH_PER_DEGREE * self.offset + random.gauss(0, 0.3), 2),
            "pressure": round(1013 + 3 * math.sin(time.time() / 7200) + random.gauss(0, 0.05), 2),
        }


class FakeVEML6030:
    def __init__(self, world: FakeWorld, name: str):
        self.world = world
        self.name = name

    def read(self) -> dict[str, float]:
        lux = 18000 if self.world.lamp_on else 3
        return {"lux": round(max(0.0, lux * random.gauss(1, 0.01)), 1)}


class FakeSystem:
    """A quiet Pi, a bit warmer with the lamp on."""

    name = "system"

    def __init__(self, world: FakeWorld):
        self.world = world
        self.booted = time.time()
        self.undervoltage_seen = False
        self.network = "FakeNet"

    def read(self) -> dict[str, float]:
        return {
            "cpu": round(max(0.0, random.gauss(8, 3)), 1),
            "ram": round(22 + random.gauss(0, 0.3), 1),
            "disk": 13.0,
            "temperature": round(44 + (4 if self.world.lamp_on else 0) + random.gauss(0, 0.5), 1),
            "wifi": float(round(random.gauss(-55, 2))),
            "undervoltage": 0.0,
        }


def build(config: Config) -> Hardware:
    relays = {name: FakeRelay(name) for name in config.relays.pins}
    world = FakeWorld(relays.get(config.lamp.relay), relays.get(config.heater.relay) if config.heater else None)
    hw = Hardware(relays=relays, leds={name: FakeLed(name) for name in config.leds.pins})
    for i, s in enumerate(config.sensors.bme280):
        hw.sensors.append(FakeBME280(world, s.name, offset=0.3 * i))
    for s in config.sensors.veml6030:
        hw.sensors.append(FakeVEML6030(world, s.name))
    hw.system = FakeSystem(world)
    hw.sensors.append(hw.system)
    if config.fan:
        hw.fan = world.fan = FakeFan("fan")
        hw.sensors.append(hw.fan)
    return hw
