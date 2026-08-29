from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import BaseModel, ConfigDict

from wiremend.runtime.clustering import cluster_failures
from wiremend.runtime.models import (
    CaptureMode,
    EvidenceSourceType,
    JsonLike,
    OTelImportCluster,
    OTelImportResult,
    ReplayCapability,
    RuntimeEvidence,
    RuntimeRequest,
    RuntimeResponse,
    SourceLocation,
)
from wiremend.runtime.recorder import append_new_events, load_events
from wiremend.runtime.redaction import REDACTED, SENSITIVE_HEADERS, SENSITIVE_KEYS, safe_body
from wiremend.runtime.source_map import resolve_source_location
from wiremend.runtime.sources import RuntimeEvidenceSource

HTTP_METHOD_KEYS = ("http.request.method", "http.method")
HTTP_URL_KEYS = ("url.full", "http.url")
HTTP_STATUS_KEYS = ("http.response.status_code", "http.status_code")
HTTP_ROUTE_KEYS = ("http.route",)
HOST_KEYS = ("server.address", "net.peer.name")
PORT_KEYS = ("server.port", "net.peer.port")
ERROR_MESSAGE_KEYS = ("wiremend.api.error_message", "exception.message")
ERROR_TYPE_KEYS = ("error.type", "exception.type")
CODE_FILE_KEYS = ("code.file.path",)
CODE_LINE_KEYS = ("code.line.number",)
CODE_FUNCTION_KEYS = ("code.function.name",)
REPLAY_BODY_KEYS = ("wiremend.replay.body",)
REPLAY_METHOD_KEYS = ("wiremend.replay.method",)
REPLAY_PATH_KEYS = ("wiremend.replay.path",)


class OTelSpanRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    trace_id: str | None
    span_id: str | None
    kind: str | int | None
    name: str | None
    attributes: dict[str, object]
    resource_attributes: dict[str, object]
    scope_name: str | None
    start_time_unix_nano: int | None
    end_time_unix_nano: int | None
    status_message: str | None
    status_code: str | None
    events: tuple[dict[str, object], ...] = ()


class OpenTelemetryFileEvidenceSource(RuntimeEvidenceSource):
    def __init__(self, path: Path, *, repo_path: Path | None = None) -> None:
        self.path = path
        self.repo_path = repo_path
        self.warnings: list[str] = []
        self.errors: list[str] = []
        self.spans_seen = 0
        self.http_client_spans = 0
        self.spans_skipped = 0

    def iter_events(self) -> Iterable[RuntimeEvidence]:
        for span in _load_spans(self.path):
            self.spans_seen += 1
            try:
                event = self._event_from_span(span)
            except ValueError as exc:
                self.spans_skipped += 1
                self.warnings.append(str(exc))
                continue
            if event is None:
                self.spans_skipped += 1
                continue
            self.http_client_spans += 1
            yield event

    def _event_from_span(self, span: OTelSpanRecord) -> RuntimeEvidence | None:
        attrs = span.attributes
        method = _string_attr(attrs, HTTP_METHOD_KEYS)
        status = _int_attr(attrs, HTTP_STATUS_KEYS)
        url = _url_from_span(attrs)
        if not _is_http_client_span(span, method, status, url):
            return None
        if method is None:
            raise ValueError("HTTP client span missing method.")
        if status is None:
            raise ValueError("HTTP client span missing HTTP status.")
        if url is None:
            raise ValueError("HTTP client span missing URL.")

        sanitized_url = _sanitize_url(url)
        parsed = urlparse(sanitized_url)
        path = _string_attr(attrs, HTTP_ROUTE_KEYS) or parsed.path or None
        query: dict[str, object] = {
            key: REDACTED if _is_sensitive_key(key) else value
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        }
        error_message = _extract_error_message(span)
        response_body: object = (
            {"error": {"message": error_message}} if error_message is not None else None
        )
        response_body, _truncated = safe_body(
            response_body,
            headers={},
            mode=CaptureMode.SANITIZED,
            max_body_bytes=8192,
            preserve_error_message=True,
        )
        request_body, replay_capability = _request_body_and_replay_capability(attrs)
        source_location = _source_location(span, self.repo_path)
        event_id = _event_id(span, method=method, url=sanitized_url, status=status)
        service_name = _string_attr(span.resource_attributes, ("service.name",))
        provider = _provider_from_url_or_resource(parsed, span.resource_attributes)
        return RuntimeEvidence(
            id=event_id,
            provider=provider,
            request=RuntimeRequest(
                method=method.upper(),
                url=sanitized_url,
                path=path,
                headers={},
                query=query,
                body=request_body,
            ),
            response=RuntimeResponse(
                status_code=status,
                headers={},
                body=response_body,
            ),
            duration_ms=_duration_ms(span),
            timestamp=_timestamp(span),
            source_location=source_location,
            capture_mode=CaptureMode.SANITIZED,
            source_type=EvidenceSourceType.OPENTELEMETRY,
            trace_id=span.trace_id,
            span_id=span.span_id,
            service_name=service_name,
            instrumentation_scope=span.scope_name,
            replay_capability=replay_capability,
        )


