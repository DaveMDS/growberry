"""HTTP API and dashboard."""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from growberry import logs, plants, system
from growberry.plants import NotFound
from growberry.service import Growberry

STATIC = Path(__file__).parent / "static"
MAX_POINTS = 600  # per chart series


class LampMode(BaseModel):
    mode: str


class HeaterMode(BaseModel):
    mode: str


class FanSettings(BaseModel):
    mode: str | None = None
    speed: int | None = None  # in mode on


class NewPlant(BaseModel):
    pot: int
    name: str
    sown: date
    variety: str = ""
    days_to_harvest: int | None = None
    notes: str = ""
    color: str | None = None  # a free one
    linked_pots: list[int] = []


class PlantChanges(BaseModel):
    pot: int | None = None
    name: str | None = None
    sown: date | None = None
    variety: str | None = None
    days_to_harvest: int | None = None  # null clears it
    notes: str | None = None
    color: str | None = None
    linked_pots: list[int] | None = None


class PlantEnd(BaseModel):
    outcome: str
    day: date | None = None  # today


class PlantEvent(BaseModel):
    kind: str
    day: date | None = None  # today
    note: str = ""


def plant_errors(action):
    """Run a Plants call, mapping its errors to HTTP ones."""
    try:
        return action()
    except NotFound as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


