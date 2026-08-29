from __future__ import annotations

import tempfile
from pathlib import Path

from wiremend.agent.planner import plan_agent_migrations
from wiremend.agent.providers.base import AgentProvider
from wiremend.agent.providers.openai_provider import OpenAIAgentProvider
from wiremend.git.errors import GitError
from wiremend.git.repository import GitRepository
from wiremend.github.auth import github_token_from_env
from wiremend.github.client import GitHubClient
from wiremend.github.client_http import TokenGitHubClient
from wiremend.github.models import PullRequestRequest, PullRequestResult
from wiremend.github.publisher import (
    build_recovery_pr_body,
    inspect_remote_publication,
    publish_migration_pr,
    retry_publication_pr,
)
from wiremend.impact.scanner import scan_repository
from wiremend.migration.planner import plan_migrations
from wiremend.migration.workspace import run_validation
from wiremend.models import ChangeSeverity, MigrationResult, PublicationResult, PublicationStatus
from wiremend.monitoring.config import ApiMonitorConfig, WireMendConfig
from wiremend.monitoring.fetcher import HttpSpecFetcher, SpecFetcher
from wiremend.monitoring.fingerprint import canonical_spec_hash, change_fingerprint
from wiremend.monitoring.models import FetchedSpec, WatchApiResult, WatchResult, WatchStatus
from wiremend.monitoring.snapshot import (
    read_snapshot,
    snapshot_exists,
    snapshot_update_edit,
    write_snapshot,
)
from wiremend.openapi.diff import diff_openapi_specs
from wiremend.openapi.loader import OpenApiLoadError, load_openapi_spec


def watch_config(
    repo_path: Path,
    config: WireMendConfig,
    *,
    api_name: str | None = None,
    dry_run: bool = False,
    fetcher: SpecFetcher | None = None,
    github_client: GitHubClient | None = None,
    agent_provider: AgentProvider | None = None,
) -> WatchResult:
    selected = config.apis
    if api_name is not None:
        if api_name not in config.apis:
            raise ValueError(f"API is not configured: {api_name}")
        selected = {api_name: config.apis[api_name]}

    active_fetcher = fetcher or HttpSpecFetcher()
    results = [
        watch_api(
            repo_path,
            name,
            api_config,
            dry_run=dry_run,
            fetcher=active_fetcher,
            github_client=github_client,
            agent_provider=agent_provider,
        )
        for name, api_config in sorted(selected.items())
    ]
    return WatchResult(apis=tuple(results))


def watch_api(
    repo_path: Path,
    api_name: str,
    config: ApiMonitorConfig,
    *,
    dry_run: bool,
    fetcher: SpecFetcher,
    github_client: GitHubClient | None = None,
    agent_provider: AgentProvider | None = None,
) -> WatchApiResult:
    try:
        fetched = _fetch(config.spec_url, fetcher)
    except ValueError as exc:
        return WatchApiResult(
            name=api_name,
            status=WatchStatus.FETCH_FAILED,
            spec_url=config.spec_url,
            snapshot=str(config.snapshot),
            message=str(exc),
        )

    try:
        current_hash = canonical_spec_hash(fetched.content)
        _validate_fetched_spec(fetched)
    except (OpenApiLoadError, ValueError) as exc:
        return WatchApiResult(
            name=api_name,
            status=WatchStatus.VALIDATION_FAILED,
            spec_url=config.spec_url,
            snapshot=str(config.snapshot),
            message=f"Fetched OpenAPI specification is invalid: {exc}",
        )
    snapshot_path = config.snapshot

    if not snapshot_exists(repo_path, snapshot_path):
        if not dry_run:
            write_snapshot(repo_path, snapshot_path, fetched.content)
        return WatchApiResult(
            name=api_name,
            status=WatchStatus.BASELINE_CREATED,
            spec_url=config.spec_url,
            snapshot=str(snapshot_path),
            current_hash=current_hash,
            message=(
                f"Created baseline: {snapshot_path}"
                if not dry_run
                else f"Would create baseline: {snapshot_path}"
            ),
        )

    previous_text = read_snapshot(repo_path, snapshot_path)
    previous_hash = canonical_spec_hash(previous_text)
    if previous_hash == current_hash:
        return WatchApiResult(
            name=api_name,
            status=WatchStatus.NO_CHANGE,
            spec_url=config.spec_url,
            snapshot=str(snapshot_path),
            previous_hash=previous_hash,
            current_hash=current_hash,
            message="No API contract change detected.",
        )

    fingerprint = change_fingerprint(api_name, previous_hash, current_hash)
    with _temporary_spec_file(fetched.content) as current_spec_path:
        old_spec_path = repo_path / snapshot_path
        old_spec = load_openapi_spec(old_spec_path)
        new_spec = load_openapi_spec(current_spec_path)
        changes = diff_openapi_specs(old_spec, new_spec)

    breaking = sum(change.severity is ChangeSeverity.BREAKING for change in changes)
    non_breaking = sum(change.severity is ChangeSeverity.NON_BREAKING for change in changes)
    if breaking == 0:
        if not dry_run:
            write_snapshot(repo_path, snapshot_path, fetched.content)
        return WatchApiResult(
            name=api_name,
            status=WatchStatus.NON_BREAKING_CHANGE,
            spec_url=config.spec_url,
            snapshot=str(snapshot_path),
            previous_hash=previous_hash,
            current_hash=current_hash,
            fingerprint=fingerprint,
            breaking_changes=0,
            non_breaking_changes=non_breaking,
            message="API changed without detected breaking changes.",
        )

    branch = f"wiremend/{api_name}-{fingerprint}"
    if config.pull_request.enabled and _branch_already_exists(repo_path, branch):
        return WatchApiResult(
            name=api_name,
            status=WatchStatus.ALREADY_REPORTED,
            spec_url=config.spec_url,
            snapshot=str(snapshot_path),
            previous_hash=previous_hash,
            current_hash=current_hash,
            fingerprint=fingerprint,
            breaking_changes=breaking,
            non_breaking_changes=non_breaking,
            message=f"Existing WireMend migration branch: {branch}",
        )
    if config.pull_request.enabled and not dry_run:
        remote_client = github_client or TokenGitHubClient(github_token_from_env())
        remote_publication = _remote_publication_before_planning(
            repo_path,
            remote_client,
            branch=branch,
            api_name=api_name,
            fingerprint=fingerprint,
            draft=config.pull_request.draft,
        )
        if remote_publication.status is not PublicationStatus.NOT_PUBLISHED:
            return WatchApiResult(
                name=api_name,
                status=_watch_status_for_publication(remote_publication.status),
                spec_url=config.spec_url,
                snapshot=str(snapshot_path),
                previous_hash=previous_hash,
                current_hash=current_hash,
                fingerprint=fingerprint,
                breaking_changes=breaking,
                non_breaking_changes=non_breaking,
                publication=remote_publication,
                message=remote_publication.message,
            )

    migration = _plan_migration(
        repo_path,
        repo_path / snapshot_path,
        fetched.content,
        config,
        agent_provider=agent_provider,
    )
    status = _migration_status(migration)
    publication: PublicationResult | None = None

    if config.pull_request.enabled and status not in {
        WatchStatus.NEEDS_REVIEW,
        WatchStatus.VALIDATION_FAILED,
    }:
        publish_client: GitHubClient
        if github_client is not None:
            publish_client = github_client
        elif dry_run:
            publish_client = _DryRunGitHubClient()
        else:
            publish_client = TokenGitHubClient(github_token_from_env())
        publication = publish_migration_pr(
            repo_path,
            migration,
            publish_client,
            approve_agent=config.agent.enabled,
            branch_name=branch,
            draft=config.pull_request.draft,
            dry_run=dry_run,
            extra_edits=(snapshot_update_edit(repo_path, snapshot_path, fetched.content),),
            extra_files=(str(snapshot_path),),
            fingerprint=fingerprint,
            metadata_api=api_name,
            trigger="contract",
        )
        status = (
            _watch_status_for_publication(publication.status)
            if not dry_run
            else WatchStatus.MIGRATION_PROPOSED
        )

    return WatchApiResult(
        name=api_name,
        status=status,
        spec_url=config.spec_url,
        snapshot=str(snapshot_path),
        previous_hash=previous_hash,
        current_hash=current_hash,
        fingerprint=fingerprint,
        breaking_changes=breaking,
        non_breaking_changes=non_breaking,
        migration=migration,
        publication=publication,
        message="Breaking API change detected.",
    )


def _fetch(url: str, fetcher: SpecFetcher) -> FetchedSpec:
    try:
        return fetcher.fetch(url)
    except ValueError as exc:
        raise ValueError(f"FETCH_FAILED: {exc}") from exc


def _validate_fetched_spec(fetched: FetchedSpec) -> None:
    with _temporary_spec_file(fetched.content) as path:
        load_openapi_spec(path)


