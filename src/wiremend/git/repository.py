from __future__ import annotations

import re
import subprocess
from pathlib import Path

from wiremend.git.errors import GitError
from wiremend.git.models import GitCommandResult, GitRemote


class GitRepository:
    def __init__(self, path: Path) -> None:
        self.path = path.resolve()

    def run(self, args: list[str], *, check: bool = True) -> GitCommandResult:
        completed = subprocess.run(
            ["git", *args],
            cwd=self.path,
            capture_output=True,
            text=True,
            check=False,
        )
        result = GitCommandResult(
            args=tuple(args),
            stdout=completed.stdout.strip(),
            stderr=completed.stderr.strip(),
            return_code=completed.returncode,
        )
        if check and completed.returncode != 0:
            raise GitError(result.stderr or result.stdout or f"git {' '.join(args)} failed")
        return result

    def validate_repository(self) -> None:
        result = self.run(["rev-parse", "--show-toplevel"], check=False)
        if result.return_code != 0:
            raise GitError("Repository path is not a Git repository.")
        if Path(result.stdout).resolve() != self.path:
            raise GitError("PR publishing must run from the Git repository root.")
        self.run(["rev-parse", "HEAD"])

    def current_branch(self) -> str:
        return self.run(["branch", "--show-current"]).stdout

    def head_sha(self) -> str:
        return self.run(["rev-parse", "HEAD"]).stdout

    def status_porcelain(self) -> list[str]:
        output = self.run(["status", "--porcelain"]).stdout
        return [line for line in output.splitlines() if line]

    def ensure_clean(self) -> None:
        status = self.status_porcelain()
        if status:
            details = "\n".join(status)
            raise GitError(f"Repository contains unrelated local changes:\n{details}")

    def remote(self, name: str = "origin") -> GitRemote:
        result = self.run(["remote", "get-url", name], check=False)
        if result.return_code != 0 or not result.stdout:
            raise GitError("No Git remote named 'origin' is configured.")
        remote = parse_github_remote(result.stdout)
        if remote is None:
            raise GitError("PR publishing is currently supported only for GitHub repositories.")
        return remote

    def branch_exists(self, branch: str) -> bool:
        return self.run(["rev-parse", "--verify", branch], check=False).return_code == 0

    def create_branch(self, branch: str) -> None:
        self.run(["switch", "-c", branch])

    def switch(self, branch: str) -> None:
        self.run(["switch", branch])

    def stage_files(self, files: tuple[str, ...]) -> None:
        for file in files:
            if Path(file).is_absolute() or ".." in Path(file).parts:
                raise GitError(f"Refusing to stage unsafe path: {file}")
            self.run(["add", "--", file])

    def staged_files(self) -> tuple[str, ...]:
        output = self.run(["diff", "--cached", "--name-only"]).stdout
        return tuple(line for line in output.splitlines() if line)

    def commit(self, message: str) -> str:
        self.run(["commit", "-m", message])
        return self.head_sha()

    def push(self, branch: str, remote: str = "origin") -> None:
        self.run(["push", "-u", remote, branch])


def parse_github_remote(url: str) -> GitRemote | None:
    patterns = (
        r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+?)(?:\.git)?/?$",
        r"^git@github\.com:(?P<owner>[^/]+)/(?P<repo>[^/]+?)(?:\.git)?$",
        r"^ssh://git@github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+?)(?:\.git)?/?$",
    )
    for pattern in patterns:
        match = re.match(pattern, url)
        if match:
            return GitRemote(
                owner=match.group("owner"),
                repo=match.group("repo"),
                url=url,
            )
    return None


def generate_branch_name(method: str, path: str, location: str | None) -> str:
    raw = f"wiremend/{method.lower()}-{path.strip('/')}-{location or 'migration'}"
    branch = re.sub(r"[^A-Za-z0-9._/-]+", "-", raw).strip("-/").lower()
    branch = re.sub(r"-+", "-", branch).replace("//", "/")
    return branch[:80].rstrip(".-/") or "wiremend/api-migration"
