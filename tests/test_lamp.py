"""Lamp: photoperiod schedule and manual override."""

from datetime import datetime, time

import pytest

from growberry import lamp as lamp_module
from growberry.config import LampConfig
from growberry.hw.fake import FakeRelay
from growberry.lamp import Lamp, scheduled_on
from growberry.live import Live


def t(hhmm: str) -> time:
    return time.fromisoformat(hhmm)


@pytest.mark.parametrize("on, off, now, lit", [
    # same day 06:00 -> 22:00
    ("06:00", "22:00", "05:59", False),
    ("06:00", "22:00", "06:00", True),  # on is included
    ("06:00", "22:00", "12:00", True),
    ("06:00", "22:00", "21:59", True),
    ("06:00", "22:00", "22:00", False),  # off is excluded
    ("06:00", "22:00", "23:30", False),
    # across midnight 18:00 -> 06:00
    ("18:00", "06:00", "17:59", False),
    ("18:00", "06:00", "18:00", True),
    ("18:00", "06:00", "23:59", True),
    ("18:00", "06:00", "00:00", True),
    ("18:00", "06:00", "05:59", True),
    ("18:00", "06:00", "06:00", False),
    ("18:00", "06:00", "12:00", False),
    # 18/6 ending at midnight, the default
    ("06:00", "00:00", "23:59", True),
    ("06:00", "00:00", "00:00", False),
    ("06:00", "00:00", "05:59", False),
    # on == off: always on (24/0)
    ("08:00", "08:00", "03:00", True),
    ("08:00", "08:00", "08:00", True),
])
def test_scheduled_on(on, off, now, lit):
    assert scheduled_on(t(now), t(on), t(off)) is lit


class RecordingLive(Live):
    def __init__(self):
        super().__init__()
        self.updates = []

    def update(self, **changes):
        self.updates.append(changes)
        super().update(**changes)


class CountingRelay(FakeRelay):
    switches = 0

    def on(self):
        self.switches += 1
        super().on()

    def off(self):
        self.switches += 1
        super().off()


@pytest.fixture
def lamp():
    config = LampConfig(mode="auto", on=t("18:00"), off=t("06:00"))
    return Lamp(CountingRelay("lamp"), config, RecordingLive())


def at(hhmm: str) -> datetime:
    return datetime.combine(datetime(2026, 10, 20), t(hhmm))


def test_auto_follows_schedule(lamp):
    lamp.apply(at("17:00"))
    assert not lamp.relay.is_on
    lamp.apply(at("18:00"))
    assert lamp.relay.is_on
    lamp.apply(at("02:00"))
    assert lamp.relay.is_on
    lamp.apply(at("06:00"))
    assert not lamp.relay.is_on


def test_relay_switched_only_on_change(lamp):
    for hhmm in ("19:00", "20:00", "21:00", "05:00"):
        lamp.apply(at(hhmm))
    assert lamp.relay.switches == 1
    lamp.apply(at("07:00"))
    lamp.apply(at("08:00"))
    assert lamp.relay.switches == 2


def test_live_status_published_on_change(lamp):
    lamp.apply(at("12:00"))
    lamp.apply(at("13:00"))
    lamp.apply(at("18:30"))
    statuses = [u["lamp"] for u in lamp.live.updates]
    assert [s["on"] for s in statuses] == [False, True]
    assert statuses[-1] == {"on": True, "mode": "auto", "schedule": {"on": "18:00", "off": "06:00"}}
    assert lamp.live.state["lamp"] == statuses[-1]


def test_manual_override(lamp):
    lamp.apply(at("12:00"))  # off by schedule
    lamp.set_mode("on")
    assert lamp.relay.is_on and lamp.status()["mode"] == "on"
    lamp.apply(at("12:05"))
    assert lamp.relay.is_on  # the schedule does not take over
    lamp.set_mode("off")
    assert not lamp.relay.is_on
    lamp.apply(at("20:00"))
    assert not lamp.relay.is_on


def test_back_to_auto_applies_schedule_now(lamp, monkeypatch):
    class Noon(datetime):
        @classmethod
        def now(cls, tz=None):
            return at("12:00")

    monkeypatch.setattr(lamp_module, "datetime", Noon)
    lamp.set_mode("on")
    assert lamp.relay.is_on
    lamp.set_mode("auto")
    assert not lamp.relay.is_on  # 12:00 is outside 18:00 -> 06:00


def test_invalid_mode(lamp):
    lamp.set_mode("on")
    with pytest.raises(ValueError):
        lamp.set_mode("dim")
    assert lamp.mode == "on"
