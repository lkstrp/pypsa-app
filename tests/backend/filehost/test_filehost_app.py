import hashlib
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from pypsa_app.backend.filehost import sources
from pypsa_app.backend.filehost.tokens import (
    BlobSource,
    Claims,
    TokenError,
    WorkdirRef,
    ZipSource,
    host_for,
    label_for,
    link_url,
    sign,
    verify,
    window_exp,
)
from pypsa_app.backend.settings import FileHostKey
from tests.backend.filehost.helpers import APP, BASE, KEY, get, make_client
from tests.support.fifo import call_without_blocking
from tests.support.waiting import fs_clock_past

OLD = FileHostKey(kid="k0", secret=SecretStr("o" * 32))
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4
HTML = b"<!doctype html><html><script>1</script></html>"


def ref_for(path: Path, *, digest: str | None = None) -> WorkdirRef:
    st = path.stat()
    return WorkdirRef(
        str(path), st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, digest
    )


def mint(
    path: Path,
    *,
    as_: str = "inline",
    name: str | None = None,
    digest: str | None = None,
    keys: list[FileHostKey] | None = None,
    exp: int | None = None,
    base: str = BASE,
) -> str:
    claims = Claims(
        ref_for(path, digest=digest),
        as_,
        name or path.name,
        exp or int(time.time()) + 300,
    )
    return link_url(base, claims, keys or [KEY])


@pytest.fixture
def png(tmp_path: Path) -> Path:
    p = tmp_path / "plot.html"  # extension lies on purpose
    p.write_bytes(PNG)
    return p


def test_serves_by_bytes_not_extension(png: Path) -> None:
    r = get(make_client(), mint(png))
    assert r.status_code == 200
    assert r.content == PNG
    assert r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["cache-control"].startswith("private, max-age=")
    assert r.headers["cache-control"].endswith(", immutable")
    assert "plot.html" in r.headers["content-disposition"]


def test_svg_named_png(tmp_path: Path) -> None:
    p = tmp_path / "a.png"
    p.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
    r = get(make_client(), mint(p))
    assert r.headers["content-type"] == "image/svg+xml"


def test_html_named_txt_is_attachment_without_iframe(tmp_path: Path) -> None:
    p = tmp_path / "a.txt"
    p.write_bytes(HTML)
    c = make_client()
    url = mint(p)
    r = get(c, url)
    assert r.headers["content-type"] == "application/octet-stream"
    assert r.headers["content-disposition"].startswith("attachment")
    r = get(c, url, **{"sec-fetch-dest": "document"})
    assert r.headers["content-disposition"].startswith("attachment")
    r = get(c, url, **{"sec-fetch-dest": "iframe"})
    assert r.headers["content-type"] == "text/html"
    assert (
        "frame-ancestors https://app.example.org"
        in r.headers["content-security-policy"]
    )


def test_text_is_plain_and_sandboxed(tmp_path: Path) -> None:
    p = tmp_path / "a.html"
    p.write_bytes(HTML)
    r = get(make_client(), mint(p, as_="text"))
    assert r.headers["content-type"] == "text/plain; charset=utf-8"
    assert r.headers["content-security-policy"] == "sandbox"


@pytest.mark.parametrize(
    "mangle",
    [
        lambda url: url[:-2] + "AA",
        lambda url: url.replace("//", "//x", 1),
        lambda url: url.replace("example.org", "evil.org"),
        lambda url: url.rsplit("/", 1)[0] + "/other.html",
    ],
    ids=["signature", "host-label", "domain", "filename"],
)
def test_a_tampered_link_is_refused(png: Path, mangle) -> None:
    r = get(make_client(), mangle(mint(png)))
    assert r.status_code == 403
    assert r.headers["x-content-type-options"] == "nosniff"


def test_unknown_key_refused(png: Path) -> None:
    other = FileHostKey(kid="k1", secret=SecretStr("x" * 32))
    assert get(make_client(), mint(png, keys=[other])).status_code == 403


def test_old_key_still_verifies(png: Path) -> None:
    url = mint(png, keys=[OLD])
    assert get(make_client(keys=[KEY, OLD]), url).status_code == 200
    assert get(make_client(keys=[KEY]), url).status_code == 403


def test_expired(png: Path) -> None:
    r = get(make_client(), mint(png, exp=int(time.time()) - 1))
    assert r.status_code == 410


def test_non_ascii_signature_is_403() -> None:
    c = make_client()
    r = c.get("/k1.e30.%C3%A9/a.png", headers={"host": "x.files.example.org"})
    assert r.status_code == 403


def test_garbage_token(png: Path) -> None:
    c = make_client()
    label = label_for(ref_for(png), KEY)
    assert (
        c.get("/nope/x", headers={"host": f"{label}.files.example.org"}).status_code
        == 403
    )
    assert c.get("/", headers={"host": "files.example.org"}).status_code == 404