def _plan_migration(
    repo_path: Path,
    old_spec_path: Path,
    current_spec_text: str,
    config: ApiMonitorConfig,
    *,
    agent_provider: AgentProvider | None,
) -> MigrationResult:
    with _temporary_spec_file(current_spec_text) as new_spec_path:
        old = load_openapi_spec(old_spec_path)
        new = load_openapi_spec(new_spec_path)
        changes = diff_openapi_specs(old, new)
        impact = scan_repository(repo_path, changes)
        migration = plan_migrations(repo_path, impact.changes)
        if config.agent.enabled:
            provider = agent_provider or OpenAIAgentProvider(model=config.agent.model)
            migration = plan_agent_migrations(
                repo_path,
                migration,
                provider,
                run_tests=config.test_command is not None,
                test_command=config.test_command,
            )
        elif config.test_command is not None:
            validation = run_validation(repo_path, migration.migrations, config.test_command, 120)
            migration = migration.model_copy(update={"validation": validation})
        return migration


def _migration_status(migration: MigrationResult) -> WatchStatus:
    if migration.validation is not None and not migration.validation.passed:
        return WatchStatus.VALIDATION_FAILED
    if (
        migration.summary.needs_review
        or migration.summary.unsupported
        or migration.summary.needs_human_review
        or migration.summary.agent_rejected
    ):
        return WatchStatus.NEEDS_REVIEW
    return WatchStatus.MIGRATION_PROPOSED


def _remote_publication_before_planning(
    repo_path: Path,
    client: GitHubClient,
    *,
    branch: str,
    api_name: str,
    fingerprint: str,
    draft: bool,
) -> PublicationResult:
    repo = GitRepository(repo_path)
    repo.validate_repository()
    remote = repo.remote()
    base_branch = repo.current_branch()
    title = f"WireMend: recover {api_name} migration {fingerprint}"
    body = build_recovery_pr_body(
        fingerprint=fingerprint,
        trigger="contract",
        api=api_name,
    )
    publication = inspect_remote_publication(
        client,
        remote,
        branch,
        base_branch=base_branch,
        title=title,
        body=body,
        files=(),
        fingerprint=fingerprint,
    )
    if publication.status is PublicationStatus.REMOTE_BRANCH_ONLY:
        return retry_publication_pr(
            repo_path,
            client,
            branch=branch,
            fingerprint=fingerprint,
            title=title,
            body=body,
            draft=draft,
        )
    return publication


def _watch_status_for_publication(status: PublicationStatus) -> WatchStatus:
    if status is PublicationStatus.ALREADY_REPORTED:
        return WatchStatus.ALREADY_REPORTED
    if status is PublicationStatus.PR_RECOVERED:
        return WatchStatus.PR_RECOVERED
    if status is PublicationStatus.PREVIOUS_REPORT_CLOSED:
        return WatchStatus.PREVIOUS_REPORT_CLOSED
    if status is PublicationStatus.PREVIOUS_REPORT_MERGED:
        return WatchStatus.PREVIOUS_REPORT_MERGED
    if status is PublicationStatus.PUBLICATION_CONFLICT:
        return WatchStatus.PUBLICATION_CONFLICT
    if status is PublicationStatus.REMOTE_STATE_UNKNOWN:
        return WatchStatus.REMOTE_STATE_UNKNOWN
    if status is PublicationStatus.PUBLICATION_FAILED:
        return WatchStatus.PUBLICATION_FAILED
    if status is PublicationStatus.CREATED:
        return WatchStatus.PR_CREATED
    return WatchStatus.MIGRATION_PROPOSED


def _branch_already_exists(repo_path: Path, branch: str) -> bool:
    try:
        repo = GitRepository(repo_path)
        repo.validate_repository()
        return repo.branch_exists(branch)
    except GitError:
        return False


class _DryRunGitHubClient:
    def create_pull_request(self, request: PullRequestRequest) -> PullRequestResult:
        del request
        raise RuntimeError("Dry-run GitHub client must not be called.")

    def find_pull_requests(
        self,
        owner: str,
        repo: str,
        head_branch: str,
        state: str | None = None,
    ) -> list[PullRequestResult]:
        del owner, repo, head_branch, state
        return []

    def remote_branch_exists(self, owner: str, repo: str, branch: str) -> bool:
        del owner, repo, branch
        return False


class _temporary_spec_file:
    def __init__(self, content: str) -> None:
        self.content = content
        self.path: Path | None = None

    def __enter__(self) -> Path:
        handle = tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".yaml",
            delete=False,
        )
        with handle:
            handle.write(self.content)
        self.path = Path(handle.name)
        return self.path

    def __exit__(self, *_args: object) -> None:
        if self.path is not None:
            self.path.unlink(missing_ok=True)
