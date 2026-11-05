"""Restart the service, reboot or power off the Pi, from the dashboard.

Through `sudo -n`: a sudoers rule must allow exactly these commands without
a password (see README). With fake hardware nothing runs, it would be the PC.
"""

import asyncio
import logging
from subprocess import DEVNULL, PIPE

log = logging.getLogger(__name__)

COMMANDS = {
    "restart": ["systemctl", "restart", "growberry"],
    "reboot": ["systemctl", "reboot"],
    "poweroff": ["systemctl", "poweroff"],
}
GRACE = 1.0  # seconds to wait for a quick failure, e.g. a password required


class Failed(Exception):
    pass


async def run(action: str, fake: bool) -> None:
    """Start an action. Returns once it is under way: `systemctl restart`
    only ends after stopping us, the others return at once."""
    if action not in COMMANDS:
        raise ValueError(f"unknown action: {action}")
    cmd = COMMANDS[action]
    if fake:
        log.info("fake hardware, not running: %s", " ".join(cmd))
        return
    log.info("running: %s", " ".join(cmd))
    proc = await asyncio.create_subprocess_exec("sudo", "-n", *cmd, stdin=DEVNULL, stdout=DEVNULL, stderr=PIPE)
    try:
        _, err = await asyncio.wait_for(proc.communicate(), GRACE)
    except TimeoutError:
        return  # still running: on its way
    # killed by a signal: systemd is stopping us, with it, so it works
    if proc.returncode > 0:
        raise Failed(err.decode().strip() or f"{' '.join(cmd)} failed ({proc.returncode})")
