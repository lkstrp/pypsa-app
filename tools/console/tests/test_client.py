"""Tests for AppClient against FakeApp, the harness's protocol double."""

from __future__ import annotations

import asyncio
import inspect
import json
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import httpx
import pytest

from console.client import (
    AppClient,
    AppCost,
    AppError,
    ResumeTimeout,
    TaskFailed,
    TokenTotals,
    TurnInProgress,
    TurnTimeout,
    _find_resume,
    cost_of,
)
from console.config import ConsoleConfig
from tests.fake_app import FakeApp, FakeTurn, chart_part, chart_ref_part

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path


def _config(**overrides: Any) -> ConsoleConfig:
    defaults: dict[str, Any] = {
        "app_url": "http://test",
        "app_user": None,
        "app_email": None,
        "app_password": None,
        "poll_interval": 0.01,
        "turn_timeout": 5.0,
        "run_timeout": 1.0,
        "workflow_timeout": 1.0,
    }
    defaults.update(overrides)
    return ConsoleConfig(**defaults)


async def test_login_is_a_noop_with_auth_off() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        await client.login()
    assert fake.calls == []


@pytest.mark.parametrize(
    ("token", "sent"), [("s3cret", "Bearer s3cret"), ("", None), (None, None)]
)
async def test_the_app_token_goes_out_as_a_bearer_header(
    token: str | None, sent: str | None
) -> None:
    seen: list[str | None] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"id": str(uuid4())})

    config = _config(app_token=token)
    async with AppClient(config, transport=httpx.MockTransport(answer)) as client:
        await client.create_project("p")
    assert seen == [sent]


async def test_send_folds_text_tools_and_tokens() -> None:
    fake = FakeApp()
    tokens = TokenTotals(input=10, output=20, cache_read=1, cache_write=2)
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(
            session_id,
            [
                FakeTurn(
                    text="hello world",
                    tool_calls=["snakemake"],
                    tokens=tokens,
                )
            ],
        )
        result = await client.send(session_id, "hi")

    assert result.status == "complete"
    assert result.text == "hello world"
    assert result.tool_calls == ["snakemake"]
    assert result.tokens == tokens


async def test_send_raises_turn_timeout_when_the_turn_never_settles() -> None:
    fake = FakeApp()
    config = _config(turn_timeout=0.05)
    async with AppClient(config, transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.hang_next_events(session_id)
        with pytest.raises(TurnTimeout):
            await client.send(session_id, "hi")


async def test_wait_for_resume_ignores_known_ids_and_returns_new_one() -> None:
    fake = FakeApp()
    config = _config(poll_interval=0.01, run_timeout=1.0)
    async with AppClient(config, transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])

        old_run = uuid4()
        fake.script(
            session_id,
            [
                FakeTurn(
                    text="assistant reply to the old run",
                    event="Study verdict: pass (submission 1)",
                    run_ids=[old_run],
                )
            ],
        )
        known = await client.message_ids(session_id)
        assert len(known) == 2  # the old event row plus its assistant row

        new_run = uuid4()
        fake.script(
            session_id,
            [
                FakeTurn(
                    text="assistant reply to the new run",
                    event="Study verdict: pass (submission 2)",
                    run_ids=[new_run],
                )
            ],
        )
        text, run_ids, turn = await client.wait_for_resume(session_id, known)

    # Event text and assistant reply text must not be confused.
    assert text == "Study verdict: pass (submission 2)"
    assert turn.text == "assistant reply to the new run"
    assert run_ids == [new_run]


