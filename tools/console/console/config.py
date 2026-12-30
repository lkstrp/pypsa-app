"""console configuration - env vars, prefix CONSOLE_."""

from __future__ import annotations

import ipaddress
from pathlib import Path

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def bind_allowed(host: str, behind_proxy: bool) -> bool:  # noqa: FBT001 - the planned signature
    """Whether the console may bind `host`: loopback, or a proxy guards it."""
    if behind_proxy or host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class ConsoleConfig(BaseSettings):
    """Settings for console - target instance, sim, budgets, receiver, CLI."""

    model_config = SettingsConfigDict(env_prefix="CONSOLE_", hide_input_in_errors=True)

    app_url: str = "http://localhost:8000"
    app_user: str | None = None
    app_email: str | None = None
    app_password: str | None = None
    # A local-mode app's token, new at each of its starts.
    app_token: SecretStr | None = None
    # Node id -> catalogue model id, pinned over the instance's per-node models.
    node_models: dict[str, str] = {}
    # A provider the sim falls back on when `sim_api_key` is unset: one
    # OpenAI-compatible endpoint and a comma-separated model list whose first
    # entry is the default.
    assistant_base_url: str | None = None
    assistant_api_key: str | None = None
    assistant_models: str = ""
    # Unset, the sim fallback reads the connection the app's own data dir
    # holds (the one `pypsa-app` serves by default).
    assistant_from_data_dir: Path = Path.home() / ".local/share/pypsa-app"
    sim_model: str = "claude-sonnet-4-5"
    sim_base_url: str = "https://api.anthropic.com/v1/"
    sim_api_key: str | None = None
    # The sim user's sampling temperature; unset leaves the endpoint's default.
    sim_temperature: float | None = None
    # A batch-wide cap on what its runs may cost, in EUR, as the app's
    # ledger charged it. Unset, no cap.
    budget_eur: float | None = None
    # The fidelity judge's model; unset, the sim model on the sim endpoint.
    judge_model: str | None = None
    # A batch with reuse on skips a trial recorded within this many days.
    reuse_window_days: int = 7
    turn_timeout: float = 900
    run_timeout: float = 14400
    sim_timeout: float = 240
    workflow_timeout: float = 600
    poll_interval: float = 5
    # A study customer with an agenda raises one adjustment per reply, so
    # the scoping alone can take a dozen turns before CONFIRMED.
    max_turns: int = 22
    max_oracle: int = 2
    # A study with a few referee rounds and a resume turn passes 4M input tokens.
    token_cap: int = 8_000_000
    data_dir: Path = Path.home() / ".pypsa-app-console"
    host: str = "127.0.0.1"
    port: int = 4318
    # Set, `POST /v1/traces` requires `Authorization: Bearer <token>`; unset, the
    # receiver is open (the localhost default).
    receiver_token: SecretStr | None = None
    # Seconds between sweeps (the first runs at startup).
    sweep_interval_s: float = 3600
    # Unset, the console refuses to bind a non-loopback `host`.
    behind_proxy: bool = False
    # Proxy addresses uvicorn trusts `X-Forwarded-*` headers from (comma-separated).
    forwarded_allow_ips: str = "127.0.0.1"
    # The pypsa-app checkout; default: the repo this project lives in.
    app_repo: Path | None = None
    app_boot_timeout: float = 180

    # A field validator, since a model validator's error prints every setting.
    @field_validator("receiver_token")
    @classmethod
    def _receiver_token_is_not_blank(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().strip():
            msg = (
                "CONSOLE_RECEIVER_TOKEN is set but blank: give it a value "
                "(removing it leaves the trace receiver open to everyone)"
            )
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _auth_credentials_are_all_or_none(self) -> ConsoleConfig:
        creds = (self.app_user, self.app_email, self.app_password)
        if any(creds) and not all(creds):
            msg = "app_user, app_email and app_password must all be set or all unset"
            raise ValueError(msg)
        return self

    def priced_models(self) -> tuple[str, ...]:
        """Return the models the console prices.

        Those are the sim's and the judge's, once each.
        """
        judge = self.judge_model or self.sim_model
        return tuple(dict.fromkeys((self.sim_model, judge)))

    @property
    def assistant_model_list(self) -> list[str]:
        """`assistant_models` split on commas, blanks dropped."""
        return [m.strip() for m in self.assistant_models.split(",") if m.strip()]

    @property
    def app_repo_path(self) -> Path:
        """`app_repo`, or the repo root above `tools/console`."""
        if self.app_repo is not None:
            return self.app_repo.expanduser().resolve()
        return Path(__file__).resolve().parents[3]

    @property
    def auth_enabled(self) -> bool:
        """Whether server-mode login credentials are configured."""
        return all((self.app_user, self.app_email, self.app_password))

    @property
    def db_path(self) -> Path:
        """The receiver's single SQLite file, under data_dir."""
        return self.data_dir / "spans.sqlite"

    @property
    def endpoint(self) -> str:
        """The receiver's own base URL (host:port), for the app to export to."""
        return f"http://{self.host}:{self.port}"
