"""Appending a revision with tools/new_migration.py.

The script runs as a subprocess with --versions-dir pointed at a temporary copy
of the real versions dir, so the repo tree is never touched. Its self-check
upgrades a fresh sqlite to head, runs verify_schema, downgrades one step and
upgrades again, so a zero exit proves the new revision applies in batch mode.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

# Imported at module level so the settings the in-process test installs are
# restored by the autouse process-state fixture.
from tools import new_migration

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = REPO_ROOT / "tools" / "new_migration.py"
REAL_VERSIONS_DIR = REPO_ROOT / "src" / "pypsa_app" / "backend" / "alembic" / "versions"

# Drops a column the models still declare, so the tool has a diff to append.
_DROP_AVATAR = """\
from alembic import op

revision = "{rev}"
down_revision = "{down}"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("avatar_url")


def downgrade() -> None:
    pass
"""


def _real_head() -> str:
    head = _script(REAL_VERSIONS_DIR).get_current_head()
    assert head is not None
    return head


def _next(rev: str, step: int = 1) -> str:
    return f"{int(rev) + step:04d}"


def _drop_avatar(versions_dir: Path, rev: str, down: str) -> None:
    (versions_dir / f"{rev}_drop_avatar.py").write_text(
        _DROP_AVATAR.format(rev=rev, down=down)
    )


def _copy_versions_dir(dst: Path) -> Path:
    """A standalone copy of the real versions dir for the script to extend."""
    dst.mkdir(parents=True, exist_ok=True)
    for path in REAL_VERSIONS_DIR.glob("*.py"):
        shutil.copy(path, dst / path.name)
    return dst


def _run(versions_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--message",
            "test change",
            "--versions-dir",
            str(versions_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def _files(versions_dir: Path) -> dict[str, bytes]:
    return {
        p.name: p.read_bytes()
        for p in versions_dir.glob("*.py")
        if p.name != "__init__.py"
    }


def _script(versions_dir: Path) -> ScriptDirectory:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("version_locations", str(versions_dir))
    return ScriptDirectory.from_config(cfg)


def test_a_model_change_appends_a_revision_on_the_head(tmp_path: Path) -> None:
    versions_dir = _copy_versions_dir(tmp_path / "versions")
    head = _real_head()
    real = {r.revision for r in _script(versions_dir).walk_revisions()}
    _drop_avatar(versions_dir, _next(head), head)
    before = _files(versions_dir)

    result = _run(versions_dir)

    assert result.returncode == 0, result.stderr
    after = _files(versions_dir)
    assert {k: v for k, v in after.items() if k in before} == before
    script = _script(versions_dir)
    assert {r.revision for r in script.walk_revisions()} == real | {
        _next(head),
        _next(head, 2),
    }
    new = script.get_revision(_next(head, 2))
    assert new is not None
    assert new.down_revision == _next(head)
    assert Path(result.stdout.strip()).exists()


def test_no_model_change_refuses_and_leaves_the_files(tmp_path: Path) -> None:
    versions_dir = _copy_versions_dir(tmp_path / "versions")
    before = _files(versions_dir)

    result = _run(versions_dir)

    assert result.returncode == 1
    assert "no model change to migrate" in result.stderr
    assert _files(versions_dir) == before


def test_two_heads_refuse_and_leave_the_files(tmp_path: Path) -> None:
    versions_dir = _copy_versions_dir(tmp_path / "versions")
    head = _real_head()
    (versions_dir / f"{_next(head)}_a.py").write_text(
        _DROP_AVATAR.format(rev=_next(head), down=head)
    )
    (versions_dir / f"{_next(head, 2)}_b.py").write_text(
        _DROP_AVATAR.format(rev=_next(head, 2), down=head)
    )
    before = _files(versions_dir)

    result = _run(versions_dir)

    assert result.returncode == 1
    assert "exactly one head" in result.stderr
    assert _files(versions_dir) == before


def test_a_generation_that_deletes_a_revision_restores_every_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions_dir = _copy_versions_dir(tmp_path / "versions")
    head = _real_head()
    _drop_avatar(versions_dir, _next(head), head)
    before = _files(versions_dir)
    real_revision = command.revision

    def revision_then_delete(*args: object, **kwargs: object) -> object:
        script = real_revision(*args, **kwargs)  # type: ignore[arg-type]
        (versions_dir / f"{_next(head)}_drop_avatar.py").unlink()
        return script

    monkeypatch.setattr(new_migration.command, "revision", revision_then_delete)

    with pytest.raises(RuntimeError, match="rewrote or deleted"):
        new_migration._append(versions_dir, "test change")

    assert _files(versions_dir) == before
