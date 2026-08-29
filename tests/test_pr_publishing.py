from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from wiremend.agent.models import AgentMigrationRequest, AgentMigrationResponse, AgentSourceEdit
from wiremend.cli import app, run_migrate, run_retry_pr
from wiremend.git.errors import GitError
from wiremend.git.repository import GitRepository, generate_branch_name, parse_github_remote
from wiremend.github.client import GitHubClient
from wiremend.github.models import PullRequestRequest, PullRequestResult
from wiremend.github.publisher import build_pr_body
from wiremend.models import MigrationResult, PublicationStatus


class FakeGitHubClient:
    def __init__(
        self,
        *,
        fail: bool = False,
        pull_requests: tuple[PullRequestResult, ...] = (),
        remote_branches: tuple[str, ...] = (),
        lookup_fail: bool = False,
    ) -> None:
        self.fail = fail
        self.pull_requests = pull_requests
        self.remote_branches = set(remote_branches)
        self.lookup_fail = lookup_fail
        self.calls: list[PullRequestRequest] = []
        self.find_calls: list[tuple[str, str, str, str | None]] = []
        self.branch_calls: list[tuple[str, str, str]] = []

    def create_pull_request(self, request: PullRequestRequest) -> PullRequestResult:
        self.calls.append(request)
        if self.fail:
            raise ValueError("simulated GitHub failure")
        return PullRequestResult(
            number=42,
            url=f"https://github.com/{request.owner}/{request.repo}/pull/42",
            title=request.title,
            draft=request.draft,
            state="open",
            head=request.head,
            base=request.base,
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


class FakeAgentProvider:
    provider_name = "fake"
    model_name = "fake-model"

    def plan_migration(self, request: AgentMigrationRequest) -> AgentMigrationResponse:
        assert "currency" in request.in_scope_names
        return AgentMigrationResponse(
            can_migrate=True,
            explanation="Existing currency argument matches the new request field.",
            assumptions=("currency parameter maps to API currency",),
            confidence=0.91,
            edits=(
                AgentSourceEdit(
                    file="app.py",
                    expected_original='"amount": amount,',
                    replacement='"amount": amount,\n        "currency": currency,',
                ),
            ),
        )


def test_non_git_repository_rejected_for_pr(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, init_git=False, remote=False)

    with pytest.raises(GitError, match="not a Git repository"):
        _publish(old_spec, new_spec, repo)


def test_no_remote_rejected(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, remote=False)

    with pytest.raises(GitError, match="No Git remote"):
        _publish(old_spec, new_spec, repo)


def test_https_github_remote_parsing() -> None:
    remote = parse_github_remote("https://github.com/acme/widgets.git")

    assert remote is not None
    assert remote.owner == "acme"
    assert remote.repo == "widgets"


def test_ssh_github_remote_parsing() -> None:
    remote = parse_github_remote("git@github.com:acme/widgets.git")

    assert remote is not None
    assert remote.owner == "acme"
    assert remote.repo == "widgets"


def test_non_github_remote_handled(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, remote=False)
    _git(repo, "remote", "add", "origin", "https://gitlab.com/acme/widgets.git")

    with pytest.raises(GitError, match="only for GitHub"):
        _publish(old_spec, new_spec, repo)


def test_branch_name_generation() -> None:
    assert (
        generate_branch_name("post", "/v1/payments", "currency")
        == "wiremend/post-v1/payments-currency"
    )


def test_branch_collision_handling(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    _git(repo, "branch", "wiremend/post-v1/payments-currency")

    result = _publish(old_spec, new_spec, repo, dry_run=True)

    assert result.publication is not None
    assert result.publication.branch.endswith("-2")


def test_explicit_branch_collision_rejected(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    _git(repo, "branch", "custom")

    with pytest.raises(GitError, match="Branch already exists"):
        _publish(old_spec, new_spec, repo, branch_name="custom")


def test_dirty_working_tree_safety(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    (repo / "notes.txt").write_text("do not stage me\n", encoding="utf-8")

    with pytest.raises(GitError, match="unrelated local changes"):
        _publish(old_spec, new_spec, repo)


def test_unrelated_file_is_never_staged(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    result = _publish(old_spec, new_spec, repo)

    assert result.publication is not None
    assert result.publication.files == ("app.py",)


def test_only_wiremend_owned_files_staged(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    _publish(old_spec, new_spec, repo)

    assert GitRepository(repo).status_porcelain() == []


def test_commit_creation(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    result = _publish(old_spec, new_spec, repo)

    assert result.publication is not None
    assert result.publication.commit is not None


def test_commit_message_generation(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    result = _publish(old_spec, new_spec, repo)

    assert result.publication is not None
    commit = _git(repo, "log", "-1", "--pretty=%s", result.publication.branch)
    assert commit == "fix(api): migrate POST /v1/payments"


def test_fake_push_success(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    result = _publish(old_spec, new_spec, repo)

    assert result.publication is not None
    assert result.publication.status is PublicationStatus.CREATED


def test_push_failure_behavior(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, remote=False)
    _git(repo, "remote", "add", "origin", "https://github.com/acme/widgets.git")

    with pytest.raises(GitError):
        _publish(old_spec, new_spec, repo)


def test_pr_title_generation(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    result = _publish(old_spec, new_spec, repo)

    assert result.publication is not None
    assert result.publication.title == "WireMend: migrate POST /v1/payments"


def test_pr_body_generation_deterministic(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    result = _plan(old_spec, new_spec, repo)

    body = build_pr_body(result, title="x", draft=False)

    assert "Planner:" in body
    assert "Deterministic" in body
    assert "GITHUB_TOKEN" not in body


def test_agent_provenance_in_pr_body(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_agent_source(), default=False)
    result = _plan(old_spec, new_spec, repo, agent=True, approve_agent=True)

    body = build_pr_body(result, title="x", draft=True)

    assert "Agent-assisted (fake, fake-model)" in body


def test_tokens_excluded_from_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    repo, old_spec, new_spec = _case(tmp_path)

    result = _publish(old_spec, new_spec, repo)

    assert result.publication is not None
    assert "ghp_secret" not in result.publication.body
    assert "ghp_secret" not in result.model_dump_json()


def test_fake_github_pr_creation(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    client = FakeGitHubClient()

    result = _publish(old_spec, new_spec, repo, github_client=client)

    assert len(client.calls) == 1
    assert result.publication is not None
    assert result.publication.pull_request is not None
    assert result.publication.pull_request.number == 42


def test_pr_creation_failure_after_push(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    result = _publish(old_spec, new_spec, repo, github_client=FakeGitHubClient(fail=True))

    assert result.publication is not None
    assert result.publication.status is PublicationStatus.PUSHED_PR_FAILED
    assert "Remote branch" in (result.publication.message or "")


def test_dry_run_performs_no_git_mutation(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    before = _git(repo, "branch", "--show-current")

    result = _publish(old_spec, new_spec, repo, dry_run=True)

    assert result.publication is not None
    assert result.publication.status is PublicationStatus.DRY_RUN
    assert _git(repo, "branch", "--show-current") == before
    assert "currency" not in (repo / "app.py").read_text(encoding="utf-8")


def test_dry_run_performs_no_network_operation(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    client = FakeGitHubClient()

    _publish(old_spec, new_spec, repo, github_client=client, dry_run=True)

    assert client.calls == []


def test_draft_pr_option(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    result = _publish(old_spec, new_spec, repo, draft_pr=True)

    assert result.publication is not None
    assert result.publication.pull_request is not None
    assert result.publication.pull_request.draft


def test_agent_pr_requires_approve_agent(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_agent_source(), default=False)

    with pytest.raises(GitError, match="--approve-agent"):
        _publish(old_spec, new_spec, repo, agent=True, approve_agent=False)


def test_failed_agent_validation_cannot_publish_pr(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path, source=_agent_source(), default=False)

    with pytest.raises(GitError, match="requires passing temporary validation"):
        run_migrate(
            old_spec,
            new_spec,
            repo,
            agent_enabled=True,
            agent_provider=BadAgentProvider(),
            approve_agent=True,
            run_tests=True,
            test_command=f"{sys.executable} -c \"print('ok')\"",
            publish_pr=True,
            github_client=FakeGitHubClient(),
        )


def test_failing_tests_cannot_publish_pr_when_requested(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    with pytest.raises(GitError, match="requires passing temporary validation"):
        run_migrate(
            old_spec,
            new_spec,
            repo,
            run_tests=True,
            test_command=f"{sys.executable} -c \"raise SystemExit(2)\"",
            publish_pr=True,
            github_client=FakeGitHubClient(),
        )


def test_deterministic_migration_can_publish_pr(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    result = _publish(old_spec, new_spec, repo)

    assert result.publication is not None
    assert result.publication.status is PublicationStatus.CREATED


def test_original_branch_tracked_correctly(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)

    result = _publish(old_spec, new_spec, repo)

    assert result.publication is not None
    assert result.publication.base_branch == "main"
    assert _git(repo, "branch", "--show-current") == "main"


def test_existing_cli_behavior_remains_unchanged(tmp_path: Path) -> None:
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
        ],
    )

    assert result.exit_code == 0
    assert "Publication" not in result.stdout


def test_json_publication_output(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    result = _publish(old_spec, new_spec, repo, dry_run=True)

    payload = json.loads(result.model_dump_json())

    assert payload["publication"]["provider"] == "github"
    assert payload["publication"]["status"] == "dry_run"


def test_pr_failure_after_push_exits_nonzero(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    result = run_migrate(
        old_spec,
        new_spec,
        repo,
        run_tests=True,
        test_command=f"{sys.executable} -c \"print('ok')\"",
        publish_pr=True,
        github_client=FakeGitHubClient(fail=True),
    )

    assert result.publication is not None
    assert result.publication.status is PublicationStatus.PUSHED_PR_FAILED


def test_remote_open_pr_returns_already_reported_without_duplicate(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    branch = "wiremend/payments-d41a31fe"
    client = FakeGitHubClient(
        pull_requests=(
            PullRequestResult(
                number=42,
                url="https://github.com/acme/widgets/pull/42",
                title="WireMend",
                draft=False,
                state="open",
                head=branch,
                base="main",
            ),
        )
    )

    result = _publish(old_spec, new_spec, repo, github_client=client, branch_name=branch)

    assert result.publication is not None
    assert result.publication.status is PublicationStatus.ALREADY_REPORTED
    assert result.publication.pull_request is not None
    assert result.publication.pull_request.number == 42
    assert client.calls == []
    assert "currency" not in (repo / "app.py").read_text(encoding="utf-8")


def test_remote_branch_without_pr_recovers_without_new_commit_or_push(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    branch = "wiremend/payments-d41a31fe"
    before = _git(repo, "rev-parse", "HEAD")
    client = FakeGitHubClient(remote_branches=(branch,))

    result = _publish(old_spec, new_spec, repo, github_client=client, branch_name=branch)

    assert result.publication is not None
    assert result.publication.status is PublicationStatus.PR_RECOVERED
    assert len(client.calls) == 1
    assert _git(repo, "rev-parse", "HEAD") == before
    assert _git(repo, "branch", "--list", branch) == ""
    assert "currency" not in (repo / "app.py").read_text(encoding="utf-8")


def test_closed_matching_pr_prevents_replacement(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    branch = "wiremend/payments-d41a31fe"
    client = FakeGitHubClient(
        pull_requests=(
            PullRequestResult(
                number=43,
                url="https://github.com/acme/widgets/pull/43",
                title="WireMend",
                draft=False,
                state="closed",
                head=branch,
                base="main",
            ),
        )
    )

    result = _publish(old_spec, new_spec, repo, github_client=client, branch_name=branch)

    assert result.publication is not None
    assert result.publication.status is PublicationStatus.PREVIOUS_REPORT_CLOSED
    assert client.calls == []


def test_merged_matching_pr_prevents_stale_checkout_duplicate(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    branch = "wiremend/payments-d41a31fe"
    client = FakeGitHubClient(
        pull_requests=(
            PullRequestResult(
                number=44,
                url="https://github.com/acme/widgets/pull/44",
                title="WireMend",
                draft=False,
                state="closed",
                head=branch,
                base="main",
                merged=True,
            ),
        )
    )

    result = _publish(old_spec, new_spec, repo, github_client=client, branch_name=branch)

    assert result.publication is not None
    assert result.publication.status is PublicationStatus.PREVIOUS_REPORT_MERGED
    assert client.calls == []


def test_multiple_matching_prs_produce_publication_conflict(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    branch = "wiremend/payments-d41a31fe"
    client = FakeGitHubClient(
        pull_requests=(
            PullRequestResult(
                number=45,
                url="https://github.com/acme/widgets/pull/45",
                title="WireMend A",
                draft=False,
                state="open",
                head=branch,
            ),
            PullRequestResult(
                number=46,
                url="https://github.com/acme/widgets/pull/46",
                title="WireMend B",
                draft=False,
                state="open",
                head=branch,
            ),
        )
    )

    result = _publish(old_spec, new_spec, repo, github_client=client, branch_name=branch)

    assert result.publication is not None
    assert result.publication.status is PublicationStatus.PUBLICATION_CONFLICT
    assert client.calls == []


def test_remote_state_unknown_blocks_publication(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    client = FakeGitHubClient(lookup_fail=True)

    result = _publish(old_spec, new_spec, repo, github_client=client)

    assert result.publication is not None
    assert result.publication.status is PublicationStatus.REMOTE_STATE_UNKNOWN
    assert client.calls == []


def test_pr_metadata_contains_fingerprint_trigger_and_no_secrets(tmp_path: Path) -> None:
    repo, old_spec, new_spec = _case(tmp_path)
    result = _plan(old_spec, new_spec, repo)

    body = build_pr_body(
        result,
        title="WireMend",
        draft=False,
        fingerprint="d41a31fe",
        metadata_api="payments",
        trigger="contract",
    )

    assert "<!-- wiremend" in body
    assert "api=payments" in body
    assert "fingerprint=d41a31fe" in body
    assert "trigger=contract" in body
    assert "GITHUB_TOKEN" not in body
    assert "Bearer " not in body


def test_retry_pr_succeeds_from_existing_remote_branch(tmp_path: Path) -> None:
    repo, _old_spec, _new_spec = _case(tmp_path)
    branch = "wiremend/payments-d41a31fe"
    client = FakeGitHubClient(remote_branches=(branch,))

    publication = run_retry_pr(
        repo=repo,
        fingerprint="d41a31fe",
        api="payments",
        runtime_provider=None,
        github_client=client,
    )

    assert publication.status is PublicationStatus.PR_RECOVERED
    assert client.calls[0].head == branch


def test_retry_pr_dry_run_makes_no_mutation(tmp_path: Path) -> None:
    repo, _old_spec, _new_spec = _case(tmp_path)
    branch = "wiremend/payments-d41a31fe"
    client = FakeGitHubClient(remote_branches=(branch,))

    publication = run_retry_pr(
        repo=repo,
        fingerprint="d41a31fe",
        api="payments",
        runtime_provider=None,
        dry_run=True,
        github_client=client,
    )

    assert publication.status is PublicationStatus.REMOTE_BRANCH_ONLY
    assert client.calls == []


def test_retry_pr_refuses_when_open_pr_exists(tmp_path: Path) -> None:
    repo, _old_spec, _new_spec = _case(tmp_path)
    branch = "wiremend/payments-d41a31fe"
    client = FakeGitHubClient(
        pull_requests=(
            PullRequestResult(
                number=47,
                url="https://github.com/acme/widgets/pull/47",
                title="WireMend",
                draft=False,
                state="open",
                head=branch,
            ),
        )
    )

    publication = run_retry_pr(
        repo=repo,
        fingerprint="d41a31fe",
        api="payments",
        runtime_provider=None,
        github_client=client,
    )

    assert publication.status is PublicationStatus.ALREADY_REPORTED
    assert client.calls == []


def test_retry_pr_refuses_missing_remote_branch(tmp_path: Path) -> None:
    repo, _old_spec, _new_spec = _case(tmp_path)
    client = FakeGitHubClient()

    publication = run_retry_pr(
        repo=repo,
        fingerprint="d41a31fe",
        api="payments",
        runtime_provider=None,
        github_client=client,
    )

    assert publication.status is PublicationStatus.PUBLICATION_FAILED
    assert client.calls == []


def test_runtime_retry_pr_uses_runtime_fingerprint_branch(tmp_path: Path) -> None:
    repo, _old_spec, _new_spec = _case(tmp_path)
    branch = "wiremend/runtime-demo-api-8e34a921"
    client = FakeGitHubClient(remote_branches=(branch,))

    publication = run_retry_pr(
        repo=repo,
        fingerprint="8e34a921",
        api=None,
        runtime_provider="demo-api",
        github_client=client,
    )

    assert publication.status is PublicationStatus.PR_RECOVERED
    assert client.calls[0].head == branch


class BadAgentProvider:
    provider_name = "fake"
    model_name = "bad"

    def plan_migration(self, request: AgentMigrationRequest) -> AgentMigrationResponse:
        del request
        return AgentMigrationResponse(
            can_migrate=True,
            explanation="bad syntax",
            assumptions=(),
            confidence=0.9,
            edits=(
                AgentSourceEdit(
                    file="app.py",
                    expected_original='"amount": amount,',
                    replacement='"amount": amount,\n!!!',
                ),
            ),
        )


def _publish(
    old_spec: Path,
    new_spec: Path,
    repo: Path,
    *,
    github_client: GitHubClient | None = None,
    dry_run: bool = False,
    draft_pr: bool = False,
    branch_name: str | None = None,
    agent: bool = False,
    approve_agent: bool | None = None,
) -> MigrationResult:
    approve = agent if approve_agent is None else approve_agent
    return run_migrate(
        old_spec,
        new_spec,
        repo,
        run_tests=True,
        test_command=f"{sys.executable} -c \"print('ok')\"",
        publish_pr=True,
        pr_dry_run=dry_run,
        draft_pr=draft_pr,
        branch_name=branch_name,
        github_client=github_client or FakeGitHubClient(),
        agent_enabled=agent,
        agent_provider=FakeAgentProvider() if agent else None,
        approve_agent=approve,
    )


def _plan(
    old_spec: Path,
    new_spec: Path,
    repo: Path,
    *,
    agent: bool = False,
    approve_agent: bool = False,
) -> MigrationResult:
    return run_migrate(
        old_spec,
        new_spec,
        repo,
        run_tests=True,
        test_command=f"{sys.executable} -c \"print('ok')\"",
        agent_enabled=agent,
        agent_provider=FakeAgentProvider() if agent else None,
        approve_agent=approve_agent,
    )


def _case(
    tmp_path: Path,
    *,
    init_git: bool = True,
    remote: bool = True,
    source: str | None = None,
    default: bool = True,
) -> tuple[Path, Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(source or _deterministic_source(), encoding="utf-8")
    old_spec = _write_spec(tmp_path / "old.yaml", required=["amount"], default=default)
    new_spec = _write_spec(
        tmp_path / "new.yaml", required=["amount", "currency"], default=default
    )
    if init_git:
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.email", "wiremend@example.com")
        _git(repo, "config", "user.name", "WireMend Test")
        _git(repo, "add", "--", "app.py")
        _git(repo, "commit", "-m", "initial")
        if remote:
            bare = tmp_path / "remote.git"
            _git(tmp_path, "init", "--bare", str(bare))
            _git(repo, "remote", "add", "origin", "https://github.com/acme/widgets.git")
            _git(repo, "remote", "set-url", "--push", "origin", str(bare))
    return repo, old_spec, new_spec


def _deterministic_source() -> str:
    return (
        "import requests\n\n"
        "def create_payment(amount):\n"
        "    payload = {\n"
        "        \"amount\": amount,\n"
        "    }\n"
        "    return requests.post(\"https://api.example.com/v1/payments\", json=payload)\n"
    )


def _agent_source() -> str:
    return (
        "import requests\n\n"
        "def create_payment(amount, currency):\n"
        "    payload = {\n"
        "        \"amount\": amount,\n"
        "    }\n"
        "    return requests.post(\"https://api.example.com/v1/payments\", json=payload)\n"
    )


def _write_spec(path: Path, *, required: list[str], default: bool) -> Path:
    currency: dict[str, object] = {"type": "string"}
    if default:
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


def _git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()
