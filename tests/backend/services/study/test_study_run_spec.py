"""run_spec: the template/merge helpers and the bundle run spec."""

from pathlib import Path

import pytest
import yaml
from yaml.constructor import BaseConstructor

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.study import (
    Invocation,
    VerifyNetwork,
    VerifyTemplate,
)
from pypsa_app.backend.services.study.run_spec import (
    build_run_spec,
    checked_config,
    effective_config,
    refuse_oversized_paths,
    render_templates,
    run_folder,
    run_targets,
    verify_pairs,
)
from pypsa_app.backend.workflows.profile import (
    GENERIC_CONFIG,
    RunTemplates,
    WorkflowProfile,
    get_profile,
)
from tests.support.study import make_bundle, make_change
from tests.support.yaml_bombs import YAML_BOMBS

MODEL = "pypsa-eur"


def _eur() -> WorkflowProfile:
    profile = get_profile(MODEL)
    assert profile is not None
    return profile


def test_profile_renders_against_the_workdir_config(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.default.yaml").write_text(
        yaml.safe_dump({"run": {"name": "r"}, "planning_horizons": [2030, 2050]})
    )
    profile = _eur()

    cfg = effective_config(
        tmp_path, yaml.safe_dump(profile.run.base_config), profile.config
    )

    assert cfg["solving"]["solver"]["name"] == "highs"
    assert render_templates(profile.run.targets, cfg, profile.run.run_dir) == [
        "resources/r/networks/composed_2030.nc",
        "resources/r/networks/composed_2050.nc",
        "results/r/networks/solved_2030.nc",
        "results/r/networks/solved_2050.nc",
        "cell_capacity_factors",
        "availability_rasters",
    ]


def test_effective_config_layers_default_installed_and_overlay(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.default.yaml").write_text(
        yaml.safe_dump({"run": {"name": "default"}, "scenario": {"opts": [""]}})
    )
    (tmp_path / "config" / "config.yaml").write_text(
        yaml.safe_dump({"run": {"name": "installed"}, "countries": ["GB"]})
    )
    overlay_text = yaml.safe_dump({"run": {"name": "overlay"}})

    cfg = effective_config(tmp_path, overlay_text, GENERIC_CONFIG)

    assert cfg["run"]["name"] == "overlay"
    assert cfg["countries"] == ["GB"]
    assert cfg["scenario"]["opts"] == [""]


def test_effective_config_reads_the_config_files_again_only_when_they_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = tmp_path / "config" / "config.default.yaml"
    default.parent.mkdir()
    default.write_text(yaml.safe_dump({"run": {"name": "first"}}))
    loads = []
    real_load = BaseConstructor.get_single_data
    monkeypatch.setattr(
        BaseConstructor,
        "get_single_data",
        lambda loader: loads.append(loader) or real_load(loader),
    )

    first = effective_config(tmp_path, "", GENERIC_CONFIG)
    again = effective_config(tmp_path, "", GENERIC_CONFIG)
    read = len(loads)
    default.write_text(yaml.safe_dump({"run": {"name": "second, edited"}}))
    edited = effective_config(tmp_path, "", GENERIC_CONFIG)

    assert first["run"]["name"] == again["run"]["name"] == "first"
    assert read == 3
    assert edited["run"]["name"] == "second, edited"


@pytest.mark.parametrize(
    ("cfg", "template", "expected"),
    [
        ({"clusters": [5]}, "base_s_{scenario.clusters}.nc", ["base_s_5.nc"]),
        (
            {"planning_horizons": [2030, 2050]},
            "networks/base_{scenario.planning_horizons}.nc",
            ["networks/base_2030.nc", "networks/base_2050.nc"],
        ),
    ],
    ids=["single-element-collapses", "multi-element-fans-out"],
)
def test_render_templates_collapses_or_fans_out_a_list(
    cfg: dict[str, list[int]], template: str, expected: list[str]
) -> None:
    assert render_templates([template], {"scenario": cfg}) == expected


def test_render_templates_missing_key_raises() -> None:
    with pytest.raises(UnprocessableError, match=r"scenario\.missing"):
        render_templates(["base_{scenario.missing}.nc"], {"scenario": {}})


