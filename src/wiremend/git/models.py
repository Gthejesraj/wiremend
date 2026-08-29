from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class GitRemote(BaseModel):
    model_config = ConfigDict(frozen=True)

    owner: str
    repo: str
    url: str


class GitCommandResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    args: tuple[str, ...]
    stdout: str
    stderr: str
    return_code: int
