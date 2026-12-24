"""Which registry model a workflow repository belongs to."""

from __future__ import annotations

from knowledge import Registry
from pypsa_app.backend.settings import settings


def normalize_repo_url(url: str) -> str:
    """`url` without a trailing slash or `.git`, lower-cased, for comparing remotes.

    SSH remotes (`git@host:owner/repo`, `ssh://git@host/owner/repo`) map to their
    https form, so either form matches its manifest.
    """
    out = url.strip().rstrip("/").removesuffix(".git").rstrip("/").lower()
    scheme, sep, rest = out.partition("://")
    if sep and scheme in {"ssh", "git"}:
        host, _, path = rest.partition("/")
    elif not sep and ":" in out:
        host, _, path = out.partition(":")
    else:
        return out
    return f"https://{host.rpartition('@')[2]}/{path}"


def model_for_repo_url(url: str | None, registry: Registry | None = None) -> str | None:
    """Return the id of the manifest whose workflow repository is `url`, else `None`."""
    if not url:
        return None
    registry = registry or Registry.open(settings.knowledge_path)
    wanted = normalize_repo_url(url)
    for model_id in registry.ids():
        if (
            normalize_repo_url(registry.manifest(model_id).workflow.repository)
            == wanted
        ):
            return model_id
    return None


def default_workflow_url() -> str:
    """Return the repository of the `default_model`'s manifest."""
    registry = Registry.open(settings.knowledge_path)
    return registry.manifest(settings.app.default_model).workflow.repository
