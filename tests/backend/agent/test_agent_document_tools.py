"""The documents tools: their model-facing text, and their calls over a real DB."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.agent import charts_tools
from pypsa_app.backend.agent.documents_tools import (
    create_report,
    edit_report,
    list_documents,
    read_document,
    save_document,
    toolset,
)
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import AgentMessage, Document, ProjectMember, ProjectRole
from pypsa_app.backend.schemas.tables import TableRenderResponse
from pypsa_app.backend.services.assistant.turn_undo import undo_turn
from pypsa_app.backend.services.documents import service, store
from tests.support.agent import deps_for, run_context
from tests.support.agent_monitors import add_session
from tests.support.agent_services import stub_service
from tests.support.documents import add_report, compare_body, table_body
from tests.support.turns import add_prompt, add_reply
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    import pytest
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User


def _description(name: str) -> str:
    return toolset.tools[name].description or ""


def test_save_document_teaches_the_version_and_the_conflict() -> None:
    description = _description("save_document")
    assert "version" in description
    assert 'current["body"]' in description


def test_save_document_takes_a_version_and_a_body_and_no_name() -> None:
    schema = toolset.tools["save_document"].function_schema.json_schema
    assert {"version", "body", "document"} == set(schema["properties"])
    assert set(schema["required"]) == {"version", "body"}


def test_edit_report_description_teaches_snippets() -> None:
    description = _description("edit_report")
    assert "read_document" in description
    assert "unique" in description
    assert "empty" in description


def test_write_tools_teach_no_code_cells() -> None:
    for name in ("save_document", "edit_report"):
        assert "```{python}" not in _description(name)
        assert "pypsa.Network(" not in _description(name)


# The tools against a real DB, through a turn context.


def _ctx(db: Session, user: User, project: Project, **fields: object):
    """A turn context whose message is a stored reply, as a version needs."""
    session = fields.pop("session", None) or add_session(db, user, project)
    reply = add_reply(db, add_prompt(db, session), None)
    deps = deps_for(db, user=user, project_row=project, session=session, **fields)
    deps.message_id = reply.id
    return run_context(deps)


async def test_read_without_argument_reads_the_focused_report(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    add_report(engine_db, proj, "Other", "other")
    focused = add_report(engine_db, proj, "Mine", "# mine")

    result = await read_document(
        _ctx(engine_db, user, proj, focused_report_id=focused.id)
    )

    assert result["slug"] == "mine"
    assert result["body"] == {"markdown": "# mine"}
    assert result["version"] == 1
    assert result["address"] == f"report:{focused.id}@1"


async def test_read_with_none_focused_errors_with_the_candidates(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    add_report(engine_db, proj, "Alpha")

    result = await read_document(_ctx(engine_db, user, proj))

    assert "'report:<slug>' in a document argument" in result["error"]
    assert "report argument" in result["error"]
    assert "ask the user" in result["error"]
    assert result["reports"] == [{"slug": "alpha", "name": "Alpha"}]


async def test_a_slug_address_reaches_a_report_that_is_not_focused(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    other = add_report(engine_db, proj, "Other", "other")
    focused = add_report(engine_db, proj, "Mine", "mine")

    result = await read_document(
        _ctx(engine_db, user, proj, focused_report_id=focused.id),
        document="report:other",
    )

    assert result["document_id"] == str(other.id)


async def test_a_renamed_report_is_still_reached_by_its_old_slug(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    created = add_report(engine_db, proj, "Draft", "text")
    service.save(
        engine_db, editor_access(proj, user), created.id, version=1, name="Final"
    )

    result = await read_document(_ctx(engine_db, user, proj), document="report:draft")

    assert (result["slug"], result["name"]) == ("draft", "Final")


async def test_a_stale_slug_errors_with_the_candidates(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    add_report(engine_db, proj, "Alpha")
    ctx = _ctx(engine_db, user, proj)

    results = [
        await read_document(ctx, document="report:gone"),
        await edit_report(ctx, old_string="", new_string="x", report="gone"),
        await save_document(
            ctx, version=1, body={"markdown": "x"}, document="report:gone"
        ),
    ]

    for result in results:
        assert "gone" in result["error"]
        assert result["reports"] == [{"slug": "alpha", "name": "Alpha"}]


async def test_a_pinned_read_returns_the_old_body(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    created = add_report(engine_db, proj, "Doc", "one")
    service.save(
        engine_db,
        editor_access(proj, user),
        created.id,
        version=1,
        body={"markdown": "two"},
    )
    ctx = _ctx(engine_db, user, proj)

    old = await read_document(ctx, document=f"report:{created.id}@1")
    new = await read_document(ctx, document=f"report:{created.id}")
    missing = await read_document(ctx, document=f"report:{created.id}@7")

    assert (old["body"], old["version"]) == ({"markdown": "one"}, 1)
    assert old["address"] == f"report:{created.id}@1"
    assert (new["body"], new["version"]) == ({"markdown": "two"}, 2)
    assert "names no version" in missing["error"]


async def test_a_save_made_from_an_old_version_returns_the_current_document(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    created = add_report(engine_db, proj, "Doc", "one")
    service.save(
        engine_db,
        editor_access(proj, user),
        created.id,
        version=1,
        body={"markdown": "user text"},
    )
    ctx = _ctx(engine_db, user, proj, focused_report_id=created.id)

    result = await save_document(ctx, version=1, body={"markdown": "two"})

    assert result["error"]
    assert result["current"]["body"] == {"markdown": "user text"}
    assert result["current"]["version"] == 2
    assert result["current"]["address"] == f"report:{created.id}@2"
    assert ctx.deps.turn_changes.documents == {}


async def test_save_result_carries_the_address_and_version_not_the_body(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    created = add_report(engine_db, proj, "Doc", "one")

    result = await save_document(
        _ctx(engine_db, user, proj, focused_report_id=created.id),
        version=1,
        body={"markdown": "two"},
    )

    assert result["version"] == 2
    assert result["address"] == f"report:{created.id}@2"
    assert "body" not in result


async def test_save_refuses_a_pinned_address(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    created = add_report(engine_db, proj, "Doc", "one")

    result = await save_document(
        _ctx(engine_db, user, proj),
        version=1,
        body={"markdown": "two"},
        document=f"report:{created.id}@1",
    )

    assert "old version" in result["error"]
    assert store.current(engine_db, [created.id])[created.id].number == 1


async def test_save_and_edit_write_the_focused_report(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    created = add_report(engine_db, proj, "Doc", "body")
    ctx = _ctx(engine_db, user, proj, focused_report_id=created.id)

    read = await read_document(ctx)
    saved = await save_document(
        ctx, version=read["version"], body={"markdown": "new body"}
    )
    edited = await edit_report(ctx, old_string="new", new_string="newer")

    assert saved["slug"] == "doc"
    assert saved["version"] == 2
    assert edited["body"] == {"markdown": "newer body"}
    assert edited["version"] == 3
    assert engine_db.query(Document).count() == 1


async def test_a_no_op_edit_is_not_noted_as_a_turn_change(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    created = add_report(engine_db, proj, "Doc", "body")
    ctx = _ctx(engine_db, user, proj, focused_report_id=created.id)

    edited = await edit_report(ctx, old_string="body", new_string="body")

    assert edited["version"] == 1
    assert ctx.deps.turn_changes.documents == {}


async def test_a_saved_version_carries_the_turns_message_and_user(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    created = add_report(engine_db, proj, "Doc", "body")
    ctx = _ctx(engine_db, user, proj, focused_report_id=created.id)
    reply_id = ctx.deps.message_id

    await save_document(ctx, version=1, body={"markdown": "agent"})
    await edit_report(ctx, old_string="agent", new_string="agent too")

    engine_db.expire_all()
    newest, middle, first = store.versions_of(engine_db, created.id)
    assert (middle.message_id, middle.author_id, middle.by_assistant) == (
        reply_id,
        user.id,
        True,
    )
    assert (newest.message_id, newest.author_id) == (reply_id, user.id)
    assert first.message_id is None


async def test_a_viewer_turn_reads_but_cannot_edit_or_save(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    _owner, proj = owned_project
    created = add_report(engine_db, proj, "Doc", "body")
    viewer = add_user(engine_db)
    proj.members.append(ProjectMember(user_id=viewer.id, role=ProjectRole.VIEWER))
    engine_db.commit()
    ctx = _ctx(engine_db, viewer, proj, focused_report_id=created.id)

    assert (await read_document(ctx))["body"] == {"markdown": "body"}
    edited = await edit_report(ctx, old_string="body", new_string="x")
    saved = await save_document(ctx, version=1, body={"markdown": "x"})
    made = await create_report(ctx, name="Nope")

    assert "error" in edited
    assert "error" in saved
    assert "error" in made
    assert ctx.deps.turn_changes.documents == {}
    assert engine_db.query(Document).count() == 1


async def test_the_tools_create_no_report_when_asked_to_read(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project

    await read_document(_ctx(engine_db, user, proj))
    await edit_report(_ctx(engine_db, user, proj), old_string="", new_string="x")

    assert engine_db.query(Document).count() == 0


async def test_list_documents_lists_a_kind_with_the_first_heading(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    add_report(engine_db, proj, "Old", "intro\n\n## Costs\n\n# Later")
    add_report(engine_db, proj, "Bare", "no heading here")
    other = add_project(engine_db, user)
    add_report(engine_db, other, "Elsewhere", "# Hidden")
    service.create(engine_db, editor_access(proj, user), "map", "A map", None)

    result = await list_documents(_ctx(engine_db, user, proj), kind="report")

    assert [(d["slug"], d.get("heading")) for d in result["documents"]] == [
        ("bare", None),
        ("old", "Costs"),
    ]
    assert {"address", "kind", "name", "slug", "version", "updated_at"} <= set(
        result["documents"][0]
    )


async def test_create_report_returns_the_address_slug_and_ref(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    ctx = _ctx(engine_db, user, proj)

    result = await create_report(ctx, name="Wind Study")

    document = engine_db.query(Document).one()
    assert result["slug"] == "wind-study"
    assert result["document_id"] == str(document.id)
    assert result["address"] == f"report:{document.id}@1"
    assert result["ref"] == f':report{{id="{document.id}"}}'
    assert result["body"] == {"markdown": ""}
    assert ctx.deps.turn_changes.documents == {document.id: "created"}


# One read and save per kind.


async def test_a_map_is_read_and_saved(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    made = service.create(engine_db, editor_access(proj, user), "map", "M", None)
    ctx = _ctx(engine_db, user, proj)

    read = await read_document(ctx, document=made.address)
    saved = await save_document(
        ctx,
        version=read["version"],
        body={**read["body"], "basemap": "light"},
        document=made.address,
    )

    assert read["kind"] == "map"
    stored = service.read(engine_db, editor_access(proj, user), made.id)
    assert stored.body.basemap == "light"
    assert saved["version"] == 2
    assert ctx.deps.turn_changes.documents == {made.id: "edited"}


async def test_a_bad_map_body_returns_an_error_and_saves_nothing(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    made = service.create(engine_db, editor_access(proj, user), "map", "M", None)
    ctx = _ctx(engine_db, user, proj)

    result = await save_document(
        ctx, version=1, body={"version": 2, "layers": []}, document=made.address
    )

    assert "error" in result
    assert store.current(engine_db, [made.id])[made.id].number == 1
    assert ctx.deps.turn_changes.documents == {}


async def test_a_chart_is_read_and_saved(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    made = service.create(
        engine_db, editor_access(proj, user), "chart", "C", compare_body()
    )
    ctx = _ctx(engine_db, user, proj)

    read = await read_document(ctx, document=made.address)
    saved = await save_document(
        ctx,
        version=read["version"],
        body={**read["body"], "caption": "Costs by carrier"},
        document=made.address,
    )

    assert read["kind"] == "chart"
    stored = service.read(engine_db, editor_access(proj, user), made.id)
    assert stored.body.caption == "Costs by carrier"
    assert saved["version"] == 2


async def test_save_document_changes_a_tables_query_as_a_new_version(
    engine_db: Session,
    owned_project: tuple[User, Project],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rendered = TableRenderResponse(
        title="Opex",
        columns=[{"name": "opex", "numeric": True}],
        rows=[[1.5]],
        total_rows=1,
        unit="EUR",
        networks=[],
    )
    stub_service(monkeypatch, charts_tools, "render_table_request", returns=rendered)
    user, proj = owned_project
    access = editor_access(proj, user)
    made = service.create(engine_db, access, "table", None, table_body())
    ctx = _ctx(engine_db, user, proj)

    read = await read_document(ctx, document=made.address)
    body = read["body"]
    body["definition"]["query"]["metric"] = "opex"
    saved = await save_document(ctx, version=1, body=body, document=made.address)
    refused = await save_document(
        ctx,
        version=2,
        body={"definition": {**body["definition"], "networks": []}},
        document=made.address,
    )

    assert (read["kind"], saved["version"], saved["name"]) == ("table", 2, "Opex")
    assert (saved["sample"], saved["total_rows"], saved["unit"]) == ([[1.5]], 1, "EUR")
    stored = service.read(engine_db, access, made.id)
    assert stored.body.definition.query.metric == "opex"
    assert "Invalid table body" in refused["error"]
    assert stored.version.number == 2


async def test_save_document_saves_no_table_whose_query_is_refused(
    engine_db: Session,
    owned_project: tuple[User, Project],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, proj = owned_project
    access = editor_access(proj, user)
    made = service.create(engine_db, access, "table", None, table_body())
    refusal = UnprocessableError("no column 'p_max'")
    stub_service(monkeypatch, charts_tools, "render_table_request", raises=refusal)
    ctx = _ctx(engine_db, user, proj)

    result = await save_document(
        ctx,
        version=1,
        body=table_body("opex").model_dump(mode="json"),
        document=made.address,
    )

    assert "p_max" in result["error"]
    assert store.current(engine_db, [made.id])[made.id].number == 1
    assert ctx.deps.turn_changes.documents == {}


# A saving tool notes the document on the turn record.


async def test_a_turns_report_save_through_the_tool_is_undone(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    access = editor_access(proj, user)
    before = add_report(engine_db, proj, "Before", "pre-turn")
    ctx = _ctx(engine_db, user, proj, focused_report_id=before.id)
    reply_id = ctx.deps.message_id

    created = await create_report(ctx, name="Made")
    await save_document(ctx, version=1, body={"markdown": "agent text"})
    made_id = created["document_id"]
    await edit_report(ctx, old_string="", new_string="filled", report="made")

    changes = ctx.deps.turn_changes
    assert {str(k): v for k, v in changes.documents.items()} == {
        str(before.id): "edited",
        made_id: "created",
    }
    card = changes.card(engine_db, [], None, None, live=False)
    assert card is not None
    assert {(d.title, d.action) for d in card.documents} == {
        ("Before", "edited"),
        ("Made", "created"),
    }
    row = engine_db.get(AgentMessage, reply_id)
    row.turn_changes = changes.to_record()
    engine_db.commit()

    undo_turn(engine_db, access, ctx.deps.session_id, reply_id)

    engine_db.expire_all()
    assert _text(engine_db, before.id) == "pre-turn"
    assert engine_db.query(Document).filter_by(name="Made").count() == 0


def _text(db: Session, document_id: uuid.UUID) -> str:
    return store.current(db, [document_id])[document_id].body["markdown"]


async def test_an_edit_to_a_report_made_in_the_turn_stays_created(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    ctx = _ctx(engine_db, user, proj)

    created = await create_report(ctx, name="Made")
    await edit_report(ctx, old_string="", new_string="x", report="made")

    assert ctx.deps.turn_changes.documents == {
        uuid.UUID(created["document_id"]): "created"
    }
