from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class PullRequestRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    owner: str
    repo: str
    title: str
    body: str
    head: str
    base: str
    draft: bool = False


class PullRequestResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    number: int
    url: str
    title: str
    draft: bool
    state: str = "open"
    head: str | None = None
    base: str | None = None
    merged: bool = False
