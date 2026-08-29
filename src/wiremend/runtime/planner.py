from __future__ import annotations

import ast
from pathlib import Path

from wiremend.agent.models import AgentMigrationRequest
from wiremend.agent.providers.base import AgentProvider
from wiremend.agent.validator import validate_agent_response
from wiremend.migration.patcher import apply_edits_to_source, build_unified_diff
from wiremend.migration.planner import summarize_migrations
from wiremend.migration.workspace import validate_proposals_in_workspace
from wiremend.models import (
    ApiChange,
    ChangeSeverity,
    ChangeType,
    HttpMethod,
    ImpactConfidence,
    ImpactLocation,
    MigrationProposal,
    MigrationResult,
    MigrationSafety,
    SourceEdit,
    TestResult,
)
from wiremend.runtime.models import (
    FailureClassification,
    RuntimeDriftCandidate,
    RuntimeEvidence,
    RuntimeMigrationResult,
)
from wiremend.runtime.source_map import resolve_source_location


def plan_runtime_migration(
    repo_path: Path,
    candidate: RuntimeDriftCandidate,
    evidence: RuntimeEvidence,
    *,
    test_command: str | None = None,
    test_timeout: int = 120,
    agent_provider: AgentProvider | None = None,
) -> RuntimeMigrationResult:
    repo_path = repo_path.resolve()
    base = _base_proposal(candidate)
    proposal = _deterministic_proposal(repo_path, candidate, base)
    validation = None
    if proposal.safety is MigrationSafety.NEEDS_REVIEW and agent_provider is not None:
        proposal, validation = _agent_proposal(
            repo_path,
            candidate,
            evidence,
            base,
            agent_provider,
            test_command=test_command,
            test_timeout=test_timeout,
        )
    elif proposal.safety is MigrationSafety.RUNTIME_EVIDENCE_AUTOFIX:
        validation = validate_proposals_in_workspace(
            repo_path,
            (proposal,),
            test_command=test_command,
            timeout_seconds=test_timeout,
        )
        if not validation.passed:
            proposal = proposal.model_copy(
                update={
                    "safety": MigrationSafety.NEEDS_REVIEW,
                    "reason": "Runtime migration failed temporary workspace validation.",
                }
            )
    migration = MigrationResult(
        summary=summarize_migrations((proposal,)),
        migrations=(proposal,),
        validation=validation,
    )
    return RuntimeMigrationResult(candidate=candidate, migration=migration, validation=validation)


def _deterministic_proposal(
    repo_path: Path,
    candidate: RuntimeDriftCandidate,
    base: MigrationProposal,
) -> MigrationProposal:
    if candidate.classification is not FailureClassification.CONTRACT_MISMATCH:
        return base.model_copy(update={"reason": "Runtime failure is not a contract mismatch."})
    if not candidate.suggested_parameter:
        return base.model_copy(update={"reason": "Runtime evidence did not name one parameter."})
    if candidate.source_location is None:
        return base.model_copy(update={"reason": "Runtime evidence has no source location."})

    try:
        file_path = resolve_source_location(repo_path, candidate.source_location)
        source = file_path.read_text(encoding="utf-8")
        edit = _keyword_removal_edit(
            source,
            file_path,
            candidate.source_location.line,
            candidate.suggested_parameter,
        )
    except ValueError as exc:
        return base.model_copy(update={"reason": str(exc)})

    proposed = apply_edits_to_source(source, (edit,))
    return base.model_copy(
        update={
            "safety": MigrationSafety.RUNTIME_EVIDENCE_AUTOFIX,
            "reason": f"Runtime error explicitly rejects `{candidate.suggested_parameter}`.",
            "edits": (edit,),
            "original_code": source,
            "proposed_code": proposed,
            "patch": build_unified_diff(repo_path.resolve(), file_path, source, proposed),
            "planner": "runtime",
            "files_changed": (candidate.source_location.file_path,),
        }
    )


def _keyword_removal_edit(
    source: str,
    file_path: Path,
    line: int,
    parameter: str,
) -> SourceEdit:
    tree = ast.parse(source, filename=str(file_path))
    call = _find_call_at_line(tree, line, parameter)
    if call is None:
        raise ValueError(f"Could not find runtime call expression at line {line}.")
    keyword = next((item for item in call.keywords if item.arg == parameter), None)
    if keyword is None:
        raise ValueError(f"Runtime call does not include keyword `{parameter}`.")
    if keyword.end_lineno is None or keyword.end_col_offset is None:
        raise ValueError(f"Could not locate keyword `{parameter}` precisely.")

    lines = source.splitlines(keepends=True)
    if _keyword_occupies_own_line(lines, keyword):
        start = sum(len(item) for item in lines[: keyword.lineno - 1])
        end = sum(len(item) for item in lines[: keyword.end_lineno])
    else:
        start = sum(len(item) for item in lines[: keyword.lineno - 1]) + keyword.col_offset
        end = sum(len(item) for item in lines[: keyword.end_lineno - 1]) + keyword.end_col_offset
        if source[end : end + 1] == ",":
            end += 1
        elif source[start - 1 : start] == ",":
            start -= 1
    original = source[start:end]
    proposed = source[:start] + source[end:]
    try:
        ast.parse(proposed, filename=str(file_path))
    except SyntaxError as exc:
        raise ValueError(f"Removing `{parameter}` produced invalid Python syntax.") from exc
    return SourceEdit(
        file_path=str(file_path),
        start_offset=start,
        end_offset=end,
        original_text=original,
        replacement_text="",
    )


