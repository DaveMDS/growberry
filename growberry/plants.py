"""What grows in each pot: plants, their life span and a diary of events.

Pots are fixed places in the box, numbered 1 to POTS; plants come and go.
A pot holds at most one growing plant; ended plants (harvested, died,
removed) stay in the database as history. Writes are rare and made by the
user, so they are committed right away.
"""

import sqlite3
import threading
from datetime import date

from growberry.live import Live

POTS = 4
EVENTS = ("germinated", "transplanted", "watered", "fed", "pruned", "note")
OUTCOMES = ("harvested", "died", "removed")
# names, the dashboard maps them to actual colors (one set per theme)
COLORS = ("green", "lime", "teal", "blue", "purple", "pink", "red", "orange", "amber", "brown")

SCHEMA = """
CREATE TABLE IF NOT EXISTS plants (
    id              INTEGER PRIMARY KEY,
    pot             INTEGER NOT NULL,           -- 1..POTS
    name            TEXT    NOT NULL,           -- e.g. "Tomato"
    variety         TEXT    NOT NULL DEFAULT '',
    sown            TEXT    NOT NULL,           -- YYYY-MM-DD
    days_to_harvest INTEGER,                    -- expected, from the seed packet
    notes           TEXT    NOT NULL DEFAULT '',
    ended           TEXT,                       -- YYYY-MM-DD, NULL while growing
    outcome         TEXT,                       -- one of OUTCOMES once ended
    color           TEXT    NOT NULL DEFAULT 'green', -- one of COLORS
    linked_pots     TEXT    NOT NULL DEFAULT ''       -- e.g. "1,3": pots saved together, this one too
);
CREATE TABLE IF NOT EXISTS plant_events (
    id    INTEGER PRIMARY KEY,
    plant INTEGER NOT NULL REFERENCES plants (id) ON DELETE CASCADE,
    day   TEXT    NOT NULL,                     -- YYYY-MM-DD
    kind  TEXT    NOT NULL,                     -- one of EVENTS
    note  TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS plant_events_plant ON plant_events (plant);
"""

COLUMNS = ("id", "pot", "name", "variety", "sown", "days_to_harvest", "notes", "ended", "outcome",
           "color", "linked_pots")
PLANT = f"SELECT {', '.join(COLUMNS)} FROM plants"
EDITABLE = ("pot", "name", "variety", "sown", "days_to_harvest", "notes", "color", "linked_pots")

# columns added after the first release: name -> definition
MIGRATIONS = {
    "color": "TEXT NOT NULL DEFAULT 'green'",
    "linked_pots": "TEXT NOT NULL DEFAULT ''",
}


class NotFound(LookupError):
    pass


