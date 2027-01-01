"""Authentication: sessions, registration, email and sharing."""

from pydantic import BaseModel, ConfigDict, Field


class AuthSettings(BaseModel):
    """Authentication: sessions, registration, email and sharing."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    session_ttl: int = Field(
        default=604800,
        ge=60,
        le=10**9,
        description=(
            "Seconds without use after which a sign-in ends (default: 7 days). "
            "It ends 30 days after signing in in any case, also under a longer value. "
            "A change applies to open sign-ins at once."
        ),
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "live",
            "category": "Authentication",
        },
    )

    registration_enabled: bool = Field(
        default=False,
        description="Allow self-service account registration in server mode.",
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "live",
            "category": "Authentication",
        },
    )

    registration_approval: bool = Field(
        default=True,
        description=(
            "Require admin approval before a self-registered account can sign "
            "in. Off activates new accounts immediately."
        ),
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "live",
            "category": "Authentication",
            "depends_on": "auth.registration_enabled",
        },
    )

    registration_verify_email: bool = Field(
        default=True,
        description=(
            "Require a self-registering user to confirm their email address "
            "before the account is created. Needs SMTP (PYPSA_APP_AUTH_SMTP_HOST). "
            "Off means addresses are not checked, and sign-up shows whether an "
            "address has an account."
        ),
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "live",
            "category": "Authentication",
            "depends_on": "auth.registration_enabled",
        },
    )

    smtp_host: str | None = Field(
        default=None,
        description="SMTP server hostname (enables email notifications when set)",
        json_schema_extra={"scope": "server", "editable": "live", "category": "Email"},
    )

    smtp_port: int = Field(
        default=587,
        ge=1,
        le=65535,
        description="SMTP server port",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Email",
            "depends_on": "auth.smtp_host",
        },
    )

    smtp_username: str | None = Field(
        default=None,
        description="SMTP authentication username",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Email",
            "depends_on": "auth.smtp_host",
        },
    )

    smtp_password: str | None = Field(
        default=None,
        description="SMTP authentication password",
        json_schema_extra={
            "secret": True,
            "scope": "server",
            "editable": "live",
            "category": "Email",
            "depends_on": "auth.smtp_host",
        },
    )

    smtp_use_tls: bool = Field(
        default=True,
        description=(
            "Use TLS/STARTTLS for SMTP connection. The client verifies the server "
            "certificate on each connection, and you name a private CA through "
            "SSL_CERT_FILE."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Email",
            "depends_on": "auth.smtp_host",
        },
    )

    smtp_from_address: str = Field(
        default="noreply@pypsa-app.local",
        description="Sender email address for notifications",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Email",
            "depends_on": "auth.smtp_host",
        },
    )

    sharing_instance_visible_enabled: bool = Field(
        default=True,
        description=(
            "Allow a project owner to mark their project instance-wide visible, "
            "granting every active user an implicit viewer role on it. Off "
            "refuses the flag everywhere: no implicit viewer, no listing, and "
            "responses report it false even where the row still carries it."
        ),
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "live",
            "category": "Sharing",
        },
    )

    sharing_member_lookup_enabled: bool = Field(
        default=True,
        description=(
            "Allow substring matching when a project owner searches for a user "
            "to add as a member. Off restricts a search to an exact username or "
            "email match."
        ),
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "live",
            "category": "Sharing",
        },
    )
