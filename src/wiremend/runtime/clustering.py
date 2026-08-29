from __future__ import annotations

from collections import defaultdict

from wiremend.runtime.classifier import classify_evidence
from wiremend.runtime.models import RuntimeDriftCandidate, RuntimeEvidence, RuntimeFailureCluster
from wiremend.runtime.redaction import normalize_structure


def cluster_failures(events: tuple[RuntimeEvidence, ...]) -> tuple[RuntimeFailureCluster, ...]:
    successes: dict[tuple[object, ...], int] = defaultdict(int)
    groups: dict[
        tuple[object, ...],
        list[tuple[RuntimeEvidence, RuntimeDriftCandidate]],
    ] = defaultdict(list)

    for event in events:
        shape_key = _shape_key(event)
        if 200 <= event.response.status_code < 400:
            successes[shape_key] += 1
            continue
        candidate = classify_evidence(event)
        if candidate is None:
            continue
        key = (
            *shape_key,
            event.response.status_code,
            candidate.error_signature,
            candidate.classification.value,
        )
        groups[key].append((event, candidate))

    clusters: list[RuntimeFailureCluster] = []
    for _key, grouped in sorted(groups.items(), key=lambda item: str(item[0])):
        event, candidate = grouped[0]
        shape_key = _shape_key(event)
        clusters.append(
            RuntimeFailureCluster(
                provider=event.provider,
                endpoint=event.request.path or event.request.url,
                method=event.request.method,
                status_code=event.response.status_code,
                classification=candidate.classification,
                error_signature=candidate.error_signature,
                fingerprint=candidate.fingerprint,
                occurrences=len(grouped),
                historical_successes=successes[shape_key],
                source_location=candidate.source_location,
                candidate=candidate,
            )
        )
    return tuple(clusters)


def _shape_key(event: RuntimeEvidence) -> tuple[object, ...]:
    body = normalize_structure(event.request.body)
    return (
        event.provider,
        event.request.method,
        event.request.path or event.request.url,
        str(body),
    )
