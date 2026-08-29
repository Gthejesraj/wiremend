from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError

from wiremend.agent.context import build_agent_request
from wiremend.agent.providers.base import AgentProvider
from wiremend.agent.validator import validate_agent_response
from wiremend.migration.planner import summarize_migrations
from wiremend.models import MigrationProposal, MigrationResult, MigrationSafety, TestResult

UNRESOLVED_SAFETIES = {
    MigrationSafety.NEEDS_REVIEW,
    MigrationSafety.UNSUPPORTED,
}


def plan_agent_migrations(
    repo_path: Path,
    deterministic_result: MigrationResult,
    provider: AgentProvider,
    *,
    max_agent_migrations: int = 5,
    run_tests: bool = False,
    test_command: str | None = None,
    test_timeout: int = 120,
) -> MigrationResult:
    final: list[MigrationProposal] = []
    unresolved = [
        proposal
        for proposal in deterministic_result.migrations
        if proposal.safety in UNRESOLVED_SAFETIES
    ]
    evaluated = 0
    last_validation: TestResult | None = deterministic_result.validation

    for proposal in deterministic_result.migrations:
        if proposal.safety not in UNRESOLVED_SAFETIES:
            final.append(proposal)
            continue
        if evaluated >= max_agent_migrations:
            final.append(
                proposal.model_copy(
                    update={
                        "reason": (
                            f"{proposal.reason} Agent migration limit "
                            f"{max_agent_migrations} reached."
                        )
                    }
                )
            )
            continue

        evaluated += 1
        try:
            request = build_agent_request(
                repo_path, proposal.change, proposal.location, proposal.reason
            )
            response = provider.plan_migration(request)
            agent_proposal, validation = validate_agent_response(
                repo_path,
                proposal,
                request,
                response,
                provider.provider_name,
                provider.model_name,
                run_tests=run_tests,
                test_command=test_command,
                test_timeout=test_timeout,
            )
        except (ValueError, ValidationError) as exc:
            agent_proposal = proposal.model_copy(
                update={
                    "safety": MigrationSafety.AGENT_REJECTED,
                    "reason": f"Agent migration rejected: {exc}",
                    "planner": "agent",
                    "provider": provider.provider_name,
                    "model": provider.model_name,
                }
            )
            validation = None
        final.append(agent_proposal)
        if validation is not None:
            last_validation = validation

    if len(unresolved) > max_agent_migrations:
        final.append(
            MigrationProposal(
                change=unresolved[max_agent_migrations].change,
                location=unresolved[max_agent_migrations].location,
                safety=MigrationSafety.NEEDS_HUMAN_REVIEW,
                reason=(
                    f"WireMend found {len(unresolved)} unresolved migrations. "
                    f"Agent limit is {max_agent_migrations}. Only the first "
                    f"{max_agent_migrations} were evaluated."
                ),
                confidence=unresolved[max_agent_migrations].confidence,
                planner="agent",
                provider=provider.provider_name,
                model=provider.model_name,
            )
        )

    migrations = tuple(final)
    return MigrationResult(
        summary=summarize_migrations(migrations),
        migrations=migrations,
        validation=last_validation,
    )
