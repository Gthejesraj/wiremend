from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class AgentSourceEdit(BaseModel):
    model_config = ConfigDict(frozen=True)

    file: str
    expected_original: str
    replacement: str
    allow_deletion: bool = False


class AgentMigrationRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    endpoint: str
    method: str
    change_type: str
    change_explanation: str
    old_schema_fragment: dict[str, object] | None = None
    new_schema_fragment: dict[str, object] | None = None
    affected_source_file: str
    affected_line: int
    affected_function: str | None = None
    http_call_expression: str
    request_payload_expression: str | None = None
    nearby_imports: tuple[str, ...] = ()
    surrounding_source: str
    in_scope_names: tuple[str, ...] = ()
    deterministic_planner_reason: str


class AgentMigrationResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    can_migrate: bool
    explanation: str
    assumptions: tuple[str, ...] = ()
    confidence: float = Field(ge=0.0, le=1.0)
    edits: tuple[AgentSourceEdit, ...] = ()
    requires_human_input: bool = False
    risks: tuple[str, ...] = ()


class AgentRunRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str
    model: str
    evaluated_migrations: int
    limit: int
    message: str | None = None
