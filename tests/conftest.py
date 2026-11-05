import pytest

from growberry import config


@pytest.fixture
def anyio_backend():
    # async tests (marked anyio) run on asyncio, through anyio's pytest plugin
    return "asyncio"


@pytest.fixture
def make_config(tmp_path):
    """A fake-hardware configuration storing its data in tmp_path."""

    def make(**sections) -> config.Config:
        raw = {
            "hardware": {"fake": True},
            "sensors": {
                "interval": 30,
                "bme280": [{"name": "bottom", "address": 0x76}, {"name": "top", "address": 0x77}],
                "veml6030": [{"name": "light", "address": 0x48}],
            },
            "relays": {"pins": {"lamp": 22, "heater": 17}},
            "lamp": {"mode": "off"},
            "camera": {"interval": 3600, "only_with_light": True},
            "storage": {"path": str(tmp_path / "data"), "flush_interval": 3600},
        }
        for name, values in sections.items():
            raw[name] = {**raw.get(name, {}), **values}
        return config.parse(raw)

    return make


class Stop(Exception):
    """Raised by a patched asyncio.sleep to end a forever loop after one round."""


@pytest.fixture
def one_round(monkeypatch):
    """Make `module.asyncio.sleep` end the loop that calls it."""

    def patch(module):
        async def sleep(_):
            raise Stop

        monkeypatch.setattr(module.asyncio, "sleep", sleep)
        return Stop

    return patch
