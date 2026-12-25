"""Agent session routes: create, CRUD, visibility, rename and report binding."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from pypsa_app.backend.agent.loop import turn_deps
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentModel,
    AgentSession,
    BoardEntry,
    Document,
    DocumentVersion,
    EntryOrigin,
    LedgerEntry,
    LedgerKind,
    MessageStatus,
    Meter,
    MonitorKind,
    Project,
    ProjectMember,
    ProjectRole,
    Study,
    User,
)
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.agent import AgentSessionSummary
from pypsa_app.backend.schemas.session_events import TextDeltaFrame
from pypsa_app.backend.services.assistant import monitors as monitors_module
from pypsa_app.backend.services.assistant.graph import (
    chat_engine,
    current_node,
    current_step,
)
from pypsa_app.backend.services.assistant.node_models import summaries
from pypsa_app.backend.services.assistant.session_log import publish
from pypsa_app.backend.services.assistant.session_view import message_frame
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges
from pypsa_app.backend.services.assistant.turn_input import build_turn_input
from pypsa_app.backend.services.assistant.versions import BLANK_TOPIC_PROMPT, last_reply
from pypsa_app.backend.services.documents import reports as document_reports
from pypsa_app.backend.services.documents import service as document_service
from pypsa_app.backend.services.documents.chat_uses import chat_uses
from pypsa_app.backend.services.metering import record_usage
from pypsa_app.backend.services.study.asks import open_batch
from pypsa_app.backend.workdir.paths import (
    session_dir,
)
from tests.backend.api.routes.agent.helpers import (
    AGENT_PREFIX,
    _add_project,
    _caller,
    _create_session,
    _session_row,
)
from tests.support.agent import instructions_text, networks_payload
from tests.support.agent_llm import seed_agent_models
from tests.support.documents import add_report, compare_body
from tests.support.graph_docs import store_study_document
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import settings_override
from tests.support.side_rows import add_side_row, spawn_open
from tests.support.streaming_asgi import StreamingASGITransport
from tests.support.study import settle_all, study_for
from tests.support.users import (
    add_member,
    add_user,
    anonymous,
    authenticate_as,
    editor_access,
)


@pytest.fixture
def other_user_client(app: FastAPI, db: Session) -> TestClient:
    """A second client authenticated as a different user, same database.

    A fresh app rather than swapping the shared app's override in place,
    since the two clients need to act as distinct users in the same test.
    """
    stranger = add_user(db)

    async def _override() -> User | None:
        with new_session() as session:
            return session.get(User, stranger.id)

    other_app = FastAPI()
    install_exception_handlers(other_app)
    other_app.include_router(agent_router, prefix=AGENT_PREFIX)
    other_app.dependency_overrides[get_current_user_optional] = _override
    # Shares the primary app's session log, as two replicas on one Redis would.
    other_app.state.session_log = app.state.session_log
    return TestClient(other_app)


def test_concurrent_edits_on_different_snippets_both_persist(
    engine_db: Session,
) -> None:
    """Two writers at once: the row lock serialises them (Postgres; SQLite's
    single writer is covered sequentially above)."""
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("row lock only exercised on Postgres")
    from concurrent.futures import ThreadPoolExecutor

    user = add_user(engine_db)
    project = _add_project(engine_db, user)
    report = add_report(engine_db, project, "R", "one two")

    def work(old: str, new: str) -> None:
        with new_session() as db2:
            row = db2.get(Project, project.id)
            document_reports.edit_text(
                db2, editor_access(row, user), report.id, old, new
            )

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(work, "one", "1"), pool.submit(work, "two", "2")]
        for f in futures:
            f.result()

    engine_db.expire_all()
    read = document_service.read(engine_db, editor_access(project, user), report.id)
    assert read.body.markdown == "1 2"


def test_session_create_pins_a_node_to_a_catalogue_model(
    agent_client, db: Session
) -> None:
    db.query(AgentModel).delete()
    seed_agent_models(db, "model-a", "model-b")
    project = _add_project(db, _caller(db))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "chat",
            "model_overrides": {"chat": "model-b"},
            "project_id": str(project.id),
        },
    )

    assert r.status_code == 201
    assert r.json()["node_models"]["chat"] == "model-b"
    db.expire_all()
    row = db.get(AgentSession, uuid.UUID(r.json()["id"]))
    assert row.model_overrides == {"chat": "model-b"}
    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/").json()
    assert listed[0]["node_models"]["chat"] == "model-b"


def test_session_without_overrides_resolves_node_models_from_the_tiers(
    agent_client, db: Session
) -> None:
    db.query(AgentModel).delete()
    seed_agent_models(db, "model-a", "model-b")
    settings_override(agent={"model_tiers": {"standard": "model-b"}})
    project = _add_project(db, _caller(db))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "chat", "project_id": str(project.id)},
    )

    assert r.status_code == 201
    assert r.json()["node_models"]["chat"] == "model-b"
    assert "model" not in r.json()


@pytest.mark.parametrize(
    ("overrides", "named"),
    [
        ({"nobody": "model-a"}, "nobody"),
        ({"chat": "not-allowed"}, "chat"),
        ({"watch": "model-a"}, "watch"),
    ],
)
def test_session_create_refuses_an_unknown_node_a_job_node_or_a_bad_model(
    agent_client, db: Session, overrides: dict[str, str], named: str
) -> None:
    db.query(AgentModel).delete()
    seed_agent_models(db, "model-a")
    project = _add_project(db, _caller(db))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "x", "model_overrides": overrides, "project_id": str(project.id)},
    )

    assert r.status_code == 422
    assert named in r.json()["detail"]


def test_a_job_node_has_no_model_in_a_sessions_node_models(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "x", "project_id": str(project.id)},
    )

    assert "watch" not in r.json()["node_models"]
    assert "chat" in r.json()["node_models"]


def test_session_patch_no_longer_takes_a_model(
    agent_client, db: Session, project, session_id
) -> None:

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"model": "model-a"}
    )

    assert r.status_code == 422


def test_update_other_users_session_is_404(
    agent_client, other_user_client, db: Session, project, session_id
) -> None:
    r = other_user_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "x"}
    )
    assert r.status_code == 404


def test_session_view_carries_the_cost_of_its_messages(
    agent_client, db: Session, project, session_id
) -> None:
    fresh = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()
    assert fresh["cost"] == {"amount": 0, "currency": "EUR", "unpriced": []}

    session = db.get(AgentSession, uuid.UUID(session_id))
    assert session is not None
    msg = AgentMessage(session_id=session.id, role="assistant", parts={})
    db.add(msg)
    db.commit()
    record_usage(
        db,
        user_id=session.user_id,
        project_id=project.id,
        meter=Meter.LLM,
        resource="m1",
        unit="token",
        quantity=Decimal(1000),
        unit_price=Decimal("2.5"),
        source_kind="message",
        source_id=str(msg.id),
    )
    db.commit()

    body = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()

    assert body["cost"] == {"amount": 2500, "currency": "EUR", "unpriced": []}


def test_activate_routes_are_gone(
    agent_client, db: Session, project, session_id
) -> None:

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/activate-agent",
        json={"agent": "assistant"},
    )

    assert r.status_code in (404, 405)


def test_per_message_routes_are_gone(agent_client, db: Session) -> None:
    """The view and the session stream replaced the message list and filter."""
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    finished = AgentMessage(
        session_id=uuid.UUID(session_id), role="assistant", parts={}, status="complete"
    )
    db.add(finished)
    db.commit()

    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/messages")
    events = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/events?message={finished.id}"
    )

    assert (listed.status_code, events.status_code) == (405, 404)


def test_create_session_creates_its_dir_eagerly(
    agent_client: TestClient, db: Session
) -> None:
    """A session with a project gets its `sessions/{id}/` dir at create time,
    with no workflow gate. Artifacts are usable from turn one."""
    project = _add_project(db, _caller(db))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "chat", "project_id": str(project.id)},
    )
    assert r.status_code == 201, r.text
    session_id = uuid.UUID(r.json()["id"])

    assert session_dir(project, session_id).is_dir()


def test_session_crud(agent_client, db: Session, project, session_id) -> None:
    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/").json()
    assert [s["id"] for s in listed] == [session_id]
    assert (
        agent_client.delete(f"{AGENT_PREFIX}/sessions/{session_id}").status_code == 204
    )
    assert agent_client.get(f"{AGENT_PREFIX}/sessions/").json() == []


@pytest.mark.usefixtures("production_documents")
def test_get_session_returns_own_session(
    agent_client, db: Session, project, session_id
) -> None:
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == session_id
    assert (body["monitors"], body["messages"]) == ([], [])
    # A new session sits at the chat node, outside a study, bound to no report.
    assert current_node(db, uuid.UUID(session_id)) == "chat"
    assert not {"agent_options", "active_agent", "report_id"} & set(body)
    assert db.scalar(select(func.count()).select_from(Study)) == 0
    assert db.scalar(select(func.count()).select_from(Document)) == 0
    document = db.get(AgentSession, uuid.UUID(session_id)).graph_state
    assert list(document["branches"]) == ["main"]
    assert {key: step["node_id"] for key, step in document["steps"].items()} == {
        "s1": "chat"
    }


def test_get_session_attaches_monitors(
    agent_client, db: Session, project, session_id
) -> None:
    session = db.get(AgentSession, uuid.UUID(session_id))
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="cfg.yaml",
        message="watching the run",
    )

    body = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()

    assert [m["id"] for m in body["monitors"]] == [str(monitor.id)]


def test_get_other_users_session_is_404(
    agent_client, other_user_client, db: Session, project, session_id
) -> None:
    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 404


def test_get_random_session_id_is_404(agent_client) -> None:
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{uuid.uuid4()}")
    assert r.status_code == 404


def test_stream_of_an_unknown_session_is_404(agent_client) -> None:
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{uuid.uuid4()}/stream")
    assert r.status_code == 404


def test_stream_for_an_anonymous_caller_is_401(
    agent_client, app: FastAPI, db: Session, project, session_id
) -> None:
    anonymous(app)

    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/stream")

    assert r.status_code == 401


async def test_stream_delivers_a_frame_published_after_connect(
    agent_client, app: FastAPI, db: Session, project, session_id
) -> None:
    url = f"{AGENT_PREFIX}/sessions/{session_id}/stream"

    async with (
        httpx.AsyncClient(
            transport=StreamingASGITransport(app), base_url="http://t"
        ) as client,
        client.stream("GET", url) as response,
    ):
        assert response.status_code == 200
        [frame_id] = await publish(
            app.state.session_log,
            uuid.UUID(session_id),
            [TextDeltaFrame(message_id=uuid.uuid4(), delta="a")],
        )

        async def _first_id() -> str:
            async for line in response.aiter_lines():
                if line.startswith("id:"):
                    return line
            raise AssertionError("stream ended without a frame")

        assert await asyncio.wait_for(_first_id(), 5) == f"id: {frame_id}"


def test_event_role_message_serializes(
    agent_client, db: Session, project, session_id
) -> None:
    db.add(
        AgentMessage(
            session_id=uuid.UUID(session_id),
            role="event",
            parts={
                "version": 1,
                "parts": [
                    {"type": "text", "text": "Run finished with status COMPLETED."},
                    {"type": "run-ref", "run_id": str(uuid.uuid4()), "name": "cfg"},
                ],
            },
        )
    )
    db.commit()

    msg = _session_row(agent_client, session_id)["messages"][0]
    assert msg["role"] == "event"
    assert [p["type"] for p in msg["parts"]["parts"]] == ["text", "run-ref"]


def _seed_reply(
    db: Session,
    session_id: str,
    role: str,
    text: str,
    *,
    prompt_id: uuid.UUID | None = None,
    active: bool = True,
    status: str = "complete",
    seconds: int = 0,
) -> AgentMessage:
    message = AgentMessage(
        session_id=uuid.UUID(session_id),
        role=role,
        parts={"version": 1, "parts": [{"type": "text", "text": text}]},
        status=status,
        prompt_id=prompt_id,
        active=active,
        created_at=datetime(2024, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds),
    )
    db.add(message)
    db.commit()
    return message


def test_a_call_target_and_a_branch_report_round_trip_through_the_session_view(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    node = {"id": "bundle_review", "title": "Bundle review"}
    parts = [
        {
            "type": "tool-call",
            "id": "c1",
            "name": "bundle_review",
            "args": {},
            "summary": "",
            "agent": None,
            "parent_id": None,
            "target": {"edge": "spawn", "node": node},
        },
        {
            "type": "branch-report",
            "call_id": "c1",
            "node": node,
            "outcome": "reported",
            "summary": "fine",
            "partial": False,
            "dry_run_ok": True,
            "findings": [
                {
                    "severity": "blocking",
                    "target": "frame",
                    "problem": "one year",
                    "evidence": "config.yaml:2",
                    "fix": {
                        "file": "config.yaml",
                        "key": "years",
                        "old_value": "",
                        "new_value": "2",
                        "why": "too short",
                    },
                }
            ],
        },
    ]
    message = _seed_reply(db, session_id, "assistant", "a")
    message.parts = {"version": 1, "parts": parts}
    db.commit()

    (shown,) = _session_row(agent_client, session_id)["messages"]

    assert shown["parts"]["parts"] == parts


def _message_spend(db: Session, message: AgentMessage, amount: int) -> None:
    db.add(
        LedgerEntry(
            user_id=_caller(db).id,
            kind=LedgerKind.USAGE,
            meter=Meter.LLM,
            amount=-amount,
            quantity=1,
            source_kind="message",
            source_id=str(message.id),
        )
    )
    db.commit()


def test_message_and_session_carry_cost_and_tokens(agent_client, db: Session) -> None:
    settings_override(billing={"exec_cpu_hour_rate": 0.5})
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    first = _seed_reply(db, session_id, "assistant", "a", seconds=1)
    second = _seed_reply(db, session_id, "assistant", "b", seconds=2, active=False)
    _seed_reply(db, session_id, "assistant", "c", seconds=3)
    first.input_tokens, first.output_tokens = 10, 5
    second.input_tokens, second.output_tokens = 20, 1
    db.commit()
    _message_spend(db, first, 300)
    _message_spend(db, second, 200)

    body = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()

    by_text = {m["parts"]["parts"][0]["text"]: m for m in body["messages"]}
    assert (by_text["a"]["cost"], by_text["c"]["cost"]) == (300, None)
    assert body["total_tokens"] == 36
    assert body["cost"]["amount"] == 500


def test_message_cost_is_null_unpriced_but_tokens_remain(
    agent_client, db: Session
) -> None:
    settings_override()
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    reply = _seed_reply(db, session_id, "assistant", "a")
    reply.input_tokens, reply.output_tokens = 4, 6
    db.commit()
    _message_spend(db, reply, 300)

    body = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()

    assert body["messages"][0]["cost"] is None
    assert body["total_tokens"] == 10


def test_message_frame_carries_the_turn_cost(agent_client, db: Session) -> None:
    settings_override(billing={"exec_cpu_hour_rate": 0.5})
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    reply = _seed_reply(db, session_id, "assistant", "a")
    _message_spend(db, reply, 300)

    assert message_frame(db, reply).message.cost == 300


def _listed(agent_client, session_id: str) -> dict[str, dict]:
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 200
    return {m["parts"]["parts"][0]["text"]: m for m in r.json()["messages"]}


def test_list_hides_superseded_rows_and_versions_the_last_reply(
    agent_client, db: Session, project, session_id
) -> None:
    prompt = _seed_reply(db, session_id, "user", "q", seconds=0)
    _seed_reply(
        db, session_id, "assistant", "v1", prompt_id=prompt.id, active=False, seconds=1
    )
    _seed_reply(db, session_id, "assistant", "v2", prompt_id=prompt.id, seconds=2)

    listed = _listed(agent_client, session_id)

    assert set(listed) == {"q", "v2"}
    assert (listed["v2"]["version_index"], listed["v2"]["version_count"]) == (2, 2)
    assert listed["q"]["version_index"] is None


def test_list_versions_are_null_on_frozen_and_single_version_replies(
    agent_client, db: Session, project, session_id
) -> None:
    first = _seed_reply(db, session_id, "user", "q1", seconds=0)
    _seed_reply(
        db,
        session_id,
        "assistant",
        "a1-old",
        prompt_id=first.id,
        active=False,
        seconds=1,
    )
    _seed_reply(db, session_id, "assistant", "a1", prompt_id=first.id, seconds=2)
    second = _seed_reply(db, session_id, "user", "q2", seconds=3)
    _seed_reply(db, session_id, "assistant", "a2", prompt_id=second.id, seconds=4)

    listed = _listed(agent_client, session_id)

    for text in ("a1", "a2"):
        assert listed[text]["version_index"] is None
        assert listed[text]["version_count"] is None


def test_other_users_session_is_404(
    agent_client, other_user_client, db: Session, project, session_id
) -> None:
    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 404


def _assert_every_route_is_404(agent_client: TestClient, session_id: str) -> None:
    """Every read and write on someone else's session 404s, uniformly."""
    assert agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").status_code == 404
    assert (
        agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/stream").status_code
        == 404
    )
    assert (
        agent_client.patch(
            f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "x"}
        ).status_code
        == 404
    )
    assert (
        agent_client.post(
            f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "hi"}
        ).status_code
        == 404
    )
    assert (
        agent_client.delete(f"{AGENT_PREFIX}/sessions/{session_id}").status_code == 404
    )
    assert (
        agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}/study").status_code
        == 404
    )


