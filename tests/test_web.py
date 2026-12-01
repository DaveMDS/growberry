"""HTTP API, with fake hardware and the real background loops."""

import logging
import time
from datetime import date

import pytest
from fastapi.testclient import TestClient

from growberry.service import Growberry
from growberry.storage import Storage
from growberry.web.app import create_app

JPEG = b"\xff\xd8 frame \xff\xd9"


def add_frame(gb, day, hhmmss):
    path = gb.config.storage.path / "snapshots" / day / f"{hhmmss}.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(JPEG)


@pytest.fixture
def app(make_config):
    """A client and its service; lamp off, so the camera takes no frames."""

    def start(**sections):
        gb = Growberry(make_config(**sections))
        client = TestClient(create_app(gb))
        return client, gb

    return start


def test_index(app):
    client, _ = app()
    with client:
        r = client.get("/")
    assert r.status_code == 200 and "Growberry" in r.text


def test_info(app):
    client, _ = app(sensors={"bme280": [
        {"name": "bottom", "address": 0x76},
        {"name": "top", "address": 0x77, "offset": {"temperature": 0.24, "humidity": -1.6}},
    ]})
    with client:
        info = client.get("/api/info").json()
    assert info == {
        "fake": True,
        "interval": 30,
        "climate": ["bottom", "top"],
        "light": ["light"],
        "offsets": {"bottom": {}, "top": {"temperature": 0.24, "humidity": -1.6}, "light": {}},
        "relays": ["lamp", "heater"],
        "lamp_relay": "lamp",
        "heater": False,
        "heater_relay": None,
        "fan": False,
        "stream_url": None,  # no µStreamer with fake hardware
        "plants": {
            "pots": 4,
            "events": ["germinated", "transplanted", "watered", "fed", "pruned", "note"],
            "outcomes": ["harvested", "died", "removed"],
            "colors": ["green", "lime", "teal", "blue", "purple", "pink", "red", "orange", "amber", "brown"],
        },
    }


def test_state(app):
    client, _ = app()
    with client:
        state = client.get("/api/state").json()
    assert state["lamp"] == {"on": False, "mode": "off", "schedule": {"on": "06:00", "off": "00:00"}}


def test_lamp_mode(app):
    client, gb = app()
    with client:
        r = client.post("/api/lamp", json={"mode": "on"})
        assert r.status_code == 200
        assert r.json()["on"] is True and r.json()["mode"] == "on"
        assert gb.hw.relays["lamp"].is_on
        assert client.get("/api/state").json()["lamp"]["on"] is True

        assert client.post("/api/lamp", json={"mode": "dim"}).status_code == 400
        assert client.post("/api/lamp", json={}).status_code == 422
        assert gb.lamp.mode == "on"

        client.post("/api/lamp", json={"mode": "off"})
        assert not gb.hw.relays["lamp"].is_on


def test_fan(app):
    client, gb = app(fan={"mode": "off", "on_speed": 30})
    with client:
        assert client.get("/api/info").json()["fan"] is True
        assert client.get("/api/state").json()["fan"]["mode"] == "off"  # from the config
        r = client.post("/api/fan", json={"mode": "on"})
        assert r.status_code == 200 and r.json()["speed"] == 30 and r.json()["mode"] == "on"
        assert gb.hw.fan.speed == 30
        r = client.post("/api/fan", json={"speed": 60})
        assert r.json()["speed"] == r.json()["on_speed"] == 60
        assert client.get("/api/state").json()["fan"]["speed"] == 60

        gb.live.update(readings={"ts": time.time(), "values": {"bottom.humidity": 90.0}})
        r = client.post("/api/fan", json={"mode": "auto", "speed": 40})  # both at once
        assert (r.json()["mode"], r.json()["on_speed"]) == ("auto", 40)
        assert r.json()["speed"] == 30  # humid: auto_speed

        assert client.post("/api/fan", json={"speed": 101}).status_code == 400
        assert client.post("/api/fan", json={"mode": "max"}).status_code == 400
        assert client.post("/api/fan", json={}).status_code == 422
        assert gb.fan.on_speed == 40 and gb.fan.mode == "auto"


def test_no_fan(app):
    client, _ = app()
    with client:
        assert client.post("/api/fan", json={"speed": 60}).status_code == 404
        assert "fan" not in client.get("/api/state").json()


