from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from wiremend.models import MigrationResult, PublicationResult


class WatchStatus(StrEnum):
    BASELINE_CREATED = "baseline_created"
    NO_CHANGE = "no_change"
    NON_BREAKING_CHANGE = "non_breaking_change"
    BREAKING_CHANGE = "breaking_change"
    MIGRATION_PROPOSED = "migration_proposed"
    PR_CREATED = "pr_created"
    ALREADY_REPORTED = "already_reported"
    NEEDS_REVIEW = "needs_review"
    VALIDATION_FAILED = "validation_failed"
    FETCH_FAILED = "fetch_failed"


class FetchedSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    url: str
    content: str
    content_type: str | None = None


class WatchApiResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    status: WatchStatus
    spec_url: str
    snapshot: str
    previous_hash: str | None = None
    current_hash: str | None = None
    fingerprint: str | None = None
    breaking_changes: int = 0
    non_breaking_changes: int = 0
    migration: MigrationResult | None = None
    publication: PublicationResult | None = None
    message: str | None = None


class WatchResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    apis: tuple[WatchApiResult, ...]
