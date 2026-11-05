"""Plants: pots, life span, diary, colors and the year view."""

import sqlite3
import threading
from datetime import date

import pytest

from growberry.live import Live
from growberry.plants import COLORS, NotFound, Plants
from growberry.storage import Storage

D = date.fromisoformat


@pytest.fixture
def storage(tmp_path):
    s = Storage(tmp_path / "growberry.db")
    yield s
    s.close()


@pytest.fixture
def live():
    return Live()


@pytest.fixture
def plants(storage, live):
    return Plants(storage.db, storage.lock, live)


def growing(plants) -> dict:
    """pot -> name of its growing plant, or None."""
    return {p["pot"]: p["plant"] and p["plant"]["name"] for p in plants.pots()}


def test_pots_start_empty(plants, live):
    assert plants.pots() == [{"pot": n, "plant": None} for n in (1, 2, 3, 4)]
    assert live.state["pots"] == plants.pots()


def test_add(plants):
    p = plants.add(2, " Tomato ", D("2026-09-16"), variety="Micro Tom", days_to_harvest=75, notes="n")
    assert p == {
        "id": p["id"], "pot": 2, "name": "Tomato", "variety": "Micro Tom", "sown": "2026-09-16",
        "days_to_harvest": 75, "notes": "n", "ended": None, "outcome": None, "color": "green",
        "linked_pots": [],
        "events": [],
    }
    assert growing(plants) == {1: None, 2: "Tomato", 3: None, 4: None}


@pytest.mark.parametrize("pot, name, days, color, error", [
    (0, "x", None, None, "pot must be 1..4"),
    (5, "x", None, None, "pot must be 1..4"),
    (1, "  ", None, None, "name is required"),
    (1, "x", 0, None, "days to harvest must be positive"),
    (1, "x", None, "magenta", "invalid color"),
])
def test_add_invalid(plants, pot, name, days, color, error):
    with pytest.raises(ValueError, match=error):
        plants.add(pot, name, D("2026-10-01"), days_to_harvest=days, color=color)
    assert growing(plants) == dict.fromkeys((1, 2, 3, 4))


def test_one_growing_plant_per_pot(plants):
    first = plants.add(1, "Tomato", D("2026-09-16"))
    with pytest.raises(ValueError, match="pot 1 is not empty"):
        plants.add(1, "Basil", D("2026-10-01"))
    plants.end(first["id"], D("2026-10-10"), "harvested")
    plants.add(1, "Basil", D("2026-10-11"))
    assert growing(plants)[1] == "Basil"


def test_default_color_is_a_free_one(plants):
    plants.add(1, "a", D("2026-10-01"))
    plants.add(2, "b", D("2026-10-01"), color=COLORS[1])
    assert plants.add(3, "c", D("2026-10-01"))["color"] == COLORS[2]
    assert plants.add(4, "d", D("2026-10-01"), color="green")["color"] == "green"


def test_ended_plants_free_their_color(plants):
    a = plants.add(1, "a", D("2026-10-01"))
    plants.end(a["id"], D("2026-10-02"), "died")
    assert plants.add(2, "b", D("2026-10-03"))["color"] == COLORS[0]


def test_linked_pots(plants):
    """Pots saved together by the dashboard: just a list, kept sorted."""
    a = plants.add(1, "Pepper", D("2026-10-20"), linked_pots=[3, 1, 3])
    assert a["linked_pots"] == [1, 3]
    b = plants.add(3, "Pepper", D("2026-10-20"), linked_pots=[1, 3])
    assert plants.update(a["id"], linked_pots=[1, 3, 4])["linked_pots"] == [1, 3, 4]
    assert plants.get(b["id"])["linked_pots"] == [1, 3]  # each plant on its own
    assert plants.update(b["id"], linked_pots=[])["linked_pots"] == []
    assert [p["plant"] and p["plant"]["linked_pots"] for p in plants.pots()] == [[1, 3, 4], None, [], None]
    for pots in ([0], [5], [1, 9]):
        with pytest.raises(ValueError, match="linked pots must be 1..4"):
            plants.update(a["id"], linked_pots=pots)
        with pytest.raises(ValueError, match="linked pots must be 1..4"):
            plants.add(2, "x", D("2026-10-20"), linked_pots=pots)


