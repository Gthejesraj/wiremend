from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from wiremend.agent.context import resolve_repo_file
from wiremend.agent.models import (
    AgentMigrationRequest,
    AgentMigrationResponse,
    AgentSourceEdit,
)
from wiremend.agent.prompt import parse_agent_response
from wiremend.cli import app, run_migrate
from wiremend.models import MigrationResult, MigrationSafety


class FakeProvider:
    def __init__(self, response: AgentMigrationResponse | None = None) -> None:
        self.calls = 0
        self.requests: list[AgentMigrationRequest] = []
        self.response = response

    @property
    def provider_name(self) -> str:
        return "fake"

    @property
    def model_name(self) -> str:
        return "fake-model"

    def plan_migration(self, request: AgentMigrationRequest) -> AgentMigrationResponse:
        self.calls += 1
        self.requests.append(request)
        if self.response is not None:
            return self.response
        if "currency" in request.in_scope_names:
            return _agent_response(
                expected='"amount": amount,',
                replacement='"amount": amount,\n        "currency": currency,',
            )
        return AgentMigrationResponse(
            can_migrate=False,
            explanation="No reliable currency source is available in the supplied context.",
            assumptions=(),
            confidence=0.95,
            edits=(),
            requires_human_input=True,
        )


class InvalidProvider:
    @property
    def provider_name(self) -> str:
        return "fake"

    @property
    def model_name(self) -> str:
        return "bad-model"

    def plan_migration(self, request: AgentMigrationRequest) -> AgentMigrationResponse:
        del request
        raise ValueError("Invalid structured response")


def test_deterministic_safe_autofix_does_not_call_agent(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, default="usd")
    provider = FakeProvider()

    result = run_migrate(old_spec, new_spec, repo, agent_enabled=True, agent_provider=provider)

    assert provider.calls == 0
    assert result.summary.safe_autofixes == 1


def test_needs_review_calls_agent_when_enabled(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())
    provider = FakeProvider()

    result = run_migrate(old_spec, new_spec, repo, agent_enabled=True, agent_provider=provider)

    assert provider.calls == 1
    assert result.summary.agent_validated == 1


def test_needs_review_does_not_call_agent_without_flag(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())

    result = run_migrate(old_spec, new_spec, repo)

    assert result.summary.needs_review == 1


def test_function_parameter_reused_for_required_api_property(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())
    provider = FakeProvider()

    result = run_migrate(old_spec, new_spec, repo, agent_enabled=True, agent_provider=provider)

    assert "currency" in provider.requests[0].in_scope_names
    patch = result.migrations[0].patch
    assert patch is not None
    assert '"currency": currency' in patch


def test_structured_agent_response_parsing() -> None:
    parsed = parse_agent_response(
        json.dumps(
            {
                "can_migrate": False,
                "explanation": "No safe value.",
                "assumptions": [],
                "confidence": 0.7,
                "edits": [],
            }
        )
    )

    assert not parsed.can_migrate


