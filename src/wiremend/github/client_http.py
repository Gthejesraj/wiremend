from __future__ import annotations

import json
import urllib.error
import urllib.request

from wiremend.github.models import PullRequestRequest, PullRequestResult


class TokenGitHubClient:
    def __init__(self, token: str) -> None:
        self._token = token

    def create_pull_request(self, request: PullRequestRequest) -> PullRequestResult:
        url = f"https://api.github.com/repos/{request.owner}/{request.repo}/pulls"
        body = json.dumps(
            {
                "title": request.title,
                "body": request.body,
                "head": request.head,
                "base": request.base,
                "draft": request.draft,
            }
        ).encode("utf-8")
        http_request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "User-Agent": "wiremend",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(http_request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise ValueError(f"GitHub PR creation failed with status {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise ValueError(f"GitHub PR creation failed: {exc.reason}") from exc

        return PullRequestResult(
            number=int(payload["number"]),
            url=str(payload["html_url"]),
            title=str(payload["title"]),
            draft=bool(payload.get("draft", False)),
        )
