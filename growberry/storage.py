"""Time series storage on SQLite.

Samples (averaged by the sampler) are buffered in RAM and written in a single transaction every
flush_interval seconds, to keep SD card writes low.
"""

import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts    INTEGER NOT NULL,  -- unix time, seconds
    key   TEXT    NOT NULL,  -- "<sensor>.<metric>", e.g. "top.temperature"
    value REAL    NOT NULL
);
CREATE INDEX IF NOT EXISTS samples_ts ON samples (ts);
"""


class Storage:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.buffer: list[tuple[int, str, float]] = []
        self.lock = threading.Lock()

    def add(self, ts: int, values: dict[str, float]) -> None:
        self.buffer.extend((ts, key, value) for key, value in values.items())

    def flush(self) -> None:
        rows, self.buffer = self.buffer, []
        if not rows:
            return
        with self.lock, self.db:
            self.db.executemany("INSERT INTO samples VALUES (?, ?, ?)", rows)

    def history(self, since: int, bucket: int) -> dict:
        """Averages per time bucket, in uPlot friendly columns.

        Returns {"ts": [...], "series": {key: [value or None, ...]}}.
        """
        self.flush()
        with self.lock:
            rows = self.db.execute(
                "SELECT ts / :b * :b AS t, key, AVG(value) FROM samples"
                " WHERE ts >= :since GROUP BY t, key ORDER BY t",
                {"b": bucket, "since": since},
            ).fetchall()

        ts: list[int] = []
        series: dict[str, list] = {}
        for t, key, value in rows:
            if not ts or ts[-1] != t:
                ts.append(t)
                for values in series.values():
                    values.append(None)
            values = series.setdefault(key, [None] * len(ts))
            values[-1] = round(value, 2)
        return {"ts": ts, "series": series}

    def close(self) -> None:
        self.flush()
        self.db.close()
