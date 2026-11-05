"""Fan: speed set by hand, for now."""

import logging

from growberry import hw
from growberry.live import Live

log = logging.getLogger(__name__)


class Fan:
    def __init__(self, fan: hw.Fan, speed: int, live: Live):
        self.fan = fan
        self.start_speed = speed
        self.live = live

    def apply(self) -> None:
        """Set the speed from the config, at start."""
        self.set_speed(self.start_speed)

    def set_speed(self, speed: int) -> None:
        if not 0 <= speed <= 100:
            raise ValueError(f"invalid fan speed: {speed}, expected 0-100")
        if speed != self.fan.speed:
            log.info("fan at %d%%", speed)
        self.fan.set_speed(speed)
        self.live.update(fan=self.status())

    def status(self) -> dict:
        return {"speed": self.fan.speed}