def test_model_says_can_migrate_false(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    provider = FakeProvider()

    result = run_migrate(old_spec, new_spec, repo, agent_enabled=True, agent_provider=provider)

    assert result.summary.needs_human_review == 1
    assert result.migrations[0].safety is MigrationSafety.NEEDS_HUMAN_REVIEW


def test_invalid_structured_response_rejected(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    result = run_migrate(
        old_spec,
        new_spec,
        repo,
        agent_enabled=True,
        agent_provider=InvalidProvider(),
    )

    assert result.summary.agent_rejected == 1


def test_edit_outside_repo_rejected(tmp_path: Path) -> None:
    result = _agent_case_with_response(
        tmp_path,
        _agent_response(file="/tmp/outside.py", expected='"amount": amount,', replacement="x"),
    )

    assert result.migrations[0].safety is MigrationSafety.AGENT_REJECTED


def test_parent_traversal_rejected(tmp_path: Path) -> None:
    result = _agent_case_with_response(
        tmp_path,
        _agent_response(file="../outside.py", expected='"amount": amount,', replacement="x"),
    )

    assert result.migrations[0].safety is MigrationSafety.AGENT_REJECTED


def test_symlink_escape_rejected(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("secret = True\n", encoding="utf-8")
    (repo / "link.py").symlink_to(outside)

    with pytest.raises(ValueError, match="symlink"):
        resolve_repo_file(repo, "link.py")


def test_secret_files_excluded_from_context(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".env").write_text("OPENAI_API_KEY=x\n", encoding="utf-8")

    with pytest.raises(ValueError, match="secret-like"):
        resolve_repo_file(repo, ".env")


def test_ambiguous_edit_anchor_rejected(tmp_path: Path) -> None:
    source = _source_with_currency_param(extra='    other = \'"amount": amount,\'\n')
    result = _agent_case_with_response(
        tmp_path,
        _agent_response(
            expected='"amount": amount,',
            replacement='"amount": amount,\n        "currency": currency,',
        ),
        source=source,
    )

    assert result.migrations[0].safety is MigrationSafety.AGENT_REJECTED


def test_exact_source_replacement_succeeds(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())

    result = run_migrate(
        old_spec, new_spec, repo, agent_enabled=True, agent_provider=FakeProvider()
    )

    assert result.migrations[0].safety is MigrationSafety.AGENT_VALIDATED
    patch = result.migrations[0].patch
    assert patch is not None
    assert '+        "currency": currency,' in patch


def test_syntax_breaking_replacement_rejected(tmp_path: Path) -> None:
    result = _agent_case_with_response(
        tmp_path,
        _agent_response(expected='"amount": amount,', replacement='"amount": amount,\n        !!!'),
    )

    assert result.migrations[0].safety is MigrationSafety.AGENT_REJECTED


def test_temporary_workspace_remains_isolated(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())
    before = (repo / "app.py").read_text(encoding="utf-8")

    run_migrate(old_spec, new_spec, repo, agent_enabled=True, agent_provider=FakeProvider())

    assert (repo / "app.py").read_text(encoding="utf-8") == before


def test_tests_passing_agent_validated(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())

    result = run_migrate(
        old_spec,
        new_spec,
        repo,
        agent_enabled=True,
        agent_provider=FakeProvider(),
        run_tests=True,
        test_command=f"{sys.executable} -c \"print('pass')\"",
    )

    assert result.migrations[0].safety is MigrationSafety.AGENT_VALIDATED
    assert result.validation is not None and result.validation.passed


def test_tests_failing_agent_rejected(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())

    result = run_migrate(
        old_spec,
        new_spec,
        repo,
        agent_enabled=True,
        agent_provider=FakeProvider(),
        run_tests=True,
        test_command=f"{sys.executable} -c \"raise SystemExit(3)\"",
    )

    assert result.migrations[0].safety is MigrationSafety.AGENT_REJECTED
    assert result.validation is not None and not result.validation.passed


def test_original_untouched_after_agent_dry_run(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())
    before = (repo / "app.py").read_text(encoding="utf-8")

    run_migrate(old_spec, new_spec, repo, agent_enabled=True, agent_provider=FakeProvider())

    assert (repo / "app.py").read_text(encoding="utf-8") == before


def test_original_untouched_after_failed_agent_tests(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())
    before = (repo / "app.py").read_text(encoding="utf-8")

    run_migrate(
        old_spec,
        new_spec,
        repo,
        agent_enabled=True,
        agent_provider=FakeProvider(),
        run_tests=True,
        test_command=f"{sys.executable} -c \"raise SystemExit(3)\"",
    )

    assert (repo / "app.py").read_text(encoding="utf-8") == before


def test_apply_without_approve_agent_refuses_patch(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())
    before = (repo / "app.py").read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="--approve-agent"):
        run_migrate(
            old_spec,
            new_spec,
            repo,
            agent_enabled=True,
            agent_provider=FakeProvider(),
            apply_changes=True,
        )

    assert (repo / "app.py").read_text(encoding="utf-8") == before


def test_apply_with_approve_agent_applies_validated_patch(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())

    run_migrate(
        old_spec,
        new_spec,
        repo,
        agent_enabled=True,
        agent_provider=FakeProvider(),
        apply_changes=True,
        approve_agent=True,
    )

    assert '"currency": currency,' in (repo / "app.py").read_text(encoding="utf-8")


def test_failed_validation_cannot_be_force_applied(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())
    before = (repo / "app.py").read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="Cannot apply migrations"):
        run_migrate(
            old_spec,
            new_spec,
            repo,
            agent_enabled=True,
            agent_provider=FakeProvider(
                _agent_response(expected='"amount": amount,', replacement='"amount": amount,\n!!!')
            ),
            apply_changes=True,
            approve_agent=True,
        )

    assert (repo / "app.py").read_text(encoding="utf-8") == before


def test_agent_migration_limit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "one.py").write_text(_source_with_currency_param(), encoding="utf-8")
    (repo / "two.py").write_text(_source_with_currency_param(), encoding="utf-8")
    old_spec = _write_spec(tmp_path / "old.yaml", required=["amount"])
    new_spec = _write_spec(tmp_path / "new.yaml", required=["amount", "currency"])
    provider = FakeProvider()

    result = run_migrate(
        old_spec,
        new_spec,
        repo,
        agent_enabled=True,
        agent_provider=provider,
        max_agent_migrations=1,
    )

    assert provider.calls == 1
    assert any("Agent limit is 1" in proposal.reason for proposal in result.migrations)


