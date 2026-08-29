from __future__ import annotations

import json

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
