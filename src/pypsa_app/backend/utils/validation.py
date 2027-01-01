"""Path validation to prevent traversal."""

import logging
from pathlib import Path

from pypsa_app.backend.errors import ForbiddenError, NotFoundError
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)


def _check_exists(path: Path) -> None:
    """Raise if path does not exist."""
    if not path.exists():
        msg = f"File not found: {path.name}"
        raise NotFoundError(msg)


def validate_path(
    file_path: str | Path, base_dir: Path | None = None, *, must_exist: bool = False
) -> Path:
    """Validate file path is within base directory.

    The default admits the whole data dir, so a local run output referenced in
    place from the runner scratch dir still loads.

    In local mode, an unset base_dir skips the traversal guard entirely, since
    there is one user on their own machine and the files live wherever they
    registered them from.
    """
    path = Path(file_path).resolve()
    if base_dir is None and not settings.data_dir_confined:
        if must_exist:
            _check_exists(path)
        return path

    base_dir = base_dir or settings.data_dir_path

    try:
        path.relative_to(base_dir.resolve())
    except ValueError:
        logger.exception(
            "Path traversal attempt detected",
            extra={
                "file_path": str(file_path),
                "base_dir": str(base_dir),
                "resolved_path": str(path),
            },
        )
        msg = "Access denied: Path outside allowed directory"
        raise ForbiddenError(msg) from None

    if must_exist:
        _check_exists(path)

    return path
