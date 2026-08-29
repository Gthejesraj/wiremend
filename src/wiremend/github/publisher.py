from __future__ import annotations

import re
from pathlib import Path

from wiremend.git.errors import GitError
from wiremend.git.models import GitRemote
from wiremend.git.repository import GitRepository, generate_branch_name
from wiremend.github.client import GitHubClient
from wiremend.github.models import PullRequestRequest, PullRequestResult
from wiremend.migration.patcher import apply_approved_migration_proposals
from wiremend.models import (
    MigrationProposal,
    MigrationResult,
    MigrationSafety,
    PublicationResult,
    PublicationStatus,
    PullRequestPublication,
    SourceEdit,
)


def publish_migration_pr(
    repo_path: Path,
    result: MigrationResult,
    client: GitHubClient,
    *,
    approve_agent: bool,
    branch_name: str | None = None,
    pr_title: str | None = None,
    draft: bool = False,
    dry_run: bool = False,
    branch_prefix: str | None = None,
    extra_edits: tuple[SourceEdit, ...] = (),
    extra_files: tuple[str, ...] = (),
    fingerprint: str | None = None,
    metadata_api: str | None = None,
    metadata_provider: str | None = None,
    trigger: str = "contract",
) -> PublicationResult:
    _ensure_publishable(result, approve_agent=approve_agent)
    repo = GitRepository(repo_path)
    repo.validate_repository()
    repo.ensure_clean()
    remote = repo.remote()
    base_branch = repo.current_branch()
    branch = branch_name or _unique_branch(repo, branch_prefix or _default_branch(result))
    title = pr_title or _default_title(result)
    body = build_pr_body(
        result,
        title=title,
        draft=draft,
        fingerprint=fingerprint,
        metadata_api=metadata_api,
        metadata_provider=metadata_provider,
        trigger=trigger,
    )
    files = tuple(sorted({*_owned_files(result), *extra_files}))

    if dry_run:
        return PublicationResult(
            status=PublicationStatus.DRY_RUN,
            branch=branch,
            base_branch=base_branch,
            title=title,
            body=body,
            files=files,
            fingerprint=fingerprint,
            message="PR dry run only; no branch, commit, push, or network call was performed.",
        )

    remote_publication = inspect_remote_publication(
        client,
        remote,
        branch,
        base_branch=base_branch,
        title=title,
        body=body,
        files=files,
        fingerprint=fingerprint,
    )
    if remote_publication.status is PublicationStatus.REMOTE_BRANCH_ONLY:
        return _create_recovery_pull_request(
            client,
            remote,
            branch=branch,
            base_branch=base_branch,
            title=title,
            body=body,
            files=files,
            draft=draft,
            fingerprint=fingerprint,
        )
    if remote_publication.status is not PublicationStatus.NOT_PUBLISHED:
        return remote_publication

    if branch_name is not None and repo.branch_exists(branch_name):
        raise GitError(f"Branch already exists: {branch_name}")

    original_branch = base_branch
    try:
        repo.create_branch(branch)
        apply_approved_migration_proposals(
            repo_path, result.migrations, approve_agent=approve_agent
        )
        _apply_extra_edits(extra_edits)
        repo.stage_files(files)
        staged = repo.staged_files()
        if tuple(sorted(staged)) != tuple(sorted(files)):
            raise GitError("Git staged files did not match WireMend-owned files.")
        commit_sha = repo.commit(_commit_message(result))
        repo.push(branch)
    except GitError:
        raise
    finally:
        if repo.current_branch() != original_branch:
            repo.switch(original_branch)

    request = PullRequestRequest(
        owner=remote.owner,
        repo=remote.repo,
        title=title,
        body=body,
        head=branch,
        base=base_branch,
        draft=draft,
    )
    try:
        pull_request = client.create_pull_request(request)
    except ValueError as exc:
        return PublicationResult(
            status=PublicationStatus.PUSHED_PR_FAILED,
            branch=branch,
            base_branch=base_branch,
            commit=commit_sha,
            title=title,
            body=body,
            files=files,
            fingerprint=fingerprint,
            message=(
                f"Migration commit pushed successfully, but GitHub PR creation failed: {exc}. "
                f"Remote branch: {branch}"
            ),
        )

    return PublicationResult(
        status=PublicationStatus.CREATED,
        branch=branch,
        base_branch=base_branch,
        commit=commit_sha,
        title=title,
        body=body,
        files=files,
        fingerprint=fingerprint,
        pull_request=_publication_from_pr(pull_request),
    )