def _keyword_occupies_own_line(lines: list[str], keyword: ast.keyword) -> bool:
    if keyword.lineno != keyword.end_lineno:
        return False
    line_text = lines[keyword.lineno - 1]
    before = line_text[: keyword.col_offset].strip()
    after = line_text[keyword.end_col_offset :].strip()
    return before == "" and after in {"", ","}


def _find_call_at_line(tree: ast.AST, line: int, parameter: str) -> ast.Call | None:
    keyword_matches: list[ast.Call] = []
    containing: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or node.end_lineno is None:
            continue
        if node.lineno <= line <= node.end_lineno:
            containing.append(node)
            if any(keyword.arg == parameter for keyword in node.keywords):
                keyword_matches.append(node)
    if keyword_matches:
        return min(keyword_matches, key=lambda item: item.end_lineno or item.lineno)
    best: ast.Call | None = None
    for node in containing:
        if best is None or node.lineno >= best.lineno:
            best = node
    return best


def _base_proposal(candidate: RuntimeDriftCandidate) -> MigrationProposal:
    location = _impact_location(candidate)
    return MigrationProposal(
        change=_api_change(candidate),
        location=location,
        safety=MigrationSafety.NEEDS_REVIEW,
        reason="Runtime evidence was insufficient for deterministic migration.",
        confidence=location.confidence,
        planner="runtime",
    )


def _api_change(candidate: RuntimeDriftCandidate) -> ApiChange:
    method = candidate.method.lower()
    return ApiChange(
        change_type=ChangeType.REQUEST_PROPERTY_REMOVED,
        severity=ChangeSeverity.BREAKING,
        path=candidate.endpoint,
        method=HttpMethod(method) if method in {item.value for item in HttpMethod} else None,
        location=candidate.suggested_parameter,
        explanation=(
            "Runtime evidence indicates the provider rejected a previously sent "
            f"parameter: {candidate.suggested_parameter or 'unknown'}"
        ),
    )


def _impact_location(candidate: RuntimeDriftCandidate) -> ImpactLocation:
    if candidate.source_location is None:
        return ImpactLocation(
            file_path="<runtime evidence>",
            line=1,
            confidence=ImpactConfidence.LOW,
            matched_text=candidate.endpoint,
        )
    return ImpactLocation(
        file_path=candidate.source_location.file_path,
        line=candidate.source_location.line,
        confidence=ImpactConfidence.HIGH,
        matched_text=candidate.endpoint,
    )


def _agent_proposal(
    repo_path: Path,
    candidate: RuntimeDriftCandidate,
    evidence: RuntimeEvidence,
    base: MigrationProposal,
    provider: AgentProvider,
    *,
    test_command: str | None,
    test_timeout: int,
) -> tuple[MigrationProposal, TestResult | None]:
    if candidate.source_location is None:
        return base, None
    source_path = resolve_source_location(repo_path, candidate.source_location)
    source = source_path.read_text(encoding="utf-8")
    line = source.splitlines()[candidate.source_location.line - 1]
    request = AgentMigrationRequest(
        endpoint=candidate.endpoint,
        method=candidate.method,
        change_type="runtime_contract_mismatch",
        change_explanation=candidate.reason,
        affected_source_file=candidate.source_location.file_path,
        affected_line=candidate.source_location.line,
        affected_function=candidate.source_location.function,
        http_call_expression=line,
        surrounding_source=_surrounding_source(source, candidate.source_location.line),
        deterministic_planner_reason=base.reason,
    )
    response = provider.plan_migration(request)
    return validate_agent_response(
        repo_path,
        base,
        request,
        response,
        provider.provider_name,
        provider.model_name,
        run_tests=test_command is not None,
        test_command=test_command,
        test_timeout=test_timeout,
    )


def _surrounding_source(source: str, line: int) -> str:
    lines = source.splitlines()
    start = max(0, line - 6)
    end = min(len(lines), line + 5)
    return "\n".join(lines[start:end])