async def test_wait_for_resume_calls_on_poll_and_skips_the_wake() -> None:
    fake = FakeApp()
    run_id = uuid4()
    config = _config(run_timeout=2.0)
    polls = 0

    async def on_poll() -> None:
        # The first poll saw the wake alone, only now does the run settle.
        nonlocal polls
        polls += 1
        fake.release_resume(
            session_id,
            FakeTurn(
                text="results",
                event="Study verdict: pass (submission 1)",
                run_ids=[run_id],
            ),
        )

    async with AppClient(config, transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        known = await client.message_ids(session_id)
        fake.release_resume(
            session_id,
            FakeTurn(
                text="noted the failure", event="Run x: a job failed, still RUNNING"
            ),
        )
        text, run_ids, turn = await client.wait_for_resume(
            session_id, known, on_poll=on_poll
        )

    assert text.startswith("Study verdict: pass")
    assert turn.text == "results"
    assert run_ids == [run_id]
    assert polls == 1


async def test_wait_for_resume_raises_resume_timeout_when_nothing_arrives() -> None:
    fake = FakeApp()
    config = _config(poll_interval=0.01, run_timeout=0.05)
    async with AppClient(config, transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        with pytest.raises(ResumeTimeout):
            await client.wait_for_resume(session_id, set())


async def test_study_is_none_before_a_study_and_the_view_after() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        assert await client.study(session_id) is None
        fake.studies[session_id] = {"stage": "pre-bundle", "specs": {"topic": "x"}}
        study = await client.study(session_id)
    assert study is not None
    assert study["specs"] == {"topic": "x"}


async def test_create_session_returns_the_full_row() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = uuid4()
        row = await client.create_session(
            project_id,
            "s",
            model_overrides={"chat": "claude"},
            instructions="be terse",
        )

    assert row["name"] == "s"
    assert row["node_models"] == {"chat": "claude"}
    assert row["project_id"] == str(project_id)
    assert json.loads(fake.last_request_body)["instructions"] == "be terse"
    assert "created_at" in row
    assert "updated_at" in row


async def test_create_session_omits_name_key_entirely_when_none() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        await client.create_session(uuid4())

    body = json.loads(fake.last_request_body)
    assert "name" not in body


async def test_list_projects_returns_the_data_array() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = await client.create_project("p")

        rows = await client.list_projects()

    assert {row["id"] for row in rows} == {str(project_id)}
    # The app's page default of 100 would truncate the dialog's select.
    assert fake.last_request_params["limit"] == "500"


async def test_run_returns_the_run_detail_and_404s_when_unknown() -> None:
    fake = FakeApp()
    run_id = uuid4()
    fake.set_run_status(run_id, "success")
    async with AppClient(_config(), transport=fake.transport) as client:
        body = await client.run(str(run_id))
        assert body["status"] == "success"

        with pytest.raises(AppError) as exc_info:
            await client.run(str(uuid4()))
    assert exc_info.value.status == 404


async def test_send_folds_charts_calls_and_report_refs() -> None:
    fake = FakeApp()
    charts = [
        chart_ref_part("e1", title="first"),
        chart_part(title="second"),
        chart_ref_part("e2", title="third"),
    ]
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(
            session_id,
            [
                FakeTurn(
                    text="drawn",
                    tool_calls=["plot_network"],
                    charts=charts,
                    report_ids=["11111111-1111-1111-1111-111111111111"],
                )
            ],
        )
        turn = await client.send(session_id, "chart it")

    assert turn.charts == charts
    assert turn.report_ids == ["11111111-1111-1111-1111-111111111111"]
    assert [call.name for call in turn.calls] == ["plot_network"]
    assert turn.calls[0].id


_ASK_PART = {
    "type": "ask",
    "questions": [
        {
            "id": "q1",
            "kind": "choice",
            "key": "scope",
            "question": "Which scope?",
            "options": [
                {"value": "eu", "label": "Europe"},
                {"value": "de", "label": "Germany"},
            ],
        },
        {"id": "q2", "kind": "text", "key": "note", "question": "Anything else?"},
    ],
}


async def _session_with_ask(
    fake: FakeApp, client: AppClient
) -> tuple[UUID, list[dict[str, Any]]]:
    """A session with two exchanges, the first assistant turn asking."""
    session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
    fake.script(
        session_id,
        [
            FakeTurn(
                text="which?",
                parts=[{"type": "text", "text": "which?"}, _ASK_PART],
            ),
            FakeTurn(text="done"),
        ],
    )
    await client.send(session_id, "start")
    await client.send(
        session_id, "eu", answers=[{"question_id": "q1", "values": ["eu"]}]
    )
    return session_id, await client.messages(session_id)


async def test_ask_parts_fold_into_asks() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(
            session_id,
            [
                FakeTurn(
                    text="which?", parts=[{"type": "text", "text": "which?"}, _ASK_PART]
                )
            ],
        )
        turn = await client.send(session_id, "hi")

    assert [(a.id, a.key, a.kind, a.question, a.options) for a in turn.asks] == [
        ("q1", "scope", "choice", "Which scope?", ["eu", "de"]),
        ("q2", "note", "text", "Anything else?", []),
    ]


async def test_answers_reach_the_posted_body_and_the_user_row() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id, rows = await _session_with_ask(fake, client)

    answers = [{"question_id": "q1", "values": ["eu"]}]
    assert fake.posted[session_id] == [("start", []), ("eu", answers)]
    answer_parts = [p for p in rows[2]["parts"]["parts"] if p["type"] == "answer"]
    assert [(p["question_id"], p["key"], p["values"]) for p in answer_parts] == [
        ("q1", "scope", ["eu"])
    ]


async def test_an_answer_to_an_unknown_question_is_rejected() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id, _rows = await _session_with_ask(fake, client)
        posted = list(fake.posted[session_id])
        with pytest.raises(AppError, match="unknown question 'nope'"):
            await client.send(
                session_id, "x", answers=[{"question_id": "nope", "values": ["a"]}]
            )

    assert fake.posted[session_id] == posted


async def test_fork_copies_the_prefix_only() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id, rows = await _session_with_ask(fake, client)
        forked = await client.fork_session(session_id, UUID(rows[2]["id"]))
        new_id = UUID(forked["session"]["id"])
        copied = await client.messages(new_id)

    assert [r["role"] for r in copied] == ["user", "assistant", "user"]
    assert fake.forks == [(session_id, UUID(rows[2]["id"]), new_id)]
    assert new_id != session_id
    assert forked["project"]["id"]
    assert len(fake.messages[session_id]) == 4


async def test_fork_session_raises_app_error_for_an_unknown_message() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        with pytest.raises(AppError) as excinfo:
            await client.fork_session(session_id, uuid4())
    assert excinfo.value.status == 404


async def test_fork_session_raises_turn_in_progress_on_409() -> None:
    fake = FakeApp()
    async with AppClient(
        _config(turn_timeout=0.05), transport=fake.transport
    ) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.hang_next_events(session_id)
        with pytest.raises(TurnTimeout):
            await client.send(session_id, "hi")
        user_id = UUID(fake.messages[session_id][0]["id"])
        with pytest.raises(TurnInProgress):
            await client.fork_session(session_id, user_id)


async def test_wait_network_polls_the_listing_until_the_entry_is_ready(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.network_polls_needed = 2
    network = tmp_path / "net.nc"
    network.write_bytes(b"\x89HDF-fake")
    config = _config(poll_interval=0.01, workflow_timeout=1.0)
    async with AppClient(config, transport=fake.transport) as client:
        project_id = uuid4()
        entry = await client.upload_network(project_id, network)
        ready = await client.wait_network(project_id, entry["name"])

    assert [upload[:2] for upload in fake.uploads] == [(project_id, "net.nc")]
    assert (entry["state"], entry["name"]) == ("converting", "net")
    assert ready["state"] == "ready"
    assert ready["name"] == "net"


async def test_wait_network_raises_task_failed_with_the_entry_error(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.failing_networks["net"] = "boom"
    network = tmp_path / "net.nc"
    network.write_bytes(b"x")
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = uuid4()
        await client.upload_network(project_id, network)
        with pytest.raises(TaskFailed, match="boom"):
            await client.wait_network(project_id, "net")


async def test_wait_network_times_out_while_the_entry_stays_converting(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.network_polls_needed = 10_000
    network = tmp_path / "net.nc"
    network.write_bytes(b"x")
    config = _config(poll_interval=0.01, workflow_timeout=0.05)
    async with AppClient(config, transport=fake.transport) as client:
        project_id = uuid4()
        await client.upload_network(project_id, network)
        with pytest.raises(AppError, match="408"):
            await client.wait_network(project_id, "net")


async def test_upload_network_retries_the_task_backends_boot_503(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.uploads_starting = 2
    network = tmp_path / "net.nc"
    network.write_bytes(b"\x89HDF-fake")
    config = _config(poll_interval=0.01, app_boot_timeout=2.0)
    async with AppClient(config, transport=fake.transport) as client:
        entry = await client.upload_network(uuid4(), network)

    assert entry["state"] == "converting"
    assert len(fake.uploads) == 1
    assert fake.uploads_starting == 0


async def test_upload_network_gives_up_on_a_503_past_the_boot_timeout(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.uploads_starting = 100
    network = tmp_path / "net.nc"
    network.write_bytes(b"\x89HDF-fake")
    config = _config(poll_interval=0.01, app_boot_timeout=0.05)
    async with AppClient(config, transport=fake.transport) as client:
        with pytest.raises(AppError, match="503"):
            await client.upload_network(uuid4(), network)


async def test_board_reads_the_figures_of_one_scope() -> None:
    fake = FakeApp()
    fake.set_board("results", "n.nc", [("e1", "dispatch", "Dispatch")])
    async with AppClient(_config(), transport=fake.transport) as client:
        board = await client.board(uuid4(), "results", "n.nc")
    assert board["figures"][0]["entry_id"] == "e1"
    assert board["figures"][0]["definition"]["source"] == "dispatch"
    assert fake.last_request_params == {"scope_id": "n.nc"}


async def test_send_waits_out_a_turn_held_queued_for_three_polls() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="at last", queued_polls=3)])
        result = await client.send(session_id, "hi")

    assert result.status == "complete"
    assert result.text == "at last"
    views = [path for method, path in fake.calls if method == "GET"]
    assert len(views) >= 4


async def test_live_message_id_is_the_last_open_message_and_none_when_settled() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        assert await client.live_message_id(session_id) is None
        fake.script(session_id, [FakeTurn(text="x", queued_polls=5)])
        message_id = await client.post_message(session_id, "hi")
        assert await client.live_message_id(session_id) == message_id


async def test_post_message_409_waits_for_the_live_message_then_retries_once() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="first", queued_polls=2)])
        live = await client.post_message(session_id, "one")
        fake.script(session_id, [FakeTurn(text="second")])
        with pytest.raises(TurnInProgress):
            await client.post_message(session_id, "two")
        assert await client.live_message_id(session_id) == live
        await client.wait_for_turn(session_id, live)
        turn = await client.send(session_id, "two")

    assert turn.text == "second"


async def test_resume_is_found_only_once_its_paired_reply_is_terminal() -> None:
    event: dict[str, Any] = {
        "id": str(uuid4()),
        "role": "event",
        "status": "complete",
        "parts": {
            "version": 1,
            "parts": [{"type": "text", "text": "Study verdict: pass (submission 1)"}],
        },
    }

    def reply(status: str) -> dict[str, Any]:
        return {
            "id": str(uuid4()),
            "role": "assistant",
            "status": status,
            "parts": {"version": 1, "parts": [{"type": "text", "text": "ok"}]},
        }

    for status in ("queued", "streaming"):
        assert _find_resume([event, reply(status)], set()) is None
    found = _find_resume([event, reply("complete")], set())
    assert found is not None
    assert found[2].text == "ok"


async def test_delete_project_and_session_remove_them_and_treat_404_as_gone() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = await client.create_project("p")
        session_id = UUID((await client.create_session(project_id, "s"))["id"])

        await client.delete_project(project_id)
        await client.admin_delete_session(session_id)
        await client.delete_project(project_id)
        await client.admin_delete_session(session_id)

    assert project_id not in fake.projects
    assert session_id not in fake.sessions


async def test_has_admin_probes_one_row_and_follows_the_account() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        assert await client.has_admin() is True
        assert fake.last_request_params["limit"] == "1"
        fake.admin = False
        assert await client.has_admin() is False


def _auth_config(**overrides: Any) -> ConsoleConfig:
    return _config(
        app_user="alice",
        app_email="alice@example.com",
        app_password="secret",
        **overrides,
    )


def _logins(fake: FakeApp) -> int:
    return fake.calls.count(("POST", "/api/v1/auth/login"))


async def test_concurrent_401s_make_exactly_one_login() -> None:
    fake = FakeApp()
    fake.require_auth = True

    async def slow_handler(request: httpx.Request) -> httpx.Response:
        # Yield first, so all five requests are in flight before any answer.
        await asyncio.sleep(0.01)
        return await fake.handler(request)

    transport = httpx.MockTransport(slow_handler)
    async with AppClient(_auth_config(), transport=transport) as client:
        await client.create_project("s")
        before = _logins(fake)
        fake.expire_session()
        results = await asyncio.gather(*(client.list_projects() for _ in range(5)))
    assert all(len(rows) == 1 for rows in results)
    assert _logins(fake) == before + 1


async def test_a_persistent_401_raises_after_one_relogin() -> None:
    fake = FakeApp()
    fake.require_auth = True
    fake.setup_done = True
    login = fake._login

    def login_then_expire() -> httpx.Response:
        response = login()
        fake.expire_session()
        return response

    fake._login = login_then_expire
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        with pytest.raises(AppError) as excinfo:
            await client.list_projects()
    assert excinfo.value.status == 401
    # The lazy first login, then exactly one re-login.
    assert _logins(fake) == 2


async def test_stream_session_relogs_in_and_yields_frames() -> None:
    fake = FakeApp()
    fake.require_auth = True
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="hello")])
        before = _logins(fake)
        fake.expire_session()
        async with client.stream_session(session_id) as frames:
            await client.post_message(session_id, "hi")
            event, _ = await anext(frames)
    assert event
    assert _logins(fake) == before + 1