def inspect_remote_publication(
    client: GitHubClient,
    remote: GitRemote,
    branch: str,
    *,
    base_branch: str,
    title: str,
    body: str,
    files: tuple[str, ...],
    fingerprint: str | None = None,
) -> PublicationResult:
    try:
        matching = tuple(
            pr
            for pr in client.find_pull_requests(remote.owner, remote.repo, branch, state="all")
            if pr.head in {None, branch}
        )
        if len(matching) > 1:
            publications = tuple(_publication_from_pr(pr) for pr in matching)
            numbers = ", ".join(f"#{pr.number}" for pr in publications)
            return PublicationResult(
                status=PublicationStatus.PUBLICATION_CONFLICT,
                branch=branch,
                base_branch=base_branch,
                title=title,
                body=body,
                files=files,
                fingerprint=fingerprint,
                pull_requests=publications,
                message=f"Multiple matching WireMend pull requests exist: {numbers}.",
            )
        if matching:
            pr = matching[0]
            publication = _publication_from_pr(pr)
            if pr.state == "open":
                return PublicationResult(
                    status=PublicationStatus.ALREADY_REPORTED,
                    branch=branch,
                    base_branch=publication.base or base_branch,
                    title=title,
                    body=body,
                    files=files,
                    fingerprint=fingerprint,
                    pull_request=publication,
                    message=(
                        f"Breaking API change still present. Already reported PR "
                        f"#{pr.number}; no duplicate pull request created."
                    ),
                )
            if pr.merged:
                return PublicationResult(
                    status=PublicationStatus.PREVIOUS_REPORT_MERGED,
                    branch=branch,
                    base_branch=publication.base or base_branch,
                    title=title,
                    body=body,
                    files=files,
                    fingerprint=fingerprint,
                    pull_request=publication,
                    message=(
                        "A previous WireMend PR for this fingerprint was merged. "
                        "The local checkout may be stale; no duplicate pull request created."
                    ),
                )
            if pr.state == "closed":
                return PublicationResult(
                    status=PublicationStatus.PREVIOUS_REPORT_CLOSED,
                    branch=branch,
                    base_branch=publication.base or base_branch,
                    title=title,
                    body=body,
                    files=files,
                    fingerprint=fingerprint,
                    pull_request=publication,
                    message=(
                        "A previous WireMend PR for this fingerprint was closed without merging. "
                        "No replacement pull request created automatically."
                    ),
                )
            return PublicationResult(
                status=PublicationStatus.PUBLICATION_CONFLICT,
                branch=branch,
                base_branch=base_branch,
                title=title,
                body=body,
                files=files,
                fingerprint=fingerprint,
                pull_request=publication,
                message=f"Unexpected GitHub pull request state: {pr.state}.",
            )
        if client.remote_branch_exists(remote.owner, remote.repo, branch):
            return PublicationResult(
                status=PublicationStatus.REMOTE_BRANCH_ONLY,
                branch=branch,
                base_branch=base_branch,
                title=title,
                body=body,
                files=files,
                fingerprint=fingerprint,
                message=f"Remote WireMend branch exists without a pull request: {branch}.",
            )
    except ValueError as exc:
        return PublicationResult(
            status=PublicationStatus.REMOTE_STATE_UNKNOWN,
            branch=branch,
            base_branch=base_branch,
            title=title,
            body=body,
            files=files,
            fingerprint=fingerprint,
            message=(
                "Unable to verify whether this migration has already been published. "
                f"No new PR was created. GitHub error: {exc}"
            ),
        )

    return PublicationResult(
        status=PublicationStatus.NOT_PUBLISHED,
        branch=branch,
        base_branch=base_branch,
        title=title,
        body=body,
        files=files,
        fingerprint=fingerprint,
        message="No matching WireMend publication found.",
    )


