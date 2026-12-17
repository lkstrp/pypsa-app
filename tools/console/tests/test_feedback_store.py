"""The feedback store: reports and their screenshots."""

from __future__ import annotations

from typing import TYPE_CHECKING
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
) -> FeedbackIn:
    return FeedbackIn.model_validate(
        {
            "kind": kind,
            "comment": "it broke",
            "context": {
                "service_name": service,
                "mode": "server",
                "app_version": "1.0",
                "route": "/",
                "user_agent": "ua",
                "session_id": session_id,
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
