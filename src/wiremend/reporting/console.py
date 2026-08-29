from __future__ import annotations

from wiremend.models import ChangeImpact, ChangeSeverity, ScanResult


def render_console(result: ScanResult) -> str:
    lines: list[str] = [
        "WireMend",
        "API compatibility scan",
        "",
        f"Scanned Python files: {result.summary.scanned_python_files}",
        f"Breaking changes: {result.summary.breaking_changes}",
        f"Non-breaking changes: {result.summary.non_breaking_changes}",
        f"Warnings: {result.summary.warnings}",
        "",
    ]

    if not result.changes:
        lines.append("No API changes detected.")
    else:
        for index, change_impact in enumerate(result.changes, start=1):
            lines.extend(_render_change(index, change_impact))
            lines.append("")

    lines.extend(
        [
            "Summary",
            "-------",
            f"Breaking changes: {result.summary.breaking_changes}",
            f"Potentially impacted files: {result.summary.impacted_files}",
        ]
    )
    return "\n".join(lines).rstrip() + "\n"


def _render_change(index: int, change_impact: ChangeImpact) -> list[str]:
    change = change_impact.change
    heading = change.path
    if change.method is not None:
        heading = f"{change.method.value.upper()} {change.path}"
    severity = _severity_label(change.severity)
    lines = [
        f"{index}. {heading or 'Specification warning'}",
        f"   {severity}",
        f"   {change.explanation}",
    ]
    if change.location:
        lines.append(f"   Location: {change.location}")
    if change.previous_value is not None or change.new_value is not None:
        lines.append(f"   Previous: {change.previous_value}")
        lines.append(f"   New: {change.new_value}")

    if change_impact.impacted_locations:
        lines.append("")
        lines.append("   Impacted locations:")
        for location in change_impact.impacted_locations:
            lines.append(
                f"   - {location.file_path}:{location.line}   {location.confidence.value.upper()}"
            )
    return lines


def _severity_label(severity: ChangeSeverity) -> str:
    if severity is ChangeSeverity.NON_BREAKING:
        return "NON-BREAKING"
    return severity.value.upper()