# --- run_targets / verify_pairs ----------------------------------------------


def _profile() -> WorkflowProfile:
    return WorkflowProfile(
        id=MODEL,
        display_name="X",
        repo_url="https://example.org/x",
        pinned_ref="abc",
        run=RunTemplates(
            targets=("all",),
            verify={"prepared": "resources/base.nc", "solved": "results/base.nc"},
        ),
        specs={"keys": ()},
    )


_BASE_PAIRS = [("prepared", "resources/base.nc"), ("solved", "results/base.nc")]
_EXTRA = VerifyTemplate(stage="collected", path="results/extra.nc")
_ONLY = VerifyTemplate(stage="solved", path="results/only.nc")


@pytest.mark.parametrize(
    ("invocation", "targets"),
    [
        (None, ["all"]),
        (Invocation(extra_targets=["extra"]), ["all", "extra"]),
        (Invocation(targets=["only"], extra_targets=["ignored"]), ["only"]),
    ],
    ids=["default", "extends", "replaces"],
)
def test_run_targets_extend_or_replace_the_profiles(
    invocation: Invocation | None, targets: list[str]
) -> None:
    assert run_targets(_profile(), invocation) == targets


@pytest.mark.parametrize(
    ("invocation", "pairs"),
    [
        (None, _BASE_PAIRS),
        (
            Invocation(verify_networks=[_EXTRA]),
            [*_BASE_PAIRS, ("collected", "results/extra.nc")],
        ),
        (
            Invocation(replace_verify_networks=[_ONLY], verify_networks=[_EXTRA]),
            [("solved", "results/only.nc"), ("collected", "results/extra.nc")],
        ),
    ],
    ids=["default-order", "appends", "replaces-then-appends"],
)
def test_verify_pairs_default_append_or_replace(
    invocation: Invocation | None, pairs: list[tuple[str, str]]
) -> None:
    assert verify_pairs(_profile(), invocation) == pairs


@pytest.mark.parametrize(
    ("run", "expected"),
    [
        ({"name": "r"}, "results/r/networks/solved_2030.nc"),
        ({"name": ""}, "results/networks/solved_2030.nc"),
        ({"name": "r", "prefix": "p"}, "results/p/r/networks/solved_2030.nc"),
        ({"name": "", "prefix": "p"}, "results/p/networks/solved_2030.nc"),
    ],
)
def test_profile_renders_the_run_dir_like_pypsa_eur(
    run: dict[str, str], expected: str
) -> None:
    cfg = {"run": run, "planning_horizons": [2030]}

    profile = _eur()

    assert expected in render_templates(profile.run.targets, cfg, profile.run.run_dir)


def test_run_dir_is_not_derived_without_run_dir_keys() -> None:
    with pytest.raises(UnprocessableError, match="run_dir"):
        render_templates(["x/{run_dir}y"], {"run": {"name": "r"}})


def test_no_profile_leaves_only_the_invocations_entries() -> None:
    invocation = Invocation(
        extra_targets=["t.nc"],
        verify_networks=[VerifyTemplate(stage="solved", path="results/n.nc")],
    )

    assert run_targets(None, None) == []
    assert verify_pairs(None, None) == []
    assert run_targets(None, invocation) == ["t.nc"]
    assert verify_pairs(None, invocation) == [("solved", "results/n.nc")]


# --- build_run_spec ------------------------------------------------------------


def _workdir(tmp_path: Path) -> Path:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.default.yaml").write_text(
        yaml.safe_dump({"run": {"name": "r"}, "planning_horizons": [2030]})
    )
    return tmp_path


def test_build_run_spec_folds_a_change_and_renders_targets_and_verify(
    tmp_path: Path,
) -> None:
    profile = _eur()
    bundle = make_bundle(
        make_change("planning_horizons", [2040], book="specs", card="countries"),
        make_change("solving.solver.name", "gurobi", book="specs", card="countries"),
    )

    before = yaml.safe_dump(profile.run.base_config)

    spec = build_run_spec(_workdir(tmp_path), profile, bundle)

    config = yaml.safe_load(spec.config_text)
    assert config["planning_horizons"] == [2040]
    assert config["solving"]["solver"]["name"] == "gurobi"
    assert profile.run.base_config["solving"]["solver"]["name"] != "gurobi"
    assert yaml.safe_dump(profile.run.base_config) == before
    assert spec.targets == [
        "resources/r/networks/composed_2040.nc",
        "results/r/networks/solved_2040.nc",
        "cell_capacity_factors",
        "availability_rasters",
    ]
    assert spec.verify == [
        VerifyNetwork(stage="prepared", path="resources/r/networks/composed_2040.nc"),
        VerifyNetwork(stage="solved", path="results/r/networks/solved_2040.nc"),
    ]


def test_build_run_spec_folds_the_reference_between_the_base_and_the_changes(
    tmp_path: Path,
) -> None:
    profile = _eur()
    bundle = make_bundle(
        make_change("run.name", "mine", book="specs", card="scenarios"),
        reference="some-run",
    )
    reference = {
        "run": {"name": "some-run"},
        "foresight": "myopic",
        "solving": {"solver": {"name": "gurobi"}},
    }

    spec = build_run_spec(_workdir(tmp_path), profile, bundle, reference)

    config = yaml.safe_load(spec.config_text)
    # The reference wins over the base config, a change over the reference.
    assert config["solving"]["solver"] == {"name": "gurobi", "options": "highs-default"}
    assert config["foresight"] == "myopic"
    assert config["run"]["name"] == "mine"
    assert spec.targets[0] == "resources/mine/networks/composed_2030.nc"
    assert reference["run"]["name"] == "some-run"


def test_build_run_spec_writes_a_year_key_as_the_defaults_int(tmp_path: Path) -> None:
    workdir = _workdir(tmp_path)
    (workdir / "config" / "config.default.yaml").write_text(
        yaml.safe_dump(
            {
                "run": {"name": "r"},
                "planning_horizons": [2030],
                "sector": {"share": {2020: 0.0, 2030: 0.1}},
            }
        )
    )
    bundle = make_bundle(
        make_change("sector.share.2030", 0.2, book="specs", card="scenarios")
    )

    spec = build_run_spec(workdir, _eur(), bundle)

    # A string '2030' beside the defaults' int keys breaks snakemake's param hashing.
    assert yaml.safe_load(spec.config_text)["sector"]["share"] == {2030: 0.2}


def test_build_run_spec_types_the_year_keys_of_a_mapping_value(tmp_path: Path) -> None:
    workdir = _workdir(tmp_path)
    defaults = {
        "run": {"name": "r"},
        "planning_horizons": [2030],
        "sector": {"land_transport_electric_share": {2020: 0.0, 2030: 0.1}},
    }
    (workdir / "config" / "config.default.yaml").write_text(yaml.safe_dump(defaults))
    bundle = make_bundle(
        make_change(
            "sector.land_transport_electric_share",
            {"2030": 0.2},
            book="specs",
            card="scenarios",
        )
    )

    spec = build_run_spec(workdir, _eur(), bundle)

    folded = yaml.safe_load(spec.config_text)
    assert folded["sector"]["land_transport_electric_share"] == {2030: 0.2}
    merged = {**defaults["sector"]["land_transport_electric_share"]}
    merged.update(folded["sector"]["land_transport_electric_share"])
    assert {type(k) for k in merged} == {int}


def test_build_run_spec_without_a_profile_uses_the_invocation_only(
    tmp_path: Path,
) -> None:
    invocation = Invocation(
        extra_targets=["out/{run.name}.nc"],
        verify_networks=[VerifyTemplate(stage="solved", path="out/{run.name}.nc")],
    )

    spec = build_run_spec(
        _workdir(tmp_path),
        None,
        make_bundle(
            make_change("run.name", "z", book="specs", card="countries"),
            invocation=invocation,
        ),
    )

    assert yaml.safe_load(spec.config_text) == {"run": {"name": "z"}}
    assert spec.targets == ["out/z.nc"]
    assert spec.verify == [VerifyNetwork(stage="solved", path="out/z.nc")]


@pytest.mark.parametrize("name", ["alpha", "./alpha", "other/../alpha"])
def test_the_run_folder_is_canonical(tmp_path: Path, name: str) -> None:
    assert run_folder(tmp_path, _eur(), {"run": {"name": name}}) == "alpha/"


def test_an_unprofiled_overlay_has_no_run_folder_however_large_its_dump(
    tmp_path: Path,
) -> None:
    # Under 1 MiB as written, over it once a dump escapes each letter.
    overlay = {"name": "\u00e9" * 300_000}

    assert run_folder(tmp_path, None, overlay) == ""


def test_a_non_mapping_default_config_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.default.yaml").write_text("[one, two]\n")

    assert run_folder(tmp_path, _eur(), {"run": {"name": "a"}}) == "a/"


def test_a_template_over_the_path_cap_is_refused_before_rendering() -> None:
    # 30 values six times over: 729 million paths if rendered.
    cfg = {"years": list(range(30))}

    with pytest.raises(UnprocessableError, match="10,000"):
        render_templates(["{years}" * 6], cfg)


def test_the_builder_counts_targets_and_verify_paths_together(tmp_path: Path) -> None:
    # 100 * 60 targets and as many verify paths, each under the cap alone.
    template = "{a}_{b}.nc"
    invocation = Invocation(
        extra_targets=[template],
        verify_networks=[VerifyTemplate(stage="solved", path=template)],
    )
    bundle = make_bundle(
        make_change("a", list(range(100)), book="specs", card="countries"),
        make_change("b", list(range(60)), book="specs", card="countries"),
        invocation=invocation,
    )

    with pytest.raises(UnprocessableError, match="10,000"):
        build_run_spec(_workdir(tmp_path), None, bundle)


def test_long_values_are_refused_before_rendering() -> None:
    # Exactly 10,000 paths of 80,000 characters each.
    cfg = {"a": "x" * 500, "b": list(range(10_000))}

    with pytest.raises(UnprocessableError, match="characters"):
        render_templates(["{a}" * 160 + "{b}"], cfg)


def test_the_run_dir_counts_towards_the_characters() -> None:
    cfg = {"run": {"name": "x" * 5000}, "b": list(range(3000))}

    with pytest.raises(UnprocessableError, match="characters"):
        refuse_oversized_paths(["{run_dir}{b}"], cfg, ["run.name"])


def test_exactly_the_cap_renders() -> None:
    cfg = {"a": list(range(100)), "b": list(range(100))}

    assert len(render_templates(["{a}_{b}"], cfg)) == 10_000


def test_two_lists_fan_out_in_placeholder_order() -> None:
    cfg = {"year": [2030, 2050], "opt": ["a", "b"]}

    assert render_templates(["{year}/{opt}.nc", "x"], cfg) == [
        "2030/a.nc",
        "2030/b.nc",
        "2050/a.nc",
        "2050/b.nc",
        "x",
    ]


def test_a_config_value_with_braces_is_literal_text() -> None:
    cfg = {"run": {"name": "{other.key}"}, "other": {"key": "expanded"}}

    assert render_templates(["out/{run.name}.nc"], cfg) == ["out/{other.key}.nc"]


@pytest.mark.parametrize("bomb", YAML_BOMBS.values(), ids=YAML_BOMBS.keys())
@pytest.mark.parametrize("name", ["config.default.yaml", "config.yaml"])
def test_a_bomb_in_a_project_config_gives_no_run_spec(
    tmp_path: Path, name: str, bomb: str
) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / name).write_text(bomb)

    with pytest.raises(UnprocessableError, match="project's config is too large"):
        build_run_spec(tmp_path, _eur(), make_bundle(make_change()))


@pytest.mark.parametrize("bomb", YAML_BOMBS.values(), ids=YAML_BOMBS.keys())
def test_a_bomb_as_overlay_is_refused(tmp_path: Path, bomb: str) -> None:
    with pytest.raises(UnprocessableError, match="run's config is too large"):
        checked_config(tmp_path, bomb, GENERIC_CONFIG)


def test_an_unreadable_overlay_is_refused_without_its_text(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError) as refusal:
        checked_config(tmp_path, "secret: hunter2: x\n", GENERIC_CONFIG)

    assert "hunter2" not in str(refusal.value)
