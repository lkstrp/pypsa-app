from __future__ import annotations

import pytest
from pydantic import ValidationError

from runner._config import RunnerConfig


class TestLocalRuntime:
    def test_unsafe_process_is_accepted(self):
        config = RunnerConfig(local_runtime="unsafe-process")

        assert config.local_runtime == "unsafe-process"

    def test_gvisor_is_rejected_as_an_unknown_literal(self):
        with pytest.raises(ValidationError):
            RunnerConfig(local_runtime="gvisor")


class TestCacheDir:
    def test_unset_stays_none(self):
        config = RunnerConfig()

        assert config.site_tier is None

    def test_tilde_rooted_value_is_accepted_for_slurm(self):
        config = RunnerConfig(local_runtime="slurm", site_tier="~/x")

        assert config.site_tier == "~/x"

    @pytest.mark.parametrize(
        ("runtime", "site_tier"),
        [
            pytest.param("disabled", "relative/cache", id="relative"),
            pytest.param("disabled", "x", id="bare-name"),
            pytest.param("unsafe-process", "~/x", id="tilde-unsafe-process"),
            pytest.param("disabled", "~/x", id="tilde-disabled"),
        ],
    )
    def test_invalid_value_fails_validation(self, runtime, site_tier):
        with pytest.raises(ValidationError):
            RunnerConfig(local_runtime=runtime, site_tier=site_tier)

    def test_absolute_value_is_accepted(self):
        config = RunnerConfig(site_tier="/data/cache")

        assert config.site_tier == "/data/cache"


class TestInstallTimeout:
    def test_below_a_minute_fails_validation(self):
        with pytest.raises(ValidationError, match="install_timeout"):
            RunnerConfig(install_timeout=59)


class TestHeartbeatInterval:
    def test_zero_fails_validation(self):
        with pytest.raises(ValidationError):
            RunnerConfig(heartbeat_interval=0)

    def test_above_the_staleness_window_margin_fails_validation(self):
        assert RunnerConfig(heartbeat_interval=30).heartbeat_interval == 30
        with pytest.raises(ValidationError):
            RunnerConfig(heartbeat_interval=31)
