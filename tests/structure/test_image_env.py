"""The image's own `ENV` holds in every mode a container of it may run in."""

import re
from pathlib import Path

from pypsa_app.backend.settings import FIELD_SCOPES
from pypsa_app.backend.settings.common import env_var

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_the_image_sets_no_mode_scoped_setting():
    names = re.findall(
        r"^ENV (PYPSA_APP_\w+)=", (REPO_ROOT / "Dockerfile").read_text(), re.MULTILINE
    )
    scopes = {env_var(name): scope for name, scope in FIELD_SCOPES.items()}

    assert names
    assert [n for n in names if scopes[n] != "both"] == []