class Plants:
    def __init__(self, db: sqlite3.Connection, lock: threading.Lock, live: Live):
        self.db = db
        self.lock = lock
        self.live = live
        with self.lock, self.db:
            self.db.execute("PRAGMA foreign_keys = ON")
            self.db.executescript(SCHEMA)
            have = {row[1] for row in self.db.execute("PRAGMA table_info(plants)")}
            for column, definition in MIGRATIONS.items():
                if column not in have:
                    self.db.execute(f"ALTER TABLE plants ADD COLUMN {column} {definition}")
        self.publish()

    # ---- reading ------------------------------------------------------------

    def pots(self) -> list[dict]:
        """Every pot with its growing plant (and diary), or None if empty."""
        with self.lock:
            rows = self.db.execute(f"{PLANT} WHERE ended IS NULL").fetchall()
            plants = {p["pot"]: self._with_events(p) for p in map(self._plant, rows)}
        return [{"pot": n, "plant": plants.get(n)} for n in range(1, POTS + 1)]

    def get(self, plant_id: int) -> dict:
        with self.lock:
            row = self.db.execute(f"{PLANT} WHERE id = ?", (plant_id,)).fetchone()
            if row is None:
                raise NotFound(f"no plant {plant_id}")
            return self._with_events(self._plant(row))

    def year(self, year: int) -> list[dict]:
        """Plants alive at some point in `year`, ended ones too, without diary."""
        with self.lock:
            rows = self.db.execute(
                f"{PLANT} WHERE sown <= :last AND (ended IS NULL OR ended >= :first)"
                " ORDER BY pot, sown",
                {"first": f"{year:04d}-01-01", "last": f"{year:04d}-12-31"},
            ).fetchall()
        return [self._plant(r) for r in rows]

    def _plant(self, row: tuple) -> dict:
        plant = dict(zip(COLUMNS, row))
        plant["linked_pots"] = [int(n) for n in plant["linked_pots"].split(",") if n]
        return plant

    def _with_events(self, plant: dict) -> dict:
        rows = self.db.execute(
            "SELECT id, day, kind, note FROM plant_events WHERE plant = ? ORDER BY day, id",
            (plant["id"],),
        ).fetchall()
        plant["events"] = [dict(zip(("id", "day", "kind", "note"), r)) for r in rows]
        return plant

    # ---- writing ------------------------------------------------------------

    def add(self, pot: int, name: str, sown: date, variety: str = "",
            days_to_harvest: int | None = None, notes: str = "", color: str | None = None,
            linked_pots: list[int] = ()) -> dict:
        """Plant something in an empty pot; no color: one the other pots don't use.

        linked_pots: the pots the dashboard saves together with this one, the
        same plant sown in several pots; just a list, each plant stays apart.
        """
        plant = {"pot": pot, "name": name, "variety": variety, "sown": sown,
                 "days_to_harvest": days_to_harvest, "notes": notes, "color": color or COLORS[0],
                 "linked_pots": list(linked_pots)}
        self._check(plant)
        with self.lock, self.db:
            self._check_free(pot)
            if color is None:
                used = {r[0] for r in self.db.execute("SELECT color FROM plants WHERE ended IS NULL")}
                plant["color"] = next((c for c in COLORS if c not in used), COLORS[0])
            cur = self.db.execute(
                "INSERT INTO plants (pot, name, variety, sown, days_to_harvest, notes, color, linked_pots)"
                " VALUES (:pot, :name, :variety, :sown, :days_to_harvest, :notes, :color, :linked_pots)",
                self._row(plant),
            )
        self.publish()
        return self.get(cur.lastrowid)

    def update(self, plant_id: int, **changes) -> dict:
        if unknown := set(changes) - set(EDITABLE):
            raise ValueError(f"cannot change {', '.join(sorted(unknown))}")
        plant = self.get(plant_id)
        new = {**plant, "sown": date.fromisoformat(plant["sown"]), **changes}
        self._check(new)
        if plant["events"] and new["sown"].isoformat() > plant["events"][0]["day"]:
            raise ValueError("sown after the first diary event")
        if plant["ended"] and new["sown"].isoformat() > plant["ended"]:
            raise ValueError("sown after the end")
        with self.lock, self.db:
            if new["pot"] != plant["pot"] and plant["ended"] is None:
                self._check_free(new["pot"])
            self.db.execute(
                "UPDATE plants SET pot = :pot, name = :name, variety = :variety, sown = :sown,"
                " days_to_harvest = :days_to_harvest, notes = :notes, color = :color,"
                " linked_pots = :linked_pots WHERE id = :id",
                self._row(new),
            )
        self.publish()
        return self.get(plant_id)

    def end(self, plant_id: int, day: date, outcome: str) -> dict:
        """The plant leaves its pot: harvested, died or removed."""
        if outcome not in OUTCOMES:
            raise ValueError(f"invalid outcome: {outcome}")
        plant = self.get(plant_id)
        if plant["ended"]:
            raise ValueError("plant already ended")
        if day.isoformat() < plant["sown"]:
            raise ValueError("end before sowing")
        with self.lock, self.db:
            self.db.execute("UPDATE plants SET ended = ?, outcome = ? WHERE id = ?",
                            (day.isoformat(), outcome, plant_id))
        self.publish()
        return self.get(plant_id)

    def delete(self, plant_id: int) -> None:
        """Forget a plant entered by mistake, diary included."""
        with self.lock, self.db:
            if not self.db.execute("DELETE FROM plants WHERE id = ?", (plant_id,)).rowcount:
                raise NotFound(f"no plant {plant_id}")
        self.publish()

    def add_event(self, plant_id: int, kind: str, day: date, note: str = "") -> dict:
        if kind not in EVENTS:
            raise ValueError(f"invalid event: {kind}")
        plant = self.get(plant_id)
        if day.isoformat() < plant["sown"]:
            raise ValueError("event before sowing")
        with self.lock, self.db:
            self.db.execute("INSERT INTO plant_events (plant, day, kind, note) VALUES (?, ?, ?, ?)",
                            (plant_id, day.isoformat(), kind, note.strip()))
        self.publish()
        return self.get(plant_id)

    def delete_event(self, plant_id: int, event_id: int) -> dict:
        with self.lock, self.db:
            cur = self.db.execute("DELETE FROM plant_events WHERE id = ? AND plant = ?",
                                  (event_id, plant_id))
            if not cur.rowcount:
                raise NotFound(f"no event {event_id} for plant {plant_id}")
        self.publish()
        return self.get(plant_id)

    def _check(self, plant: dict) -> None:
        if not 1 <= plant["pot"] <= POTS:
            raise ValueError(f"pot must be 1..{POTS}")
        if not plant["name"] or not plant["name"].strip():
            raise ValueError("name is required")
        if plant["days_to_harvest"] is not None and plant["days_to_harvest"] < 1:
            raise ValueError("days to harvest must be positive")
        if plant["color"] not in COLORS:
            raise ValueError(f"invalid color: {plant['color']}")
        if any(not 1 <= n <= POTS for n in plant["linked_pots"]):
            raise ValueError(f"linked pots must be 1..{POTS}")

    def _row(self, plant: dict) -> dict:
        """A plant as written to the database."""
        return {**plant, "name": plant["name"].strip(), "sown": plant["sown"].isoformat(),
                "linked_pots": ",".join(map(str, sorted(set(plant["linked_pots"]))))}

    def _check_free(self, pot: int) -> None:
        if self.db.execute("SELECT 1 FROM plants WHERE pot = ? AND ended IS NULL", (pot,)).fetchone():
            raise ValueError(f"pot {pot} is not empty")

    def publish(self) -> None:
        self.live.update(pots=self.pots())