def test_range_slices(png: Path) -> None:
    c, url = make_client(), mint(png)
    r = get(c, url, range="bytes=10-19")
    assert r.status_code == 206
    assert r.content == PNG[10:20]
    assert r.headers["content-range"] == f"bytes 10-19/{len(PNG)}"
    assert get(c, url, range="bytes=-5").content == PNG[-5:]
    assert get(c, url, range=f"bytes={len(PNG) - 3}-").content == PNG[-3:]
    r = get(c, url, range=f"bytes={len(PNG)}-")
    assert r.status_code == 416
    assert r.headers["content-range"] == f"bytes */{len(PNG)}"
    r = get(c, url, range="bytes=0-1,5-6")
    assert r.status_code == 200
    assert r.content == PNG


def test_head(png: Path) -> None:
    from urllib.parse import urlsplit

    url = mint(png)
    parts = urlsplit(url)
    r = make_client().head(parts.path, headers={"host": parts.netloc})
    assert r.status_code == 200
    assert r.headers["content-length"] == str(len(PNG))


def test_missing_and_changed_file_are_404(png: Path) -> None:
    c, url = make_client(), mint(png)
    png.write_bytes(PNG + b"x")
    assert get(c, url).status_code == 404
    png.unlink()
    assert get(c, url).status_code == 404


def test_swapped_symlink_refused(tmp_path: Path, png: Path) -> None:
    c, url = make_client(), mint(png)
    secret = tmp_path / "secret"
    secret.write_bytes(PNG)
    png.unlink()
    png.symlink_to(secret)
    assert get(c, url).status_code == 404


def test_cut_when_rewritten_mid_stream(tmp_path: Path, monkeypatch) -> None:
    p = tmp_path / "big.bin"
    data = os.urandom(8 * sources.CHUNK_SIZE)
    p.write_bytes(data)
    c, url = make_client(), mint(p, as_="download")
    real = os.pread
    calls = []

    def pread(fd, n, off):
        calls.append(off)
        if len(calls) == 3:
            p.write_bytes(data[:-1] + b"Z")
            os.utime(p, ns=(0, time.time_ns() + 10**9))
        return real(fd, n, off)

    monkeypatch.setattr(sources.os, "pread", pread)
    with pytest.raises(sources.StreamCutError):
        get(c, url)


def test_cut_on_digest_mismatch(tmp_path: Path) -> None:
    body = b"a" * (4 * sources.CHUNK_SIZE)
    p = tmp_path / "d.bin"
    p.write_bytes(body)
    wrong = hashlib.sha256(b"b").hexdigest()
    c = make_client()
    with pytest.raises(sources.StreamCutError):
        get(c, mint(p, as_="download", digest=wrong))
    right = hashlib.sha256(body).hexdigest()
    r = get(c, mint(p, as_="download", digest=right))
    assert r.content == body
    # A ranged read skips the digest check.
    r = get(c, mint(p, as_="download", digest=wrong), range="bytes=0-9")
    assert r.status_code == 206


def test_digest_label_binds_origin(tmp_path: Path) -> None:
    p = tmp_path / "d.bin"
    p.write_bytes(b"a")
    digest = hashlib.sha256(b"a").hexdigest()
    blob = label_for(BlobSource(digest, 1), KEY)
    url = mint(p, as_="download", digest=digest)

    assert blob == digest[:32]
    assert url.split("//")[1].split(".")[0] != blob
    assert label_for(ref_for(p, digest=digest), KEY) == label_for(ref_for(p), KEY)
    assert get(make_client(), url).status_code == 200


def test_a_rewrite_with_restored_stats_gets_a_new_origin(tmp_path: Path) -> None:
    p = tmp_path / "page.html"
    p.write_bytes(HTML)
    digest = hashlib.sha256(HTML).hexdigest()
    before = p.stat()
    old = mint(p, digest=digest)
    old_label = label_for(ref_for(p, digest=digest), KEY)

    after = before
    # A rewrite within the kernel's coarse clock tick keeps the ctime.
    while after.st_ctime_ns == before.st_ctime_ns:
        p.write_bytes(HTML.replace(b"1", b"2"))
        os.utime(p, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = p.stat()
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )

    assert label_for(ref_for(p, digest=digest), KEY) != old_label
    assert get(make_client(), old).status_code == 404


def test_pinning_a_parquet_file_keeps_its_downloads_and_links(tmp_path: Path) -> None:
    p = tmp_path / "buses.parquet"
    p.write_bytes(b"PAR1" + b"x" * (3 * sources.CHUNK_SIZE))
    ref = ref_for(p)
    old = mint(p)
    body = sources.WorkdirFile(ref).iter_range(0, ref.size - 1)
    got = next(body)

    fs_clock_past(ref.ctime_ns, tmp_path / "probe")
    os.link(p, tmp_path / "pin")

    assert p.stat().st_ctime_ns != ref.ctime_ns
    assert got + b"".join(body) == p.read_bytes()
    assert get(make_client(), old).content == p.read_bytes()


@pytest.mark.parametrize("source", [BlobSource, ZipSource])
@pytest.mark.parametrize("digest", ["evil.example#", "", "A" * 64, "a" * 63], ids=repr)
def test_a_non_digest_never_becomes_a_host(source: type, digest: str) -> None:
    claims = Claims(source(digest, 1), "download", "f", 1000)
    with pytest.raises(ValueError, match="digest"):
        link_url(BASE, claims, [KEY])