def import_otel_file(
    input_path: Path,
    *,
    output_path: Path | None = None,
    repo_path: Path | None = None,
    dry_run: bool = False,
) -> OTelImportResult:
    source = OpenTelemetryFileEvidenceSource(input_path, repo_path=repo_path)
    events = tuple(source.iter_events())
    duplicates = 0
    imported = len(events)
    if output_path is not None and not dry_run:
        before_ids = (
            {event.id for event in load_events(output_path)} if output_path.exists() else set()
        )
        imported = append_new_events(output_path, events)
        duplicates = sum(1 for event in events if event.id in before_ids)
    failures = sum(1 for event in events if event.response.status_code >= 400)
    clusters = tuple(
        OTelImportCluster(
            method=cluster.method,
            path=cluster.endpoint,
            status=cluster.status_code,
            classification=cluster.classification,
            error_signature=cluster.error_signature,
            count=cluster.occurrences,
            historical_successes=cluster.historical_successes,
            source_location=cluster.source_location,
        )
        for cluster in cluster_failures(events)
    )
    return OTelImportResult(
        input=str(input_path),
        output=str(output_path) if output_path is not None else None,
        dry_run=dry_run,
        spans_seen=source.spans_seen,
        http_client_spans=source.http_client_spans,
        events_imported=0 if dry_run else imported,
        duplicates_skipped=duplicates,
        spans_skipped=source.spans_skipped,
        failures=failures,
        clusters=clusters,
        warnings=tuple(source.warnings),
        errors=tuple(source.errors),
    )


def _load_spans(path: Path) -> tuple[OTelSpanRecord, ...]:
    if not path.exists():
        raise ValueError(f"OpenTelemetry input file does not exist: {path}")
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError(f"OpenTelemetry input file is empty: {path}")
    try:
        payload = json.loads(text)
        raw_spans = _spans_from_payload(payload)
    except json.JSONDecodeError:
        raw_spans = []
        for line_number, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                raw_spans.extend(_spans_from_payload(json.loads(stripped)))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON on line {line_number}: {exc}") from exc
    if not raw_spans:
        raise ValueError("OpenTelemetry input contained no spans.")
    return tuple(raw_spans)


def _spans_from_payload(payload: object) -> list[OTelSpanRecord]:
    if isinstance(payload, dict) and "resourceSpans" in payload:
        return _spans_from_otlp(payload)
    if isinstance(payload, list):
        spans: list[OTelSpanRecord] = []
        for item in payload:
            spans.extend(_spans_from_payload(item))
        return spans
    if isinstance(payload, dict):
        return [_span_from_dict(payload, {}, None)]
    return []


def _spans_from_otlp(payload: Mapping[str, object]) -> list[OTelSpanRecord]:
    spans: list[OTelSpanRecord] = []
    for resource_span in _list(payload.get("resourceSpans")):
        if not isinstance(resource_span, Mapping):
            continue
        resource = resource_span.get("resource")
        resource_attrs = (
            _attributes_from_otlp(resource.get("attributes"))
            if isinstance(resource, Mapping)
            else {}
        )
        for scope_span in _list(resource_span.get("scopeSpans")):
            if not isinstance(scope_span, Mapping):
                continue
            scope = scope_span.get("scope")
            scope_name = (
                str(scope.get("name")) if isinstance(scope, Mapping) and scope.get("name") else None
            )
            for span in _list(scope_span.get("spans")):
                if isinstance(span, Mapping):
                    spans.append(_span_from_dict(span, resource_attrs, scope_name))
    return spans


def _span_from_dict(
    payload: Mapping[str, object],
    resource_attrs: dict[str, object],
    scope_name: str | None,
) -> OTelSpanRecord:
    attrs = _attributes(payload.get("attributes"))
    events: list[dict[str, object]] = []
    for event in _list(payload.get("events")):
        if isinstance(event, Mapping):
            events.append(
                {
                    "name": str(event.get("name") or ""),
                    "attributes": _attributes(event.get("attributes")),
                }
            )
    status = payload.get("status")
    status_message = None
    status_code = None
    if isinstance(status, Mapping):
        message = status.get("message") or status.get("description")
        status_message = str(message) if message is not None else None
        code = status.get("code")
        status_code = str(code) if code is not None else None
    return OTelSpanRecord(
        trace_id=_optional_str(payload.get("traceId") or payload.get("trace_id")),
        span_id=_optional_str(payload.get("spanId") or payload.get("span_id")),
        kind=_span_kind(payload.get("kind")),
        name=_optional_str(payload.get("name")),
        attributes=attrs,
        resource_attributes=resource_attrs,
        scope_name=scope_name or _optional_str(payload.get("scope_name")),
        start_time_unix_nano=_optional_int(
            payload.get("startTimeUnixNano") or payload.get("start_time_unix_nano")
        ),
        end_time_unix_nano=_optional_int(
            payload.get("endTimeUnixNano") or payload.get("end_time_unix_nano")
        ),
        status_message=status_message or _optional_str(payload.get("status_message")),
        status_code=status_code or _optional_str(payload.get("status_code")),
        events=tuple(events),
    )


