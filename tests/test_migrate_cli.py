from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml
from typer.testing import CliRunner

from wiremend.cli import app, run_migrate


def test_temporary_test_workspace_does_not_modify_source_repo(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    before = (repo / "app.py").read_text(encoding="utf-8")

    result = run_migrate(
        old_spec,
        new_spec,
        repo,
        run_tests=True,
        test_command=f"{sys.executable} -c \"print('ok')\"",
    )

    assert result.validation is not None
    assert result.validation.passed
    assert (repo / "app.py").read_text(encoding="utf-8") == before


def test_passing_test_command(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    result = run_migrate(
        old_spec,
        new_spec,
        repo,
        run_tests=True,
        test_command=f"{sys.executable} -c \"print('pass')\"",
    )

    assert result.validation is not None
    assert result.validation.passed
    assert "pass" in result.validation.stdout


def test_failing_test_command(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    result = run_migrate(
        old_spec,
        new_spec,
        repo,
        run_tests=True,
        test_command=f"{sys.executable} -c \"raise SystemExit(7)\"",
    )

    assert result.validation is not None
    assert not result.validation.passed
    assert result.validation.return_code == 7


def test_test_timeout(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    result = run_migrate(
        old_spec,
        new_spec,
        repo,
        run_tests=True,
        test_command=f"{sys.executable} -c \"import time; time.sleep(2)\"",
        test_timeout=1,
    )

    assert result.validation is not None
    assert result.validation.timed_out


def test_missing_test_command_returns_input_error(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "migrate",
            "--old-spec",
            str(old_spec),
            "--new-spec",
            str(new_spec),
            "--repo",
            str(repo),
            "--test",
            "--test-command",
            "definitely-not-a-real-command",
        ],
    )

    assert result.exit_code == 2


def test_json_migration_output(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "migrate",
            "--old-spec",
            str(old_spec),
            "--new-spec",
            str(new_spec),
            "--repo",
            str(repo),
            "--format",
            "json",
        ],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["summary"]["safe_autofixes"] == 1


def test_migrate_exit_codes(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, include_default=False)
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "migrate",
            "--old-spec",
            str(old_spec),
            "--new-spec",
            str(new_spec),
            "--repo",
            str(repo),
        ],
    )

    assert result.exit_code == 1


def _case(tmp_path: Path, *, include_default: bool = True) -> tuple[Path, Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(
        (
            "import requests\n\n"
            "def create_payment(amount):\n"
            "    payload = {\n"
            "        \"amount\": amount,\n"
            "    }\n"
            "    return requests.post(\"https://api.example.com/v1/payments\", json=payload)\n"
        ),
        encoding="utf-8",
    )
    old_spec = _write_spec(tmp_path / "old.yaml", required=["amount"])
    new_spec = _write_spec(
        tmp_path / "new.yaml",
        required=["amount", "currency"],
        include_default=include_default,
    )
    return repo, old_spec, new_spec


def _write_spec(path: Path, *, required: list[str], include_default: bool = False) -> Path:
    currency: dict[str, object] = {"type": "string"}
    if include_default:
        currency["default"] = "usd"
    path.write_text(
        yaml.safe_dump(
            {
                "openapi": "3.0.0",
                "info": {"title": "Payment API", "version": "1.0.0"},
                "paths": {
                    "/v1/payments": {
                        "post": {
                            "requestBody": {
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "object",
                                            "required": required,
                                            "properties": {
                                                "amount": {"type": "integer"},
                                                "currency": currency,
                                            },
                                        }
                                    }
                                }
                            },
                            "responses": {"200": {"description": "OK"}},
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return path
