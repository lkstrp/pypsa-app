"""A study on the fixture model, bound to the packed template.

The fixture manifest declares the profiled spec key `countries`, so the study settles
the core keys plus that one and must still pass.
"""

import json
from typing import Any

import httpx

from tests.integration.helpers import (
    OPEN_MESSAGE_STATUSES,
    POLL_INTERVAL,
    RUN_TIMEOUT,
    TOOL_TIMEOUT,
    create_session,
    ensure_workflow,
    run_turn,
    session_messages,
    tool_result,
)
from tests.support.waiting import wait_for

# fakellm has no YAML parser, so each payload is JSON.
SPECS = {
    "question": (
        "Does the fixture workflow produce its output?",
        "the user's framing, kept verbatim",
    ),
    "model": ("fixture-workflow", "the project is bound to the fixture model"),
    "countries": ("all", "the fixture covers no country in particular"),
    "scenarios": (None, "one case, no comparison"),
    "policy": (None, "no policy in scope"),
    "extraction": ("the output file", "the artifact that answers the question"),
    "notes": (["the run must complete"], "the user wants a green run"),
}

BUNDLE = json.dumps(
    {
        "model": "fixture-workflow",
        "version_anchor": {"ref": "abc123", "date": "2026-01-01"},
        # The fixture's output is a text file, which never becomes a network record.
        "invocation": {"replace_verify_networks": []},
        "changes": [
            {
                "key": "fail",
                "value": False,
                "justified_by": {"book": "specs", "card": "notes"},
            }
        ],
    }
)


def _message_text(message: dict[str, Any]) -> str:
    return "".join(
        part["text"] for part in message["parts"]["parts"] if part["type"] == "text"
    )


def _move(api: httpx.Client, session_id: str, target: str, handover: str = "") -> None:
    """Take the `Next` edge to `target`, then wait out the handover turn it queues."""
    turn = run_turn(
        api, session_id, f"!next {target}\n{handover}".rstrip(), timeout=TOOL_TIMEOUT
    )
    assert turn.status == "complete", turn
    # The move ends the turn at once, so the model never echoes the result.
    assert [call["name"] for call in turn.tool_calls] == [target], turn

    def idle() -> bool | None:
        messages = session_messages(api, session_id)
        return not any(m["status"] in OPEN_MESSAGE_STATUSES for m in messages) or None

    wait_for(
        idle,
        timeout=TOOL_TIMEOUT,
        interval=POLL_INTERVAL,
        message=lambda: f"the handover turn on {target} did not settle",
    )


def test_the_fixture_model_runs_a_study_to_a_passing_verdict(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    ensure_workflow(api, project)
    session_id = create_session(api, project["id"])["id"]

    _move(api, session_id, "study_scope")

    for key, (value, why) in SPECS.items():
        entry = json.dumps({"value": value, "why": why})
        turn = run_turn(
            api, session_id, f"!settle {key}\n{entry}", timeout=TOOL_TIMEOUT
        )
        assert turn.status == "complete", turn
        assert "[FAIL]" not in turn.text, turn.text

    turn = run_turn(api, session_id, "!check", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    checked = tool_result(turn)
    assert checked["stage"] == "pre-bundle", checked
    assert checked["passed"], checked

    # The specs pass, so the scope step hands over to the bundle step.
    _move(api, session_id, "study_bundle")

    turn = run_turn(api, session_id, f"!bundle\n{BUNDLE}", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    assert "[FAIL]" not in turn.text, turn.text

    turn = run_turn(api, session_id, "!review", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    assert tool_result(turn)["report"]["outcome"] == "reviewed", turn

    turn = run_turn(api, session_id, "!submit", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    # submit_bundle halts on its run: the turn ends on the notice, not an echo.
    assert [call["name"] for call in turn.tool_calls] == ["submit_bundle"], turn
    assert turn.text.startswith("Waiting on "), turn.text
    listed = api.get("/api/v1/runs/", params={"limit": 500})
    assert listed.status_code == 200, listed.text
    (run_id,) = [
        run["id"] for run in listed.json()["data"] if run["project_id"] == project["id"]
    ]

    last: list[str] = []

    def verdict_text() -> str | None:
        messages = session_messages(api, session_id)
        last[:] = [f"{m['role']}:{m['status']}" for m in messages]
        for index, message in enumerate(messages):
            text = _message_text(message)
            if "Bundle verdict:" not in text:
                continue
            reply = next(
                (m for m in messages[index + 1 :] if m["role"] == "assistant"), None
            )
            if reply is not None and reply["status"] not in OPEN_MESSAGE_STATUSES:
                return text
            return None
        return None

    verdict = wait_for(
        verdict_text,
        timeout=RUN_TIMEOUT,
        interval=POLL_INTERVAL,
        message=lambda: (
            f"no settled assistant message followed the bundle verdict in session "
            f"{session_id}, last statuses {last}"
        ),
    )
    assert "Bundle verdict: pass" in verdict, verdict

    # The verdict is in, so the bundle step hands over to the results step.
    _move(api, session_id, "study_results", json.dumps({"run_id": run_id}))

    turn = run_turn(api, session_id, f"!close {run_id}", timeout=TOOL_TIMEOUT)
    assert turn.status == "complete", turn
    assert [call["name"] for call in turn.tool_calls] == ["close_study"], turn
    assert "[FAIL]" not in turn.text, turn.text
