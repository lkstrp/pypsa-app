"""The generated span fixtures load and describe one session."""

from __future__ import annotations

from tests.helpers.span_fixtures import load_fixture


def test_fixtures_can_share_one_store() -> None:
    content = load_fixture("content")
    metadata = load_fixture("metadata")
    report = load_fixture("report")

    for spans in (content, metadata):
        assert len({s.session_id for s in spans}) == 1
        assert len({s.trace_id for s in spans}) == 8
    for key in ("session_id", "trace_id", "span_id"):
        seen = [
            {getattr(s, key) for s in spans} for spans in (content, metadata, report)
        ]
        assert not seen[0] & seen[1]
        assert not seen[0] & seen[2]
        assert not seen[1] & seen[2]


def test_metadata_messages_carry_no_content() -> None:
    def chat_messages(name: str) -> str:
        spans = load_fixture(name)  # type: ignore[arg-type]
        return "".join(
            s.attributes.get("gen_ai.input.messages", "")
            for s in spans
            if s.name.startswith("chat")
        )

    assert "Set up a Germany 2030 study." in chat_messages("content")
    assert "Set up a Germany 2030 study." not in chat_messages("metadata")
    assert all(
        "pypsa_app.prompt_kind" not in s.attributes for s in load_fixture("metadata")
    )
