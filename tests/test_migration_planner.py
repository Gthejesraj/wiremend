from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from wiremend.cli import run_migrate
from wiremend.migration.patcher import apply_edits_to_source
from wiremend.migration.python_analyzer import analyze_json_payload
from wiremend.models import (
    ApiChange,
    ChangeSeverity,
    ChangeType,
    HttpMethod,
    ImpactConfidence,
    ImpactLocation,
    MigrationResult,
    MigrationSafety,
)


def test_inline_dictionary_analysis(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        (
            "import requests\n"
            'requests.post("https://api.example.com/v1/payments", json={"amount": amount})\n'
        ),
    )
    change = _change()
    location = _location(line=2)

    analysis = analyze_json_payload(repo, change, location)

    assert analysis is not None
    assert "amount" in analysis.keys


def test_local_dictionary_resolution(tmp_path: Path) -> None:
    repo = _repo(tmp_path, _payload_source())
    change = _change()
    location = _location(line=7)

    analysis = analyze_json_payload(repo, change, location)

    assert analysis is not None
    assert analysis.keys == frozenset({"amount"})


def test_required_property_with_string_default(tmp_path: Path) -> None:
    result, _repo_path = _run_case(tmp_path, "currency", default="usd")

    assert result.summary.safe_autofixes == 1
    assert result.migrations[0].safety is MigrationSafety.SAFE_AUTOFIX
    patch = result.migrations[0].patch
    assert patch is not None
    assert '"currency": "usd"' in patch


def test_required_property_with_boolean_default(tmp_path: Path) -> None:
    result, _repo_path = _run_case(tmp_path, "capture", default=False)

    assert result.migrations[0].safety is MigrationSafety.SAFE_AUTOFIX
    patch = result.migrations[0].patch
    assert patch is not None
    assert '"capture": False' in patch


def test_required_property_with_numeric_default(tmp_path: Path) -> None:
    result, _repo_path = _run_case(tmp_path, "retries", default=3)

    assert result.migrations[0].safety is MigrationSafety.SAFE_AUTOFIX
    patch = result.migrations[0].patch
    assert patch is not None
    assert '"retries": 3' in patch


def test_single_value_enum(tmp_path: Path) -> None:
    result, _repo_path = _run_case(tmp_path, "environment", enum=["production"])

    assert result.migrations[0].safety is MigrationSafety.SAFE_AUTOFIX
    patch = result.migrations[0].patch
    assert patch is not None
    assert '"environment": "production"' in patch


def test_missing_default_needs_review(tmp_path: Path) -> None:
    result, _repo_path = _run_case(tmp_path, "customer_id")

    assert result.summary.needs_review == 1
    assert result.migrations[0].safety is MigrationSafety.NEEDS_REVIEW
    assert result.migrations[0].patch is None


def test_complex_payload_expression_unsupported(tmp_path: Path) -> None:
    result, _repo_path = _run_case(
        tmp_path,
        "currency",
        default="usd",
        source=(
            "import requests\n"
            'requests.post("https://api.example.com/v1/payments", json=build_payload(order))\n'
        ),
    )

    assert result.summary.unsupported == 1
    assert result.migrations[0].safety is MigrationSafety.UNSUPPORTED


def test_property_already_supplied_no_edit(tmp_path: Path) -> None:
    result, _repo_path = _run_case(
        tmp_path,
        "currency",
        default="usd",
        source=_payload_source(extra_line='    "currency": currency,\n'),
    )

    assert result.summary.already_compatible == 1
    assert result.migrations[0].edits == ()


def test_removed_request_property(tmp_path: Path) -> None:
    repo = _repo(tmp_path, _payload_source(extra_line='    "legacy_token": token,\n'))
    old_spec = _write_spec(tmp_path, "old.yaml", _spec(required=["amount"], extra="legacy_token"))
    new_spec = _write_spec(tmp_path, "new.yaml", _spec(required=["amount"]))

    result = run_migrate(old_spec, new_spec, repo)

    assert result.summary.safe_autofixes == 1
    patch = result.migrations[0].patch
    assert patch is not None
    assert '-    "legacy_token": token,' in patch


def test_minimal_source_edit_generation(tmp_path: Path) -> None:
    result, repo = _run_case(tmp_path, "currency", default="usd")
    source = (repo / "app.py").read_text(encoding="utf-8")

    proposed = apply_edits_to_source(source, result.migrations[0].edits)

    assert proposed.count('"currency": "usd"') == 1
    assert "requests.post" in proposed


def test_comments_preserved(tmp_path: Path) -> None:
    result, repo = _run_case(
        tmp_path, "currency", default="usd", source=_payload_source(comment=True)
    )
    source = (repo / "app.py").read_text(encoding="utf-8")

    proposed = apply_edits_to_source(source, result.migrations[0].edits)

    assert "# keep this comment" in proposed