async def test_version_keeps_the_model_catalogue_after_an_expired_session() -> None:
    fake = FakeApp()
    fake.require_auth = True
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        assert (await client.version())["agent_models"] == fake.agent_models
        fake.expire_session()
        assert (await client.version())["agent_models"] == fake.agent_models


async def test_login_works_with_a_password_setup_refuses_as_too_short() -> None:
    fake = FakeApp()
    fake.require_auth = True
    fake._setup = lambda: httpx.Response(422, json={"detail": "too short"})
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        await client.list_projects()
    assert _logins(fake) == 1


async def test_a_refused_setup_is_the_error_when_the_login_fails_too() -> None:
    fake = FakeApp()
    fake.require_auth = True
    fake._setup = lambda: httpx.Response(422, json={"detail": "too short"})
    fake._login = lambda: httpx.Response(401, json={"detail": "Bad credentials"})
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        with pytest.raises(AppError) as excinfo:
            await client.list_projects()
    assert excinfo.value.status == 422


async def test_has_admin_raises_on_a_wrong_password_instead_of_reading_no_admin() -> (
    None
):
    fake = FakeApp()
    fake.require_auth = True
    fake.setup_done = True
    fake._login = lambda: httpx.Response(401, json={"detail": "Bad credentials"})
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        with pytest.raises(AppError) as excinfo:
            await client.has_admin()
    assert excinfo.value.status == 401


