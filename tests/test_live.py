"""Live state: full state first, then changes, then None on close."""

from growberry.live import Live


def drain(queue) -> list:
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


def test_subscriber_gets_state_then_changes():
    live = Live()
    live.update(lamp={"on": True}, readings={"ts": 1})
    with live.subscribe() as queue:
        live.update(readings={"ts": 2})
        assert drain(queue) == [{"lamp": {"on": True}, "readings": {"ts": 1}}, {"readings": {"ts": 2}}]
    assert live.state == {"lamp": {"on": True}, "readings": {"ts": 2}}


def test_first_message_is_a_copy():
    live = Live()
    live.update(a=1)
    with live.subscribe() as queue:
        live.update(a=2)
        first = queue.get_nowait()
    assert first == {"a": 1}


def test_close_and_unsubscribe():
    live = Live()
    with live.subscribe() as a, live.subscribe() as b:
        live.close()
        assert drain(a)[-1] is None and drain(b)[-1] is None
    live.update(x=1)  # nobody listening any more
    assert a.empty() and b.empty()