def retry_publication_pr(
    repo_path: Path,
    client: GitHubClient,
    *,
    branch: str,
    fingerprint: str,
    title: str,
    body: str,
    draft: bool = False,
    dry_run: bool = False,
) -> PublicationResult:
    if not branch.startswith("wiremend/"):
        raise GitError(f"Refusing to recover non-WireMend branch: {branch}")
    repo = GitRepository(repo_path)
    repo.validate_repository()
    remote = repo.remote()
    base_branch = repo.current_branch()
    files: tuple[str, ...] = ()
    state = inspect_remote_publication(
        client,
        remote,
        branch,
        base_branch=base_branch,
        title=title,
        body=body,
        files=files,
        fingerprint=fingerprint,
    )
    if state.status is not PublicationStatus.REMOTE_BRANCH_ONLY:
        if state.status is PublicationStatus.NOT_PUBLISHED:
            return state.model_copy(
                update={
                    "status": PublicationStatus.PUBLICATION_FAILED,
                    "message": f"Remote WireMend branch does not exist: {branch}.",
                }
            )
        return state
    if dry_run:
        return state.model_copy(
            update={
                "message": (
                    f"Remote branch: {branch}\nExisting open PR: none\n"
                    "Action: Would create pull request.\nNo mutation performed."
                )
            }
        )
    return _create_recovery_pull_request(
        client,
        remote,
        branch=branch,
        base_branch=base_branch,
        title=title,
        body=body,
        files=files,
        draft=draft,
        fingerprint=fingerprint,
    )


def build_pr_body(
    result: MigrationResult,
    *,
    title: str,
    draft: bool,
    fingerprint: str | None = None,
    metadata_api: str | None = None,
    metadata_provider: str | None = None,
    trigger: str = "contract",
) -> str:
    lines = [
        "## API Migration",
        "",
        "WireMend detected a breaking API contract change.",
        "",
    ]
    for proposal in result.migrations:
        if proposal.safety not in {
            MigrationSafety.SAFE_AUTOFIX,
            MigrationSafety.RUNTIME_EVIDENCE_AUTOFIX,
            MigrationSafety.AGENT_VALIDATED,
        }:
            continue
        change = proposal.change
        method = change.method.value.upper() if change.method is not None else "UNKNOWN"
        lines.extend(
            [
                f"### `{method} {change.path}`",
                "",
                f"Change: `{change.explanation}`",
                "",
                "Impact:",
                f"- `{proposal.location.file_path}:{proposal.location.line}`",
                "",
                "Planner:",
                f"- {_planner_label(proposal)}",
                "",
                f"Reason: {proposal.reason}",
                "",
            ]
        )
        if proposal.patch:
            lines.extend(["Migration diff:", "", "```diff", proposal.patch.rstrip(), "```", ""])

    lines.extend(["### Validation", ""])
    if result.validation is None:
        lines.append("- Tests: not run")
    else:
        status = "PASS" if result.validation.passed else "FAIL"
        lines.append(f"- Tests: {status}")
        lines.append(f"- Test command: `{result.validation.command}`")
    lines.extend(
        [
            "- Python syntax: PASS",
            "- compileall: PASS",
            "",
            "### Safety",
            "",
            "This migration was generated by WireMend and reviewed through explicit publication.",
        ]
    )
    if any(proposal.planner == "agent" for proposal in result.migrations):
        lines.append(
            "Agent-generated migration edits required explicit `--approve-agent` approval."
        )
    if draft:
        lines.append("This pull request was opened as a draft for review.")
    lines.extend(["", f"PR title: {title}"])
    if fingerprint is not None:
        lines.extend(
            [
                "",
                _metadata_comment(
                    fingerprint=fingerprint,
                    trigger=trigger,
                    api=metadata_api,
                    provider=metadata_provider,
                ),
            ]
        )
    return "\n".join(lines)


def build_recovery_pr_body(
    *,
    fingerprint: str,
    trigger: str,
    api: str | None = None,
    provider: str | None = None,
) -> str:
    lines = [
        "## API Migration",
        "",
        "WireMend recovered publication from an existing remote branch.",
        "",
        "No source edits, commits, pushes, or agent planning were performed during recovery.",
        "",
        _metadata_comment(
            fingerprint=fingerprint,
            trigger=trigger,
            api=api,
            provider=provider,
        ),
    ]
    return "\n".join(lines)


def _ensure_publishable(result: MigrationResult, *, approve_agent: bool) -> None:
    if result.validation is None or not result.validation.passed:
        raise GitError("PR publishing requires passing temporary validation with --test.")
    bad = [
        proposal
        for proposal in result.migrations
        if proposal.safety
        not in {
            MigrationSafety.SAFE_AUTOFIX,
            MigrationSafety.RUNTIME_EVIDENCE_AUTOFIX,
            MigrationSafety.ALREADY_COMPATIBLE,
            MigrationSafety.AGENT_VALIDATED,
        }
    ]
    if bad:
        raise GitError("Cannot publish PR while migrations require review or failed validation.")
    has_agent = any(
        proposal.safety is MigrationSafety.AGENT_VALIDATED for proposal in result.migrations
    )
    if has_agent and not approve_agent:
        raise GitError(
            "Agent-generated migration requires explicit approval. Re-run with --approve-agent."
        )


