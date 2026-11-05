"""Hardware abstraction: sensors, relays and LEDs, real or fake."""

from dataclasses import dataclass, field
from functools import partial
from typing import Protocol

from growberry.config import Config


class Sensor(Protocol):
    name: str

    def read(self) -> dict[str, float]:
        """Return a fresh reading as {metric: value}."""
        ...


class System(Sensor, Protocol):
    """The Pi itself, a sensor named "system" (hw.system)."""

    booted: float  # epoch seconds
    undervoltage_seen: bool  # since boot
    network: str | None  # Wi-Fi network name


class Relay(Protocol):
    name: str

    @property
    def is_on(self) -> bool: ...

    def on(self) -> None: ...

    def off(self) -> None: ...


Led = Relay  # same interface: a named output, on or off


class Fan(Sensor, Protocol):
    """A PWM fan with a tachometer, also a sensor: speed (%) and rpm."""

    speed: int  # %, as last set

    def set_speed(self, speed: int) -> None: ...


class LazySensor:
    """Opens the sensor on first use and again after an I/O error, so it can
    be plugged in, or recover, while the service runs."""

    def __init__(self, name: str, factory):
        self.name = name
        self._factory = factory
        self._dev = None

    def read(self) -> dict[str, float]:
        try:
            if self._dev is None:
                self._dev = self._factory()
            return self._dev.read()
        except OSError:
            self._dev = None
            raise


class OffsetSensor:
    """Adds a fixed correction to some metrics of a sensor, to match a
    reference or another sensor."""

    def __init__(self, sensor: Sensor, offset: dict[str, float]):
        self.name = sensor.name
        self.sensor = sensor
        self.offset = offset

    def read(self) -> dict[str, float]:
        values = self.sensor.read()
        for metric, delta in self.offset.items():
            if metric in values:
                values[metric] = round(values[metric] + delta, 2)
        if "humidity" in values:
            values["humidity"] = min(100.0, max(0.0, values["humidity"]))
        return values


@dataclass
class Hardware:
    sensors: list[Sensor] = field(default_factory=list)
    relays: dict[str, Relay] = field(default_factory=dict)
    leds: dict[str, Led] = field(default_factory=dict)
    system: System | None = None  # also among the sensors
    fan: Fan | None = None  # also among the sensors
    closers: list = field(default_factory=list)

    def close(self) -> None:
        for close in self.closers:
            close()


def build(config: Config) -> Hardware:
    hw = _build(config)
    offsets = {s.name: s.offset for s in config.sensors.bme280 + config.sensors.veml6030 if s.offset}
    hw.sensors = [OffsetSensor(s, offsets[s.name]) if s.name in offsets else s for s in hw.sensors]
    return hw


def _build(config: Config) -> Hardware:
    if config.hardware.fake:
        from growberry.hw import fake

        return fake.build(config)

    from smbus2 import SMBus

    from growberry.hw.bme280 import BME280
    from growberry.hw.leds import GpioLed
    from growberry.hw.relays import GpioRelay
    from growberry.hw.system import PiSystem
    from growberry.hw.veml6030 import VEML6030

    bus = SMBus(config.hardware.i2c_bus)
    hw = Hardware(closers=[bus.close])
    for s in config.sensors.bme280:
        hw.sensors.append(LazySensor(s.name, partial(BME280, bus, s.name, s.address)))
    for s in config.sensors.veml6030:
        hw.sensors.append(LazySensor(s.name, partial(VEML6030, bus, s.name, s.address)))
    hw.system = PiSystem()
    hw.sensors.append(hw.system)
    for name, pin in config.relays.pins.items():
        relay = GpioRelay(name, pin, config.relays.active_high)
        hw.relays[name] = relay
        hw.closers.append(relay.close)
    for name, pin in config.leds.pins.items():
        led = GpioLed(name, pin, config.leds.active_high)
        hw.leds[name] = led
        hw.closers.append(led.close)
    if config.fan:
        from growberry.hw.fan import PwmFan

        hw.fan = PwmFan("fan", config.fan.pwm_channel, config.fan.tach_pin, config.fan.inverted)
        hw.sensors.append(hw.fan)
        hw.closers.append(hw.fan.close)
    return hw
