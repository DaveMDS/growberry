"""Timelapse camera: frames on disk, day listing, snapshot grabbing."""

import logging
from datetime import datetime

import httpx
import pytest

from growberry import camera as camera_module
from growberry.camera import Camera
from growberry.config import CameraConfig
from growberry.live import Live

pytestmark = pytest.mark.anyio

JPEG = b"\xff\xd8 not really a jpeg \xff\xd9"
CONFIG = CameraConfig(snapshot_url="http://camera/snapshot", interval=60)


def frame(root, day: str, hhmmss: str):
    path = root / day / f"{hhmmss}.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(JPEG)
    return path


def make_camera(root, light=True, fake=True, config=CONFIG) -> Camera:
    return Camera(config, root, Live(), light_on=lambda: light, fake=fake)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "snapshots"


def ts(day: str, hhmmss: str) -> int:
    return int(datetime.strptime(day + hhmmss, "%Y-%m-%d%H%M%S").timestamp())


def test_days(root):
    for hhmmss in ("060000", "060500", "061000"):
        frame(root, "2026-10-19", hhmmss)
    frame(root, "2026-10-20", "070000")
    frame(root, "2026-10-18", "070000")
    (root / "2026-10-17").mkdir()  # empty day
    (root / "videos").mkdir()  # not a day
    (root / "2026-10-18" / "notes.txt").write_text("not a frame")
    assert make_camera(root).days() == [
        {"day": "2026-10-20", "count": 1},
        {"day": "2026-10-19", "count": 3},
        {"day": "2026-10-18", "count": 1},
    ]


def test_no_frames_at_all(tmp_path):
    cam = make_camera(tmp_path / "missing")
    assert cam.days() == []
    assert cam.frames("2026-10-20") == []
    assert cam.latest() is None


def test_frames(root):
    for hhmmss in ("120000", "060000", "235959"):
        frame(root, "2026-10-19", hhmmss)
    assert make_camera(root).frames("2026-10-19") == [
        {"ts": ts("2026-10-19", "060000"), "url": "/snapshots/2026-10-19/060000.jpg"},
        {"ts": ts("2026-10-19", "120000"), "url": "/snapshots/2026-10-19/120000.jpg"},
        {"ts": ts("2026-10-19", "235959"), "url": "/snapshots/2026-10-19/235959.jpg"},
    ]


@pytest.mark.parametrize("day", ["../etc", "2026-10-1", "2026/10/19", "today", "2026-10-19/..", ""])
def test_frames_invalid_day(root, day):
    with pytest.raises(ValueError):
        make_camera(root).frames(day)


def test_latest_frame_published_at_start(root):
    frame(root, "2026-10-19", "235000")
    frame(root, "2026-10-20", "061500")
    cam = make_camera(root)
    assert cam.live.state["snapshot"] == {
        "ts": ts("2026-10-20", "061500"), "url": "/snapshots/2026-10-20/061500.jpg",
    }


@pytest.fixture
def grabbed(monkeypatch):
    """Replace the camera grab: count calls, return JPEG or raise."""
    calls = []

    def patch(error=None):
        async def grab(self):
            calls.append(1)
            if error:
                raise error
            return JPEG

        monkeypatch.setattr(Camera, "grab", grab)
        return calls

    return patch


async def test_shoot(root, grabbed):
    grabbed()
    cam = make_camera(root)
    path = await cam.shoot()
    assert path.read_bytes() == JPEG
    day, name = path.parent.name, path.name
    assert path.parent.parent == root and len(name) == len("HHMMSS.jpg")
    assert cam.live.state["snapshot"] == {"ts": ts(day, path.stem), "url": f"/snapshots/{day}/{name}"}
    assert cam.days() == [{"day": day, "count": 1}]


