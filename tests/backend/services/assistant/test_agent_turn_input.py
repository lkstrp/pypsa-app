"""`build_turn_input`: the turn's input assembled from its message row.

Covers the model and role blocks, the project, exec, backend
and knowledge fields.
"""

import posixpath
import shutil
import sys
import uuid
from dataclasses import asdict
from pathlib import Path

import pypsa
import pytest
from sqlalchemy.orm import Session

from knowledge import Policy, registry_root
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import (
    AgentMessage,
    AgentModel,
    AgentSession,
    ComputeBackendRow,
    Project,
    ProjectMember,
    ProjectRole,
    User,
    utcnow,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.assistant.monitors import arm_monitor
from pypsa_app.backend.services.assistant.turn_input import (
    TurnInput,
    build_turn_input,
)
from pypsa_app.backend.services.assistant.turn_types import ModelConfig
from pypsa_app.backend.services.study.topics import topic_ids
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.workdir.paths import no_source_detail, project_dir
from pypsa_app.backend.workflows.selection import default_workflow_url
from tests.support.agent import networks_payload, seed_turn
from tests.support.agent_llm import seed_agent_models
from tests.support.graph_docs import store_study_document
from tests.support.knowledge import (
    FIXTURE_TREE,
    fixture_knowledge,
)
from tests.support.networks import add_available_network, add_network
from tests.support.settings import settings_override
from tests.support.study import GOOD_SPECS, settle_all, study_for
from tests.support.users import add_user, admin_user

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Local mode, which has no postgres leg."""
    return {"mode": "local"}


def _build(db: Session, message: AgentMessage) -> TurnInput:
    """`build_turn_input` with the networks the caller scans beforehand."""
    return build_turn_input(db, message, networks_payload(db, message.session.project))


def _land_checkout(db: Session, project: Project) -> None:
    """Give a provisioned project the checkout and sha a filled project leaves."""
    git_dir = project_dir(project) / ".git"
    git_dir.mkdir(parents=True)
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n")
    project.workflow_sha = "0" * 40
    db.commit()


def _ready_model(db: Session, *ids: str) -> None:
    """Resolve a connection and curate `ids` (one placeholder model by default) as the
    allowlist, so the model block resolves instead of raising 503.

    A no-op past the first call per db.
    """
    resolved = ids or ("default-model",)
    runtime_settings.write(db, {"agent.llm_api_key": "sk-test"}, actor="test")
    if db.query(AgentModel).first() is None:
        seed_agent_models(db, *resolved)


def seed_streaming_message(db: Session) -> tuple[User, AgentSession, AgentMessage]:
    test_user = add_user(db)
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=test_user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=test_user.id, name="x", project_id=project.id)
    db.add(session)
    db.flush()
    msg = AgentMessage(
        session_id=session.id,
        role="assistant",
        parts={},
        status="streaming",
    )
    db.add(msg)
    db.commit()
    return test_user, session, msg


def test_build_turn_input_local_mode_follows_the_deployment_mode(db: Session) -> None:
    settings_override(mode="local")
    _ready_model(db)
    assert _build(db, seed_turn(db)).local_mode is True


def test_build_turn_input_exec_absent_when_disabled(db: Session) -> None:
    # Server mode leaves exec off unless explicitly enabled.
    settings_override(mode="server")
    _ready_model(db)
    request = _build(db, seed_turn(db))
    assert request.exec is None


def test_build_turn_input_exec_present_when_enabled(db: Session) -> None:
    # Server mode with an explicit exec runtime turns exec on.
    settings_override(
        mode="server",
        runs={"exec_runtime": "unsafe-process"},
        agent={
            "exec_python": "/usr/bin/python3",
            "exec_timeout": 120,
            "exec_output_cap": 32768,
            "dryrun_timeout": 300,
        },
    )
    _ready_model(db)
    request = _build(db, seed_turn(db))
    assert asdict(request.exec) == {
        "python": "/usr/bin/python3",
        "timeout": 120,
        "output_cap": 32768,
        "default_repo_url": default_workflow_url(),
        "dryrun_timeout": 300,
    }


def test_build_turn_input_carries_the_user_and_message_ids(db: Session) -> None:
    _ready_model(db)
    user = add_user(db)
    message = seed_turn(db, user=user)
    turn = _build(db, message)
    assert (turn.user_id, turn.message_id) == (user.id, message.id)


def test_build_turn_input_project_maps_fields(db: Session) -> None:
    _ready_model(db)
    message = seed_turn(
        db, workflow_url="https://github.com/PyPSA/pypsa-eur", model_id="pypsa-eur"
    )
    session = db.get(AgentSession, message.session_id)
    _land_checkout(db, session.project)
    turn = _build(db, message)
    assert asdict(turn.project) == {
        "project_id": str(session.project_id),
        "folder_kind": "checkout",
        "inside_repository": False,
        "workflow_url": "https://github.com/PyPSA/pypsa-eur",
        "model_id": "pypsa-eur",
        "source_state": None,
        "workflow_sha": "0" * 40,
        "no_source": None,
        "workdir": str(project_dir(session.project)),
        "networks": [],
        "specs_block": None,
        "change_path": None,
        "leftovers": None,
    }


def test_build_turn_input_project_has_no_workflow_before_the_checkout_lands(
    db: Session,
) -> None:
    """A project with a url but no fill leaves `workflow_url` set with no checkout."""
    _ready_model(db)
    message = seed_turn(db, workflow_url="https://github.com/PyPSA/pypsa-eur")

    turn = _build(db, message)

    assert turn.project.workflow_url is None
    assert turn.project.model_id is None


def test_build_turn_input_gives_no_source_only_to_a_project_without_one(
    db: Session, tmp_path: Path
) -> None:
    """A registered checkout has a source before its first commit and origin."""
    _ready_model(db)
    message = seed_turn(db)
    project = db.get(AgentSession, message.session_id).project

    assert _build(db, message).project.no_source == no_source_detail(project)

    project.path = str(tmp_path)
    db.commit()

    assert _build(db, message).project.no_source is None


def test_build_turn_input_specs_block_follows_the_bound_model_before_the_fill(
    db: Session,
) -> None:
    """The profile resolves from the project model, set before the project is filled."""
    _ready_model(db)
    message = seed_turn(
        db, workflow_url="https://github.com/PyPSA/pypsa-eur", model_id="pypsa-eur"
    )
    session = db.get(AgentSession, message.session_id)
    settle_all(db, study_for(db, session), GOOD_SPECS)

    turn = _build(db, message)

    assert turn.project.workflow_url is None
    assert turn.project.specs_block is not None
    assert "[config: " in turn.project.specs_block


def test_build_turn_input_carries_the_specs_block_of_the_open_study(
    db: Session,
) -> None:
    _ready_model(db)
    message = seed_turn(db, workflow_url="https://github.com/PyPSA/pypsa-eur")
    session = db.get(AgentSession, message.session_id)
    settle_all(db, study_for(db, session), GOOD_SPECS)

    turn = _build(db, message)

    block = turn.project.specs_block
    assert block is not None
    assert "question (" in block
    assert "Settled:\nquestion: What is the cheapest way" in block
    assert "foresight: overnight -- single-year is the default" in block


def test_build_turn_input_lists_the_keys_on_a_study_step_before_the_row_opens(
    db: Session,
) -> None:
    """A study's first turn runs before any write opens its row."""
    _ready_model(db)
    message = seed_turn(db, workflow_url="https://github.com/PyPSA/pypsa-eur")
    store_study_document(db, message.session_id, min(topic_ids()))

    turn = _build(db, message)

    block = turn.project.specs_block
    assert block is not None
    assert "question (" in block
    assert block.endswith("Settled: nothing yet")


def test_build_turn_input_has_no_specs_block_once_the_study_is_closed(
    db: Session,
) -> None:
    _ready_model(db)
    message = seed_turn(db, workflow_url="https://github.com/PyPSA/pypsa-eur")
    session = db.get(AgentSession, message.session_id)
    study = settle_all(db, study_for(db, session), GOOD_SPECS)
    study.closed_at = utcnow()
    db.commit()

    turn = _build(db, message)

    assert turn.project.specs_block is None


def test_build_turn_input_networks_lists_ready_and_available_ones_with_state(
    db: Session,
) -> None:
    project = Project(name="p")
    db.add(project)
    db.commit()
    ready = add_network(project, name="Present")
    available = add_available_network(db, project, "unasked.nc")
    # A source file nobody checked yet is converting, so unlisted.
    pending = pypsa.Network()
    pending.add("Bus", "b")
    pending.export_to_netcdf(project_dir(project) / "pending.nc")
    _ready_model(db)

    request = _build(db, seed_turn(db, project=project))

    assert [asdict(n) for n in request.project.networks] == [
        {"path": ready, "name": "Present", "state": "ready"},
        {"path": available, "name": "unasked", "state": "available"},
    ]
    mounted = request.project.policy(workdir_readonly=False).readonly_paths
    assert mounted == (posixpath.join(request.project.workdir, ready),)


def test_build_turn_input_mounts_the_records_that_exist_at_the_call(
    db: Session,
) -> None:
    project = Project(name="p")
    db.add(project)
    db.commit()
    removed = add_network(project, name="Removed")
    converted = add_available_network(db, project, "unasked.nc")
    _ready_model(db)
    turn = _build(db, seed_turn(db, project=project))

    add_network(project, name="unasked", rel=converted)
    shutil.rmtree(project_dir(project) / removed)

    mounted = turn.project.policy(workdir_readonly=False).readonly_paths
    assert mounted == (posixpath.join(turn.project.workdir, converted),)


def _add_backend_row(
    db: Session, name: str, type_: str = "slurm-ssh"
) -> ComputeBackendRow:
    backend = ComputeBackendRow(name=name, type=type_, is_active=True, restricted=False)
    db.add(backend)
    db.commit()
    return backend


def test_build_turn_input_backends_flag_the_local_sentinel_default(db: Session) -> None:
    _ready_model(db)
    admin = admin_user(db)
    _add_backend_row(db, "local", "local")
    _add_backend_row(db, "zecm")

    request = _build(db, seed_turn(db, user=admin))

    assert [asdict(b) for b in request.backends] == [
        {"name": "local", "type": "local", "default": True},
        {"name": "zecm", "type": "slurm-ssh", "default": False},
    ]


def test_build_turn_input_backends_omit_one_allowlisted_to_someone_else(
    db: Session,
) -> None:
    _ready_model(db)
    member = add_user(db)
    other = add_user(db)
    _add_backend_row(db, "local", "local")
    restricted = _add_backend_row(db, "zecm")
    restricted.restricted = True
    restricted.allowlist_users.append(other)
    db.commit()

    request = _build(db, seed_turn(db, user=member))

    assert [b.name for b in request.backends] == ["local"]


def test_build_turn_input_backends_without_a_sentinel_flag_none(db: Session) -> None:
    _ready_model(db)
    admin = admin_user(db)
    _add_backend_row(db, "one")
    _add_backend_row(db, "two")

    request = _build(db, seed_turn(db, user=admin))

    assert [b.name for b in request.backends] == ["one", "two"]
    assert not any(b.default for b in request.backends)


def test_a_chat_turn_runs_on_the_model_the_standard_tier_maps_to(
    db: Session,
) -> None:
    _ready_model(db, "alpha-model", "beta-model")
    runtime_settings.write(
        db, {"agent.model_tiers": {"standard": "beta-model"}}, actor="test"
    )

    assert _build(db, seed_turn(db)).model.model == "beta-model"


def test_a_session_override_wins_over_the_tier_map(db: Session) -> None:
    _ready_model(db, "alpha-model", "beta-model")
    runtime_settings.write(
        db, {"agent.model_tiers": {"standard": "alpha-model"}}, actor="test"
    )
    message = seed_turn(db, model_overrides={"chat": "beta-model"})

    assert _build(db, message).model.model == "beta-model"


def test_an_unmapped_tier_runs_on_the_first_catalogue_id(db: Session) -> None:
    _ready_model(db, "zeta-model", "alpha-model")

    assert _build(db, seed_turn(db)).model.model == "alpha-model"


def test_a_live_write_to_model_tiers_changes_the_next_turns_model(
    db: Session,
) -> None:
    _ready_model(db, "alpha-model", "beta-model")
    assert _build(db, seed_turn(db)).model.model == "alpha-model"

    runtime_settings.write(
        db, {"agent.model_tiers": {"standard": "beta-model"}}, actor="test"
    )

    assert _build(db, seed_turn(db)).model.model == "beta-model"


def test_a_tier_mapped_outside_the_catalogue_makes_the_turn_unavailable(
    db: Session,
) -> None:
    _ready_model(db, "alpha-model")
    settings_override(mode="local", agent={"model_tiers": {"standard": "gone-model"}})

    with pytest.raises(UnavailableError, match="remap tier standard"):
        _build(db, seed_turn(db))


def test_an_override_outside_the_catalogue_falls_back_to_the_tier(
    db: Session,
) -> None:
    _ready_model(db, "alpha-model", "beta-model")
    settings_override(mode="local", agent={"model_tiers": {"standard": "beta-model"}})
    message = seed_turn(db, model_overrides={"chat": "gone-model"})

    assert _build(db, message).model.model == "beta-model"


def test_build_turn_input_knowledge_root(db: Session) -> None:
    _ready_model(db)
    settings_override(
        app={"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"}
    )
    request = _build(db, seed_turn(db, model_id="alpha"))
    assert request.knowledge == fixture_knowledge()


def test_build_turn_input_knowledge_is_general_only_without_a_model(
    db: Session,
) -> None:
    _ready_model(db)
    settings_override(
        app={"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"}
    )
    request = _build(db, seed_turn(db))
    assert request.knowledge is not None
    assert request.knowledge.model is None
    assert request.knowledge.pin is None


def test_build_turn_input_policy_is_the_registry_root(db: Session) -> None:
    pytest.importorskip("policy_registry")
    _ready_model(db)
    assert _build(db, seed_turn(db)).policy == Policy.open(registry_root())


def test_build_turn_input_without_the_registry_has_no_policy(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ready_model(db)
    monkeypatch.setitem(sys.modules, "policy_registry", None)
    assert _build(db, seed_turn(db)).policy is None


def test_build_turn_input_monitors_default_is_empty(db: Session) -> None:
    _ready_model(db)
    request = _build(db, seed_turn(db))
    assert asdict(request.monitors) == {"armed": [], "notes": []}


def test_build_turn_input_monitors_carry_the_armed_ones(db: Session) -> None:
    _ready_model(db)
    message = seed_turn(db)
    session = db.get(AgentSession, message.session_id)
    subject_id = uuid.uuid4()
    monitor = arm_monitor(
        db,
        session=session,
        subject_id=subject_id,
        name="n",
        message="watching",
    )

    turn = _build(db, message)

    (armed,) = turn.monitors.armed
    assert (armed.id, armed.subject_id, armed.name) == (
        str(monitor.id),
        str(subject_id),
        "n",
    )
    assert turn.monitors.notes == []


def test_build_turn_input_carries_the_timeout(db: Session) -> None:
    settings_override(mode="server", agent={"turn_timeout": 123})
    _ready_model(db)
    assert _build(db, seed_turn(db)).timeout == 123.0


def test_build_turn_input_carries_the_answers_and_the_users_own_words(
    db: Session,
) -> None:
    _ready_model(db)
    message = seed_turn(db, prompt="Use 2013.")
    prompt_row = db.get(AgentMessage, message.prompt_id)
    assert prompt_row is not None
    answer = {"question_id": "q1", "key": "scope", "values": ["de"], "other": False}
    prompt_row.parts = {
        "parts": [*prompt_row.parts["parts"], {"type": "answer", **answer}]
    }
    db.commit()

    turn = _build(db, message)

    assert turn.prompt_kind == "answers"
    assert turn.answers == [answer]
    assert turn.own_words == "Use 2013."


def test_build_turn_input_has_no_own_words_on_a_plain_prompt(db: Session) -> None:
    _ready_model(db)
    turn = _build(db, seed_turn(db, prompt="hi"))
    assert turn.prompt_kind == "user"
    assert turn.own_words == ""


def test_the_model_config_repr_hides_the_api_key() -> None:
    config = ModelConfig(model="model-a", api_key="sk-hidden", base_url="http://llm")

    assert "sk-hidden" not in repr(config)
