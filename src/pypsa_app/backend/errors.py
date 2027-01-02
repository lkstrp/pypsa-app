"""The twelve error kinds every client-facing refusal is expressed through."""

import uuid
from enum import StrEnum
from typing import Any, ClassVar

from recordstats import (
    AttributeNotFoundError,
    ComponentNotFoundError,
    CorruptRecordError,
    FlatRecordRequired,
    RecordReadError,
    RecordStatsError,
    RecordUnavailableError,
    StatisticsQueryError,
)

__all__ = [
    "KINDS",
    "RECORDSTATS_STATUS",
    "BadGatewayError",
    "BlobCorruptError",
    "BudgetExhaustedError",
    "ConflictError",
    "DeliveryPendingError",
    "DomainError",
    "ErrorCode",
    "ForbiddenError",
    "GoneError",
    "LocalTokenRequiredError",
    "NetworkConvertingError",
    "NotFoundError",
    "PayloadTooLargeError",
    "PaymentRequiredError",
    "RunVersionGoneError",
    "TooManyRequestsError",
    "TreeError",
    "UnauthenticatedError",
    "UnavailableError",
    "UnprocessableError",
    "UnsupportedMediaTypeError",
    "recordstats_status",
]


class ErrorCode(StrEnum):
    """A refusal the client branches on, sent as `code` beside `detail`."""

    ACCOUNT_PENDING = "account_pending"
    ACCOUNT_DISABLED = "account_disabled"
    WORKFLOW_NOT_READY = "workflow_not_ready"
    DOCUMENT_CONFLICT = "document_conflict"
    VERIFICATION_TOKEN_INVALID = "verification_token_invalid"  # noqa: S105
    SIGNUP_CONFLICT = "signup_conflict"
    SIGNUP_PASSWORD_MISMATCH = "signup_password_mismatch"  # noqa: S105
    PASSWORD_RESET_TOKEN_INVALID = "password_reset_token_invalid"  # noqa: S105
    DELIVERY_PENDING = "delivery_pending"
    BUDGET_EXHAUSTED = "budget_exhausted"
    BLOB_GONE = "blob_gone"
    BLOB_CORRUPT = "blob_corrupt"
    RUN_VERSION_GONE = "run_version_gone"
    RUN_IN_PROGRESS = "run_in_progress"
    EXEC_HOST_MISSING = "exec_host_missing"
    TURN_RUNNING = "turn_running"
    PROJECT_FILE_REFUSED = "project_file_refused"
    LOCAL_TOKEN_REQUIRED = "local_token_required"  # noqa: S105
    NETWORK_CONVERTING = "network_converting"


class DomainError(Exception):
    """A refusal the client should see, one of the twelve kinds below.

    A kind fixes `status_code`. A subclass sets `code` where a client branches
    on the refusal and overrides `extras()` to add keys to the body.
    """

    status_code: ClassVar[int]
    code: ClassVar[ErrorCode | None] = None
    headers: dict[str, str] | None = None

    def __init__(self, detail: str) -> None:
        if type(self) is DomainError:
            msg = "raise a kind, not DomainError"
            raise TypeError(msg)
        self.detail = detail
        super().__init__(detail)

    def extras(self) -> dict[str, Any]:
        """Keys the body carries beyond `detail` and `code`."""
        return {}

    def body(self) -> dict[str, Any]:
        """Return the JSON body the handler answers with."""
        return {
            "detail": self.detail,
            **({"code": self.code} if self.code else {}),
            **self.extras(),
        }


class UnauthenticatedError(DomainError):
    """The caller is not signed in, or their credentials are not accepted."""

    status_code = 401


class LocalTokenRequiredError(UnauthenticatedError):
    """A local API request without the token of this start."""

    code = ErrorCode.LOCAL_TOKEN_REQUIRED


class ForbiddenError(DomainError):
    """The caller is known but not allowed to do this."""

    status_code = 403


class NotFoundError(DomainError):
    """A looked-up resource does not exist, or is not the caller's to see."""

    status_code = 404


class BlobGoneError(NotFoundError):
    """A file's bytes are no longer anywhere the hub can fetch them from."""

    code = ErrorCode.BLOB_GONE