def test_workdir_label_without_digest_changes_per_edit(tmp_path: Path) -> None:
    p = tmp_path / "e.bin"
    p.write_bytes(b"a")
    first = label_for(ref_for(p), KEY)
    os.utime(p, ns=(0, 12345))
    second = label_for(ref_for(p), KEY)
    assert first.startswith("w")
    assert len(first) == 33
    assert first != second


def test_cors_echoes_app_origin_only(png: Path) -> None:
    c, url = make_client(), mint(png)
    r = get(c, url, origin=APP)
    assert r.headers["access-control-allow-origin"] == APP
    assert "access-control-allow-credentials" not in r.headers
    r = get(c, url, origin="https://evil.example")
    assert "access-control-allow-origin" not in r.headers
    assert r.headers["vary"] == "Origin, Sec-Fetch-Dest"
    assert get(c, url).headers["vary"] == "Origin, Sec-Fetch-Dest"


def test_a_loopback_base_requires_the_localhost_host(png: Path) -> None:
    base = "http://127.0.0.1:8001"
    c = make_client(base=base)
    url = mint(png, base=base)
    assert ".localhost:8001/" in url
    assert get(c, url).status_code == 200
    label = url.split("//")[1].split(".")[0]
    r = c.get(url.split("8001", 1)[1], headers={"host": f"{label}.127.0.0.1:8001"})
    assert r.status_code == 403
    assert (
        c.get(url.split("8001", 1)[1], headers={"host": "evil.test"}).status_code == 403
    )


def test_tokens_roundtrip_and_stable() -> None:
    ref = WorkdirRef("/x/y", 1, 2, 3, 4, None)
    claims = Claims(ref, "inline", "y", 1000)
    assert sign(claims, [KEY]) == sign(claims, [KEY])
    assert verify(sign(claims, [KEY]), [KEY], 0) == claims
    with pytest.raises(TokenError) as e:
        verify(sign(claims, [KEY]), [KEY], 1000)
    assert e.value.reason == "expired"
    with pytest.raises(TokenError) as e:
        verify("a.b", [KEY], 0)
    assert e.value.reason == "malformed"


def test_window_exp() -> None:
    assert window_exp(0, 300) == 450
    assert window_exp(149, 300) == 450
    assert window_exp(150, 300) == 600
    for now in (0, 77, 149.9, 150, 1234):
        assert 300 < window_exp(now, 300) - now <= 450


def test_host_for_forms() -> None:
    assert host_for("https://files.example.org", "abc") == "abc.files.example.org"
    assert host_for("http://localhost:8001", "abc") == "abc.localhost:8001"
    assert host_for("https://files.example.org:443", "abc") == "abc.files.example.org"
    assert host_for("http://files.example.org:80", "abc") == "abc.files.example.org"
    assert (
        host_for("https://files.example.org:8443", "abc")
        == "abc.files.example.org:8443"
    )


def test_huge_range_bound_is_unsatisfiable_and_closes_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "a.png"
    p.write_bytes(PNG)
    fds: list[int] = []
    real_open = os.open

    def tracking_open(path: str, *a: Any, **k: Any) -> int:
        fd = real_open(path, *a, **k)
        if str(path) == p.name:
            fds.append(fd)
            # A folder walked on the way may have had the same number.
            closed.clear()
        return fd

    closed: list[int] = []
    real_close = os.close

    def tracking_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", tracking_open)
    monkeypatch.setattr(os, "close", tracking_close)
    r = get(make_client(), mint(p), range="bytes=" + "9" * 5000 + "-")
    assert r.status_code == 416
    assert fds
    assert set(fds) <= set(closed)


def test_huge_range_end_and_suffix_are_clamped(png: Path) -> None:
    c, url = make_client(), mint(png)
    r = get(c, url, range="bytes=0-" + "9" * 5000)
    assert (r.status_code, len(r.content)) == (206, len(PNG))
    r = get(c, url, range="bytes=-" + "9" * 5000)
    assert (r.status_code, len(r.content)) == (206, len(PNG))


def _swap_leaf(path: Path) -> None:
    aside = path.parent.parent / "aside"
    path.rename(aside)
    path.symlink_to(aside)


def _swap_parent(path: Path) -> None:
    aside = path.parent.parent / "aside"
    path.parent.rename(aside)
    path.parent.symlink_to(aside)


def _swap_for_fifo(path: Path) -> None:
    path.unlink()
    os.mkfifo(path)


@pytest.mark.parametrize("swap", [_swap_leaf, _swap_parent, _swap_for_fifo])
def test_a_workdir_file_swapped_after_signing_is_gone(
    tmp_path: Path, swap: Callable[[Path], None]
) -> None:
    p = tmp_path / "d" / "out.csv"
    p.parent.mkdir()
    p.write_bytes(b"a,b")
    url = mint(p)
    swap(p)

    response = call_without_blocking(p, lambda: get(make_client(), url))

    assert response.status_code == 404