def test_update(plants):
    p = plants.add(1, "Tomato", D("2026-09-16"), days_to_harvest=75)
    p = plants.update(p["id"], name="Cherry tomato", days_to_harvest=None, color="red", sown=D("2026-09-15"))
    assert (p["name"], p["days_to_harvest"], p["color"], p["sown"]) == ("Cherry tomato", None, "red", "2026-09-15")
    assert plants.pots()[0]["plant"]["name"] == "Cherry tomato"


def test_update_moves_to_an_empty_pot(plants):
    a = plants.add(1, "a", D("2026-10-01"))
    plants.add(2, "b", D("2026-10-01"))
    with pytest.raises(ValueError, match="pot 2 is not empty"):
        plants.update(a["id"], pot=2)
    plants.update(a["id"], pot=3)
    assert growing(plants) == {1: None, 2: "b", 3: "a", 4: None}


def test_ended_plants_move_anywhere(plants):
    """History can be fixed: an ended plant is no longer in its pot."""
    old = plants.add(1, "old", D("2026-01-01"))
    plants.end(old["id"], D("2026-02-01"), "harvested")
    plants.add(2, "new", D("2026-03-01"))
    assert plants.update(old["id"], pot=2)["pot"] == 2


def test_update_invalid(plants):
    p = plants.add(1, "Tomato", D("2026-09-16"))
    plants.add_event(p["id"], "germinated", D("2026-09-21"))
    with pytest.raises(ValueError, match="cannot change ended"):
        plants.update(p["id"], ended="2026-10-01")
    with pytest.raises(ValueError, match="sown after the first diary event"):
        plants.update(p["id"], sown=D("2026-09-22"))
    with pytest.raises(ValueError, match="invalid color"):
        plants.update(p["id"], color="magenta")
    with pytest.raises(NotFound):
        plants.update(99, name="x")


def test_end(plants):
    p = plants.add(1, "Tomato", D("2026-09-16"))
    with pytest.raises(ValueError, match="invalid outcome"):
        plants.end(p["id"], D("2026-10-01"), "eaten")
    with pytest.raises(ValueError, match="end before sowing"):
        plants.end(p["id"], D("2026-09-15"), "died")
    ended = plants.end(p["id"], D("2026-10-01"), "harvested")
    assert (ended["ended"], ended["outcome"]) == ("2026-10-01", "harvested")
    assert growing(plants)[1] is None
    assert plants.get(p["id"]) == ended  # kept as history
    with pytest.raises(ValueError, match="already ended"):
        plants.end(p["id"], D("2026-10-02"), "removed")
    with pytest.raises(ValueError, match="sown after the end"):
        plants.update(p["id"], sown=D("2026-10-02"))


def test_diary(plants):
    p = plants.add(1, "Tomato", D("2026-09-16"))
    plants.add_event(p["id"], "watered", D("2026-10-18"), " every 2 days ")
    plants.add_event(p["id"], "germinated", D("2026-09-21"))
    p = plants.add_event(p["id"], "fed", D("2026-10-18"))
    # by day, then in the order they were entered
    assert [(e["day"], e["kind"], e["note"]) for e in p["events"]] == [
        ("2026-09-21", "germinated", ""),
        ("2026-10-18", "watered", "every 2 days"),
        ("2026-10-18", "fed", ""),
    ]
    assert plants.pots()[0]["plant"]["events"] == p["events"]

    p = plants.delete_event(p["id"], p["events"][1]["id"])
    assert [e["kind"] for e in p["events"]] == ["germinated", "fed"]
    with pytest.raises(NotFound):
        plants.delete_event(p["id"], 999)


