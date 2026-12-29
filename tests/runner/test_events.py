from __future__ import annotations

import dataclasses
import json
import logging
import types
import typing
from datetime import datetime

import pytest

from runner._events import (
    Benchmark,
    Error,
    JobError,
    JobFinished,
    JobInfo,
    JobStarted,
    ParsedEvents,
    Progress,
    Rulegraph,
    RunEvent,
    Sacct,
    Section,
    WorkflowStarted,
    parse_events,
    serialize,
)
from runner.plugin.snakemake_logger_plugin_pypsa_app import EVENT_NAMES
from runner.plugin.snakemake_logger_plugin_pypsa_app.events import (
    EVENT_TYPES,
    FIELD_LIMITS,
    SACCT_LIMITS,
    SECTION_LIMITS,
)
from tests.support.events import (
    TS,
    benchmark,
    error,
    job_finished,
    job_info,
    job_started,
    jsonl,
    progress,
)

JOB_ERROR = JobError(
    ts=TS,
    jobid=3,
    message="Error in rule solve:",
    exception="ValueError: bad",
    traceback="Traceback ...",
    log=["logs/solve.log"],
    external_jobid="5346061_3",
    sections=[Section(kind="rule-log", path="logs/solve.log", size=4, tail="tail")],
    sacct=Sacct(state="FAILED", exit_code="1:0", reason=None),
)

EVENTS = [
    WorkflowStarted(ts=TS, schema_version=1),
    Rulegraph(ts=TS, rulegraph={"nodes": [], "links": []}),
    job_info(1, wildcards={"s": "A"}, log=["a.log"], reason="Missing output"),
    job_started(1, 2),
    job_finished(1, cache="hit"),
    JOB_ERROR,
    progress(1, 2),
    error("boom", exception="ValueError: bad"),
    benchmark(1, s=1.5, io_out=2.0),
]


def _valid(**overrides: object) -> str:
    return json.dumps({**dataclasses.asdict(progress(1, 2)), **overrides}, default=str)


class TestParseEvents:
    def test_valid_lines_parse_to_equal_dataclasses(self):
        parsed = parse_events(jsonl(*EVENTS))
        assert parsed.events == EVENTS
        assert parsed.dropped == 0

    def test_run_event_lists_the_plugin_event_types(self):
        assert typing.get_args(RunEvent) == EVENT_TYPES

    def test_event_names_match_the_run_event_discriminators(self):
        discriminators = {
            typing.get_args(typing.get_type_hints(model)["event"])[0]
            for model in typing.get_args(RunEvent)
        }
        assert discriminators == EVENT_NAMES

    def test_every_kind_is_covered(self):
        assert {type(event) for event in EVENTS} == {
            WorkflowStarted,
            Rulegraph,
            JobInfo,
            JobStarted,
            JobFinished,
            JobError,
            Progress,
            Error,
            Benchmark,
        }

    def test_skips_blank_lines(self):
        parsed = parse_events(f"\n{serialize(progress(1, 2))}\n\n\n")
        assert parsed.events == [progress(1, 2)]
        assert parsed.dropped == 0

    @pytest.mark.parametrize(
        "line",
        [
            pytest.param(_valid(event="nope"), id="unknown-kind"),
            pytest.param(_valid(extra=1), id="unknown-key"),
            pytest.param(
                serialize(JOB_ERROR).replace('"size": 4', '"size": 4, "extra": 1'),
                id="unknown-section-key",
            ),
            pytest.param(_valid(ts="2025-01-01T10:00:00"), id="naive-ts"),
            pytest.param(
                serialize(JOB_ERROR).replace("5346061_3", "1" * 70),
                id="long-external-jobid",
            ),
            pytest.param("[1, 2]", id="non-object"),
            pytest.param("null", id="null"),
            pytest.param("not json at all", id="non-json"),
            pytest.param("[" * 60_000, id="deeply-nested"),
            pytest.param(_valid(event=["progress"]), id="unhashable-kind"),
            pytest.param(_valid(message="x" * 20_000), id="cut-and-invalid"),
        ],
    )
    def test_invalid_line_warns_with_its_number_and_is_skipped(self, caplog, line):
        text = f"{serialize(progress(1, 2))}\n{line}\n{serialize(progress(2, 2))}\n"
        with caplog.at_level(logging.WARNING, logger="runner._events"):
            parsed = parse_events(text)
        assert parsed.events == [progress(1, 2), progress(2, 2)]
        assert parsed.dropped == 1
        assert "Skipped 1 invalid event line(s), the first on line 2: " in caplog.text

    def test_many_invalid_lines_give_one_warning(self, caplog):
        text = f"{serialize(progress(1, 2))}\n{_valid(evil=1)}\n" + "x\n" * 500
        with caplog.at_level(logging.WARNING, logger="runner._events"):
            parsed = parse_events(text)
        assert parsed == ParsedEvents([progress(1, 2)], 501)
        [record] = caplog.records
        message = record.getMessage()
        assert "Skipped 501 invalid event line(s), the first on line 2: " in message
        assert "evil" in message

    def test_a_cut_field_is_no_invalid_line(self, caplog):
        cut = serialize(job_info(1, rule="r" * 256))
        with caplog.at_level(logging.WARNING, logger="runner._events"):
            assert parse_events(cut).dropped == 1
            assert caplog.records == []
            assert parse_events(f"{cut}\nx\n").dropped == 2
        [record] = caplog.records
        assert "Skipped 1 invalid event line(s), the first on line 2: " in (
            record.getMessage()
        )

    def test_never_raises_on_malformed_input(self):
        assert parse_events("{not json\n{also not json\n").events == []

    def test_empty_text_returns_empty_list(self):
        assert parse_events("") == ParsedEvents([], 0)


