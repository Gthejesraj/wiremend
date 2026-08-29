from __future__ import annotations

import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from wiremend.impact.python_scanner import IGNORED_DIRS
from wiremend.migration.patcher import apply_safe_proposals
from wiremend.models import MigrationProposal, TestResult


@contextmanager
def temporary_repository_copy(repo_path: Path) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="wiremend-") as tmp_dir:
        workspace = Path(tmp_dir) / repo_path.name
        shutil.copytree(repo_path, workspace, ignore=shutil.ignore_patterns(*IGNORED_DIRS))
        yield workspace


def run_validation(
    repo_path: Path,
    proposals: tuple[MigrationProposal, ...],
    test_command: str,
    timeout_seconds: int,
) -> TestResult:
    with temporary_repository_copy(repo_path) as workspace:
        remapped = _remap_proposals(repo_path, workspace, proposals)
        apply_safe_proposals(workspace, remapped)
        return run_test_command(workspace, test_command, timeout_seconds)


def validate_proposals_in_workspace(
    repo_path: Path,
    proposals: tuple[MigrationProposal, ...],
    *,
    test_command: str | None = None,
    timeout_seconds: int = 120,
) -> TestResult:
    with temporary_repository_copy(repo_path) as workspace:
        remapped = _remap_proposals(repo_path, workspace, proposals)
        apply_safe_proposals(workspace, remapped)
        compile_result = run_test_command(
            workspace,
            f"{sys.executable} -m compileall -q .",
            timeout_seconds,
        )
        if not compile_result.passed or test_command is None:
            return compile_result
        return run_test_command(workspace, test_command, timeout_seconds)


def run_test_command(repo_path: Path, test_command: str, timeout_seconds: int) -> TestResult:
    command = shlex.split(test_command)
    if not command:
        msg = "Test command cannot be empty."
        raise ValueError(msg)

    start = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=repo_path,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except OSError as exc:
        msg = f"Could not run test command: {exc}"
        raise ValueError(msg) from exc
    except subprocess.TimeoutExpired as exc:
        duration = time.monotonic() - start
        return TestResult(
            command=test_command,
            return_code=None,
            stdout=_output_to_text(exc.stdout),
            stderr=_output_to_text(exc.stderr),
            duration_seconds=duration,
            timed_out=True,
        )

    duration = time.monotonic() - start
    return TestResult(
        command=test_command,
        return_code=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
        duration_seconds=duration,
    )


def _output_to_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _remap_proposals(
    original_repo: Path,
    workspace: Path,
    proposals: tuple[MigrationProposal, ...],
) -> tuple[MigrationProposal, ...]:
    remapped: list[MigrationProposal] = []
    for proposal in proposals:
        edits = []
        for edit in proposal.edits:
            relative = Path(edit.file_path).relative_to(original_repo)
            edits.append(edit.model_copy(update={"file_path": str(workspace / relative)}))
        remapped.append(proposal.model_copy(update={"edits": tuple(edits)}))
    return tuple(remapped)
