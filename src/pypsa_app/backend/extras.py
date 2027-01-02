"""Name the package of the server extra that is not installed."""

from importlib.util import find_spec
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pypsa_app.backend.settings import Settings

_HINT = (
    "install it with `uv sync --extra server` in a source checkout, "
    "or else `pip install 'pypsa-app[server]'`"
)
# What no server starts without, unlike sentry-sdk, needed only with a DSN.
_SERVER_PACKAGES = ("psycopg2", "boto3")


class MissingServerPackageError(RuntimeError):
    """A package of the server extra is not installed."""


def missing_package(purpose: str, package: str) -> MissingServerPackageError:
    """Return the error saying that `purpose` needs `package`."""
    msg = f"{purpose} needs {package} from the server extra; {_HINT}"
    return MissingServerPackageError(msg)


def require_server_packages(config: "Settings") -> None:
    """Refuse a server that lacks a package, naming all that are missing."""
    missing = [name for name in _SERVER_PACKAGES if find_spec(name) is None]
    if config.infra.sentry_dsn and find_spec("sentry_sdk") is None:
        missing.append("sentry-sdk")
    if missing:
        purpose = "Server mode"
        raise missing_package(purpose, " and ".join(missing))
