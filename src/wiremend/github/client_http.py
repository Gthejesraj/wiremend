from __future__ import annotations

import json
import urllib.error
import urllib.parse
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
        payload = self._request_json("POST", url, data=body, failure_label="GitHub PR creation")
        return _pull_request_from_payload(payload)

    def find_pull_requests(
        self,
        owner: str,
        repo: str,
        head_branch: str,
        state: str | None = None,
    ) -> list[PullRequestResult]:
        query = urllib.parse.urlencode(
            {
                "head": f"{owner}:{head_branch}",
                "state": state or "all",
            }
        )
        url = f"https://api.github.com/repos/{owner}/{repo}/pulls?{query}"
        payload = self._request_json("GET", url, failure_label="GitHub PR lookup")
        if not isinstance(payload, list):
            raise ValueError("GitHub PR lookup failed: unexpected response shape")
        return [_pull_request_from_payload(item) for item in payload if isinstance(item, dict)]

    def remote_branch_exists(self, owner: str, repo: str, branch: str) -> bool:
        encoded_branch = urllib.parse.quote(branch, safe="")
        url = f"https://api.github.com/repos/{owner}/{repo}/branches/{encoded_branch}"
        try:
            self._request_json("GET", url, failure_label="GitHub branch lookup")
        except _GitHubNotFound:
            return False
        return True

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        data: bytes | None = None,
        failure_label: str,
    ) -> object:
        http_request = urllib.request.Request(
            url,
            data=data,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "User-Agent": "wiremend",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            method=method,
        )
        if data is not None:
            http_request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(http_request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if exc.code == 404:
                raise _GitHubNotFound from exc
            raise ValueError(f"{failure_label} failed with status {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise ValueError(f"{failure_label} failed: {exc.reason}") from exc


class _GitHubNotFound(Exception):
    pass


def _pull_request_from_payload(payload: object) -> PullRequestResult:
    if not isinstance(payload, dict):
        raise ValueError("GitHub PR response had unexpected shape")
    head = payload.get("head")
    base = payload.get("base")
    return PullRequestResult(
        number=int(payload["number"]),
        url=str(payload["html_url"]),
        title=str(payload["title"]),
        draft=bool(payload.get("draft", False)),
        state=str(payload.get("state", "open")),
        head=str(head.get("ref")) if isinstance(head, dict) and head.get("ref") else None,
        base=str(base.get("ref")) if isinstance(base, dict) and base.get("ref") else None,
        merged=payload.get("merged_at") is not None or bool(payload.get("merged", False)),
    )
