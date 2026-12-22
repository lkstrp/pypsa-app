"""The fixture knowledge tree and the handles opened over it."""

import shutil
from pathlib import Path

import yaml

from knowledge import Knowledge, Policy, Registry, default_root

FIXTURE_TREE = Path(__file__).parent.parent / "fixtures" / "knowledge"
FIXTURE_POLICY = Path(__file__).parent.parent / "fixtures" / "policy"


def fixture_knowledge(model: str | None = "alpha") -> Knowledge:
    """A `Knowledge` handle over the fixture tree, opened through `Registry`."""
    return Registry.open(FIXTURE_TREE).knowledge(model)


def real_knowledge(model: str) -> Knowledge:
    """A `Knowledge` handle over the shipped tree, opened through `Registry`."""
    return Registry.open(default_root()).knowledge(model)


def fixture_policy() -> Policy:
    """A `Policy` handle over the fixture tables."""
    handle = Policy.open(FIXTURE_POLICY)
    assert handle is not None
    return handle


def two_model_tree(tmp_path: Path) -> Path:
    """The fixture tree copied, plus a model beta cloned from alpha's manifest."""
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    alpha = (root / "models" / "alpha" / "model.yaml").read_text()
    beta = root / "models" / "beta"
    beta.mkdir()
    (beta / "model.yaml").write_text(
        alpha.replace("id: alpha", "id: beta")
        .replace("display_name: Alpha", "display_name: Beta")
        .replace("alpha.git", "beta.git")
    )
    return root


def pin_model(root: Path, model: str, repository: str, commit: str) -> None:
    """Write alpha's manifest into the tree `root` as `model`, pinned to `commit`."""
    alpha = FIXTURE_TREE / "models" / "alpha" / "model.yaml"
    data = yaml.safe_load(alpha.read_text())
    data["id"] = model
    data["workflow"] |= {"repository": repository, "pinned_ref": commit}
    dest = root / "models" / model / "model.yaml"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(yaml.safe_dump(data))


def broken_manifest_tree(tmp_path: Path, kind: str) -> Path:
    """The fixture tree copied, plus one manifest the registry refuses.

    `kind="unparseable"` adds `models/broken/model.yaml` with invalid YAML,
    `kind="mismatch"` adds `models/gamma/model.yaml` that keeps `id: alpha`.
    """
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    if kind == "unparseable":
        broken = root / "models" / "broken"
        broken.mkdir()
        (broken / "model.yaml").write_text("id: [unclosed\n")
    elif kind == "mismatch":
        gamma = root / "models" / "gamma"
        gamma.mkdir()
        alpha = (root / "models" / "alpha" / "model.yaml").read_text()
        (gamma / "model.yaml").write_text(alpha)
    else:
        msg = f"unknown broken-manifest kind {kind!r}"
        raise ValueError(msg)
    return root


METHOD_SCRIPT = '''"""The fixture program of a method: only what it reads and writes."""

INPUTS: dict[str, str] = {
    "site_heat": "site.heat_mw: the heat the site needs, MW.",
    "hp_cop": "tech.hp_cop: heat out per electricity in.",
    "loan": "fin.loan_share: the share of the cost a loan pays.",
    "support": "support.kind: the support scheme that applies.",
}
QUANTITIES: tuple[str, ...] = ("system-cost",)
OUTPUTS: dict[str, tuple[str, ...]] = {
    "verdict.csv": ("metric", "value"),
    "cash_flow.csv": ("case", "year", "total"),
}
'''


def add_method_script(root: Path, method: str = "flat") -> str:
    """Put `METHOD_SCRIPT` beside a general method card of `root`; its file name."""
    name = f"{method}_program.py"
    base = root / "general" / "methods"
    (base / name).write_text(METHOD_SCRIPT)
    card = base / f"{method}.md"
    card.write_text(card.read_text().replace("\nid:", f"\nscript: {name}\nid:", 1))
    return name