class ConflictError(DomainError):
    """The request clashes with the current state of the resource."""

    status_code = 409


class GoneError(DomainError):
    """The resource existed and is permanently gone."""

    status_code = 410


class PaymentRequiredError(DomainError):
    """The caller's budget does not cover the request."""

    status_code = 402


class PayloadTooLargeError(DomainError):
    """A request body or an uploaded file exceeded its size limit."""

    status_code = 413


class UnsupportedMediaTypeError(DomainError):
    """The body is in a format or charset the server does not read."""

    status_code = 415


class UnprocessableError(DomainError):
    """The request is well formed but its content is refused."""

    status_code = 422


class TooManyRequestsError(DomainError):
    """The caller hit a rate limit and may retry after a pause."""

    status_code = 429

    def __init__(self, retry_after: int, detail: str | None = None) -> None:
        super().__init__(
            detail or f"Too many requests. Try again in {retry_after} seconds."
        )
        self.retry_after = retry_after
        self.headers = {"Retry-After": str(retry_after)}


class UnavailableError(DomainError):
    """A dependency or feature the request needs is not available."""

    status_code = 503


class BadGatewayError(DomainError):
    """A store the request reads from answered with broken data."""

    status_code = 502


KINDS: tuple[type[DomainError], ...] = (
    UnauthenticatedError,
    ForbiddenError,
    NotFoundError,
    ConflictError,
    GoneError,
    PaymentRequiredError,
    PayloadTooLargeError,
    UnsupportedMediaTypeError,
    UnprocessableError,
    TooManyRequestsError,
    UnavailableError,
    BadGatewayError,
)


class BudgetExhaustedError(PaymentRequiredError):
    """A wallet with a limit has no credit left."""

    code = ErrorCode.BUDGET_EXHAUSTED


class RunVersionGoneError(NotFoundError):
    """A run's files are gone: its snapshot version no longer exists."""

    code = ErrorCode.RUN_VERSION_GONE

    def __init__(self, detail: str, run_id: uuid.UUID) -> None:
        super().__init__(detail)
        self.run_id = run_id

    def extras(self) -> dict[str, Any]:
        return {"run_id": str(self.run_id)}


class BlobCorruptError(BadGatewayError):
    """Stored bytes do not hash to their digest."""

    code = ErrorCode.BLOB_CORRUPT

    def __init__(self, detail: str, digest: str) -> None:
        super().__init__(detail)
        self.digest = digest

    def extras(self) -> dict[str, Any]:
        return {"digest": self.digest}


class DeliveryPendingError(ConflictError):
    """A finished run's changes are not in the project snapshot yet."""

    code = ErrorCode.DELIVERY_PENDING

    def __init__(self, detail: str, run_id: uuid.UUID) -> None:
        super().__init__(detail)
        self.run_id = run_id

    def extras(self) -> dict[str, Any]:
        return {"run_id": str(self.run_id)}


class NetworkConvertingError(ConflictError):
    """The network is asked for and not converted yet."""

    code = ErrorCode.NETWORK_CONVERTING

    def __init__(self, path: str) -> None:
        super().__init__(f"Network {path} is being prepared. Try again in a moment.")
        self.path = path

    def extras(self) -> dict[str, Any]:
        return {"path": self.path, "state": "converting"}


# `recordstats` errors carry no HTTP status; the handler reads it from here.
# Subclasses precede their base, since lookup walks the exception's MRO.
RECORDSTATS_STATUS: dict[type, int] = {
    StatisticsQueryError: 422,
    CorruptRecordError: 422,
    RecordReadError: 422,
    RecordUnavailableError: 503,
    ComponentNotFoundError: 404,
    AttributeNotFoundError: 404,
    FlatRecordRequired: 422,
}


def recordstats_status(exc: RecordStatsError) -> int:
    """Return the HTTP status for `exc`.

    It comes from its nearest class in `RECORDSTATS_STATUS`.
    """
    for cls in type(exc).__mro__:
        if cls in RECORDSTATS_STATUS:
            return RECORDSTATS_STATUS[cls]
    return 422


class TreeError(Exception):
    """An instruction tree, node graph or model mapping failed a boot check."""
