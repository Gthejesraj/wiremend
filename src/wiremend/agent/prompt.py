from __future__ import annotations

import json

from wiremend.agent.models import AgentMigrationRequest, AgentMigrationResponse

SYSTEM_INSTRUCTIONS = """You are proposing a minimal API migration.

Do not invent business values.
Do not invent IDs, tokens, credentials, URLs, currencies, timestamps, or user data.
Reuse values only when repository context gives strong evidence.
Make the smallest change necessary.
Do not refactor unrelated code.
Do not alter unrelated files.
If the migration cannot be determined safely, return can_migrate=false.

Return only valid JSON matching this schema:
{
  "can_migrate": true,
  "explanation": "short explanation",
  "assumptions": [],
  "confidence": 0.0,
  "edits": [
    {
      "file": "relative/path.py",
      "expected_original": "exact source text",
      "replacement": "replacement source text",
      "allow_deletion": false
    }
  ],
  "requires_human_input": false,
  "risks": []
}
"""


def build_agent_prompt(request: AgentMigrationRequest) -> str:
    payload = request.model_dump(mode="json")
    return (
        "Plan a safe, minimal migration for this API compatibility issue.\n"
        "Use exact source replacement edits only. If no safe edit is possible, "
        "set can_migrate=false and return no edits.\n\n"
        f"{json.dumps(payload, indent=2, sort_keys=True)}"
    )


def parse_agent_response(text: str) -> AgentMigrationResponse:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f"Agent response was not valid JSON: {exc}"
        raise ValueError(msg) from exc
    return AgentMigrationResponse.model_validate(payload)
