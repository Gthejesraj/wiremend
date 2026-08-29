from __future__ import annotations

from typing import Protocol

from wiremend.github.models import PullRequestRequest, PullRequestResult


class GitHubClient(Protocol):
    def create_pull_request(self, request: PullRequestRequest) -> PullRequestResult: ...
