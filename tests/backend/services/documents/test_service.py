"""The document service: create, save, versions, restore and the rest."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import delete as sql_delete
from sqlalchemy import inspect, select

from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    AgentMessage,
    Document,
    DocumentVersion,
    ProjectRole,
    UserRole,
)
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.charts import CompareChart, CompareQuery
from pypsa_app.backend.schemas.documents import (
    ChartBody,
    ChartDocumentResponse,
    MapSpec,
    ReportBody,
    ReportDocumentResponse,
)
from pypsa_app.backend.services.documents import service, store
from pypsa_app.backend.services.projects.fork import copy_project
from tests.support.agent_monitors import add_session
from tests.support.documents import compare_body, table_body
from tests.support.maps import map_layer
from tests.support.users import add_member, add_project, add_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Project, User
    from pypsa_app.backend.schemas.documents import DocumentResponse
    from pypsa_app.backend.services.access.policy import Access


class World:
    """A project with an editor, and helpers to save as them."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.user = add_user(db)
        self.project: Project = add_project(db, self.user)
        self.access = editor_access(self.project, self.user)

    def as_member(self, role: ProjectRole = ProjectRole.EDITOR) -> tuple[User, Access]:
        user = add_user(self.db)
        add_member(self.db, self.project, user, role)
        self.db.refresh(self.project)
        return user, editor_access(self.project, user, role)

    def report(self, markdown: str = "", name: str = "R") -> DocumentResponse:
        return service.create(
            self.db, self.access, "report", name, ReportBody(markdown=markdown)
        )

    def message(self, owner: User) -> AgentMessage:
        session = add_session(self.db, owner, self.project)
        message = AgentMessage(session_id=session.id, role="assistant", parts={})
        self.db.add(message)
        self.db.commit()
        return message


@pytest.fixture
def world(db: Session) -> World:
    return World(db)


def numbers(world: World, document: DocumentResponse) -> list[int]:
    return [v.number for v in service.versions(world.db, world.access, document.id)]


def test_a_report_is_created_and_read_back(world: World) -> None:
    created = world.report("# Hi", name="My report")

    read = service.read(world.db, world.access, created.id)

    assert isinstance(read, ReportDocumentResponse)
    assert read.body.markdown == "# Hi"
    assert (read.slug, read.address) == ("my-report", f"report:{created.id}")
    assert read.version.number == 1
    assert read.version.author is not None
    assert read.version.author.id == world.user.id
    assert read.effective_role == ProjectRole.EDITOR


def test_a_map_is_created_empty_and_saved(world: World) -> None:
    created = service.create(world.db, world.access, "map", "M", None)
    spec = MapSpec(version=1, layers=[map_layer()])

    saved = service.save(world.db, world.access, created.id, version=1, body=spec)

    assert created.body == MapSpec(version=1)
    assert saved.body == spec
    assert (saved.kind, saved.slug, saved.version.number) == ("map", None, 2)


def test_a_chart_is_created_saved_and_takes_a_derived_name(world: World) -> None:
    body = compare_body()
    created = service.create(world.db, world.access, "chart", "Capex", body)
    assert isinstance(created, ChartDocumentResponse)

    changed = ChartBody(definition=body.definition, caption="a note")
    saved = service.save(world.db, world.access, created.id, version=1, body=changed)

    assert saved.body.caption == "a note"
    assert saved.name == "Capex"


def test_a_chart_without_a_name_takes_the_derived_one(world: World) -> None:
    created = service.create(world.db, world.access, "chart", None, compare_body())
    definition = compare_body().definition
    other = definition.model_copy(update={"query": CompareQuery(metric="opex")})
    saved = service.save(
        world.db,
        world.access,
        created.id,
        version=1,
        body=ChartBody(definition=other),
    )

    assert (created.name, saved.name) == ("Capex", "Opex")


def test_a_table_is_created_saved_and_restored(world: World) -> None:
    created = service.create(world.db, world.access, "table", None, table_body())

    saved = service.save(
        world.db, world.access, created.id, version=1, body=table_body("opex")
    )
    restored = service.restore(world.db, world.access, created.id, 1)

    assert created.address == f"table:{created.id}"
    assert (created.name, saved.name, restored.name) == ("Capex", "Opex", "Capex")
    assert restored.body == table_body()
    assert restored.version.number == 3
    at = service.resolve(world.db, world.access, Address.parse(f"{created.address}@2"))
    assert at.body == table_body("opex")


