from pypsa_app.backend.models.runs import RunJobCauseClass
from pypsa_app.backend.services.runs.cause import classify


def test_local_env_module_failure_is_scheduler_infra() -> None:
    result = classify(
        exception=None,
        traceback=None,
        tails=["bash: module: command not found"],
        verdict=None,
        kind="local",
    )
    assert result.cause_class == RunJobCauseClass.SCHEDULER_INFRA
