"""Timelapse frames, taken from µStreamer's snapshot endpoint.

µStreamer owns the webcam and serves the live MJPEG stream; here we just
grab a still every `interval` seconds into <storage>/snapshots/<day>/.
"""

import asyncio
import io
import logging
import math
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import httpx

from growberry.config import CameraConfig
from growberry.live import Live

log = logging.getLogger(__name__)

DAY = re.compile(r"\d{4}-\d{2}-\d{2}")  # one directory of frames per day
RETRY = 30  # seconds before trying again after a failed snapshot


class Camera:
    def __init__(self, config: CameraConfig, root: Path, live: Live,
                 light_on: Callable[[], bool], fake: bool = False):
        self.config = config
        self.root = root
        self.live = live
        self.light_on = light_on
        self.fake = fake
        self.failures = 0  # in a row
        latest = self.latest()
        if latest:
            self.live.update(snapshot=self._info(latest))

    @property
    def failing(self) -> bool:
        # one failure may be a hiccup, e.g. µStreamer still starting at boot
        return self.failures >= 2

    def latest(self) -> Path | None:
        return max(self.root.glob("*/*.jpg"), default=None)

    def days(self) -> list[dict]:
        """Days with frames, newest first."""
        dirs = sorted((d for d in self.root.glob("*") if DAY.fullmatch(d.name)), reverse=True)
        counts = ((d.name, sum(1 for _ in d.glob("*.jpg"))) for d in dirs)
        return [{"day": day, "count": n} for day, n in counts if n]

    def frames(self, day: str) -> list[dict]:
        """The frames of a day (YYYY-MM-DD), oldest first."""
        if not DAY.fullmatch(day):
            raise ValueError(f"invalid day: {day}")
        return [self._info(p) for p in sorted((self.root / day).glob("*.jpg"))]

    async def grab(self) -> bytes:
        if self.fake:
            return await asyncio.to_thread(fake_frame, datetime.now())
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(self.config.snapshot_url)
            r.raise_for_status()
            # while the webcam is not delivering, µStreamer serves a placeholder
            if r.headers.get("X-UStreamer-Online") == "false":
                raise OSError("camera offline")
            return r.content

    async def shoot(self) -> Path:
        now = datetime.now()
        path = self.root / now.strftime("%Y-%m-%d") / now.strftime("%H%M%S.jpg")
        data = await self.grab()
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, data)
        self.live.update(snapshot=self._info(path))
        return path

    def _info(self, path: Path) -> dict:
        rel = path.relative_to(self.root)
        ts = datetime.strptime(f"{rel.parent}{path.stem}", "%Y-%m-%d%H%M%S")
        return {"ts": int(ts.timestamp()), "url": f"/snapshots/{rel.as_posix()}"}

    async def run(self) -> None:
        while True:
            if self.light_on() or not self.config.only_with_light:
                action = self.shoot
            elif self.failures:
                action = self.grab  # no frames wanted: just check it is back
            else:
                action = None
            delay = self.config.interval
            if action:
                try:
                    await action()
                    if self.failures:
                        log.info("camera is back")
                    self.failures = 0
                except (httpx.HTTPError, OSError) as e:
                    if not self.failures:
                        log.warning("snapshot failed: %s", e)
                    self.failures += 1
                    delay = min(delay, RETRY)
            await asyncio.sleep(delay)


def fake_frame(now: datetime) -> bytes:
    """A little plant growing over the day, to test without a webcam."""
    from PIL import Image, ImageDraw

    w, h = 640, 480
    img = Image.new("RGB", (w, h), (34, 24, 18))
    d = ImageDraw.Draw(img)
    d.rectangle((0, h - 80, w, h), fill=(92, 64, 40))  # soil
    growth = (now.hour * 60 + now.minute) / 1440  # 0..1 over the day
    top = h - 80 - int(40 + 300 * growth)
    d.line((w // 2, h - 80, w // 2, top), fill=(70, 150, 60), width=8)
    leaves = 1 + int(growth * 8)
    for i in range(leaves):
        y = h - 110 - i * (h - 80 - top) // max(leaves, 1)
        side = 1 if i % 2 else -1
        size = 30 + 20 * math.sin(i)
        cx = w // 2 + side * size
        d.ellipse((cx - size, y - size / 2, cx + size, y + size / 2), fill=(90, 190, 80))
    d.text((12, 12), now.strftime("%Y-%m-%d %H:%M:%S  (fake camera)"), fill=(240, 240, 240))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()
