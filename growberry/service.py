"""The whole Growberry service: hardware, storage and background loops."""

import asyncio
import logging

from growberry import hw, logs
from growberry.camera import Camera
from growberry.config import Config
from growberry.fan import Fan
from growberry.heater import Heater
from growberry.lamp import Lamp
from growberry.live import Live
from growberry.plants import Plants
from growberry.sampler import Sampler
from growberry.status import Problem, Status
from growberry.storage import Storage

log = logging.getLogger(__name__)


class Growberry:
    def __init__(self, config: Config):
        self.config = config
        self.live = Live()
        self.hw = hw.build(config)
        data = config.storage.path
        self.storage = Storage(data / "growberry.db")
        self.plants = Plants(self.storage.db, self.storage.lock, self.live)
        self.sampler = Sampler(self.hw, self.storage, self.live, config.sensors.interval,
                               config.system.interval, config.storage.average, config.storage.flush_interval)
        self.lamp = Lamp(self.hw.relays[config.lamp.relay], config.lamp, self.live)
        self.heater = None
        if config.heater:
            self.heater = Heater(self.hw.relays[config.heater.relay], config.heater,
                                 [s.name for s in config.sensors.bme280], self.live,
                                 light_on=lambda: self.lamp.relay.is_on)
        self.fan = None
        if self.hw.fan:
            self.fan = Fan(self.hw.fan, config.fan, [s.name for s in config.sensors.bme280], self.live)
        self.camera = None
        if config.camera.enabled:
            self.camera = Camera(config.camera, data / "snapshots", self.live,
                                 light_on=lambda: self.lamp.relay.is_on, fake=config.hardware.fake)
        self.logs = logs.MemoryLog() if config.hardware.fake else logs.Journal()
        self.status = Status(self.hw.leds, self.problems, self.live)
        self.crashed: list[str] = []
        self._tasks: list[asyncio.Task] = []
        self.loop: asyncio.AbstractEventLoop | None = None

    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        if isinstance(self.logs, logs.MemoryLog):
            logging.getLogger().addHandler(self.logs)
        self.lamp.apply()
        loops = {"lamp": self.lamp.run(), "sampler": self.sampler.run(), "status": self.status.run()}
        if self.heater:
            loops["heater"] = self.heater.run()
        if self.fan:
            loops["fan"] = self.fan.run()
        if self.camera:
            loops["camera"] = self.camera.run()
        self._tasks = [asyncio.create_task(self._guard(name, loop)) for name, loop in loops.items()]

    async def _guard(self, name: str, loop) -> None:
        try:
            await loop
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("%s loop crashed", name)
            self.crashed.append(name)
            raise

    def problems(self) -> list[Problem]:
        found = [("error", f"{name} loop crashed") for name in self.crashed]
        found += [("error", f"sensor {name} not responding") for name in sorted(self.sampler.failing)]
        if self.lamp.mode != "auto":
            found.append(("warning", f"lamp forced {self.lamp.mode}"))
        if self.heater and self.heater.mode == "on":
            held = self.heater.blocked
            found.append(("warning", f"heater on, held off: {held}" if held else "heater forced on"))
        elif self.heater and self.heater.mode == "auto" and self.heater.hot:
            found.append(("warning", f"heater held off: {self.heater.blocked}"))
        if self.fan and self.fan.mode != "auto":
            found.append(("warning", f"fan forced {self.fan.mode}"))
        if self.camera and self.camera.failing:
            found.append(("warning", "camera not responding"))
        return found + self.system_problems()

    def system_problems(self) -> list[Problem]:
        system, limits = self.hw.system, self.config.system
        if not system:
            return []
        values = self.live.state.get("readings", {}).get("values", {})
        found = []
        if values.get("system.undervoltage"):
            found.append(("error", "undervoltage: the power supply is too weak"))
        elif system.undervoltage_seen:
            found.append(("warning", "undervoltage since boot"))
        if (t := values.get("system.temperature")) is not None and t > limits.max_cpu_temperature:
            found.append(("warning", f"CPU at {t:.0f} °C"))
        if (disk := values.get("system.disk")) is not None and disk > limits.max_disk:
            found.append(("warning", f"disk {disk:.0f}% full"))
        return found

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self.sampler.store()  # the window pooled so far
        self.storage.close()
        self.hw.close()
        if isinstance(self.logs, logs.MemoryLog):
            logging.getLogger().removeHandler(self.logs)
