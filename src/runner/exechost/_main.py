"""Serve the exec-host app with uvicorn."""

import sys

import uvicorn

from runner.exechost._settings import ExecHostSettings

# `microsandbox` installs `microsandbox_core` next to itself.
_SERVER_EXTRA_MODULES = ("microsandbox", "microsandbox_core")


def main() -> None:
    try:
        from runner.exechost._app import create_app  # noqa: PLC0415
    except ModuleNotFoundError as exc:
        if exc.name not in _SERVER_EXTRA_MODULES:
            raise
        sys.exit(
            f"The exec host needs {exc.name} from the server extra; install it with "
            "`uv sync --extra server` in a source checkout, or else "
            "`pip install 'pypsa-app[server]'`"
        )
    settings = ExecHostSettings()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
