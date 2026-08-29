from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from wiremend.agent.planner import plan_agent_migrations
from wiremend.agent.providers.base import AgentProvider
from wiremend.agent.providers.openai_provider import OpenAIAgentProvider
from wiremend.git.errors import GitError
from wiremend.github.auth import github_token_from_env
from wiremend.github.client import GitHubClient
from wiremend.github.client_http import TokenGitHubClient
from wiremend.github.models import PullRequestRequest, PullRequestResult
from wiremend.github.publisher import (
    build_recovery_pr_body,
    publish_migration_pr,
    retry_publication_pr,
)
from wiremend.impact.scanner import scan_repository
from wiremend.migration.patcher import (
    apply_approved_migration_proposals,
    apply_safe_proposals,
)
from wiremend.migration.planner import plan_migrations
from wiremend.migration.workspace import run_validation
from wiremend.models import (
    ChangeImpact,
    ChangeSeverity,
    MigrationResult,
    MigrationSafety,
    MigrationSummary,
    PublicationResult,
    PublicationStatus,
    ScanResult,
    ScanSummary,
)
from wiremend.monitoring.config import (
    default_config_text,
    default_github_actions_workflow,
    load_config,
)
from wiremend.monitoring.models import WatchResult, WatchStatus
from wiremend.monitoring.watcher import watch_config
from wiremend.openapi.diff import diff_openapi_specs
from wiremend.openapi.loader import OpenApiLoadError, load_openapi_spec
from wiremend.reporting.console import render_console
from wiremend.reporting.json_reporter import render_json
from wiremend.reporting.migration import render_migration_console, render_migration_json
from wiremend.reporting.runtime import (
    render_otel_import_console,
    render_otel_import_json,
    render_runtime_inspect_console,
    render_runtime_inspect_json,
    render_runtime_migration_console,
    render_runtime_migration_json,
)
from wiremend.reporting.watch import render_watch_console, render_watch_json
from wiremend.runtime.cassette import read_cassette
from wiremend.runtime.clustering import cluster_failures
from wiremend.runtime.models import RuntimeInspectResult, RuntimeMigrationResult
from wiremend.runtime.otel import OpenTelemetryFileEvidenceSource, import_otel_file
from wiremend.runtime.planner import plan_runtime_migration
from wiremend.runtime.recorder import load_events
from wiremend.runtime.replay import replay_cassette

app = typer.Typer(no_args_is_help=True, help="Detect OpenAPI changes and likely Python impact.")
runtime_app = typer.Typer(
    no_args_is_help=True,
    help="Inspect, replay, and repair runtime API evidence.",
)
app.add_typer(runtime_app, name="runtime")


@app.callback()
def main() -> None:
    """WireMend command line interface."""


@app.command()
def scan(
    old_spec: Annotated[Path, typer.Option("--old-spec", exists=True, readable=True)],
    new_spec: Annotated[Path, typer.Option("--new-spec", exists=True, readable=True)],
    repo: Annotated[Path, typer.Option("--repo", exists=True, file_okay=False, readable=True)],
    output_format: Annotated[
        str,
        typer.Option("--format", help="Output format: text or json"),
    ] = "text",
) -> None:
    """Scan an OpenAPI spec change against a local Python repository."""
    try:
        result = run_scan(old_spec=old_spec, new_spec=new_spec, repo=repo)
    except (OpenApiLoadError, ValueError) as exc:
        typer.echo(f"WireMend error: {exc}", err=True)
        raise typer.Exit(2) from exc

    if output_format == "json":
        typer.echo(render_json(result), nl=False)
    elif output_format == "text":
        typer.echo(render_console(result), nl=False)
    else:
        typer.echo(f"WireMend error: unsupported output format: {output_format}", err=True)
        raise typer.Exit(2)

    if result.summary.breaking_changes:
        raise typer.Exit(1)


