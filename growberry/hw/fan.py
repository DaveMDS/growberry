"""4-pin PWM fan: hardware PWM through sysfs, tachometer on a GPIO pin.

The PWM needs `dtoverlay=pwm,pin=18,func=2` in /boot/firmware/config.txt.
The circuit (docs/fan-circuit.html) drives the fan PWM input with an NPN transistor,
which inverts it: GPIO high = fan input low. The tachometer reaches the
GPIO through a second transistor, pulled up by the internal pull-up.
"""

import time
from pathlib import Path

from gpiozero import DigitalInputDevice

PERIOD_NS = 40_000  # 25 kHz, as the Intel 4-wire fan spec wants
PULSES_PER_REV = 2


class PwmFan:
    def __init__(self, name: str, channel: int, tach_pin: int, inverted: bool = True, chip: int = 0,
                 sysfs: Path = Path("/sys/class/pwm")):  # a fake tree in the tests
        self.name = name
        self.inverted = inverted
        root = sysfs / f"pwmchip{chip}"
        if not root.exists():
            raise OSError(f"no {root}: add dtoverlay=pwm,pin=18,func=2 to /boot/firmware/config.txt")
        self._pwm = root / f"pwm{channel}"
        if not self._pwm.exists():
            (root / "export").write_text(f"{channel}\n")
        self._setup_period()
        self.speed = 0
        self.set_speed(0)
        self._write("enable", 1)
        self._pulses = 0
        self._last = (time.monotonic(), 0)
        self._tach = DigitalInputDevice(tach_pin, pull_up=True)
        self._tach.when_activated = self._pulse

    def _write(self, attr: str, value: int) -> None:
        (self._pwm / attr).write_text(f"{value}\n")

    def _setup_period(self) -> None:
        # udev hands the new channel to the gpio group shortly after the export
        for _ in range(50):
            try:
                if int((self._pwm / "period").read_text()) != PERIOD_NS:
                    self._write("period", PERIOD_NS)
                return
            except (FileNotFoundError, PermissionError):
                time.sleep(0.1)
        self._write("period", PERIOD_NS)

    def _pulse(self) -> None:
        self._pulses += 1

    def set_speed(self, speed: int) -> None:
        duty = 100 - speed if self.inverted else speed
        self._write("duty_cycle", PERIOD_NS * duty // 100)
        self.speed = speed

    def read(self) -> dict[str, float]:
        """Speed as set, rpm from the pulses counted since the last read."""
        now, pulses = time.monotonic(), self._pulses
        then, before = self._last
        self._last = (now, pulses)
        rpm = (pulses - before) / (now - then) * 60 / PULSES_PER_REV
        return {"speed": float(self.speed), "rpm": float(round(rpm))}

    def close(self) -> None:
        # stopped, with the PWM left running: disabled, its output would
        # idle low, which the inverting circuit turns into full speed
        self.set_speed(0)
        self._tach.close()