def test_a_stranger_is_404_on_every_route_of_someone_elses_session(
    agent_client, other_user_client, db: Session, project, session_id
) -> None:
    _assert_every_route_is_404(other_user_client, session_id)


def test_another_project_member_is_404_on_someone_elses_session(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    """A session is private to its creator, unlike shared state such as a network."""
    project = _add_project(db, _caller(db))
    session_id = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    ).json()["id"]
    member = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    authenticate_as(app, member)

    _assert_every_route_is_404(agent_client, session_id)


def test_an_admin_is_404_on_someone_elses_session(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    """Even the admin capability stops at session privacy. The admin-only
    door is routes/admin/sessions.py instead of a widened ordinary route."""
    stranger = add_user(db)
    authenticate_as(app, stranger)
    project = _add_project(db, stranger)
    session_id = _create_session(agent_client, str(project.id))
    authenticate_as(app, _caller(db))

    _assert_every_route_is_404(agent_client, session_id)


def _put_in_project(db: Session, session_id: str, *, instance_visible: bool) -> None:
    session = db.get(AgentSession, uuid.UUID(session_id))
    project = Project(
        name="p",
        instance_visible=instance_visible,
    )
    project.members.append(
        ProjectMember(user_id=session.user_id, role=ProjectRole.OWNER)
    )
    db.add(project)
    db.flush()
    session.project_id = project.id
    db.commit()


def test_a_strangers_session_stays_hidden_even_in_a_public_project(
    agent_client, other_user_client, db: Session
) -> None:
    """``instance_visible`` only ever widens project access, never who may
    reach someone else's session."""
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    _put_in_project(db, session_id, instance_visible=True)

    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 404


def test_session_in_a_private_project_stays_hidden(
    agent_client, other_user_client, db: Session, project, session_id
) -> None:
    _put_in_project(db, session_id, instance_visible=False)

    r = other_user_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 404


def test_a_stranger_never_sees_another_s_session_in_their_list(
    agent_client, other_user_client, db: Session, project, session_id
) -> None:
    _put_in_project(db, session_id, instance_visible=True)

    assert other_user_client.get(f"{AGENT_PREFIX}/sessions/").json() == []


def test_session_post_ignores_instructions(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "chat",
            "instructions": "Answer in French.",
            "project_id": str(project.id),
        },
    )
    assert r.status_code == 201
    assert "instructions" not in r.json()


