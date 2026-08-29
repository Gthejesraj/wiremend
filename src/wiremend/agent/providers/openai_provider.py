from __future__ import annotations

import importlib
import os
from typing import Any

from wiremend.agent.models import AgentMigrationRequest, AgentMigrationResponse
from wiremend.agent.prompt import (
    SYSTEM_INSTRUCTIONS,
    build_agent_prompt,
    parse_agent_response,
)

DEFAULT_OPENAI_MODEL = "gpt-5.1"


class OpenAIAgentProvider:
    def __init__(self, model: str | None = None, timeout: float = 60.0) -> None:
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            msg = "OPENAI_API_KEY is required when using --provider openai."
            raise ValueError(msg)
        try:
            openai_module = importlib.import_module("openai")
        except ImportError as exc:
            msg = "OpenAI provider requires installing WireMend with the 'openai' extra."
            raise ValueError(msg) from exc

        openai_client = openai_module.OpenAI
        self._client: Any = openai_client(api_key=api_key, timeout=timeout)
        self._model = model or DEFAULT_OPENAI_MODEL

    @property
    def provider_name(self) -> str:
        return "openai"

    @property
    def model_name(self) -> str:
        return self._model

    def plan_migration(self, request: AgentMigrationRequest) -> AgentMigrationResponse:
        response = self._client.responses.create(
            model=self._model,
            instructions=SYSTEM_INSTRUCTIONS,
            input=build_agent_prompt(request),
        )
        return parse_agent_response(response.output_text)