@pytest.mark.parametrize("status", [403, 404])
async def test_has_admin_is_false_on_403_and_404(status: int) -> None:
    fake = FakeApp()
    fake.require_auth = True
    fake.admin_status_override = status
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        assert await client.has_admin() is False


async def test_auth_off_makes_no_login_and_401_raises_without_relogin() -> None:
    fake = FakeApp()
    fake.require_auth = True
    async with AppClient(_config(), transport=fake.transport) as client:
        with pytest.raises(AppError) as excinfo:
            await client.list_projects()
    assert excinfo.value.status == 401
    assert fake.calls == [("GET", "/api/v1/projects/")]


async def test_upload_network_resends_the_whole_file_after_a_relogin(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.require_auth = True
    network = tmp_path / "net.nc"
    payload = b"\x89HDF-fake" * 100
    network.write_bytes(payload)
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        await client.list_projects()
        before = _logins(fake)
        fake.expire_session()
        entry = await client.upload_network(uuid4(), network)
    assert entry["name"] == "net"
    assert _logins(fake) == before + 1
    assert len(fake.uploads) == 1
    assert payload in fake.last_request_body


# Guard: every public client call logs in on its own. A driver seeds the fake
# through a separate, logged-in client and returns the call, made once on a cold
# client and once with its session expired. A method that skips the request seam
# meets a 401.

type _Call = Callable[[AppClient], Awaitable[object]]
type _Driver = Callable[[AppClient, FakeApp, Path], Awaitable[_Call]]


async def _seed_session(seed: AppClient, fake: FakeApp) -> UUID:
    session_id = UUID((await seed.create_session(uuid4(), "s"))["id"])
    fake.script(session_id, [FakeTurn(text="hello")] * 2)
    return session_id


def _on_nothing(call: Callable[[AppClient, Path], Awaitable[object]]) -> _Driver:
    async def drive(_seed: AppClient, _fake: FakeApp, tmp_path: Path) -> _Call:
        return lambda c: call(c, tmp_path)

    return drive


def _on_session(call: Callable[[AppClient, UUID], Awaitable[object]]) -> _Driver:
    async def drive(seed: AppClient, fake: FakeApp, _tmp: Path) -> _Call:
        session_id = await _seed_session(seed, fake)
        return lambda c: call(c, session_id)

    return drive


def _on_project(call: Callable[[AppClient, UUID], Awaitable[object]]) -> _Driver:
    async def drive(seed: AppClient, _fake: FakeApp, _tmp: Path) -> _Call:
        project_id = await seed.create_project("p")
        return lambda c: call(c, project_id)

    return drive


def _on_run(call: Callable[[AppClient, UUID], Awaitable[object]]) -> _Driver:
    async def drive(_seed: AppClient, fake: FakeApp, _tmp: Path) -> _Call:
        run_id = uuid4()
        fake.set_run_status(run_id, "success")
        return lambda c: call(c, run_id)

    return drive


def _on_report(call: Callable[[AppClient, UUID], Awaitable[object]]) -> _Driver:
    async def drive(_seed: AppClient, fake: FakeApp, _tmp: Path) -> _Call:
        report_id = uuid4()
        fake.reports[report_id] = {
            "id": str(report_id),
            "kind": "report",
            "body": {"markdown": "# v1\n"},
        }
        return lambda c: call(c, report_id)

    return drive


def _network_file(tmp_path: Path) -> Path:
    network = tmp_path / "net.nc"
    network.write_bytes(b"\x89HDF-fake")
    return network


async def _stream_one_frame(client: AppClient, session_id: UUID) -> object:
    async with client.stream_session(session_id) as frames:
        await client.post_message(session_id, "hi")
        return await anext(frames)


async def _drive_wait_for_turn(seed: AppClient, fake: FakeApp, _tmp: Path) -> _Call:
    session_id = await _seed_session(seed, fake)
    message_id = await seed.post_message(session_id, "hi")
    return lambda c: c.wait_for_turn(session_id, message_id)


async def _drive_fork_session(seed: AppClient, fake: FakeApp, _tmp: Path) -> _Call:
    session_id = await _seed_session(seed, fake)
    message_id = await seed.post_message(session_id, "hi")
    await seed.wait_for_turn(session_id, message_id)
    return lambda c: c.fork_session(session_id, message_id)


async def _drive_wait_for_resume(seed: AppClient, fake: FakeApp, _tmp: Path) -> _Call:
    session_id = UUID((await seed.create_session(uuid4(), "s"))["id"])
    fake.release_resume(
        session_id, FakeTurn(text="r", event="Study verdict: pass (submission 1)")
    )
    return lambda c: c.wait_for_resume(session_id, set())


async def _drive_wait_network(seed: AppClient, _fake: FakeApp, tmp_path: Path) -> _Call:
    project_id = uuid4()
    await seed.upload_network(project_id, _network_file(tmp_path))
    return lambda c: c.wait_network(project_id, "net")


async def _drive_chart(_seed: AppClient, fake: FakeApp, _tmp: Path) -> _Call:
    fake.set_chart("chart:c@1", "dispatch")
    return lambda c: c.chart(uuid4(), "chart:c@1")


async def _drive_board(_seed: AppClient, fake: FakeApp, _tmp: Path) -> _Call:
    fake.set_board("results", "n.nc", [("e1", "dispatch", "Dispatch")])
    return lambda c: c.board(uuid4(), "network", "n.nc")


_DRIVERS: dict[str, _Driver] = {
    "create_project": _on_nothing(lambda c, _: c.create_project("p")),
    "require_workflow": _on_project(lambda c, p: c.require_workflow(p)),
    "create_session": _on_nothing(lambda c, _: c.create_session(uuid4(), "s")),
    "post_message": _on_session(lambda c, s: c.post_message(s, "hi")),
    "fork_session": _drive_fork_session,
    "session_cost": _on_session(lambda c, s: c.session_cost(s)),
    "session_view": _on_session(lambda c, s: c.session_view(s)),
    "stream_session": _on_session(_stream_one_frame),
    "messages": _on_session(lambda c, s: c.messages(s)),
    "live_message_id": _on_session(lambda c, s: c.live_message_id(s)),
    "wait_for_turn": _drive_wait_for_turn,
    "send": _on_session(lambda c, s: c.send(s, "hi")),
    "has_admin": _on_nothing(lambda c, _: c.has_admin()),
    "delete_project": _on_project(lambda c, p: c.delete_project(p)),
    "admin_delete_session": _on_session(lambda c, s: c.admin_delete_session(s)),
    "wait_for_resume": _drive_wait_for_resume,
    "message_ids": _on_session(lambda c, s: c.message_ids(s)),
    "study": _on_session(lambda c, s: c.study(s)),
    "report": _on_report(lambda c, r: c.report(uuid4(), str(r))),
    "board": _drive_board,
    "chart": _drive_chart,
    "upload_network": _on_nothing(
        lambda c, t: c.upload_network(uuid4(), _network_file(t))
    ),
    "wait_network": _drive_wait_network,
    "run": _on_run(lambda c, r: c.run(str(r))),
    "run_cost": _on_run(lambda c, r: c.run_cost(r)),
    "run_status": _on_run(lambda c, r: c.run_status(r)),
    "run_config": _on_run(lambda c, r: c.run_config(r)),
    "list_projects": _on_nothing(lambda c, _: c.list_projects()),
    "graph_definition": _on_nothing(lambda c, _: c.graph_definition()),
    "version": _on_nothing(lambda c, _: c.version()),
}

# Public calls the fake cannot serve yet, each with the reason.
_UNDRIVEN: dict[str, str] = {
    "cancel_run": "FakeApp has no run cancel route",
}


def test_every_public_client_call_has_a_cold_client_driver() -> None:
    public = {
        name
        for name, member in inspect.getmembers(AppClient, inspect.isfunction)
        if not name.startswith("_") and name != "login"
    }
    assert public == set(_DRIVERS) | set(_UNDRIVEN)
    assert not set(_DRIVERS) & set(_UNDRIVEN)


@pytest.mark.parametrize("name", sorted(_DRIVERS))
async def test_every_public_client_call_logs_in_cold_and_after_an_expired_session(
    name: str, tmp_path: Path
) -> None:
    fake = FakeApp()
    fake.require_auth = True
    fake.setup_done = True
    async with AppClient(_auth_config(), transport=fake.transport) as seed:
        call = await _DRIVERS[name](seed, fake, tmp_path)
    fake.calls.clear()
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        await call(client)
        assert fake.calls[:2] == [
            ("POST", "/api/v1/auth/setup"),
            ("POST", "/api/v1/auth/login"),
        ]
        assert _logins(fake) == 1
        fake.expire_session()
        await call(client)
    assert _logins(fake) == 2


def test_cost_of_reads_the_cost_block_and_converts_to_eur() -> None:
    view = {
        "messages": [],
        "cost": {"amount": 1_500_000, "currency": "EUR", "unpriced": ["gpt-x"]},
    }
    cost = cost_of(view)
    assert cost == AppCost(amount=1_500_000, currency="EUR", unpriced=["gpt-x"])
    assert cost.eur == pytest.approx(1.5)


def test_cost_of_is_none_when_the_app_sends_no_block() -> None:
    assert cost_of({"messages": []}) is None


async def test_consultant_text_lists_each_question_with_its_options() -> None:
    from console.evals.base import consultant_text

    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(
            session_id,
            [
                FakeTurn(
                    text="which?", parts=[{"type": "text", "text": "which?"}, _ASK_PART]
                )
            ],
        )
        turn = await client.send(session_id, "hi")

    assert consultant_text(turn).splitlines() == [
        "which?",
        "[question scope: Which scope? | options: eu, de]",
        "[question note: Anything else?]",
    ]
