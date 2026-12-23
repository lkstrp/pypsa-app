"""`python -m console`: serve the console in the foreground."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from typing import Any

import uvicorn
from pydantic import ValidationError
from pydantic_settings import SettingsError

from console.app import create_app
from console.config import ConsoleConfig, bind_allowed
from console.store.db import StoreError, open_db

Server = Callable[[ConsoleConfig], None]


def serve(config: ConsoleConfig) -> None:
    """Run the console until the process stops."""
    db = open_db(config.db_path)
    try:
        uvicorn.run(
            create_app(config, db=db),
            host=config.host,
            port=config.port,
            proxy_headers=True,
            forwarded_allow_ips=config.forwarded_allow_ips,
        )
    finally:
        db.close()


def _load_config(args: argparse.Namespace) -> ConsoleConfig | None:
    """Return the config, or None with a message already on stderr.

    `--host`/`--port` override CONSOLE_HOST/CONSOLE_PORT when given.
    """
    update: dict[str, Any] = {}
    if args.host is not None:
        update["host"] = args.host
    if args.port is not None:
        update["port"] = args.port
    try:
        return ConsoleConfig(**update)
    except (SettingsError, ValidationError) as exc:
        print(f"config error: {exc}", file=sys.stderr)  # noqa: T201 - reported to the operator
        return None


def main(argv: list[str] | None = None, *, server: Server = serve) -> int:
    parser = argparse.ArgumentParser(prog="python -m console", description=__doc__)
    parser.add_argument("--host", default=None, help="overrides CONSOLE_HOST")
    parser.add_argument("--port", type=int, default=None, help="overrides CONSOLE_PORT")
    config = _load_config(parser.parse_args(argv))
    if config is None:
        return 2
    if not bind_allowed(config.host, config.behind_proxy):
        print(  # noqa: T201 - reported to the operator
            f"refusing to bind {config.host}: set CONSOLE_BEHIND_PROXY=true "
            "when a proxy guards this address",
            file=sys.stderr,
        )
        return 2
    try:
        server(config)
    except StoreError as exc:
        print(exc, file=sys.stderr)  # noqa: T201 - reported to the operator
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
