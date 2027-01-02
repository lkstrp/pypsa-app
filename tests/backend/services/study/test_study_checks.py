"""The pure bundle checks: cross-field, config-static and citations."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from knowledge import (
    BoundaryEntry,
    Carrier,
    CarrierBook,
    CarrierSection,
    KnowledgeError,
    Lever,
)
from pypsa_app.backend.schemas.study import (
    Trigger,
    Verdict,
)
from pypsa_app.backend.services.study.checks.citations import (
    check_citations,
    lever_covers,
)
from pypsa_app.backend.services.study.checks.config_static import (
    check_config_static,
    has_bounded_alternatives,
    schema_nodes,
    type_compatible,
)
from pypsa_app.backend.services.study.checks.cross_field import check_cross_field
from pypsa_app.backend.services.study.checks.workflow_code import (
    SourceText,
    WorkflowCode,
)
from tests.support.knowledge import fixture_knowledge
from tests.support.study import fail_codes, make_bundle, make_change

STOCK_SCHEMA = (
    Path(__file__).resolve().parents[4]
    / "workflows/pypsa-eur/config/schema.default.json"
)
KEY = "renewable.onwind.capacity_per_sqkm"
DEFAULT_CFG: dict[str, Any] = {"renewable": {"onwind": {"capacity_per_sqkm": 3.0}}}
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "renewable": {
            "type": "object",
            "properties": {
                "onwind": {
                    "type": "object",
                    "properties": {
                        "capacity_per_sqkm": {"type": "number"},
                        "averaging": {
                            "anyOf": [{"type": "boolean"}, {"type": "string"}]
                        },
                    },
                }
            },
        }
    },
}


def _codes(verdict: Verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


# --- cross-field ------------------------------------------------------------------


def test_a_first_bundle_passes_cross_field() -> None:
    verdict = check_cross_field(make_bundle(make_change()), prior_run_ids=[])

    assert verdict.checker == "bundle"
    assert verdict.failed is False


_PRIOR = uuid.uuid4()


@pytest.mark.parametrize(
    ("trigger", "prior", "code"),
    [
        (None, [uuid.uuid4()], "trigger-missing"),
        (
            Trigger(kind="sensitivity", prior_run_id=uuid.uuid4()),
            [uuid.uuid4()],
            "trigger-run-unknown",
        ),
        (
            Trigger(kind="refinement", prior_run_id=uuid.uuid4()),
            [],
            "trigger-unexpected",
        ),
    ],
)
def test_cross_field_refuses_a_trigger_out_of_place(
    trigger: Trigger | None, prior: list[uuid.UUID], code: str
) -> None:
    bundle = make_bundle(make_change(), trigger=trigger)

    verdict = check_cross_field(bundle, prior_run_ids=prior)

    assert fail_codes(verdict) == [code]


def test_a_trigger_naming_a_prior_run_passes() -> None:
    trigger = Trigger(kind="refinement", prior_run_id=_PRIOR)

    verdict = check_cross_field(
        make_bundle(make_change(), trigger=trigger), prior_run_ids=[_PRIOR]
    )

    assert verdict.failed is False


# --- config-static ----------------------------------------------------------------


def _consumers(files: dict[str, list[str]]) -> Any:
    return lambda token: files.get(token, [])


LIVE = _consumers({"capacity_per_sqkm": ["scripts/build_renewable_profiles.py"]})


def test_a_consumed_key_with_a_compatible_value_passes() -> None:
    verdict = check_config_static(
        [make_change()], schema=None, default_cfg=DEFAULT_CFG, consumers=LIVE
    )

    assert verdict.checker == "config-static"
    assert verdict.failed is False
    assert {"key-exists", "live-consumer"} <= set(_codes(verdict, "pass"))
    assert "changes/0" in verdict.findings[0].msg


@pytest.mark.parametrize(
    ("change", "consumers", "code"),
    [
        (
            make_change("renewable.onwind.no_such_key", 1),
            LIVE,
            ["key-not-in-schema", "dead-key"],
        ),
        (make_change(value="lots"), LIVE, ["type-mismatch"]),
        (make_change(), _consumers({}), ["dead-key"]),
    ],
    ids=["missing-key", "type-mismatch", "dead-key"],
)
def test_a_config_change_that_cannot_land_fails(
    change: Any, consumers: Any, code: list[str]
) -> None:
    verdict = check_config_static(
        [change], schema=None, default_cfg=DEFAULT_CFG, consumers=consumers
    )

    assert fail_codes(verdict) == code


def test_an_unlisted_name_in_a_fixed_map_is_refused(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "heat.py").write_text(
        'f = options["overdim"][\n    system.kind\n]\n'
        'kind = "decentral" if local else "central"\n'
    )
    schema = {
        "properties": {
            "overdim": {"type": "object", "additionalProperties": {"type": "number"}}
        }
    }

    verdict = check_config_static(
        [make_change("overdim.decentralised", 1.5)],
        schema=schema,
        default_cfg={"overdim": {"decentral": 1.1, "central": 1.0}},
        consumers=WorkflowCode(tmp_path).readers,
    )

    assert fail_codes(verdict) == ["unlisted-name"]


@pytest.mark.parametrize(
    ("block", "failures"),
    [
        ({"decentral": 1.5, "central": 1.0}, []),
        ({"decentral": 1.1, "decentralised": 1.5}, ["unlisted-name"]),
        ({"decentral": 1.1, "dec.entral": 1.5}, ["dotted-key"]),
    ],
    ids=["known", "typo", "dotted-typo"],
)
def test_a_change_that_sets_a_whole_map_is_checked_name_by_name(
    tmp_path: Path, block: dict[str, float], failures: list[str]
) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "heat.py").write_text(
        'f = options["overdim"][kind]\nknown = ["decentral", "central"]\n'
    )

    verdict = check_config_static(
        [make_change("overdim", block)],
        schema={
            "properties": {"overdim": {"additionalProperties": {"type": "number"}}}
        },
        default_cfg={"overdim": {"decentral": 1.1, "central": 1.0}},
        consumers=WorkflowCode(tmp_path).readers,
    )

    assert fail_codes(verdict) == failures


@pytest.mark.parametrize(
    ("key", "value"),
    [("limits", {"DE": 3.0}), ("limits.DE", 3.0)],
    ids=["block", "dotted"],
)
def test_a_change_of_a_whole_map_read_as_data_passes_without_a_schema(
    tmp_path: Path, key: str, value: Any
) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "solve.py").write_text("sum(c['limits'].values())\n")

    verdict = check_config_static(
        [make_change(key, value)],
        schema=None,
        default_cfg={"limits": {"DE": 1.0, "FR": 2.0}},
        consumers=WorkflowCode(tmp_path).readers,
    )

    assert fail_codes(verdict) == []


def _check_unlisted(names: list[str], keys: int, root: Path) -> Any:
    """Check `keys` unlisted names in the fixed map `opts`, recording the lookups."""
    (root / "scripts").mkdir()
    (root / "scripts" / "a.py").write_text(f"c['opts'][x]\nknown = {names}\n")
    readers, lookups = WorkflowCode(root).readers, []

    def recording(token: Any) -> list[str]:
        lookups.append(str(token))
        return readers(token)

    verdict = check_config_static(
        [make_change(f"opts.typo{i}", 1.0) for i in range(keys)],
        schema={"properties": {"opts": {"additionalProperties": {"type": "number"}}}},
        default_cfg={"opts": dict.fromkeys(names, 1.0)},
        consumers=recording,
    )
    return verdict, lookups


def test_a_known_name_is_looked_up_once_for_many_keys(tmp_path: Path) -> None:
    verdict, lookups = _check_unlisted(["wind", "sun"], 50, tmp_path)

    assert fail_codes(verdict) == ["unlisted-name"] * 50
    assert sum("wind" in lookup for lookup in lookups) == 1


def test_refusals_past_the_hint_budget_still_list_known_names(tmp_path: Path) -> None:
    names = [f"{i:0100}" + "n" for i in range(600)]

    verdict, _ = _check_unlisted(names, 20, tmp_path)

    assert fail_codes(verdict) == ["unlisted-name"] * 20
    assert verdict.findings[-1].msg.endswith(", ".join(names[:10]))


def test_without_a_consumer_index_the_check_warns() -> None:
    verdict = check_config_static(
        [make_change()], schema=None, default_cfg=DEFAULT_CFG, consumers=None
    )

    assert verdict.failed is False
    assert _codes(verdict, "warn") == ["no-model-checkout"]


def test_the_schema_decides_which_keys_exist() -> None:
    verdict = check_config_static(
        [make_change("renewable.offwind.x", 1)],
        schema=SCHEMA,
        default_cfg=DEFAULT_CFG,
        consumers=_consumers({"x": ["a.py"]}),
    )

    assert "key-not-in-schema" in fail_codes(verdict)


def test_a_schema_anyof_branch_admits_a_string_over_a_false_default() -> None:
    default = {"renewable": {"onwind": {"averaging": False}}}

    verdict = check_config_static(
        [make_change("renewable.onwind.averaging", "24h")],
        schema=SCHEMA,
        default_cfg=default,
        consumers=_consumers({"averaging": ["a.py"]}),
    )

    assert verdict.failed is False


def _alternatives(count: int) -> dict[str, Any]:
    return {"properties": {"k": {"anyOf": [{"type": "string"}] * count}}}


def _chain(levels: int) -> dict[str, Any]:
    node: dict[str, Any] = {"type": "string"}
    for _ in range(levels):
        node = {"oneOf": [node]}
    return {"properties": {"k": node}}


@pytest.mark.parametrize(
    ("schema", "bounded"),
    [
        (_alternatives(100), True),
        (_alternatives(101), False),
        (_chain(50), True),
        (_chain(51), False),
        # Each walk splits a ref again at every alternative that holds it.
        ({"properties": {"k": {"$ref": "#" + "/a" * 101}}}, False),
        # Each ref is short enough, all of them together are not.
        (
            {str(i): {"anyOf": [{"$ref": "#" + "/a" * 99}] * 90} for i in range(100)},
            False,
        ),
        # Unresolved refs are still iterated by every walk.
        (
            {
                "anyOf": [{"$ref": "#/$defs/wide"}] * 2,
                "$defs": {"wide": {"anyOf": [{"$ref": "#/no"}] * 60}},
            },
            False,
        ),
        # Recursion through properties ends with the key, so it stays allowed.
        (
            {"$defs": {"n": {"anyOf": [{"properties": {"a": {"$ref": "#/$defs/n"}}}]}}},
            True,
        ),
    ],
    ids=[
        "100",
        "101",
        "chain-50",
        "chain-51",
        "long-ref",
        "many-refs",
        "unresolved",
        "recursive-properties",
    ],
)
def test_the_schema_alternatives_bound(
    schema: dict[str, Any], *, bounded: bool
) -> None:
    assert has_bounded_alternatives(schema) is bounded


def test_a_key_that_walks_too_much_of_the_schema_is_refused() -> None:
    # Every segment lands on each of the 100 nodes, with 99 alternatives each.
    nodes = {str(i): {"properties": {"a": {"$ref": f"#/wide/{i}"}}} for i in range(100)}
    wide = {
        str(i): {"anyOf": [{"$ref": f"#/nodes/{j}"} for j in range(99)]}
        for i in range(100)
    }
    schema = {**nodes["0"], "nodes": nodes, "wide": wide}
    assert has_bounded_alternatives(schema)

    verdict = check_config_static(
        [make_change(".".join("a" * 100), 1)],
        schema=schema,
        default_cfg=None,
        consumers=None,
    )

    assert fail_codes(verdict) == ["schema-too-complex"]


@pytest.mark.parametrize(
    ("key", "wide"),
    [
        ("a.zz", {"properties": {f"k{i}": {} for i in range(1000)}}),
        ("a", {"enum": list(range(1000))}),
        ("a", {"type": ["null"] * 1000}),
    ],
    ids=["properties", "enum", "type"],
)
def test_the_names_a_check_reads_at_many_nodes_are_bounded(
    key: str, wide: dict[str, Any]
) -> None:
    # 1,000 distinct branches, each reading the same 1,000 entries.
    nodes = [
        {"properties": {"a": {"anyOf": [dict(wide) for _ in range(20)]}}}
        for _ in range(50)
    ]
    schema = {"anyOf": nodes}
    assert has_bounded_alternatives(schema)

    verdict = check_config_static(
        [make_change(key, "x")],
        schema=schema,
        default_cfg={"a": 1},
        consumers=None,
    )

    assert "schema-too-complex" in fail_codes(verdict)


@pytest.mark.parametrize(
    "branch",
    [{"enum": [["x"] * 1000 + [i] for i in range(20)]}, {"const": ["x"] * 1001}],
    ids=["enum", "const"],
)
def test_comparing_a_large_value_with_the_schema_is_bounded(
    branch: dict[str, Any],
) -> None:
    # Each listed entry differs from the value only in its last element.
    keys = [f"k{i}" for i in range(30)]
    wide = {"anyOf": [dict(branch) for _ in range(20)]}

    verdict = check_config_static(
        [make_change(key, ["x"] * 1000 + ["y"]) for key in keys],
        schema={"properties": dict.fromkeys(keys, wide)},
        default_cfg=dict.fromkeys(keys, 1),
        consumers=None,
    )

    assert "schema-too-complex" in fail_codes(verdict)


@pytest.mark.parametrize(("refs", "admitted"), [(8, True), (9, False)])
def test_a_ref_chain_is_followed_only_so_far(refs: int, *, admitted: bool) -> None:
    defs: dict[str, Any] = {
        str(i): {"$ref": f"#/$defs/{i + 1}"} for i in range(1, refs)
    }
    defs[str(refs)] = {"type": "string"}
    schema = {"properties": {"k": {"$ref": "#/$defs/1"}}, "$defs": defs}

    assert bool(schema_nodes(schema, "k")) is admitted


@pytest.mark.fork
def test_the_stock_schema_is_within_the_bound() -> None:
    if not STOCK_SCHEMA.exists():
        pytest.skip("no fork checkout; run make deps")

    assert has_bounded_alternatives(json.loads(STOCK_SCHEMA.read_text()))


def test_a_type_mismatch_shortens_large_values() -> None:
    default = {"renewable": {"onwind": {"capacity_per_sqkm": list(range(10_000))}}}

    verdict = check_config_static(
        [make_change(KEY, "x" * 10_000)],
        schema=None,
        default_cfg=default,
        consumers=LIVE,
    )

    assert "type-mismatch" in fail_codes(verdict)
    assert all(len(f.msg) < 300 for f in verdict.findings)


def test_no_schema_and_no_default_checks_only_the_consumer() -> None:
    verdict = check_config_static(
        [make_change()], schema=None, default_cfg=None, consumers=LIVE
    )

    assert verdict.failed is False


def test_each_change_is_addressed_by_its_index() -> None:
    verdict = check_config_static(
        [make_change(), make_change("renewable.onwind.no_such_key", 1)],
        schema=None,
        default_cfg=DEFAULT_CFG,
        consumers=LIVE,
    )

    failing = next(f for f in verdict.findings if f.level == "fail")
    assert failing.msg.startswith("changes/1:")


@pytest.mark.parametrize(
    "changes",
    [
        [make_change()] * 2001,
        [make_change("renewable", {str(i): 1 for i in range(2001)})],
    ],
    ids=["changes", "names-in-one-block"],
)
def test_more_changes_than_the_cap_are_refused_with_both_numbers(
    changes: list[Any],
) -> None:
    verdict = check_config_static(
        changes, schema=None, default_cfg=DEFAULT_CFG, consumers=LIVE
    )

    assert [f.code for f in verdict.findings] == ["too-many-changes"]
    assert "2001" in verdict.findings[0].msg
    assert "2000" in verdict.findings[0].msg


@pytest.mark.parametrize(
    "change",
    [make_change("a." * 5000 + "a", 1), make_change("a", {"b" * 500: 1})],
    ids=["key", "name-in-a-block"],
)
def test_a_change_of_a_key_longer_than_the_cap_is_refused(change: Any) -> None:
    verdict = check_config_static(
        [change], schema=None, default_cfg=DEFAULT_CFG, consumers=LIVE
    )

    assert fail_codes(verdict) == ["key-too-long"]


def test_a_deep_key_in_a_recursive_schema_lands_on_each_node_once() -> None:
    ref = {"$ref": "#/properties/deep"}
    schema: dict[str, Any] = {
        "properties": {
            "deep": {
                "anyOf": [
                    {"additionalProperties": ref},
                    {"properties": {"k": ref}, "additionalProperties": ref},
                ]
            }
        }
    }

    nodes = schema_nodes(schema, "deep" + ".a" * 10)

    assert nodes == [schema["properties"]["deep"]]


def test_schema_admits_a_real_key_and_rejects_a_typo() -> None:
    schema = {
        "type": "object",
        "additionalProperties": True,
        "properties": {
            "clustering": {
                "type": "object",
                "properties": {
                    "cluster_network": {
                        "type": "object",
                        "properties": {"n_clusters": {"type": "integer"}},
                        "additionalProperties": False,
                    }
                },
            }
        },
    }
    default_cfg = {"clustering": {"cluster_network": {"n_clusters": 50}}}

    assert bool(
        schema_nodes(schema, "clustering.cluster_network.n_clusters", default_cfg)
    )
    assert not bool(
        schema_nodes(schema, "clustering.cluster_network.n_cluster", default_cfg)
    )


@pytest.mark.parametrize(
    ("default", "value", "ok"),
    [
        (3.0, 4, True),
        (True, 1, False),
        ("a", ["b", "c"], True),
        ("a", 2, False),
        (None, "x", True),
    ],
)
def test_type_compatible(default: object, value: object, *, ok: bool) -> None:
    assert type_compatible(default, value) is ok


def test_readers_finds_word_boundary_readers(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "a.py").write_text("x = cfg['capacity_per_sqkm']\n")
    (tmp_path / "scripts" / "b.py").write_text("y = capacity_per_sqkm_other\n")
    (tmp_path / "Snakefile").write_text("# nothing\n")
    code = WorkflowCode(tmp_path)

    assert code.readers("capacity_per_sqkm") == ["scripts/a.py"]
    assert code.readers("absent") == []


def test_readers_finds_a_name_ending_in_a_symbol(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "a.py").write_text("x = opts['heat500+']\n")
    (tmp_path / "scripts" / "b.py").write_text("x = opts['preheat500+']\n")

    assert WorkflowCode(tmp_path).readers("heat500+") == ["scripts/a.py"]


def test_a_name_with_a_symbol_is_read_as_a_whole_string() -> None:
    text = SourceText("x = c['a.-a']; y = c['a.-a-a']\n")

    assert text.quotes("a.-a")
    assert text.count("a.-a") == 1
    assert not text.quotes("a-a")


def test_readers_lists_the_snakefile_first_and_stops_at_25(tmp_path: Path) -> None:
    (tmp_path / "rules").mkdir()
    for i in range(30):
        (tmp_path / "rules" / f"r{i}.smk").write_text("config['year']\n")
    (tmp_path / "Snakefile").write_text("config['year']\n")

    hits = WorkflowCode(tmp_path).readers("year")

    assert hits[0] == "Snakefile"
    assert len(hits) == 25


# --- citations --------------------------------------------------------------------


class FakeCards:
    """A resolver over canned carrier sections."""

    model = "alpha"

    def __init__(
        self, section: CarrierSection | None = None, pin: str | None = "abc123"
    ) -> None:
        self.section = section
        self.pin = pin

    def carrier(
        self, slug: str, book: CarrierBook | None = None
    ) -> tuple[Carrier, CarrierSection]:
        if self.section is None:
            msg = f"no card '{slug}' in {book}"
            raise KnowledgeError(msg)
        return fixture_knowledge().carrier("wind")[0], self.section


def _section(*, levers: tuple[str, ...] = (KEY,)) -> CarrierSection:
    return CarrierSection(
        out_of_box={},
        levers=[Lever(key=k) for k in levers],
        boundary=[BoundaryEntry(variant="v", how="config")],
    )


def test_without_cards_every_change_is_skipped() -> None:
    verdict = check_citations(
        [make_change(), make_change(book="specs", card="question")],
        settled={},
        cards=None,
        workflow_sha=None,
    )

    assert _codes(verdict, "skip") == ["citation-skip", "citation-skip"]
    assert verdict.failed is False


def test_a_settled_specs_key_passes() -> None:
    verdict = check_citations(
        [make_change(book="specs", card="countries")],
        settled={"countries": ["DE"]},
        cards=FakeCards(),
        workflow_sha=None,
    )

    assert _codes(verdict, "pass") == ["specs-citation"]


def test_a_key_settled_to_null_counts_as_settled() -> None:
    verdict = check_citations(
        [make_change(book="specs", card="carriers")],
        settled={"carriers": None},
        cards=FakeCards(),
        workflow_sha=None,
    )

    assert verdict.failed is False


def test_an_unsettled_specs_key_fails() -> None:
    verdict = check_citations(
        [make_change(book="specs", card="countries")],
        settled={},
        cards=FakeCards(),
        workflow_sha=None,
    )

    assert fail_codes(verdict) == ["specs-key-unsettled"]


def test_an_unknown_specs_key_fails() -> None:
    verdict = check_citations(
        [make_change(book="specs", card="bogus")],
        settled={"bogus": 1},
        cards=FakeCards(),
        workflow_sha=None,
    )

    assert fail_codes(verdict) == ["specs-key-unknown"]


def test_a_covering_lever_passes() -> None:
    verdict = check_citations(
        [make_change()], settled={}, cards=FakeCards(_section()), workflow_sha=None
    )

    assert verdict.failed is False
    assert _codes(verdict, "pass") == ["lever-match"]


def test_a_key_outside_the_levers_warns() -> None:
    verdict = check_citations(
        [make_change()],
        settled={},
        cards=FakeCards(_section(levers=("other.key",))),
        workflow_sha=None,
    )

    assert verdict.failed is False
    assert _codes(verdict, "warn") == ["not-in-levers"]


@pytest.mark.parametrize(
    "entry_key",
    ["sector.transport", "sector.transport_shares.<year>", "sector.<part>"],
)
def test_a_key_named_in_a_ladder_entry_config_passes(entry_key: str) -> None:
    section = _section(levers=("other.key",))
    section.boundary.append(
        BoundaryEntry(
            variant="route",
            how="edit",
            edit=[{"file": "data/x.csv"}],
            config={entry_key: True},
        )
    )
    key = (
        "sector.transport_shares.2030" if "<year>" in entry_key else "sector.transport"
    )
    verdict = check_citations(
        [make_change(key=key)], settled={}, cards=FakeCards(section), workflow_sha=None
    )

    assert verdict.failed is False
    assert _codes(verdict, "pass")[-1] == "entry-match"
    assert "not-in-levers" not in _codes(verdict, "warn")


def test_a_mismatched_anchor_warns_and_a_prefix_is_silent() -> None:
    off = check_citations(
        [make_change()],
        settled={},
        cards=FakeCards(_section(), pin="abc123"),
        workflow_sha="ffff0000",
    )
    prefix = check_citations(
        [make_change()],
        settled={},
        cards=FakeCards(_section(), pin="abc1234def"),
        workflow_sha="abc1234",
    )
    unknown = check_citations(
        [make_change()], settled={}, cards=FakeCards(_section()), workflow_sha=None
    )

    assert "anchor-mismatch" in _codes(off, "warn")
    assert "anchor-mismatch" not in _codes(prefix, "warn")
    assert "anchor-mismatch" not in _codes(unknown, "warn")


def test_a_book_that_is_neither_specs_nor_a_carrier_fails() -> None:
    verdict = check_citations(
        [make_change(book="methods", card="flat")],
        settled={},
        cards=FakeCards(_section()),
        workflow_sha=None,
    )

    assert fail_codes(verdict) == ["book-not-citable"]


def test_a_resolver_over_the_fixture_knowledge_tree() -> None:
    cards = fixture_knowledge()

    ok = check_citations([make_change()], settled={}, cards=cards, workflow_sha=None)
    missing = check_citations(
        [make_change(card="nope")], settled={}, cards=cards, workflow_sha=None
    )

    assert ok.failed is False
    assert _codes(ok, "pass") == ["lever-match"]
    assert fail_codes(missing) == ["citation-unresolvable"]


@pytest.mark.parametrize(
    ("key", "covered"),
    [
        ("a.b", "a.b"),
        ("a.b.c", "a.b"),
        ("a", "a.b"),
        ("a.bb", None),
        ("x", None),
    ],
)
def test_lever_covers_by_exact_or_prefix(key: str, covered: str | None) -> None:
    assert lever_covers([Lever(key="a.b")], key) == covered
