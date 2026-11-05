"""Command line entry point: growberry [-c growberry.toml]"""

import argparse
import logging
from pathlib import Path

import uvicorn

from growberry import config, logs
from growberry.service import Growberry
from growberry.web.app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(prog="growberry")
    parser.add_argument("-c", "--config", type=Path, default=Path("growberry.toml"))
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logs.setup(args.verbose)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per snapshot
    cfg = config.load(args.config)
    gb = Growberry(cfg)
    server = uvicorn.Server(uvicorn.Config(
        create_app(gb), host=cfg.server.host, port=cfg.server.port, timeout_graceful_shutdown=2,
        log_config=None, access_log=False,  # our logging setup; no line per request
    ))

    # uvicorn waits for open connections before shutting down: end the
    # never-ending SSE streams (live state, logs) as soon as we are asked to stop
    handle_exit = server.handle_exit

    def on_exit(sig, frame):
        if gb.loop:
            gb.loop.call_soon_threadsafe(gb.live.close)
        handle_exit(sig, frame)

    server.handle_exit = on_exit
    server.run()


if __name__ == "__main__":
    main()
