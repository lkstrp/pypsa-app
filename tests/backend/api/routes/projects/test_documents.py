"""The project document routes: one adapter over the document service."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.api.routes.project_charts import router as charts_router
from pypsa_app.backend.api.routes.project_documents import router
from pypsa_app.backend.models import (
    AgentMessage,
    Document,
    DocumentVersion,
    ProjectRole,
)
from pypsa_app.backend.schemas.directive import chart_directive
from pypsa_app.backend.schemas.documents import ChartBody, ReportBody, TableBody
from pypsa_app.backend.schemas.limits import json_bytes
from pypsa_app.backend.services.documents import service
from tests.support.agent_monitors import add_session
from tests.support.documents import compare_body, table_body
from tests.support.maps import map_layer_json
from tests.support.ratelimit import limit_expensive_to_one
from tests.support.statements import captured_statements
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    authenticate_as,
    editor_access,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((router, "/projects"), (charts_router, "/projects"))


class Setup:
    def __init__(self, app: FastAPI, db: Session) -> None:
        self.app = app
        self.db = db
        self.owner: User = add_user(db)
        self.project: Project = add_project(db, self.owner)
        self.client = TestClient(app)
        authenticate_as(app, self.owner)

    def url(self, tail: str = "", project: Project | None = None) -> str:
        return f"/projects/{(project or self.project).id}/documents{tail}"

    def report(self, name: str = "R", markdown: str = "hi") -> dict[str, Any]:
        res = self.client.post(
            self.url(),
            json={"kind": "report", "name": name, "body": {"markdown": markdown}},
        )
        assert res.status_code == 201, res.text
        return res.json()

    def login(self, role: ProjectRole | None) -> None:
        user = add_user(self.db)
        if role is not None:
            add_member(self.db, self.project, user, role)
        authenticate_as(self.app, user)


@pytest.fixture
def setup(app: FastAPI, db: Session) -> Setup:
    return Setup(app, db)


def test_each_kind_is_created_listed_and_read(setup: Setup) -> None:
    bodies = {
        "report": {"markdown": "x"},
        "map": {"version": 1, "layers": [map_layer_json()]},
        "chart": compare_body().model_dump(mode="json"),
        "table": table_body().model_dump(mode="json"),
    }
    for kind, body in bodies.items():
        res = setup.client.post(
            setup.url(), json={"kind": kind, "name": kind, "body": body}
        )
        assert res.status_code == 201, res.text
        made = res.json()
        assert made["kind"] == kind
        assert made["address"] == f"{kind}:{made['id']}"
        listed = setup.client.get(setup.url(), params={"kind": kind}).json()
        assert [i["id"] for i in listed] == [made["id"]]
        assert setup.client.get(setup.url(f"/{made['id']}")).json() == made


def test_create_without_a_body_uses_the_empty_one(setup: Setup) -> None:
    res = setup.client.post(setup.url(), json={"kind": "report", "name": "E"})
    assert res.status_code == 201
    assert res.json()["body"] == {"markdown": ""}
    chart = setup.client.post(setup.url(), json={"kind": "chart", "name": "C"})
    assert chart.status_code == 422


def test_save_versions_restore_and_read_an_old_version(setup: Setup) -> None:
    made = setup.report(markdown="one")
    path = setup.url(f"/{made['id']}")
    for number, text in ((1, "two"), (2, "three")):
        res = setup.client.put(
            path, json={"kind": "report", "version": number, "body": {"markdown": text}}
        )
        assert res.status_code == 200, res.text
    versions = setup.client.get(setup.url(f"/{made['id']}/versions")).json()
    assert [v["number"] for v in versions] == [3, 2, 1]

    restored = setup.client.post(setup.url(f"/{made['id']}/versions/1/restore"))
    assert restored.status_code == 200
    assert restored.json()["version"]["number"] == 4
    assert restored.json()["body"] == {"markdown": "one"}
    old = setup.client.get(path, params={"version": 2}).json()
    assert old["body"] == {"markdown": "two"}
    assert setup.client.get(path, params={"version": 9}).status_code == 404
    assert setup.client.get(path, params={"version": 0}).status_code == 422


def test_only_a_save_with_a_chart_body_counts_against_the_expensive_limit(
    setup: Setup,
) -> None:
    body = compare_body().model_dump(mode="json")
    chart = setup.client.post(
        setup.url(), json={"kind": "chart", "name": "C", "body": body}
    ).json()
    report = setup.report()
    limit_expensive_to_one(setup.app)

    def codes(made: dict[str, Any], **save: object) -> list[int]:
        url = setup.url(f"/{made['id']}")
        payload = {"kind": made["kind"], "version": 1, **save}
        return [setup.client.put(url, json=payload).status_code for _ in range(2)]

    assert codes(report, body=report["body"]) == [200, 200]
    assert codes(chart, name="D") == [200, 200]
    assert codes(chart, body=body) == [200, 429]


def test_a_stale_save_is_409_with_the_current_document(setup: Setup) -> None:
    made = setup.report()
    path = setup.url(f"/{made['id']}")
    setup.client.put(
        path, json={"kind": "report", "version": 1, "body": {"markdown": "new"}}
    )

    stale = setup.client.put(
        path, json={"kind": "report", "version": 1, "body": {"markdown": "lost"}}
    )

    assert stale.status_code == 409
    assert stale.json()["document"]["body"] == {"markdown": "new"}
    assert stale.json()["document"]["version"]["number"] == 2


def test_a_save_of_another_kind_is_422(setup: Setup) -> None:
    made = setup.report()
    res = setup.client.put(
        setup.url(f"/{made['id']}"),
        json={"kind": "map", "version": 1, "body": {"version": 1}},
    )
    assert res.status_code == 422
    assert "not a map" in res.json()["detail"]


def test_a_bad_body_is_422(setup: Setup) -> None:
    made = setup.report()
    res = setup.client.put(
        setup.url(f"/{made['id']}"),
        json={"kind": "report", "version": 1, "body": {"markdown": "x", "extra": 1}},
    )
    assert res.status_code == 422


def test_duplicate_and_delete(setup: Setup) -> None:
    made = setup.report(name="Orig")
    copy = setup.client.post(setup.url(f"/{made['id']}/duplicate"))
    assert copy.status_code == 201
    assert copy.json()["name"] == "Orig copy"

    gone = setup.client.delete(setup.url(f"/{made['id']}"))
    assert gone.status_code == 204
    assert setup.client.get(setup.url(f"/{made['id']}")).status_code == 404


def test_uses_are_looked_up_by_address_without_the_asking_chat(setup: Setup) -> None:
    made = setup.report()
    session = add_session(setup.db, setup.owner, setup.project)
    chip = {
        "type": "document-ref",
        "document_id": made["id"],
        "kind": "report",
        "name": "R",
        "version": made["version"]["number"],
    }
    setup.db.add(
        AgentMessage(
            session_id=session.id,
            role="assistant",
            parts={"version": 1, "parts": [chip]},
        )
    )
    setup.db.commit()
    url = f"/projects/{setup.project.id}/uses"
    params = {"address": made["address"]}

    res = setup.client.get(url, params=params)

    assert res.status_code == 200, res.text
    assert res.json() == [
        {
            "holder": "chat",
            "address": None,
            "title": session.name,
            "pinned": False,
            "session_id": str(session.id),
        }
    ]
    asking = {**params, "session_id": str(session.id)}
    assert setup.client.get(url, params=asking).json() == []
    assert setup.client.get(url, params={"address": "nonsense"}).status_code == 422


@pytest.mark.parametrize("name", ["", "   ", "a\x00b"])
def test_blank_and_nul_names_are_refused(setup: Setup, name: str) -> None:
    res = setup.client.post(setup.url(), json={"kind": "report", "name": name})
    assert res.status_code == 422
    made = setup.report()
    renamed = setup.client.put(
        setup.url(f"/{made['id']}"), json={"kind": "report", "version": 1, "name": name}
    )
    assert renamed.status_code == 422


def test_a_viewer_reads_but_every_write_is_403(setup: Setup) -> None:
    made = setup.report()
    path = setup.url(f"/{made['id']}")
    setup.login(ProjectRole.VIEWER)

    assert setup.client.get(setup.url(), params={"kind": "report"}).status_code == 200
    assert setup.client.get(path).status_code == 200
    assert setup.client.get(f"{path}/versions").status_code == 200
    uses = f"/projects/{setup.project.id}/uses"
    assert setup.client.get(uses, params={"address": made["address"]}).json() == []
    writes = [
        setup.client.post(setup.url(), json={"kind": "report", "name": "n"}),
        setup.client.put(path, json={"kind": "report", "version": 1, "name": "n"}),
        setup.client.delete(path),
        setup.client.post(f"{path}/versions/1/restore"),
        setup.client.post(f"{path}/duplicate"),
    ]
    assert [r.status_code for r in writes] == [403] * 5


def test_another_projects_member_gets_404(setup: Setup) -> None:
    made = setup.report()
    setup.login(None)

    assert setup.client.get(setup.url(f"/{made['id']}")).status_code == 404
    assert setup.client.get(setup.url(), params={"kind": "report"}).status_code == 404


def test_a_document_of_another_project_is_404(setup: Setup) -> None:
    made = setup.report()
    other = add_project(setup.db, setup.owner)

    res = setup.client.get(setup.url(f"/{made['id']}", other))

    assert res.status_code == 404


def test_the_chat_origin_ids_reach_only_the_conversations_owner(setup: Setup) -> None:
    session = add_session(setup.db, setup.owner, setup.project)
    message = AgentMessage(session_id=session.id, role="assistant", parts={})
    setup.db.add(message)
    setup.db.commit()
    access = editor_access(setup.project, setup.owner)
    made = service.create(
        setup.db, access, "report", "R", ReportBody(markdown="a"), message_id=message.id
    )
    path = setup.url(f"/{made.id}")

    mine = setup.client.get(path).json()["version"]["chat"]
    setup.login(ProjectRole.VIEWER)
    theirs = setup.client.get(path).json()["version"]["chat"]

    assert mine["message_id"] == str(message.id)
    assert theirs["by"] == setup.owner.username
    assert (theirs["session_id"], theirs["message_id"]) == (None, None)


@pytest.mark.parametrize(
    ("layer", "reason"),
    [
        ({**map_layer_json(), "type": "heatmap"}, "unknown layer type 'heatmap'"),
        (
            {**map_layer_json(), "params": {"form": "cells", "query": {"nope": 1}}},
            "grid.query.nope: Extra inputs are not permitted",
        ),
        (
            {
                **map_layer_json(),
                "source": {"kind": "file", "path": "/etc/passwd", "hash": None},
            },
            "must be project-relative",
        ),
        (
            {
                **map_layer_json(),
                "source": {"kind": "network", "path": "n.nc", "hash": None},
            },
            "a grid layer reads a file, not a network",
        ),
    ],
    ids=["unknown-type", "bad-params", "absolute-path", "wrong-source-kind"],
)
def test_a_bad_map_layer_is_422_on_create_and_save(
    setup: Setup, layer: dict[str, Any], reason: str
) -> None:
    body = {"version": 1, "layers": [layer]}
    res = setup.client.post(
        setup.url(), json={"kind": "map", "name": "M", "body": body}
    )
    assert res.status_code == 422
    assert reason in res.json()["detail"]

    made = setup.client.post(
        setup.url(), json={"kind": "map", "name": "M2", "body": {"version": 1}}
    ).json()
    res = setup.client.put(
        setup.url(f"/{made['id']}"),
        json={"kind": "map", "version": made["version"]["number"], "body": body},
    )
    assert res.status_code == 422
    assert reason in res.json()["detail"]


def test_an_unlisted_document_is_read_by_address_and_kept(setup: Setup) -> None:
    doc = service.create(
        setup.db,
        editor_access(setup.project, setup.owner),
        "chart",
        "C",
        compare_body(),
        listed=False,
    )
    setup.login(ProjectRole.VIEWER)

    assert setup.client.get(setup.url(), params={"kind": "chart"}).json() == []
    assert setup.client.get(setup.url(f"/{doc.id}")).json()["listed"] is False
    assert setup.client.post(setup.url(f"/{doc.id}/keep")).status_code == 403

    setup.login(ProjectRole.EDITOR)
    res = setup.client.post(setup.url(f"/{doc.id}/keep"))

    assert res.status_code == 200, res.text
    assert res.json()["listed"] is True
    [item] = setup.client.get(setup.url(), params={"kind": "chart"}).json()
    assert (item["id"], item["listed"]) == (str(doc.id), True)


def _create(setup: Setup, kind: str, body: dict[str, Any]) -> int:
    res = setup.client.post(
        setup.url(), json={"kind": kind, "name": uuid4().hex, "body": body}
    )
    return res.status_code


def test_a_map_holds_at_most_50_layers(setup: Setup) -> None:
    layers = [{**map_layer_json(), "id": f"l{i}"} for i in range(51)]

    assert _create(setup, "map", {"version": 1, "layers": layers}) == 422
    assert _create(setup, "map", {"version": 1, "layers": layers[:50]}) == 201


@pytest.mark.parametrize("make", [compare_body, table_body], ids=["chart", "table"])
def test_a_caption_holds_at_most_4000_characters(
    setup: Setup, make: Callable[[], ChartBody | TableBody]
) -> None:
    body = make().model_dump(mode="json")
    kind = "chart" if make is compare_body else "table"

    assert _create(setup, kind, {**body, "caption": "c" * 4001}) == 422
    assert _create(setup, kind, {**body, "caption": "c" * 4000}) == 201


def test_a_report_holds_at_most_200_000_characters(setup: Setup) -> None:
    assert _create(setup, "report", {"markdown": "x" * 200_001}) == 422
    assert _create(setup, "report", {"markdown": "x" * 200_000}) == 201


def test_a_compare_chart_takes_at_most_12_labels(setup: Setup) -> None:
    body = compare_body().model_dump(mode="json")
    definition = body["definition"]
    definition["networks"] = [f"n{i}.nc" for i in range(12)]
    labels = dict.fromkeys(definition["networks"], "L")

    definition["labels"] = {**labels, "./n0.nc": "L"}
    assert _create(setup, "chart", body) == 422
    definition["labels"] = labels
    assert _create(setup, "chart", body) == 201


def _heavy_map(size: int = 220_000) -> dict[str, Any]:
    """Five layers, each under its own 256 KiB, together about five times ``size``."""
    params = {"hiddenCarriers": ["x" * size]}
    layer = map_layer_json("network", kind="network", path="n.nc", params=params)
    return {"version": 1, "layers": [{**layer, "id": f"l{i}"} for i in range(5)]}


def _ids(setup: Setup, kind: str) -> list[str]:
    listed = setup.client.get(setup.url(), params={"kind": kind}).json()
    return [item["id"] for item in listed]


def test_a_document_over_1_mib_is_422_on_create_and_save(setup: Setup) -> None:
    body = _heavy_map()

    res = setup.client.post(
        setup.url(), json={"kind": "map", "name": "M", "body": body}
    )

    assert res.status_code == 422, res.text
    assert "map" in res.json()["detail"]
    assert "1 MiB" in res.json()["detail"]
    assert _ids(setup, "map") == []

    made = setup.client.post(setup.url(), json={"kind": "map", "name": "M"}).json()
    res = setup.client.put(
        setup.url(f"/{made['id']}"),
        json={"kind": "map", "version": made["version"]["number"], "body": body},
    )

    assert res.status_code == 422, res.text
    assert "1 MiB" in res.json()["detail"]
    assert setup.client.get(setup.url(f"/{made['id']}")).json() == made


def test_a_map_just_under_1_mib_is_stored(setup: Setup) -> None:
    body = _heavy_map(209_000)

    assert 1_000_000 < json_bytes(body) < 1024 * 1024
    assert _create(setup, "map", body) == 201


def test_duplicating_a_document_over_1_mib_is_422(setup: Setup) -> None:
    made = setup.client.post(setup.url(), json={"kind": "map", "name": "M"}).json()
    row = setup.db.get(DocumentVersion, (UUID(made["id"]), 1))
    row.body = _heavy_map()
    setup.db.commit()

    res = setup.client.post(setup.url(f"/{made['id']}/duplicate"))

    assert res.status_code == 422, res.text
    assert "1 MiB" in res.json()["detail"]
    assert _ids(setup, "map") == [made["id"]]


@pytest.mark.parametrize("write", ["create", "save"])
def test_a_report_line_with_a_long_caption_is_422_and_adds_no_chart(
    setup: Setup, write: str
) -> None:
    definition = compare_body().definition
    lines = "\n".join(
        [
            chart_directive(definition, {"caption": "fine"}),
            # Another definition, so it needs a chart document of its own.
            chart_directive(
                definition.model_copy(update={"networks": ["c.nc", "d.nc"]}),
                {"caption": "c" * 4001},
            ),
        ]
    )
    body = {"markdown": lines}
    if write == "create":
        res = setup.client.post(
            setup.url(), json={"kind": "report", "name": "R", "body": body}
        )
    else:
        made = setup.report()
        res = setup.client.put(
            setup.url(f"/{made['id']}"),
            json={"kind": "report", "version": 1, "body": body},
        )

    assert res.status_code == 422, res.text
    assert "caption" in res.json()["detail"]
    assert setup.db.scalars(select(Document.kind)).all() == (
        [] if write == "create" else ["report"]
    )


def test_a_report_that_citing_pushes_past_the_limit_is_422(setup: Setup) -> None:
    # Citing gives the line an id, which there is no room for.
    line = '::chart{address="chart:x"}\n'
    markdown = line + "a" * (200_000 - len(line))

    assert _create(setup, "report", {"markdown": markdown}) == 422
    assert setup.db.scalars(select(Document.kind)).all() == []


def test_a_report_over_1_mib_leaves_no_cited_chart(setup: Setup) -> None:
    # A control character takes six bytes as JSON.
    markdown = chart_directive(compare_body().definition) + "\n" + "\x01" * 180_000
    made = setup.report()

    assert _create(setup, "report", {"markdown": markdown}) == 422
    res = setup.client.put(
        setup.url(f"/{made['id']}"),
        json={"kind": "report", "version": 1, "body": {"markdown": markdown}},
    )

    assert res.status_code == 422, res.text
    assert "1 MiB" in res.json()["detail"]
    assert setup.db.scalars(select(Document.kind)).all() == ["report"]


def test_listing_documents_leaves_their_bodies_unread(setup: Setup) -> None:
    assert _create(setup, "map", {"version": 1}) == 201

    with captured_statements() as statements:
        res = setup.client.get(setup.url(), params={"kind": "map"})

    assert len(res.json()) == 1
    assert statements.touching("document_versions")
    assert statements.touching("document_versions.body") == []
