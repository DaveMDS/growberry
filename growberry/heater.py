"""Heater: a thermostat on the climate sensors, or switched by hand.

In auto mode it keeps the mean of the climate sensors at the day target
while the lamp is on, at the night target while it is off, with some
hysteresis: on under target - hysteresis/2, off over target + hysteresis/2,
as it was in between.

Safety first, in any mode: the heater is held off while the hottest climate
sensor is at or over `max_temperature`, until it cools down `RESUME` degrees
under it, and while no fresh temperature reading comes in (sensors failing,
sampler stuck). The heater has its own thermal cut-off too, at a higher,
undeclared temperature.
"""

import asyncio
import logging
import time
from collections.abc import Callable

from growberry.config import HeaterConfig
from growberry.hw import Relay
from growberry.live import Live

log = logging.getLogger(__name__)

MODES = ("auto", "on", "off")
RESUME = 1.0  # °C under max_temperature before heating again
STALE = 30.0  # seconds without a temperature reading: held off
INTERVAL = 2.0  # seconds between checks


class Heater:
    def __init__(self, relay: Relay, config: HeaterConfig, sensors: list[str], live: Live,
                 light_on: Callable[[], bool]):
        self.relay = relay
        self.config = config
        self.keys = [f"{name}.temperature" for name in sensors]
        self.live = live
        self.light_on = light_on
        self.mode = config.mode
        self.blocked: str | None = None  # why it is held off, if it is
        self.hot = False  # reached max_temperature, not cooled down yet

    def temperatures(self, now: float) -> list[float]:
        """The climate sensors' fresh readings, none if stale."""
        readings = self.live.state.get("readings")
        if not readings or now - readings["ts"] > STALE:
            return []
        return [readings["values"][k] for k in self.keys if k in readings["values"]]

    def target(self) -> float:
        return self.config.day if self.light_on() else self.config.night

    def check(self, temps: list[float]) -> None:
        """Hold it off, or release it, from the hottest sensor."""
        limit = self.config.max_temperature
        if temps:
            t = max(temps)
            hot = t >= limit or (self.hot and t > limit - RESUME)
            if hot and not self.hot:
                log.warning("heater held off: %.1f °C, limit %g °C", t, limit)
            elif self.hot and not hot:
                log.info("heater released: %.1f °C", t)
            self.hot = hot
        self.blocked = "no temperature reading" if not temps else f"over {limit:g} °C" if self.hot else None

    def wanted(self, temps: list[float]) -> bool:
        if self.mode != "auto":
            return self.mode == "on"
        if not temps:
            return False
        mean, target, half = sum(temps) / len(temps), self.target(), self.config.hysteresis / 2
        if mean <= target - half:
            return True
        if mean >= target + half:
            return False
        return self.relay.is_on  # in the band: as it was

    def apply(self, now: float | None = None) -> None:
        temps = self.temperatures(now or time.time())
        self.check(temps)
        on = self.wanted(temps) and not self.blocked
        if on != self.relay.is_on:
            if self.mode == "auto" and temps:
                log.info("heater %s (auto, %.2f °C, target %g °C)", "on" if on else "off",
                         sum(temps) / len(temps), self.target())
            else:
                log.info("heater %s (mode %s)", "on" if on else "off", self.mode)
            self.relay.on() if on else self.relay.off()
        status = self.status()
        if status != self.live.state.get("heater"):
            self.live.update(heater=status)

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"invalid heater mode: {mode}")
        self.mode = mode
        self.apply()

    def status(self) -> dict:
        return {
            "on": self.relay.is_on,
            "mode": self.mode,
            "target": self.target(),
            "light": self.light_on(),  # which target: day or night
            "day": self.config.day,
            "night": self.config.night,
            "max_temperature": self.config.max_temperature,
            "blocked": self.blocked,
        }

    async def run(self) -> None:
        while True:
            self.apply()
            await asyncio.sleep(INTERVAL)