def test_an_older_version_carries_the_name_its_body_implies(world: World) -> None:
    doc = service.create(world.db, world.access, "table", None, table_body())
    service.save(world.db, world.access, doc.id, version=1, body=table_body("opex"))

    assert service.read(world.db, world.access, doc.id, 1).name == "Capex"
    assert service.read(world.db, world.access, doc.id).name == "Opex"


def test_an_older_version_carries_a_name_the_user_gave(world: World) -> None:
    doc = service.create(world.db, world.access, "table", "Costs", table_body())
    service.save(world.db, world.access, doc.id, version=1, body=table_body("opex"))

    assert service.read(world.db, world.access, doc.id, 1).name == "Costs"


def test_an_unlisted_table_is_listed_once_kept(world: World) -> None:
    doc = service.create(
        world.db, world.access, "table", None, table_body(), listed=False
    )

    assert service.list_documents(world.db, world.access, "table") == []
    service.keep(world.db, world.access, doc.id)
    [item] = service.list_documents(world.db, world.access, "table")

    assert item.id == doc.id


@pytest.mark.parametrize("kept", [False, True])
def test_undo_removes_a_table_of_the_turn_unless_kept(
    world: World,
    kept: bool,  # noqa: FBT001
) -> None:
    session = add_session(world.db, world.access.user, world.access.project)
    message = reply(world, session)
    doc = service.create(
        world.db,
        world.access,
        "table",
        None,
        table_body(),
        listed=False,
        message_id=message.id,
    )
    if kept:
        service.keep(world.db, world.access, doc.id)

    left = service.undo_message(world.db, world.access, message.id)
    world.db.commit()

    assert left == ([doc.id] if kept else [])
    assert (world.db.get(Document, doc.id) is not None) == kept


def test_undo_leaves_a_shown_table_of_the_turn_unlisted(world: World) -> None:
    session = add_session(world.db, world.access.user, world.access.project)
    message = reply(world, session)
    doc = service.create(
        world.db,
        world.access,
        "table",
        None,
        table_body(),
        listed=False,
        message_id=message.id,
    )

    service.undo_message(world.db, world.access, message.id, shown={doc.id})
    world.db.commit()

    assert not service.read(world.db, world.access, doc.id).listed


def test_undo_of_a_save_keeps_an_unlisted_table_marked_as_the_chats(
    world: World,
) -> None:
    session = add_session(world.db, world.access.user, world.access.project)
    first, second = reply(world, session), reply(world, session)
    doc = service.create(
        world.db,
        world.access,
        "table",
        None,
        table_body(),
        listed=False,
        message_id=first.id,
    )
    service.save(
        world.db,
        world.access,
        doc.id,
        version=1,
        body=table_body("opex"),
        message_id=second.id,
    )

    service.undo_message(world.db, world.access, second.id)
    world.db.commit()
    assert service.read(world.db, world.access, doc.id).body == table_body()
    service.delete_unlisted_of_session(world.db, session.id)
    world.db.commit()

    assert world.db.get(Document, doc.id) is None


def test_a_map_needs_a_name(world: World) -> None:
    with pytest.raises(UnprocessableError, match="needs a name"):
        service.create(world.db, world.access, "map", None, None)


def test_a_chart_needs_a_body(world: World) -> None:
    with pytest.raises(UnprocessableError, match="needs a body"):
        service.create(world.db, world.access, "chart", "C", None)


def test_a_chart_name_that_followed_the_title_follows_the_body(world: World) -> None:
    def chart(metric: str) -> ChartBody:
        return ChartBody(
            definition=CompareChart(
                source="compare",
                form="stacked",
                query=CompareQuery(metric=metric, by="carrier"),
                networks=["a.nc", "b.nc"],
            )
        )

    derived = service.create(world.db, world.access, "chart", "Capex", chart("capex"))
    renamed = service.create(world.db, world.access, "chart", "Mine", chart("capex"))

    one = service.save(
        world.db, world.access, derived.id, version=1, body=chart("opex")
    )
    two = service.save(
        world.db, world.access, renamed.id, version=1, body=chart("opex")
    )

    assert one.name == "Opex"
    assert two.name == "Mine"