def test_session_rename(agent_client, db: Session, project, session_id) -> None:

    r = agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "Q1 scenarios"}
    )

    assert r.status_code == 200
    assert r.json()["name"] == "Q1 scenarios"


def test_null_name_patch_is_a_no_op(
    agent_client, db: Session, project, session_id
) -> None:
    agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "Q1 scenarios"}
    )

    r = agent_client.patch(f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": None})

    assert r.status_code == 200
    assert r.json()["name"] == "Q1 scenarios"


@pytest.mark.parametrize("name", ["", "   "])
def test_blank_name_patch_is_refused(
    agent_client, db: Session, name: str, project, session_id
) -> None:
    agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "Q1 scenarios"}
    )

    r = agent_client.patch(f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": name})

    assert r.status_code == 422
    r = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.json()["name"] == "Q1 scenarios"


def test_empty_patch_leaves_the_name_alone(
    agent_client, db: Session, project, session_id
) -> None:
    agent_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "Q1 scenarios"}
    )

    r = agent_client.patch(f"{AGENT_PREFIX}/sessions/{session_id}", json={})

    assert r.status_code == 200
    assert r.json()["name"] == "Q1 scenarios"


def test_renaming_another_users_session_is_404(
    agent_client, other_user_client, db: Session, project, session_id
) -> None:

    r = other_user_client.patch(
        f"{AGENT_PREFIX}/sessions/{session_id}", json={"name": "mine now"}
    )

    assert r.status_code == 404


def test_omitted_project_id_is_422(agent_client) -> None:
    res = agent_client.post(f"{AGENT_PREFIX}/sessions/", json={"name": "c"})

    assert res.status_code == 422


def test_a_session_can_be_created_inside_a_project(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    )

    assert res.status_code == 201
    assert res.json()["project_id"] == str(project.id)


def test_creating_a_session_in_someone_elses_project_is_404(
    app: FastAPI, agent_client, db: Session
) -> None:
    stranger_project = _add_project(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "c", "project_id": str(stranger_project.id)},
    )

    assert res.status_code == 404


def test_viewer_creating_a_session_is_403(
    app: FastAPI, agent_client, db: Session
) -> None:
    project = _add_project(db, add_user(db))
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    )

    assert res.status_code == 403


def test_editor_creating_a_session_succeeds(
    app: FastAPI, agent_client, db: Session
) -> None:
    project = _add_project(db, add_user(db))
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "c", "project_id": str(project.id)}
    )

    assert res.status_code == 201
    assert res.json()["project_id"] == str(project.id)


def test_session_list_filters_by_project(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    inside = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "in", "project_id": str(project.id)}
    ).json()["id"]
    other_project = _add_project(db, _caller(db))
    _create_session(agent_client, str(other_project.id))

    in_project = agent_client.get(
        f"{AGENT_PREFIX}/sessions/",
        params={
            "filter_q": f'{{"type":"in","field":"project","values":["{project.id}"]}}'
        },
    )

    assert [s["id"] for s in in_project.json()] == [inside]


def test_new_session_has_null_parent_fields(
    agent_client, db: Session, project, session_id
) -> None:

    view = agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()
    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/").json()[0]

    for body in (view, listed):
        assert body["parent_session_id"] is None
        assert body["parent_message_id"] is None


def test_session_list_filters_by_parent(agent_client, db: Session) -> None:
    project = _add_project(db, _caller(db))
    parent_id = _create_session(agent_client, str(project.id))
    _create_session(agent_client, str(project.id))
    parent = db.get(AgentSession, uuid.UUID(parent_id))
    message = AgentMessage(session_id=parent.id, role="user", parts=[])
    db.add(message)
    db.flush()
    child = AgentSession(
        user_id=parent.user_id,
        project_id=project.id,
        parent_session_id=parent.id,
        parent_message_id=message.id,
    )
    db.add(child)
    db.commit()

    r = agent_client.get(
        f"{AGENT_PREFIX}/sessions/",
        params={
            "filter_q": f'{{"type":"in","field":"parent","values":["{parent_id}"]}}'
        },
    )

    assert [s["id"] for s in r.json()] == [str(child.id)]
    assert r.json()[0]["parent_session_id"] == parent_id
    assert r.json()[0]["parent_message_id"] == str(message.id)


def _listed_running(agent_client) -> dict[str, bool]:
    listed = agent_client.get(f"{AGENT_PREFIX}/sessions/").json()
    return {s["id"]: s["running"] for s in listed}


@pytest.mark.parametrize(
    ("status", "running"),
    [
        ("queued", True),
        ("streaming", True),
        ("complete", False),
        ("cancelled", False),
        ("interrupted", False),
    ],
)
def test_session_list_reports_a_running_reply(
    agent_client, db: Session, session_id, status, running
) -> None:
    assert _listed_running(agent_client) == {session_id: False}
    _seed_reply(db, session_id, "assistant", "a", status=status)

    assert _listed_running(agent_client) == {session_id: running}


