"""The Katalog: the public catalog of solved runs."""

import urllib.parse
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from pypsa_app.backend.settings.common import env_var, is_loopback_host


def _katalog_url(url: str) -> str:
    """Accept empty, https, or http for a loopback host, without a trailing slash."""
    if not url:
        return url
    # No message quotes the URL, it may hold credentials.
    msg = (
        f"{env_var('katalog.url')} must be an https:// URL, or http:// for a "
        "loopback host, without user info, query or fragment"
    )
    try:
        parsed = urllib.parse.urlsplit(url)
        _ = parsed.port
    except ValueError:
        raise ValueError(msg) from None
    host = parsed.hostname
    if not host or not (
        parsed.scheme == "https" or (parsed.scheme == "http" and is_loopback_host(host))
    ):
        raise ValueError(msg)
    if "@" in parsed.netloc or "?" in url or "#" in url:
        raise ValueError(msg)
    return url.rstrip("/")


class KatalogSettings(BaseModel):
    """The public catalog of solved runs."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    url: Annotated[str, AfterValidator(_katalog_url)] = Field(
        default="",
        description=(
            "Public address of the Katalog, the catalog of solved runs, "
            "empty turns it off"
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Katalog"},
    )
