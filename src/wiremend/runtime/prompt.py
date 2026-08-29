from __future__ import annotations

import json

from wiremend.runtime.models import RuntimeDriftCandidate, RuntimeEvidence

RUNTIME_SYSTEM_INSTRUCTIONS = """You are repairing an API integration from runtime evidence.

Do not invent business values.
Do not invent credentials.
Do not assume the provider documentation changed.
Use only the supplied sanitized runtime evidence and repository context.
Make the smallest source change possible.
If the evidence is insufficient, return can_migrate=false.
Return only structured JSON using exact replacement edits.
"""


def build_runtime_agent_prompt(
    candidate: RuntimeDriftCandidate,
    evidence: RuntimeEvidence,
    surrounding_source: str,
) -> str:
    payload = {
        "candidate": candidate.model_dump(mode="json"),
        "runtime_evidence": evidence.model_dump(mode="json"),
        "surrounding_source": surrounding_source,
    }
    return (
        "Plan a safe, minimal migration from sanitized runtime failure evidence.\n"
        "If no safe edit is possible, set can_migrate=false and return no edits.\n\n"
        f"{json.dumps(payload, indent=2, sort_keys=True)}"
    )
