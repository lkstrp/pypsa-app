"""Knowledge handle, contracted against the fixture registry (`alpha`)."""

import shutil
from pathlib import Path

import pytest

import knowledge
from knowledge import Knowledge, KnowledgeError, Registry
from tests.support.knowledge import (
    FIXTURE_TREE,
    METHOD_SCRIPT,
    add_method_script,
    fixture_knowledge,
)

ALPHA_PIN = "ee7c6d86e475ee17a6af6d49ebf5ba8118b16723"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A writable copy of the fixture tree for tests that break a card."""
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    return root


def alpha(root: Path) -> Knowledge:
    return Registry.open(root).knowledge("alpha")


def edit(tree: Path, rel: str, old: str, new: str) -> None:
    path = tree / rel
    text = path.read_text()
    assert old in text, old
    path.write_text(text.replace(old, new, 1))


# --- the handle -----------------------------------------------------------------


def test_registry_opens_a_handle_bound_to_model_and_pin():
    handle = Registry.open(FIXTURE_TREE).knowledge("alpha")

    assert handle == Knowledge(FIXTURE_TREE, "alpha", ALPHA_PIN)
    assert (
        handle.pin == Registry.open(FIXTURE_TREE).manifest("alpha").workflow.pinned_ref
    )


def test_an_unknown_model_id_names_the_known_ones():
    with pytest.raises(KnowledgeError, match="alpha"):
        Registry.open(FIXTURE_TREE).knowledge("nope")


def test_the_general_only_handle_leaves_every_card_uncovered():
    handle = fixture_knowledge(None)

    assert (handle.model, handle.pin) == (None, None)
    assert [t.id for t in handle.topics()] == ["alpha", "beta"]
    assert not any(c.covered for c in handle.topics())
    assert not any(c.covered for c in handle.carriers())
    assert not any(c.covered for c in handle.methods())
    assert handle.context() == []
    assert handle.input_files() == []
    assert handle.data_quality_cards() == []
    assert [c.id for c in handle.gold_cases()] == ["wind-concept"]
    with pytest.raises(KnowledgeError, match=r"topics/alpha has no model section"):
        handle.topic("alpha")


def test_an_orphan_model_card_fails_when_the_handle_opens(tree: Path):
    (tree / "general" / "methods" / "dir.md").unlink()

    with pytest.raises(KnowledgeError, match=r"models/alpha/methods/dir\.md"):
        alpha(tree)


def test_context_comes_in_file_name_order(tree: Path):
    assert fixture_knowledge().context() == [
        "Alpha reads its cutouts from the shared archive.\n",
        "Alpha solves with highs unless told otherwise.\n",
    ]
    (tree / "models" / "alpha" / "context" / "05-z.md").write_text("first\n")

    assert alpha(tree).context()[0] == "first\n"


# --- composed cards -------------------------------------------------------------


def test_a_covered_topic_is_composed_from_both_files():
    topic, section = fixture_knowledge().topic("alpha")

    general = (FIXTURE_TREE / "general" / "topics" / "alpha.md").read_text()
    model = (FIXTURE_TREE / "models" / "alpha" / "topics" / "alpha.md").read_text()
    assert topic.covered
    assert topic.section == section
    assert topic.title == "Onshore wind expansion"
    assert topic.concept is not None
    assert topic.concept.startswith("Onshore wind expansion is set by")
    assert section.methods[0].id == "flat"
    assert tuple(topic.prose) == knowledge.TOPIC_SECTIONS
    assert topic.prose["Trade-offs"].startswith("- coarser clustering")
    assert topic.text == f"{general}\n{model}"
    assert topic.general_text == general
    assert topic.model_text == model


def test_an_uncovered_topic_has_no_model_text():
    topic, _ = fixture_knowledge().topic("beta", strict=False)

    assert topic.model_text is None
    assert topic.text == topic.general_text


ANSWER = """analysis: flat
quantities:
- id: system-cost
  role: what it costs
  across: [horizon, weather_year]
user_inputs:
- kind: number
  key: site_heat
  question: How much heat does the site need?
  default: 40
  unit: MW
  source: typical mill
- kind: choice
  key: support
  question: Which support applies?
  options:
  - {value: none, label: None}
  - {value: grant, label: Grant, default: true}
