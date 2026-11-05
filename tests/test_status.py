"""Status: problems ranked in three levels, shown by the LEDs."""

import pytest

from growberry import status as status_module
from growberry.hw.fake import FakeLed
from growberry.live import Live
from growberry.status import Status, worst

pytestmark = pytest.mark.anyio

ROLES = ("heartbeat", "ok", "warning", "error")


class Led(FakeLed):
    """Records when it is switched on, in a log shared by the row."""

    def __init__(self, name, log):
        super().__init__(name)
        self.log = log

    def on(self):
        super().on()
        self.log.append(self.name)


def make_status(problems, roles=ROLES):
    log = []
    leds = {name: Led(name, log) for name in roles}
    return Status(leds, lambda: problems, Live()), log


class Stop(Exception):
    pass


def lit(status):
    return [name for name, led in status.leds.items() if led.is_on]


@pytest.mark.parametrize("levels, level", [
    ([], "ok"),
    (["warning"], "warning"),
    (["error", "warning"], "error"),
    (["warning", "error", "warning"], "error"),
])
def test_worst(levels, level):
    assert worst([(lv, "something") for lv in levels]) == level


def test_update_publishes_changes():
    problems = []
    status, _ = make_status(problems)
    assert status.update() == "ok"
    assert status.live.state["status"] == {"level": "ok", "problems": []}
    problems.append(("warning", "lamp forced on"))
    assert status.update() == "warning"
    assert status.live.state["status"] == {
        "level": "warning", "problems": [{"level": "warning", "text": "lamp forced on"}],
    }


def test_light_one_level():
    status, _ = make_status([])
    status.light("warning")
    assert lit(status) == ["warning"]
    status.light("ok")
    assert lit(status) == ["ok"]


def test_light_without_leds():
    status, _ = make_status([], roles=("heartbeat",))
    status.light("error")
    assert lit(status) == []


@pytest.fixture
def no_sleep(monkeypatch):
    async def sleep(_):
        pass

    monkeypatch.setattr(status_module.asyncio, "sleep", sleep)


async def test_sweep_back_and_forth(no_sleep):
    status, log = make_status([])
    await status.sweep(seconds=8 * status_module.SWEEP_STEP)
    assert log == ["heartbeat", "ok", "warning", "error", "warning", "ok", "heartbeat", "ok"]
    assert lit(status) == []


async def test_sweep_short_rows(no_sleep):
    status, log = make_status([], roles=("ok", "error"))
    await status.sweep(seconds=4 * status_module.SWEEP_STEP)
    assert log == ["ok", "error", "ok", "error"]
    status, log = make_status([], roles=())
    await status.sweep()
    assert log == []


async def test_run_heartbeat_and_traffic_light(monkeypatch):
    status, _ = make_status([("error", "sensor top not responding")])

    async def no_sweep(self, seconds=0):
        pass

    states = []

    async def sleep(_):
        states.append(lit(status))
        if len(states) == 4:
            raise Stop

    monkeypatch.setattr(Status, "sweep", no_sweep)
    monkeypatch.setattr(status_module.asyncio, "sleep", sleep)
    with pytest.raises(Stop):
        await status.run()
    assert states == [["heartbeat", "error"], ["error"], ["heartbeat", "error"], ["error"]]