def test_session_summaries_read_running_in_a_fixed_number_of_queries(
    agent_client, db: Session, project
) -> None:
    ids = [_create_session(agent_client, str(project.id)) for _ in range(3)]
    _seed_reply(db, ids[1], "assistant", "a", status="streaming")
    rows = [db.get(AgentSession, uuid.UUID(i)) for i in ids]

    def count(sessions: list[AgentSession]) -> int:
        statements: list[str] = []

        def _capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(db.get_bind(), "before_cursor_execute", _capture)
        try:
            summaries(db, sessions, AgentSessionSummary)
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", _capture)
        return len(statements)

    assert count(rows) == count(rows[:1])
    assert [s.running for s in summaries(db, rows, AgentSessionSummary)] == [
        False,
        True,
        False,
    ]


def _post_with_context(
    agent_client: TestClient, session_id: str, context: dict | None
) -> uuid.UUID:
    body: dict = {"content": "hello"}
    if context is not None:
        body["context"] = context
    r = agent_client.post(f"{AGENT_PREFIX}/sessions/{session_id}/messages", json=body)
    assert r.status_code == 200
    return uuid.UUID(r.json()["message_id"])


def _turn_for(db: Session, message_id: uuid.UUID):
    message = db.get(AgentMessage, message_id)
    assert message is not None
    return build_turn_input(db, message, networks_payload(db, message.session.project))


def _pane(*tabs: dict, active: int = 0) -> dict:
    return {"type": "pane", "tabs": list(tabs), "active": active}


def _split(*panes: dict) -> dict:
    return {
        "type": "split",
        "dir": "h",
        "children": [{"node": p, "size": 100 // len(panes)} for p in panes],
    }


def test_a_message_posted_with_context_stores_it_on_the_prompt_row(
    agent_client, db: Session, project, session_id
) -> None:
    context = {
        "stage": _pane({"kind": "network", "id": "results/base.nc"}),
        "focused": 1,
        "arrange": True,
    }
    message_id = _post_with_context(agent_client, session_id, context)

    db.expire_all()
    reply = db.get(AgentMessage, message_id)
    prompt = db.get(AgentMessage, reply.prompt_id)
    assert prompt.context["stage"]["tabs"][0]["id"] == "results/base.nc"
    assert prompt.context["focused"] == 1
    assert "arrange" not in prompt.context


async def test_the_turn_renders_the_stage_with_positions_and_every_kind(
    agent_client, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    focused = add_report(db, project, "Scenario notes")
    session_id = _create_session(agent_client, str(project.id))
    message_id = _post_with_context(
        agent_client,
        session_id,
        {
            "stage": _split(
                _pane({"kind": "map", "id": "main"}, {"kind": "library", "id": "l"}),
                _pane(
                    {"kind": "report", "id": str(focused.id)},
                    {"kind": "activity", "id": "feed"},
                    {"kind": "home", "id": "start"},
                    {"kind": "network", "id": "results/base.nc"},
                ),
            ),
            "focused": 2,
        },
    )

    turn = _turn_for(db, message_id)
    assert turn.view.focused_report_id == focused.id
    text = await instructions_text(turn_deps(turn, None))
    for expected in (
        "The user's stage has 2 groups.",
        "group 1 (left, main):",
        "group 2 (right, side, last used):",
        'report "Scenario notes", address report:scenario-notes (shown)',
        "map:main",
        # A browser tab on an older build may still list retired surface kinds.
        "library:l",
        "activity:feed",
        "home:start",
        "network:results/base.nc",
    ):
        assert expected in text
    deps = turn_deps(turn, None)
    assert deps.stage == turn.view.stage


async def test_a_report_of_another_project_is_dropped(
    agent_client, db: Session
) -> None:
    caller = _caller(db)
    project = _add_project(db, caller)
    foreign = add_report(db, _add_project(db, caller), "Elsewhere")
    session_id = _create_session(agent_client, str(project.id))
    message_id = _post_with_context(
        agent_client,
        session_id,
        {"stage": _pane({"kind": "report", "id": str(foreign.id)}), "focused": 1},
    )

    turn = _turn_for(db, message_id)
    assert turn.view.focused_report_id is None
    assert "Elsewhere" not in await instructions_text(turn_deps(turn, None))


async def test_a_message_without_context_renders_no_stage_block(
    agent_client, db: Session, project, session_id
) -> None:
    message_id = _post_with_context(agent_client, session_id, None)

    turn = _turn_for(db, message_id)
    assert turn.view.line is None
    assert "The user's stage" not in await instructions_text(turn_deps(turn, None))


def _tab(i: int) -> dict:
    return {"kind": "map", "id": str(i)}


@pytest.mark.parametrize(
    "stage",
    [
        _split(*[_pane(_tab(i)) for i in range(4)]),
        _split(
            _pane(*[_tab(i) for i in range(26)]),
            _pane(*[_tab(i) for i in range(26, 51)]),
        ),
    ],
    ids=["four groups", "fifty-one tabs"],
)
def test_an_invalid_stage_is_rejected(
    agent_client, db: Session, stage: dict, project, session_id
) -> None:

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={"content": "hello", "context": {"stage": stage}},
    )

    assert r.status_code == 422


def _add_button_session(agent_client, db: Session) -> str:
    """Add a message-less session in the stored shape of a topic-button start."""
    settings_override(
        app={"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"}
    )
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    store_study_document(db, uuid.UUID(session_id), "alpha")
    return session_id


@pytest.mark.parametrize("extra", [{}, {"topic": "alpha"}], ids=["plain", "topic"])
def test_a_new_session_starts_on_chat(agent_client, db: Session, extra: dict) -> None:
    project = _add_project(db, _caller(db))

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"project_id": str(project.id), **extra}
    )

    assert r.status_code == 201
    session_id = uuid.UUID(r.json()["id"])
    assert current_node(db, session_id) == "chat"


def _post_blank(agent_client, session_id: str):
    return agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "  "}
    )


def _add_new_session(agent_client, db: Session) -> str:
    return _create_session(agent_client, str(_add_project(db, _caller(db)).id))


@pytest.mark.parametrize(
    "add_session",
    [_add_new_session, _add_button_session],
    ids=["new", "stored-study"],
)
def test_a_blank_first_message_is_422_and_persists_nothing(
    agent_client, db: Session, add_session
) -> None:
    session_id = add_session(agent_client, db)

    assert _post_blank(agent_client, session_id).status_code == 422

    assert db.scalar(select(func.count()).select_from(AgentMessage)) == 0
    assert db.scalar(select(func.count()).select_from(Study)) == 0


def test_a_stored_button_session_loads_regenerates_and_continues(
    agent_client, db: Session
) -> None:
    session_id = _add_button_session(agent_client, db)
    opener = _seed_reply(db, session_id, "user", "", seconds=0)
    opener.parts = {"version": 1, "parts": []}
    reply = _seed_reply(
        db, session_id, "assistant", "a", prompt_id=opener.id, seconds=1
    )

    row = _session_row(agent_client, session_id)
    assert current_node(db, uuid.UUID(session_id)) == "study_scope"
    assert [m["role"] for m in row["messages"]] == ["user", "assistant"]

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages/{reply.id}/regenerate"
    )
    assert r.status_code == 200
    new_id = uuid.UUID(r.json()["message_id"])
    assert _turn_for(db, new_id).prompt == BLANK_TOPIC_PROMPT

    db.get(AgentMessage, new_id).status = "complete"
    db.commit()
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "go on"}
    )
    assert r.status_code == 200
    assert _turn_for(db, uuid.UUID(r.json()["message_id"])).prompt == "go on"


def test_a_skill_in_the_message_body_changes_nothing(
    agent_client, db: Session, project, session_id
) -> None:

    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={"content": "hello", "skill": "study"},
    )

    assert r.status_code == 200
    assert current_node(db, uuid.UUID(session_id)) == "chat"