@app.command()
def migrate(
    old_spec: Annotated[Path, typer.Option("--old-spec", exists=True, readable=True)],
    new_spec: Annotated[Path, typer.Option("--new-spec", exists=True, readable=True)],
    repo: Annotated[Path, typer.Option("--repo", exists=True, file_okay=False, readable=True)],
    output_format: Annotated[
        str,
        typer.Option("--format", help="Output format: text or json"),
    ] = "text",
    apply: Annotated[bool, typer.Option("--apply", help="Apply safe migrations")] = False,
    test: Annotated[
        bool,
        typer.Option("--test", help="Validate safe migrations in a temporary workspace"),
    ] = False,
    test_command: Annotated[
        str | None,
        typer.Option("--test-command", help="Command to run when --test is supplied"),
    ] = None,
    test_timeout: Annotated[
        int,
        typer.Option("--test-timeout", help="Validation timeout in seconds"),
    ] = 120,
    agent: Annotated[
        bool,
        typer.Option("--agent", help="Use optional agent planner for unresolved migrations"),
    ] = False,
    provider: Annotated[
        str,
        typer.Option("--provider", help="Agent provider to use when --agent is enabled"),
    ] = "openai",
    model: Annotated[
        str | None,
        typer.Option("--model", help="Agent model name; provider default is used if omitted"),
    ] = None,
    max_agent_migrations: Annotated[
        int,
        typer.Option("--max-agent-migrations", help="Maximum unresolved migrations sent to agent"),
    ] = 5,
    approve_agent: Annotated[
        bool,
        typer.Option(
            "--approve-agent",
            help="Allow validated agent-generated edits to be applied with --apply",
        ),
    ] = False,
    pr: Annotated[
        bool,
        typer.Option("--pr", help="Create a GitHub pull request for validated migrations"),
    ] = False,
    pr_dry_run: Annotated[
        bool,
        typer.Option("--pr-dry-run", help="Preview PR branch, commit, body, and files"),
    ] = False,
    draft_pr: Annotated[
        bool,
        typer.Option("--draft-pr", help="Create the GitHub pull request as a draft"),
    ] = False,
    branch: Annotated[
        str | None,
        typer.Option("--branch", help="Override the generated WireMend branch name"),
    ] = None,
    pr_title: Annotated[
        str | None,
        typer.Option("--pr-title", help="Override the generated pull request title"),
    ] = None,
) -> None:
    """Plan deterministic local migration patches for supported breaking changes."""
    try:
        result = run_migrate(
            old_spec=old_spec,
            new_spec=new_spec,
            repo=repo,
            apply_changes=apply,
            run_tests=test,
            test_command=test_command,
            test_timeout=test_timeout,
            agent_enabled=agent,
            provider_name=provider,
            model=model,
            max_agent_migrations=max_agent_migrations,
            approve_agent=approve_agent,
            publish_pr=pr,
            pr_dry_run=pr_dry_run,
            draft_pr=draft_pr,
            branch_name=branch,
            pr_title=pr_title,
        )
    except (OpenApiLoadError, ValueError, GitError) as exc:
        typer.echo(f"WireMend error: {exc}", err=True)
        raise typer.Exit(2) from exc

    if output_format == "json":
        typer.echo(render_migration_json(result), nl=False)
    elif output_format == "text":
        typer.echo(render_migration_console(result), nl=False)
    else:
        typer.echo(f"WireMend error: unsupported output format: {output_format}", err=True)
        raise typer.Exit(2)

    if _migration_exit_requires_attention(result):
        raise typer.Exit(1)


@app.command()
def init(
    github_actions: Annotated[
        bool,
        typer.Option("--github-actions", help="Create a scheduled GitHub Actions watch workflow"),
    ] = False,
) -> None:
    """Create a starter WireMend monitoring config."""
    try:
        created = run_init(Path.cwd(), github_actions=github_actions)
    except ValueError as exc:
        typer.echo(f"WireMend error: {exc}", err=True)
        raise typer.Exit(2) from exc
    for path in created:
        typer.echo(f"Created {path}")


@app.command()
def watch(
    config: Annotated[
        Path,
        typer.Option("--config", readable=True, help="WireMend monitoring config file"),
    ] = Path("wiremend.yaml"),
    api: Annotated[
        str | None,
        typer.Option("--api", help="Run one configured API monitor by name"),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Do not write snapshots, branches, commits, or PRs"),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option("--format", help="Output format: text or json"),
    ] = "text",
) -> None:
    """Watch configured remote OpenAPI specs for breaking changes."""
    try:
        result = run_watch(
            repo=Path.cwd(),
            config_path=config,
            api_name=api,
            dry_run=dry_run,
        )
    except (OpenApiLoadError, ValueError, GitError) as exc:
        typer.echo(f"WireMend error: {exc}", err=True)
        raise typer.Exit(2) from exc

    if output_format == "json":
        typer.echo(render_watch_json(result), nl=False)
    elif output_format == "text":
        typer.echo(render_watch_console(result), nl=False)
    else:
        typer.echo(f"WireMend error: unsupported output format: {output_format}", err=True)
        raise typer.Exit(2)

    if _watch_exit_requires_attention(result):
        raise typer.Exit(1)


