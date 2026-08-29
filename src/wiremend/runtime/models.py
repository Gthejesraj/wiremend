from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from wiremend.models import MigrationResult, TestResult

JsonLike = dict[str, object] | list[object] | str | int | float | bool | None


class CaptureMode(StrEnum):
    STRUCTURE = "structure"
    SANITIZED = "sanitized"


class EvidenceSourceType(StrEnum):
    WIREMEND_CAPTURE = "wiremend_capture"
    OPENTELEMETRY = "opentelemetry"


class ReplayCapability(StrEnum):
    AVAILABLE = "available"
    UNAVAILABLE_INSUFFICIENT_EVIDENCE = "unavailable_insufficient_evidence"
    BLOCKED_UNSAFE = "blocked_unsafe"


class FailureClassification(StrEnum):
    AUTHENTICATION = "AUTHENTICATION"
    PERMISSION = "PERMISSION"
    RATE_LIMIT = "RATE_LIMIT"
    NOT_FOUND = "NOT_FOUND"
    INVALID_REQUEST = "INVALID_REQUEST"
    CONTRACT_MISMATCH = "CONTRACT_MISMATCH"
    SERVER_ERROR = "SERVER_ERROR"
    NETWORK_ERROR = "NETWORK_ERROR"
    UNKNOWN = "UNKNOWN"


class SourceLocation(BaseModel):
    model_config = ConfigDict(frozen=True)

    file_path: str
    line: int
    function: str | None = None


class RuntimeRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    method: str
    url: str
    path: str | None
    headers: dict[str, str] = Field(default_factory=dict)
    query: dict[str, object] = Field(default_factory=dict)
    body: JsonLike = None
    truncated: bool = False


class RuntimeResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    status_code: int
    headers: dict[str, str] = Field(default_factory=dict)
    body: JsonLike = None
    truncated: bool = False


class RuntimeEvidence(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    provider: str | None = None
    request: RuntimeRequest
    response: RuntimeResponse
    duration_ms: float | None = None
    timestamp: datetime
    source_location: SourceLocation | None = None
    capture_mode: CaptureMode
    source_type: EvidenceSourceType = EvidenceSourceType.WIREMEND_CAPTURE
    trace_id: str | None = None
    span_id: str | None = None
    service_name: str | None = None
    instrumentation_scope: str | None = None
    replay_capability: ReplayCapability = ReplayCapability.AVAILABLE


class RuntimeDriftCandidate(BaseModel):
    model_config = ConfigDict(frozen=True)

    evidence_id: str
    provider: str | None
    endpoint: str
    method: str
    status_code: int
    classification: FailureClassification
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str
    error_message: str | None = None
    error_signature: str
    suggested_parameter: str | None = None
    source_location: SourceLocation | None = None
    fingerprint: str


class RuntimeFailureCluster(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str | None
    endpoint: str
    method: str
    status_code: int
    classification: FailureClassification
    error_signature: str
    fingerprint: str
    occurrences: int
    historical_successes: int
    source_location: SourceLocation | None = None
    candidate: RuntimeDriftCandidate | None = None


class ReplayRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    headers: dict[str, str] = Field(default_factory=dict)
    body: JsonLike = None


class ExpectedFailure(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: int
    contains: str | None = None


class ReplayCassette(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: int = 1
    method: str
    url: str
    request: ReplayRequest
    expected_failure: ExpectedFailure
    source_location: SourceLocation | None = None


class ReplayResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    status_code: int | None
    body: JsonLike = None
    error: str | None = None
    duration_ms: float | None = None

    @property
    def failed(self) -> bool:
        return self.status_code is None or self.status_code >= 400


class BehaviorComparison(BaseModel):
    model_config = ConfigDict(frozen=True)

    before_status: int | None
    after_status: int | None
    before_failed: bool
    after_succeeded: bool
    error_removed: bool
    behavior_improved: bool
    explanation: str


class RuntimeInspectResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    events: tuple[RuntimeEvidence, ...]
    clusters: tuple[RuntimeFailureCluster, ...]


class RuntimeMigrationResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    candidate: RuntimeDriftCandidate
    migration: MigrationResult
    validation: TestResult | None = None
    before_replay: ReplayResult | None = None
    after_replay: ReplayResult | None = None
    comparison: BehaviorComparison | None = None


class OTelImportCluster(BaseModel):
    model_config = ConfigDict(frozen=True)

    method: str
    path: str
    status: int
    classification: FailureClassification
    error_signature: str
    count: int
    historical_successes: int
    source_location: SourceLocation | None = None


class OTelImportResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    source: EvidenceSourceType = EvidenceSourceType.OPENTELEMETRY
    input: str
    output: str | None = None
    dry_run: bool = False
    spans_seen: int
    http_client_spans: int
    events_imported: int
    duplicates_skipped: int = 0
    spans_skipped: int = 0
    failures: int = 0
    clusters: tuple[OTelImportCluster, ...] = ()
    warnings: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