def _ask_batch() -> dict:
    return {
        "type": "ask",
        "questions": [
            {
                "kind": "choice",
                "key": "solver",
                "question": "Which solver?",
                "options": [
                    {"value": "highs", "label": "HiGHS"},
                    {"value": "gurobi", "label": "Gurobi"},
                ],
                "id": "q-solver",
            },
            {
                "kind": "number",
                "key": "horizon",
                "question": "How long?",
                "fields": [{"name": "years", "label": "Years"}],
                "id": "q-horizon",
            },
        ],
    }


def _asked_session(agent_client, db: Session, extra: list[dict] | None = None) -> str:
    project = _add_project(db, _caller(db))
    session_id = _create_session(agent_client, str(project.id))
    prompt = _seed_reply(db, session_id, "user", "plan a study", seconds=0)
    reply = _seed_reply(
        db, session_id, "assistant", "A few questions.", prompt_id=prompt.id, seconds=1
    )
    batch = _ask_batch()
    batch["questions"] = [*batch["questions"], *(extra or [])]
    reply.parts = {"version": 1, "parts": [*reply.parts["parts"], batch]}
    db.commit()
    return session_id


def _post_answers(agent_client, session_id: str, answers: list[dict], content=""):
    return agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={"content": content, "answers": answers},
    )


def _full_answers() -> list[dict]:
    return [
        {"question_id": "q-solver", "values": ["highs"]},
        {"question_id": "q-horizon", "values": ["years=25"]},
    ]


def test_answers_persist_one_part_per_question_ahead_of_the_text(
    agent_client, db: Session
) -> None:
    session_id = _asked_session(agent_client, db)
    r = _post_answers(agent_client, session_id, _full_answers(), "thanks")
    assert r.status_code == 200
    user = _session_row(agent_client, session_id)["messages"][-2]
    assert user["parts"]["parts"] == [
        {
            "type": "answer",
            "question_id": "q-solver",
            "key": "solver",
            "values": ["highs"],
            "other": False,
        },
        {
            "type": "answer",
            "question_id": "q-horizon",
            "key": "horizon",
            "values": ["years=25"],
            "other": False,
        },
        {"type": "text", "text": "thanks"},
    ]


def test_blank_content_with_full_answers_stores_no_text_part(
    agent_client, db: Session
) -> None:
    session_id = _asked_session(agent_client, db)
    assert _post_answers(agent_client, session_id, _full_answers()).status_code == 200
    user = _session_row(agent_client, session_id)["messages"][-2]
    assert [p["type"] for p in user["parts"]["parts"]] == ["answer", "answer"]


@pytest.mark.parametrize(
    "answers",
    [
        [{"question_id": "nope", "values": ["highs"]}],
        [
            {"question_id": "q-solver", "values": ["highs"]},
            {"question_id": "q-solver", "values": ["gurobi"]},
        ],
        [
            {"question_id": "q-solver", "values": ["highs", "gurobi"]},
            {"question_id": "q-horizon", "values": ["years=25"]},
        ],
        [
            {"question_id": "q-solver", "values": ["highs"]},
            {"question_id": "q-horizon", "values": ["years=lots"]},
        ],
        [
            {"question_id": "q-solver", "values": ["highs"]},
            {"question_id": "q-horizon", "values": ["days=3"]},
        ],
        [
            {"question_id": "q-solver", "values": ["highs"]},
            {"question_id": "q-horizon", "values": ["years=1", "years=2"]},
        ],
        [{"question_id": "q-solver", "values": ["  "]}],
        [{"question_id": "q-solver", "values": [""]}],
        [],
    ],
)
def test_bad_answers_are_422(agent_client, db: Session, answers: list[dict]) -> None:
    session_id = _asked_session(agent_client, db)
    assert _post_answers(agent_client, session_id, answers).status_code == 422
    assert len(_session_row(agent_client, session_id)["messages"]) == 2


@pytest.mark.parametrize(
    ("question", "values"),
    [
        (
            {
                "kind": "number",
                "key": "target",
                "question": "How much?",
                "id": "q-target",
            },
            ["1", "2"],
        ),
    ],
    ids=["plain-number-many-values"],
)
def test_extra_values_on_number_or_text_questions_are_422(
    agent_client, db: Session, question: dict, values: list[str]
) -> None:
    session_id = _asked_session(agent_client, db, [question])
    answers = [*_full_answers(), {"question_id": question["id"], "values": values}]
    assert _post_answers(agent_client, session_id, answers).status_code == 422
    assert len(_session_row(agent_client, session_id)["messages"]) == 2


def test_answers_without_an_open_batch_are_422(
    agent_client, db: Session, project, session_id
) -> None:
    assert _post_answers(agent_client, session_id, _full_answers()).status_code == 422


def test_answers_while_a_turn_runs_conflict(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db)
    assert _post_answers(agent_client, session_id, _full_answers()).status_code == 200
    assert _post_answers(agent_client, session_id, _full_answers()).status_code == 409


def test_plain_text_covers_an_open_batch_with_empty_answers(
    agent_client, db: Session
) -> None:
    session_id = _asked_session(agent_client, db)
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages",
        json={"content": "use whatever is cheapest"},
    )
    assert r.status_code == 200
    user = _session_row(agent_client, session_id)["messages"][-2]
    assert [(p["type"], p.get("values")) for p in user["parts"]["parts"]] == [
        ("answer", []),
        ("answer", []),
        ("text", None),
    ]


def test_the_next_prompt_reads_the_answers_as_text(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db)
    r = _post_answers(
        agent_client,
        session_id,
        [{"question_id": "q-solver", "values": ["highs"]}],
        "about ten years",
    )
    assert r.status_code == 200
    turn = _turn_for(db, uuid.UUID(r.json()["message_id"]))
    assert turn.prompt == (
        "Answer to the solver question: highs\n"
        "The horizon question: unanswered\n"
        "In the user's own words: about ten years"
    )


_TEXT_QUESTION = {
    "kind": "text",
    "key": "notes",
    "question": "Anything else?",
    "id": "q-notes",
}
_MULTI_QUESTION = {
    "kind": "choice",
    "key": "carriers",
    "question": "Which carriers?",
    "multiple": True,
    "options": [
        {"value": "wind", "label": "Wind"},
        {"value": "solar", "label": "Solar"},
    ],
    "id": "q-carriers",
}


def _prompt_after(agent_client, db: Session, session_id: str, answers, content=""):
    r = _post_answers(agent_client, session_id, answers, content)
    assert r.status_code == 200
    return _turn_for(db, uuid.UUID(r.json()["message_id"])).prompt


def test_a_text_value_is_accepted(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db, [_TEXT_QUESTION])
    prompt = _prompt_after(
        agent_client,
        db,
        session_id,
        [{"question_id": "q-notes", "values": ["keep it cheap"]}],
    )
    assert "Answer to the notes question: keep it cheap" in prompt


def test_two_text_answers_render_as_two_lines(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db, [_TEXT_QUESTION])
    prompt = _prompt_after(
        agent_client,
        db,
        session_id,
        [
            {"question_id": "q-solver", "values": ["my own solver"]},
            {"question_id": "q-notes", "values": ["keep it cheap"]},
        ],
    )
    assert prompt.splitlines() == [
        "Answer to the solver question (other): my own solver",
        "The horizon question: unanswered",
        "Answer to the notes question: keep it cheap",
    ]


def test_an_other_on_a_choice_is_stored_and_rendered(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db, [_MULTI_QUESTION])
    prompt = _prompt_after(
        agent_client,
        db,
        session_id,
        [
            {"question_id": "q-solver", "values": ["cbc"]},
            {"question_id": "q-carriers", "values": ["hydro", "wind"]},
        ],
    )
    assert "Answer to the solver question (other): cbc" in prompt
    assert (
        "Answer to the carriers question: wind\n"
        "Answer to the carriers question (other): hydro"
    ) in prompt
    user = _session_row(agent_client, session_id)["messages"][-2]
    stored = {p["key"]: p for p in user["parts"]["parts"] if p["type"] == "answer"}
    assert stored["solver"]["other"] is True
    assert stored["carriers"]["other"] is True
    assert stored["carriers"]["values"] == ["wind", "hydro"]
    assert stored["horizon"]["other"] is False


def test_two_non_option_strings_on_a_multiple_choice_are_422(
    agent_client, db: Session
) -> None:
    session_id = _asked_session(agent_client, db, [_MULTI_QUESTION])
    r = _post_answers(
        agent_client,
        session_id,
        [{"question_id": "q-carriers", "values": ["hydro", "coal"]}],
    )
    assert r.status_code == 422