@app.command("retry-pr")
def retry_pr(
    fingerprint: Annotated[
        str,
        typer.Option("--fingerprint", help="Expected WireMend publication fingerprint"),
    ],
    api: Annotated[
        str | None,
        typer.Option("--api", help="Contract monitor API name"),
    ] = None,
    runtime_provider: Annotated[
        str | None,
        typer.Option("--runtime-provider", help="Runtime evidence provider name"),
    ] = None,
    repo: Annotated[
        Path,
        typer.Option("--repo", exists=True, file_okay=False, readable=True),
    ] = Path("."),
    draft_pr: Annotated[
        bool,
        typer.Option("--draft-pr", help="Recover the GitHub pull request as a draft"),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Query remote state without creating a pull request"),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option("--format", help="Output format: text or json"),
    ] = "text",
) -> None:
    """Recover a missing PR from an already-pushed WireMend branch."""
    try:
        publication = run_retry_pr(
            repo=repo,
            fingerprint=fingerprint,
            api=api,
            runtime_provider=runtime_provider,
            draft_pr=draft_pr,
            dry_run=dry_run,
        )
    except (ValueError, GitError) as exc:
        typer.echo(f"WireMend error: {exc}", err=True)
        raise typer.Exit(2) from exc

    result = MigrationResult(
        summary=_empty_migration_summary(),
        migrations=(),
        publication=publication,
    )
    if output_format == "json":
        typer.echo(render_migration_json(result), nl=False)
    elif output_format == "text":
        typer.echo("\n".join(_render_retry_pr_console(publication)) + "\n", nl=False)
    else:
        typer.echo(f"WireMend error: unsupported output format: {output_format}", err=True)
        raise typer.Exit(2)

    if _publication_exit_requires_attention(publication.status):
        raise typer.Exit(1)


@runtime_app.command("inspect")
def runtime_inspect(
    events: Annotated[
        Path,
        typer.Option("--events", readable=True, help="Runtime JSONL events file"),
    ] = Path(".wiremend/runtime/events.jsonl"),
    otel: Annotated[
        Path | None,
        typer.Option("--otel", readable=True, help="Inspect an OpenTelemetry span file"),
    ] = None,
    output_format: Annotated[
        str,
        typer.Option("--format", help="Output format: text or json"),
    ] = "text",
) -> None:
    """Inspect captured runtime HTTP failures."""
    try:
        result = (
            run_runtime_inspect_otel(otel, repo=Path.cwd())
            if otel is not None
            else run_runtime_inspect(events)
        )
    except ValueError as exc:
        typer.echo(f"WireMend error: {exc}", err=True)
        raise typer.Exit(2) from exc
    if output_format == "json":
        typer.echo(render_runtime_inspect_json(result), nl=False)
    elif output_format == "text":
        typer.echo(render_runtime_inspect_console(result), nl=False)
    else:
        typer.echo(f"WireMend error: unsupported output format: {output_format}", err=True)
        raise typer.Exit(2)


@runtime_app.command("import-otel")
def runtime_import_otel(
    input_path: Annotated[
        Path,
        typer.Option("--input", exists=True, readable=True, help="OTLP JSON or JSONL span file"),
    ],
    output: Annotated[
        Path,
        typer.Option("--output", help="Runtime JSONL output path"),
    ] = Path(".wiremend/runtime/events.jsonl"),
    repo: Annotated[
        Path,
        typer.Option("--repo", exists=True, file_okay=False, readable=True),
    ] = Path("."),
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Analyze spans without writing events"),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option("--format", help="Output format: text or json"),
    ] = "text",
) -> None:
    """Import OpenTelemetry HTTP client spans as runtime evidence."""
    try:
        result = import_otel_file(
            input_path,
            output_path=output,
            repo_path=repo,
            dry_run=dry_run,
        )
    except ValueError as exc:
        typer.echo(f"WireMend error: {exc}", err=True)
        raise typer.Exit(2) from exc
    if output_format == "json":
        typer.echo(render_otel_import_json(result), nl=False)
    elif output_format == "text":
        typer.echo(render_otel_import_console(result), nl=False)
    else:
        typer.echo(f"WireMend error: unsupported output format: {output_format}", err=True)
        raise typer.Exit(2)


