from __future__ import annotations

import json

from wiremend.models import MigrationResult
from wiremend.reporting.migration import render_migration_console
from wiremend.runtime.models import RuntimeInspectResult, RuntimeMigrationResult


def render_runtime_inspect_console(result: RuntimeInspectResult) -> str:
    failures = sum(cluster.occurrences for cluster in result.clusters)
    lines = [
        "WireMend Runtime",
        "",
        f"Captured events: {len(result.events)}",
        f"Failures: {failures}",
        "",
    ]
    if not result.clusters:
        lines.append("No runtime drift candidates detected.")
        return "\n".join(lines).rstrip() + "\n"

    for cluster in result.clusters:
        lines.extend(
            [
                "Runtime drift candidate",
                "",
                "Provider:",
                cluster.provider or "unknown",
                "",
                "Endpoint:",
                f"{cluster.method} {cluster.endpoint}",
                "",
            ]
        )
        if cluster.source_location is not None:
            lines.extend(
                [
                    "Source:",
                    f"{cluster.source_location.file_path}:{cluster.source_location.line}",
                    "",
                ]
            )
        lines.extend(
            [
                "Observed:",
                f"{cluster.occurrences} x HTTP {cluster.status_code}",
                "",
                "Historical successful calls:",
                str(cluster.historical_successes),
                "",
                "Classification:",
                cluster.classification.value,
                "",
                "Error:",
                cluster.error_signature,
                "",
                "OpenAPI evidence:",
                "not required",
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def render_runtime_inspect_json(result: RuntimeInspectResult) -> str:
    return json.dumps(result.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"


def render_runtime_migration_console(result: RuntimeMigrationResult) -> str:
    lines = [
        "WireMend Runtime Migration",
        "",
        f"Classification: {result.candidate.classification.value}",
        f"Fingerprint: {result.candidate.fingerprint}",
        f"Endpoint: {result.candidate.method} {result.candidate.endpoint}",
        "",
        render_migration_console(
            MigrationResult(
                summary=result.migration.summary,
                migrations=result.migration.migrations,
                validation=result.validation or result.migration.validation,
                publication=result.migration.publication,
            )
        ).rstrip(),
    ]
    if result.comparison is not None:
        lines.extend(
            [
                "",
                "Replay comparison",
                "",
                f"Before: HTTP {result.comparison.before_status}",
                f"After: HTTP {result.comparison.after_status}",
                result.comparison.explanation,
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def render_runtime_migration_json(result: RuntimeMigrationResult) -> str:
    return json.dumps(result.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
