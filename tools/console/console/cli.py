"""console - the umbrella CLI for `evals` and `serve`."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

import uvicorn
from pydantic import ValidationError

from console.api import create_app
from console.config import BenchConfig
from console.evals.cli import add_subcommands, run_evals

if TYPE_CHECKING:
    from console.client import AppClient
    from console.evals.sim import SimUser

Server = Callable[[BenchConfig], None]


def serve(config: BenchConfig) -> None:
    """Run the receiver in the foreground; blocks until the process stops."""
    uvicorn.run(
        create_app(config),
        host=config.host,
        port=config.port,
        proxy_headers=True,
        forwarded_allow_ips=config.forwarded_allow_ips,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m console", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    add_subcommands(subparsers)

    serve_parser = subparsers.add_parser("serve", help="run the receiver alone")
    serve_parser.add_argument("--host", default=None, help="overrides CONSOLE_HOST")
    serve_parser.add_argument(
        "--port", type=int, default=None, help="overrides CONSOLE_PORT"
    )

    return parser


def _load_config(args: argparse.Namespace) -> BenchConfig | None:
    """The config, with `--host`/`--port` overriding CONSOLE_HOST/CONSOLE_PORT when
    given; or None with a message already on stderr."""
    try:
        if args.host is not None and args.port is not None:
            return BenchConfig(host=args.host, port=args.port)
        if args.host is not None:
            return BenchConfig(host=args.host)
        if args.port is not None:
            return BenchConfig(port=args.port)
        return BenchConfig()
    except ValidationError as exc:
        print(f"config error: {exc}", file=sys.stderr)  # noqa: T201 - reported to the operator
        return None


def main(
    argv: list[str] | None = None,
    *,
    client: AppClient | None = None,
    sim: SimUser | None = None,
    server: Server = serve,
) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "evals":
        return run_evals(args, client=client, sim=sim)
    if args.command == "serve":
        config = _load_config(args)
        if config is None:
            return 2
        server(config)
        return 0
    msg = f"unknown command {args.command!r}"
    raise AssertionError(msg)
