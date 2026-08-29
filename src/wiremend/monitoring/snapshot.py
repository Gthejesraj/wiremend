from __future__ import annotations

from pathlib import Path

from wiremend.models import SourceEdit
from wiremend.monitoring.fingerprint import canonical_spec_hash, pretty_canonical_json


def snapshot_exists(repo_path: Path, snapshot: Path) -> bool:
    return (repo_path / snapshot).exists()


def read_snapshot(repo_path: Path, snapshot: Path) -> str:
    path = repo_path / snapshot
    if not path.is_file():
        raise ValueError(f"Snapshot does not exist: {snapshot}")
    return path.read_text(encoding="utf-8")


def write_snapshot(repo_path: Path, snapshot: Path, spec_text: str) -> None:
    path = repo_path / snapshot
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(pretty_canonical_json(spec_text), encoding="utf-8")


def snapshot_hash(repo_path: Path, snapshot: Path) -> str:
    return canonical_spec_hash(read_snapshot(repo_path, snapshot))


def snapshot_update_edit(repo_path: Path, snapshot: Path, new_spec_text: str) -> SourceEdit:
    path = repo_path / snapshot
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    return SourceEdit(
        file_path=str(path),
        start_offset=0,
        end_offset=len(original),
        original_text=original,
        replacement_text=pretty_canonical_json(new_spec_text),
    )
