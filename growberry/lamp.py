"""Grow lamp: photoperiod schedule with manual override."""

import asyncio
import logging
from datetime import datetime, time

from growberry.config import LampConfig
from growberry.hw import Relay
from growberry.live import Live

log = logging.getLogger(__name__)

MODES = ("auto", "on", "off")


def scheduled_on(now: time, on: time, off: time) -> bool:
    """True if `now` falls in the light period [on, off), which may cross midnight."""
    if on == off:
        return True  # 24/0
    if on < off:
        return on <= now < off
    return now >= on or now < off


class Lamp:
    def __init__(self, relay: Relay, config: LampConfig, live: Live):
        self.relay = relay
        self.config = config
        self.live = live
        self.mode = config.mode

    def wanted(self, now: datetime) -> bool:
        if self.mode == "auto":
            return scheduled_on(now.time(), self.config.on, self.config.off)
        return self.mode == "on"

    def apply(self, now: datetime | None = None) -> None:
        on = self.wanted(now or datetime.now())
        if on != self.relay.is_on:
            log.info("lamp %s (mode %s)", "on" if on else "off", self.mode)
            self.relay.on() if on else self.relay.off()
        status = self.status()
        if status != self.live.state.get("lamp"):
            self.live.update(lamp=status)

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"invalid lamp mode: {mode}")
        self.mode = mode
        self.apply()

    def status(self) -> dict:
        return {
            "on": self.relay.is_on,
            "mode": self.mode,
            "schedule": {"on": self.config.on.strftime("%H:%M"), "off": self.config.off.strftime("%H:%M")},
        }

    async def run(self) -> None:
        while True:
            self.apply()
            await asyncio.sleep(5)
