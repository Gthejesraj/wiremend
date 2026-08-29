from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    provider: str = "openai"
    model: str | None = None


class PullRequestConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    draft: bool = True


class RuntimeReplayConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1")


class OpenTelemetryEvidenceSourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False


class RuntimeEvidenceSourcesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opentelemetry: OpenTelemetryEvidenceSourceConfig = Field(
        default_factory=OpenTelemetryEvidenceSourceConfig
    )


class RuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    events: Path = Path(".wiremend/runtime/events.jsonl")
    capture_mode: str = "structure"
    replay: RuntimeReplayConfig = Field(default_factory=RuntimeReplayConfig)
    evidence_sources: RuntimeEvidenceSourcesConfig = Field(
        default_factory=RuntimeEvidenceSourcesConfig
    )


class ApiMonitorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec_url: str
    snapshot: Path
    test_command: str | None = None
    agent: AgentConfig = Field(default_factory=AgentConfig)
    pull_request: PullRequestConfig = Field(default_factory=PullRequestConfig)


class WireMendConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    apis: dict[str, ApiMonitorConfig] = Field(default_factory=dict)
    runtime: RuntimeConfig | None = None


def load_config(path: Path) -> WireMendConfig:
    if not path.exists():
        raise ValueError(f"WireMend config does not exist: {path}")
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"Could not parse WireMend config {path}: {exc}") from exc
    try:
        config = WireMendConfig.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(f"Invalid WireMend config {path}: {exc}") from exc
    if config.version != 1:
        raise ValueError(f"Unsupported WireMend config version: {config.version}")
    return config


def default_config_text() -> str:
    return """version: 1

apis:
  payments:
    spec_url: https://api.example.com/openapi.json
    snapshot: .wiremend/specs/payments.json

    test_command: pytest -q

    agent:
      enabled: false

    pull_request:
      enabled: true
      draft: true

runtime:
  enabled: true
  events: .wiremend/runtime/events.jsonl
  capture_mode: structure
  evidence_sources:
    opentelemetry:
      enabled: false
  replay:
    allowed_hosts:
      - localhost
      - 127.0.0.1
"""


def default_github_actions_workflow() -> str:
    return """name: WireMend API Watch

on:
  schedule:
    - cron: "0 */6 * * *"
  workflow_dispatch:

permissions:
  contents: write
  pull-requests: write

jobs:
  wiremend:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: python -m pip install -e '.[openai]'
      - run: wiremend watch --config wiremend.yaml
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
"""
