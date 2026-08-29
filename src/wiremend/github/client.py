from __future__ import annotations

from typing import Protocol

from wiremend.github.models import PullRequestRequest, PullRequestResult


class GitHubClient(Protocol):
    def create_pull_request(self, request: PullRequestRequest) -> PullRequestResult: ...

    def find_pull_requests(
        self,
        owner: str,
        repo: str,
        head_branch: str,
        state: str | None = None,
    ) -> list[PullRequestResult]: ...

    def remote_branch_exists(self, owner: str, repo: str, branch: str) -> bool: ...