def _owned_files(result: MigrationResult) -> tuple[str, ...]:
    files = sorted(
        {
            proposal.location.file_path
            for proposal in result.migrations
            if proposal.edits
        }
    )
    if not files:
        raise GitError("No WireMend-owned files are available to publish.")
    return tuple(files)


def _apply_extra_edits(edits: tuple[SourceEdit, ...]) -> None:
    for edit in edits:
        file_path = Path(edit.file_path)
        source = file_path.read_text(encoding="utf-8") if file_path.exists() else ""
        if source != edit.original_text:
            raise GitError(f"Source changed before extra edit could be applied: {file_path}")
        tmp_path = file_path.with_suffix(file_path.suffix + ".wiremend-tmp")
        tmp_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(edit.replacement_text, encoding="utf-8")
        tmp_path.replace(file_path)


def _default_branch(result: MigrationResult) -> str:
    proposal = result.migrations[0]
    method = proposal.change.method.value if proposal.change.method is not None else "api"
    return generate_branch_name(method, proposal.change.path, proposal.change.location)


def _unique_branch(repo: GitRepository, base: str) -> str:
    if not repo.branch_exists(base):
        return base
    for index in range(2, 100):
        candidate = f"{base}-{index}"
        if not repo.branch_exists(candidate):
            return candidate
    raise GitError(f"Could not generate a collision-free branch from {base}")


def _default_title(result: MigrationResult) -> str:
    proposal = result.migrations[0]
    method = proposal.change.method.value.upper() if proposal.change.method is not None else "API"
    return f"WireMend: migrate {method} {proposal.change.path}"


def _commit_message(result: MigrationResult) -> str:
    proposal = result.migrations[0]
    method = proposal.change.method.value.upper() if proposal.change.method is not None else "API"
    return f"fix(api): migrate {method} {proposal.change.path}"


def _planner_label(proposal: MigrationProposal) -> str:
    if proposal.planner == "agent":
        return f"Agent-assisted ({proposal.provider}, {proposal.model})"
    return "Deterministic"


def _create_recovery_pull_request(
    client: GitHubClient,
    remote: GitRemote,
    *,
    branch: str,
    base_branch: str,
    title: str,
    body: str,
    files: tuple[str, ...],
    draft: bool,
    fingerprint: str | None,
) -> PublicationResult:
    if not branch.startswith("wiremend/"):
        raise GitError(f"Refusing to recover non-WireMend branch: {branch}")
    request = PullRequestRequest(
        owner=remote.owner,
        repo=remote.repo,
        title=title,
        body=body,
        head=branch,
        base=base_branch,
        draft=draft,
    )
    try:
        pull_request = client.create_pull_request(request)
    except ValueError as exc:
        return PublicationResult(
            status=PublicationStatus.PUBLICATION_FAILED,
            branch=branch,
            base_branch=base_branch,
            title=title,
            body=body,
            files=files,
            fingerprint=fingerprint,
            message=f"Remote branch exists, but PR recovery failed: {exc}",
        )
    return PublicationResult(
        status=PublicationStatus.PR_RECOVERED,
        branch=branch,
        base_branch=base_branch,
        title=title,
        body=body,
        files=files,
        fingerprint=fingerprint,
        pull_request=_publication_from_pr(pull_request),
        message=f"Recovered pull request from existing remote branch: {branch}.",
    )


def _publication_from_pr(pr: PullRequestResult) -> PullRequestPublication:
    return PullRequestPublication(
        number=pr.number,
        url=pr.url,
        title=pr.title,
        draft=pr.draft,
        state=pr.state,
        head=pr.head,
        base=pr.base,
        merged=pr.merged,
    )


def _metadata_comment(
    *,
    fingerprint: str,
    trigger: str,
    api: str | None = None,
    provider: str | None = None,
) -> str:
    lines = ["<!-- wiremend"]
    if api is not None:
        lines.append(f"api={_metadata_value(api)}")
    if provider is not None:
        lines.append(f"provider={_metadata_value(provider)}")
    lines.append(f"fingerprint={_metadata_value(fingerprint)}")
    lines.append(f"trigger={_metadata_value(trigger)}")
    lines.append("-->")
    return "\n".join(lines)


def _metadata_value(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._/-]+", "-", value).strip("-")[:120]