def test_all_empty_answers_with_blank_content_are_422(
    agent_client, db: Session
) -> None:
    session_id = _asked_session(agent_client, db)
    r = _post_answers(
        agent_client, session_id, [{"question_id": "q-solver", "values": []}], "  "
    )
    assert r.status_code == 422
    assert "answer at least one question" in r.text


def test_a_partial_batch_renders_unanswered_lines(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db)
    prompt = _prompt_after(
        agent_client, db, session_id, [{"question_id": "q-solver", "values": ["highs"]}]
    )
    assert prompt == (
        "Answer to the solver question: highs\nThe horizon question: unanswered"
    )


def test_composer_text_is_its_own_line_under_no_key(agent_client, db: Session) -> None:
    session_id = _asked_session(agent_client, db)
    prompt = _prompt_after(
        agent_client,
        db,
        session_id,
        [{"question_id": "q-solver", "values": ["highs"]}],
        "also cheap",
    )
    assert prompt.splitlines()[-1] == "In the user's own words: also cheap"
    assert "also cheap" not in "\n".join(prompt.splitlines()[:-1])


def _ask_reply(
    db: Session, session_id: str, prompt_id: uuid.UUID, *, seconds: int
) -> AgentMessage:
    reply = _seed_reply(
        db, session_id, "assistant", "which one?", prompt_id=prompt_id, seconds=seconds
    )
    reply.parts = {
        "version": 1,
        "parts": [
            {"type": "text", "text": "which one?"},
            {
                "type": "ask",
                "questions": [
                    {"kind": "text", "key": "k", "question": "q?", "id": "q1"}
                ],
            },
        ],
    }
    db.commit()
    return reply


def _fork(agent_client, session_id: str, message_id: uuid.UUID):
    return agent_client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/fork",
        json={"message_id": str(message_id)},
    )


def _forked_rows(db: Session, body: dict) -> list[AgentMessage]:
    db.expire_all()
    return list(
        db.scalars(
            select(AgentMessage)
            .where(AgentMessage.session_id == uuid.UUID(body["session"]["id"]))
            .order_by(AgentMessage.created_at)
        )
    )


def test_fork_at_a_complete_reply_copies_the_thread_up_to_it(
    agent_client, db: Session
) -> None:
    db.query(AgentModel).delete()
    seed_agent_models(db, "model-a", "model-b")
    settings_override(agent={"model_tiers": {"standard": "model-a"}})
    project = _add_project(db, _caller(db))
    sid = agent_client.post(
        f"{AGENT_PREFIX}/sessions/",
        json={
            "name": "chat",
            "model_overrides": {"chat": "model-b"},
            "project_id": str(project.id),
        },
    ).json()["id"]
    first = _seed_reply(db, sid, "user", "one", seconds=0)
    old = _seed_reply(
        db, sid, "assistant", "old", prompt_id=first.id, active=False, seconds=1
    )
    reply = _seed_reply(
        db, sid, "assistant", f"in {project.id}", prompt_id=first.id, seconds=2
    )
    changes = TurnChanges()
    changes.note_study("lock_scope")
    card = changes.card(db, [], None, None, live=False)
    assert card is not None
    assert card.undoable
    reply.parts = {
        "version": 1,
        "parts": [*reply.parts["parts"], card.model_dump(mode="json")],
    }
    reply.turn_changes = changes.to_record()
    second = _seed_reply(db, sid, "user", "two", seconds=3)
    _seed_reply(db, sid, "assistant", "later", prompt_id=second.id, seconds=4)
    db.add(
        BoardEntry(
            project_id=project.id,
            scope_kind="results",
            scope_id="n",
            position=0,
            origin=EntryOrigin.ADDED,
        )
    )
    db.commit()
    side = add_side_row(db, uuid.UUID(sid), spawn_open(db, uuid.UUID(sid)))
    side.created_at = datetime(2024, 1, 1, tzinfo=UTC) + timedelta(seconds=5)
    db.commit()

    r = _fork(agent_client, sid, reply.id)

    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"session", "project", "message_id"}
    assert body["message_id"] is None
    assert body["project"]["id"] != str(project.id)
    assert body["session"]["parent_session_id"] == sid
    assert body["session"]["parent_message_id"] == str(reply.id)
    assert body["session"]["project_id"] == body["project"]["id"]
    rows = _forked_rows(db, body)
    assert [m.role for m in rows] == ["user", "assistant"]
    assert old.id not in {m.id for m in rows}
    assert rows[1].prompt_id == rows[0].id
    assert rows[1].active
    assert rows[1].parts["parts"][0]["text"] == f"in {body['project']['id']}"
    forked = db.get(Project, uuid.UUID(body["project"]["id"]))
    assert forked.forked_from_id == project.id
    listed = agent_client.get(
        f"{AGENT_PREFIX}/sessions/",
        params={"filter_q": f'{{"type":"in","field":"parent","values":["{sid}"]}}'},
    )
    assert [s["id"] for s in listed.json()] == [body["session"]["id"]]
    # The side row stays hidden, the model override is kept.
    assert [m["role"] for m in body["session"]["messages"]] == ["user", "assistant"]
    assert (
        _session_row(agent_client, body["session"]["id"])["messages"]
        == body["session"]["messages"]
    )
    assert body["session"]["node_models"]["chat"] == "model-b"
    branch = db.get(AgentSession, uuid.UUID(body["session"]["id"]))
    assert branch.model_overrides == {"chat": "model-b"}
    # The copied change card has no turn record, so its Undo would be refused.
    (copied_card,) = [p for p in rows[1].parts["parts"] if p["type"] == "change-card"]
    assert copied_card["undoable"] is False
    assert rows[1].turn_changes is None
    # A branch gets its own board, the parent's stays as it was.
    assert _board_counts(db, project.id, uuid.UUID(body["project"]["id"])) == (1, 1)


def _board_counts(db: Session, *project_ids: uuid.UUID) -> tuple[int, ...]:
    return tuple(
        db.scalar(
            select(func.count())
            .select_from(BoardEntry)
            .where(BoardEntry.project_id == pid)
        )
        for pid in project_ids
    )


def test_fork_gets_a_fresh_document_and_its_copied_rows_carry_its_step(
    agent_client, db: Session, project, session_id
) -> None:
    first = _seed_reply(db, session_id, "user", "one", seconds=0)
    first.step_id = "s9"
    reply = _seed_reply(db, session_id, "assistant", "a", prompt_id=first.id, seconds=1)
    db.commit()

    body = _fork(agent_client, session_id, reply.id).json()

    branch = db.get(AgentSession, uuid.UUID(body["session"]["id"]))
    steps = branch.graph_state["steps"]
    assert [step["node_id"] for step in steps.values()] == ["chat"]
    assert list(steps) == ["s1"]
    assert {m.step_id for m in _forked_rows(db, body)} == {"s1"}


def test_a_fork_mid_study_starts_on_the_study_step(agent_client, db: Session) -> None:
    sid = _add_button_session(agent_client, db)
    first = _seed_reply(db, sid, "user", "one", seconds=0)
    reply = _seed_reply(db, sid, "assistant", "a", prompt_id=first.id, seconds=1)

    body = _fork(agent_client, sid, reply.id).json()

    fork_id = uuid.UUID(body["session"]["id"])
    step = chat_engine(db).open(str(fork_id)).step(current_step(db, fork_id))
    assert step.node_id == "study_scope"
    assert step.received.fields["topic"] == "alpha"


def test_a_fork_labels_no_message_with_a_step_it_was_not_written_in(
    agent_client, db: Session
) -> None:
    sid = _add_button_session(agent_client, db)
    first = _seed_reply(db, sid, "user", "one", seconds=0)
    _seed_reply(db, sid, "assistant", "a", prompt_id=first.id, seconds=1)
    second = _seed_reply(db, sid, "user", "two", seconds=2)
    reply = _seed_reply(db, sid, "assistant", "b", prompt_id=second.id, seconds=3)
    second.step_id = reply.step_id = _move_to_bundle(db, sid)
    db.commit()

    body = _fork(agent_client, sid, reply.id).json()

    steps = [m["step"] for m in body["session"]["messages"]]
    assert steps[:3] == [None, None, None]
    assert steps[3]["node"]["id"] == "study_bundle"
    row = _forked_rows(db, body)[0]
    assert message_frame(db, row).message.step is None


