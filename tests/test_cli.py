from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from wiremend.cli import app


def test_json_cli_output() -> None:
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "scan",
            "--old-spec",
            "examples/stripe_old.yaml",
            "--new-spec",
            "examples/stripe_new.yaml",
            "--repo",
            "examples/sample_app",
            "--format",
            "json",
        ],
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["summary"]["breaking_changes"] == 2
    assert payload["summary"]["impacted_files"] == 2


def test_cli_exit_code_zero_when_no_breaking_changes() -> None:
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "scan",
            "--old-spec",
            "examples/stripe_old.yaml",
            "--new-spec",
            "examples/stripe_old.yaml",
            "--repo",
            "examples/sample_app",
        ],
    )

    assert result.exit_code == 0


def test_cli_exit_code_two_for_input_error() -> None:
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "scan",
            "--old-spec",
            "missing.yaml",
            "--new-spec",
            "examples/stripe_new.yaml",
            "--repo",
            "examples/sample_app",
        ],
    )

    assert result.exit_code == 2


def test_cli_help_lists_retry_pr() -> None:
    result = CliRunner().invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "retry-pr" in result.stdout


def test_no_stale_active_legacy_branding() -> None:
    ignored = {".git", ".venv", ".pytest_cache", ".mypy_cache", ".ruff_cache", "__pycache__"}
    old_name = "patch" + "pilot"
    old_title = "Patch" + "Pilot"
    old_env = "PATCH" + "PILOT"
    stale: list[str] = []
    for path in Path(".").rglob("*"):
        if not path.is_file() or any(part in ignored for part in path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if any(
            needle in text
            for needle in (old_name, old_title, old_env, f".{old_name}")
        ):
            stale.append(str(path))

    assert stale == []
