# Notes for agents

Read [README.md](README.md) first: hardware, architecture, how to run.
`LOCAL.md`, if present (not in git), holds notes on this installation:
network, addresses, devices.

- Code, comments, docs and commits in English.
- Python ≥ 3.11 (the Pi runs Raspberry Pi OS), managed with `uv`.
- Everything must keep running on a PC with `hardware.fake = true`: every
  real driver in `growberry/hw/` needs a fake counterpart in
  `growberry/hw/fake.py`. Hardware-only libraries (`smbus2`, `gpiozero`) are
  imported lazily, only when building real hardware.
- The Pi 3 is small (1 GB RAM, SD card): keep dependencies few, no frontend
  build step, batch disk writes.
- Relays switch mains (230 V AC). Safe default is OFF: relays start off and
  are released on shutdown.
- The wiring diagram `docs/GrowBerry.odg` is drawn by hand by the user in
  LibreOffice; do not replace it with generated diagrams (WireViz was tried
  and rejected). The README shows its export, `docs/GrowBerry.jpg`.
- `docs/fan-circuit.svg` is the schematic of `docs/fan-circuit.html`,
  standalone for the README: change one, change the other.

## Working on the Pi

- SSH to `berry@growberry.local` (mDNS, may resolve to IPv6 link-local
  only; addresses in `LOCAL.md`), key auth. `berry` runs the service and
  owns the checkout; it has no other sudo than the rule below. The admin
  user (in `LOCAL.md`, or ask the user) has full sudo with a password, so
  ask the user to run anything else that needs root.
- The checkout lives in `/home/berry/growberry`, with its own
  `growberry.toml` (`hardware.fake = false`, not in git). Deploy from the PC:

  ```sh
  rsync -a --exclude .venv --exclude data --exclude growberry.toml \
    --exclude docs --exclude __pycache__ \
    ./ berry@growberry.local:growberry/
  ssh berry@growberry.local 'cd growberry && ~/.local/bin/uv sync --extra pi && sudo -n systemctl restart growberry'
  ```

- `berry`'s passwordless sudo covers exactly `systemctl restart growberry`,
  `systemctl restart ustreamer`, `systemctl reboot` and
  `systemctl poweroff`, nothing else (the last two are for the dashboard
  menu: never run them without asking).
- Logs: `journalctl -u growberry`, `journalctl -u ustreamer`.
- The webcam sees the relay board: toggling a relay and grabbing
  `http://<pi>:8081/snapshot` is a handy way to check a channel.
- Sensors are opened lazily and reopened after I/O errors: they can be
  plugged while the service runs.
