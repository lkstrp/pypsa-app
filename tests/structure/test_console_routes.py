"""Every app route `tools/console` calls is served by the app."""

import importlib.util
from pathlib import Path

import pytest

from tests.support.app import build_authenticated

_TABLE = Path(__file__).parents[2] / "tools/console/console/app_routes.py"


def _load():
    spec = importlib.util.spec_from_file_location("console_app_routes", _TABLE)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


routes = _load()


def test_every_route_is_served_by_the_app():
    # Auth, admin and run routes mount only in server mode with an exec runtime.
    served = {
        (method.upper(), path)
        for path, item in build_authenticated(runs={"exec_runtime": "unsafe-process"})
        .openapi()["paths"]
        .items()
        for method in item
    }
    missing = {name: spec for name, spec in routes.ROUTES.items() if spec not in served}
    assert not missing, (
        f"app routes the console calls are gone: {missing}. "
        "Port tools/console in the same PR."
    )


def test_route_formats_the_template():
    assert routes.route("session_view", session_id="x") == "/api/v1/agent/sessions/x"


def test_unknown_route_raises():
    with pytest.raises(KeyError):
        routes.route("nope")


def test_the_console_no_longer_lists_the_apps_sessions():
    assert "sessions_list" not in routes.ROUTES
