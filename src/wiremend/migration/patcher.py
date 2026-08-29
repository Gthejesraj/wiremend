from __future__ import annotations

import difflib
from pathlib import Path

from wiremend.models import MigrationProposal, MigrationSafety, SourceEdit


def build_unified_diff(repo_path: Path, file_path: Path, original: str, proposed: str) -> str:
    relative = file_path.relative_to(repo_path)
    return "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            proposed.splitlines(keepends=True),
            fromfile=f"a/{relative}",
            tofile=f"b/{relative}",
        )
    )


def apply_edit_to_source(source: str, edit: SourceEdit) -> str:
    actual = source[edit.start_offset : edit.end_offset]
    if actual != edit.original_text:
        msg = f"Source changed before edit could be applied: {edit.file_path}"
        raise ValueError(msg)
    return source[: edit.start_offset] + edit.replacement_text + source[edit.end_offset :]


def apply_edits_to_source(source: str, edits: tuple[SourceEdit, ...]) -> str:
    proposed = source
    for edit in sorted(edits, key=lambda item: item.start_offset, reverse=True):
        proposed = apply_edit_to_source(proposed, edit)
    return proposed


def apply_safe_proposals(repo_path: Path, proposals: tuple[MigrationProposal, ...]) -> None:
    unsafe = [
        proposal
        for proposal in proposals
        if proposal.safety
        not in {
            MigrationSafety.SAFE_AUTOFIX,
            MigrationSafety.RUNTIME_EVIDENCE_AUTOFIX,
            MigrationSafety.ALREADY_COMPATIBLE,
        }
    ]
    if unsafe:
        msg = "Cannot apply migrations while proposals require review or are unsupported."
        raise ValueError(msg)

    edits_by_file: dict[Path, list[SourceEdit]] = {}
    for proposal in proposals:
        if proposal.safety not in {
            MigrationSafety.SAFE_AUTOFIX,
            MigrationSafety.RUNTIME_EVIDENCE_AUTOFIX,
        }:
            continue
        for edit in proposal.edits:
            edits_by_file.setdefault(Path(edit.file_path), []).append(edit)

    proposed_contents: dict[Path, str] = {}
    for file_path, edits in edits_by_file.items():
        source = file_path.read_text(encoding="utf-8")
        proposed_contents[file_path] = apply_edits_to_source(source, tuple(edits))

    for file_path, proposed in proposed_contents.items():
        tmp_path = file_path.with_suffix(file_path.suffix + ".wiremend-tmp")
        tmp_path.write_text(proposed, encoding="utf-8")
        tmp_path.replace(file_path)


def apply_approved_migration_proposals(
    repo_path: Path,
    proposals: tuple[MigrationProposal, ...],
    *,
    approve_agent: bool,
) -> None:
    unsafe = [
        proposal
        for proposal in proposals
        if proposal.safety
        not in {
            MigrationSafety.SAFE_AUTOFIX,
            MigrationSafety.RUNTIME_EVIDENCE_AUTOFIX,
            MigrationSafety.ALREADY_COMPATIBLE,
            MigrationSafety.AGENT_VALIDATED,
        }
    ]
    if unsafe:
        msg = "Cannot apply migrations while proposals require review or were rejected."
        raise ValueError(msg)

    has_agent_edits = any(
        proposal.safety is MigrationSafety.AGENT_VALIDATED and proposal.edits
        for proposal in proposals
    )
    if has_agent_edits and not approve_agent:
        msg = (
            "Agent-generated migration is validated but was not applied. Re-run with "
            "--approve-agent to explicitly approve AI-generated edits."
        )
        raise ValueError(msg)

    edits_by_file: dict[Path, list[SourceEdit]] = {}
    for proposal in proposals:
        if proposal.safety not in {
            MigrationSafety.SAFE_AUTOFIX,
            MigrationSafety.RUNTIME_EVIDENCE_AUTOFIX,
            MigrationSafety.AGENT_VALIDATED,
        }:
            continue
        for edit in proposal.edits:
            edits_by_file.setdefault(Path(edit.file_path), []).append(edit)

    proposed_contents: dict[Path, str] = {}
    for file_path, edits in edits_by_file.items():
        source = file_path.read_text(encoding="utf-8")
        proposed_contents[file_path] = apply_edits_to_source(source, tuple(edits))

    for file_path, proposed in proposed_contents.items():
        tmp_path = file_path.with_suffix(file_path.suffix + ".wiremend-tmp")
        tmp_path.write_text(proposed, encoding="utf-8")
        tmp_path.replace(file_path)
