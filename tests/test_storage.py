"""SQLite storage: buffered writes and bucketed history."""

import pytest

from growberry.storage import Storage


@pytest.fixture
def storage(tmp_path):
    s = Storage(tmp_path / "db" / "growberry.db")
    yield s
    s.close()


def rows(s: Storage) -> int:
    return s.db.execute("SELECT COUNT(*) FROM samples").fetchone()[0]


def test_buffered_until_flush(storage):
    storage.add(1000, {"top.temperature": 24.0, "top.humidity": 60.0})
    storage.add(1030, {"top.temperature": 24.5})
    assert rows(storage) == 0
    storage.flush()
    assert rows(storage) == 3
    assert storage.buffer == []
    storage.flush()  # nothing to write
    assert rows(storage) == 3


def test_history_buckets(storage):
    storage.add(1000, {"a.t": 20.0, "b.t": 10.0})
    storage.add(1030, {"a.t": 21.0, "b.t": 11.0})
    storage.add(1065, {"a.t": 22.0})  # same bucket as 1030
    storage.add(1130, {"b.t": 13.0})  # a missing in this one
    h = storage.history(since=0, bucket=60)
    # buckets start at multiples of 60 s
    assert h == {
        "ts": [960, 1020, 1080],
        "series": {"a.t": [20.0, 21.5, None], "b.t": [10.0, 11.0, 13.0]},
    }


def test_history_aligns_series(storage):
    storage.add(0, {"a": 1.0})
    storage.add(60, {"b": 2.0})
    storage.add(120, {"a": 3.0, "b": 4.0})
    h = storage.history(since=0, bucket=60)
    assert h == {"ts": [0, 60, 120], "series": {"a": [1.0, None, 3.0], "b": [None, 2.0, 4.0]}}


def test_history_averages_and_rounds(storage):
    for ts, v in ((600, 20.0), (610, 20.1), (620, 20.3)):
        storage.add(ts, {"a": v})
    h = storage.history(since=0, bucket=300)
    assert h == {"ts": [600], "series": {"a": [20.13]}}


def test_history_since(storage):
    storage.add(100, {"a": 1.0})
    storage.add(500, {"a": 2.0})
    assert storage.history(since=400, bucket=10) == {"ts": [500], "series": {"a": [2.0]}}


def test_history_includes_buffered_samples(storage):
    storage.add(100, {"a": 1.0})
    assert storage.history(since=0, bucket=10)["series"] == {"a": [1.0]}
    assert rows(storage) == 1


def test_empty_history(storage):
    assert storage.history(since=0, bucket=60) == {"ts": [], "series": {}}


def test_close_flushes(tmp_path):
    path = tmp_path / "growberry.db"
    s = Storage(path)
    s.add(100, {"a": 1.0})
    s.close()
    s = Storage(path)
    assert s.history(since=0, bucket=10)["series"] == {"a": [1.0]}
    s.close()