def test_fork_at_an_ask_card_leaves_the_batch_open(
    agent_client, db: Session, project, session_id
) -> None:
    first = _seed_reply(db, session_id, "user", "one", seconds=0)
    ask = _ask_reply(db, session_id, first.id, seconds=1)
    answer = _seed_reply(db, session_id, "user", "my answer", seconds=2)
    _seed_reply(db, session_id, "assistant", "done", prompt_id=answer.id, seconds=3)

    r = _fork(agent_client, session_id, ask.id)

    assert r.status_code == 201
    rows = _forked_rows(db, r.json())
    assert [m.role for m in rows] == ["user", "assistant"]
    branch = db.get(AgentSession, uuid.UUID(r.json()["session"]["id"]))
    assert open_batch(branch, last_reply(branch)) is not None


def test_fork_at_a_user_message_queues_a_reply(
    agent_client, db: Session, project, session_id
) -> None:
    first = _seed_reply(db, session_id, "user", "one", seconds=0)
    _seed_reply(db, session_id, "assistant", "a", prompt_id=first.id, seconds=1)
    second = _seed_reply(db, session_id, "user", "two", seconds=2)
    _seed_reply(db, session_id, "assistant", "b", prompt_id=second.id, seconds=3)

    r = _fork(agent_client, session_id, second.id)

    assert r.status_code == 201
    body = r.json()
    rows = _forked_rows(db, body)
    assert [(m.role, m.status) for m in rows] == [
        ("user", MessageStatus.COMPLETE),
        ("assistant", MessageStatus.COMPLETE),
        ("user", MessageStatus.COMPLETE),
        ("assistant", MessageStatus.QUEUED),
    ]
    assert body["message_id"] == str(rows[3].id)
    assert rows[3].prompt_id == rows[2].id


def test_fork_refusals(agent_client, db: Session, other_user_client) -> None:
    sid, _first, done, side = _session_with_side_row(agent_client, db)
    event = _seed_reply(db, sid, "event", "ev", seconds=3)
    second = _seed_reply(db, sid, "user", "two", seconds=4)
    streaming = _seed_reply(
        db, sid, "assistant", "b", prompt_id=second.id, status="streaming", seconds=5
    )

    assert _fork(agent_client, sid, event.id).status_code == 422
    assert _fork(agent_client, sid, streaming.id).status_code == 422
    assert _fork(agent_client, sid, uuid.uuid4()).status_code == 404
    assert _fork(agent_client, sid, side.id).status_code == 404
    open_turn = _fork(agent_client, sid, done.id)
    assert open_turn.status_code == 409
    assert open_turn.json()["detail"] == "A turn is already running in this session"
    assert _fork(other_user_client, sid, done.id).status_code == 404


def test_fork_copies_documents_and_moves_them_to_the_copied_messages(
    agent_client, db: Session, project, session_id
) -> None:
    first = _seed_reply(db, session_id, "user", "one", seconds=0)
    reply = _seed_reply(db, session_id, "assistant", "a", prompt_id=first.id, seconds=1)
    chart = Document(project_id=project.id, kind="chart", name="c")
    db.add(chart)
    db.flush()
    db.add(
        DocumentVersion(
            document_id=chart.id,
            number=1,
            body={"definition": {}},
            by_assistant=True,
            message_id=reply.id,
        )
    )
    db.add(
        BoardEntry(
            project_id=project.id,
            scope_kind="results",
            scope_id="n",
            position=0,
            origin=EntryOrigin.ADDED,
            document_id=chart.id,
        )
    )
    db.commit()

    r = _fork(agent_client, session_id, reply.id)

    assert r.status_code == 201
    branch_id = uuid.UUID(r.json()["project"]["id"])
    (copy,) = db.scalars(select(Document).where(Document.project_id == branch_id))
    assert copy.id != chart.id
    (version,) = db.scalars(
        select(DocumentVersion).where(DocumentVersion.document_id == copy.id)
    )
    assert version.message_id == _forked_rows(db, r.json())[-1].id
    (entry,) = db.scalars(select(BoardEntry).where(BoardEntry.project_id == branch_id))
    assert entry.document_id == copy.id
    # A chart added in the branch is absent from the parent.
    db.add(
        BoardEntry(
            project_id=branch_id,
            scope_kind="results",
            scope_id="n",
            position=2,
            origin=EntryOrigin.ADDED,
        )
    )
    db.commit()
    assert _board_counts(db, project.id, branch_id) == (1, 2)


def _session_with_side_row(
    agent_client, db: Session
) -> tuple[str, AgentMessage, AgentMessage, AgentMessage]:
    project = _add_project(db, _caller(db))
    sid = _create_session(agent_client, str(project.id))
    first = _seed_reply(db, sid, "user", "one", seconds=0)
    reply = _seed_reply(db, sid, "assistant", "a", prompt_id=first.id, seconds=1)
    opened = spawn_open(db, uuid.UUID(sid))
    side = add_side_row(db, uuid.UUID(sid), opened)
    side.created_at = datetime(2024, 1, 1, tzinfo=UTC) + timedelta(seconds=2)
    db.commit()
    return sid, first, reply, side


def test_a_side_row_is_not_in_the_session_view(agent_client, db: Session) -> None:
    sid, first, reply, side = _session_with_side_row(agent_client, db)

    body = _session_row(agent_client, sid)

    assert [m["id"] for m in body["messages"]] == [str(first.id), str(reply.id)]
    assert str(side.id) not in {m["id"] for m in body["messages"]}


def _chat_chart(
    db: Session, project: Project, message: AgentMessage, *, listed: bool = False
) -> uuid.UUID:
    return document_service.create(
        db,
        editor_access(project, _caller(db)),
        "chart",
        "C",
        compare_body(),
        message_id=message.id,
        listed=listed,
    ).id


def _delete_session(agent_client: TestClient, db: Session, session_id: str) -> None:
    r = agent_client.delete(f"{AGENT_PREFIX}/sessions/{session_id}")
    assert r.status_code == 204, r.text
    db.expire_all()


def test_delete_session_takes_its_unlisted_charts_and_leaves_listed_ones(
    agent_client, db: Session, project, session_id
) -> None:
    reply = _seed_reply(db, session_id, "assistant", "a")
    unlisted = _chat_chart(db, project, reply)
    listed = _chat_chart(db, project, reply, listed=True)

    _delete_session(agent_client, db, session_id)

    assert db.get(Document, unlisted) is None
    assert db.get(Document, listed) is not None


def test_delete_session_keeps_an_unlisted_chart_written_outside_it(
    agent_client, db: Session, project, session_id
) -> None:
    access = editor_access(project, _caller(db))
    reply = _seed_reply(db, session_id, "assistant", "a")
    other_sid = _create_session(agent_client, str(project.id))
    other = _seed_reply(db, other_sid, "assistant", "b")
    refined_elsewhere = _chat_chart(db, project, reply)
    edited_by_hand = _chat_chart(db, project, reply)
    for chart_id, message_id in ((refined_elsewhere, other.id), (edited_by_hand, None)):
        document_service.save(
            db,
            access,
            chart_id,
            version=1,
            body=compare_body().model_copy(update={"caption": "Refined"}),
            message_id=message_id,
        )

    _delete_session(agent_client, db, session_id)

    assert db.get(Document, refined_elsewhere) is not None
    assert db.get(Document, edited_by_hand) is not None


def test_delete_session_leaves_the_charts_a_fork_copied(
    agent_client, db: Session, project, session_id
) -> None:
    first = _seed_reply(db, session_id, "user", "one")
    reply = _seed_reply(db, session_id, "assistant", "a", prompt_id=first.id, seconds=1)
    original = _chat_chart(db, project, reply)
    branch = _fork(agent_client, session_id, reply.id).json()

    _delete_session(agent_client, db, session_id)

    assert db.get(Document, original) is None
    branch_id = uuid.UUID(branch["project"]["id"])
    assert db.scalar(select(Document.id).where(Document.project_id == branch_id))