def _padded(size: int, char: str = "x") -> str:
    """An `error` line of exactly `size` UTF-8 bytes, padded inside its message."""
    line = serialize(error(""))
    pad = size - len(line)
    width = len(char.encode())
    text = char * (pad // width) + "x" * (pad % width)
    return line.replace('"message": ""', f'"message": "{text}"')


class TestLineLimit:
    @pytest.mark.parametrize("char", ["x", "é"], ids=["ascii", "multi-byte"])
    def test_a_line_at_the_limit_is_kept(self, char):
        parsed = parse_events(_padded(65_536, char))
        assert [type(event) for event in parsed.events] == [Error]

    @pytest.mark.parametrize("char", ["x", "é"], ids=["ascii", "multi-byte"])
    def test_a_line_over_the_limit_is_skipped_and_counted(self, caplog, char):
        big = _padded(65_537, char)
        text = f"{serialize(job_started(1))}\n{big}\n{serialize(job_started(2))}\n"
        with caplog.at_level(logging.WARNING, logger="runner._events"):
            parsed = parse_events(text)
        assert parsed == ParsedEvents([job_started(1), job_started(2)], 1)
        assert "on line 2" in caplog.text


def _cut(event: RunEvent) -> tuple[typing.Any, int]:
    """The one event `event`'s line parses to, with the count."""
    parsed = parse_events(jsonl(event))
    [kept] = parsed.events
    return kept, parsed.dropped


def _members(hint: typing.Any) -> set[typing.Any]:
    """The members of a union, or the hint alone, without `Literal`s."""
    union = typing.get_origin(hint) in (typing.Union, types.UnionType)
    members = typing.get_args(hint) if union else (hint,)
    return {m for m in members if typing.get_origin(m) is not typing.Literal}


class TestFieldLimits:
    def test_a_long_shellcmd_keeps_its_start(self):
        kept, dropped = _cut(job_info(1, shellcmd="start" + "x" * 20_000))
        assert kept == job_info(1, shellcmd="start" + "x" * 16_379)
        assert dropped == 1

    def test_a_long_traceback_keeps_its_last_line(self):
        long = "x" * 20_000 + "\nValueError: bad"
        kept, dropped = _cut(dataclasses.replace(JOB_ERROR, traceback=long))
        assert len(kept.traceback) == 16_384
        assert kept.traceback.endswith("x\nValueError: bad")
        assert dropped == 1

    def test_a_rule_is_cut_to_its_column(self):
        assert _cut(job_info(1, rule="r" * 255)) == (job_info(1, rule="r" * 255), 0)
        assert _cut(job_info(1, rule="r" * 256)) == (job_info(1, rule="r" * 255), 1)

    def test_long_collections_count_once_each(self):
        kept, dropped = _cut(
            job_info(
                1,
                input=[f"f{i}" for i in range(1_001)],
                resources={f"r{i}": i for i in range(101)},
            )
        )
        assert kept.input == [f"f{i}" for i in range(1_000)]
        assert kept.resources == {f"r{i}": i for i in range(100)}
        assert dropped == 2

    def test_long_items_of_one_field_count_once(self):
        kept, dropped = _cut(job_info(1, output=["a" * 5_000, "short", "b" * 5_000]))
        assert kept.output == ["a" * 4_096, "short", "b" * 4_096]
        assert dropped == 1

    def test_mapping_keys_and_values_are_cut(self):
        kept, dropped = _cut(
            job_info(1, wildcards={"k" * 300: "v" * 5_000, "n": ["w" * 5_000]})
        )
        assert kept.wildcards == {"k" * 255: "v" * 4_096, "n": ["w" * 5_000]}
        assert dropped == 1

    def test_sections_and_sacct_are_cut(self):
        section = JOB_ERROR.sections[0]
        kept, dropped = _cut(
            dataclasses.replace(
                JOB_ERROR,
                sections=[dataclasses.replace(section, tail="x" * 20_000 + "end")]
                + [section] * 8,
                sacct=Sacct(state="s" * 300, exit_code=None, reason="r" * 300),
            )
        )
        assert len(kept.sections) == 8
        assert len(kept.sections[0].tail) == 16_384
        assert kept.sections[0].tail.endswith("xend")
        assert kept.sacct == Sacct(state="s" * 255, exit_code=None, reason="r" * 255)
        assert dropped == 2

    def test_rulegraph_node_lists_stay_whole(self):
        graph = Rulegraph(ts=TS, rulegraph={"nodes": list(range(5_000)), "links": []})
        assert _cut(graph) == (graph, 0)

    @pytest.mark.parametrize(
        ("model", "limits"),
        [
            *(pytest.param(m, FIELD_LIMITS, id=m.__name__) for m in EVENT_TYPES),
            pytest.param(Section, SECTION_LIMITS, id="Section"),
            pytest.param(Sacct, SACCT_LIMITS, id="Sacct"),
        ],
    )
    def test_every_unbounded_field_has_a_limit(self, model, limits):
        """A new string, list, mapping or nested field needs a limit in the table."""
        bounded = {"event", "kind", "external_jobid"}
        scalars = {int, float, datetime, type(None)}
        unbounded = {
            name
            for name, hint in typing.get_type_hints(model).items()
            if name not in bounded and not _members(hint) <= scalars
        }
        assert unbounded <= set(limits)
