from __future__ import annotations

import ast
import sys
from pathlib import Path

from wiremend.agent.context import resolve_repo_file
from wiremend.agent.models import AgentMigrationRequest, AgentMigrationResponse
from wiremend.migration.patcher import apply_edits_to_source, build_unified_diff
from wiremend.migration.workspace import run_test_command, temporary_repository_copy
from wiremend.models import (
    ImpactConfidence,
    MigrationProposal,
    MigrationSafety,
    SourceEdit,
    TestResult,
)


def validate_agent_response(
    repo_path: Path,
    base_proposal: MigrationProposal,
    request: AgentMigrationRequest,
    response: AgentMigrationResponse,
    provider: str,
    model: str,
    *,
    run_tests: bool = False,
    test_command: str | None = None,
    test_timeout: int = 120,
) -> tuple[MigrationProposal, TestResult | None]:
    repo_path = repo_path.resolve()
    if not response.can_migrate or response.requires_human_input:
        return (
            base_proposal.model_copy(
                update={
                    "safety": MigrationSafety.NEEDS_HUMAN_REVIEW,
                    "reason": response.explanation,
                    "planner": "agent",
                    "provider": provider,
                    "model": model,
                    "agent_confidence": response.confidence,
                }
            ),
            None,
        )

    try:
        edits = _validated_edits(repo_path, request, response)
        if not edits:
            raise ValueError("Agent response did not include any source edits.")
        proposal = _validated_workspace_proposal(
            repo_path,
            base_proposal,
            edits,
            response,
            provider,
            model,
            run_tests=run_tests,
            test_command=test_command,
            test_timeout=test_timeout,
        )
        return proposal
    except ValueError as exc:
        return (
            base_proposal.model_copy(
                update={
                    "safety": MigrationSafety.AGENT_REJECTED,
                    "reason": str(exc),
                    "planner": "agent",
                    "provider": provider,
                    "model": model,
                    "agent_confidence": response.confidence,
                }
            ),
            None,
        )


def _validated_edits(
    repo_path: Path,
    request: AgentMigrationRequest,
    response: AgentMigrationResponse,
) -> tuple[SourceEdit, ...]:
    edits: list[SourceEdit] = []
    for edit in response.edits:
        if not edit.replacement and not edit.allow_deletion:
            msg = "Agent replacement was empty without allow_deletion=true."
            raise ValueError(msg)
        if edit.file != request.affected_source_file:
            msg = f"Agent edit targets unrelated file: {edit.file}"
            raise ValueError(msg)
        if not edit.file.endswith(".py"):
            msg = f"Agent edit targets unsupported file type: {edit.file}"
            raise ValueError(msg)

        file_path = resolve_repo_file(repo_path, edit.file)
        source = file_path.read_text(encoding="utf-8")
        count = source.count(edit.expected_original)
        if count == 0:
            msg = f"Agent edit anchor was not found in {edit.file}."
            raise ValueError(msg)
        if count > 1:
            msg = f"Agent edit anchor was ambiguous in {edit.file}."
            raise ValueError(msg)
        start = source.index(edit.expected_original)
        edits.append(
            SourceEdit(
                file_path=str(file_path),
                start_offset=start,
                end_offset=start + len(edit.expected_original),
                original_text=edit.expected_original,
                replacement_text=edit.replacement,
            )
        )
    return tuple(edits)


def _validated_workspace_proposal(
    repo_path: Path,
    base_proposal: MigrationProposal,
    edits: tuple[SourceEdit, ...],
    response: AgentMigrationResponse,
    provider: str,
    model: str,
    *,
    run_tests: bool,
    test_command: str | None,
    test_timeout: int,
) -> tuple[MigrationProposal, TestResult | None]:
    with temporary_repository_copy(repo_path) as workspace:
        remapped_edits = _remap_edits(repo_path, workspace, edits)
        _apply_workspace_edits(remapped_edits)
        _validate_python_syntax(remapped_edits)
        compile_result = run_test_command(
            workspace,
            f"{sys.executable} -m compileall -q .",
            test_timeout,
        )
        if not compile_result.passed:
            raise ValueError("Python compile validation failed.")

        test_result = None
        if run_tests:
            if test_command is None:
                raise ValueError("--test requires --test-command for agent validation.")
            test_result = run_test_command(workspace, test_command, test_timeout)
            if not test_result.passed:
                proposal = _agent_proposal(
                    repo_path,
                    base_proposal,
                    edits,
                    response,
                    provider,
                    model,
                    safety=MigrationSafety.AGENT_REJECTED,
                    reason="Test validation failed.",
                    tests_ran=True,
                )
                return proposal, test_result

        proposal = _agent_proposal(
            repo_path,
            base_proposal,
            edits,
            response,
            provider,
            model,
            safety=MigrationSafety.AGENT_VALIDATED,
            reason=response.explanation,
            tests_ran=run_tests,
        )
        return proposal, test_result


def _agent_proposal(
    repo_path: Path,
    base_proposal: MigrationProposal,
    edits: tuple[SourceEdit, ...],
    response: AgentMigrationResponse,
    provider: str,
    model: str,
    *,
    safety: MigrationSafety,
    reason: str,
    tests_ran: bool,
) -> MigrationProposal:
    file_path = Path(edits[0].file_path)
    root = repo_path.resolve()
    source = file_path.read_text(encoding="utf-8")
    proposed = apply_edits_to_source(source, edits)
    files_changed = tuple(
        sorted({str(Path(edit.file_path).relative_to(root)) for edit in edits})
    )
    return base_proposal.model_copy(
        update={
            "safety": safety,
            "reason": reason,
            "edits": edits,
            "original_code": source,
            "proposed_code": proposed,
            "patch": build_unified_diff(root, file_path, source, proposed),
            "confidence": ImpactConfidence.MEDIUM,
            "planner": "agent",
            "provider": provider,
            "model": model,
            "agent_confidence": response.confidence,
            "tests_ran": tests_ran,
            "files_changed": files_changed,
        }
    )


def _remap_edits(
    original_repo: Path,
    workspace: Path,
    edits: tuple[SourceEdit, ...],
) -> tuple[SourceEdit, ...]:
    remapped: list[SourceEdit] = []
    root = original_repo.resolve()
    for edit in edits:
        relative = Path(edit.file_path).relative_to(root)
        remapped.append(edit.model_copy(update={"file_path": str(workspace / relative)}))
    return tuple(remapped)


def _apply_workspace_edits(edits: tuple[SourceEdit, ...]) -> None:
    by_file: dict[Path, list[SourceEdit]] = {}
    for edit in edits:
        by_file.setdefault(Path(edit.file_path), []).append(edit)

    for file_path, file_edits in by_file.items():
        source = file_path.read_text(encoding="utf-8")
        proposed = apply_edits_to_source(source, tuple(file_edits))
        file_path.write_text(proposed, encoding="utf-8")


def _validate_python_syntax(edits: tuple[SourceEdit, ...]) -> None:
    for file_path in sorted({Path(edit.file_path) for edit in edits}):
        source = file_path.read_text(encoding="utf-8")
        try:
            ast.parse(source, filename=str(file_path))
        except SyntaxError as exc:
            msg = f"Agent edit produced invalid Python syntax in {file_path.name}: {exc}"
            raise ValueError(msg) from exc