def test_json_provenance(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())
    result = run_migrate(
        old_spec, new_spec, repo, agent_enabled=True, agent_provider=FakeProvider()
    )

    migration = json.loads(result.model_dump_json())["migrations"][0]

    assert migration["planner"] == "agent"
    assert migration["provider"] == "fake"
    assert migration["model"] == "fake-model"
    assert migration["agent_confidence"] == 0.9


def test_missing_provider_configuration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    repo, old_spec, new_spec = _case(tmp_path)

    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        run_migrate(old_spec, new_spec, repo, agent_enabled=True)


def test_fake_provider_proves_no_network_required(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_source_with_currency_param())
    provider = FakeProvider()

    run_migrate(old_spec, new_spec, repo, agent_enabled=True, agent_provider=provider)

    assert provider.calls == 1


def test_cli_help_documents_agent_options() -> None:
    result = CliRunner().invoke(app, ["migrate", "--help"])

    assert "--agent" in result.stdout
    assert "--provider" in result.stdout
    assert "--model" in result.stdout
    assert "--max-agent-migrations" in result.stdout
    assert "--approve-agent" in result.stdout


def _agent_case_with_response(
    tmp_path: Path,
    response: AgentMigrationResponse,
    *,
    source: str | None = None,
) -> MigrationResult:
    repo, old_spec, new_spec = _case(tmp_path, source=source or _source_with_currency_param())
    return run_migrate(
        old_spec,
        new_spec,
        repo,
        agent_enabled=True,
        agent_provider=FakeProvider(response),
    )


def _agent_response(
    *,
    expected: str,
    replacement: str,
    file: str = "app.py",
) -> AgentMigrationResponse:
    return AgentMigrationResponse(
        can_migrate=True,
        explanation="Existing function parameter matches newly required API field.",
        assumptions=("currency argument maps to currency request field",),
        confidence=0.9,
        edits=(
            AgentSourceEdit(
                file=file,
                expected_original=expected,
                replacement=replacement,
            ),
        ),
    )


def _case(
    tmp_path: Path,
    *,
    source: str | None = None,
    default: str | None = None,
) -> tuple[Path, Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(source or _source_without_currency_source(), encoding="utf-8")
    old_spec = _write_spec(tmp_path / "old.yaml", required=["amount"])
    new_spec = _write_spec(
        tmp_path / "new.yaml",
        required=["amount", "currency"],
        default=default,
    )
    return repo, old_spec, new_spec


def _source_without_currency_source() -> str:
    return (
        "import requests\n\n"
        "def create_payment(amount):\n"
        "    payload = {\n"
        "        \"amount\": amount,\n"
        "    }\n"
        "    return requests.post(\"https://api.example.com/v1/payments\", json=payload)\n"
    )


def _source_with_currency_param(*, extra: str = "") -> str:
    return (
        "import requests\n\n"
        "def create_payment(amount, currency):\n"
        f"{extra}"
        "    payload = {\n"
        "        \"amount\": amount,\n"
        "    }\n"
        "    return requests.post(\"https://api.example.com/v1/payments\", json=payload)\n"
    )


def _write_spec(path: Path, *, required: list[str], default: str | None = None) -> Path:
    currency: dict[str, object] = {"type": "string"}
    if default is not None:
        currency["default"] = default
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