def _attributes(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return {str(key): _sanitize_attribute_value(key, item) for key, item in value.items()}
    return _attributes_from_otlp(value)


def _attributes_from_otlp(value: object) -> dict[str, object]:
    attrs: dict[str, object] = {}
    for item in _list(value):
        if not isinstance(item, Mapping) or "key" not in item:
            continue
        key = str(item["key"])
        attrs[key] = _sanitize_attribute_value(key, _otlp_value(item.get("value")))
    return attrs


def _otlp_value(value: object) -> object:
    if not isinstance(value, Mapping):
        return value
    for key in (
        "stringValue",
        "intValue",
        "doubleValue",
        "boolValue",
        "bytesValue",
    ):
        if key in value:
            return value[key]
    if "arrayValue" in value and isinstance(value["arrayValue"], Mapping):
        return [_otlp_value(item) for item in _list(value["arrayValue"].get("values"))]
    if "kvlistValue" in value and isinstance(value["kvlistValue"], Mapping):
        return _attributes_from_otlp(value["kvlistValue"].get("values"))
    return value


def _sanitize_attribute_value(key: object, value: object) -> object:
    key_text = str(key).lower()
    if key_text in SENSITIVE_HEADERS or _is_sensitive_key(key_text):
        return REDACTED
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, Mapping):
        return {
            str(item_key): _sanitize_attribute_value(item_key, item_value)
            for item_key, item_value in value.items()
        }
    if isinstance(value, list | tuple):
        return [_sanitize_attribute_value(key, item) for item in value]
    return value


def _is_http_client_span(
    span: OTelSpanRecord,
    method: str | None,
    status: int | None,
    url: str | None,
) -> bool:
    kind = span.kind
    if isinstance(kind, int) and kind != 3:
        return False
    if isinstance(kind, str):
        normalized = kind.upper()
        if normalized in {"SPAN_KIND_SERVER", "SERVER", "2", "SPAN_KIND_INTERNAL", "INTERNAL", "1"}:
            return False
        if normalized not in {"SPAN_KIND_CLIENT", "CLIENT", "3"}:
            return False
    return method is not None and status is not None and url is not None


def _url_from_span(attrs: Mapping[str, object]) -> str | None:
    url = _string_attr(attrs, HTTP_URL_KEYS)
    if url is not None:
        return url
    host = _string_attr(attrs, HOST_KEYS)
    if host is None:
        return None
    port = _int_attr(attrs, PORT_KEYS)
    route = _string_attr(attrs, HTTP_ROUTE_KEYS) or "/"
    netloc = f"{host}:{port}" if port is not None else host
    return urlunparse(("https", netloc, route, "", "", ""))


def _extract_error_message(span: OTelSpanRecord) -> str | None:
    explicit = _string_attr(span.attributes, ("wiremend.api.error_message",))
    if explicit:
        return _redact_text(explicit)
    for event in span.events:
        if event.get("name") != "exception":
            continue
        attrs = event.get("attributes")
        if isinstance(attrs, Mapping):
            message = _string_attr(attrs, ERROR_MESSAGE_KEYS)
            if message:
                return _redact_text(message)
    message = _string_attr(span.attributes, ERROR_MESSAGE_KEYS)
    if message:
        return _redact_text(message)
    if span.status_message:
        return _redact_text(span.status_message)
    error_type = _string_attr(span.attributes, ERROR_TYPE_KEYS)
    return _redact_text(error_type) if error_type else None


def _request_body_and_replay_capability(
    attrs: Mapping[str, object],
) -> tuple[JsonLike, ReplayCapability]:
    body = attrs.get(REPLAY_BODY_KEYS[0])
    if body is None:
        return None, ReplayCapability.UNAVAILABLE_INSUFFICIENT_EVIDENCE
    replay_method = _string_attr(attrs, REPLAY_METHOD_KEYS)
    replay_path = _string_attr(attrs, REPLAY_PATH_KEYS)
    if replay_method is None or replay_path is None:
        return None, ReplayCapability.BLOCKED_UNSAFE
    safe, _truncated = safe_body(
        body,
        headers={},
        mode=CaptureMode.SANITIZED,
        max_body_bytes=8192,
        preserve_error_message=False,
    )
    serialized = json.dumps(safe, sort_keys=True)
    if REDACTED in serialized:
        return safe, ReplayCapability.BLOCKED_UNSAFE
    return safe, ReplayCapability.AVAILABLE