@pytest.mark.parametrize(
    ("kind", "body"),
    [
        ("report", {"markdown": "x" * 200_001}),
        ("map", MapSpec(version=1, layers=[map_layer(), map_layer()])),
        ("chart", compare_body(facet="value")),
        ("report", {"markdown": 3}),
    ],
    ids=["report-length", "map-duplicate-layer", "chart-facet", "report-shape"],
)
def test_a_bad_body_is_refused_on_create_and_on_save(
    world: World, kind: str, body: object
) -> None:
    good = world.report()

    with pytest.raises(UnprocessableError):
        service.create(world.db, world.access, kind, "Bad", body)  # type: ignore[arg-type]
    if kind == "report":
        with pytest.raises(UnprocessableError):
            service.save(world.db, world.access, good.id, version=1, body=body)  # type: ignore[arg-type]


def test_a_blank_name_is_refused(world: World) -> None:
    with pytest.raises(UnprocessableError, match="name"):
        service.create(world.db, world.access, "report", "  ", None)


def test_a_stale_save_is_refused_with_the_current_document(world: World) -> None:
    doc = world.report("one")
    service.save(
        world.db, world.access, doc.id, version=1, body=ReportBody(markdown="two")
    )

    with pytest.raises(ConflictError) as refused:
        service.save(
            world.db, world.access, doc.id, version=1, body=ReportBody(markdown="three")
        )

    assert refused.value.code == "document_conflict"
    current = refused.value.body()["document"]
    assert current["body"] == {"markdown": "two"}
    assert current["version"]["number"] == 2
    assert numbers(world, doc) == [2, 1]


def test_two_plain_saves_give_versions_one_to_three(world: World) -> None:
    doc = world.report("a")

    service.save(
        world.db, world.access, doc.id, version=1, body=ReportBody(markdown="b")
    )
    last = service.save(
        world.db, world.access, doc.id, version=2, body=ReportBody(markdown="c")
    )

    assert last.version.number == 3
    assert numbers(world, doc) == [3, 2, 1]


def test_a_body_equal_to_the_current_adds_no_version(world: World) -> None:
    doc = world.report("a")

    same = service.save(
        world.db, world.access, doc.id, version=1, body=ReportBody(markdown="a")
    )

    assert same.version.number == 1
    assert numbers(world, doc) == [1]


def test_write_version_leaves_the_commit_to_the_caller(world: World) -> None:
    created = world.report("before")
    document = store.get(world.db, world.project.id, created.id)

    version = service.write_version(
        world.db,
        world.access,
        document,
        ReportBody(markdown="after"),
        message_id=None,
    )

    assert version.number == 2
    world.db.rollback()
    found = service.resolve(world.db, world.access, Address.parse(created.address))
    assert found.body == ReportBody(markdown="before")


def test_a_name_only_save_checks_the_version_and_adds_none(world: World) -> None:
    doc = world.report("a")

    renamed = service.save(world.db, world.access, doc.id, version=1, name="New")

    assert (renamed.name, renamed.version.number) == ("New", 1)
    assert renamed.slug == doc.slug
    with pytest.raises(ConflictError):
        service.save(world.db, world.access, doc.id, version=7, name="Again")


def test_the_version_list_loads_no_body(world: World) -> None:
    doc = world.report("a")
    world.db.expunge_all()

    [version] = store.versions_of(world.db, doc.id)

    assert "body" in inspect(version).unloaded
    assert version.body == {"markdown": "a"}


def test_a_burst_of_autosaves_leaves_one(world: World) -> None:
    doc = world.report("a")

    for n in range(2, 7):
        service.save(
            world.db,
            world.access,
            doc.id,
            version=n - 1,
            body=ReportBody(markdown=str(n)),
            autosave=True,
        )

    assert numbers(world, doc) == [6, 1]
    assert service.read(world.db, world.access, doc.id).body.markdown == "6"  # type: ignore[union-attr]


def age(world: World, document: DocumentResponse, delta: timedelta) -> None:
    """Move every stored version of the document back in time, as if time passed."""
    for version in world.db.scalars(
        select(DocumentVersion).where(DocumentVersion.document_id == document.id)
    ):
        version.created_at -= delta
    world.db.commit()


