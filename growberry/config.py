"""Configuration loaded from a TOML file."""

import tomllib
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path


@dataclass
class ServerConfig:
    host: str = "0.0.0.0"
    port: int = 8090


@dataclass
class HardwareConfig:
    fake: bool = False
    i2c_bus: int = 1


@dataclass
class I2CSensorConfig:
    name: str
    address: int
    # fixed correction added to the readings, e.g. {"temperature": 0.24}
    offset: dict[str, float] = field(default_factory=dict)


# what each kind of sensor measures, i.e. what an offset may correct
METRICS = {
    "bme280": {"temperature", "humidity", "pressure"},
    "veml6030": {"lux"},
}


@dataclass
class SensorsConfig:
    interval: float = 2
    bme280: list[I2CSensorConfig] = field(default_factory=list)
    veml6030: list[I2CSensorConfig] = field(default_factory=list)


@dataclass
class RelaysConfig:
    active_high: bool = True
    pins: dict[str, int] = field(default_factory=dict)


# status LEDs, by role (growberry.status)
LED_ROLES = ("heartbeat", "ok", "warning", "error")


@dataclass
class LedsConfig:
    active_high: bool = True
    pins: dict[str, int] = field(default_factory=dict)  # role = BCM pin, in the order they sit


@dataclass
class LampConfig:
    relay: str = "lamp"
    mode: str = "auto"
    on: time = time(6, 0)
    off: time = time(0, 0)


@dataclass
class HeaterConfig:
    relay: str = "heater"
    mode: str = "off"  # auto | on | off, at start
    day: float = 24  # °C, auto mode target with the lamp on, on the mean of the climate sensors
    night: float = 20  # °C, with the lamp off
    hysteresis: float = 0.5  # °C, on under target - half of it, off over target + half
    max_temperature: float = 28  # °C on the hottest climate sensor: held off at or over


@dataclass
class FanConfig:
    pwm_channel: int = 0  # PWM0, on GPIO 18 with dtoverlay=pwm,pin=18,func=2
    tach_pin: int = 24
    inverted: bool = True  # the transistor driving the fan inverts the PWM
    mode: str = "auto"  # auto | on | off, at start
    on_speed: int = 30  # % in mode on, changed from the dashboard
    auto_speed: int = 30  # % in auto mode, while the air is humid
    humidity: float = 85  # % RH, auto: on at or over, on the mean of the climate sensors
    hysteresis: float = 5  # % RH, auto: off at or under humidity - hysteresis


@dataclass
class CameraConfig:
    enabled: bool = True
    stream_url: str = ""
    snapshot_url: str = ""
    interval: float = 300
    only_with_light: bool = True


@dataclass
class SystemConfig:
    interval: float = 30  # seconds between readings of the Pi
    max_cpu_temperature: float = 75  # °C, warning above: the Pi slows down at 80
    max_disk: float = 90  # % used, warning above


@dataclass
class StorageConfig:
    path: Path = Path("data")
    average: int = 60  # seconds of readings averaged into one stored sample
    flush_interval: float = 300


@dataclass
class Config:
    server: ServerConfig = field(default_factory=ServerConfig)
    hardware: HardwareConfig = field(default_factory=HardwareConfig)
    sensors: SensorsConfig = field(default_factory=SensorsConfig)
    relays: RelaysConfig = field(default_factory=RelaysConfig)
    leds: LedsConfig = field(default_factory=LedsConfig)
    lamp: LampConfig = field(default_factory=LampConfig)
    heater: HeaterConfig | None = None  # no [heater] section, no heater
    fan: FanConfig | None = None  # no [fan] section, no fan
    camera: CameraConfig = field(default_factory=CameraConfig)
    system: SystemConfig = field(default_factory=SystemConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)


def load(path: Path) -> Config:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    return parse(raw)


def parse(raw: dict) -> Config:
    sensors = dict(raw.get("sensors", {}))
    for kind, metrics in METRICS.items():
        sensors[kind] = [I2CSensorConfig(**s) for s in sensors.get(kind, [])]
        for s in sensors[kind]:
            if unknown := set(s.offset) - metrics:
                raise ValueError(f"sensor {s.name}: no {', '.join(sorted(unknown))} to offset")

    leds = LedsConfig(**raw.get("leds", {}))
    if unknown := set(leds.pins) - set(LED_ROLES):
        raise ValueError(f"unknown led {', '.join(sorted(unknown))}, expected {', '.join(LED_ROLES)}")

    lamp = dict(raw.get("lamp", {}))
    for key in ("on", "off"):
        if key in lamp:
            lamp[key] = time.fromisoformat(lamp[key])
    if lamp.get("mode", "auto") not in ("auto", "on", "off"):
        raise ValueError(f"invalid lamp mode: {lamp['mode']}")

    relays = RelaysConfig(**raw.get("relays", {}))
    heater = HeaterConfig(**raw["heater"]) if "heater" in raw else None
    if heater:
        if heater.relay not in relays.pins:
            raise ValueError(f"heater relay {heater.relay} not in [relays.pins]")
        if heater.mode not in ("auto", "on", "off"):
            raise ValueError(f"invalid heater mode: {heater.mode}")
        if heater.hysteresis <= 0:
            raise ValueError(f"invalid heater hysteresis: {heater.hysteresis}, expected > 0")
        for target in (heater.day, heater.night):
            if target + heater.hysteresis / 2 >= heater.max_temperature:
                raise ValueError(f"heater target {target:g} °C too close to max_temperature")

    fan = FanConfig(**raw["fan"]) if "fan" in raw else None
    if fan:
        if fan.mode not in ("auto", "on", "off"):
            raise ValueError(f"invalid fan mode: {fan.mode}")
        for speed in (fan.on_speed, fan.auto_speed):
            if not 0 <= speed <= 100:
                raise ValueError(f"invalid fan speed: {speed}, expected 0-100")
        if not 0 < fan.hysteresis < fan.humidity <= 100:
            raise ValueError(f"invalid fan humidity {fan.humidity:g}% or hysteresis {fan.hysteresis:g}%")

    storage = dict(raw.get("storage", {}))
    if "path" in storage:
        storage["path"] = Path(storage["path"])

    return Config(
        server=ServerConfig(**raw.get("server", {})),
        hardware=HardwareConfig(**raw.get("hardware", {})),
        sensors=SensorsConfig(**sensors),
        relays=relays,
        leds=leds,
        lamp=LampConfig(**lamp),
        heater=heater,
        fan=fan,
        camera=CameraConfig(**raw.get("camera", {})),
        system=SystemConfig(**raw.get("system", {})),
        storage=StorageConfig(**storage),
    )