@runtime_app.command("replay")
def runtime_replay(
    cassette: Annotated[Path, typer.Option("--cassette", readable=True)],
    allowed_host: Annotated[
        list[str] | None,
        typer.Option("--allowed-host", help="Additional replay host allowlist entry"),
    ] = None,
    output_format: Annotated[
        str,
        typer.Option("--format", help="Output format: text or json"),
    ] = "text",
) -> None:
    """Replay one sanitized runtime cassette against allowed hosts."""
    try:
        result = replay_cassette(read_cassette(cassette), allowed_hosts=allowed_host or ())
    except ValueError as exc:
        typer.echo(f"WireMend error: {exc}", err=True)
        raise typer.Exit(2) from exc
    if output_format == "json":
        typer.echo(result.model_dump_json(indent=2))
    elif output_format == "text":
        status = result.status_code if result.status_code is not None else "error"
        typer.echo(f"Replay: HTTP {status}")
        if result.error:
            typer.echo(result.error)
    else:
        typer.echo(f"WireMend error: unsupported output format: {output_format}", err=True)
        raise typer.Exit(2)


@runtime_app.command("migrate")
def runtime_migrate(
    events: Annotated[
        Path,
        typer.Option("--events", readable=True, help="Runtime JSONL events file"),
    ] = Path(".wiremend/runtime/events.jsonl"),
    repo: Annotated[
        Path,
        typer.Option("--repo", exists=True, file_okay=False, readable=True),
    ] = Path("."),
    test_command: Annotated[
        str | None,
        typer.Option("--test-command", help="Optional validation command"),
    ] = None,
    apply: Annotated[
        bool,
        typer.Option("--apply", help="Apply validated runtime autofix to the repository"),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option("--format", help="Output format: text or json"),
    ] = "text",
) -> None:
    """Plan a conservative migration from runtime failure evidence."""
    try:
        result = run_runtime_migrate(
            events=events,
            repo=repo,
            test_command=test_command,
            apply_changes=apply,
        )
    except ValueError as exc:
        typer.echo(f"WireMend error: {exc}", err=True)
        raise typer.Exit(2) from exc
    if output_format == "json":
        typer.echo(render_runtime_migration_json(result), nl=False)
    elif output_format == "text":
        typer.echo(render_runtime_migration_console(result), nl=False)
    else:
        typer.echo(f"WireMend error: unsupported output format: {output_format}", err=True)
        raise typer.Exit(2)

    if _migration_exit_requires_attention(result.migration):
        raise typer.Exit(1)


def run_scan(old_spec: Path, new_spec: Path, repo: Path) -> ScanResult:
    old = load_openapi_spec(old_spec)
    new = load_openapi_spec(new_spec)
    changes = diff_openapi_specs(old, new)
    impact_result = scan_repository(repo, changes)
    return ScanResult(
        summary=_summary(impact_result.changes, impact_result.scanned_python_files),
        changes=impact_result.changes,
        warnings=tuple(
            change_impact.change.explanation
            for change_impact in impact_result.changes
            if change_impact.change.severity is ChangeSeverity.WARNING
        ),
    )


def run_migrate(
    old_spec: Path,
    new_spec: Path,
    repo: Path,
    *,
    apply_changes: bool = False,
    run_tests: bool = False,
    test_command: str | None = None,
    test_timeout: int = 120,
    agent_enabled: bool = False,
    provider_name: str = "openai",
    model: str | None = None,
    max_agent_migrations: int = 5,
    approve_agent: bool = False,
    agent_provider: AgentProvider | None = None,
    publish_pr: bool = False,
    pr_dry_run: bool = False,
    draft_pr: bool = False,
    branch_name: str | None = None,
    pr_title: str | None = None,
    github_client: GitHubClient | None = None,
) -> MigrationResult:
    old = load_openapi_spec(old_spec)
    new = load_openapi_spec(new_spec)
    changes = diff_openapi_specs(old, new)
    impact_result = scan_repository(repo, changes)
    result = plan_migrations(repo, impact_result.changes)

    if agent_enabled:
        if max_agent_migrations < 1:
            msg = "--max-agent-migrations must be at least 1."
            raise ValueError(msg)
        if run_tests and test_command is None:
            msg = "--test requires --test-command for agent validation."
            raise ValueError(msg)
        provider = agent_provider or _agent_provider(provider_name, model)
        result = plan_agent_migrations(
            repo,
            result,
            provider,
            max_agent_migrations=max_agent_migrations,
            run_tests=run_tests,
            test_command=test_command,
            test_timeout=test_timeout,
        )
    elif run_tests:
        if test_command is None:
            msg = "--test requires --test-command for deterministic validation."
            raise ValueError(msg)
        validation = run_validation(repo, result.migrations, test_command, test_timeout)
        result = result.model_copy(update={"validation": validation})

    if publish_pr:
        if not run_tests:
            msg = "--pr requires --test and a passing --test-command validation."
            raise ValueError(msg)
        client = github_client or (
            _DryRunGitHubClient()
            if pr_dry_run
            else TokenGitHubClient(github_token_from_env())
        )
        publication = publish_migration_pr(
            repo,
            result,
            client,
            approve_agent=approve_agent,
            branch_name=branch_name,
            pr_title=pr_title,
            draft=draft_pr,
            dry_run=pr_dry_run,
        )
        result = result.model_copy(update={"publication": publication})

    if apply_changes and not publish_pr:
        if result.validation is not None and not result.validation.passed:
            msg = "Validation failed; patch was not applied to the original repository."
            raise ValueError(msg)
        if agent_enabled:
            apply_approved_migration_proposals(
                repo,
                result.migrations,
                approve_agent=approve_agent,
            )
        else:
            apply_safe_proposals(repo, result.migrations)

    return result


