from __future__ import annotations

import json
from pathlib import Path

from wiremend.runtime.classifier import extract_error_message
from wiremend.runtime.models import ExpectedFailure, ReplayCassette, ReplayRequest, RuntimeEvidence
from wiremend.runtime.redaction import redact_headers, sanitize_for_cassette


def cassette_from_evidence(evidence: RuntimeEvidence) -> ReplayCassette:
    return ReplayCassette(
        method=evidence.request.method,
        url=evidence.request.url,
        request=ReplayRequest(
            headers=_replay_headers(evidence.request.headers),
            body=sanitize_for_cassette(evidence.request.body),
        ),
        expected_failure=ExpectedFailure(
            status=evidence.response.status_code,
            contains=extract_error_message(evidence.response.body),
        ),
        source_location=evidence.source_location,
    )


def read_cassette(path: Path) -> ReplayCassette:
    return ReplayCassette.model_validate_json(path.read_text(encoding="utf-8"))


def write_cassette(path: Path, cassette: ReplayCassette) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(cassette.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def cassette_without_parameter(cassette: ReplayCassette, parameter: str) -> ReplayCassette:
    body = cassette.request.body
    if not isinstance(body, dict) or parameter not in body:
        return cassette
    updated = dict(body)
    updated.pop(parameter)
    return cassette.model_copy(
        update={"request": cassette.request.model_copy(update={"body": updated})}
    )


def _replay_headers(headers: dict[str, str]) -> dict[str, str]:
    redacted = redact_headers(headers)
    return {key: value for key, value in redacted.items() if value != "[REDACTED]"}
