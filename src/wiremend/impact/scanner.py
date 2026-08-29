from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from wiremend.impact.python_scanner import scan_python_files
from wiremend.models import ApiChange, ChangeImpact, ImpactLocation


@dataclass(frozen=True)
class RepositoryImpactResult:
    changes: tuple[ChangeImpact, ...]
    scanned_python_files: int


def scan_repository(repo_path: Path, changes: tuple[ApiChange, ...]) -> RepositoryImpactResult:
    if not repo_path.exists():
        msg = f"Repository path does not exist: {repo_path}"
        raise ValueError(msg)
    if not repo_path.is_dir():
        msg = f"Repository path is not a directory: {repo_path}"
        raise ValueError(msg)

    scanned_files, calls = scan_python_files(repo_path)
    change_impacts: list[ChangeImpact] = []
    for change in changes:
        locations: list[ImpactLocation] = []
        if change.path:
            for call in calls:
                if call.matches(change.path, change.method):
                    locations.append(call.to_impact_location(repo_path))
        change_impacts.append(
            ChangeImpact(
                change=change,
                impacted_locations=tuple(_dedupe_locations(locations)),
            )
        )

    return RepositoryImpactResult(
        changes=tuple(change_impacts),
        scanned_python_files=scanned_files,
    )


def _dedupe_locations(locations: list[ImpactLocation]) -> list[ImpactLocation]:
    seen: set[tuple[str, int, str]] = set()
    deduped: list[ImpactLocation] = []
    for location in sorted(
        locations,
        key=lambda item: (item.file_path, item.line, item.confidence.value, item.matched_text),
    ):
        key = (location.file_path, location.line, location.matched_text)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(location)
    return deduped