def run_init(repo: Path, *, github_actions: bool = False) -> tuple[str, ...]:
    config_path = repo / "wiremend.yaml"
    specs_dir = repo / ".wiremend" / "specs"
    workflow_path = repo / ".github" / "workflows" / "wiremend-watch.yml"
    if config_path.exists():
        raise ValueError("WireMend config already exists: wiremend.yaml")
    if github_actions and workflow_path.exists():
        msg = "GitHub Actions workflow already exists: .github/workflows/wiremend-watch.yml"
        raise ValueError(msg)

    config_path.write_text(default_config_text(), encoding="utf-8")
    specs_dir.mkdir(parents=True, exist_ok=True)
    created = ["wiremend.yaml", ".wiremend/specs/"]
    if github_actions:
        workflow_path.parent.mkdir(parents=True, exist_ok=True)
        workflow_path.write_text(default_github_actions_workflow(), encoding="utf-8")
        created.append(".github/workflows/wiremend-watch.yml")
    return tuple(created)


def run_watch(
    *,
    repo: Path,
    config_path: Path,
    api_name: str | None = None,
    dry_run: bool = False,
) -> WatchResult:
    config = load_config(config_path)
    return watch_config(repo, config, api_name=api_name, dry_run=dry_run)


def run_retry_pr(
    *,
    repo: Path,
    fingerprint: str,
    api: str | None,
    runtime_provider: str | None,
    draft_pr: bool = False,
    dry_run: bool = False,
    github_client: GitHubClient | None = None,
) -> PublicationResult:
    if (api is None) == (runtime_provider is None):
        raise ValueError("Specify exactly one of --api or --runtime-provider.")
    if not fingerprint:
        raise ValueError("--fingerprint is required.")
    if runtime_provider is not None:
        branch = f"wiremend/runtime-{runtime_provider}-{fingerprint}"
        title = f"WireMend: recover runtime {runtime_provider} migration {fingerprint}"
        body = build_recovery_pr_body(
            fingerprint=fingerprint,
            trigger="runtime",
            provider=runtime_provider,
        )
    else:
        assert api is not None
        branch = f"wiremend/{api}-{fingerprint}"
        title = f"WireMend: recover {api} migration {fingerprint}"
        body = build_recovery_pr_body(
            fingerprint=fingerprint,
            trigger="contract",
            api=api,
        )
    client = github_client or TokenGitHubClient(github_token_from_env())
    return retry_publication_pr(
        repo,
        client,
        branch=branch,
        fingerprint=fingerprint,
        title=title,
        body=body,
        draft=draft_pr,
        dry_run=dry_run,
    )


def run_runtime_inspect(events: Path) -> RuntimeInspectResult:
    loaded = load_events(events)
    return RuntimeInspectResult(events=loaded, clusters=cluster_failures(loaded))


def run_runtime_inspect_otel(input_path: Path, *, repo: Path) -> RuntimeInspectResult:
    events = tuple(OpenTelemetryFileEvidenceSource(input_path, repo_path=repo).iter_events())
    return RuntimeInspectResult(events=events, clusters=cluster_failures(events))