def create_app(gb: Growberry) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await gb.start()
        yield
        await gb.stop()

    app = FastAPI(title="Growberry", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    if gb.camera:
        gb.camera.root.mkdir(parents=True, exist_ok=True)
        app.mount("/snapshots", StaticFiles(directory=gb.camera.root), name="snapshots")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/info")
    def info():
        cfg = gb.config
        return {
            "fake": cfg.hardware.fake,
            "interval": cfg.sensors.interval,
            "climate": [s.name for s in cfg.sensors.bme280],
            "light": [s.name for s in cfg.sensors.veml6030],
            "offsets": {s.name: s.offset for s in cfg.sensors.bme280 + cfg.sensors.veml6030},
            "relays": list(cfg.relays.pins),
            "lamp_relay": cfg.lamp.relay,
            "heater": gb.heater is not None,
            "heater_relay": cfg.heater.relay if cfg.heater else None,
            "fan": gb.fan is not None,
            "stream_url": cfg.camera.stream_url if cfg.camera.enabled and not cfg.hardware.fake else None,
            "plants": {"pots": plants.POTS, "events": plants.EVENTS, "outcomes": plants.OUTCOMES,
                       "colors": plants.COLORS},
        }

    @app.get("/api/state")
    def state():
        return gb.live.state

    @app.get("/api/events")
    async def events():
        async def stream():
            with gb.live.subscribe() as queue:
                while True:
                    try:
                        msg = await asyncio.wait_for(queue.get(), 15)
                    except TimeoutError:
                        yield ": ping\n\n"
                        continue
                    if msg is None:  # shutting down
                        return
                    yield f"data: {json.dumps(msg)}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @app.get("/api/history")
    async def history(hours: float = 24):
        seconds = int(hours * 3600)
        bucket = max(gb.config.storage.average, seconds // MAX_POINTS)
        return await asyncio.to_thread(gb.storage.history, int(time.time()) - seconds, bucket)

    @app.get("/api/frames")
    async def frame_days():
        if not gb.camera:
            return {"days": []}
        return {"days": await asyncio.to_thread(gb.camera.days)}

    @app.get("/api/frames/{day}")
    async def frames(day: str):
        if not gb.camera:
            raise HTTPException(404, "camera disabled")
        try:
            return {"day": day, "frames": await asyncio.to_thread(gb.camera.frames, day)}
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/lamp")
    def lamp(body: LampMode):
        try:
            gb.lamp.set_mode(body.mode)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return gb.lamp.status()

    @app.post("/api/heater")
    async def heater(body: HeaterMode):  # async: publishes to `live` from the event loop
        if not gb.heater:
            raise HTTPException(404, "no heater")
        try:
            gb.heater.set_mode(body.mode)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return gb.heater.status()

    @app.post("/api/fan")
    async def fan(body: FanSettings):  # async: publishes to `live` from the event loop
        if not gb.fan:
            raise HTTPException(404, "no fan")
        if body.mode is None and body.speed is None:
            raise HTTPException(422, "mode or speed expected")
        try:
            if body.speed is not None:
                gb.fan.set_speed(body.speed)
            if body.mode is not None:
                gb.fan.set_mode(body.mode)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return gb.fan.status()

    def log_unit(unit: str | None) -> str | None:
        if unit and unit not in logs.UNITS:
            raise HTTPException(404, f"unknown unit: {unit}")
        return unit or None

    @app.get("/api/logs")
    async def log_tail(unit: str | None = None, warnings: bool = False, before: float | None = None,
                       n: int = 200):
        try:
            entries = await gb.logs.tail(min(n, 1000), log_unit(unit), warnings, before)
        except OSError as e:
            raise HTTPException(503, str(e))
        return {"units": logs.UNITS, "entries": entries}

    @app.get("/api/logs/follow")
    async def log_follow(unit: str | None = None, warnings: bool = False, after: str | None = None):
        unit = log_unit(unit)

        async def stream():
            queue: asyncio.Queue = asyncio.Queue()

            async def pump():
                try:
                    async for entry in gb.logs.follow(unit, warnings, after):
                        queue.put_nowait(entry)
                finally:
                    queue.put_nowait(None)

            tasks = [asyncio.create_task(pump()), asyncio.create_task(gb.live.closed.wait())]
            tasks[1].add_done_callback(lambda _: queue.put_nowait(None))  # shutting down
            try:
                while True:
                    try:
                        entry = await asyncio.wait_for(queue.get(), 15)
                    except TimeoutError:
                        yield ": ping\n\n"
                        continue
                    if entry is None:
                        return
                    yield f"data: {json.dumps(entry)}\n\n"
            finally:
                for task in tasks:
                    task.cancel()

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @app.post("/api/system/{action}", status_code=202)
    async def system_action(action: str):
        try:
            await system.run(action, gb.config.hardware.fake)
        except ValueError as e:
            raise HTTPException(404, str(e))
        except system.Failed as e:
            raise HTTPException(500, str(e))
        return {"action": action}

    # plant endpoints are async: they publish to `live` from the event loop

    @app.get("/api/pots")
    async def pots():
        return gb.plants.pots()

    @app.get("/api/plants")
    async def plants_of_year(year: int | None = None):
        return gb.plants.year(year or date.today().year)

    @app.get("/api/plants/{plant_id}")
    async def plant(plant_id: int):
        return plant_errors(lambda: gb.plants.get(plant_id))

    @app.post("/api/plants")
    async def add_plant(body: NewPlant):
        return plant_errors(lambda: gb.plants.add(**body.model_dump()))

    @app.patch("/api/plants/{plant_id}")
    async def update_plant(plant_id: int, body: PlantChanges):
        changes = body.model_dump(exclude_unset=True)
        if any(v is None for k, v in changes.items() if k != "days_to_harvest"):
            raise HTTPException(400, "only days_to_harvest can be cleared")
        return plant_errors(lambda: gb.plants.update(plant_id, **changes))

    @app.post("/api/plants/{plant_id}/end")
    async def end_plant(plant_id: int, body: PlantEnd):
        return plant_errors(lambda: gb.plants.end(plant_id, body.day or date.today(), body.outcome))

    @app.delete("/api/plants/{plant_id}", status_code=204)
    async def delete_plant(plant_id: int):
        plant_errors(lambda: gb.plants.delete(plant_id))

    @app.post("/api/plants/{plant_id}/events")
    async def add_event(plant_id: int, body: PlantEvent):
        return plant_errors(lambda: gb.plants.add_event(plant_id, body.kind, body.day or date.today(), body.note))

    @app.delete("/api/plants/{plant_id}/events/{event_id}")
    async def delete_event(plant_id: int, event_id: int):
        return plant_errors(lambda: gb.plants.delete_event(plant_id, event_id))

    return app