def _span_kind(value: object) -> str | int | None:
    if isinstance(value, str | int):
        return value
    return None


def _source_location(span: OTelSpanRecord, repo_path: Path | None) -> SourceLocation | None:
    if repo_path is None:
        return None
    direct = _direct_source_location(span.attributes, repo_path)
    if direct is not None:
        return direct
    endpoint = urlparse(_url_from_span(span.attributes) or "").path
    return _source_location_from_endpoint(repo_path, endpoint)


def _direct_source_location(
    attrs: Mapping[str, object],
    repo_path: Path,
) -> SourceLocation | None:
    file_value = _string_attr(attrs, CODE_FILE_KEYS)
    line = _int_attr(attrs, CODE_LINE_KEYS)
    if file_value is None or line is None:
        return None
    root = repo_path.resolve()
    file_path = Path(file_value)
    if file_path.is_absolute():
        try:
            relative = file_path.resolve().relative_to(root)
        except ValueError:
            return None
    else:
        relative = file_path
    location = SourceLocation(
        file_path=str(relative),
        line=line,
        function=_string_attr(attrs, CODE_FUNCTION_KEYS),
    )
    try:
        resolve_source_location(root, location)
    except ValueError:
        return None
    return location


def _source_location_from_endpoint(repo_path: Path, endpoint: str) -> SourceLocation | None:
    if not endpoint:
        return None
    matches: list[SourceLocation] = []
    for path in repo_path.rglob("*.py"):
        if any(part in {".git", ".venv", ".wiremend", "__pycache__"} for part in path.parts):
            continue
        try:
            relative = path.resolve().relative_to(repo_path.resolve())
        except ValueError:
            continue
        text = path.read_text(encoding="utf-8")
        if endpoint not in text:
            continue
        line = next(
            index
            for index, line_text in enumerate(text.splitlines(), start=1)
            if endpoint in line_text
        )
        location = SourceLocation(file_path=str(relative), line=line)
        try:
            resolve_source_location(repo_path, location)
        except ValueError:
            continue
        matches.append(location)
    return matches[0] if len(matches) == 1 else None


def _event_id(span: OTelSpanRecord, *, method: str, url: str, status: int) -> str:
    if span.trace_id and span.span_id:
        return f"otel:{span.trace_id}:{span.span_id}"
    payload = json.dumps(
        {
            "method": method.upper(),
            "url": url,
            "status": status,
            "start": span.start_time_unix_nano,
            "end": span.end_time_unix_nano,
            "error": _extract_error_message(span),
        },
        sort_keys=True,
    )
    return "otel:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _duration_ms(span: OTelSpanRecord) -> float | None:
    if span.start_time_unix_nano is None or span.end_time_unix_nano is None:
        return None
    return max(0.0, (span.end_time_unix_nano - span.start_time_unix_nano) / 1_000_000)


def _timestamp(span: OTelSpanRecord) -> datetime:
    if span.start_time_unix_nano is None:
        return datetime.now(UTC)
    return datetime.fromtimestamp(span.start_time_unix_nano / 1_000_000_000, tz=UTC)


def _provider_from_url_or_resource(
    parsed_url: Any,
    resource_attrs: Mapping[str, object],
) -> str | None:
    service = _string_attr(resource_attrs, ("service.name",))
    if service:
        return service
    host = getattr(parsed_url, "hostname", None)
    return str(host) if host else None


def _string_attr(attrs: Mapping[str, object], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = attrs.get(key)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, int | float):
            return str(value)
    return None


def _int_attr(attrs: Mapping[str, object], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        value = attrs.get(key)
        parsed = _optional_int(value)
        if parsed is not None:
            return parsed
    return None


def _optional_str(value: object) -> str | None:
    return str(value) if value is not None else None


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _sanitize_url(url: str) -> str:
    parsed = urlparse(url)
    query = urlencode(
        [
            (key, REDACTED if _is_sensitive_key(key) else _redact_text(value))
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        ]
    )
    return urlunparse(parsed._replace(query=query))


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower().replace("-", "_")
    return lowered in SENSITIVE_KEYS or any(token in lowered for token in SENSITIVE_KEYS)


def _redact_text(value: str) -> str:
    text = re.sub(r"Bearer\s+[A-Za-z0-9._~+/=-]+", f"Bearer {REDACTED}", value)
    text = re.sub(r"sk-[A-Za-z0-9_-]+", REDACTED, text)
    return text


def _list(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []
