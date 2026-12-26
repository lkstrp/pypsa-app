"""Tests for `runner.snakemake_args`: parse, merge and render over the sticky
flag family, the denied flags and the client-boundary reserved flags."""

from __future__ import annotations

import pytest

from runner.snakemake_args import (
    DENIED_FLAGS,
    RESERVED_FLAGS,
    STICKY_FLAGS,
    DeniedFlagError,
    ReservedFlagError,
    SnakemakeArgs,
    SnakemakeArgsError,
    merge,
    parse,
    parse_client_args,
    render,
    targets,
)


def test_constants() -> None:
    assert STICKY_FLAGS == (
        "--set-resources",
        "--set-threads",
        "--set-scatter",
        "--set-resource-scopes",
        "--config",
    )
    assert DENIED_FLAGS == (
        "--delete-all-output",
        "--delete-temp-output",
        "--unlock",
        "--cleanup-metadata",
        "--cleanup-shadow",
        "--touch",
        "--dry-run",
        "--directory",
    )
    assert RESERVED_FLAGS == (
        "--profile",
        "--workflow-profile",
        "--executor",
        "--configfile",
        "--logger",
    )


def test_repeated_flags_parse_into_one_family() -> None:
    parsed = parse(
        [
            "--set-resources",
            "a:mem=1",
            "--set-resources",
            "b:mem=2",
            "--set-resources",
            "c:mem=3",
        ]
    )
    assert parsed.sticky["--set-resources"] == {
        "a:mem": "1",
        "b:mem": "2",
        "c:mem": "3",
    }
    assert parsed.tail == ()


def test_space_form_takes_every_value_until_next_flag() -> None:
    parsed = parse(["--set-threads", "a=1", "b=2", "--keep-going"])
    assert parsed.sticky["--set-threads"] == {"a": "1", "b": "2"}
    assert parsed.tail == ("--keep-going",)


def test_last_value_for_a_key_wins() -> None:
    parsed = parse(
        ["--set-resources", "a:mem=1", "--set-resources", "a:mem=2", "a:mem=3"]
    )
    assert parsed.sticky["--set-resources"] == {"a:mem": "3"}


def test_value_splits_on_first_equals() -> None:
    parsed = parse(["--config", "k=a=b"])
    assert parsed.sticky["--config"] == {"k": "a=b"}


def test_equals_form_takes_one_value_and_leaves_rest_in_tail() -> None:
    parsed = parse(["--set-threads=a=1", "target", "--set-threads=b=2"])
    assert parsed.sticky["--set-threads"] == {"a": "1", "b": "2"}
    assert parsed.tail == ("target",)


def test_short_config_alias_merges_with_long() -> None:
    parsed = parse(["-C", "a=1", "--config", "b=2", "--config=c=3"])
    assert parsed.sticky["--config"] == {"a": "1", "b": "2", "c": "3"}
    assert "-C" not in parsed.sticky
    assert render(parsed) == ["--config", "a=1", "b=2", "c=3"]


def test_unknown_flags_round_trip_in_order() -> None:
    argv = [
        "--cores",
        "4",
        "--keep-going",
        "--set-res",
        "a:mem=1",
        "--rerun-triggers",
        "mtime",
        "--keep-going",
        "target",
        "--configfile",
        "x.yaml",
    ]
    parsed = parse(argv)
    assert parsed.sticky == {}
    assert list(parsed.tail) == argv
    assert render(parsed) == argv


@pytest.mark.parametrize(
    ("token", "flag"),
    [
        ("--unl", "--unlock"),
        ("--u", "--unlock"),
        ("--unlock=x", "--unlock"),
        ("--delete-all", "--delete-all-output"),
        ("--delete-all-output=1", "--delete-all-output"),
        ("--delete-all=1", "--delete-all-output"),
        ("--tou", "--touch"),
        ("--direc", "--directory"),
        ("--cleanup-m", "--cleanup-metadata"),
        ("--delete-t=1", "--delete-temp-output"),
    ],
)
def test_abbreviated_denied_flags_are_refused(token: str, flag: str) -> None:
    with pytest.raises(DeniedFlagError) as exc:
        parse(["--cores", "1", token])
    assert exc.value.flag == flag
    assert token in str(exc.value)


def test_token_longer_than_a_denied_flag_is_not_matched() -> None:
    argv = ["--until", "x", "--touches"]
    assert list(parse(argv).tail) == argv
    assert list(parse_client_args(argv).tail) == argv


@pytest.mark.parametrize(
    ("token", "flag"),
    [
        ("-t", "--touch"),
        ("-n", "--dry-run"),
        ("-d", "--directory"),
        ("-dfoo", "--directory"),
        ("--dryrun", "--dry-run"),
        ("--cm", "--cleanup-metadata"),
        ("-pn", "--dry-run"),
        ("-np", "--dry-run"),
    ],
)
def test_denied_aliases_and_short_clusters_are_refused(token: str, flag: str) -> None:
    with pytest.raises(DeniedFlagError) as exc:
        parse([token])
    assert exc.value.flag == flag
    assert f"{token} (resolves to {flag})" in str(exc.value)
    with pytest.raises(DeniedFlagError):
        parse_client_args([token])


@pytest.mark.parametrize(
    ("argv", "flag", "owner"),
    [
        (["--configfile", "x"], "--configfile", "set by the run request"),
        (["--configfiles", "x"], "--configfile", "set by the run request"),
        (["--conf", "x"], "--configfile", "set by the run request"),
        (["--prof", "p"], "--profile", "set by the compute backend"),
        (["--profile", "p"], "--profile", "set by the compute backend"),
        (["-e", "slurm"], "--executor", "set by the compute backend"),
        (["-pe", "x"], "--executor", "set by the compute backend"),
        (["--executor=slurm"], "--executor", "set by the compute backend"),
        (
            ["--workflow-profile", "p"],
            "--workflow-profile",
            "set by the compute backend",
        ),
        (["--logger", "x"], "--logger", "owned by the runner"),
    ],
)
def test_reserved_flags_are_refused_only_at_the_client_boundary(
    argv: list[str], flag: str, owner: str
) -> None:
    assert list(parse(argv).tail) == argv
    with pytest.raises(ReservedFlagError) as exc:
        parse_client_args(["--cores", "1", *argv])
    assert exc.value.flag == flag
    assert exc.value.owner == owner
    assert isinstance(exc.value, SnakemakeArgsError)
    message = str(exc.value)
    assert owner in message
    assert argv[0] in message
    assert flag in message


@pytest.mark.parametrize(
    "argv",
    [
        ["--cores", "4"],
        ["-c4"],
        ["-j", "8"],
        ["--forceall"],
        ["-F"],
        ["--until", "r"],
        ["--omit-from", "r"],
        ["--rerun-triggers", "mtime"],
        ["--keep-going"],
        ["--logger-foo-bar", "x"],
    ],
)
def test_workflow_controls_pass_both_checks(argv: list[str]) -> None:
    assert list(parse(argv).tail) == argv
    assert list(parse_client_args(argv).tail) == argv


@pytest.mark.parametrize(
    "argv", [["--config", "k=v"], ["-Ck=v"], ["-pC", "k=v"], ["-pCk=v"]]
)
def test_config_stays_sticky_at_the_client_boundary(argv: list[str]) -> None:
    assert parse_client_args(argv).sticky["--config"] == {"k": "v"}


def test_client_boundary_refuses_denied_flags() -> None:
    with pytest.raises(DeniedFlagError) as exc:
        parse_client_args(["--unlock"])
    assert exc.value.flag == "--unlock"


def test_listed_flags_after_double_dash_are_positionals() -> None:
    argv = ["--", "--profile", "-n", "--touch", "--configfile"]
    assert parse_client_args(argv).positionals == tuple(argv[1:])


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["a", "b", "--cores", "4"], ["a", "b"]),
        (["--forceall", "a"], ["a"]),
        (["-pF", "a", "b"], ["a", "b"]),
        (["-j", "4"], []),
        (["-pj", "4", "--", "a", "-b"], ["a", "-b"]),
    ],
    ids=["leading", "switch", "cluster", "value", "double-dash"],
)
def test_targets_are_the_bare_words_no_flag_can_take(
    argv: list[str], expected: list[str]
) -> None:
    assert targets(argv) == expected


def test_empty_name_with_value_is_opaque_not_denied() -> None:
    assert list(parse(["--=x"]).tail) == ["--=x"]


def test_abbreviated_denied_flag_after_double_dash_is_a_positional() -> None:
    assert parse(["--", "--unl"]).positionals == ("--unl",)


def test_fused_short_config_parses_as_config() -> None:
    parsed = parse(["-Ck=v", "-C=a=1", "-C", "b=2"])
    assert parsed.sticky["--config"] == {"k": "v", "a": "1", "b": "2"}
    assert parsed.tail == ()
    assert render(parsed) == ["--config", "k=v", "a=1", "b=2"]


def test_separate_switch_and_short_config_merge_over_a_default() -> None:
    merged = merge(parse(["--config", "b=2"]), parse_client_args(["-p", "-C", "a=1"]))
    assert render(merged) == ["-p", "--config", "b=2", "a=1"]


@pytest.mark.parametrize("argv", [["-jC"], ["-jC", "a=1"]])
def test_c_as_the_value_of_a_value_taking_short_flag_stays_in_the_tail(
    argv: list[str],
) -> None:
    parsed = parse(argv)
    assert parsed.sticky == {}
    assert render(parsed) == argv


@pytest.mark.parametrize("request_args", [["-pC", "a=1"], ["-pCa=1"]])
def test_clustered_short_config_merges_over_a_default(request_args: list[str]) -> None:
    default = parse(["--config", "b=2"])
    rendered = render(merge(default, parse_client_args(request_args)))
    assert rendered == ["-p", "--config", "b=2", "a=1"]
    assert rendered == render(merge(default, parse_client_args(["-p", "-C", "a=1"])))


def test_clustered_short_config_takes_every_value() -> None:
    parsed = parse(["-pC", "a=1", "b=2"])
    assert parsed.sticky == {"--config": {"a": "1", "b": "2"}}
    assert parsed.tail == ("-p",)


def test_multi_switch_cluster_keeps_its_switches() -> None:
    parsed = parse(["-pkC", "a=1"])
    assert parsed.sticky == {"--config": {"a": "1"}}
    assert parsed.tail == ("-pk",)


def test_clustered_short_config_switches_keep_their_position() -> None:
    parsed = parse(["--cores", "1", "-pC", "a=1", "--keep-going"])
    assert render(parsed) == ["--cores", "1", "-p", "--keep-going", "--config", "a=1"]


def test_clustered_short_config_with_equals_takes_one_value() -> None:
    parsed = parse(["-pC=a=1"])
    assert parsed.sticky == {"--config": {"a": "1"}}
    assert parsed.tail == ("-p",)


def test_clustered_short_config_with_a_denied_switch_is_refused() -> None:
    with pytest.raises(DeniedFlagError) as exc:
        parse(["-npC", "a=1"])
    assert exc.value.flag == "--dry-run"


def test_clustered_short_config_in_the_default_layer_merges() -> None:
    merged = merge(parse(["-pC", "b=2"]), parse_client_args(["-C", "b=3", "a=1"]))
    assert render(merged) == ["-p", "--config", "b=3", "a=1"]


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["-pC"], "--config needs at least one key=value"),
        (["-pC", "notapair"], "--config value 'notapair' is not key=value"),
    ],
)
def test_clustered_short_config_errors_match_the_short_flag(
    argv: list[str], message: str
) -> None:
    with pytest.raises(SnakemakeArgsError) as exc:
        parse(argv)
    assert str(exc.value) == message
    with pytest.raises(SnakemakeArgsError) as standalone:
        parse(["-C", *argv[1:]])
    assert str(standalone.value) == message


def test_configfile_is_not_config() -> None:
    parsed = parse(["--configfile", "x.yaml", "--config", "a=1"])
    assert parsed.tail == ("--configfile", "x.yaml")
    assert parsed.sticky["--config"] == {"a": "1"}


def test_positionals_preserved_and_denied_ignored_after_double_dash() -> None:
    parsed = parse(["--cores", "1", "--", "--unlock", "--config", "a=1", "t"])
    assert parsed.positionals == ("--unlock", "--config", "a=1", "t")
    assert parsed.tail == ("--cores", "1")
    assert not parsed.sticky.get("--config")
    assert render(parsed) == ["--cores", "1", "--", "--unlock", "--config", "a=1", "t"]


def test_merge_later_layer_wins_per_key_and_disjoint_keys_survive() -> None:
    default = parse(["--set-resources", "a:mem=1", "b:mem=2", "--cores", "1"])
    run = parse(["--set-resources", "a:mem=9", "c:mem=3", "--keep-going", "--", "x"])
    merged = merge(default, run)
    assert merged.sticky["--set-resources"] == {
        "a:mem": "9",
        "b:mem": "2",
        "c:mem": "3",
    }
    assert merged.tail == ("--cores", "1", "--keep-going")
    assert merged.positionals == ("x",)


def test_merge_of_nothing_is_empty() -> None:
    assert render(merge()) == []


def test_render_orders_tail_families_then_positionals() -> None:
    parsed = parse(
        [
            "--config",
            "a=1",
            "--set-threads",
            "r=2",
            "--cores",
            "4",
            "--set-resources",
            "r:mem=3",
            "--",
            "t",
        ]
    )
    assert render(parsed) == [
        "--cores",
        "4",
        "--set-resources",
        "r:mem=3",
        "--set-threads",
        "r=2",
        "--config",
        "a=1",
        "--",
        "t",
    ]


def test_render_emits_no_flag_for_empty_family() -> None:
    assert render(
        SnakemakeArgs(sticky={"--config": {}}, tail=("-n",), positionals=())
    ) == ["-n"]


@pytest.mark.parametrize("args", [None, []])
def test_empty_input_renders_empty(args: list[str] | None) -> None:
    assert render(parse(args)) == []


