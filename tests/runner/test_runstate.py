"""The run-state rules, as tables over `decide_state` and `resolve_reason`."""

from __future__ import annotations

import ast
import inspect

import pytest

from runner import _runstate as runstate
from runner._runstate import (
    HEARTBEAT_STALE,
    REASON_NEVER_STARTED,
    REASON_UNREADABLE_EXIT,
    Facts,
    Verdict,
    decide_state,
    resolve_reason,
)

FRESH = HEARTBEAT_STALE - 1
STALE = HEARTBEAT_STALE + 1


@pytest.mark.parametrize(
    ("facts", "need"),
    [
        (Facts(), "exit"),
        (Facts(exit_text=None), "cancelled"),
        (Facts(exit_text=""), "cancelled"),
        (Facts(exit_text=" \n"), "cancelled"),
        (Facts(exit_text=None, cancelled=False), "heartbeat"),
        (Facts(exit_text=None, cancelled=False, heartbeat_age=STALE), "alive"),
        (Facts(exit_text=None, cancelled=False, heartbeat_age=None), "alive"),
        (
            Facts(exit_text=None, cancelled=False, heartbeat_age=STALE, alive=False),
            "exit_after",
        ),
        (
            Facts(exit_text=None, cancelled=False, heartbeat_age=None, alive=False),
            "exit_after",
        ),
    ],
    ids=[
        "nothing",
        "no-exit-file",
        "empty-exit",
        "blank-exit",
        "not-cancelled",
        "stale-heartbeat",
        "no-heartbeat",
        "stale-dead",
        "no-heartbeat-dead",
    ],
)
def test_partial_facts_need_the_next_probe(facts: Facts, need: str) -> None:
    assert decide_state(facts) == need


@pytest.mark.parametrize(
    ("facts", "verdict"),
    [
        (Facts(exit_text="0\n"), Verdict("exited", exit_code=0)),
        (Facts(exit_text="137"), Verdict("exited", exit_code=137)),
        (Facts(exit_text="-15"), Verdict("exited", exit_code=-15)),
        (Facts(exit_text=" 2\n"), Verdict("exited", exit_code=2)),
        (Facts(exit_text="garbage"), Verdict("exited", unreadable_exit=True)),
        (Facts(exit_text="1\0"), Verdict("exited", unreadable_exit=True)),
        (Facts(exit_text=None, cancelled=True), Verdict("exited")),
        (
            Facts(exit_text=None, cancelled=False, heartbeat_age=FRESH),
            Verdict("running"),
        ),
        (
            Facts(exit_text=None, cancelled=False, heartbeat_age=STALE, alive=True),
            Verdict("queued"),
        ),
        (
            Facts(exit_text=None, cancelled=False, heartbeat_age=None, alive=True),
            Verdict("queued"),
        ),
        (
            Facts(
                exit_text=None,
                cancelled=False,
                heartbeat_age=STALE,
                alive=False,
                exit_after_text=None,
            ),
            Verdict("exited"),
        ),
        (
            Facts(
                exit_text=None,
                cancelled=False,
                heartbeat_age=None,
                alive=False,
                exit_after_text=None,
            ),
            Verdict("exited", never_started=True),
        ),
        (
            Facts(
                exit_text=None,
                cancelled=False,
                heartbeat_age=None,
                alive=False,
                exit_after_text="1\n",
            ),
            Verdict("exited", exit_code=1),
        ),
        (
            Facts(
                exit_text=None,
                cancelled=False,
                heartbeat_age=None,
                alive=False,
                exit_after_text="",
            ),
            Verdict("exited", never_started=True),
        ),
        (
            Facts(
                exit_text=None,
                cancelled=False,
                heartbeat_age=STALE,
                alive=False,
                exit_after_text="1",
            ),
            Verdict("exited", exit_code=1),
        ),
        (
            Facts(
                exit_text=None,
                cancelled=False,
                heartbeat_age=None,
                alive=False,
                exit_after_text="garbage",
            ),
            Verdict("exited", unreadable_exit=True),
        ),
    ],
    ids=[
        "exit-code",
        "exit-code-killed",
        "exit-code-of-a-signal",
        "exit-code-padded",
        "unreadable-exit",
        "unreadable-torn-exit",
        "cancelled",
        "fresh-heartbeat",
        "stale-alive",
        "no-heartbeat-alive",
        "stale-dead",
        "never-started",
        "exit-after-dead",
        "exit-after-blank",
        "exit-after-stale",
        "exit-after-garbage",
    ],
)
def test_full_facts_give_a_verdict(facts: Facts, verdict: Verdict) -> None:
    assert decide_state(facts) == verdict


@pytest.mark.parametrize(
    ("verdict", "text", "reason"),
    [
        (Verdict("running"), "oom", None),
        (Verdict("queued"), "oom", None),
        (Verdict("exited", exit_code=1), None, None),
        (Verdict("exited", exit_code=1), " \n", None),
        (Verdict("exited", exit_code=1), "oom\n", "oom"),
        (Verdict("exited", never_started=True), None, REASON_NEVER_STARTED),
        (Verdict("exited", never_started=True), "oom", REASON_NEVER_STARTED),
        (Verdict("exited", unreadable_exit=True), None, REASON_UNREADABLE_EXIT),
        (Verdict("exited", unreadable_exit=True), "", REASON_UNREADABLE_EXIT),
        (Verdict("exited", unreadable_exit=True), "oom", "oom"),
    ],
    ids=[
        "running",
        "queued",
        "no-file",
        "blank-file",
        "file-text",
        "never-started",
        "never-started-beats-file",
        "unreadable-no-file",
        "unreadable-empty-file",
        "unreadable-keeps-file",
    ],
)
def test_resolve_reason(verdict: Verdict, text: str | None, reason: str | None) -> None:
    assert resolve_reason(verdict, text) == reason


def test_does_not_import_the_transport() -> None:
    tree = ast.parse(inspect.getsource(runstate))
    imported = {
        node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert not any(name and name.startswith("runner._transport") for name in imported)