def run_runtime_migrate(
    *,
    events: Path,
    repo: Path,
    test_command: str | None = None,
    apply_changes: bool = False,
) -> RuntimeMigrationResult:
    loaded = load_events(events)
    clusters = cluster_failures(loaded)
    candidate = next((cluster.candidate for cluster in clusters if cluster.candidate), None)
    if candidate is None:
        raise ValueError("No runtime drift candidate found.")
    evidence = next(event for event in loaded if event.id == candidate.evidence_id)
    result = plan_runtime_migration(repo, candidate, evidence, test_command=test_command)
    if apply_changes:
        if result.validation is not None and not result.validation.passed:
            raise ValueError("Runtime migration validation failed; original repository unchanged.")
        apply_safe_proposals(repo, result.migration.migrations)
    return result


def _summary(changes: tuple[ChangeImpact, ...], scanned_python_files: int) -> ScanSummary:
    impacted_files = {
        location.file_path
        for change in changes
        for location in change.impacted_locations
        if change.change.severity is ChangeSeverity.BREAKING
    }
    return ScanSummary(
        breaking_changes=sum(
            change.change.severity is ChangeSeverity.BREAKING for change in changes
        ),
        non_breaking_changes=sum(
            change.change.severity is ChangeSeverity.NON_BREAKING for change in changes
        ),
        warnings=sum(change.change.severity is ChangeSeverity.WARNING for change in changes),
        impacted_files=len(impacted_files),
        scanned_python_files=scanned_python_files,
    )


def _migration_exit_requires_attention(result: MigrationResult) -> bool:
    if (
        result.summary.needs_review
        or result.summary.unsupported
        or result.summary.agent_rejected
        or result.summary.needs_human_review
    ):
        return True
    if result.validation is not None and not result.validation.passed:
        return True
    if (
        result.publication is not None
        and _publication_exit_requires_attention(result.publication.status)
    ):
        return True
    return any(
        proposal.safety
        not in {
            MigrationSafety.SAFE_AUTOFIX,
            MigrationSafety.RUNTIME_EVIDENCE_AUTOFIX,
            MigrationSafety.ALREADY_COMPATIBLE,
            MigrationSafety.AGENT_VALIDATED,
        }
        for proposal in result.migrations
    )


def _watch_exit_requires_attention(result: WatchResult) -> bool:
    return any(
        api.status
        in {
            WatchStatus.BREAKING_CHANGE,
            WatchStatus.NEEDS_REVIEW,
            WatchStatus.VALIDATION_FAILED,
            WatchStatus.FETCH_FAILED,
            WatchStatus.PREVIOUS_REPORT_CLOSED,
            WatchStatus.PREVIOUS_REPORT_MERGED,
            WatchStatus.PUBLICATION_CONFLICT,
            WatchStatus.REMOTE_STATE_UNKNOWN,
            WatchStatus.PUBLICATION_FAILED,
        }
        for api in result.apis
    )


def _publication_exit_requires_attention(status: PublicationStatus) -> bool:
    return status not in {
        PublicationStatus.CREATED,
        PublicationStatus.DRY_RUN,
        PublicationStatus.ALREADY_REPORTED,
        PublicationStatus.PR_RECOVERED,
        PublicationStatus.REMOTE_BRANCH_ONLY,
    }


def _empty_migration_summary() -> MigrationSummary:
    return MigrationSummary(
        safe_autofixes=0,
        needs_review=0,
        unsupported=0,
        already_compatible=0,
    )


def _render_retry_pr_console(publication: PublicationResult) -> list[str]:
    lines = [
        "WireMend",
        "",
        f"Publication: {publication.status.value}",
        f"Fingerprint: {publication.fingerprint or 'unknown'}",
        f"Branch: {publication.branch}",
    ]
    if publication.pull_request is not None:
        lines.extend(
            [
                "",
                f"PR #{publication.pull_request.number}",
                publication.pull_request.url,
            ]
        )
    if publication.message:
        lines.extend(["", publication.message])
    return lines


def _agent_provider(provider_name: str, model: str | None) -> AgentProvider:
    if provider_name == "openai":
        return OpenAIAgentProvider(model=model)
    msg = f"Unsupported agent provider: {provider_name}"
    raise ValueError(msg)


class _DryRunGitHubClient:
    def create_pull_request(self, request: PullRequestRequest) -> PullRequestResult:
        del request
        msg = "Dry-run GitHub client must not be called."
        raise RuntimeError(msg)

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
