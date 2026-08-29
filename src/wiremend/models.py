from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

ScalarValue = str | int | float | bool | None


class ChangeSeverity(StrEnum):
    BREAKING = "breaking"
    NON_BREAKING = "non_breaking"
    WARNING = "warning"


class ChangeType(StrEnum):
    ENDPOINT_ADDED = "endpoint_added"
    ENDPOINT_REMOVED = "endpoint_removed"
    METHOD_ADDED = "method_added"
    METHOD_REMOVED = "method_removed"
    PARAMETER_ADDED = "parameter_added"
    PARAMETER_REMOVED = "parameter_removed"
    PARAMETER_REQUIRED_CHANGED = "parameter_required_changed"
    PARAMETER_TYPE_CHANGED = "parameter_type_changed"
    REQUEST_PROPERTY_ADDED = "request_property_added"
    REQUEST_PROPERTY_REMOVED = "request_property_removed"
    REQUEST_PROPERTY_REQUIRED_CHANGED = "request_property_required_changed"
    REQUEST_PROPERTY_TYPE_CHANGED = "request_property_type_changed"
    RESPONSE_STATUS_REMOVED = "response_status_removed"
    RESPONSE_PROPERTY_REMOVED = "response_property_removed"
    RESPONSE_PROPERTY_TYPE_CHANGED = "response_property_type_changed"
    UNSUPPORTED_OPENAPI_FEATURE = "unsupported_openapi_feature"


class MigrationSafety(StrEnum):
    SAFE_AUTOFIX = "safe_autofix"
    RUNTIME_EVIDENCE_AUTOFIX = "runtime_evidence_autofix"
    NEEDS_REVIEW = "needs_review"
    UNSUPPORTED = "unsupported"
    ALREADY_COMPATIBLE = "already_compatible"
    AGENT_PROPOSED = "agent_proposed"
    AGENT_VALIDATED = "agent_validated"
    AGENT_REJECTED = "agent_rejected"
    NEEDS_HUMAN_REVIEW = "needs_human_review"


class PublicationStatus(StrEnum):
    DRY_RUN = "dry_run"
    CREATED = "created"
    PUSHED_PR_FAILED = "pushed_pr_failed"
    NOT_PUBLISHED = "not_published"
    ALREADY_REPORTED = "already_reported"
    REMOTE_BRANCH_ONLY = "remote_branch_only"
    PR_RECOVERED = "pr_recovered"
    PREVIOUS_REPORT_CLOSED = "previous_report_closed"
    PREVIOUS_REPORT_MERGED = "previous_report_merged"
    PUBLICATION_CONFLICT = "publication_conflict"
    REMOTE_STATE_UNKNOWN = "remote_state_unknown"
    PUBLICATION_FAILED = "publication_failed"


class ImpactConfidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class HttpMethod(StrEnum):
    GET = "get"
    POST = "post"
    PUT = "put"
    PATCH = "patch"
    DELETE = "delete"
    OPTIONS = "options"
    HEAD = "head"
    TRACE = "trace"


HTTP_METHODS = {method.value for method in HttpMethod}


class ApiParameter(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    location: str
    required: bool
    schema_type: str | None = None

    @property
    def key(self) -> tuple[str, str]:
        return (self.location, self.name)


class SchemaProperty(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    schema_type: str | None
    required: bool = False
    default_provided: bool = False
    default_value: ScalarValue = None
    enum_values: tuple[ScalarValue, ...] = ()


class ApiOperation(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    method: HttpMethod
    parameters: tuple[ApiParameter, ...] = ()
    request_properties: tuple[SchemaProperty, ...] = ()
    response_properties: dict[str, tuple[SchemaProperty, ...]] = Field(default_factory=dict)
    response_statuses: tuple[str, ...] = ()

    @property
    def key(self) -> tuple[str, HttpMethod]:
        return (self.path, self.method)


class ApiSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    source_path: Path
    openapi_version: str
    operations: tuple[ApiOperation, ...]
    warnings: tuple[str, ...] = ()

    def operation_map(self) -> dict[tuple[str, HttpMethod], ApiOperation]:
        return {operation.key: operation for operation in self.operations}


class ApiChange(BaseModel):
    model_config = ConfigDict(frozen=True)

    change_type: ChangeType
    severity: ChangeSeverity
    path: str
    method: HttpMethod | None = None
    location: str | None = None
    previous_value: str | None = None
    new_value: str | None = None
    explanation: str
    previous_schema: SchemaProperty | None = None
    new_schema: SchemaProperty | None = None


class ImpactLocation(BaseModel):
    model_config = ConfigDict(frozen=True)

    file_path: str
    line: int
    confidence: ImpactConfidence
    matched_text: str


class ChangeImpact(BaseModel):
    model_config = ConfigDict(frozen=True)

    change: ApiChange
    impacted_locations: tuple[ImpactLocation, ...] = ()


class ScanSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    breaking_changes: int
    non_breaking_changes: int
    warnings: int
    impacted_files: int
    scanned_python_files: int


class ScanResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    summary: ScanSummary
    changes: tuple[ChangeImpact, ...]
    warnings: tuple[str, ...] = ()


class SourceEdit(BaseModel):
    model_config = ConfigDict(frozen=True)

    file_path: str
    start_offset: int
    end_offset: int
    original_text: str
    replacement_text: str


class MigrationProposal(BaseModel):
    model_config = ConfigDict(frozen=True)

    change: ApiChange
    location: ImpactLocation
    safety: MigrationSafety
    reason: str
    edits: tuple[SourceEdit, ...] = ()
    original_code: str | None = None
    proposed_code: str | None = None
    patch: str | None = None
    confidence: ImpactConfidence
    planner: str = "deterministic"
    provider: str | None = None
    model: str | None = None
    agent_confidence: float | None = None
    tests_ran: bool = False
    files_changed: tuple[str, ...] = ()


class TestResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    command: str
    return_code: int | None
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool = False

    @property
    def passed(self) -> bool:
        return self.return_code == 0 and not self.timed_out


class PullRequestPublication(BaseModel):
    model_config = ConfigDict(frozen=True)

    number: int
    url: str
    title: str
    draft: bool
    state: str = "open"
    head: str | None = None
    base: str | None = None
    merged: bool = False


class PublicationResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str = "github"
    status: PublicationStatus
    branch: str
    base_branch: str
    commit: str | None = None
    title: str
    body: str
    files: tuple[str, ...]
    fingerprint: str | None = None
    pull_request: PullRequestPublication | None = None
    pull_requests: tuple[PullRequestPublication, ...] = ()
    message: str | None = None


class MigrationSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    safe_autofixes: int
    runtime_evidence_autofixes: int = 0
    needs_review: int
    unsupported: int
    already_compatible: int
    agent_validated: int = 0
    agent_rejected: int = 0
    needs_human_review: int = 0


class MigrationResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    summary: MigrationSummary
    migrations: tuple[MigrationProposal, ...]
    validation: TestResult | None = None
    publication: PublicationResult | None = None
