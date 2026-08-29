from __future__ import annotations

from pathlib import Path

from wiremend.migration.patcher import apply_edits_to_source, build_unified_diff
from wiremend.migration.python_analyzer import analyze_json_payload
from wiremend.models import (
    ApiChange,
    ChangeImpact,
    ChangeType,
    ImpactLocation,
    MigrationProposal,
    MigrationResult,
    MigrationSafety,
    MigrationSummary,
    ScalarValue,
    SchemaProperty,
    SourceEdit,
)

_NO_VALUE = object()


def plan_migrations(
    repo_path: Path,
    change_impacts: tuple[ChangeImpact, ...],
) -> MigrationResult:
    proposals: list[MigrationProposal] = []
    for change_impact in change_impacts:
        for location in change_impact.impacted_locations:
            proposal = plan_migration(repo_path, change_impact.change, location)
            if proposal is not None:
                proposals.append(proposal)
    return MigrationResult(
        summary=_summary(tuple(proposals)),
        migrations=tuple(proposals),
    )


def plan_migration(
    repo_path: Path,
    change: ApiChange,
    location: ImpactLocation,
) -> MigrationProposal | None:
    if change.change_type in {
        ChangeType.REQUEST_PROPERTY_ADDED,
        ChangeType.REQUEST_PROPERTY_REQUIRED_CHANGED,
    }:
        return _plan_required_property(repo_path, change, location)
    if change.change_type is ChangeType.REQUEST_PROPERTY_REMOVED:
        return _plan_removed_property(repo_path, change, location)
    return None


def _plan_required_property(
    repo_path: Path,
    change: ApiChange,
    location: ImpactLocation,
) -> MigrationProposal:
    property_name = change.location or ""
    analysis = analyze_json_payload(repo_path, change, location)
    if analysis is None:
        return _proposal(
            change, location, MigrationSafety.UNSUPPORTED, "Could not find matched call site."
        )
    if analysis.unsupported_reason is not None:
        return _proposal(change, location, MigrationSafety.UNSUPPORTED, analysis.unsupported_reason)
    if property_name in analysis.keys:
        return _proposal(
            change,
            location,
            MigrationSafety.ALREADY_COMPATIBLE,
            f"Payload already supplies required property '{property_name}'.",
        )

    value = _deterministic_value(change.new_schema)
    if value is _NO_VALUE:
        return _proposal(
            change,
            location,
            MigrationSafety.NEEDS_REVIEW,
            "No deterministic value can be derived from the API specification.",
        )
    if analysis.insert_offset is None or analysis.insert_text_template is None:
        return _proposal(
            change,
            location,
            MigrationSafety.NEEDS_REVIEW,
            "Could not preserve source formatting for a safe edit.",
        )

    replacement = analysis.insert_text_template.format(
        key=property_name,
        value=_python_literal(value),
    )
    edit = SourceEdit(
        file_path=str(analysis.file_path),
        start_offset=analysis.insert_offset,
        end_offset=analysis.insert_offset,
        original_text="",
        replacement_text=replacement,
    )
    return _proposal_with_edits(
        repo_path,
        change,
        location,
        MigrationSafety.SAFE_AUTOFIX,
        _value_reason(change.new_schema),
        analysis.source,
        analysis.file_path,
        (edit,),
    )


def _plan_removed_property(
    repo_path: Path,
    change: ApiChange,
    location: ImpactLocation,
) -> MigrationProposal:
    property_name = change.location or ""
    analysis = analyze_json_payload(repo_path, change, location)
    if analysis is None:
        return _proposal(
            change, location, MigrationSafety.UNSUPPORTED, "Could not find matched call site."
        )
    if analysis.unsupported_reason is not None:
        return _proposal(change, location, MigrationSafety.UNSUPPORTED, analysis.unsupported_reason)
    if property_name not in analysis.keys:
        return _proposal(
            change,
            location,
            MigrationSafety.ALREADY_COMPATIBLE,
            f"Payload does not send removed property '{property_name}'.",
        )
    edit = analysis.removable_key_edits.get(property_name)
    if edit is None:
        return _proposal(
            change,
            location,
            MigrationSafety.NEEDS_REVIEW,
            (
                "Removed property exists, but WireMend cannot remove it without risking "
                "formatting damage."
            ),
        )
    return _proposal_with_edits(
        repo_path,
        change,
        location,
        MigrationSafety.SAFE_AUTOFIX,
        f"Payload directly sends removed property '{property_name}'.",
        analysis.source,
        analysis.file_path,
        (edit,),
    )


def _deterministic_value(schema: SchemaProperty | None) -> ScalarValue | object:
    if schema is None:
        return _NO_VALUE
    if schema.default_provided:
        return schema.default_value
    if len(schema.enum_values) == 1:
        return schema.enum_values[0]
    return _NO_VALUE


def _value_reason(schema: SchemaProperty | None) -> str:
    if schema is not None and schema.default_provided:
        return "Required property has OpenAPI default."
    return "Required property has exactly one OpenAPI enum value."


def _python_literal(value: ScalarValue | object) -> str:
    if isinstance(value, str):
        return f'"{value}"'
    return repr(value)


def _proposal(
    change: ApiChange,
    location: ImpactLocation,
    safety: MigrationSafety,
    reason: str,
) -> MigrationProposal:
    return MigrationProposal(
        change=change,
        location=location,
        safety=safety,
        reason=reason,
        confidence=location.confidence,
    )


def _proposal_with_edits(
    repo_path: Path,
    change: ApiChange,
    location: ImpactLocation,
    safety: MigrationSafety,
    reason: str,
    source: str,
    file_path: Path,
    edits: tuple[SourceEdit, ...],
) -> MigrationProposal:
    proposed = apply_edits_to_source(source, edits)
    return MigrationProposal(
        change=change,
        location=location,
        safety=safety,
        reason=reason,
        edits=edits,
        original_code=source,
        proposed_code=proposed,
        patch=build_unified_diff(repo_path, file_path, source, proposed),
        confidence=location.confidence,
    )


def _summary(proposals: tuple[MigrationProposal, ...]) -> MigrationSummary:
    return summarize_migrations(proposals)


def summarize_migrations(proposals: tuple[MigrationProposal, ...]) -> MigrationSummary:
    return MigrationSummary(
        safe_autofixes=sum(
            proposal.safety is MigrationSafety.SAFE_AUTOFIX for proposal in proposals
        ),
        runtime_evidence_autofixes=sum(
            proposal.safety is MigrationSafety.RUNTIME_EVIDENCE_AUTOFIX
            for proposal in proposals
        ),
        needs_review=sum(
            proposal.safety is MigrationSafety.NEEDS_REVIEW for proposal in proposals
        ),
        unsupported=sum(proposal.safety is MigrationSafety.UNSUPPORTED for proposal in proposals),
        already_compatible=sum(
            proposal.safety is MigrationSafety.ALREADY_COMPATIBLE for proposal in proposals
        ),
        agent_validated=sum(
            proposal.safety is MigrationSafety.AGENT_VALIDATED for proposal in proposals
        ),
        agent_rejected=sum(
            proposal.safety is MigrationSafety.AGENT_REJECTED for proposal in proposals
        ),
        needs_human_review=sum(
            proposal.safety is MigrationSafety.NEEDS_HUMAN_REVIEW for proposal in proposals
        ),
    )
