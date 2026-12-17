"""Serve the exec-host app with uvicorn."""

import uvicorn

from runner.exechost._app import create_app
from runner.exechost._settings import ExecHostSettings


def main() -> None:
    settings = ExecHostSettings()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
