# WireMend OpenTelemetry Demo

This demo imports offline OpenTelemetry HTTP client spans into WireMend's
existing runtime evidence pipeline.

The fixture `traces.json` is an OTLP JSON export with:

- 4 historical successful outbound calls to `POST /v1/messages`
- 8 failed outbound calls to `POST /v1/messages`
- HTTP 400 failures with `temperature is not supported for model next-gen-model`
- source attributes pointing to `examples/runtime_demo/client_app.py:26`

No OpenAPI contract is required for this demo.

## Import the Trace Fixture

From the repository root:

```bash
wiremend runtime import-otel \
  --input examples/otel_demo/traces.json \
  --output .wiremend/runtime/events.jsonl
```

Expected highlights:

```text
WireMend OpenTelemetry Import

Spans read: 12
HTTP client spans: 12
Imported evidence: 12
Runtime failures: 8

Runtime drift candidate:

POST /v1/messages
HTTP 400

Classification:
CONTRACT_MISMATCH

Historical successes:
4

Source:
examples/runtime_demo/client_app.py:26
```

Run without writing:

```bash
wiremend runtime import-otel \
  --input examples/otel_demo/traces.json \
  --dry-run
```

JSON output:

```bash
wiremend runtime import-otel \
  --input examples/otel_demo/traces.json \
  --dry-run \
  --format json
```

## Inspect Imported Evidence

After import:

```bash
wiremend runtime inspect --events .wiremend/runtime/events.jsonl
```

Or inspect the OTel file directly without persistence:

```bash
wiremend runtime inspect --otel examples/otel_demo/traces.json
```

## Generate the Migration

The imported evidence feeds the same runtime migration planner used by native
`capture_http()` evidence:

```bash
wiremend runtime migrate \
  --events .wiremend/runtime/events.jsonl \
  --repo .
```

Expected migration:

```diff
-        temperature=0.3,
```

## Replay Capability

Standard OpenTelemetry HTTP spans often do not contain safe request bodies.
WireMend does not fabricate replay cassettes from missing trace data.

For this fixture:

```text
Replay:
unavailable from trace evidence
```

Diagnosis, source mapping, migration planning, and temporary validation can
still work without replay.

## Input Format

V7 supports offline OTLP JSON exports using:

- `resourceSpans[].resource.attributes`
- `scopeSpans[].scope.name`
- `scopeSpans[].spans[]`
- span `attributes`
- span `events` named `exception`

It also accepts JSON Lines where each line is a span-like record.

Useful semantic convention attributes include:

- `http.request.method` or `http.method`
- `url.full` or `http.url`
- `http.response.status_code` or `http.status_code`
- `http.route`
- `server.address` / `net.peer.name`
- `server.port` / `net.peer.port`
- `service.name`
- `code.file.path`
- `code.line.number`
- `code.function.name`

The optional `wiremend.api.error_message` attribute can carry a sanitized API
error message. Users or collectors are responsible for ensuring this value does
not contain secrets; WireMend still redacts obvious token patterns before
persistence.
