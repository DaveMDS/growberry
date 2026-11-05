"""System actions: restart, reboot, power off through sudo."""

import asyncio

import pytest

from growberry import system

pytestmark = pytest.mark.anyio


@pytest.fixture
def sudo(monkeypatch):
    """Run a shell script instead of sudo, recording the command asked."""

    def patch(script):
        asked = []
        real = asyncio.create_subprocess_exec

        async def exec_(*args, **kwargs):
            asked.append(args)
            return await real("sh", "-c", script, **kwargs)

        monkeypatch.setattr(system.asyncio, "create_subprocess_exec", exec_)
        return asked

    return patch


async def test_runs_through_sudo(sudo):
    asked = sudo("exit 0")
    await system.run("poweroff", fake=False)
    assert asked == [("sudo", "-n", "systemctl", "poweroff")]


async def test_fake_runs_nothing(sudo):
    asked = sudo("exit 0")
    await system.run("reboot", fake=True)
    assert asked == []


async def test_unknown_action(sudo):
    sudo("exit 0")
    with pytest.raises(ValueError, match="unknown action"):
        await system.run("format", fake=False)


async def test_password_required(sudo):
    sudo("echo 'sudo: a password is required' >&2; exit 1")
    with pytest.raises(system.Failed, match="a password is required"):
        await system.run("reboot", fake=False)


async def test_still_running_is_on_its_way(sudo, monkeypatch):
    # systemctl restart growberry waits for the restart, i.e. for us to stop
    monkeypatch.setattr(system, "GRACE", 0.1)
    sudo("sleep 5")
    await system.run("restart", fake=False)


async def test_killed_with_us_is_fine(sudo):
    # systemd stops the whole service, sudo and systemctl included
    sudo("kill -TERM $$")
    await system.run("restart", fake=False)