@pytest.mark.parametrize(
    ("argv", "flag"),
    [
        (["--unlock"], "--unlock"),
        (["--cores", "1", "--delete-all-output=x"], "--delete-all-output"),
        (["--delete-all-output"], "--delete-all-output"),
    ],
)
def test_denied_flags_raise(argv: list[str], flag: str) -> None:
    with pytest.raises(DeniedFlagError) as exc:
        parse(argv)
    assert exc.value.flag == flag
    assert flag in str(exc.value)
    assert isinstance(exc.value, SnakemakeArgsError)


@pytest.mark.parametrize(
    ("argv", "flag"),
    [
        (["--set-threads"], "--set-threads"),
        (["--set-threads", "--dry-run"], "--set-threads"),
        (["--set-resources", "foo"], "--set-resources"),
        (["--config=foo"], "--config"),
        (["-C"], "--config"),
        (["-pC"], "--config"),
        (["-pC", "notapair"], "--config"),
        (["--set-thr", "foo"], "--set-threads"),
    ],
)
def test_malformed_sticky_raises(argv: list[str], flag: str) -> None:
    with pytest.raises(SnakemakeArgsError) as exc:
        parse(argv)
    assert exc.value.flag == flag
    assert flag in str(exc.value)


def test_ambiguous_config_prefix_stays_in_the_tail() -> None:
    argv = ["--cores", "1", "--conf", "x", "--keep-going"]
    parsed = parse(argv)
    assert parsed.sticky == {}
    assert render(parsed) == argv


@pytest.mark.parametrize(
    ("argv", "flag", "family"),
    [
        (["--set-resources", "a:mem=1"], "--set-resources", {"a:mem": "1"}),
        (["--set-resources=a:mem=1"], "--set-resources", {"a:mem": "1"}),
        (["--set-threads", "a=1"], "--set-threads", {"a": "1"}),
        (["--set-threads=a=1"], "--set-threads", {"a": "1"}),
        (["--set-scatter", "s=2"], "--set-scatter", {"s": "2"}),
        (["--set-scatter=s=2"], "--set-scatter", {"s": "2"}),
        (["--set-resource-scopes", "r=local"], "--set-resource-scopes", {"r": "local"}),
        (["--set-resource-scopes=r=local"], "--set-resource-scopes", {"r": "local"}),
        (["--config", "k=v"], "--config", {"k": "v"}),
        (["--config=k=v"], "--config", {"k": "v"}),
        (["-C", "k=v"], "--config", {"k": "v"}),
        (["-Ck=v"], "--config", {"k": "v"}),
    ],
)
def test_exact_and_inline_sticky_spellings_parse_into_their_family(
    argv: list[str], flag: str, family: dict[str, str]
) -> None:
    parsed = parse(argv)
    assert parsed.sticky == {flag: family}
    assert parsed.tail == ()


def test_abbreviated_client_sticky_flag_overrides_the_default_per_key() -> None:
    merged = merge(
        parse(["--set-threads", "a=2", "b=3"]),
        parse_client_args(["--set-thr", "a=4"]),
    )
    assert merged.sticky["--set-threads"] == {"a": "4", "b": "3"}
    rendered = render(merged)
    assert rendered.count("--set-threads") == 1
    assert "--set-thr" not in rendered


@pytest.mark.parametrize(
    ("token", "flag"),
    [
        ("--set-t", "--set-threads"),
        ("--set-s", "--set-scatter"),
        ("--set-resource-", "--set-resource-scopes"),
        ("--set-resources", "--set-resources"),
    ],
)
def test_unique_sticky_prefix_parses_into_its_family(token: str, flag: str) -> None:
    parsed = parse([token, "k=v", "--keep-going"])
    assert parsed.sticky == {flag: {"k": "v"}}
    assert parsed.tail == ("--keep-going",)
    assert render(parsed) == ["--keep-going", flag, "k=v"]


def test_inline_abbreviated_sticky_flag_takes_one_value() -> None:
    parsed = parse(["--set-thr=a=4", "target"])
    assert parsed.sticky == {"--set-threads": {"a": "4"}}
    assert parsed.tail == ("target",)


def test_abbreviated_sticky_flag_in_the_default_layer_merges() -> None:
    merged = merge(
        parse(["--set-thr", "a=2"]),
        parse_client_args(["--set-threads", "a=4", "b=1"]),
    )
    assert merged.sticky["--set-threads"] == {"a": "4", "b": "1"}
    assert render(merged) == ["--set-threads", "a=4", "b=1"]


def test_abbreviated_sticky_flag_after_double_dash_is_a_positional() -> None:
    parsed = parse(["--", "--set-thr", "a=4"])
    assert parsed.sticky == {}
    assert parsed.positionals == ("--set-thr", "a=4")


@pytest.mark.parametrize("token", ["--set-res", "--conf"])
def test_ambiguous_sticky_prefix_stays_opaque(token: str) -> None:
    argv = [token, "a=1"]
    parsed = parse(argv)
    assert parsed.sticky == {}
    assert parsed.tail == tuple(argv)