@pytest.mark.parametrize("light, only_with_light, shots", [
    (True, True, 1),
    (False, True, 0),
    (False, False, 1),
])
async def test_run_only_with_light(root, grabbed, one_round, light, only_with_light, shots):
    calls = grabbed()
    stop = one_round(camera_module)
    config = CameraConfig(interval=60, only_with_light=only_with_light)
    with pytest.raises(stop):
        await make_camera(root, light=light, config=config).run()
    assert len(calls) == shots
    assert len(list(root.glob("*/*.jpg"))) == shots


async def test_run_survives_camera_errors(root, grabbed, one_round, caplog):
    grabbed(OSError("camera offline"))
    stop = one_round(camera_module)
    with caplog.at_level(logging.WARNING), pytest.raises(stop):
        await make_camera(root).run()
    assert "snapshot failed: camera offline" in caplog.text
    assert not root.exists() or not list(root.glob("*/*.jpg"))


@pytest.fixture
def rounds(monkeypatch):
    """Let the camera loop run n rounds, recording its sleeps."""

    def patch(n):
        delays = []

        async def sleep(delay):
            delays.append(delay)
            if len(delays) == n:
                raise Stop

        monkeypatch.setattr(camera_module.asyncio, "sleep", sleep)
        return delays

    return patch


class Stop(Exception):
    pass


async def test_failing_after_two_failures_in_a_row(root, grabbed, rounds, caplog):
    grabbed(OSError("camera offline"))
    cam = make_camera(root)
    delays = rounds(1)
    with caplog.at_level(logging.WARNING), pytest.raises(Stop):
        await cam.run()
    assert not cam.failing  # one may be a hiccup, e.g. at boot
    assert delays == [camera_module.RETRY]  # retried soon
    delays = rounds(2)
    with caplog.at_level(logging.WARNING), pytest.raises(Stop):
        await cam.run()
    assert cam.failing and cam.failures == 3
    assert caplog.text.count("snapshot failed") == 1  # logged once


async def test_camera_back(root, grabbed, rounds, caplog):
    cam = make_camera(root)
    cam.failures = 2
    calls = grabbed()
    delays = rounds(1)
    with caplog.at_level(logging.INFO), pytest.raises(Stop):
        await cam.run()
    assert not cam.failing and cam.failures == 0
    assert len(calls) == 1 and delays == [CONFIG.interval]
    assert "camera is back" in caplog.text


async def test_lamp_off_checks_a_failing_camera(root, grabbed, rounds):
    calls = grabbed()
    cam = make_camera(root, light=False)
    cam.failures = 1
    rounds(2)
    with pytest.raises(Stop):
        await cam.run()
    assert len(calls) == 1  # once back, no more grabs in the dark
    assert cam.failures == 0
    assert not root.exists() or not list(root.glob("*/*.jpg"))  # no frames


@pytest.fixture
def ustreamer(monkeypatch):
    """Route the camera's HTTP requests to a handler."""

    def patch(handler):
        client = httpx.AsyncClient
        monkeypatch.setattr(camera_module.httpx, "AsyncClient",
                            lambda **kw: client(transport=httpx.MockTransport(handler), **kw))

    return patch


async def test_grab_from_ustreamer(root, ustreamer):
    def handler(request):
        assert str(request.url) == CONFIG.snapshot_url
        return httpx.Response(200, content=JPEG, headers={"X-UStreamer-Online": "true"})

    ustreamer(handler)
    assert await make_camera(root, fake=False).grab() == JPEG


async def test_grab_camera_offline(root, ustreamer):
    # without frames from the webcam µStreamer serves a placeholder image
    ustreamer(lambda request: httpx.Response(200, content=b"placeholder", headers={"X-UStreamer-Online": "false"}))
    with pytest.raises(OSError, match="offline"):
        await make_camera(root, fake=False).grab()


async def test_grab_http_error(root, ustreamer):
    ustreamer(lambda request: httpx.Response(503))
    with pytest.raises(httpx.HTTPStatusError):
        await make_camera(root, fake=False).grab()


async def test_fake_grab_is_a_jpeg(root):
    pytest.importorskip("PIL")
    data = await make_camera(root).grab()
    assert data[:2] == b"\xff\xd8" and data[-2:] == b"\xff\xd9"
