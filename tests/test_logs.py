"""Logs: journal entries, priorities for the journal, the in-memory stand-in."""

import asyncio
import json
import logging
import os
import sys
import threading

import pytest

from growberry import logs
from growberry.logs import Journal, JournalFormatter, MemoryLog

pytestmark = pytest.mark.anyio


def raw(n, message="hello", unit="growberry.service", priority="6", **fields):
    return {"__CURSOR": f"c{n}", "__REALTIME_TIMESTAMP": str(1_792_600_000_000_000 + n),
            "_SYSTEMD_UNIT": unit, "SYSLOG_IDENTIFIER": "growberry", "PRIORITY": priority,
            "MESSAGE": message, **fields}


@pytest.mark.parametrize("level, prio", [
    (logging.CRITICAL, 3), (logging.ERROR, 3), (logging.WARNING, 4), (logging.INFO, 6), (logging.DEBUG, 7),
])
def test_priority(level, prio):
    assert logs.priority(level) == prio


def test_journal_formatter_prefixes_every_line():
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord("growberry.x", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
    lines = JournalFormatter().format(record).splitlines()
    assert lines[0] == "<3>growberry.x: failed"
    assert len(lines) > 2 and all(line.startswith("<3>") for line in lines)  # the traceback too
    assert lines[-1] == "<3>ValueError: boom"


def test_to_journal(monkeypatch):
    st = os.fstat(2)
    monkeypatch.delenv("JOURNAL_STREAM", raising=False)
    assert not logs.to_journal()
    monkeypatch.setenv("JOURNAL_STREAM", f"{st.st_dev}:{st.st_ino}")
    assert logs.to_journal()
    # inherited by a child of a systemd service, but writing elsewhere
    monkeypatch.setenv("JOURNAL_STREAM", f"{st.st_dev}:{st.st_ino + 1}")
    assert not logs.to_journal()


def test_entry():
    e = logs.entry(raw(1, priority="4"))
    assert e == {"cursor": "c1", "ts": 1_792_600_000.000001, "unit": "growberry", "source": "growberry",
                 "priority": 4, "message": "hello"}


def test_entry_of_systemd_about_a_unit():
    e = logs.entry(raw(1, "Started growberry.service", unit="init.scope", UNIT="growberry.service",
                       SYSLOG_IDENTIFIER="systemd"))
    assert (e["unit"], e["source"]) == ("growberry", "systemd")


def test_entry_odd_messages():
    assert logs.entry(raw(1, list("caffè".encode())))["message"] == "caffè"  # bytes, not valid UTF-8 as a whole
    assert logs.entry(raw(1, None))["message"] == ""


@pytest.fixture
def journalctl(monkeypatch):
    """Run a shell script instead of journalctl, recording the arguments."""

    def patch(script):
        calls = []
        real = asyncio.create_subprocess_exec

        async def exec_(*args, **kwargs):
            calls.append(args)
            return await real("sh", "-c", script, **kwargs)

        monkeypatch.setattr(logs.asyncio, "create_subprocess_exec", exec_)
        return calls

    return patch


def echo(*entries):
    return "; ".join(f"echo '{json.dumps(e)}'" for e in entries)


async def test_journal_tail(journalctl):
    calls = journalctl(echo(raw(1), raw(2, "world")))
    entries = await Journal().tail(50, unit="growberry", warnings=True, before=1_792_600_000.5)
    assert [e["message"] for e in entries] == ["hello", "world"]
    assert calls == [("journalctl", "--no-pager", "-o", "json", "-u", "growberry.service", "-p", "warning",
                      "-n", "50", "--until", "@1792600000.499999")]


async def test_journal_tail_all_units(journalctl):
    calls = journalctl("true")
    assert await Journal().tail() == []
    assert calls[0][4:8] == ("-u", "growberry.service", "-u", "ustreamer.service")


async def test_journal_tail_error(journalctl):
    journalctl("echo 'No journal files were found.' >&2; exit 1")
    with pytest.raises(OSError, match="No journal files"):
        await Journal().tail()


async def test_journal_follow(journalctl):
    calls = journalctl(echo(raw(3), raw(4)) + "; exec sleep 30")
    follow = Journal().follow(after="c2")
    assert [(await anext(follow))["cursor"] for _ in range(2)] == ["c3", "c4"]
    await follow.aclose()  # kills journalctl, no 30 s wait
    assert calls[0][-3:] == ("--follow", "--after-cursor", "c2")


@pytest.fixture
def memory():
    log = MemoryLog(size=5)
    logger = logging.getLogger("growberry.test")
    logger.addHandler(log)
    logger.setLevel(logging.INFO)
    yield log, logger
    logger.removeHandler(log)


async def test_memory_tail(memory):
    log, logger = memory
    for i in range(6):
        (logger.warning if i % 2 else logger.info)("line %d", i)
    entries = await log.tail()
    assert [e["message"] for e in entries] == [f"growberry.test: line {i}" for i in range(1, 6)]  # 5 kept
    assert [e["cursor"] for e in await log.tail(warnings=True)] == ["2", "4", "6"]
    assert [e["cursor"] for e in await log.tail(2)] == ["5", "6"]
    assert [e["cursor"] for e in await log.tail(before=entries[2]["ts"])] == ["2", "3"]
    assert await log.tail(unit="ustreamer") == []


async def test_memory_follow(memory):
    log, logger = memory
    logger.info("before")
    logger.info("missed")
    follow = log.follow(after="1")
    assert (await anext(follow))["message"].endswith("missed")
    thread = threading.Thread(target=logger.warning, args=("from a thread",))
    thread.start()
    thread.join()
    assert (await asyncio.wait_for(anext(follow), 1))["message"].endswith("from a thread")
    await follow.aclose()
    assert not log._followers


async def test_memory_follow_after_a_restart(memory):
    log, logger = memory
    logger.info("new run")
    follow = log.follow(warnings=True, after="99")  # a cursor of the previous run
    logger.info("info")
    logger.warning("warning")
    assert (await asyncio.wait_for(anext(follow), 1))["message"].endswith("warning")
    await follow.aclose()
