"""The `/api/inbox` routes: list, detail, images, seen toggle, delete."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

from console.store.reports import FeedbackIn
from tests.helpers.otlp import turn_payload

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.fake_app import FakeApp

    Harness = tuple[FastAPI, httpx.AsyncClient, FakeApp]

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16


def _report(
    comment: str,
    *,
    kind: str = "bug",
    service: str = "pypsa-app",
    session_id: str | None = None,
    images: int = 0,
) -> FeedbackIn:
    body: dict[str, Any] = {
        "kind": kind,
        "comment": comment,
        "context": {
            "service_name": service,
            "mode": "server",
            "app_version": "1",
            "route": "/",
            "user_agent": "ua",
            "session_id": session_id,
        },
        "images": [
            {"name": "s", "media_type": "image/png", "data": ""} for _ in range(images)
        ],
    }
    return FeedbackIn.model_validate(body)


async def _seed(app: FastAPI, http: httpx.AsyncClient) -> dict[str, str]:
    with_spans, without_spans = str(uuid4()), str(uuid4())
    payload = await turn_payload(with_spans, "m1")
    await http.post(
        "/v1/traces",
        content=payload,
        headers={"content-type": "application/x-protobuf"},
    )
    feedback = app.state.feedback
    return {
        "a": feedback.add(
            _report("first", session_id=with_spans, images=1),
            trusted=True,
            decoded_images=[PNG],
        ),
        "b": feedback.add(
            _report("second", kind="idea", service="other", session_id=without_spans),
            trusted=False,
            decoded_images=[],
        ),
        "c": feedback.add(_report("third"), trusted=False, decoded_images=[]),
    }


async def test_list_is_newest_first_and_filters(console_app: Harness) -> None:
    app, http, _ = console_app
    ids = await _seed(app, http)

    rows = (await http.get("/api/inbox")).json()
    assert [r["id"] for r in rows] == [ids["c"], ids["b"], ids["a"]]

    async def ids_for(**params: str) -> list[str]:
        resp = await http.get("/api/inbox", params=params)
        return [r["id"] for r in resp.json()]

    assert await ids_for(kind="idea") == [ids["b"]]
    assert await ids_for(service_name="pypsa-app") == [ids["c"], ids["a"]]
    assert await ids_for(trusted="true") == [ids["a"]]
    assert await ids_for(trusted="false") == [ids["c"], ids["b"]]
    assert await ids_for(kind="bug", trusted="false") == [ids["c"]]


async def test_has_spans_only_for_session_with_spans(console_app: Harness) -> None:
    app, http, _ = console_app
    ids = await _seed(app, http)

    flags = {
        name: (await http.get(f"/api/inbox/{fid}")).json()["has_spans"]
        for name, fid in ids.items()
    }
    assert flags == {"a": True, "b": False, "c": False}


async def test_list_rows_flag_has_spans_only_for_session_with_spans(
    console_app: Harness,
) -> None:
    app, http, _ = console_app
    ids = await _seed(app, http)

    rows = (await http.get("/api/inbox")).json()

    by_id = {r["id"]: r["has_spans"] for r in rows}
    flags = {name: by_id[fid] for name, fid in ids.items()}
    assert flags == {"a": True, "b": False, "c": False}


async def test_detail_shape_and_unknown_id(console_app: Harness) -> None:
    app, http, _ = console_app
    ids = await _seed(app, http)

    body = (await http.get(f"/api/inbox/{ids['a']}")).json()
    assert body["comment"] == "first"
    assert body["image_urls"] == [f"/api/inbox/{ids['a']}/images/0"]
    assert (await http.get("/api/inbox/nope")).status_code == 404


async def test_image_bytes_and_content_type(console_app: Harness) -> None:
    app, http, _ = console_app
    ids = await _seed(app, http)

    resp = await http.get(f"/api/inbox/{ids['a']}/images/0")
    assert resp.status_code == 200
    assert resp.content == PNG
    assert resp.headers["content-type"] == "image/png"
    assert (await http.get(f"/api/inbox/{ids['a']}/images/1")).status_code == 404
    assert (await http.get(f"/api/inbox/{ids['b']}/images/0")).status_code == 404


async def test_seen_toggle(console_app: Harness) -> None:
    app, http, _ = console_app
    ids = await _seed(app, http)

    resp = await http.patch(f"/api/inbox/{ids['a']}", json={"seen": True})
    assert resp.status_code == 200
    assert resp.json()["seen"] is True
    assert {"context", "diagnostics", "has_spans"} <= resp.json().keys()
    assert (await http.get(f"/api/inbox/{ids['a']}")).json()["seen"] is True
    resp = await http.patch(f"/api/inbox/{ids['a']}", json={"seen": False})
    assert resp.json()["seen"] is False
    assert (await http.patch("/api/inbox/nope", json={"seen": True})).status_code == 404


async def test_delete_removes_row_and_files(console_app: Harness) -> None:
    app, http, _ = console_app
    ids = await _seed(app, http)
    path = app.state.feedback.image_path(ids["a"], 0)
    assert path is not None
    assert path.exists()

    resp = await http.delete(f"/api/inbox/{ids['a']}")

    assert resp.status_code == 204
    assert not path.exists()
    assert (await http.get(f"/api/inbox/{ids['a']}")).status_code == 404
    assert (await http.delete(f"/api/inbox/{ids['a']}")).status_code == 404


async def test_unknown_kind_filter_is_422(console_app: Harness) -> None:
    _, http, _ = console_app

    assert (await http.get("/api/inbox", params={"kind": "nope"})).status_code == 422


async def test_new_fields_in_rows_and_detail(console_app: Harness) -> None:
    app, http, _ = console_app
    ids = await _seed(app, http)

    row = next(r for r in (await http.get("/api/inbox")).json() if r["id"] == ids["a"])
    detail = (await http.get(f"/api/inbox/{ids['a']}")).json()

    for body in (row, detail):
        assert body["status"] == "untriaged"
        assert body["issue"] is None
        assert body["note"] is None
        assert "reporter" in body


async def test_list_filters_by_status(console_app: Harness) -> None:
    app, http, _ = console_app
    ids = await _seed(app, http)
    await http.put(
        f"/api/inbox/{ids['b']}/triage", json={"status": "filed", "issue": 7}
    )

    async def ids_for(status: str) -> list[str]:
        resp = await http.get("/api/inbox", params={"status": status})
        return [r["id"] for r in resp.json()]

    assert await ids_for("filed") == [ids["b"]]
    assert await ids_for("untriaged") == [ids["c"], ids["a"]]
    assert await ids_for("dismissed") == []
    resp = await http.get("/api/inbox", params={"status": "nope"})
    assert resp.status_code == 422


async def test_list_limit_and_offset(console_app: Harness) -> None:
    app, http, _ = console_app
    ids = await _seed(app, http)

    async def page(**params: int) -> list[str]:
        resp = await http.get("/api/inbox", params=params)
        return [r["id"] for r in resp.json()]

    assert await page(limit=2) == [ids["c"], ids["b"]]
    assert await page(limit=2, offset=2) == [ids["a"]]
    assert await page(offset=1) == [ids["b"], ids["a"]]
    for bad in ({"limit": 0}, {"limit": 501}, {"offset": -1}):
        assert (await http.get("/api/inbox", params=bad)).status_code == 422


async def test_triage_each_status(console_app: Harness) -> None:
    app, http, _ = console_app
    ids = await _seed(app, http)
    url = f"/api/inbox/{ids['a']}/triage"

    resp = await http.put(url, json={"status": "filed", "issue": 12, "note": "dup"})
    assert resp.status_code == 200
    assert {"context", "has_spans"} <= resp.json().keys()
    assert (resp.json()["status"], resp.json()["issue"]) == ("filed", 12)

    resp = await http.put(url, json={"status": "dismissed", "note": "not a bug"})
    body = (await http.get(f"/api/inbox/{ids['a']}")).json()
    assert resp.status_code == 200
    assert (body["status"], body["issue"], body["note"]) == (
        "dismissed",
        None,
        "not a bug",
    )

    resp = await http.put(url, json={"status": "untriaged", "issue": 3, "note": "x"})
    assert resp.status_code == 200
    body = (await http.get(f"/api/inbox/{ids['a']}")).json()
    assert (body["status"], body["issue"], body["note"]) == ("untriaged", None, None)


async def test_triage_rule_violations_are_422(console_app: Harness) -> None:
    app, http, _ = console_app
    ids = await _seed(app, http)
    url = f"/api/inbox/{ids['a']}/triage"

    assert (await http.put(url, json={"status": "filed"})).status_code == 422
    resp = await http.put(url, json={"status": "dismissed", "issue": 5})
    assert resp.status_code == 422
    assert (
        await http.put(url, json={"status": "filed", "issue": 0})
    ).status_code == 422
    resp = await http.put(url, json={"status": "dismissed", "note": "x" * 501})
    assert resp.status_code == 422
    assert (await http.get(f"/api/inbox/{ids['a']}")).json()["status"] == "untriaged"


async def test_triage_unknown_id_is_404(console_app: Harness) -> None:
    _, http, _ = console_app

    resp = await http.put("/api/inbox/nope/triage", json={"status": "untriaged"})

    assert resp.status_code == 404