deliverables:
- id: verdict
  kind: table
  title: Verdict
  shows: whether it pays
  quantities: [system-cost]
  file: analysis/results/verdict.csv
  columns: [metric, value]
- id: cash
  kind: figure
  title: Cash flow
  shows: the running total
  file: analysis/results/cash_flow.csv
  chart:
    form: line
    query: {x: year, value: total}
- id: capacity_mix
  kind: figure
  title: Capacity
  shows: what was built
  preset: capacity_mix
when_to_use:"""


def test_a_topic_carries_the_quantities_inputs_and_deliverables_of_its_answer(
    tree: Path,
):
    edit(tree, "general/topics/beta.md", "when_to_use:", ANSWER)

    topic, _ = alpha(tree).topic("beta", strict=False)

    assert topic.analysis == "flat"
    assert topic.quantities[0].across == ["horizon", "weather_year"]
    assert [u.key for u in topic.user_inputs] == ["site_heat", "support"]
    assert topic.user_inputs[0].default == 40
    assert topic.user_inputs[1].options[1].default
    assert [d.kind for d in topic.deliverables] == ["table", "figure", "figure"]
    assert topic.deliverables[1].chart is not None
    assert topic.deliverables[1].chart.query == {"x": "year", "value": "total"}


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("  preset: capacity_mix", "  columns: [a]", "exactly one of `preset`"),
        (
            "  preset: capacity_mix",
            "  preset: capacity_mix\n  file: analysis/x.csv",
            "exactly one of `preset`",
        ),
        ("  columns: [metric, value]\n", "", "needs `file` and `columns`"),
        ("- id: cash\n", "- id: verdict\n", "deliverable listed twice: verdict"),
        ("  key: support", "  key: site_heat", "user input listed twice: site_heat"),
        (
            "  quantities: [system-cost]\n  file:",
            "  quantities: [wind-share]\n  file:",
            "'verdict' names quantities the topic does not list: wind-share",
        ),
        (
            "  default: 40\n",
            "  default: 40\n  options: []\n  multiple: true\n",
            "of another kind than number",
        ),
        (
            (
                "  options:\n  - {value: none, label: None}\n"
                "  - {value: grant, label: Grant, default: true}\n"
            ),
            "",
            "a choice without options",
        ),
    ],
)
def test_a_topic_answer_that_breaks_a_rule_names_the_rule(
    tree: Path, old: str, new: str, message: str
):
    edit(tree, "general/topics/beta.md", "when_to_use:", ANSWER)
    edit(tree, "general/topics/beta.md", old, new)

    with pytest.raises(KnowledgeError, match=message):
        alpha(tree).topic("beta", strict=False)


def test_an_uncovered_topic_is_flagged_and_its_door_refuses_a_carry_over():
    handle = fixture_knowledge()
    beta = next(t for t in handle.topics() if t.id == "beta")

    assert not beta.covered
    assert beta.section is None
    assert beta.prose == {}
    assert beta.concept is None
    assert beta.text == (FIXTURE_TREE / "general" / "topics" / "beta.md").read_text()
    with pytest.raises(
        KnowledgeError,
        match=(
            r"topics/beta has no alpha section, it covers: no models\. "
            r"Do not carry it over to alpha\."
        ),
    ):
        handle.topic("beta")


def test_the_error_names_the_other_models_that_cover_the_card(tree: Path):
    shutil.copytree(tree / "models" / "alpha", tree / "models" / "gamma")
    edit(tree, "models/gamma/model.yaml", "id: alpha", "id: gamma")
    (tree / "models" / "alpha" / "carriers" / "demand" / "electricity-load.md").unlink()

    with pytest.raises(KnowledgeError, match=r"it covers: gamma\."):
        alpha(tree).carrier("electricity-load")


def test_topics_list_every_general_card_sorted_by_id(tree: Path):
    (tree / "general" / "topics" / "aaa.md").write_text(
        (tree / "general" / "topics" / "beta.md")
        .read_text()
        .replace("id: beta", "id: aaa")
    )

    assert [t.id for t in alpha(tree).topics()] == ["aaa", "alpha", "beta"]
    assert [t.covered for t in alpha(tree).topics()] == [False, True, False]


def test_topic_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No topic 'gamma'; call list_topics"):
        fixture_knowledge().topic("gamma")


def test_topic_rejects_path_traversal():
    with pytest.raises(KnowledgeError):
        fixture_knowledge().topic("../topics/alpha")


def test_topic_rejects_absolute_slug(tmp_path: Path):
    (tmp_path / "evil.md").write_text("---\nid: evil\n---\n")

    with pytest.raises(KnowledgeError, match="No topic"):
        fixture_knowledge().topic(str(tmp_path / "evil"))


def test_listing_raises_on_the_first_bad_card(tree: Path):
    (tree / "general" / "topics" / "zzz.md").write_text("---\nid: zzz\n---\n")

    with pytest.raises(KnowledgeError, match="'topics/zzz'"):
        alpha(tree).topics()


def test_carriers_are_sorted_by_book_then_id():
    pairs = [(c.book, c.id) for c in fixture_knowledge().carriers()]

    assert pairs == [
        ("demand", "electricity-load"),
        ("generation_conversion", "hydro"),
        ("generation_conversion", "wind"),
    ]


def test_carrier_finds_a_card_without_a_book():
    carrier, section = fixture_knowledge().carrier("electricity-load")

    assert carrier.book == "demand"
    assert carrier.concept is None
    assert section.demand_dimensions == {"sectors": ["electricity"]}


def test_carrier_parses_levers_and_ladder():
    carrier, section = fixture_knowledge().carrier("wind", "generation_conversion")

    assert carrier.concept is not None
    assert section.levers[0].key == "renewable.onwind.capacity_per_sqkm"
    assert section.levers[0].default == "3"
    assert [(b.rung, b.variant) for b in section.boundary] == [
        ("L1", "raise/lower onshore wind land-use intensity")
    ]


def test_carrier_refuses_the_wrong_book():
    with pytest.raises(
        KnowledgeError, match="No carrier 'wind' in demand; call list_carriers"
    ):
        fixture_knowledge().carrier("wind", "demand")


def test_carrier_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No carrier 'solar'; call list_carriers"):
        fixture_knowledge().carrier("solar")


def test_carrier_rejects_traversal_in_slug_and_book():
    with pytest.raises(KnowledgeError):
        fixture_knowledge().carrier("../topics/alpha")
    with pytest.raises(KnowledgeError):
        fixture_knowledge().carrier("wind", "../carriers/generation_conversion")  # type: ignore[arg-type]


def test_a_model_carrier_without_a_twin_is_uncovered_not_missing(tree: Path):
    (tree / "models" / "alpha" / "carriers" / "demand" / "electricity-load.md").unlink()

    carrier = next(c for c in alpha(tree).carriers() if c.id == "electricity-load")
    assert not carrier.covered
    with pytest.raises(KnowledgeError, match="carriers/electricity-load has no alpha"):
        alpha(tree).carrier("electricity-load")


def test_methods_cover_every_file():
    assert [m.id for m in fixture_knowledge().methods()] == ["dir", "flat"]


def test_method_resolves_a_file():
    method, section = fixture_knowledge().method("flat")

    assert method.family == "comparison"
    assert section.success_metric[0]["name"] == "capacity-differs"
    assert method.prose["Notes"].startswith("Needs both networks")


def test_method_resolves_the_flattened_spec():
    method, section = fixture_knowledge().method("dir")

    assert method.title == "Curtailment share by carrier"
    assert section.invalidates == ["solve_network"]


def test_method_unknown_slug_raises():
    with pytest.raises(
        KnowledgeError, match="No method 'nope'; call get_topic_approach"
    ):
        fixture_knowledge().method("nope")


def test_a_method_without_a_script_has_none():
    assert fixture_knowledge().method("flat")[0].script is None
    assert fixture_knowledge().method_script("flat") is None


def test_a_method_script_is_read_as_shipped_with_what_it_declares(tree: Path):
    name = add_method_script(tree)

    script = alpha(tree).method_script("flat")

    assert script is not None
    assert (script.file, script.text) == (name, METHOD_SCRIPT)
    assert list(script.inputs) == ["site_heat", "hp_cop", "loan", "support"]
    assert script.quantities == ("system-cost",)
    assert script.outputs["verdict.csv"] == ("metric", "value")


def test_a_method_script_is_the_same_without_a_model(tree: Path):
    add_method_script(tree)

    script = Registry.open(tree).knowledge(None).method_script("flat")

    assert script is not None
    assert script.text == METHOD_SCRIPT


@pytest.mark.parametrize(
    ("change", "match"),
    [
        (lambda path: path.unlink(), "names the script flat_program.py, which is not"),
        (
            lambda path: path.write_text(METHOD_SCRIPT.replace("OUTPUTS", "OUT")),
            r"flat_program\.py does not define OUTPUTS",
        ),
        (
            lambda path: path.write_text("INPUTS = {\n"),
            r"flat_program\.py cannot be parsed: ",
        ),
        (
            lambda path: path.write_text(
                METHOD_SCRIPT.replace('("system-cost",)', "tuple(NAMES)")
            ),
            r"flat_program\.py sets QUANTITIES to no literal",
        ),
        (
            lambda path: path.write_text(
                METHOD_SCRIPT.replace('("system-cost",)', "7")
            ),
            r"methods/flat \(flat_program\.py\)' is invalid at quantities",
        ),
    ],
    ids=["missing", "no-constant", "no-python", "no-literal", "wrong-type"],
)
def test_a_broken_method_script_names_the_fault(tree: Path, change, match: str):
    change(tree / "general" / "methods" / add_method_script(tree))

    with pytest.raises(KnowledgeError, match=match):
        alpha(tree).method_script("flat")


def test_a_method_script_is_read_and_never_run(tree: Path):
    name = add_method_script(tree)
    path = tree / "general" / "methods" / name
    path.write_text('raise SystemExit("ran")\n' + METHOD_SCRIPT)

    script = alpha(tree).method_script("flat")

    assert script is not None
    assert script.quantities == ("system-cost",)


def test_a_script_does_not_take_the_name_of_the_extraction(tree: Path):
    name = add_method_script(tree)
    base = tree / "general" / "methods"
    (base / name).rename(base / "extract_quantities.py")
    edit(tree, "general/methods/flat.md", name, "extract_quantities.py")

    with pytest.raises(KnowledgeError, match="the name of the quantity extraction"):
        alpha(tree).method_script("flat")


@pytest.mark.parametrize("name", ["../x.py", "Flat.py", "flat.sh", "sub/flat.py"])
def test_a_script_name_is_a_plain_python_file_name(tree: Path, name: str):
    edit(tree, "general/methods/flat.md", "\nid:", f"\nscript: {name}\nid:")

    with pytest.raises(KnowledgeError, match=r"'methods/flat' is invalid at script"):
        alpha(tree).method("flat")


def test_method_rejects_absolute_slug(tmp_path: Path):
    """An absolute slug must not turn `<slug>.md` into an arbitrary read."""
    (tmp_path / "evil.md").write_text("---\nid: evil\n---\n")

    with pytest.raises(KnowledgeError, match="No method"):
        fixture_knowledge().method(str(tmp_path / "evil"))


def test_empty_frontmatter_and_none_at_all_are_allowed(tree: Path):
    path = tree / "models" / "alpha" / "methods" / "flat.md"
    body = path.read_text().split("---\n")[2]
    path.write_text(f"---\n---\n{body}")
    (tree / "models" / "alpha" / "methods" / "dir.md").write_text(body)

    methods = alpha(tree).methods()
    assert all(m.covered for m in methods)
    assert methods[0].section is not None
    assert methods[0].section.invalidates == []


# --- model-scoped data ------------------------------------------------------------


def test_data_quality_upper_cases_the_iso2():
    handle = fixture_knowledge()

    assert handle.data_quality("de").name == "Germany"
    assert handle.data_quality("DE").families["demand-balances"] == {"grade": "B"}


def test_data_quality_cards_per_model(tree: Path):
    assert [c.country for c in fixture_knowledge().data_quality_cards()] == ["DE"]
    shutil.rmtree(tree / "models" / "alpha" / "data_quality")
    assert alpha(tree).data_quality_cards() == []


def test_data_quality_unknown_raises():
    with pytest.raises(KnowledgeError, match="FR"):
        fixture_knowledge().data_quality("fr")


@pytest.mark.parametrize("code", ["Germany", "D", "D1", ""])
def test_data_quality_rejects_a_non_iso2_code(code: str):
    with pytest.raises(KnowledgeError, match="Germany is DE, Nigeria is NG"):
        fixture_knowledge().data_quality(code)


def test_cards_are_reread_on_every_call(tree: Path):
    handle = alpha(tree)
    assert handle.topic("alpha")[0].title == "Onshore wind expansion"
    edit(tree, "general/topics/alpha.md", "Onshore wind expansion", "Changed")

    assert handle.topic("alpha")[0].title == "Changed"


def test_card_models_are_frozen():
    topic, _ = fixture_knowledge().topic("alpha")
    with pytest.raises(ValueError, match="frozen"):
        topic.title = "x"  # type: ignore[misc]
    assert knowledge.CARRIER_BOOKS == ("generation_conversion", "demand")


def test_input_files_list_the_models_files():
    files = fixture_knowledge().input_files()

    assert [f.path for f in files] == [
        "resources/{run}/base.csv",
        "data/{technology}.geojson",
    ]
    assert files[0].source == "grid"
    assert files[0].query == {"variable": "s_nom", "reduce": "sum"}


def test_input_files_are_sorted_by_card_id(tree: Path):
    inputs = tree / "models" / "alpha" / "inputs"
    text = (inputs / "grids.yaml").read_text()
    (inputs / "zzz.yaml").write_text(text.replace("id: grids", "id: zzz"))
    (inputs / "aaa.yaml").write_text(
        text.replace("id: grids", "id: aaa").replace("base.csv", "first.csv")
    )

    paths = [f.path for f in alpha(tree).input_files()]

    assert paths[0] == "resources/{run}/first.csv"
    assert paths[2] == "resources/{run}/base.csv"


def test_board_slugs_are_unique_across_input_cards(tree: Path):
    inputs = tree / "models" / "alpha" / "inputs"
    slotted = (
        (inputs / "grids.yaml")
        .read_text()
        .replace(
            "reduce: sum}", "reduce: sum}\n  board:\n  - {slug: lines, title: Lines}"
        )
    )
    (inputs / "grids.yaml").write_text(slotted)
    (inputs / "aaa.yaml").write_text(slotted.replace("id: grids", "id: aaa"))

    with pytest.raises(KnowledgeError, match="reuse board slugs"):
        alpha(tree).input_files()


def test_input_files_are_empty_without_an_inputs_directory(tree: Path):
    shutil.rmtree(tree / "models" / "alpha" / "inputs")

    assert alpha(tree).input_files() == []


@pytest.mark.parametrize(
    "text",
    [
        "id: grids\ntitle: x\nfiles: nope\n",
        "id: grids\ntitle: x\nfiles: []\nmodels: []\n",
    ],
)
def test_a_malformed_input_card_raises(tree: Path, text: str):
    (tree / "models" / "alpha" / "inputs" / "grids.yaml").write_text(text)

    with pytest.raises(KnowledgeError, match="inputs/grids"):
        alpha(tree).input_files()


# --- the card format --------------------------------------------------------------


@pytest.mark.parametrize(
    ("rel", "old", "new"),
    [
        ("general/topics/alpha.md", "when_to_use:", "unknown_key: 1\nwhen_to_use:"),
        (
            "general/carriers/generation_conversion/wind.md",
            "summary:",
            "unknown_key: 1\nsummary:",
        ),
        ("general/methods/flat.md", "family:", "unknown_key: 1\nfamily:"),
        ("models/alpha/topics/alpha.md", "defaults:", "unknown_key: 1\ndefaults:"),
        (
            "models/alpha/carriers/generation_conversion/wind.md",
            "boundary:",
            "unknown_key: 1\nboundary:",
        ),
        (
            "models/alpha/methods/flat.md",
            "success_metric:",
            "unknown_key: 1\nsuccess_metric:",
        ),
        ("models/alpha/topics/alpha.md", "- id: flat", "- id: flat\n  unknown_key: 1"),
    ],
)
def test_an_unknown_key_fails_in_every_card_kind(
    tree: Path, rel: str, old: str, new: str
):
    edit(tree, rel, old, new)
    handle = alpha(tree)
    kind = next(k for k in ("carriers", "methods", "topics") if k in rel)
    listing = {
        "topics": handle.topics,
        "carriers": handle.carriers,
        "methods": handle.methods,
    }[kind]

    with pytest.raises(KnowledgeError, match="unknown_key"):
        listing()


@pytest.mark.parametrize(
    ("rel", "old", "new", "needle"),
    [
        ("general/topics/alpha.md", "---\nid: alpha", "id: alpha", "no frontmatter"),
        (
            "general/topics/alpha.md",
            "\n---\n\n## Concept",
            "\n\n## Concept",
            "not closed",
        ),
        ("general/topics/alpha.md", "id: alpha", "id: other", "'other'"),
        ("general/topics/alpha.md", "## Concept", "## Other", "Other"),
        (
            "general/topics/alpha.md",
            "---\n\n## Concept",
            "---\n\nstray\n\n## Concept",
            "outside",
        ),
        (
            "general/topics/alpha.md",
            "## Concept\n\nOnshore",
            "## Concept\n\n## Concept\n\nOnshore",
            "Concept",
        ),
        ("models/alpha/topics/alpha.md", "## Limitations", "## Other", "Limitations"),
        ("models/alpha/topics/alpha.md", "## Limitations", "## Other", "Other"),
        (
            "models/alpha/topics/alpha.md",
            "## Trade-offs",
            "## Extra\n\ny\n\n## Trade-offs",
            "Extra",
        ),
        (
            "models/alpha/topics/alpha.md",
            "---\n\n## Approach",
            "---\n\nstray\n\n## Approach",
            "outside",
        ),
        ("models/alpha/topics/alpha.md", "## Approach", "### Approach", "outside"),
    ],
)
def test_a_card_that_breaks_a_format_rule_names_the_card_and_the_section(
    tree: Path, rel: str, old: str, new: str, needle: str
):
    edit(tree, rel, old, new)

    with pytest.raises(KnowledgeError) as exc:
        alpha(tree).topics()

    message = str(exc.value)
    assert Path(rel).stem in message
    assert needle in message
    assert str(tree) not in message


def test_a_model_card_names_its_own_file(tree: Path):
    edit(tree, "models/alpha/methods/flat.md", "## Notes", "## Why")

    with pytest.raises(KnowledgeError, match=r"'models/alpha/methods/flat\.md'.*Notes"):
        alpha(tree).methods()


def test_headings_inside_code_fences_are_text(tree: Path):
    edit(
        tree,
        "models/alpha/topics/alpha.md",
        "- land eligibility",
        "```\n## Other\n```\n\n- land eligibility",
    )

    topic, _ = alpha(tree).topic("alpha")

    assert "## Other" in topic.prose["Limitations"]
    assert tuple(topic.prose) == knowledge.TOPIC_SECTIONS


def test_sections_out_of_order_are_named(tree: Path):
    edit(
        tree,
        "models/alpha/carriers/demand/electricity-load.md",
        "## Mechanism",
        "## Not covered\n\nx\n\n## Mechanism",
    )

    with pytest.raises(KnowledgeError, match=r"electricity-load.*Not covered"):
        alpha(tree).carrier("electricity-load")


def test_default_root_is_an_existing_directory():
    assert knowledge.default_root().is_dir()


def test_a_non_strict_door_returns_an_uncovered_card_without_a_section(tree: Path):
    (tree / "models" / "alpha" / "carriers" / "demand" / "electricity-load.md").unlink()
    handle = alpha(tree)

    topic, topic_section = handle.topic("beta", strict=False)
    carrier, carrier_section = handle.carrier("electricity-load", strict=False)
    method, _ = handle.method("dir", strict=False)

    assert (topic.id, topic_section) == ("beta", None)
    assert (carrier.id, carrier_section) == ("electricity-load", None)
    assert method.id == "dir"


def test_a_non_strict_door_still_raises_for_an_unknown_id():
    handle = fixture_knowledge()

    with pytest.raises(KnowledgeError, match="No topic 'nope'"):
        handle.topic("nope", strict=False)
    with pytest.raises(KnowledgeError, match="No carrier 'nope'"):
        handle.carrier("nope", strict=False)
    with pytest.raises(KnowledgeError, match="No method 'nope'"):
        handle.method("nope", strict=False)


def test_a_non_strict_door_on_the_general_only_handle_returns_the_concept():
    topic, section = fixture_knowledge(None).topic("alpha", strict=False)

    assert section is None
    assert not topic.covered


# --- ladder entry data and pointer cards ------------------------------------------

HYDRO = "models/alpha/carriers/generation_conversion/hydro.md"
LOAD = "models/alpha/carriers/demand/electricity-load.md"


def _point(tree: Path, rel: str, target: str, extra: str = "", body: str = "") -> None:
    (tree / rel).write_text(f"---\npart_of: {target}\n{extra}---\n{body}")


def test_a_pointer_card_composes_to_the_cards_it_is_part_of(tree: Path):
    _point(tree, HYDRO, "wind")

    carrier, section = alpha(tree).carrier("hydro")
    _, wind = alpha(tree).carrier("wind")

    assert carrier.part_of == "wind"
    assert carrier.covered
    assert section == wind
    assert carrier.general_text.startswith("---\nid: hydro\n")
    assert (
        "alpha covers this in carriers/wind: read and cite that card." in carrier.text
    )
    assert carrier.model_text is not None
    assert carrier.text.endswith(carrier.model_text)
    assert "renewable.onwind.capacity_per_sqkm" in carrier.model_text


def test_a_card_that_is_not_a_pointer_has_no_part_of():
    carrier, _ = fixture_knowledge().carrier("wind")

    assert carrier.part_of is None


def test_a_pointer_to_a_pointer_raises(tree: Path):
    _point(tree, HYDRO, "wind")
    _point(tree, LOAD, "hydro")

    with pytest.raises(KnowledgeError, match="which is itself part of another card"):
        alpha(tree).carrier("electricity-load")


def test_a_pointer_to_no_card_raises(tree: Path):
    _point(tree, HYDRO, "solar")

    with pytest.raises(KnowledgeError, match="part of 'solar', which has no card"):
        alpha(tree).carrier("hydro")


def test_a_pointer_with_another_field_raises(tree: Path):
    _point(tree, HYDRO, "wind", extra="boundary: []\n")

    with pytest.raises(
        KnowledgeError, match="no other field, and this one has boundary"
    ):
        alpha(tree).carrier("hydro")


def test_a_pointer_with_a_body_raises(tree: Path):
    _point(tree, HYDRO, "wind", body="\n## Approach\n\nText.\n")

    with pytest.raises(KnowledgeError, match="part of another card and has a body"):
        alpha(tree).carrier("hydro")


@pytest.mark.parametrize(
    "entry",
    [
        {"variant": "v", "rung": "L1", "config": {"a.b": 1, "a.c.<year>": "<share>"}},
        {"variant": "v", "rung": "L2", "edit": {"file": "scripts/x.py", "place": "f"}},
        {"variant": "v", "rung": "L3", "edit": {"file": "data/x.csv"}},
        {
            "variant": "v",
            "rung": "L2",
            "edit": [{"file": "scripts/x.py", "place": "f"}, {"file": "data/x.csv"}],
            "config": {"a.b": True},
        },
        {"variant": "v", "rung": "L5", "nearest": "the share entry"},
    ],
)
def test_a_ladder_entry_carries_the_content_its_rung_allows(entry: dict):
    rung = knowledge.cards.BoundaryRung.model_validate(entry)

    assert rung.rung == entry["rung"]


def test_a_ladder_entry_lists_its_edit_places():
    one = knowledge.cards.BoundaryRung.model_validate(
        {"variant": "v", "rung": "L3", "edit": {"file": "data/x.csv"}}
    )
    two = knowledge.cards.BoundaryRung.model_validate(
        {
            "variant": "v",
            "rung": "L2",
            "edit": [{"file": "scripts/x.py", "place": "f"}, {"file": "data/x.csv"}],
        }
    )

    assert [p.file for p in one.edits] == ["data/x.csv"]
    assert [p.file for p in two.edits] == ["scripts/x.py", "data/x.csv"]


@pytest.mark.parametrize(
    ("entry", "match"),
    [
        ({"variant": "v", "rung": "L2", "config": {"a": 1}}, "config only on L0/L1"),
        ({"variant": "v", "rung": "L2", "edit": []}, "edit names no place"),
        (
            {"variant": "v", "rung": "L3", "edit": [{"file": "rules/x.smk"}]},
            "not under scripts/ or data/",
        ),
        ({"variant": "v", "rung": "L1", "edit": {"file": "scripts/x.py"}}, "edit only"),
        (
            {"variant": "v", "rung": "L2", "edit": {"file": "rules/x.smk"}},
            "not under scripts/ or data/",
        ),
        ({"variant": "v", "rung": "L1", "nearest": "x"}, "nearest only on L4/L5"),
    ],
)
def test_a_ladder_entry_refuses_content_its_rung_does_not_allow(
    entry: dict, match: str
):
    with pytest.raises(ValueError, match=match):
        knowledge.cards.BoundaryRung.model_validate(entry)
