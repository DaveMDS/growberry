"""Service logs, for the dashboard.

On the Pi they come from the systemd journal: it holds the earlier runs of
the service too (the traceback of a crash before systemd restarted it) and
µStreamer's lines. Raspberry Pi OS keeps it in RAM, so it is lost at
reboot. With fake hardware there are no such units: the lines of this
process, kept in memory, stand in.

Under systemd each line we log starts with its syslog priority, like
`<4>`, so that the journal tells warnings from info.

Entries: {cursor, ts (seconds), unit, source (who logged it, e.g. systemd
or sudo for lines about the unit), priority (syslog, 0-7), message}.
"""

import asyncio
import json
import logging
import os
from collections import deque
from collections.abc import AsyncIterator
from subprocess import DEVNULL, PIPE

UNITS = ("growberry", "ustreamer")
WARNING = 4  # syslog priorities: 3 error, 4 warning, 6 info, 7 debug
LINE_LIMIT = 1 << 20  # bytes, for a journal entry in JSON


def priority(levelno: int) -> int:
    for level, prio in ((logging.ERROR, 3), (logging.WARNING, 4), (logging.INFO, 6)):
        if levelno >= level:
            return prio
    return 7


class JournalFormatter(logging.Formatter):
    """Every line prefixed with its syslog priority, tracebacks too; no
    time, the journal stamps it."""

    def __init__(self):
        super().__init__("%(name)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        prefix = f"<{priority(record.levelno)}>"
        return "\n".join(prefix + line for line in super().format(record).splitlines())


def to_journal() -> bool:
    """stderr goes straight to the journal: systemd names that stream in
    JOURNAL_STREAM, which children inherit even when writing elsewhere."""
    try:
        dev, ino = map(int, os.environ["JOURNAL_STREAM"].split(":"))
        st = os.fstat(2)
    except (KeyError, ValueError, OSError):
        return False
    return (st.st_dev, st.st_ino) == (dev, ino)


def setup(verbose: bool = False) -> None:
    """Log to stderr: for the journal under systemd, with the time otherwise."""
    handler = logging.StreamHandler()
    if to_journal():
        handler.setFormatter(JournalFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=[handler])

    def rename(record):  # it logs far more than errors
        record.name = "uvicorn"
        return True

    logging.getLogger("uvicorn.error").addFilter(rename)


def matches(entry: dict, unit: str | None, warnings: bool) -> bool:
    return (unit is None or entry["unit"] == unit) and (not warnings or entry["priority"] <= WARNING)


class Journal:
    """The journal of our units, through journalctl."""

    def _args(self, unit: str | None, warnings: bool) -> list[str]:
        args = ["journalctl", "--no-pager", "-o", "json"]
        for u in [unit] if unit else UNITS:
            args += ["-u", f"{u}.service"]
        if warnings:
            args += ["-p", "warning"]
        return args

    async def tail(self, n: int = 200, unit: str | None = None, warnings: bool = False,
                   before: float | None = None) -> list[dict]:
        """The last n entries (before a time), oldest first."""
        args = self._args(unit, warnings) + ["-n", str(n)]
        if before is not None:
            args += ["--until", f"@{before - 1e-6:.6f}"]
        proc = await asyncio.create_subprocess_exec(*args, stdin=DEVNULL, stdout=PIPE, stderr=PIPE, limit=LINE_LIMIT)
        out, err = await proc.communicate()
        if proc.returncode:
            raise OSError(err.decode().strip() or f"journalctl failed ({proc.returncode})")
        return [entry(json.loads(line)) for line in out.splitlines()]

    async def follow(self, unit: str | None = None, warnings: bool = False,
                     after: str | None = None) -> AsyncIterator[dict]:
        """New entries as they come, from a cursor on if given."""
        args = self._args(unit, warnings) + ["--follow"]
        args += ["--after-cursor", after] if after else ["-n", "0"]
        proc = await asyncio.create_subprocess_exec(*args, stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL, limit=LINE_LIMIT)
        try:
            while line := await proc.stdout.readline():
                yield entry(json.loads(line))
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()


def entry(raw: dict) -> dict:
    message = raw.get("MESSAGE") or ""
    if isinstance(message, list):  # not valid UTF-8: the bytes
        message = bytes(message).decode(errors="replace")
    # systemd's own lines about a unit carry it in UNIT
    unit = (raw.get("UNIT") or raw.get("_SYSTEMD_UNIT") or "").removesuffix(".service")
    return {
        "cursor": raw["__CURSOR"],
        "ts": int(raw["__REALTIME_TIMESTAMP"]) / 1e6,
        "unit": unit,
        "source": raw.get("SYSLOG_IDENTIFIER") or unit,
        "priority": int(raw.get("PRIORITY", 6)),
        "message": message,
    }


class MemoryLog(logging.Handler):
    """The lines of this process, for a PC without our units in the journal.
    Records may come from any thread."""

    def __init__(self, size: int = 1000):
        super().__init__()
        self.setFormatter(logging.Formatter("%(name)s: %(message)s"))
        self.entries: deque[dict] = deque(maxlen=size)
        self.seq = 0
        self._followers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()

    def emit(self, record: logging.LogRecord) -> None:
        self.seq += 1  # under the handler lock
        e = {"cursor": str(self.seq), "ts": record.created, "unit": "growberry", "source": "growberry",
             "priority": priority(record.levelno), "message": self.format(record)}
        self.entries.append(e)
        for loop, queue in list(self._followers):
            loop.call_soon_threadsafe(queue.put_nowait, e)

    async def tail(self, n: int = 200, unit: str | None = None, warnings: bool = False,
                   before: float | None = None) -> list[dict]:
        found = [e for e in list(self.entries)
                 if matches(e, unit, warnings) and (before is None or e["ts"] < before)]
        return found[-n:]

    async def follow(self, unit: str | None = None, warnings: bool = False,
                     after: str | None = None) -> AsyncIterator[dict]:
        if not after:
            last = self.seq  # from now on
        elif int(after) > self.seq:
            last = 0  # a cursor of an earlier run: all of this one
        else:
            last = int(after)
        queue: asyncio.Queue = asyncio.Queue()
        follower = (asyncio.get_running_loop(), queue)
        self._followers.add(follower)
        try:
            for e in list(self.entries):  # missed since the cursor
                queue.put_nowait(e)
            while True:
                e = await queue.get()
                if int(e["cursor"]) > last:
                    last = int(e["cursor"])
                    if matches(e, unit, warnings):
                        yield e
        finally:
            self._followers.discard(follower)
