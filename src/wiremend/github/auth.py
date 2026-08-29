from __future__ import annotations

import os


def github_token_from_env() -> str:
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise ValueError("GITHUB_TOKEN is required to create a GitHub pull request.")
    return token
