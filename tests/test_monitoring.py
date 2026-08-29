from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from wiremend.agent.models import AgentMigrationRequest, AgentMigrationResponse
from wiremend.cli import app, run_init
from wiremend.github.models import PullRequestRequest, PullRequestResult
from wiremend.models import PublicationStatus
from wiremend.monitoring.config import WireMendConfig, load_config
from wiremend.monitoring.fetcher import validate_fetch_url
from wiremend.monitoring.fingerprint import canonical_spec_hash, change_fingerprint
from wiremend.monitoring.models import FetchedSpec, WatchApiResult, WatchResult, WatchStatus
from wiremend.monitoring.snapshot import read_snapshot, write_snapshot
from wiremend.monitoring.watcher import watch_config
from wiremend.reporting.watch import render_watch_json


class FakeFetcher:
    def __init__(self, specs: dict[str, str]) -> None:
        self.specs = specs
        self.urls: list[str] = []

    def fetch(self, url: str) -> FetchedSpec:
        self.urls.append(url)
        if url not in self.specs:
            raise ValueError(f"missing fake spec for {url}")
        return FetchedSpec(url=url, content=self.specs[url], content_type="application/yaml")


class FakeGitHubClient:
    def __init__(
        self,
        *,
        pull_requests: tuple[PullRequestResult, ...] = (),
        remote_branches: tuple[str, ...] = (),
        lookup_fail: bool = False,
    ) -> None:
        self.pull_requests = pull_requests
        self.remote_branches = set(remote_branches)
        self.lookup_fail = lookup_fail
        self.calls: list[PullRequestRequest] = []
        self.find_calls: list[tuple[str, str, str, str | None]] = []
        self.branch_calls: list[tuple[str, str, str]] = []

    def create_pull_request(self, request: PullRequestRequest) -> PullRequestResult:
        self.calls.append(request)
        return PullRequestResult(
            number=7,
            url=f"https://github.com/{request.owner}/{request.repo}/pull/7",
            title=request.title,
            draft=request.draft,
        )

    def find_pull_requests(
        self,
        owner: str,
        repo: str,
        head_branch: str,
        state: str | None = None,
    ) -> list[PullRequestResult]:
        self.find_calls.append((owner, repo, head_branch, state))
        if self.lookup_fail:
            raise ValueError("simulated GitHub timeout")
        return [
            pr
            for pr in self.pull_requests
            if pr.head in {None, head_branch} and (state in {None, "all"} or pr.state == state)
        ]

    def remote_branch_exists(self, owner: str, repo: str, branch: str) -> bool:
        self.branch_calls.append((owner, repo, branch))
        if self.lookup_fail:
            raise ValueError("simulated GitHub timeout")
        return branch in self.remote_branches


