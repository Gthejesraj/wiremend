from __future__ import annotations

import json

from wiremend.monitoring.models import WatchResult


def render_watch_console(result: WatchResult) -> str:
    lines = ["WireMend Watch", ""]
    for api in result.apis:
        lines.extend(
            [
                api.name,
                "-" * len(api.name),
                "",
                f"Remote: {api.spec_url}",
                f"Snapshot: {api.snapshot}",
                f"Status: {api.status.value}",
            ]
        )
        if api.previous_hash:
            lines.append(f"Previous: {api.previous_hash[:8]}")
        if api.current_hash:
            lines.append(f"Current: {api.current_hash[:8]}")
        if api.fingerprint:
            lines.append(f"Fingerprint: {api.fingerprint}")
        if api.breaking_changes or api.non_breaking_changes:
            lines.append(f"Breaking changes: {api.breaking_changes}")
            lines.append(f"Non-breaking changes: {api.non_breaking_changes}")
        if api.migration is not None:
            lines.append(f"Migration proposals: {len(api.migration.migrations)}")
            if api.migration.validation is not None:
                status = "PASS" if api.migration.validation.passed else "FAIL"
                lines.append(f"Tests: {status}")
        if api.publication is not None:
            lines.append(f"Publication: {api.publication.status.value}")
            lines.append(f"Branch: {api.publication.branch}")
            if api.publication.pull_request is not None:
                lines.append(f"PR: #{api.publication.pull_request.number}")
                lines.append(api.publication.pull_request.url)
        if api.message:
            lines.extend(["", api.message])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_watch_json(result: WatchResult) -> str:
    return json.dumps(result.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