def test_heater_mode(app):
    client, gb = app(heater={"mode": "off"})
    with client:
        info = client.get("/api/info").json()
        assert (info["heater"], info["heater_relay"]) == (True, "heater")
        assert client.get("/api/state").json()["heater"]["mode"] == "off"  # from the config
        gb.live.update(readings={"ts": time.time(), "values": {"bottom.temperature": 21.0}})
        r = client.post("/api/heater", json={"mode": "on"})
        assert r.status_code == 200 and r.json()["on"] is True and r.json()["mode"] == "on"
        assert gb.hw.relays["heater"].is_on

        assert client.post("/api/heater", json={"mode": "max"}).status_code == 400
        assert client.post("/api/heater", json={}).status_code == 422
        assert gb.heater.mode == "on"

        r = client.post("/api/heater", json={"mode": "auto"})
        assert r.json()["mode"] == "auto" and r.json()["target"] in (24, 20)


def test_no_heater(app):
    client, _ = app()
    with client:
        assert client.post("/api/heater", json={"mode": "on"}).status_code == 404
        assert "heater" not in client.get("/api/state").json()


@pytest.mark.parametrize("mode, temperature, problems", [
    ("off", 30.0, []),
    ("auto", 22.0, []),
    ("auto", 28.5, [("warning", "heater held off: over 28 °C")]),
    ("on", 22.0, [("warning", "heater forced on")]),
    ("on", 28.5, [("warning", "heater on, held off: over 28 °C")]),
])
def test_heater_problems(app, mode, temperature, problems):
    _, gb = app(lamp={"mode": "auto"}, heater={"mode": mode})
    gb.live.update(readings={"ts": time.time(), "values": {"top.temperature": temperature}})
    gb.heater.apply()
    assert gb.problems() == problems


@pytest.mark.parametrize("mode, problems", [
    ("auto", []),
    ("on", [("warning", "fan forced on")]),
    ("off", [("warning", "fan forced off")]),
])
def test_fan_problems(app, mode, problems):
    _, gb = app(lamp={"mode": "auto"}, fan={"mode": mode})
    assert gb.problems() == problems


def test_status(app):
    client, _ = app()  # lamp forced off
    with client:
        status = client.get("/api/state").json()["status"]
        assert status == {"level": "warning", "problems": [{"level": "warning", "text": "lamp forced off"}]}


def test_status_of_a_crashed_loop(app):
    client, gb = app(lamp={"mode": "auto"})
    gb.crashed.append("sampler")
    assert gb.problems() == [("error", "sampler loop crashed")]


@pytest.mark.parametrize("values, seen, problems", [
    ({"system.temperature": 60.0, "system.disk": 50.0, "system.undervoltage": 0.0}, False, []),
    ({"system.undervoltage": 1.0}, True, [("error", "undervoltage: the power supply is too weak")]),
    ({"system.undervoltage": 0.0}, True, [("warning", "undervoltage since boot")]),
    ({"system.temperature": 77.4}, False, [("warning", "CPU at 77 °C")]),
    ({"system.disk": 91.0}, False, [("warning", "disk 91% full")]),
])
def test_system_problems(app, values, seen, problems):
    _, gb = app(lamp={"mode": "auto"}, system={"max_cpu_temperature": 75, "max_disk": 90})
    gb.live.update(readings={"ts": 0, "values": values})
    gb.hw.system.undervoltage_seen = seen
    assert gb.problems() == problems


def test_system_actions_with_fake_hardware(app, monkeypatch):
    client, _ = app()

    async def never(*args, **kwargs):
        raise AssertionError("ran a command on the PC")

    monkeypatch.setattr("growberry.system.asyncio.create_subprocess_exec", never)
    with client:
        for action in ("restart", "reboot", "poweroff"):
            r = client.post(f"/api/system/{action}")
            assert r.status_code == 202 and r.json() == {"action": action}
        assert client.post("/api/system/format").status_code == 404


def test_logs_with_fake_hardware(app):
    client, _ = app()
    with client:
        logging.getLogger("growberry.test").warning("something odd")
        r = client.get("/api/logs", params={"warnings": True})
        assert r.status_code == 200
        assert r.json()["units"] == ["growberry", "ustreamer"]
        assert [e["message"] for e in r.json()["entries"]] == ["growberry.test: something odd"]
        assert client.get("/api/logs", params={"unit": "sshd"}).status_code == 404
        assert client.get("/api/logs/follow", params={"unit": "sshd"}).status_code == 404


