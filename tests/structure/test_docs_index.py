"""The two index docs link every doc of their audience, and their links resolve.

`README.md` indexes the operator docs (`docs/*.md`); `CONTRIBUTING.md` indexes the
contributor docs (`docs/dev/*.md`, `frontend/DESIGN.md`, `frontend/app/README.md`).
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

INDEX_OF = {
    "docs/dev/": "CONTRIBUTING.md",
    "docs/": "README.md",
    "frontend/DESIGN.md": "CONTRIBUTING.md",
    "frontend/app/README.md": "CONTRIBUTING.md",
}
INDEX_DOCS = ("README.md", "CONTRIBUTING.md")

_LINK_RE = re.compile(r"\]\(([^)\s]+)\)")
_SPAN_RE = re.compile(r"`[^`\n]*`")


def index_of(rel: str) -> str | None:
    """The index doc that must link `rel`, by the longest matching `INDEX_OF` key."""
    keys = [k for k in INDEX_OF if rel.startswith(k)]
    return INDEX_OF[max(keys, key=len)] if keys else None


def _links(root: Path, doc: str) -> dict[str, str]:
    """Repo-relative target of each relative link in `doc`, by written target."""
    path = root / doc
    if not path.is_file():
        return {}
    text = _SPAN_RE.sub("", path.read_text())
    found: dict[str, str] = {}
    for target in _LINK_RE.findall(text):
        if target.startswith(("http", "mailto:", "#")):
            continue
        bare = target.split("#", 1)[0]
        if bare:
            found[target] = posixpath.normpath(
                posixpath.join(posixpath.dirname(doc), bare)
            ).rstrip("/")
    return found


def index_findings(root: Path) -> list[str]:
    """Unlinked docs and dead relative links in the index docs under root."""
    findings: list[str] = []
    linked = {doc: set(_links(root, doc).values()) for doc in INDEX_DOCS}
    docs = [
        *sorted((root / "docs").rglob("*.md")),
        root / "frontend/DESIGN.md",
        root / "frontend/app/README.md",
    ]
    for doc in docs:
        if not doc.is_file():
            continue
        rel = doc.relative_to(root).as_posix()
        index = index_of(rel)
        if index and rel not in linked[index]:
            findings.append(f"{index} does not link {rel}")
    for doc in INDEX_DOCS:
        findings.extend(
            f"{doc} has a dead link {target}"
            for target, resolved in _links(root, doc).items()
            if not (root / resolved).exists()
        )
    return findings


def test_real_index_docs_link_every_doc() -> None:
    findings = index_findings(REPO_ROOT)
    assert findings == [], "\n".join(findings)


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def test_unlinked_dev_doc_is_flagged(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "README.md": "# x\n",
            "CONTRIBUTING.md": "# c\n",
            "docs/dev/x.md": "# x\n",
        },
    )
    assert index_findings(root) == ["CONTRIBUTING.md does not link docs/dev/x.md"]


def test_linked_docs_pass_and_wrong_index_fails(tmp_path: Path) -> None:
    files = {
        "README.md": "[o](docs/o.md)\n",
        "CONTRIBUTING.md": "[x](docs/dev/x.md)\n",
        "docs/o.md": "# o\n",
        "docs/dev/x.md": "# x\n",
    }
    assert index_findings(_tree(tmp_path / "ok", files)) == []
    swapped = {**files, "README.md": "[x](docs/dev/x.md)\n", "CONTRIBUTING.md": "# c\n"}
    assert sorted(index_findings(_tree(tmp_path / "bad", swapped))) == [
        "CONTRIBUTING.md does not link docs/dev/x.md",
        "README.md does not link docs/o.md",
    ]


def test_dead_relative_link_is_flagged(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "README.md": "[gone](docs/gone.md) [web](https://x.io)\n",
            "CONTRIBUTING.md": "",
        },
    )
    assert index_findings(root) == ["README.md has a dead link docs/gone.md"]
