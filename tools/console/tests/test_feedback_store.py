"""The feedback store: reports and their screenshots."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from console.store.db import open_db
from console.store.feedback import FeedbackStore, _image_url
from console.store.reports import FeedbackImage, FeedbackIn

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PNG = b"\x89PNG-bytes"
JPG = b"\xff\xd8jpeg-bytes"


def _report(
    kind: str = "bug",
    *,
    service: str = "svc",
    session_id: str | None = None,
    images: int = 0,
    extra: dict[str, Any] | None = None,
    reporter: str | None = None,
) -> FeedbackIn:
    return FeedbackIn.model_validate(
        {
            **(extra or {}),
            "kind": kind,
            "comment": "it broke",
            "context": {
                "service_name": service,
                "mode": "server",
                "app_version": "1.0",
                "route": "/",
                "user_agent": "ua",
                "session_id": session_id,
                "reporter": reporter,
            },
            "images": [
                FeedbackImage(
                    name=f"s{i}", media_type="image/png", data=""
                ).model_dump()
                for i in range(images)
            ],
        }
    )


@pytest.fixture
def store(tmp_path: Path) -> Iterator[FeedbackStore]:
    db = open_db(tmp_path / "db.sqlite")
    yield FeedbackStore(db, tmp_path / "feedback")
    db.close()


def test_add_then_get_round_trips(store: FeedbackStore) -> None:
    sid = str(uuid4())
    new_id = store.add(_report(session_id=sid), trusted=True, decoded_images=[])

    row = store.get(new_id)

    assert row is not None
    assert row.id == new_id
    assert row.trusted is True
    assert row.service_name == "svc"
    assert row.session_id == sid
    assert row.seen is False
    assert row.context.service_name == "svc"


def test_add_writes_images_by_media_type(store: FeedbackStore, tmp_path: Path) -> None:
    report = _report(images=2)
    report.images[1].media_type = "image/jpeg"

    new_id = store.add(report, trusted=False, decoded_images=[PNG, JPG])

    first, second = store.image_path(new_id, 0), store.image_path(new_id, 1)
    assert first is not None
    assert second is not None
    assert first.name == f"{new_id}-0.png"
    assert second.name == f"{new_id}-1.jpg"
    assert first.read_bytes() == PNG
    assert second.read_bytes() == JPG
    assert first.parent == tmp_path / "feedback"
    assert store.image_path(new_id, 2) is None
    assert store.image_path("missing", 0) is None
    row = store.get(new_id)
    assert row is not None
    assert row.image_count == 2


def test_list_is_newest_first_and_filters(store: FeedbackStore) -> None:
    a = store.add(_report("bug", service="x"), trusted=True, decoded_images=[])
    b = store.add(_report("idea", service="y"), trusted=False, decoded_images=[])
    c = store.add(_report("bug", service="y"), trusted=False, decoded_images=[])

    assert [r.id for r in store.list()] == [c, b, a]
    assert [r.id for r in store.list(kind="bug")] == [c, a]
    assert [r.id for r in store.list(service_name="y")] == [c, b]
    assert [r.id for r in store.list(trusted=True)] == [a]
    assert [r.id for r in store.list(kind="bug", trusted=False)] == [c]


def test_reporter_round_trips_and_new_rows_are_untriaged(
    store: FeedbackStore,
) -> None:
    named = store.add(
        _report(reporter="a@example.org"), trusted=True, decoded_images=[]
    )
    anon = store.add(_report(), trusted=True, decoded_images=[])

    row = store.get(named)
    assert row is not None
    assert (row.reporter, row.status, row.issue, row.note) == (
        "a@example.org",
        "untriaged",
        None,
        None,
    )
    assert row.context.reporter == "a@example.org"
    other = store.get(anon)
    assert other is not None
    assert other.reporter is None


def test_list_filters_by_status(store: FeedbackStore) -> None:
    a = store.add(_report(), trusted=True, decoded_images=[])
    b = store.add(_report(), trusted=True, decoded_images=[])
    assert store.set_triage(a, status="filed", issue=7, note=None)

    assert [r.id for r in store.list(status="untriaged")] == [b]
    [filed] = store.list(status="filed")
    assert (filed.id, filed.issue) == (a, 7)
    assert store.list(status="dismissed") == []


def test_list_pages_after_the_ordering(store: FeedbackStore) -> None:
    ids = [store.add(_report(), trusted=True, decoded_images=[]) for _ in range(4)]
    newest = ids[::-1]

    assert [r.id for r in store.list(limit=2)] == newest[:2]
    assert [r.id for r in store.list(limit=2, offset=2)] == newest[2:]
    assert [r.id for r in store.list(offset=3)] == newest[3:]
    assert store.list(limit=2, offset=9) == []


def test_set_triage_writes_all_three_and_knows_unknown_ids(
    store: FeedbackStore,
) -> None:
    fid = store.add(_report(), trusted=True, decoded_images=[])

    assert store.set_triage(fid, status="dismissed", issue=None, note="spam")
    row = store.get(fid)
    assert row is not None
    assert (row.status, row.issue, row.note) == ("dismissed", None, "spam")

    assert store.set_triage(fid, status="untriaged", issue=None, note=None)
    row = store.get(fid)
    assert row is not None
    assert (row.status, row.issue, row.note) == ("untriaged", None, None)

    assert not store.set_triage("nope", status="filed", issue=1, note=None)


def test_set_seen(store: FeedbackStore) -> None:
    new_id = store.add(_report(), trusted=False, decoded_images=[])

    assert store.set_seen(new_id, seen=True) is True
    row = store.get(new_id)
    assert row is not None
    assert row.seen is True
    assert store.set_seen(new_id, seen=False) is True
    assert store.set_seen("missing", seen=True) is False


def test_delete_removes_row_and_files(store: FeedbackStore) -> None:
    new_id = store.add(_report(images=1), trusted=False, decoded_images=[PNG])
    path = store.image_path(new_id, 0)
    assert path is not None
    assert path.exists()

    assert store.delete(new_id) is True

    assert store.get(new_id) is None
    assert not path.exists()
    assert store.delete(new_id) is False


def test_unseen_count_ignores_seen_reports(store: FeedbackStore) -> None:
    first = store.add(_report(), trusted=False, decoded_images=[])
    store.add(_report(), trusted=False, decoded_images=[])
    assert store.unseen_count() == 2

    store.set_seen(first, seen=True)

    assert store.unseen_count() == 1


def test_image_url_quotes_the_id() -> None:
    assert _image_url("a/b c", 2) == "/api/inbox/a%2Fb%20c/images/2"


ASSISTANT = {
    "message_id": "6f0c1c2e-8a43-4f0e-9d53-0a1b2c3d4e5f",
    "tool_calls": [
        {"name": "run_query", "args": '{"q": 1}', "error": None},
        {"name": "open_map", "args": "{}", "error": "boom"},
    ],
}


def test_origin_and_assistant_context_persist_in_list_and_detail(
    store: FeedbackStore,
) -> None:
    report = _report(
        extra={"origin": "assistant", "diagnostics": {"assistant": ASSISTANT}}
    )
    new_id = store.add(report, trusted=True, decoded_images=[])

    detail = store.get(new_id)
    [listed] = store.list()

    assert detail is not None
    assert detail.origin == "assistant"
    assert listed.origin == "assistant"
    assert detail.diagnostics.assistant is not None
    assert str(detail.diagnostics.assistant.message_id) == ASSISTANT["message_id"]
    assert [c.model_dump() for c in detail.diagnostics.assistant.tool_calls] == (
        ASSISTANT["tool_calls"]
    )


def test_a_report_without_origin_or_assistant_still_works(store: FeedbackStore) -> None:
    new_id = store.add(_report(), trusted=True, decoded_images=[])

    detail = store.get(new_id)

    assert detail is not None
    assert detail.origin is None
    assert detail.diagnostics.assistant is None