def test_diary_invalid(plants):
    a = plants.add(1, "a", D("2026-10-01"))
    b = plants.add(2, "b", D("2026-10-01"))
    with pytest.raises(ValueError, match="invalid event"):
        plants.add_event(a["id"], "danced", D("2026-10-02"))
    with pytest.raises(ValueError, match="event before sowing"):
        plants.add_event(a["id"], "watered", D("2026-09-30"))
    with pytest.raises(NotFound):
        plants.add_event(99, "watered", D("2026-10-02"))
    event = plants.add_event(a["id"], "watered", D("2026-10-02"))["events"][0]
    with pytest.raises(NotFound):  # not b's event
        plants.delete_event(b["id"], event["id"])


def test_delete(plants, storage):
    p = plants.add(1, "Tomato", D("2026-09-16"))
    plants.add_event(p["id"], "watered", D("2026-10-01"))
    plants.delete(p["id"])
    assert growing(plants)[1] is None
    with pytest.raises(NotFound):
        plants.get(p["id"])
    with pytest.raises(NotFound):
        plants.delete(p["id"])
    # the diary goes with it
    assert storage.db.execute("SELECT COUNT(*) FROM plant_events").fetchone()[0] == 0


def test_year(plants):
    def add(pot, name, sown, ended=None):
        p = plants.add(pot, name, D(sown))
        if ended:
            plants.end(p["id"], D(ended), "harvested")

    add(1, "before", "2025-03-01", "2025-12-31")
    add(1, "across", "2025-12-01", "2026-01-01")
    add(2, "inside", "2026-03-01", "2026-05-01")
    add(2, "growing", "2026-06-01")
    add(3, "after", "2027-01-01", "2027-02-01")
    names = lambda year: [p["name"] for p in plants.year(year)]
    assert names(2026) == ["across", "inside", "growing"]
    assert names(2025) == ["before", "across"]
    assert names(2027) == ["growing", "after"]  # still growing, maybe harvested then
    assert names(2024) == []
    assert "events" not in plants.year(2026)[0]


def test_changes_are_published(plants, live):
    with live.subscribe() as queue:
        queue.get_nowait()  # the full state
        p = plants.add(1, "Tomato", D("2026-09-16"))
        assert queue.get_nowait()["pots"][0]["plant"]["name"] == "Tomato"
        plants.add_event(p["id"], "watered", D("2026-10-01"))
        assert queue.get_nowait()["pots"][0]["plant"]["events"][0]["kind"] == "watered"
        plants.end(p["id"], D("2026-10-02"), "harvested")
        assert queue.get_nowait()["pots"][0]["plant"] is None


def test_survives_a_restart(tmp_path, live):
    path = tmp_path / "growberry.db"
    s = Storage(path)
    p = Plants(s.db, s.lock, live).add(1, "Tomato", D("2026-09-16"), color="red")
    s.close()
    s = Storage(path)
    assert Plants(s.db, s.lock, live).get(p["id"])["color"] == "red"
    s.close()


def test_adds_new_columns_to_old_tables(tmp_path, live):
    path = tmp_path / "growberry.db"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE plants (id INTEGER PRIMARY KEY, pot INTEGER NOT NULL, name TEXT NOT NULL,
            variety TEXT NOT NULL DEFAULT '', sown TEXT NOT NULL, days_to_harvest INTEGER,
            notes TEXT NOT NULL DEFAULT '', ended TEXT, outcome TEXT);
        INSERT INTO plants (pot, name, sown) VALUES (1, 'Tomato', '2026-09-16');
    """)
    db.close()
    db = sqlite3.connect(path, check_same_thread=False)
    plants = Plants(db, threading.Lock(), live)
    plant = plants.pots()[0]["plant"]
    assert (plant["color"], plant["linked_pots"]) == ("green", [])
    assert plants.update(plant["id"], linked_pots=[1, 2])["linked_pots"] == [1, 2]
    db.close()
