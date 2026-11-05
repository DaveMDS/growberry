"""Status LEDs on GPIO pins, with their own resistors."""

from gpiozero import LED


class GpioLed:
    def __init__(self, name: str, pin: int, active_high: bool = True):
        self.name = name
        self._dev = LED(pin, active_high=active_high, initial_value=False)

    @property
    def is_on(self) -> bool:
        return bool(self._dev.value)

    def on(self) -> None:
        self._dev.on()

    def off(self) -> None:
        self._dev.off()

    def close(self) -> None:
        self._dev.off()
        self._dev.close()