def test_shutdown_stops_the_loops(app):
    client, gb = app(lamp={"mode": "on"})
    with client:
        assert gb.hw.relays["lamp"].is_on
        assert gb._tasks and not any(task.done() for task in gb._tasks)
    assert all(task.done() for task in gb._tasks)



def test_shutdown_stores_the_pooled_readings(app):
    client, gb = app()
    with client:
        deadline = time.monotonic() + 5
        while not gb.sampler.pool and time.monotonic() < deadline:
            time.sleep(0.01)
    storage = Storage(gb.config.storage.path / "growberry.db")
    try:
        assert storage.history(0, 60)["series"]["top.temperature"]
    finally:
        storage.close()


def test_history(app):
    client, gb = app()
    now = int(time.time())
    # 1 hour in at most 600 points, but never finer than the 60 s stored samples
    bucket = (now - 1800) // 60 * 60  # storage.average
    with client:
        gb.storage.add(bucket, {"top.temperature": 24.0})
        gb.storage.add(bucket + 10, {"top.temperature": 26.0})
        h = client.get("/api/history", params={"hours": 1}).json()
        recent = client.get("/api/history", params={"hours": 0.1}).json()
    i = h["ts"].index(bucket)
    assert h["series"]["top.temperature"][i] == 25.0
    assert all(len(values) == len(h["ts"]) for values in h["series"].values())
    assert bucket not in recent["ts"]  # older than 6 minutes


def test_history_bucket_size(app):
    client, gb = app()
    now = int(time.time())
    with client:
        for i in range(100):  # one sample per minute
            gb.storage.add(now - 6000 + 60 * i, {"a": float(i)})
        h = client.get("/api/history", params={"hours": 168}).json()
    # 7 days / 600 points = 1008 s buckets
    assert {b - a for a, b in zip(h["ts"], h["ts"][1:])} == {1008}


def test_frames(app):
    client, gb = app()
    add_frame(gb, "2026-10-19", "060000")
    add_frame(gb, "2026-10-19", "060500")
    add_frame(gb, "2026-10-20", "061000")
    with client:
        assert client.get("/api/frames").json() == {"days": [
            {"day": "2026-10-20", "count": 1}, {"day": "2026-10-19", "count": 2},
        ]}
        day = client.get("/api/frames/2026-10-19").json()
        assert day["day"] == "2026-10-19"
        assert [f["url"] for f in day["frames"]] == [
            "/snapshots/2026-10-19/060000.jpg", "/snapshots/2026-10-19/060500.jpg",
        ]
        image = client.get(day["frames"][0]["url"])
        assert image.status_code == 200
        assert image.headers["content-type"] == "image/jpeg" and image.content == JPEG

        assert client.get("/api/frames/2026-01-01").json() == {"day": "2026-01-01", "frames": []}
        assert client.get("/api/frames/today").status_code == 400
        assert client.get("/snapshots/2026-10-19/missing.jpg").status_code == 404


def test_frames_camera_disabled(app):
    client, _ = app(camera={"enabled": False})
    with client:
        assert client.get("/api/frames").json() == {"days": []}
        assert client.get("/api/frames/2026-10-19").status_code == 404
        assert client.get("/snapshots/2026-10-19/060000.jpg").status_code == 404


def test_plants(app):
    client, gb = app()
    with client:
        r = client.post("/api/plants", json={"pot": 1, "name": "Tomato", "sown": "2026-09-16",
                                             "variety": "Micro Tom", "days_to_harvest": 75})
        assert r.status_code == 200
        tomato = r.json()
        assert (tomato["pot"], tomato["color"], tomato["events"]) == (1, "green", [])
        assert client.get(f"/api/plants/{tomato['id']}").json() == tomato

        pots = client.get("/api/pots").json()
        assert [p["plant"] and p["plant"]["name"] for p in pots] == ["Tomato", None, None, None]
        assert client.get("/api/state").json()["pots"] == pots

        r = client.patch(f"/api/plants/{tomato['id']}", json={"pot": 3, "color": "red", "days_to_harvest": None})
        assert r.status_code == 200
        assert (r.json()["pot"], r.json()["color"], r.json()["days_to_harvest"]) == (3, "red", None)
        assert r.json()["variety"] == "Micro Tom"  # untouched

        r = client.post(f"/api/plants/{tomato['id']}/events", json={"kind": "watered", "note": "a lot"})
        assert r.status_code == 200
        event = r.json()["events"][0]
        assert (event["day"], event["kind"], event["note"]) == (date.today().isoformat(), "watered", "a lot")
        r = client.delete(f"/api/plants/{tomato['id']}/events/{event['id']}")
        assert r.status_code == 200 and r.json()["events"] == []

        r = client.post(f"/api/plants/{tomato['id']}/end", json={"outcome": "harvested", "day": "2026-10-20"})
        assert r.status_code == 200 and r.json()["ended"] == "2026-10-20"
        assert client.get("/api/pots").json()[2]["plant"] is None

        assert client.delete(f"/api/plants/{tomato['id']}").status_code == 204
        assert client.get(f"/api/plants/{tomato['id']}").status_code == 404


