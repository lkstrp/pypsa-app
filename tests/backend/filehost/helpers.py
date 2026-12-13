"""A file-host app on a fixed origin and a client that reaches its subdomains."""

from urllib.parse import urlsplit

from pydantic import SecretStr
from starlette.testclient import TestClient

from pypsa_app.backend.filehost.app import create_file_host_app
from pypsa_app.backend.settings import FileHostKey

BASE = "https://files.example.org"
APP = "https://app.example.org"
KEY = FileHostKey(kid="k1", secret=SecretStr("s" * 32))


def make_client(
    *, base: str = BASE, keys: list[FileHostKey] | None = None
) -> TestClient:
    app = create_file_host_app(
        base_url=base,
        app_origins=[APP],
        keys=keys or [KEY],
        code_hosts=["code.example"],
        data_hosts=["data.example"],
    )
    return TestClient(app, base_url=base, raise_server_exceptions=True)


def get(client: TestClient, url: str, **headers: str):
    parts = urlsplit(url)
    return client.get(parts.path, headers={"host": parts.netloc, **headers})
