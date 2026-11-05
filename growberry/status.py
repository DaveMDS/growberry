"""Health of the service in three levels, shown by the LEDs and the dashboard.

The problems found are ranked ok < warning < error; the worst one lights
its LED of the traffic light. A heartbeat LED blinks at 0.5 Hz as long as the
event loop runs: if it stops, the service is stuck or gone. At startup a
light runs back and forth along the row for a few seconds, KITT style.
Every LED is optional.
"""

import asyncio
import itertools
from collections.abc import Callable

from growberry.hw import Led
from growberry.live import Live

LEVELS = ("ok", "warning", "error")  # best to worst
BEAT = 1.0  # seconds on, then as many off: 0.5 Hz
SWEEP = 5.0  # seconds of the startup sweep
SWEEP_STEP = 0.2  # seconds on each LED

Problem = tuple[str, str]  # (level, what is wrong)


def worst(problems: list[Problem]) -> str:
    return max((level for level, _ in problems), key=LEVELS.index, default="ok")


class Status:
    def __init__(self, leds: dict[str, Led], check: Callable[[], list[Problem]], live: Live):
        self.leds = leds
        self.check = check
        self.live = live

    def update(self) -> str:
        """Look for problems, publish them if changed, return the worst level."""
        problems = self.check()
        status = {"level": worst(problems), "problems": [{"level": lv, "text": t} for lv, t in problems]}
        if status != self.live.state.get("status"):
            self.live.update(status=status)
        return status["level"]

    def light(self, level: str) -> None:
        for name in LEVELS:
            if led := self.leds.get(name):
                led.on() if name == level else led.off()

    async def sweep(self, seconds: float = SWEEP) -> None:
        row = list(self.leds.values())
        path = row + row[-2:0:-1]  # 0 1 2 3 2 1, then again
        for led in itertools.islice(itertools.cycle(path), int(seconds / SWEEP_STEP)):
            led.on()
            await asyncio.sleep(SWEEP_STEP)
            led.off()

    async def run(self) -> None:
        self.update()
        await self.sweep()
        heartbeat = self.leds.get("heartbeat")
        beat = False
        while True:
            self.light(self.update())
            if heartbeat:
                beat = not beat
                heartbeat.on() if beat else heartbeat.off()
            await asyncio.sleep(BEAT)