def test_proposed_unified_diff(tmp_path: Path) -> None:
    result, _repo_path = _run_case(tmp_path, "currency", default="usd")

    patch = result.migrations[0].patch
    assert patch is not None
    assert patch.startswith("--- a/app.py\n+++ b/app.py\n")
    assert '+        "currency": "usd",' in patch


def test_dry_run_does_not_modify_repository(tmp_path: Path) -> None:
    result, repo = _run_case(tmp_path, "currency", default="usd")
    before = (repo / "app.py").read_text(encoding="utf-8")

    assert result.summary.safe_autofixes == 1
    assert (repo / "app.py").read_text(encoding="utf-8") == before


def test_apply_modifies_correct_file(tmp_path: Path) -> None:
    repo = _repo(tmp_path, _payload_source())
    old_spec = _write_spec(tmp_path, "old.yaml", _spec(required=["amount"], extra="currency"))
    new_spec = _write_spec(
        tmp_path,
        "new.yaml",
        _spec(
            required=["amount", "currency"],
            extra="currency",
            default="usd",
            include_default=True,
        ),
    )

    run_migrate(old_spec, new_spec, repo, apply_changes=True)

    assert '"currency": "usd",' in (repo / "app.py").read_text(encoding="utf-8")


def test_failed_migration_does_not_partially_modify_repository(tmp_path: Path) -> None:
    source = _payload_source() + (
        '\nrequests.post("https://api.example.com/v1/payments", json=build_payload(order))\n'
    )
    repo = _repo(tmp_path, source)
    old_spec = _write_spec(tmp_path, "old.yaml", _spec(required=["amount"], extra="currency"))
    new_spec = _write_spec(
        tmp_path,
        "new.yaml",
        _spec(
            required=["amount", "currency"],
            extra="currency",
            default="usd",
            include_default=True,
        ),
    )
    before = (repo / "app.py").read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="Cannot apply migrations"):
        run_migrate(old_spec, new_spec, repo, apply_changes=True)

    assert (repo / "app.py").read_text(encoding="utf-8") == before


def _run_case(
    tmp_path: Path,
    property_name: str,
    *,
    default: object = None,
    enum: list[object] | None = None,
    source: str | None = None,
) -> tuple[MigrationResult, Path]:
    repo = _repo(tmp_path, source or _payload_source())
    old_spec = _write_spec(tmp_path, "old.yaml", _spec(required=["amount"], extra=property_name))
    new_spec = _write_spec(
        tmp_path,
        "new.yaml",
        _spec(
            required=["amount", property_name],
            extra=property_name,
            default=default,
            enum=enum,
            include_default=default is not None,
        ),
    )
    return run_migrate(old_spec, new_spec, repo), repo


def _payload_source(*, extra_line: str = "", comment: bool = False) -> str:
    comment_line = "    # keep this comment\n" if comment else ""
    return (
        "import requests\n\n"
        "def create_payment(amount):\n"
        "    payload = {\n"
        f"{comment_line}"
        "        \"amount\": amount,\n"
        f"{extra_line}"
        "    }\n"
        "    return requests.post(\"https://api.example.com/v1/payments\", json=payload)\n"
    )


def _repo(tmp_path: Path, source: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "app.py").write_text(source, encoding="utf-8")
    return repo


def _write_spec(tmp_path: Path, name: str, spec: dict[str, object]) -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(spec), encoding="utf-8")
    return path


def _spec(
    *,
    required: list[str],
    extra: str | None = None,
    default: object = None,
    enum: list[object] | None = None,
    include_default: bool = False,
) -> dict[str, object]:
    properties: dict[str, object] = {"amount": {"type": "integer"}}
    if extra is not None:
        extra_schema: dict[str, object] = {"type": "string"}
        if include_default:
            extra_schema["default"] = default
        if enum is not None:
            extra_schema["enum"] = enum
        properties[extra] = extra_schema
    return {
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
                                    "properties": properties,
                                }
                            }
                        }
                    },
                    "responses": {"200": {"description": "OK"}},
                }
            }
        },
    }


def _change() -> ApiChange:
    return ApiChange(
        change_type=ChangeType.REQUEST_PROPERTY_ADDED,
        severity=ChangeSeverity.BREAKING,
        path="/v1/payments",
        method=HttpMethod.POST,
        location="currency",
        explanation="Required request property added: currency",
    )


def _location(line: int) -> ImpactLocation:
    return ImpactLocation(
        file_path="app.py",
        line=line,
        confidence=ImpactConfidence.HIGH,
        matched_text="https://api.example.com/v1/payments",
    )