def test_an_autosave_across_ten_minutes_leaves_a_checkpoint(world: World) -> None:
    doc = world.report("a")

    def autosave(version: int, text: str) -> None:
        service.save(
            world.db,
            world.access,
            doc.id,
            version=version,
            body=ReportBody(markdown=text),
            autosave=True,
        )

    autosave(1, "b")
    age(world, doc, timedelta(minutes=11))
    autosave(2, "c")
    autosave(3, "d")
    autosave(4, "e")

    assert numbers(world, doc) == [5, 3, 2, 1]


def test_an_assistant_version_survives_a_later_autosave(world: World) -> None:
    doc = world.report("a")
    message = world.message(world.user)
    service.save(
        world.db,
        world.access,
        doc.id,
        version=1,
        body=ReportBody(markdown="b"),
        message_id=message.id,
    )

    service.save(
        world.db,
        world.access,
        doc.id,
        version=2,
        body=ReportBody(markdown="c"),
        autosave=True,
    )
    service.save(
        world.db,
        world.access,
        doc.id,
        version=3,
        body=ReportBody(markdown="d"),
        autosave=True,
    )

    assert numbers(world, doc) == [4, 2, 1]


def test_another_authors_autosave_is_kept(world: World) -> None:
    doc = world.report("a")
    _, other = world.as_member()
    service.save(
        world.db,
        world.access,
        doc.id,
        version=1,
        body=ReportBody(markdown="b"),
        autosave=True,
    )

    service.save(
        world.db, other, doc.id, version=2, body=ReportBody(markdown="c"), autosave=True
    )

    assert numbers(world, doc) == [3, 2, 1]


def test_restore_of_one_on_top_of_three_gives_four(world: World) -> None:
    doc = world.report("a")
    service.save(
        world.db, world.access, doc.id, version=1, body=ReportBody(markdown="b")
    )
    service.save(
        world.db, world.access, doc.id, version=2, body=ReportBody(markdown="c")
    )
    other, access = world.as_member()

    restored = service.restore(world.db, access, doc.id, 1)

    assert restored.body == ReportBody(markdown="a")
    assert restored.version.number == 4
    assert restored.version.author is not None
    assert restored.version.author.id == other.id
    assert not restored.version.by_assistant
    assert restored.version.chat is None
    with pytest.raises(NotFoundError, match="newest is 4"):
        service.restore(world.db, access, doc.id, 9)


def test_restore_brings_back_the_derived_name(world: World) -> None:
    first = compare_body()
    doc = service.create(world.db, world.access, "chart", "Capex", first)
    other = ChartBody(
        definition=first.definition.model_copy(
            update={
                "query": first.definition.query.model_copy(update={"metric": "opex"})
            }
        )
    )
    changed = service.save(world.db, world.access, doc.id, version=1, body=other)

    restored = service.restore(world.db, world.access, doc.id, 1)

    assert (changed.name, restored.name) == ("Opex", "Capex")


def test_read_of_a_version_and_a_missing_one(world: World) -> None:
    doc = world.report("a")
    service.save(
        world.db, world.access, doc.id, version=1, body=ReportBody(markdown="b")
    )

    old = service.read(world.db, world.access, doc.id, 1)

    assert old.body == ReportBody(markdown="a")
    assert old.version.number == 1
    with pytest.raises(NotFoundError, match=f"report:{doc.id}@5.*newest is 2"):
        service.read(world.db, world.access, doc.id, 5)


def test_a_version_number_beyond_any_int_is_a_missing_version(world: World) -> None:
    doc = world.report("a")
    huge = 10**20

    with pytest.raises(NotFoundError, match="names no version"):
        service.read(world.db, world.access, doc.id, huge)
    with pytest.raises(NotFoundError, match="names no version"):
        service.restore(world.db, world.access, doc.id, huge)
    with pytest.raises(NotFoundError, match="names no version"):
        service.restore(world.db, world.access, doc.id, -huge)


def test_duplicate_copies_the_body_under_a_new_name_and_slug(world: World) -> None:
    doc = world.report("text", name="Plan")

    copy = service.duplicate(world.db, world.access, doc.id)

    assert copy.id != doc.id
    assert copy.name == "Plan copy"
    assert copy.slug == "plan-copy"
    assert copy.body == ReportBody(markdown="text")
    assert copy.version.number == 1
    assert doc.slug == "plan"


