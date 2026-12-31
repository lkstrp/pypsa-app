"""Masking of passwords and keys in text bound for a log or a reply."""

import re

_SECRET_QUERY_KEY = re.compile("pass|secret|token|key", re.IGNORECASE)


def redact_url(value: str) -> str:
    """Mask the password and secret query values of a URL, else return it as is.

    No URL parser, which would split a password holding ``/``, ``?`` or ``#``.
    """
    scheme, separator, rest = value.partition("://")
    if not separator:
        return value
    if not rest.startswith("/"):
        userinfo, at, tail = rest.rpartition("@")
        user, colon, _ = userinfo.partition(":")
        if at and colon:
            rest = f"{user}:***@{tail}"
    base, mark, query = rest.partition("?")
    params = []
    for param in query.split("&"):
        key, equals, _ = param.partition("=")
        secret = equals and _SECRET_QUERY_KEY.search(key)
        params.append(f"{key}=***" if secret else param)
    return f"{scheme}://{base}{mark}{'&'.join(params)}"


def mask_key(text: str, key: str | None) -> str:
    """Replace every occurrence of ``key`` in ``text`` with ``***``."""
    return text.replace(key, "***") if key else text
