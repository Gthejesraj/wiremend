from __future__ import annotations

import json
import sys
from pathlib import Path

from typer.testing import CliRunner

from wiremend.cli import app
from wiremend.migration.workspace import validate_proposals_in_workspace
from wiremend.monitoring.config import WireMendConfig
from wiremend.runtime.classifier import classify_evidence
from wiremend.runtime.clustering import cluster_failures
from wiremend.runtime.models import (
    EvidenceSourceType,
    FailureClassification,
    ReplayCapability,
    SourceLocation,
)
from wiremend.runtime.otel import OpenTelemetryFileEvidenceSource, import_otel_file
from wiremend.runtime.planner import plan_runtime_migration
from wiremend.runtime.recorder import load_events
from wiremend.runtime.sources import JsonlRuntimeEvidenceSource, RuntimeEvidenceSource


def test_native_jsonl_evidence_source_still_works(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_text(_event_line("native", status=400), encoding="utf-8")
    source: RuntimeEvidenceSource = JsonlRuntimeEvidenceSource(path)

    events = tuple(source.iter_events())

    assert len(events) == 1
    assert events[0].source_type is EvidenceSourceType.WIREMEND_CAPTURE


def test_otel_source_conforms_and_preserves_provenance(tmp_path: Path) -> None:
    repo, line = _runtime_repo(tmp_path)
    traces = _write_otlp(tmp_path / "traces.json", [_span("trace-a", "span-a", line=line)])
    source: RuntimeEvidenceSource = OpenTelemetryFileEvidenceSource(traces, repo_path=repo)

    events = tuple(source.iter_events())

    assert len(events) == 1
    assert events[0].source_type is EvidenceSourceType.OPENTELEMETRY
    assert events[0].trace_id == "trace-a"
    assert events[0].span_id == "span-a"
    assert events[0].service_name == "demo-client"
    assert events[0].instrumentation_scope == "opentelemetry-instrumentation-requests"


def test_valid_otlp_json_multiple_resources_and_scope_spans(tmp_path: Path) -> None:
    traces = tmp_path / "traces.json"
    payload = {
        "resourceSpans": [
            _resource_span([_scope_span([_span("trace-a", "span-a")])]),
            _resource_span([_scope_span([_span("trace-b", "span-b")])], service="other-client"),
        ]
    }
    traces.write_text(json.dumps(payload), encoding="utf-8")

    result = import_otel_file(traces, dry_run=True)

    assert result.spans_seen == 2
    assert result.http_client_spans == 2
    assert result.events_imported == 0
    assert result.failures == 2


def test_json_lines_span_like_records_are_supported(tmp_path: Path) -> None:
    traces = tmp_path / "traces.jsonl"
    traces.write_text(
        json.dumps(_flat_span("trace-a", "span-a", status=200)) + "\n"
        + json.dumps(_flat_span("trace-b", "span-b", status=400)),
        encoding="utf-8",
    )

    events = tuple(OpenTelemetryFileEvidenceSource(traces).iter_events())

    assert len(events) == 2
    assert events[0].response.status_code == 200
    assert events[1].response.status_code == 400


def test_client_http_span_imported_and_server_internal_ignored(tmp_path: Path) -> None:
    traces = _write_otlp(
        tmp_path / "traces.json",
        [
            _span("trace-a", "span-a", kind="SPAN_KIND_CLIENT"),
            _span("trace-b", "span-b", kind="SPAN_KIND_SERVER"),
            _span("trace-c", "span-c", kind="SPAN_KIND_INTERNAL"),
        ],
    )

    result = import_otel_file(traces, dry_run=True)

    assert result.spans_seen == 3
    assert result.http_client_spans == 1
    assert result.spans_skipped == 2


def test_old_and_new_http_semantic_convention_keys(tmp_path: Path) -> None:
    old = _flat_span(
        "trace-old",
        "span-old",
        attrs={
            "http.method": "POST",
            "http.url": "https://api.example.com/v1/messages",
            "http.status_code": 400,
            "exception.message": "temperature is not supported for model next-gen-model",
        },
    )
    new = _flat_span(
        "trace-new",
        "span-new",
        attrs={
            "http.request.method": "POST",
            "url.full": "https://api.example.com/v1/messages",
            "http.response.status_code": 400,
            "wiremend.api.error_message": "temperature is not supported for model next-gen-model",
        },
    )
    traces = tmp_path / "traces.json"
    traces.write_text(json.dumps([old, new]), encoding="utf-8")

    events = tuple(OpenTelemetryFileEvidenceSource(traces).iter_events())

    assert {event.request.method for event in events} == {"POST"}
    assert {event.request.path for event in events} == {"/v1/messages"}
    assert {event.response.status_code for event in events} == {400}


def test_duration_timestamp_and_service_extraction(tmp_path: Path) -> None:
    traces = _write_otlp(tmp_path / "traces.json", [_span("trace-a", "span-a")])
    event = tuple(OpenTelemetryFileEvidenceSource(traces).iter_events())[0]

    assert event.duration_ms == 25.0
    assert event.timestamp.year == 2024
    assert event.service_name == "demo-client"
    assert event.provider == "demo-client"


def test_error_extraction_precedence(tmp_path: Path) -> None:
    traces = _write_otlp(
        tmp_path / "traces.json",
        [
            _span(
                "trace-a",
                "span-a",
                error="explicit safe error",
                exception="exception message",
                status_message="status description",
            )
        ],
    )

    candidate = classify_evidence(tuple(OpenTelemetryFileEvidenceSource(traces).iter_events())[0])

    assert candidate is not None
    assert candidate.error_message == "explicit safe error"


def test_status_description_and_error_type_are_fallbacks(tmp_path: Path) -> None:
    traces = tmp_path / "traces.json"
    traces.write_text(
        json.dumps(
            [
                _flat_span(
                    "trace-a",
                    "span-a",
                    attrs={
                        "http.request.method": "POST",
                        "url.full": "https://api.example.com/v1/messages",
                        "http.response.status_code": 400,
                    },
                    status_message="invalid request",
                ),
                _flat_span(
                    "trace-b",
                    "span-b",
                    attrs={
                        "http.request.method": "POST",
                        "url.full": "https://api.example.com/v1/messages",
                        "http.response.status_code": 400,
                        "error.type": "bad_request",
                    },
                ),
            ]
        ),
        encoding="utf-8",
    )

    candidates = [
        classify_evidence(event)
        for event in OpenTelemetryFileEvidenceSource(traces).iter_events()
    ]

    assert candidates[0] is not None
    assert candidates[0].error_message == "invalid request"
    assert candidates[1] is not None
    assert candidates[1].error_message == "bad_request"


def test_security_redacts_attributes_url_query_and_persisted_output(tmp_path: Path) -> None:
    repo, line = _runtime_repo(tmp_path)
    traces = _write_otlp(
        tmp_path / "traces.json",
        [
            _span(
                "trace-a",
                "span-a",
                line=line,
                url="https://api.example.com/v1/messages?api_key=sk-test-secret&q=hello",
                extra_attrs={
                    "Authorization": "Bearer abc123",
                    "password": "supersecretpassword",
                    "access_token": "example-token",
                    "custom.metadata": "safe",
                },
                event_attrs={"private_key": "private-key-material"},
            )
        ],
    )
    output = tmp_path / "events.jsonl"

    result = import_otel_file(traces, output_path=output, repo_path=repo)
    persisted = output.read_text(encoding="utf-8")

    assert result.events_imported == 1
    assert "sk-test-secret" not in persisted
    assert "Bearer abc123" not in persisted
    assert "supersecretpassword" not in persisted
    assert "example-token" not in persisted
    assert "private-key-material" not in persisted
    assert "custom.metadata" not in persisted
    assert "api_key=%5BREDACTED%5D" in persisted


def test_direct_source_location_accepts_inside_repo_and_rejects_unsafe_paths(
    tmp_path: Path,
) -> None:
    repo, line = _runtime_repo(tmp_path)
    external = _write_otlp(
        tmp_path / "external.json",
        [_span("trace-a", "span-a", line=line, file_path="/tmp/outside.py")],
    )
    traversal = _write_otlp(
        tmp_path / "traversal.json",
        [_span("trace-b", "span-b", line=line, file_path="../outside.py")],
    )
    valid = _write_otlp(
        tmp_path / "valid.json",
        [_span("trace-c", "span-c", line=line, file_path=str(repo / "app.py"))],
    )

    assert tuple(OpenTelemetryFileEvidenceSource(external, repo_path=repo).iter_events())[
        0
    ].source_location is None
    assert tuple(OpenTelemetryFileEvidenceSource(traversal, repo_path=repo).iter_events())[
        0
    ].source_location is None
    assert tuple(OpenTelemetryFileEvidenceSource(valid, repo_path=repo).iter_events())[
        0
    ].source_location == SourceLocation(file_path="app.py", line=line, function="send")


def test_symlink_escape_rejected(tmp_path: Path) -> None:
    repo, _line = _runtime_repo(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    (repo / "link.py").symlink_to(outside)
    traces = _write_otlp(
        tmp_path / "traces.json",
        [_span("trace-a", "span-a", file_path="link.py")],
    )

    event = tuple(OpenTelemetryFileEvidenceSource(traces, repo_path=repo).iter_events())[0]

    assert event.source_location is None


def test_source_fallback_unambiguous_and_ambiguous(tmp_path: Path) -> None:
    repo, _line = _runtime_repo(tmp_path)
    with (repo / "app.py").open("a", encoding="utf-8") as handle:
        handle.write('ENDPOINT = "/v1/messages"\n')
    traces = _write_otlp(
        tmp_path / "traces.json",
        [_span("trace-a", "span-a", include_code=False)],
    )

    event = tuple(OpenTelemetryFileEvidenceSource(traces, repo_path=repo).iter_events())[0]
    assert event.source_location == SourceLocation(file_path="app.py", line=7, function=None)

    (repo / "other.py").write_text('URL = "/v1/messages"\n', encoding="utf-8")
    ambiguous = tuple(OpenTelemetryFileEvidenceSource(traces, repo_path=repo).iter_events())[0]
    assert ambiguous.source_location is None


def test_imported_contract_mismatch_and_generic_400_classification(tmp_path: Path) -> None:
    traces = _write_otlp(
        tmp_path / "traces.json",
        [
            _span("trace-a", "span-a"),
            _span("trace-b", "span-b", error="invalid request"),
        ],
    )
    candidates = [
        classify_evidence(event)
        for event in OpenTelemetryFileEvidenceSource(traces).iter_events()
    ]

    assert candidates[0] is not None
    assert candidates[0].classification is FailureClassification.CONTRACT_MISMATCH
    assert candidates[0].suggested_parameter == "temperature"
    assert candidates[1] is not None
    assert candidates[1].classification is FailureClassification.INVALID_REQUEST


def test_status_classification_reuse_for_common_http_failures(tmp_path: Path) -> None:
    traces = _write_otlp(
        tmp_path / "traces.json",
        [
            _span("trace-401", "span-401", status=401),
            _span("trace-403", "span-403", status=403),
            _span("trace-429", "span-429", status=429),
            _span("trace-500", "span-500", status=500),
        ],
    )

    candidates = [
        classify_evidence(event)
        for event in OpenTelemetryFileEvidenceSource(traces).iter_events()
    ]
    assert all(candidate is not None for candidate in candidates)
    classes = [candidate.classification for candidate in candidates if candidate is not None]

    assert classes == [
        FailureClassification.AUTHENTICATION,
        FailureClassification.PERMISSION,
        FailureClassification.RATE_LIMIT,
        FailureClassification.SERVER_ERROR,
    ]


def test_clustering_counts_repeated_failures_and_historical_successes(
    tmp_path: Path,
) -> None:
    spans = [
        *[_span(f"trace-ok-{index}", f"span-ok-{index}", status=200) for index in range(4)],
        *[_span(f"trace-fail-{index}", f"span-fail-{index}", status=400) for index in range(8)],
    ]
    traces = _write_otlp(tmp_path / "traces.json", spans)

    clusters = cluster_failures(tuple(OpenTelemetryFileEvidenceSource(traces).iter_events()))

    assert len(clusters) == 1
    assert clusters[0].occurrences == 8
    assert clusters[0].historical_successes == 4


def test_native_and_otel_equivalent_failures_share_cluster_signature(tmp_path: Path) -> None:
    native_path = tmp_path / "native.jsonl"
    native_path.write_text(_event_line("native", source_type="wiremend_capture"), encoding="utf-8")
    traces = _write_otlp(tmp_path / "traces.json", [_span("trace-a", "span-a")])

    events = tuple(JsonlRuntimeEvidenceSource(native_path).iter_events()) + tuple(
        OpenTelemetryFileEvidenceSource(traces).iter_events()
    )
    clusters = cluster_failures(events)

    assert len(clusters) == 1
    assert clusters[0].occurrences == 2


def test_import_deduplicates_trace_span_ids_and_fallback_ids(tmp_path: Path) -> None:
    output = tmp_path / "events.jsonl"
    traces = _write_otlp(
        tmp_path / "traces.json",
        [_span("trace-a", "span-a"), _span("trace-a", "span-a"), _span(None, None)],
    )

    first = import_otel_file(traces, output_path=output)
    second = import_otel_file(traces, output_path=output)

    assert first.events_imported == 2
    assert first.duplicates_skipped == 0
    assert second.events_imported == 0
    assert second.duplicates_skipped == 3
    assert len(load_events(output)) == 2


def test_cli_import_otel_text_json_dry_run_and_missing_file(tmp_path: Path) -> None:
    traces = _write_otlp(tmp_path / "traces.json", [_span("trace-a", "span-a")])
    output = tmp_path / "events.jsonl"
    runner = CliRunner()

    text = runner.invoke(
        app,
        ["runtime", "import-otel", "--input", str(traces), "--output", str(output)],
    )
    json_result = runner.invoke(
        app,
        [
            "runtime",
            "import-otel",
            "--input",
            str(traces),
            "--output",
            str(output),
            "--dry-run",
            "--format",
            "json",
        ],
    )
    missing = runner.invoke(app, ["runtime", "import-otel", "--input", str(tmp_path / "no.json")])

    assert text.exit_code == 0
    assert "WireMend OpenTelemetry Import" in text.stdout
    payload = json.loads(json_result.stdout)
    assert payload["source"] == "opentelemetry"
    assert payload["spans_seen"] == 1
    assert payload["events_imported"] == 0
    assert missing.exit_code == 2


def test_cli_inspect_otel_reuses_runtime_inspect_renderer(tmp_path: Path) -> None:
    repo, line = _runtime_repo(tmp_path)
    traces = _write_otlp(tmp_path / "traces.json", [_span("trace-a", "span-a", line=line)])

    result = CliRunner().invoke(
        app,
        ["runtime", "inspect", "--otel", str(traces)],
    )

    assert result.exit_code == 0
    assert "CONTRACT_MISMATCH" in result.stdout


def test_malformed_and_partial_spans_surface_warnings(tmp_path: Path) -> None:
    traces = _write_otlp(
        tmp_path / "traces.json",
        [
            _span("trace-a", "span-a"),
            _span("trace-b", "span-b", attrs={"http.request.method": "POST"}),
        ],
    )

    result = import_otel_file(traces, dry_run=True)

    assert result.spans_seen == 2
    assert result.events_imported == 0
    assert result.spans_skipped == 1


def test_invalid_json_errors(tmp_path: Path) -> None:
    traces = tmp_path / "bad.json"
    traces.write_text("{not json", encoding="utf-8")

    result = CliRunner().invoke(app, ["runtime", "import-otel", "--input", str(traces)])

    assert result.exit_code == 2
    assert "Invalid JSON" in result.stderr


def test_otel_evidence_feeds_existing_runtime_migration_and_validation(
    tmp_path: Path,
) -> None:
    repo, line = _runtime_repo(tmp_path, with_test=True)
    traces = _write_otlp(tmp_path / "traces.json", [_span("trace-a", "span-a", line=line)])
    event = tuple(OpenTelemetryFileEvidenceSource(traces, repo_path=repo).iter_events())[0]
    candidate = classify_evidence(event)
    assert candidate is not None

    result = plan_runtime_migration(
        repo,
        candidate,
        event,
        test_command=f"{sys.executable} -m pytest -q",
    )

    proposal = result.migration.migrations[0]
    assert proposal.safety.value == "runtime_evidence_autofix"
    assert "-        temperature=0.3," in (proposal.patch or "")
    assert proposal.edits[0].replacement_text == ""
    assert result.validation is not None
    assert result.validation.passed
    assert validate_proposals_in_workspace(repo, (proposal,)).passed


def test_replay_capability_reports_unavailable_available_and_blocked(tmp_path: Path) -> None:
    traces = _write_otlp(
        tmp_path / "traces.json",
        [
            _span("trace-a", "span-a"),
            _span(
                "trace-b",
                "span-b",
                extra_attrs={
                    "wiremend.replay.method": "POST",
                    "wiremend.replay.path": "/v1/messages",
                    "wiremend.replay.body": {"model": "next-gen-model"},
                },
            ),
            _span(
                "trace-c",
                "span-c",
                extra_attrs={
                    "wiremend.replay.method": "POST",
                    "wiremend.replay.path": "/v1/messages",
                    "wiremend.replay.body": {"api_key": "sk-test-secret"},
                },
            ),
            _span(
                "trace-d",
                "span-d",
                extra_attrs={"wiremend.replay.body": {"model": "next-gen-model"}},
            ),
        ],
    )

    events = tuple(OpenTelemetryFileEvidenceSource(traces).iter_events())

    assert [event.replay_capability for event in events] == [
        ReplayCapability.UNAVAILABLE_INSUFFICIENT_EVIDENCE,
        ReplayCapability.AVAILABLE,
        ReplayCapability.BLOCKED_UNSAFE,
        ReplayCapability.BLOCKED_UNSAFE,
    ]


def test_import_otel_help() -> None:
    result = CliRunner().invoke(app, ["runtime", "import-otel", "--help"])

    assert result.exit_code == 0
    assert "OpenTelemetry" in result.stdout


def test_runtime_config_supports_opentelemetry_evidence_source() -> None:
    config = WireMendConfig.model_validate(
        {
            "version": 1,
            "runtime": {
                "enabled": True,
                "evidence_sources": {"opentelemetry": {"enabled": True}},
            },
        }
    )

    assert config.runtime is not None
    assert config.runtime.evidence_sources.opentelemetry.enabled


def _runtime_repo(tmp_path: Path, *, with_test: bool = False) -> tuple[Path, int]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(
        "def send(messages):\n"
        "    return client.messages.create(\n"
        "        model=\"next-gen-model\",\n"
        "        temperature=0.3,\n"
        "        messages=messages,\n"
        "    )\n",
        encoding="utf-8",
    )
    if with_test:
        (repo / "test_app.py").write_text(
            "from app import send\n\n"
            "class Messages:\n"
            "    def create(self, **kwargs):\n"
            "        return kwargs\n\n"
            "class Client:\n"
            "    messages = Messages()\n\n"
            "def test_send():\n"
            "    import app\n"
            "    app.client = Client()\n"
            "    assert send([])[\"model\"] == \"next-gen-model\"\n",
            encoding="utf-8",
        )
    return repo, 2


def _event_line(
    event_id: str,
    *,
    status: int = 400,
    source_type: str = "wiremend_capture",
) -> str:
    return json.dumps(
        {
            "id": event_id,
            "provider": "demo-client",
            "request": {
                "method": "POST",
                "url": "https://api.example.com/v1/messages",
                "path": "/v1/messages",
                "headers": {},
                "query": {},
                "body": None,
            },
            "response": {
                "status_code": status,
                "headers": {},
                "body": {
                    "error": {
                        "message": "temperature is not supported for model next-gen-model"
                    }
                },
            },
            "timestamp": "2024-01-01T00:00:00Z",
            "capture_mode": "sanitized",
            "source_type": source_type,
        }
    )


def _write_otlp(path: Path, spans: list[dict[str, object]]) -> Path:
    path.write_text(
        json.dumps({"resourceSpans": [_resource_span([_scope_span(spans)])]}),
        encoding="utf-8",
    )
    return path


def _resource_span(
    scope_spans: list[dict[str, object]],
    *,
    service: str = "demo-client",
) -> dict[str, object]:
    return {
        "resource": {
            "attributes": [
                _attr("service.name", service),
            ]
        },
        "scopeSpans": scope_spans,
    }


def _scope_span(spans: list[dict[str, object]]) -> dict[str, object]:
    return {
        "scope": {"name": "opentelemetry-instrumentation-requests"},
        "spans": spans,
    }


def _span(
    trace_id: str | None,
    span_id: str | None,
    *,
    status: int = 400,
    kind: str = "SPAN_KIND_CLIENT",
    url: str = "https://api.example.com/v1/messages",
    error: str | None = "temperature is not supported for model next-gen-model",
    exception: str | None = None,
    status_message: str | None = None,
    line: int = 2,
    file_path: str = "app.py",
    include_code: bool = True,
    extra_attrs: dict[str, object] | None = None,
    event_attrs: dict[str, object] | None = None,
    attrs: dict[str, object] | None = None,
) -> dict[str, object]:
    attributes = attrs or {
        "http.request.method": "POST",
        "url.full": url,
        "http.response.status_code": status,
    }
    if error is not None:
        attributes["wiremend.api.error_message"] = error
    if exception is not None:
        attributes["exception.message"] = exception
    if include_code:
        attributes.update(
            {
                "code.file.path": file_path,
                "code.line.number": line,
                "code.function.name": "send",
            }
        )
    if extra_attrs:
        attributes.update(extra_attrs)
    span: dict[str, object] = {
        "traceId": trace_id,
        "spanId": span_id,
        "kind": kind,
        "name": "POST /v1/messages",
        "attributes": [_attr(key, value) for key, value in attributes.items()],
        "startTimeUnixNano": "1704067200000000000",
        "endTimeUnixNano": "1704067200025000000",
        "status": {
            "code": "STATUS_CODE_ERROR" if status >= 400 else "STATUS_CODE_OK",
        },
    }
    if status_message is not None:
        span["status"] = {"code": "STATUS_CODE_ERROR", "message": status_message}
    if event_attrs is not None:
        span["events"] = [
            {
                "name": "exception",
                "attributes": [_attr(key, value) for key, value in event_attrs.items()],
            }
        ]
    return span


def _flat_span(
    trace_id: str,
    span_id: str,
    *,
    status: int = 400,
    attrs: dict[str, object] | None = None,
    status_message: str | None = None,
) -> dict[str, object]:
    span = _span(
        trace_id,
        span_id,
        status=status,
        attrs=attrs,
        include_code=False,
        error=None,
    )
    if status_message is not None:
        span["status"] = {"code": "STATUS_CODE_ERROR", "message": status_message}
    return span


def _attr(key: str, value: object) -> dict[str, object]:
    wrapped: dict[str, object]
    if isinstance(value, bool):
        wrapped = {"boolValue": value}
    elif isinstance(value, int):
        wrapped = {"intValue": str(value)}
    elif isinstance(value, float):
        wrapped = {"doubleValue": value}
    elif isinstance(value, dict):
        wrapped = {
            "kvlistValue": {
                "values": [
                    _attr(str(item_key), item_value) for item_key, item_value in value.items()
                ]
            }
        }
    else:
        wrapped = {"stringValue": str(value)}
    return {"key": key, "value": wrapped}