def test_a_map_duplicate_keeps_its_spec(world: World) -> None:
    spec = MapSpec(version=1, layers=[map_layer()])
    doc = service.create(world.db, world.access, "map", "M", spec)

    assert service.duplicate(world.db, world.access, doc.id).body == spec


def test_delete_then_read_is_not_found(world: World) -> None:
    doc = world.report("a")

    service.delete(world.db, world.access, doc.id)

    with pytest.raises(NotFoundError):
        service.read(world.db, world.access, doc.id)
    assert service.list_documents(world.db, world.access, "report") == []
    with pytest.raises(NotFoundError):
        service.delete(world.db, world.access, doc.id)


def test_list_is_per_kind_and_newest_saved_first(world: World) -> None:
    first = world.report("a", name="First")
    second = world.report("b", name="Second")
    service.create(world.db, world.access, "map", "M", None)
    service.save(
        world.db, world.access, first.id, version=1, body=ReportBody(markdown="c")
    )

    listed = service.list_documents(world.db, world.access, "report")

    assert [d.id for d in listed] == [first.id, second.id]
    assert all(d.kind == "report" for d in listed)
    assert listed[0].version.number == 2


def test_another_projects_document_is_not_found(world: World) -> None:
    doc = world.report("a")
    other = World(world.db)

    for call in (
        lambda: service.read(world.db, other.access, doc.id),
        lambda: service.save(world.db, other.access, doc.id, version=1, name="x"),
        lambda: service.versions(world.db, other.access, doc.id),
        lambda: service.restore(world.db, other.access, doc.id, 1),
        lambda: service.duplicate(world.db, other.access, doc.id),
        lambda: service.delete(world.db, other.access, doc.id),
    ):
        with pytest.raises(NotFoundError):
            call()
    assert service.list_documents(world.db, other.access, "report") == []


def test_a_missing_document_is_not_found(world: World) -> None:
    with pytest.raises(NotFoundError):
        service.save(world.db, world.access, uuid.uuid4(), version=1, name="x")


def test_a_viewer_reads_and_cannot_write(world: World) -> None:
    doc = world.report("a")
    _, viewer = world.as_member(ProjectRole.VIEWER)

    assert service.read(world.db, viewer, doc.id).id == doc.id
    with pytest.raises(ForbiddenError):
        service.save(world.db, viewer, doc.id, version=1, name="x")


def test_the_chat_link_shows_ids_to_its_owner_only(world: World) -> None:
    message = world.message(world.user)
    doc = service.create(
        world.db,
        world.access,
        "report",
        "R",
        ReportBody(markdown="a"),
        message_id=message.id,
    )
    _, other = world.as_member()

    mine = service.read(world.db, world.access, doc.id).version
    theirs = service.read(world.db, other, doc.id).version

    assert mine.by_assistant
    assert mine.chat is not None
    assert mine.chat.message_id == message.id
    assert mine.chat.session_id == message.session_id
    assert theirs.by_assistant
    assert theirs.chat is not None
    assert (theirs.chat.by, theirs.chat.session_id, theirs.chat.message_id) == (
        world.user.username,
        None,
        None,
    )


def test_a_forked_document_names_the_chat_without_its_ids(world: World) -> None:
    message = world.message(world.user)
    service.create(world.db, world.access, "report", "R", None, message_id=message.id)
    forked, _ = copy_project(world.db, world.project, world.user)
    access = editor_access(forked, world.user)

    [item] = service.list_documents(world.db, access, "report")

    assert item.version.chat is not None
    assert item.version.chat.by == world.user.username
    assert (item.version.chat.session_id, item.version.chat.message_id) == (None, None)


def test_an_admin_does_not_see_anothers_chat_ids(world: World) -> None:
    message = world.message(world.user)
    doc = service.create(
        world.db, world.access, "report", "R", None, message_id=message.id
    )
    admin = add_user(world.db, role=UserRole.ADMIN)
    access = editor_access(world.project, admin)

    chat = service.read(world.db, access, doc.id).version.chat

    assert chat is not None
    assert (chat.session_id, chat.message_id) == (None, None)


