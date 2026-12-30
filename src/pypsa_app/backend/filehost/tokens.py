"""Signed link tokens: ``<kid>.<base64url payload>.<HMAC-SHA256>``."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from runner.contentstore import is_digest

if TYPE_CHECKING:
    from pypsa_app.backend.settings import FileHostKey


MALFORMED: Final = "malformed"
SIGNATURE: Final = "signature"
EXPIRED: Final = "expired"

LinkAs = Literal["download", "inline", "text", "zip"]

LABEL_LENGTH = 32
_LABEL_DOMAIN = b"pypsa-app/file-host/workdir-label/v1\0"
_LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})


@dataclass(frozen=True)
class BlobSource:
    digest: str
    size: int


@dataclass(frozen=True)
class WorkdirRef:
    """A plain workdir file, signed by its absolute resolved path and stats."""

    path: str
    ino: int
    size: int
    mtime_ns: int
    ctime_ns: int
    digest: str | None


@dataclass(frozen=True)
class ZipSource:
    manifest_digest: str
    size: int


Source = BlobSource | WorkdirRef | ZipSource


@dataclass(frozen=True)
class Claims:
    source: Source
    as_: LinkAs
    filename: str
    exp: int


class TokenError(Exception):
    """A token that must not be served, `reason` picks the HTTP status."""

    def __init__(
        self,
        reason: Literal["malformed", "signature", "expired", "filename", "label"],
    ) -> None:
        super().__init__(reason)
        self.reason = reason


def window_end(now: float, ttl: int) -> int:
    """Return the end of the half-lifetime window `now` falls in."""
    half = max(ttl // 2, 1)
    return (int(now) // half + 1) * half


def window_exp(now: float, ttl: int) -> int:
    """Expiry that is stable across a half-lifetime window.

    A URL lives between 1x and 1.5x `ttl`.
    """
    return window_end(now, ttl) + ttl


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as e:
        raise TokenError(MALFORMED) from e


def _key_bytes(key: FileHostKey) -> bytes:
    return key.secret.get_secret_value().encode()


def _mac(key: FileHostKey, message: bytes) -> bytes:
    return hmac.new(_key_bytes(key), message, hashlib.sha256).digest()


def _digest_label(digest: str) -> str:
    if not is_digest(digest):
        msg = f"not a sha256 digest: {digest!r}"
        raise ValueError(msg)
    return digest[:LABEL_LENGTH]


def label_for(source: Source, key: FileHostKey) -> str:
    """Return the host label naming the content's origin.

    A digest label and a `w`/`z` label can never collide, since hex has neither letter.
    A workdir file never takes the label of its digest, which is cached and may be
    stale. Raises `ValueError` for a blob or zip not named by a digest.
    """
    if isinstance(source, BlobSource):
        return _digest_label(source.digest)
    if isinstance(source, ZipSource):
        return "z" + _digest_label(source.manifest_digest)
    material = json.dumps(
        [source.path, source.ino, source.size, source.mtime_ns, source.ctime_ns],
        separators=(",", ":"),
    ).encode()
    mac = hmac.new(_key_bytes(key), _LABEL_DOMAIN + material, hashlib.sha256)
    return "w" + mac.hexdigest()[:LABEL_LENGTH]


def _source_to_json(source: Source) -> dict[str, object]:
    if isinstance(source, BlobSource):
        return {"k": "b", "d": source.digest, "n": source.size}
    if isinstance(source, ZipSource):
        return {"k": "z", "d": source.manifest_digest, "n": source.size}
    return {
        "k": "w",
        "p": source.path,
        "i": source.ino,
        "n": source.size,
        "m": source.mtime_ns,
        "c": source.ctime_ns,
        "d": source.digest,
    }


def _as_int(value: object) -> int:
    """`int(value)` for the JSON scalars that `int` accepts, else `TypeError`."""
    if isinstance(value, (str, int, float)):
        return int(value)
    raise TypeError(MALFORMED)


def _source_from_json(data: dict[str, object]) -> Source:
    kind = data["k"]
    if kind == "b":
        return BlobSource(digest=str(data["d"]), size=_as_int(data["n"]))
    if kind == "z":
        return ZipSource(
            manifest_digest=str(data["d"]),
            size=_as_int(data["n"]),
        )
    if kind == "w":
        digest = data["d"]
        return WorkdirRef(
            path=str(data["p"]),
            ino=_as_int(data["i"]),
            size=_as_int(data["n"]),
            mtime_ns=_as_int(data["m"]),
            ctime_ns=_as_int(data["c"]),
            digest=None if digest is None else str(digest),
        )
    raise TokenError(MALFORMED)


def sign(claims: Claims, keys: list[FileHostKey]) -> str:
    """Sign with the first key.

    The payload is canonical, so equal claims give equal tokens.
    """
    key = keys[0]
    payload = json.dumps(
        {
            "a": claims.as_,
            "e": claims.exp,
            "f": claims.filename,
            "s": _source_to_json(claims.source),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode()
    head = f"{key.kid}.{_b64(payload)}"
    return f"{head}.{_b64(_mac(key, head.encode()))}"


def key_for(token: str, keys: list[FileHostKey]) -> FileHostKey | None:
    """Return the keyring entry a token names, None when the kid is unknown."""
    kid = token.partition(".")[0]
    return next((k for k in keys if k.kid == kid), None)


def verify(token: str, keys: list[FileHostKey], now: float) -> Claims:
    """Check signature and expiry. Filename and label are checked by the caller."""
    parts = token.split(".")
    if len(parts) != 3:  # noqa: PLR2004
        raise TokenError(MALFORMED)
    kid, payload_b64, sig = parts
    key = next((k for k in keys if k.kid == kid), None)
    if key is None:
        raise TokenError(SIGNATURE)
    expected = _b64(_mac(key, f"{kid}.{payload_b64}".encode()))
    if not hmac.compare_digest(expected.encode(), sig.encode()):
        raise TokenError(SIGNATURE)
    try:
        data = json.loads(_unb64(payload_b64))
        claims = Claims(
            source=_source_from_json(data["s"]),
            as_=data["a"],
            filename=str(data["f"]),
            exp=_as_int(data["e"]),
        )
    except (KeyError, TypeError, ValueError) as e:
        raise TokenError(MALFORMED) from e
    if claims.as_ not in ("download", "inline", "text", "zip"):
        raise TokenError(MALFORMED)
    if now >= claims.exp:
        raise TokenError(EXPIRED)
    return claims


def host_for(base_url: str, label: str) -> str:
    """Return the Host header value of a piece of content's origin."""
    parts = urllib.parse.urlsplit(base_url)
    host = (parts.hostname or "").lower()
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host in _LOOPBACK_NAMES or host.endswith(".localhost")
    if loopback:
        host = "localhost"
    # Browsers omit a default port from Host.
    default = {"http": 80, "https": 443}.get(parts.scheme)
    port = f":{parts.port}" if parts.port and parts.port != default else ""
    return f"{label}.{host}{port}"


def link_url(base_url: str, claims: Claims, keys: list[FileHostKey]) -> str:
    """Return the full URL of a claim, labelled by the signing key's origin."""
    scheme = urllib.parse.urlsplit(base_url).scheme
    label = label_for(claims.source, keys[0])
    token = sign(claims, keys)
    name = urllib.parse.quote(claims.filename, safe="")
    return f"{scheme}://{host_for(base_url, label)}/{token}/{name}"
