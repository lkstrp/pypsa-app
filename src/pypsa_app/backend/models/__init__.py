"""SQLAlchemy tables, their enums and the declarative base, one module per domain."""

from pypsa_app.backend.models.accounts import (
    FederatedIdentity,
    PendingSignup,
    User,
    UserRole,
    UserStatus,
    email_matches,
)
from pypsa_app.backend.models.agent import (
    DEFAULT_SESSION_NAME,
    OPEN_STATUSES,
    AgentCatalogueState,
    AgentMessage,
    AgentModel,
    AgentMonitor,
    AgentRun,
    AgentSession,
    MessageStatus,
    MonitorKind,
    MonitorState,
    TitleSource,
)
from pypsa_app.backend.models.base import Base, stamp_matches, str_enum, utcnow
from pypsa_app.backend.models.boards import BoardEntry, EntryOrigin
from pypsa_app.backend.models.infra import (
    Instance,
    Job,
    RuntimeSetting,
)
from pypsa_app.backend.models.maps import MapDocument
from pypsa_app.backend.models.metering import LedgerEntry, LedgerKind, Meter
from pypsa_app.backend.models.networks import (
    NetworkSourceVerdict,
    SourceOrigin,
    VerdictKind,
)
from pypsa_app.backend.models.outbox import DeliveryState, Email, EmailTemplate
from pypsa_app.backend.models.projects import (
    Project,
    ProjectMember,
    ProjectRole,
)
from pypsa_app.backend.models.reports import (
    Report,
)
from pypsa_app.backend.models.runs import (
    CallbackOutbox,
    ComputeBackendRow,
    Run,
    RunJob,
    RunJobCache,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    backend_allowlist,
)
from pypsa_app.backend.models.store import (
    SnapshotCause,
    SnapshotEntryKind,
    StoreGcCandidate,
    StoreGcState,
    StoreName,
    StoreNamespace,
    StorePendingUpload,
    StorePointer,
    StorePublishRequest,
    StoreSnapshot,
    StoreSnapshotEntry,
    StoreTier,
)
from pypsa_app.backend.models.study import Study, StudyRun
from pypsa_app.backend.models.wallets import HolderKind, Wallet

__all__ = [
    "DEFAULT_SESSION_NAME",
    "OPEN_STATUSES",
    "AgentCatalogueState",
    "AgentMessage",
    "AgentModel",
    "AgentMonitor",
    "AgentRun",
    "AgentSession",
    "Base",
    "BoardEntry",
    "CallbackOutbox",
    "ComputeBackendRow",
    "DeliveryState",
    "Email",
    "EmailTemplate",
    "EntryOrigin",
    "FederatedIdentity",
    "HolderKind",
    "Instance",
    "Job",
    "LedgerEntry",
    "LedgerKind",
    "MapDocument",
    "MessageStatus",
    "Meter",
    "MonitorKind",
    "MonitorState",
    "NetworkSourceVerdict",
    "PendingSignup",
    "Project",
    "ProjectMember",
    "ProjectRole",
    "Report",
    "Run",
    "RunJob",
    "RunJobCache",
    "RunJobCauseClass",
    "RunJobStatus",
    "RunStatus",
    "RuntimeSetting",
    "SnapshotCause",
    "SnapshotEntryKind",
    "SourceOrigin",
    "StoreGcCandidate",
    "StoreGcState",
    "StoreName",
    "StoreNamespace",
    "StorePendingUpload",
    "StorePointer",
    "StorePublishRequest",
    "StoreSnapshot",
    "StoreSnapshotEntry",
    "StoreTier",
    "Study",
    "StudyRun",
    "TitleSource",
    "User",
    "UserRole",
    "UserStatus",
    "VerdictKind",
    "Wallet",
    "backend_allowlist",
    "email_matches",
    "stamp_matches",
    "str_enum",
    "utcnow",
]
