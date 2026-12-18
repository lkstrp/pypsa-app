"""Display rules: what a response may claim to be, decided from the detected bytes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote

from pypsa_app.backend.settings import FILE_HOST_CODE_HOSTS, FILE_HOST_DATA_HOSTS

if TYPE_CHECKING:
    from pypsa_app.backend.filehost.tokens import LinkAs

Kind = Literal["png", "jpeg", "gif", "webp", "svg", "html", "other"]

HTML_INLINE_LIMIT = 32 * 1024 * 1024
_SNIFF_BYTES = 1024
_IMAGE_TYPES = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "svg": "image/svg+xml",
}
_HTML_START = (
    "<!doctype html",
    "<html",
    "<head",
    "<body",
    "<script",
    "<iframe",
    "<style",
)
_PROLOG = re.compile(r"<\?xml[^>]*\?>|<!--.*?-->|<!doctype(?!\s+html)[^>]*>", re.DOTALL)
_IMAGE_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
_SANDBOX = "sandbox"


@dataclass(frozen=True)
class NetworkPolicy:
    app_origins: tuple[str, ...] = ()
    code_hosts: tuple[str, ...] = FILE_HOST_CODE_HOSTS
    data_hosts: tuple[str, ...] = FILE_HOST_DATA_HOSTS


@dataclass(frozen=True)
class ResponseHeaders:
    content_type: str
    csp: str
    disposition: Literal["inline", "attachment"]


def detect(head: bytes) -> Kind:  # noqa: PLR0911
    """Return the type from magic bytes in the first 1024 bytes, never the extension."""
    head = head[:_SNIFF_BYTES]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    text = head.removeprefix(b"\xef\xbb\xbf").decode("utf-8", errors="ignore")
    text = text.lstrip().lower()
    # Prolog pieces may sit before the root in any order.
    while (m := _PROLOG.match(text)) is not None:
        text = text[m.end() :].lstrip()
    if text.startswith(_HTML_START):
        return "html"
    if text.startswith("<svg"):
        return "svg"
    return "other"


def content_disposition(disposition: str, filename: str) -> str:
    fallback = "".join(
        c if " " <= c <= "~" and c not in '"\\%' else "_" for c in filename
    )
    return (
        f'{disposition}; filename="{fallback}"; '
        f"filename*=UTF-8''{quote(filename, safe='')}"
    )


def _html_csp(policy: NetworkPolicy) -> str:
    code = " ".join(policy.code_hosts)
    data = " ".join(policy.data_hosts)
    ancestors = " ".join(policy.app_origins) or "'none'"
    return "; ".join(
        [
            "sandbox allow-scripts allow-same-origin allow-downloads",
            "default-src 'none'",
            f"script-src 'self' 'unsafe-inline' 'unsafe-eval' {code}".strip(),
            f"style-src 'self' 'unsafe-inline' {code}".strip(),
            f"font-src 'self' 'unsafe-inline' {code}".strip(),
            f"img-src 'self' data: blob: {data}".strip(),
            f"connect-src 'self' data: blob: {data}".strip(),
            "worker-src 'self' blob:",
            "frame-src 'none'",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'none'",
            f"frame-ancestors {ancestors}",
        ]
    )


def decide(
    kind: Kind,
    as_: LinkAs,
    sec_fetch_dest: str | None,
    size: int,
    policy: NetworkPolicy | None = None,
) -> ResponseHeaders:
    """Headers for a response, from the detected `kind`, never from the token.

    The token's `as_` can only narrow what the bytes allow.
    """
    policy = policy or NetworkPolicy()
    if as_ == "text":
        return ResponseHeaders("text/plain; charset=utf-8", _SANDBOX, "inline")
    if as_ == "inline":
        if kind in _IMAGE_TYPES:
            return ResponseHeaders(_IMAGE_TYPES[kind], _IMAGE_CSP, "inline")
        if kind == "html" and sec_fetch_dest == "iframe" and size <= HTML_INLINE_LIMIT:
            return ResponseHeaders("text/html", _html_csp(policy), "inline")
    return ResponseHeaders("application/octet-stream", _SANDBOX, "attachment")
