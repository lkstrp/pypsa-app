import pytest

from pypsa_app.backend.filehost.display import HTML_INLINE_LIMIT, decide, detect

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
SAMPLES = {
    "png": PNG,
    "jpeg": b"\xff\xd8\xff\xe0" + b"0" * 20,
    "gif": b"GIF89a" + b"0" * 20,
    "webp": b"RIFF\x00\x00\x00\x00WEBPVP8 ",
    "svg": b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg"/>',
    "html": b"\xef\xbb\xbf  \n<!DOCTYPE HTML><html></html>",
    "other": b"%PDF-1.7 ...",
}
IMAGE_TYPES = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "svg": "image/svg+xml",
}


@pytest.mark.parametrize("kind", SAMPLES)
def test_detect(kind: str) -> None:
    assert detect(SAMPLES[kind]) == kind


@pytest.mark.parametrize(
    "head",
    [
        b"<!-- note --><html><body>",
        b"<SCRIPT>alert(1)</SCRIPT>",
        b"<?xml version='1.0'?><!DOCTYPE html><html>",
        b"<html><svg></svg></html>",
    ],
)
def test_detect_html_wins(head: bytes) -> None:
    assert detect(head) == "html"


def test_detect_svg_after_doctype() -> None:
    head = b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "x"><svg/>'
    assert detect(head) == "svg"


@pytest.mark.parametrize("as_", ["download", "inline", "text", "zip"])
@pytest.mark.parametrize("kind", SAMPLES)
def test_display_matrix(kind: str, as_: str) -> None:
    rules = decide(kind, as_, "iframe", 100)  # type: ignore[arg-type]
    if as_ == "text":
        assert rules.content_type == "text/plain; charset=utf-8"
        assert rules.csp == "sandbox"
        assert rules.disposition == "inline"
    elif as_ == "inline" and kind in IMAGE_TYPES:
        assert rules.content_type == IMAGE_TYPES[kind]
        assert rules.csp == "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        assert rules.disposition == "inline"
    elif as_ == "inline" and kind == "html":
        assert rules.content_type == "text/html"
        assert rules.csp.startswith(
            "sandbox allow-scripts allow-same-origin allow-downloads;"
        )
        assert rules.disposition == "inline"
    else:
        assert rules.content_type == "application/octet-stream"
        assert rules.disposition == "attachment"


@pytest.mark.parametrize(
    ("dest", "size", "inline"),
    [
        ("iframe", 10, True),
        ("iframe", HTML_INLINE_LIMIT, True),
        ("iframe", HTML_INLINE_LIMIT + 1, False),
        ("document", 10, False),
        (None, 10, False),
    ],
)
def test_html_inline_only_in_iframe(
    dest: str | None, size: int, *, inline: bool
) -> None:
    rules = decide("html", "inline", dest, size)
    assert (rules.disposition == "inline") is inline


def test_html_csp_network_policy() -> None:
    from pypsa_app.backend.filehost.display import NetworkPolicy

    policy = NetworkPolicy(
        ("https://app.example",), ("code.example",), ("data.example",)
    )
    csp = decide("html", "inline", "iframe", 1, policy).csp
    for part in (
        "default-src 'none'",
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' code.example",
        "style-src 'self' 'unsafe-inline' code.example",
        "font-src 'self' 'unsafe-inline' code.example",
        "img-src 'self' data: blob: data.example",
        "connect-src 'self' data: blob: data.example",
        "worker-src 'self' blob:",
        "frame-ancestors https://app.example",
        "form-action 'none'",
    ):
        assert part in csp.split("; ")
    assert "allow-popups" not in csp
    assert "allow-top-navigation" not in csp