def test_plants_errors(app):
    client, _ = app()
    with client:
        new = {"pot": 1, "name": "Tomato", "sown": "2026-09-16"}
        tomato = client.post("/api/plants", json=new).json()
        url = f"/api/plants/{tomato['id']}"
        cases = [
            (client.post("/api/plants", json=new), 400),  # pot 1 taken
            (client.post("/api/plants", json={**new, "pot": 5}), 400),
            (client.post("/api/plants", json={**new, "pot": 2, "color": "magenta"}), 400),
            (client.post("/api/plants", json={**new, "sown": "today"}), 422),
            (client.post("/api/plants", json={"pot": 2}), 422),
            (client.patch(url, json={"name": None}), 400),  # only days_to_harvest clears
            (client.patch(url, json={"sown": "2026-09-01"}), 200),
            (client.patch("/api/plants/99", json={"name": "x"}), 404),
            (client.post(f"{url}/events", json={"kind": "danced"}), 400),
            (client.post(f"{url}/events", json={"kind": "watered", "day": "2026-01-01"}), 400),
            (client.post("/api/plants/99/events", json={"kind": "watered"}), 404),
            (client.delete(f"{url}/events/99"), 404),
            (client.post(f"{url}/end", json={"outcome": "eaten"}), 400),
            (client.post("/api/plants/99/end", json={"outcome": "died"}), 404),
            (client.delete("/api/plants/99"), 404),
        ]
        assert [r.status_code for r, _ in cases] == [status for _, status in cases]
        assert cases[0][0].json() == {"detail": "pot 1 is not empty"}


def test_linked_pots(app):
    client, _ = app()
    with client:
        new = {"pot": 1, "name": "Pepper", "sown": "2026-10-20"}
        assert client.post("/api/plants", json=new).json()["linked_pots"] == []
        r = client.post("/api/plants", json={**new, "pot": 3, "linked_pots": [3, 1]})
        assert r.status_code == 200 and r.json()["linked_pots"] == [1, 3]
        url = f"/api/plants/{r.json()['id']}"
        assert client.patch(url, json={"linked_pots": [1, 3, 4]}).json()["linked_pots"] == [1, 3, 4]
        assert client.patch(url, json={"name": "Chili"}).json()["linked_pots"] == [1, 3, 4]  # untouched
        assert client.patch(url, json={"linked_pots": [7]}).status_code == 400
        assert client.patch(url, json={"linked_pots": None}).status_code == 400
        assert client.patch(url, json={"linked_pots": ["a"]}).status_code == 422


def test_plants_of_year(app):
    client, gb = app()
    with client:
        old = client.post("/api/plants", json={"pot": 1, "name": "Pea", "sown": "2025-12-20"}).json()
        client.post(f"/api/plants/{old['id']}/end", json={"outcome": "harvested", "day": "2026-03-15"})
        client.post("/api/plants", json={"pot": 1, "name": "Tomato", "sown": "2026-06-01"})
        names = lambda **params: [p["name"] for p in client.get("/api/plants", params=params).json()]
        assert names(year=2025) == ["Pea"]
        assert names(year=2026) == ["Pea", "Tomato"]
        assert names(year=2027) == ["Tomato"]
        assert names() == names(year=date.today().year)


def test_plants_are_pushed_to_the_dashboard(app):
    client, gb = app()
    with client:
        with gb.live.subscribe() as queue:
            queue.get_nowait()
            client.post("/api/plants", json={"pot": 4, "name": "Basil", "sown": "2026-10-08"})
            assert queue.get_nowait()["pots"][3]["plant"]["name"] == "Basil"
