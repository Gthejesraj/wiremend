from __future__ import annotations

import json

from wiremend.models import MigrationResult, MigrationSafety, PublicationResult, TestResult


def render_migration_console(result: MigrationResult) -> str:
    lines = [
        "WireMend",
        "Migration planner",
        "",
        f"Safe autofixes: {result.summary.safe_autofixes}",
        f"Runtime evidence autofixes: {result.summary.runtime_evidence_autofixes}",
        f"Needs review: {result.summary.needs_review}",
        f"Unsupported: {result.summary.unsupported}",
        f"Already compatible: {result.summary.already_compatible}",
        f"Agent validated: {result.summary.agent_validated}",
        f"Agent rejected: {result.summary.agent_rejected}",
        f"Needs human review: {result.summary.needs_human_review}",
        "",
    ]

    if not result.migrations:
        lines.append("No deterministic migration proposals were produced.")
    for proposal in result.migrations:
        change = proposal.change
        method = change.method.value.upper() if change.method is not None else "UNKNOWN"
        lines.extend(
            [
                f"{method} {change.path}",
                "",
                f"Breaking change: {change.explanation}",
                f"Affected: {proposal.location.file_path}:{proposal.location.line}",
                "",
                f"Migration: {_safety_label(proposal.safety)}",
                f"Reason: {proposal.reason}",
            ]
        )
        if proposal.planner != "deterministic":
            lines.append(
                f"Planner: {proposal.planner} ({proposal.provider or 'unknown'}, "
                f"{proposal.model or 'unknown'})"
            )
            if proposal.agent_confidence is not None:
                lines.append(f"Agent confidence: {proposal.agent_confidence:.2f}")
        if proposal.patch:
            lines.extend(["", "Proposed patch:", "", proposal.patch.rstrip()])
        lines.append("")

    if result.validation is not None:
        lines.extend(_render_validation(result.validation))

    if result.publication is not None:
        lines.extend(["", *_render_publication(result.publication)])

    return "\n".join(lines).rstrip() + "\n"


def render_migration_json(result: MigrationResult) -> str:
    return json.dumps(result.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"


def _safety_label(safety: MigrationSafety) -> str:
    return safety.value.replace("_", " ").upper()


def _render_validation(validation: TestResult) -> list[str]:
    status = "PASS" if validation.passed else "FAIL"
    if validation.timed_out:
        status = "TIMEOUT"
    lines = [
        "Validation",
        "",
        "Applied migrations in temporary workspace.",
        "",
        f"Command: {validation.command}",
        f"Result: {status}",
    ]
    if validation.stdout:
        lines.extend(["", validation.stdout.rstrip()])
    if validation.stderr:
        lines.extend(["", validation.stderr.rstrip()])
    return lines


def _render_publication(publication: PublicationResult) -> list[str]:
    lines = [
        "Publication",
        "",
        f"Provider: {publication.provider}",
        f"Status: {publication.status.value}",
        f"Branch: {publication.branch}",
        f"Base branch: {publication.base_branch}",
        f"Commit: {publication.commit or 'not created'}",
        f"PR title: {publication.title}",
        "Files:",
    ]
    lines.extend(f"- {file}" for file in publication.files)
    if publication.pull_request is not None:
        lines.extend(
            [
                "",
                f"PR #{publication.pull_request.number}",
                publication.pull_request.url,
                f"Draft: {publication.pull_request.draft}",
            ]
        )
    if publication.message:
        lines.extend(["", publication.message])
    if publication.status.value == "dry_run":
        lines.extend(["", "PR body:", "", publication.body])
    return lines
