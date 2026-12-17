"""`pull_plan`: which hashes the hub pulls and which blobs stay on the cluster."""

from __future__ import annotations

from typing import Any

import pytest

from runner._errors import TransportError
from runner._transports.slurm_ssh import pull_plan

A, B, C, D = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)


def _row(path: str, digest: str, size: int = 1) -> dict[str, Any]:
    return {"path": path, "hash": digest, "size": size}


def _doc(
    files: list[dict[str, Any]], blobs: list[dict[str, Any]] | None = None, **extra: Any
) -> dict[str, Any]:
    return {"files": files, "blobs": blobs or [], **extra}


@pytest.mark.parametrize(
    ("document", "roots", "pull", "site_held"),
    [
        pytest.param(_doc([]), [], set(), {}, id="empty"),
        pytest.param(
            _doc([_row("results/a.nc", A, 3), _row("scripts/b.py", B)]),
            ["results"],
            {B},
            {A: 3},
            id="rows-inside-and-outside-the-roots",
        ),
        pytest.param(
            _doc([_row("results/a.nc", A, 3), _row("data/c.csv", C, 5)]),
            ["/results/", "data/"],
            set(),
            {A: 3, C: 5},
            id="roots-with-leading-or-trailing-slash",
        ),
        pytest.param(
            _doc([_row("scripts/b.py", B)], bundle_hash=D),
            [],
            {B, D},
            {},
            id="bundle-hash-set",
        ),
        pytest.param(
            _doc([_row("scripts/b.py", B)], bundle_hash=None),
            [],
            {B},
            {},
            id="bundle-hash-none",
        ),
        pytest.param(
            _doc([_row("scripts/b.py", B)], bundle_hash=""),
            [],
            {B},
            {},
            id="bundle-hash-empty",
        ),
        pytest.param(
            _doc([_row("results/a.nc", A, 7)], [{"hash": C, "size": 2}]),
            ["results"],
            set(),
            {A: 7},
            id="retrieved-row-already-in-the-base-is-site-held",
        ),
        pytest.param(
            _doc([_row("results/a.nc", A, 7), _row("scripts/copy.nc", A, 7)]),
            ["results"],
            {A},
            {},
            id="hash-also-on-a-pulled-row-is-pulled-not-held",
        ),
        pytest.param(
            _doc([{"path": "scripts/b.py", "hash": B}]),
            [],
            {B},
            {},
            id="pulled-row-without-size",
        ),
        pytest.param(
            _doc([_row("scripts/b.py", B)], bundle_hash=0),
            [],
            {B},
            {},
            id="falsy-non-str-bundle-hash",
        ),
        pytest.param(
            _doc([{"path": "results/a.nc", "hash": A, "size": "big"}]),
            ["results"],
            set(),
            {A: "big"},
            id="non-int-size",
        ),
    ],
)
def test_pull_plan(
    document: dict[str, Any],
    roots: list[str],
    pull: set[str],
    site_held: dict[str, int],
) -> None:
    plan = pull_plan(document, roots)

    assert plan.pull == pull
    assert plan.site_held == site_held


@pytest.mark.parametrize(
    "document",
    [
        pytest.param(_doc([_row("scripts/b.py", "abc")]), id="hash-in-a-row"),
        pytest.param(
            _doc([_row("results/a.nc", A)], [{"hash": "../x", "size": 1}]),
            id="hash-in-a-blob",
        ),
        pytest.param(
            _doc([_row("results/a.nc", A)], bundle_hash="A" * 64), id="bundle-hash"
        ),
    ],
)
def test_pull_plan_refuses_a_malformed_hash(document: dict[str, Any]) -> None:
    with pytest.raises(TransportError, match="malformed hash"):
        pull_plan(document, ["results"])


@pytest.mark.parametrize(
    "document",
    [
        pytest.param([], id="not-an-object"),
        pytest.param("proposal", id="a-scalar"),
        pytest.param({"blobs": []}, id="files-missing"),
        pytest.param({"files": {}, "blobs": []}, id="files-not-a-list"),
        pytest.param({"files": []}, id="blobs-missing"),
        pytest.param({"files": [], "blobs": None}, id="blobs-not-a-list"),
        pytest.param(_doc(["row"]), id="file-row-not-an-object"),
        pytest.param(_doc([], [A]), id="blob-not-an-object"),
        pytest.param(_doc([{"path": "scripts/b.py"}]), id="file-row-without-hash"),
        pytest.param(_doc([{"hash": B}]), id="file-row-without-path"),
        pytest.param(
            _doc([{"path": "scripts/b.py", "hash": ["x"]}]), id="file-row-hash-not-str"
        ),
        pytest.param(_doc([{"path": 7, "hash": B}]), id="file-row-path-not-str"),
        pytest.param(_doc([], [{"size": 1}]), id="blob-without-hash"),
        pytest.param(_doc([], [{"hash": 7, "size": 1}]), id="blob-hash-not-str"),
        pytest.param(_doc([], [{"hash": A}]), id="blob-without-size"),
        pytest.param(_doc([], bundle_hash=["x"]), id="bundle-hash-not-str"),
        pytest.param(
            _doc([{"path": "results/a.nc", "hash": A}]),
            id="site-held-row-without-size",
        ),
    ],
)
def test_pull_plan_refuses_a_malformed_proposal(document: Any) -> None:
    with pytest.raises(TransportError, match=r"proposal\.json is malformed"):
        pull_plan(document, ["results"])


def test_the_refusal_never_echoes_the_proposal() -> None:
    with pytest.raises(TransportError) as raised:
        pull_plan({"files": [{"path": "secret-path"}], "blobs": []}, [])

    assert "secret-path" not in str(raised.value)
