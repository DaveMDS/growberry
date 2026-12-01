"""Fan: driven by the humidity, or set by hand.

In auto mode it runs at `auto_speed` while the mean humidity of the climate
sensors is high: on at or over `humidity`, off at or under `humidity -
hysteresis`, as it was in between. Without fresh humidity readings it stops.
In mode on it runs at `on_speed`, set from the dashboard; in mode off it
stops.
"""

import asyncio
import logging
import time

from growberry import hw
from growberry.config import FanConfig
from growberry.live import Live

log = logging.getLogger(__name__)

MODES = ("auto", "on", "off")
STALE = 30.0  # seconds without a humidity reading: stopped, in auto
INTERVAL = 2.0  # seconds between checks


class Fan:
    def __init__(self, fan: hw.Fan, config: FanConfig, sensors: list[str], live: Live):
        self.fan = fan
        self.config = config
        self.keys = [f"{name}.humidity" for name in sensors]
        self.live = live
        self.mode = config.mode
        self.on_speed = config.on_speed
        self.blocked: str | None = None  # why auto cannot decide, if it cannot

    def wanted(self, humidities: list[float]) -> int:
        if self.mode != "auto":
            return self.on_speed if self.mode == "on" else 0
        if not humidities:
            return 0
        mean, limit = sum(humidities) / len(humidities), self.config.humidity
        if mean >= limit:
            return self.config.auto_speed
        if mean <= limit - self.config.hysteresis:
            return 0
        return self.config.auto_speed if self.fan.speed else 0  # in the band: as it was

    def apply(self, now: float | None = None) -> None:
        humidities = self.live.fresh(self.keys, now or time.time(), STALE)
        self.blocked = "no humidity reading" if self.mode == "auto" and not humidities else None
        speed = self.wanted(humidities)
        if speed != self.fan.speed:
            if self.mode == "auto" and humidities:
                limit = self.config.humidity
                log.info("fan at %d%% (auto, %.1f%% RH, on at %g%%, off at %g%%)", speed,
                         sum(humidities) / len(humidities), limit, limit - self.config.hysteresis)
            else:
                log.info("fan at %d%% (mode %s)", speed, self.mode)
            self.fan.set_speed(speed)
        status = self.status()
        if status != self.live.state.get("fan"):
            self.live.update(fan=status)

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"invalid fan mode: {mode}")
        self.mode = mode
        self.apply()

    def set_speed(self, speed: int) -> None:
        """The speed in mode on."""
        if not 0 <= speed <= 100:
            raise ValueError(f"invalid fan speed: {speed}, expected 0-100")
        self.on_speed = speed
        self.apply()

    def status(self) -> dict:
        return {
            "speed": self.fan.speed,
            "mode": self.mode,
            "on_speed": self.on_speed,
            "auto_speed": self.config.auto_speed,
            "humidity": self.config.humidity,
            "hysteresis": self.config.hysteresis,
            "blocked": self.blocked,
        }

    async def run(self) -> None:
        while True:
            self.apply()
            await asyncio.sleep(INTERVAL)
