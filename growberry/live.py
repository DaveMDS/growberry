"""Latest known state, pushed to web clients as it changes."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager


class Live:
    def __init__(self):
        self.state: dict = {}
        self._subscribers: set[asyncio.Queue] = set()
        self.closed = asyncio.Event()  # set by close(), for other streams

    def update(self, **changes) -> None:
        self.state.update(changes)
        for queue in self._subscribers:
            queue.put_nowait(changes)

    def close(self) -> None:
        """Tell every subscriber to stop: they receive None."""
        self.closed.set()
        for queue in self._subscribers:
            queue.put_nowait(None)

    @contextmanager
    def subscribe(self) -> Iterator[asyncio.Queue]:
        """A queue receiving the full state first, then every change,
        then None on close()."""
        queue: asyncio.Queue = asyncio.Queue()
        queue.put_nowait(dict(self.state))
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)

    def fresh(self, keys: list[str], now: float, max_age: float) -> list[float]:
        """The latest readings of these keys, none if older than max_age
        seconds (sensors failing, sampler stuck)."""
        readings = self.state.get("readings")
        if not readings or now - readings["ts"] > max_age:
            return []
        return [readings["values"][k] for k in keys if k in readings["values"]]
