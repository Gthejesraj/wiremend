from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable

from wiremend.runtime.models import (
    FailureClassification,
    RuntimeDriftCandidate,
    RuntimeEvidence,
)

_DRIFT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?:unknown|unsupported|unexpected)\s+(?:parameter|field)[:\s]+['\"]?(?P<name>[A-Za-z_][\w-]*)",
            re.IGNORECASE,
        ),
        "Provider explicitly rejected a named request parameter.",
    ),
    (
        re.compile(
            r"(?:missing|required)\s+(?:required\s+)?(?:field|parameter)\s+['\"]?(?P<name>[A-Za-z_][\w-]*)",
            re.IGNORECASE,
        ),
        "Provider explicitly reported a named missing request field.",
    ),
    (
        re.compile(
            r"(?P<name>[A-Za-z_][\w-]*)\s+is\s+not\s+supported\s+for\s+model",
            re.IGNORECASE,
        ),
        "Provider explicitly rejected a named parameter for this model.",
    ),
    (
        re.compile(
            r"(?P<name>[A-Za-z_][\w-]*)\s+is\s+no\s+longer\s+supported",
            re.IGNORECASE,
        ),
        "Provider explicitly reported a no-longer-supported parameter.",
    ),
)


def classify_evidence(evidence: RuntimeEvidence) -> RuntimeDriftCandidate | None:
    if evidence.response.status_code < 400:
        return None
    classification, confidence, reason, parameter = classify_failure(evidence)
    error_message = extract_error_message(evidence.response.body)
    signature = error_signature(error_message or f"http-{evidence.response.status_code}")
    fingerprint = runtime_fingerprint(
        provider=evidence.provider,
        method=evidence.request.method,
        endpoint=evidence.request.path or evidence.request.url,
        classification=classification,
        error_signature=signature,
    )
    return RuntimeDriftCandidate(
        evidence_id=evidence.id,
        provider=evidence.provider,
        endpoint=evidence.request.path or evidence.request.url,
        method=evidence.request.method,
        status_code=evidence.response.status_code,
        classification=classification,
        confidence=confidence,
        reason=reason,
        error_message=error_message,
        error_signature=signature,
        suggested_parameter=parameter,
        source_location=evidence.source_location,
        fingerprint=fingerprint,
    )


def classify_failures(events: Iterable[RuntimeEvidence]) -> tuple[RuntimeDriftCandidate, ...]:
    candidates = [candidate for event in events if (candidate := classify_evidence(event))]
    return tuple(candidates)


def classify_failure(
    evidence: RuntimeEvidence,
) -> tuple[FailureClassification, float, str, str | None]:
    status = evidence.response.status_code
    if status == 401:
        return FailureClassification.AUTHENTICATION, 0.95, "HTTP 401 authentication failure.", None
    if status == 403:
        return FailureClassification.PERMISSION, 0.95, "HTTP 403 permission failure.", None
    if status == 404:
        return FailureClassification.NOT_FOUND, 0.85, "HTTP 404 not found failure.", None
    if status == 429:
        return FailureClassification.RATE_LIMIT, 0.95, "HTTP 429 rate limit failure.", None
    if 500 <= status <= 599:
        return FailureClassification.SERVER_ERROR, 0.9, "HTTP 5xx server failure.", None
    if status == 0:
        return FailureClassification.NETWORK_ERROR, 0.8, "Network request failed.", None
    if status == 400:
        message = extract_error_message(evidence.response.body) or ""
        for pattern, reason in _DRIFT_PATTERNS:
            if match := pattern.search(message):
                return FailureClassification.CONTRACT_MISMATCH, 0.92, reason, match.group("name")
        return (
            FailureClassification.INVALID_REQUEST,
            0.55,
            "HTTP 400 did not contain an explicit contract-drift signal.",
            None,
        )
    return FailureClassification.UNKNOWN, 0.3, f"HTTP {status} failure.", None


def extract_error_message(body: object) -> str | None:
    if isinstance(body, str):
        return body
    if isinstance(body, dict):
        message = body.get("message")
        if isinstance(message, str):
            return message
        error = body.get("error")
        if isinstance(error, dict):
            nested_message = error.get("message")
            if isinstance(nested_message, str):
                return nested_message
        for value in body.values():
            if isinstance(value, dict | list):
                nested = extract_error_message(value)
                if nested:
                    return nested
    if isinstance(body, list):
        for item in body:
            nested = extract_error_message(item)
            if nested:
                return nested
    return None


def error_signature(message: str) -> str:
    normalized = message.lower()
    normalized = re.sub(r"['\"][^'\"]+['\"]", "<value>", normalized)
    normalized = re.sub(r"\b\d+(?:\.\d+)?\b", "<number>", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized[:160]


def runtime_fingerprint(
    *,
    provider: str | None,
    method: str,
    endpoint: str,
    classification: FailureClassification,
    error_signature: str,
) -> str:
    payload = json.dumps(
        {
            "provider": provider,
            "method": method.upper(),
            "endpoint": endpoint,
            "classification": classification.value,
            "error_signature": error_signature,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]