def test_deleting_the_message_clears_the_chat_but_keeps_the_flag(world: World) -> None:
    message = world.message(world.user)
    doc = service.create(
        world.db, world.access, "report", "R", None, message_id=message.id
    )

    world.db.execute(sql_delete(AgentMessage).where(AgentMessage.id == message.id))
    world.db.commit()

    version = service.read(world.db, world.access, doc.id).version
    assert version.chat is None
    assert version.by_assistant


def test_an_address_resolves_by_id_slug_and_version(world: World) -> None:
    doc = world.report("a", name="Plan")
    service.save(
        world.db, world.access, doc.id, version=1, body=ReportBody(markdown="b")
    )

    def at(text: str) -> DocumentResponse:
        return service.resolve(world.db, world.access, Address.parse(text))

    assert at(f"report:{doc.id}").version.number == 2
    assert at("report:plan").id == doc.id
    assert at("report:plan@1").body == ReportBody(markdown="a")
    with pytest.raises(NotFoundError, match="newest is 2"):
        at(f"report:{doc.id}@3")
    with pytest.raises(NotFoundError, match="No report 'nope'"):
        at("report:nope")
    with pytest.raises(NotFoundError):
        at(f"chart:{doc.id}")
    with pytest.raises(UnprocessableError, match="document id"):
        at("map:not-an-id")
    with pytest.raises(UnprocessableError, match="no document"):
        service.resolve(world.db, world.access, Address.parse("network:a.nc"))


def chart(world: World, *, listed: bool = True, message_id=None) -> DocumentResponse:
    return service.create(
        world.db,
        world.access,
        "chart",
        "C",
        ChartBody(definition=compare_body().definition),
        listed=listed,
        message_id=message_id,
    )


def test_an_unlisted_document_is_read_by_address_and_not_listed(world: World) -> None:
    doc = chart(world, listed=False)

    found = service.resolve(world.db, world.access, Address.parse(doc.address))

    assert (found.id, found.listed) == (doc.id, False)
    assert service.list_documents(world.db, world.access, "chart") == []


def test_keep_lists_a_document_and_a_second_keep_changes_nothing(world: World) -> None:
    doc = chart(world, listed=False)

    kept = service.keep(world.db, world.access, doc.id)
    again = service.keep(world.db, world.access, doc.id)

    assert kept.listed
    assert again == kept
    [item] = service.list_documents(world.db, world.access, "chart")
    assert (item.id, item.version.number) == (doc.id, 1)


def test_a_viewer_cannot_keep_a_document(world: World) -> None:
    doc = chart(world, listed=False)
    _, viewer = world.as_member(ProjectRole.VIEWER)

    with pytest.raises(ForbiddenError):
        service.keep(world.db, viewer, doc.id)

    assert not service.read(world.db, viewer, doc.id).listed


def reply(world: World, session: AgentSession) -> AgentMessage:
    message = AgentMessage(session_id=session.id, role="assistant", parts={})
    world.db.add(message)
    world.db.commit()
    return message


def test_undo_leaves_a_shown_chart_unlisted_and_readable(world: World) -> None:
    message = world.message(world.user)
    shown = chart(world, message_id=message.id)

    kept = service.undo_message(world.db, world.access, message.id, shown={shown.id})
    world.db.commit()

    assert kept == []
    found = service.resolve(world.db, world.access, Address.parse(shown.address))
    assert (found.id, found.listed) == (shown.id, False)


def test_undoing_a_refinement_leaves_the_chart_to_go_with_its_conversation(
    world: World,
) -> None:
    session = add_session(world.db, world.user, world.project)
    drawn = chart(world, listed=False, message_id=reply(world, session).id)
    refining = reply(world, session)
    service.save(
        world.db,
        world.access,
        drawn.id,
        version=1,
        body=ChartBody(definition=drawn.body.definition, caption="Refined"),
        message_id=refining.id,
    )

    service.undo_message(world.db, world.access, refining.id)
    world.db.commit()

    assert service.read(world.db, world.access, drawn.id).body == drawn.body
    service.delete_unlisted_of_session(world.db, session.id)
    world.db.commit()
    with pytest.raises(NotFoundError):
        service.read(world.db, world.access, drawn.id)
