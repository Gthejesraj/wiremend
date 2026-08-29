from __future__ import annotations

from typing import Protocol

from wiremend.agent.models import AgentMigrationRequest, AgentMigrationResponse


class AgentProvider(Protocol):
    @property
    def provider_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    def plan_migration(self, request: AgentMigrationRequest) -> AgentMigrationResponse: ...