def test_config_rejects_unknown_fields(tmp_path: Path) -> None:
    config_path = tmp_path / "wiremend.yaml"
    config_path.write_text(
        """
version: 1
unknown: true
apis:
  payments:
    spec_url: https://api.example.com/openapi.yaml
    snapshot: .wiremend/specs/payments.json
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Invalid WireMend config"):
        load_config(config_path)


def test_init_creates_config_specs_dir_and_workflow(tmp_path: Path) -> None:
    created = run_init(tmp_path, github_actions=True)

    assert created == (
        "wiremend.yaml",
        ".wiremend/specs/",
        ".github/workflows/wiremend-watch.yml",
    )
    assert (tmp_path / "wiremend.yaml").is_file()
    assert (tmp_path / ".wiremend" / "specs").is_dir()
    workflow = tmp_path / ".github" / "workflows" / "wiremend-watch.yml"
    assert "wiremend watch --config wiremend.yaml" in workflow.read_text(encoding="utf-8")


def test_init_refuses_to_overwrite_existing_config(tmp_path: Path) -> None:
    (tmp_path / "wiremend.yaml").write_text("version: 1\napis: {}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="already exists"):
        run_init(tmp_path)


@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.com/openapi.yaml",
        "file:///tmp/openapi.yaml",
        "https://localhost/openapi.yaml",
        "https://127.0.0.1/openapi.yaml",
        "https://10.0.0.5/openapi.yaml",
        "https://[::1]/openapi.yaml",
    ],
)
def test_fetch_url_validation_rejects_unsafe_targets(url: str) -> None:
    with pytest.raises(ValueError):
        validate_fetch_url(url)


def test_canonical_hash_ignores_json_formatting_and_object_order() -> None:
    left = '{"openapi":"3.0.0","info":{"version":"1","title":"A"},"paths":{}}'
    right = '{\n  "paths": {}, "info": {"title": "A", "version": "1"}, "openapi": "3.0.0"\n}'

    assert canonical_spec_hash(left) == canonical_spec_hash(right)


def test_change_fingerprint_is_stable_and_short() -> None:
    assert change_fingerprint("payments", "old", "new") == change_fingerprint(
        "payments", "old", "new"
    )
    assert len(change_fingerprint("payments", "old", "new")) == 8


def test_watch_first_run_creates_canonical_baseline(tmp_path: Path) -> None:
    repo = _repo(tmp_path, init_git=False)
    config = _config(_api_config(_snapshot(), pull_request=False))

    result = watch_config(repo, config, fetcher=FakeFetcher({_url(): _old_spec()}))

    api = result.apis[0]
    assert api.status is WatchStatus.BASELINE_CREATED
    assert read_snapshot(repo, _snapshot()).startswith("{\n")
    assert canonical_spec_hash(read_snapshot(repo, _snapshot())) == canonical_spec_hash(_old_spec())


def test_watch_first_run_dry_run_does_not_write_baseline(tmp_path: Path) -> None:
    repo = _repo(tmp_path, init_git=False)
    config = _config(_api_config(_snapshot(), pull_request=False))

    result = watch_config(repo, config, dry_run=True, fetcher=FakeFetcher({_url(): _old_spec()}))

    assert result.apis[0].status is WatchStatus.BASELINE_CREATED
    assert not (repo / _snapshot()).exists()


def test_watch_reports_no_change(tmp_path: Path) -> None:
    repo = _repo(tmp_path, init_git=False)
    _write_snapshot(repo, _old_spec())
    config = _config(_api_config(_snapshot(), pull_request=False))

    result = watch_config(repo, config, fetcher=FakeFetcher({_url(): _old_spec()}))

    assert result.apis[0].status is WatchStatus.NO_CHANGE


def test_watch_updates_snapshot_for_non_breaking_change(tmp_path: Path) -> None:
    repo = _repo(tmp_path, init_git=False)
    _write_snapshot(repo, _old_spec())
    config = _config(_api_config(_snapshot(), pull_request=False))

    result = watch_config(repo, config, fetcher=FakeFetcher({_url(): _non_breaking_spec()}))

    assert result.apis[0].status is WatchStatus.NON_BREAKING_CHANGE
    assert canonical_spec_hash(read_snapshot(repo, _snapshot())) == canonical_spec_hash(
        _non_breaking_spec()
    )


def test_watch_breaking_change_plans_migration_without_pr(tmp_path: Path) -> None:
    repo = _repo(tmp_path, init_git=False)
    _write_snapshot(repo, _old_spec())
    config = _config(_api_config(_snapshot(), pull_request=False))

    result = watch_config(repo, config, fetcher=FakeFetcher({_url(): _breaking_spec()}))

    api = result.apis[0]
    assert api.status is WatchStatus.MIGRATION_PROPOSED
    assert api.breaking_changes == 1
    assert api.migration is not None
    assert api.migration.summary.safe_autofixes == 1


def test_watch_publishes_pr_with_snapshot_update(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write_snapshot(repo, _old_spec())
    _git(repo, "add", "--", ".wiremend/specs/payments.json")
    _git(repo, "commit", "-m", "add wiremend snapshot")
    client = FakeGitHubClient()
    config = _config(_api_config(_snapshot(), pull_request=True))

    result = watch_config(
        repo,
        config,
        fetcher=FakeFetcher({_url(): _breaking_spec()}),
        github_client=client,
    )

    api = result.apis[0]
    assert api.status is WatchStatus.PR_CREATED
    assert api.publication is not None
    assert api.publication.branch == f"wiremend/payments-{api.fingerprint}"
    assert api.publication.files == (".wiremend/specs/payments.json", "app.py")
    assert client.calls[0].head == api.publication.branch
    branch_snapshot = _git(
        repo,
        "show",
        f"{api.publication.branch}:.wiremend/specs/payments.json",
    )
    assert canonical_spec_hash(branch_snapshot) == canonical_spec_hash(_breaking_spec())
    assert canonical_spec_hash(read_snapshot(repo, _snapshot())) == canonical_spec_hash(_old_spec())


def test_watch_detects_existing_local_report_branch(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write_snapshot(repo, _old_spec())
    _git(repo, "add", "--", ".wiremend/specs/payments.json")
    _git(repo, "commit", "-m", "add wiremend snapshot")
    old_hash = canonical_spec_hash(_old_spec())
    new_hash = canonical_spec_hash(_breaking_spec())
    fingerprint = change_fingerprint("payments", old_hash, new_hash)
    _git(repo, "branch", f"wiremend/payments-{fingerprint}")
    config = _config(_api_config(_snapshot(), pull_request=True))

    result = watch_config(repo, config, fetcher=FakeFetcher({_url(): _breaking_spec()}))

    assert result.apis[0].status is WatchStatus.ALREADY_REPORTED
    assert result.apis[0].fingerprint == fingerprint


def test_watch_detects_existing_remote_open_pr_from_fresh_checkout(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write_snapshot(repo, _old_spec())
    _git(repo, "add", "--", ".wiremend/specs/payments.json")
    _git(repo, "commit", "-m", "add wiremend snapshot")
    fingerprint = _breaking_fingerprint()
    branch = f"wiremend/payments-{fingerprint}"
    client = FakeGitHubClient(
        pull_requests=(
            PullRequestResult(
                number=42,
                url="https://github.com/acme/widgets/pull/42",
                title="WireMend",
                draft=True,
                state="open",
                head=branch,
                base="main",
            ),
        )
    )
    config = _config(_api_config(_snapshot(), pull_request=True))

    result = watch_config(
        repo,
        config,
        fetcher=FakeFetcher({_url(): _breaking_spec()}),
        github_client=client,
    )

    api = result.apis[0]
    assert api.status is WatchStatus.ALREADY_REPORTED
    assert api.migration is None
    assert api.publication is not None
    assert api.publication.status is PublicationStatus.ALREADY_REPORTED
    assert client.calls == []


def test_watch_recovers_remote_branch_without_planning_or_agent(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write_snapshot(repo, _old_spec())
    _git(repo, "add", "--", ".wiremend/specs/payments.json")
    _git(repo, "commit", "-m", "add wiremend snapshot")
    fingerprint = _breaking_fingerprint()
    branch = f"wiremend/payments-{fingerprint}"
    client = FakeGitHubClient(remote_branches=(branch,))
    config = _config(_api_config(_snapshot(), pull_request=True, agent=True))

    result = watch_config(
        repo,
        config,
        fetcher=FakeFetcher({_url(): _breaking_spec()}),
        github_client=client,
        agent_provider=ExplodingProvider(),
    )

    api = result.apis[0]
    assert api.status is WatchStatus.PR_RECOVERED
    assert api.migration is None
    assert api.publication is not None
    assert api.publication.status is PublicationStatus.PR_RECOVERED
    assert client.calls[0].head == branch
    assert "currency" not in (repo / "app.py").read_text(encoding="utf-8")


def test_watch_closed_remote_pr_prevents_replacement(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write_snapshot(repo, _old_spec())
    _git(repo, "add", "--", ".wiremend/specs/payments.json")
    _git(repo, "commit", "-m", "add wiremend snapshot")
    fingerprint = _breaking_fingerprint()
    branch = f"wiremend/payments-{fingerprint}"
    client = FakeGitHubClient(
        pull_requests=(
            PullRequestResult(
                number=43,
                url="https://github.com/acme/widgets/pull/43",
                title="WireMend",
                draft=True,
                state="closed",
                head=branch,
            ),
        )
    )
    config = _config(_api_config(_snapshot(), pull_request=True))

    result = watch_config(
        repo,
        config,
        fetcher=FakeFetcher({_url(): _breaking_spec()}),
        github_client=client,
    )

    assert result.apis[0].status is WatchStatus.PREVIOUS_REPORT_CLOSED
    assert client.calls == []


def test_watch_merged_remote_pr_prevents_stale_checkout_duplicate(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write_snapshot(repo, _old_spec())
    _git(repo, "add", "--", ".wiremend/specs/payments.json")
    _git(repo, "commit", "-m", "add wiremend snapshot")
    fingerprint = _breaking_fingerprint()
    branch = f"wiremend/payments-{fingerprint}"
    client = FakeGitHubClient(
        pull_requests=(
            PullRequestResult(
                number=44,
                url="https://github.com/acme/widgets/pull/44",
                title="WireMend",
                draft=True,
                state="closed",
                head=branch,
                merged=True,
            ),
        )
    )
    config = _config(_api_config(_snapshot(), pull_request=True))

    result = watch_config(
        repo,
        config,
        fetcher=FakeFetcher({_url(): _breaking_spec()}),
        github_client=client,
    )

    assert result.apis[0].status is WatchStatus.PREVIOUS_REPORT_MERGED
    assert client.calls == []


def test_watch_remote_state_unknown_blocks_publication(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write_snapshot(repo, _old_spec())
    _git(repo, "add", "--", ".wiremend/specs/payments.json")
    _git(repo, "commit", "-m", "add wiremend snapshot")
    client = FakeGitHubClient(lookup_fail=True)
    config = _config(_api_config(_snapshot(), pull_request=True))

    result = watch_config(
        repo,
        config,
        fetcher=FakeFetcher({_url(): _breaking_spec()}),
        github_client=client,
    )

    assert result.apis[0].status is WatchStatus.REMOTE_STATE_UNKNOWN
    assert client.calls == []


def test_gitignore_protects_generated_runtime_logs_without_hiding_specs() -> None:
    gitignore = Path(".gitignore").read_text(encoding="utf-8")
    ignored_lines = set(gitignore.splitlines())

    assert ".wiremend/runtime/events.jsonl" in gitignore
    assert ".wiremend/runtime/*.jsonl" in gitignore
    assert ".wiremend/runtime/*.log" in gitignore
    assert ".wiremend/" not in ignored_lines
    assert ".wiremend/specs/" not in ignored_lines


def test_watch_json_output_contains_status_and_fingerprint(tmp_path: Path) -> None:
    repo = _repo(tmp_path, init_git=False)
    _write_snapshot(repo, _old_spec())
    config = _config(_api_config(_snapshot(), pull_request=False))

    result = watch_config(repo, config, fetcher=FakeFetcher({_url(): _breaking_spec()}))
    payload = json.loads(render_watch_json(result))

    assert payload["apis"][0]["status"] == "migration_proposed"
    assert payload["apis"][0]["fingerprint"] is not None


def test_watch_cli_json_uses_renderer(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = CliRunner()
    expected = WatchResult(
        apis=(
            WatchApiResult(
                name="payments",
                status=WatchStatus.NO_CHANGE,
                spec_url=_url(),
                snapshot=str(_snapshot()),
            ),
        )
    )

    def fake_run_watch(**_kwargs: object) -> WatchResult:
        return expected

    monkeypatch.setattr("wiremend.cli.run_watch", fake_run_watch)

    result = runner.invoke(app, ["watch", "--format", "json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout)["apis"][0]["status"] == "no_change"


def test_cli_help_lists_init_and_watch() -> None:
    result = CliRunner().invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "init" in result.stdout
    assert "watch" in result.stdout


def _config(api_config: dict[str, object]) -> WireMendConfig:
    return WireMendConfig.model_validate({"version": 1, "apis": {"payments": api_config}})


class ExplodingProvider:
    provider_name = "fake"
    model_name = "exploding"

    def plan_migration(self, request: AgentMigrationRequest) -> AgentMigrationResponse:
        del request
        raise AssertionError("agent planner must not run")


def _api_config(snapshot: Path, *, pull_request: bool, agent: bool = False) -> dict[str, object]:
    return {
        "spec_url": _url(),
        "snapshot": str(snapshot),
        "test_command": f"{sys.executable} -c \"print('ok')\"",
        "agent": {"enabled": agent},
        "pull_request": {"enabled": pull_request, "draft": True},
    }


def _breaking_fingerprint() -> str:
    return change_fingerprint(
        "payments",
        canonical_spec_hash(_old_spec()),
        canonical_spec_hash(_breaking_spec()),
    )


def _repo(tmp_path: Path, *, init_git: bool = True) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(_source(), encoding="utf-8")
    if init_git:
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.email", "wiremend@example.com")
        _git(repo, "config", "user.name", "WireMend Test")
        _git(repo, "add", "--", "app.py")
        _git(repo, "commit", "-m", "initial")
        bare = tmp_path / "remote.git"
        _git(tmp_path, "init", "--bare", str(bare))
        _git(repo, "remote", "add", "origin", "https://github.com/acme/widgets.git")
        _git(repo, "remote", "set-url", "--push", "origin", str(bare))
    return repo


def _write_snapshot(repo: Path, spec: str) -> None:
    write_snapshot(repo, _snapshot(), spec)


def _snapshot() -> Path:
    return Path(".wiremend/specs/payments.json")


def _url() -> str:
    return "https://api.example.com/openapi.yaml"


def _source() -> str:
    return (
        "import requests\n\n"
        "def create_payment(amount):\n"
        "    payload = {\n"
        "        \"amount\": amount,\n"
        "    }\n"
        "    return requests.post(\"https://api.example.com/v1/payments\", json=payload)\n"
    )


def _old_spec() -> str:
    return _spec(required=["amount"], include_refunds=False)


def _breaking_spec() -> str:
    return _spec(required=["amount", "currency"], include_refunds=False, currency_default=True)


def _non_breaking_spec() -> str:
    return _spec(required=["amount"], include_refunds=True)


def _spec(
    *,
    required: list[str],
    include_refunds: bool,
    currency_default: bool = False,
) -> str:
    currency: dict[str, object] = {"type": "string"}
    if currency_default:
        currency["default"] = "usd"
    paths: dict[str, object] = {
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
    }
    if include_refunds:
        paths["/v1/refunds"] = {
            "get": {
                "responses": {"200": {"description": "OK"}},
            }
        }
    return yaml.safe_dump(
        {
            "openapi": "3.0.0",
            "info": {"title": "Payment API", "version": "1.0.0"},
            "paths": paths,
        }
    )


def _git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()