def _show(db: Session, message: AgentMessage, part: dict) -> None:
    message.parts = {"version": 1, "parts": [*message.parts["parts"], part]}
    db.commit()


def _chart_part(project: Project, chart_id: uuid.UUID, version: int) -> dict:
    return {
        "type": "chart",
        "project_id": str(project.id),
        "address": f"chart:{chart_id}@{version}",
        "title": "C",
    }


def _refine(
    db: Session,
    project: Project,
    chart_id: uuid.UUID,
    version: int,
    message: AgentMessage | None,
) -> None:
    document_service.save(
        db,
        editor_access(project, _caller(db)),
        chart_id,
        version=version,
        body=compare_body().model_copy(update={"caption": f"after {version}"}),
        message_id=message.id if message else None,
    )


def _versions(db: Session, document_id: uuid.UUID) -> list[tuple[int, uuid.UUID]]:
    return [
        (v.number, v.message_id)
        for v in db.scalars(
            select(DocumentVersion)
            .where(DocumentVersion.document_id == document_id)
            .order_by(DocumentVersion.number)
        )
    ]


def _documents_of(db: Session, body: dict) -> list[Document]:
    project_id = uuid.UUID(body["project"]["id"])
    return list(db.scalars(select(Document).where(Document.project_id == project_id)))


def test_a_fork_shows_its_own_copy_of_a_chat_chart_as_drawn(
    agent_client, db: Session, project, session_id
) -> None:
    first = _seed_reply(db, session_id, "user", "one")
    reply = _seed_reply(db, session_id, "assistant", "a", prompt_id=first.id, seconds=1)
    second = _seed_reply(db, session_id, "user", "two", seconds=2)
    later = _seed_reply(
        db, session_id, "assistant", "b", prompt_id=second.id, seconds=3
    )
    original = _chat_chart(db, project, reply)
    _show(db, reply, _chart_part(project, original, 1))
    reply.compact_summary = f"Drew chart:{original}@1."
    db.commit()
    _refine(db, project, original, 1, later)

    body = _fork(agent_client, session_id, reply.id).json()

    copied = _forked_rows(db, body)[-1]
    forked = db.get(Project, uuid.UUID(body["project"]["id"]))
    found = document_service.resolve(
        db,
        editor_access(forked, _caller(db)),
        Address.parse(copied.parts["parts"][-1]["address"]),
    )
    assert found.id != original
    assert (found.version.number, found.listed) == (1, False)
    assert _versions(db, found.id) == [(1, copied.id)]
    assert copied.compact_summary == f"Drew chart:{found.id}@1."


@pytest.mark.parametrize("shown_by", ["card", "directive", "layout"])
def test_a_fork_takes_only_what_its_messages_show_of_another_chats_charts(
    agent_client, db: Session, project, session_id, shown_by: str
) -> None:
    other_sid = _create_session(agent_client, str(project.id))
    other = _seed_reply(db, other_sid, "assistant", "b")
    shown = _chat_chart(db, project, other)
    _chat_chart(db, project, other)
    _refine(db, project, shown, 1, other)
    _refine(db, project, shown, 2, None)
    first = _seed_reply(db, session_id, "user", "one", seconds=1)
    _show(
        db,
        first,
        {
            "card": _chart_part(project, shown, 2),
            "directive": {
                "type": "text",
                "text": f'See\n::chart{{address="chart:{shown}@2"}}',
            },
            "layout": {
                "type": "layout",
                "layout": {
                    "type": "pane",
                    "tabs": [{"kind": "chart", "id": f"{shown}@2"}],
                    "active": 0,
                },
                "adds": [],
                "lines": [],
            },
        }[shown_by],
    )
    reply = _seed_reply(db, session_id, "assistant", "a", prompt_id=first.id, seconds=2)

    body = _fork(agent_client, session_id, reply.id).json()

    (copy,) = _documents_of(db, body)
    assert _versions(db, copy.id) == [(2, _forked_rows(db, body)[0].id)]


def test_delete_session_of_a_fork_takes_its_charts_and_leaves_the_originals(
    agent_client, db: Session, project, session_id
) -> None:
    other_sid = _create_session(agent_client, str(project.id))
    other = _seed_reply(db, other_sid, "assistant", "b")
    borrowed = _chat_chart(db, project, other)
    first = _seed_reply(db, session_id, "user", "one", seconds=1)
    reply = _seed_reply(db, session_id, "assistant", "a", prompt_id=first.id, seconds=2)
    _show(db, reply, _chart_part(project, borrowed, 1))
    drawn = _chat_chart(db, project, reply)
    body = _fork(agent_client, session_id, reply.id).json()
    assert len(_documents_of(db, body)) == 2

    _delete_session(agent_client, db, body["session"]["id"])

    assert _documents_of(db, body) == []
    assert _versions(db, drawn) == [(1, reply.id)]
    assert _versions(db, borrowed) == [(1, other.id)]


def test_a_fork_report_cites_the_forks_chart_and_both_are_its_uses(
    agent_client, db: Session, project, session_id
) -> None:
    first = _seed_reply(db, session_id, "user", "one")
    reply = _seed_reply(db, session_id, "assistant", "a", prompt_id=first.id, seconds=1)
    original = _chat_chart(db, project, reply)
    _show(db, reply, _chart_part(project, original, 1))
    add_report(db, project, "R", f'::chart{{address="chart:{original}" id="c1"}}')
    _refine(db, project, original, 1, None)

    body = _fork(agent_client, session_id, reply.id).json()

    documents = {d.kind: d for d in _documents_of(db, body)}
    copy = documents["chart"]
    assert [number for number, _ in _versions(db, copy.id)] == [1, 2]
    markdown = db.scalar(
        select(DocumentVersion.body).where(
            DocumentVersion.document_id == documents["report"].id
        )
    )["markdown"]
    assert f"chart:{copy.id}" in markdown
    forked = db.get(Project, uuid.UUID(body["project"]["id"]))
    access = editor_access(forked, _caller(db))
    assert [u.session_id for u in chat_uses(db, access, copy.id)] == [
        uuid.UUID(body["session"]["id"])
    ]


def _move_to_bundle(db: Session, session_id: str) -> str:
    """Settle the specs, take the edge to `study_bundle` and return its step id."""
    row = db.get_one(AgentSession, uuid.UUID(session_id))
    settle_all(db, study_for(db, row))
    engine = chat_engine(db)
    step_id = engine.open(session_id).take_next("s1", "study_bundle", {}, None)
    db.commit()
    return step_id


def test_a_study_scope_message_carries_its_step_and_next_bundle(
    agent_client, db: Session
) -> None:
    session_id = _add_button_session(agent_client, db)
    _seed_reply(db, session_id, "assistant", "a")

    (message,) = _session_row(agent_client, session_id)["messages"]

    assert message["step"] == {
        "id": "s1",
        "node": {"id": "study_scope", "title": "Scope"},
        "next": {"id": "study_bundle", "title": "Bundle"},
    }


def test_a_study_bundle_message_carries_next_results(agent_client, db: Session) -> None:
    session_id = _add_button_session(agent_client, db)
    reply = _seed_reply(db, session_id, "assistant", "a")
    reply.step_id = _move_to_bundle(db, session_id)
    db.commit()

    (message,) = _session_row(agent_client, session_id)["messages"]

    assert message["step"] == {
        "id": reply.step_id,
        "node": {"id": "study_bundle", "title": "Bundle"},
        "next": {"id": "study_results", "title": "Results"},
    }


def test_a_chat_message_has_an_untitled_step_and_no_next(
    agent_client, db: Session, project, session_id
) -> None:
    _seed_reply(db, session_id, "assistant", "a")

    (message,) = _session_row(agent_client, session_id)["messages"]

    assert message["step"] == {
        "id": "s1",
        "node": {"id": "chat", "title": None},
        "next": None,
    }


def test_the_message_frame_carries_the_step_of_the_view(
    agent_client, db: Session
) -> None:
    session_id = _add_button_session(agent_client, db)
    reply = _seed_reply(db, session_id, "assistant", "a")

    frame = message_frame(db, reply).message.model_dump(mode="json")

    (message,) = _session_row(agent_client, session_id)["messages"]
    assert frame["step"]["node"]["title"] == "Scope"
    assert frame["step"] == message["step"]
