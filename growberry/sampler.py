"""Periodic sensor readings.

Sensors and relays are read every `interval` seconds, the Pi itself (the
"system" sensor) every `system_interval`: every reading goes live to the
dashboard. The readings are pooled per key and stored once every `average`
seconds, in windows aligned to the clock: the mean of each metric, or the
last value of a flag (a relay state, undervoltage).
"""

import asyncio
import logging
import time

from growberry.hw import Hardware, Sensor
from growberry.live import Live
from growberry.storage import Storage

log = logging.getLogger(__name__)

FLAGS = {"on", "undervoltage"}  # metrics stored as their last value, not averaged


def summarize(key: str, values: list[float]) -> float:
    if key.split(".")[1] in FLAGS:
        return values[-1]
    return round(sum(values) / len(values), 2)


class Sampler:
    def __init__(self, hw: Hardware, storage: Storage, live: Live, interval: float,
                 system_interval: float, average: int, flush_interval: float):
        self.hw = hw
        self.storage = storage
        self.live = live
        self.interval = interval
        self.system_interval = system_interval
        self.average = average
        self.flush_interval = flush_interval
        self.failing: set[str] = set()
        self.pool: dict[str, list[float]] = {}
        self.window: int | None = None  # start of the window being pooled
        self.system: dict[str, float] = {}  # the last reading of the Pi
        self._system_at: float | None = None

    def sample(self, sensors: list[Sensor] | None = None) -> dict[str, float]:
        values = {}
        for sensor in self.hw.sensors if sensors is None else sensors:
            try:
                for metric, value in sensor.read().items():
                    values[f"{sensor.name}.{metric}"] = value
            except OSError as e:
                if sensor.name not in self.failing:
                    log.warning("sensor %s not responding: %s", sensor.name, e)
                    self.failing.add(sensor.name)
                continue
            if sensor.name in self.failing:
                log.info("sensor %s is back", sensor.name)
                self.failing.discard(sensor.name)
        for name, relay in self.hw.relays.items():
            values[f"{name}.on"] = float(relay.is_on)
        return values

    def collect(self, ts: int, values: dict[str, float]) -> None:
        """Pool a reading, storing the window before when it starts a new one."""
        window = ts - ts % self.average
        if window != self.window:
            self.store()
            self.window = window
        for key, value in values.items():
            self.pool.setdefault(key, []).append(value)

    def store(self) -> None:
        """Store the window pooled so far, and publish it for the charts."""
        if self.window is None or not self.pool:
            return
        values = {key: summarize(key, pooled) for key, pooled in self.pool.items()}
        self.pool = {}
        self.storage.add(self.window, values)
        self.live.update(sample={"ts": self.window, "values": values})

    def _system_due(self) -> bool:
        if self.hw.system is None:
            return False
        now = time.monotonic()
        if self._system_at is not None and now - self._system_at < self.system_interval:
            return False
        self._system_at = now
        return True

    async def run(self) -> None:
        last_flush = time.monotonic()
        while True:
            sensors = [s for s in self.hw.sensors if s is not self.hw.system]
            if system_due := self._system_due():
                sensors.append(self.hw.system)
            values = await asyncio.to_thread(self.sample, sensors)
            if system_due:
                self.system = {k: v for k, v in values.items() if k.startswith(f"{self.hw.system.name}.")}
            ts = int(time.time())
            self.collect(ts, values)
            # between two readings of the Pi, its last one
            self.live.update(readings={"ts": ts, "values": {**self.system, **values}})
            if system := self.hw.system:  # what is no number to store
                info = {"booted": system.booted, "network": system.network}
                if info != self.live.state.get("system"):
                    self.live.update(system=info)
            if time.monotonic() - last_flush >= self.flush_interval:
                await asyncio.to_thread(self.storage.flush)
                last_flush = time.monotonic()
            await asyncio.sleep(self.interval)
